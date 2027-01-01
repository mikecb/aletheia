"""Command line. Besides running the server, this is the stand-in for the
approval surface until the web view exists: the commands that commit
human-only actions are meant to be typed by the person named in `--as`."""

from __future__ import annotations

import argparse
import json
import os
import sys

from . import schedule
from .model import TIERS, AletheiaError, Principal
from .service import Service
from .store import PostgresStore

DEFAULT_DSN = "postgresql://aletheia:aletheia@localhost/aletheia"


def _service() -> tuple[Service, PostgresStore]:
    store = PostgresStore(os.environ.get("ALETHEIA_DATABASE_URL", DEFAULT_DSN))
    return Service(store), store


def _eval(args, keep_in: Service | None = None, person=None) -> dict:
    from datetime import UTC, datetime
    from pathlib import Path

    from . import evals
    from .agents import ClaudeCodeRunner

    grader = None
    if args.grade or args.regrade:
        from .evals import grade

        model = args.grader_model or grade.DEFAULT_GRADER_MODEL
        if args.grader_backend == "claude-api":
            grader = grade.ClaudeApiGrader(model=model)
        else:
            grader = grade.ClaudeCodeGrader(model=model)
    progress = lambda line: print(line, file=sys.stderr, flush=True)  # noqa: E731
    if args.regrade:
        source = Path(args.regrade)
        results = evals.regrade(json.loads(source.read_text()), grader, progress)
        out = Path(args.out) if args.out else source.parent
        out.mkdir(parents=True, exist_ok=True)
        (out / "graded.json").write_text(json.dumps(results, indent=2, default=str))
        return evals.summarize(results) | {"results": str(out / "graded.json")}
    scenarios = evals.load_scenarios(args.role, args.scenario)
    if args.list:
        return {s.name: s.about for s in scenarios}
    dsn = os.environ.get("ALETHEIA_EVAL_DATABASE_URL", evals.DEFAULT_DSN)
    # The agent's own server process must open the same register.
    os.environ["ALETHEIA_DATABASE_URL"] = dsn

    def make_runner(store):
        if args.backend == "claude-api":
            from .agents.runners import DEFAULT_MODEL, ClaudeApiRunner

            return ClaudeApiRunner(Service(store), model=args.model or DEFAULT_MODEL)
        return ClaudeCodeRunner(model=args.model)

    results = evals.run_all(
        scenarios,
        lambda: evals.empty_store(dsn),
        make_runner,
        repeat=args.repeat,
        instructions=Path(args.instructions).read_text() if args.instructions else None,
        web=args.web,
        progress=progress,
        grader=grader,
    )
    out = Path(args.out or f".aletheia/evals/{datetime.now(UTC):%Y%m%dT%H%M%SZ}")
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps(results, indent=2, default=str))
    summary = evals.summarize(results) | {"results": str(out / "results.json")}
    if keep_in is not None:
        summary["recorded"] = _record_eval(args, keep_in, person(), results)
    return summary


def _record_eval(args, service: Service, who: Principal, results: list[dict]) -> list[dict]:
    """Each role's result, kept where Aletheia runs (STACK 8)."""
    from datetime import UTC, datetime

    from . import evalbar

    # The API runner's default is known; Claude Code's is whatever its login has.
    api = args.backend == "claude-api"
    model = (args.model or evalbar.current_model()) if api else args.model
    if not model:
        raise SystemExit("--record needs --model: the result counts only for that model")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    return [
        service.record_eval(
            who, role, model, r["runs"], r["passed"], r["by_scenario"], f"cli:eval:{role}:{stamp}"
        )
        for role, r in evalbar.by_role(results).items()
    ]


def _record_saved(args, service: Service, who: Principal) -> dict:
    """Record runs made earlier: the tally is counted again from the runs,
    which must all be the role's own scenarios."""
    from pathlib import Path

    from . import evalbar, evals

    if not args.model:
        raise SystemExit("--record-from needs --model: the file does not say which one ran")
    try:
        results = json.loads(Path(args.record_from).read_text())
        runs = [(r["role"], r["scenario"], bool(r["passed"])) for r in results]
    except (OSError, ValueError, KeyError, TypeError):
        raise SystemExit(f"{args.record_from} is not a results.json from `aletheia eval`") from None
    if not runs:
        raise SystemExit("the file holds no runs")
    known = {s.name for s in evals.load_scenarios(args.role)}
    if stray := sorted(f"{r}/{n}" for r, n, _ in runs if r != args.role or n not in known):
        raise SystemExit(f"not {args.role} scenarios: {', '.join(stray)}")
    clean = [{"role": r, "scenario": n, "passed": ok} for r, n, ok in runs]
    return {"roles": evalbar.by_role(clean), "recorded": _record_eval(args, service, who, clean)}


# What a feed's records are, and so what reading them records.
FEED_KINDS = (
    "readings",
    "findings",
    "control-results",
    "anomalies",
    "inventory-changes",
    "catalog",
    "expected-controls",
    "criticality-tiers",
    "third-parties",
)


def _optional_float(text: str) -> float | None:
    """A number, or None for an empty value (an unset schedule setting)."""
    return float(text) if text.strip() else None


def _feed_token(args) -> str | None:
    """The reader's bearer token: one asked of the identity provider for a
    service client, where `--client-env` names one that is set, and
    otherwise the static token in `--token-env`, if any."""
    if args.client_env:
        client_id = os.environ.get(f"{args.client_env}_CLIENT_ID")
        secret = os.environ.get(f"{args.client_env}_CLIENT_SECRET")
        if client_id and secret:
            from .auth import AuthError, client_token

            issuer = os.environ.get("ALETHEIA_OIDC_ISSUER")
            if not issuer:
                raise AletheiaError(
                    "invalid_input", "ALETHEIA_OIDC_ISSUER is not set; a service client needs it"
                )
            try:
                return client_token(issuer, client_id, secret)
            except AuthError as e:
                raise AletheiaError("invalid_input", str(e)) from None
    return os.environ.get(args.token_env) or None


def _read_feed(args, service: Service, scope: str) -> dict:
    """One read of a publisher's feed: its snapshot the first time, and after
    that the changes after the last cursor read, a page at a time while the
    publisher's trailer says there is more (FEED-CONVENTION v0.3). Each page
    is recorded with its cursor, in one transaction, so a read that stops
    between pages goes on from the last page recorded."""
    from . import connectors

    # Readings keep their cursor by source, as they always have; the other
    # kinds by source and feed, since one publisher serves several feeds.
    feed = None if args.kind == "readings" else args.feed
    after = service.feed_cursor(args.source, feed)
    first = after
    pages: list[dict] = []
    while True:
        lines = connectors.fetch_feed(args.url, args.feed, after, _feed_token(args))
        result, cursor = _read_page(args, service, scope, lines, after)
        pages.append(result)
        if after is None or not connectors.more(lines) or cursor in (None, after):
            break
        after = cursor
    return _pages(pages) | {"read": "snapshot" if first is None else "changes"}


def _pages(pages: list[dict]) -> dict:
    """One page's result as it always was; several added together: counts
    summed, lists joined, anything else as the last page says."""
    if len(pages) == 1:
        return pages[0]
    out = dict(pages[-1])
    for k, v in pages[-1].items():
        if isinstance(v, bool):
            continue
        if isinstance(v, int):
            out[k] = sum(p.get(k, 0) for p in pages)
        elif isinstance(v, list):
            out[k] = [x for p in pages for x in p.get(k, [])]
    return out | {"pages": len(pages)}


def _read_page(args, service: Service, scope: str, lines, after) -> tuple[dict, str | None]:
    """Record one response of a feed, and the cursor it read to."""
    from . import connectors

    if args.kind == "findings":
        rows, cursor = connectors.nomos_findings(lines, args.feed)
    elif args.kind == "control-results":
        rows, cursor = connectors.nomos_control_results(lines, args.feed)
    elif args.kind == "anomalies":
        rows, cursor = connectors.horae_anomalies(
            lines, args.feed, args.min_score, (args.ignore or "").split(",")
        )
    elif args.kind == "catalog":
        rows, cursor = connectors.nomos_catalog(lines, args.feed)
    elif args.kind == "expected-controls":
        rows, cursor = connectors.pallas_expected_controls(lines, args.feed)
    elif args.kind == "criticality-tiers":
        rows, cursor = connectors.pallas_tiers(lines, args.feed)
    elif args.kind == "third-parties":
        rows, cursor = connectors.pallas_third_parties(lines, args.feed)
    elif args.kind == "inventory-changes":
        types = [t for t in (args.types or "").split(",") if t.strip()]
        rows, cursor = connectors.nomos_inventory_changes(
            lines, args.feed, types or connectors.INVENTORY_TYPES
        )
    else:
        rows, cursor = connectors.parse_readings(lines, args.feed)
    if after is None and cursor is None:
        raise AletheiaError(
            "invalid_input", f"the {args.feed} snapshot names no cursor to follow changes from"
        )
    if args.kind == "findings":
        signals = connectors.parse_findings(rows, service.store.clock(), args.severity)
        return service.ingest(args.source, scope, signals, cursor or after, args.feed), cursor
    if args.kind in ("anomalies", "inventory-changes"):
        return service.ingest(args.source, scope, rows, cursor or after, args.feed), cursor
    if args.kind == "catalog":
        return service.record_systems(args.source, args.feed, rows, cursor or after), cursor
    if args.kind == "expected-controls":
        result = service.record_obligations(args.source, args.feed, rows, cursor or after)
        return result, cursor
    if args.kind == "criticality-tiers":
        return service.record_tiers(args.source, args.feed, rows, cursor or after), cursor
    if args.kind == "third-parties":
        result = service.record_third_parties(args.source, args.feed, rows, cursor or after)
        return result, cursor
    if args.kind == "control-results":
        result = service.record_control_results(args.source, args.feed, rows, cursor or after)
        return result, cursor
    return service.record_readings(args.source, rows, cursor or after), cursor


def _check_scheduled(argv: list[str]) -> None:
    """Refuse a scheduled command that would not parse, before the worker
    starts rather than at its first run."""
    try:
        build_parser().parse_args(argv)
    except SystemExit:
        raise AletheiaError(
            "invalid_input", f"the schedule runs a command that does not parse: {argv}"
        ) from None


def _run_scheduled(service: Service, store, tasks: list[schedule.Task]) -> dict:
    """The schedule's due tasks, once the company exists: before that there
    is no scope to record anything in."""
    if not tasks or store.read().root() is None:
        return {}
    parser = build_parser()
    return schedule.run_due(
        store, tasks, lambda argv: _run(parser.parse_args(argv), service, store)
    )


def _sign_in(args) -> None:
    """Where the deployment asks (ALETHEIA_CLI_SIGN_IN=token), a command that
    names a person by `--as` or `--owner` needs a token for that person."""
    from . import clisignin
    from .auth import AuthError

    named = [v for v in (getattr(args, "who", None), getattr(args, "owner", None)) if v]
    if not named or not clisignin.required():
        return
    try:
        signed = clisignin.check(
            args.command, named, clisignin.token(), clisignin.verifier_from_env()
        )
    except AuthError as e:
        sys.exit(str(e))
    args.agent = signed.agent


def _agent_login(args) -> None:
    """None opens the database: an agent on a laptop never has it."""
    from pathlib import Path

    from . import agentlogin, clisignin
    from .auth import AuthError

    person = args.command == "login"
    default = clisignin.default_file() if person else agentlogin.default_file()
    path = Path(args.file) if args.file else default
    prefix = "ALETHEIA_CLI_CLIENT" if person else "ALETHEIA_AGENT_CLIENT"
    secret = os.environ.get(f"{prefix}_SECRET") or None
    try:
        if args.command == "agent-token":
            token = agentlogin.current(path, secret)
            print(json.dumps({"Authorization": f"Bearer {token}"}) if args.headers else token)
            return
        issuer = args.issuer or os.environ.get("ALETHEIA_OIDC_ISSUER")
        client = args.client or os.environ.get(prefix)
        if not issuer or not client:
            sys.exit(f"Give --issuer and --client, or set ALETHEIA_OIDC_ISSUER and {prefix}.")
        login = agentlogin.DeviceLogin(issuer, client, secret)
        started = login.start(args.scope or agentlogin.DEFAULT_SCOPE)
        link = started.get("verification_uri_complete") or started.get("verification_uri")
        print(f"Open {link}", file=sys.stderr)
        print(f"and confirm the code {started.get('user_code')}.", file=sys.stderr)
        agentlogin.save(path, login.wait(started))
        print(f"Signed in. The token is kept in {path}.", file=sys.stderr)
    except AuthError as e:
        sys.exit(str(e))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="aletheia")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init-db", help="create the tables")

    p = sub.add_parser("bootstrap", help="create the company scope (once)")
    p.add_argument("--company", required=True)
    p.add_argument("--owner", required=True)
    p.add_argument("--currency", default="USD")

    p = sub.add_parser("grant-role", help="give someone the risk_function or audit role")
    p.add_argument("--as", dest="who", required=True)
    p.add_argument("--to", required=True)
    p.add_argument("--role", required=True)

    p = sub.add_parser(
        "grant-feed",
        help="let a reader (a service client) read the risk feed, or its money figures "
        "too (risk-figures); the risk function, in person",
    )
    p.add_argument("--as", dest="who", required=True)
    p.add_argument("--client", required=True, help="the reader's client id at the provider")
    p.add_argument("--feed", required=True, choices=["risk", "risk-figures", "agent-work"])
    p.add_argument("--revoke", action="store_true", help="stop it reading the feed")

    p = sub.add_parser("set-driver", help="create or revise a shared driver")
    p.add_argument("--as", dest="who", required=True)
    p.add_argument("--id", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--probability", type=float, help="a fixed yearly probability")
    p.add_argument("--low", type=float, help="with --high: a range, held as a belief")
    p.add_argument("--high", type=float)
    p.add_argument("--persistent", action="store_true", help="once present, it stays present")
    p.add_argument(
        "--stays",
        metavar="CHANCE or LOW:HIGH",
        help="once present, the chance it is held over into the next year, or a range",
    )
    p.add_argument(
        "--lasts-hours",
        metavar="LOW:HIGH",
        help="where its being present is one incident: how long it lasts, in hours",
    )
    p.add_argument(
        "--later",
        action="append",
        default=[],
        metavar="YEAR:CHANCE",
        help="the yearly chance from that year on",
    )
    p.add_argument(
        "--within",
        action="append",
        default=[],
        metavar="YEARS:CHANCE",
        help="with --persistent: the chance it has arrived within that many years",
    )
    p.add_argument(
        "--influenced-by",
        action="append",
        default=[],
        metavar="DRIVER:ODDS",
        help="another driver that multiplies this one's odds when present",
    )
    p.add_argument("--description", default="")
    p.add_argument("--third-party", help="the third party whose failure this is, by its id")
    p.add_argument("--event", choices=["outage", "breach", "insolvency"])
    p.add_argument("--tolerance", default="", help="what counts as that failure for the company")
    p.add_argument("--rationale", required=True)

    p = sub.add_parser(
        "set-harm-class", help="define, revise or retire a harm class for intangible risks"
    )
    p.add_argument("--as", dest="who", required=True)
    p.add_argument("--id", required=True, help="lower case, such as loss_of_freedom")
    p.add_argument("--name", help="required for a new class")
    p.add_argument("--description")
    p.add_argument(
        "--irreversible",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="whether harm of this kind usually cannot be undone (default for its new risks)",
    )
    p.add_argument("--retire", action="store_true", help="retire a class no risk or limit uses")
    p.add_argument("--rationale", required=True)

    p = sub.add_parser("set-condition", help="create or revise a condition inside the company")
    p.add_argument("--as", dest="who", required=True)
    p.add_argument("--id", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--scope", required=True)
    p.add_argument("--bands", required=True, help="comma-separated, from usual to worst")
    p.add_argument(
        "--chances", required=True, help="comma-separated: each band's chance when unmeasured"
    )
    p.add_argument("--stays", type=float, default=0.5, help="the chance a band holds a year")
    p.add_argument(
        "--control-odds",
        default=None,
        help="band=multiplier,...: what each band after the first multiplies the odds "
        "that linked controls work by",
    )
    p.add_argument(
        "--follows",
        action="append",
        default=None,
        metavar="DRIVER:ODDS",
        help="a driver that, in a year it is present, multiplies the odds of the "
        "bands after the first",
    )
    p.add_argument("--description", default="")
    p.add_argument("--rationale", required=True)

    p = sub.add_parser("set-indicator", help="register an indicator as measuring a condition")
    p.add_argument("--as", dest="who", required=True)
    p.add_argument("--id", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--condition", required=True)
    p.add_argument(
        "--source-ref",
        required=True,
        help="the publisher's name for it; several, comma-separated, with --combine",
    )
    p.add_argument(
        "--combine",
        choices=["sum", "max"],
        help="how several readings combine into one value (DESIGN 10.9)",
    )
    p.add_argument(
        "--thresholds",
        required=True,
        help="comma-separated: where each band after the first begins",
    )
    p.add_argument(
        "--direction", choices=["higher_is_worse", "lower_is_worse"], default="higher_is_worse"
    )
    p.add_argument("--unit", default="")
    p.add_argument("--cadence-days", type=int, required=True)
    p.add_argument("--rationale", required=True)

    p = sub.add_parser(
        "offered-indicators",
        help="readings publishers offer that no indicator is registered for yet",
    )
    p.add_argument("--as", dest="who", required=True)
    p.add_argument("--source", help="only this publisher's (nomos, horae)")
    p.add_argument("--match", help="only identifiers matching this pattern, e.g. 'nomos:all:*'")

    p = sub.add_parser("approvals", help="what is waiting for you to commit")
    p.add_argument("--as", dest="who", required=True)

    for name in ("approve", "decline"):
        p = sub.add_parser(name, help=f"{name} a prepared action, in person")
        p.add_argument("draft_id")
        p.add_argument("--as", dest="who", required=True)

    p = sub.add_parser(
        "set-unmodelled", help="set a scope's allowance for what the register does not contain"
    )
    p.add_argument("--as", dest="who", required=True)
    p.add_argument("--scope", required=True)
    p.add_argument("--share", type=float, help="0.2 adds a fifth; omit to clear it")
    p.add_argument("--why", required=True)
    p = sub.add_parser(
        "set-diversification",
        help="set how much of its children's diversification benefit a scope may allocate on",
    )
    p.add_argument("--as", dest="who", required=True)
    p.add_argument("--scope", required=True)
    p.add_argument("--share", type=float, help="0 allows none, 1 all; omit to clear it")
    p.add_argument("--why", required=True)
    sub.add_parser("verify", help="check the register against a replay of the ledger")
    p = sub.add_parser("ingest", help="record signals from a connector")
    kinds = p.add_subparsers(dest="connector", required=True)
    k = kinds.add_parser("kev", help="CISA Known Exploited Vulnerabilities")
    k.add_argument("--since-days", type=float, default=14)
    k.add_argument("--match", default="", help="comma-separated vendors or products you run")
    k.add_argument("--scope", help="scope the signals belong to (default: the company)")
    k = kinds.add_parser("suppliers", help="the supplier register, as CSV")
    k.add_argument("path")
    k.add_argument(
        "--criticality",
        choices=["low", "medium", "high"],
        help="only suppliers of this criticality or above (unrated ones are kept)",
    )
    k.add_argument("--scope", help="scope the signals belong to (default: the company)")
    k = kinds.add_parser(
        "sanctions",
        help="screen the third parties read from Pallas against OFAC's list, or, "
        "with --suppliers, a supplier register as CSV",
    )
    k.add_argument(
        "--suppliers", help="a supplier register as CSV, for a deployment with no Pallas"
    )
    k.add_argument("--sdn", help="a local copy of OFAC's sdn.csv (default: download it)")
    k.add_argument("--alt", help="a local copy of OFAC's alt.csv (default: download it)")
    k.add_argument("--scope", help="scope the signals belong to (default: the company)")
    k = kinds.add_parser("losses", help="the internal loss-event log, as CSV")
    k.add_argument("path")
    k.add_argument("--scope", help="scope the signals belong to (default: the company)")
    k = kinds.add_parser(
        "kris",
        help="key risk indicators, as CSV: readings of registered indicators set their "
        "conditions; the rest become signals at amber and red",
    )
    k.add_argument("path")
    k.add_argument("--scope", help="scope the signals belong to (default: the company)")
    k = kinds.add_parser(
        "readings", help="indicator readings in the feed shape, as JSON Lines, from a publisher"
    )
    k.add_argument("path")
    k.add_argument("--source", required=True, help="the publisher")
    k = kinds.add_parser(
        "feed",
        help="a publisher's feed, after the last cursor read: readings, or Nomos's "
        "findings, control results, inventory changes or catalog, or Pallas's "
        "expected controls, criticality tiers or third parties",
    )
    k.add_argument("--url", required=True, help="the publisher's base URL")
    k.add_argument("--feed", required=True, help="the feed's name, as the publisher gives it")
    k.add_argument("--source", required=True, help="the publisher; its cursor is kept by this")
    k.add_argument(
        "--kind",
        choices=list(FEED_KINDS),
        default="readings",
        help="what the feed's records are: indicator readings (the default), findings "
        "(signals), control results (tests of the controls that name them), "
        "Horae's anomalies (signals), Nomos's inventory changes (signals), or "
        "Nomos's catalog (the systems risks and controls name), or Pallas's "
        "expected controls (obligations), criticality tiers or third parties",
    )
    k.add_argument(
        "--scope",
        help="for findings, anomalies and inventory changes: scope the signals belong to "
        "(default: the company)",
    )
    k.add_argument(
        "--severity",
        choices=["low", "medium", "high", "critical"],
        help="for findings: only those of this severity or above",
    )
    k.add_argument(
        "--min-score",
        type=_optional_float,
        help="for Horae's anomalies: only those whose peak is at least this many "
        "standard deviations from the forecast (empty: all of them)",
    )
    k.add_argument(
        "--ignore",
        metavar="PATTERNS",
        help="for Horae's anomalies: drop those whose entity, entity name or series "
        "matches one of these comma-separated shell-style patterns, case ignored "
        "(e.g. 'sensor.sp500*,*charge*')",
    )
    k.add_argument(
        "--types",
        metavar="PATTERNS",
        help="for Nomos's inventory changes: the event types read as signals, as "
        "comma-separated shell-style patterns (empty: 'system.*'; e.g. "
        "'system.*,asset.*' for devices joining and leaving systems too)",
    )
    k.add_argument(
        "--token-env",
        default="ALETHEIA_FEED_TOKEN",
        help="environment variable holding the reader's bearer token, if one is needed",
    )
    k.add_argument(
        "--client-env",
        metavar="PREFIX",
        help="sign in as a service client of the identity provider instead, with "
        "PREFIX_CLIENT_ID and PREFIX_CLIENT_SECRET (e.g. ALETHEIA_NOMOS); when they are "
        "not set, the token in --token-env is used",
    )
    k = kinds.add_parser("findings", help="audit and control-test findings, as CSV")
    k.add_argument("path")
    k.add_argument(
        "--severity",
        choices=["low", "medium", "high", "critical"],
        help="only findings of this severity or above",
    )
    k.add_argument("--scope", help="scope the signals belong to (default: the company)")
    k = kinds.add_parser("file", help="a file of JSON lines")
    k.add_argument("path")
    k.add_argument("--source", required=True, help="a name for where these came from")
    k.add_argument("--scope")

    p = sub.add_parser("job", help="queue one agent job by hand")
    p.add_argument("--role", required=True, choices=["discovery", "update"])
    p.add_argument("--scope", required=True)
    p.add_argument("--question", required=True)
    p.add_argument("--risk", action="append", default=[])

    sub.add_parser("plan-jobs", help="queue routine agent work: new signals, stale estimates")
    p = sub.add_parser("run-jobs", help="run queued agent jobs")
    p.add_argument(
        "--backend", default="claude-code", choices=["claude-code", "claude-api", "managed-agents"]
    )
    p.add_argument("--limit", type=int)
    p.add_argument("--model")
    p = sub.add_parser(
        "eval-draft",
        help="draft an evaluation case from a proposal a person rejected; one call to a "
        "model, started here and never by Aletheia itself",
    )
    p.add_argument("proposal", nargs="?", help="the rejected proposal's id")
    p.add_argument("--list", action="store_true", help="rejected proposals with no case yet")
    p.add_argument("--backend", default="claude-code", choices=["claude-code", "claude-api"])
    p.add_argument("--model")
    p = sub.add_parser(
        "eval-confirm", help="confirm a drafted case you have read, so that it counts"
    )
    p.add_argument("draft")
    p.add_argument("--as", dest="who", required=True)
    p.add_argument(
        "--held-out",
        action="store_true",
        help="keep it from anything that tunes the role; a third of a role's cases must be",
    )
    p = sub.add_parser("eval", help="run an agent against scenarios with known answers")
    p.add_argument(
        "--role", default="update", choices=["update", "discovery", "calibration", "briefing"]
    )
    p.add_argument("--scenario", action="append", default=[], help="by name; may be repeated")
    p.add_argument("--list", action="store_true", help="show the scenarios and stop")
    p.add_argument("--repeat", type=int, default=1, help="runs of each scenario")
    p.add_argument("--backend", default="claude-code", choices=["claude-code", "claude-api"])
    p.add_argument("--model")
    p.add_argument("--instructions", help="a file of instructions to try in place of the agent's")
    p.add_argument("--web", action="store_true", help="let the agent search and fetch the web")
    p.add_argument("--out", help="directory for the full results (default .aletheia/evals/<time>)")
    p.add_argument("--grade", action="store_true", help="have a second model grade each run")
    p.add_argument("--regrade", help="grade the runs in a saved results.json instead of running")
    p.add_argument("--grader-model", help="model for the grader (default claude-sonnet-5-5)")
    p.add_argument("--grader-backend", default="claude-code", choices=["claude-code", "claude-api"])
    p.add_argument(
        "--record",
        action="store_true",
        help="keep each role's result in ALETHEIA_DATABASE_URL, where it decides auto-apply",
    )
    p.add_argument(
        "--record-from",
        help="record the runs in this results.json, made earlier and perhaps elsewhere, "
        "instead of running any; needs --model and --as",
    )
    p.add_argument("--as", dest="who", help="with --record: who records it, in the risk function")
    p = sub.add_parser("agents", help="create or update the agents on Claude Managed Agents")
    p.add_argument("action", choices=["sync"])
    p.add_argument("--model")
    p = sub.add_parser("jobs", help="list agent jobs")
    p.add_argument("--as", dest="who", required=True)
    p.add_argument("--status")

    p = sub.add_parser("report-loss", help="record a loss or near miss, in person")
    p.add_argument("--as", dest="who", required=True)
    p.add_argument("--kind", required=True, choices=["loss", "near_miss"])
    p.add_argument("--on", required=True, help="the date it happened")
    p.add_argument("--summary", required=True)
    p.add_argument("--risk")
    p.add_argument("--scope")
    p.add_argument("--cost", type=float)
    p.add_argument("--cost-to-others", type=float, help="what it cost people outside the company")
    p.add_argument("--system", help="the Nomos system that was down")
    p.add_argument("--hours", type=float, help="how long it was down")
    p.add_argument("--third-party", help="the third party behind it, by its id in the register")
    p.add_argument("--incident", help="a label the records of one incident share")
    p.add_argument(
        "--driver-present",
        action="append",
        metavar="DRIVER",
        help="a driver that was present when it happened (repeat; see also --no-driver-present)",
    )
    p.add_argument(
        "--no-driver-present",
        action="store_true",
        help="no driver in the catalogue was present when it happened",
    )
    p.add_argument(
        "--cost-from-tier",
        action="store_true",
        help="with --system and --hours and no --cost: take the cost its tier's price gives",
    )
    p = sub.add_parser("set-tier-price", help="say what an hour down costs for a tier's systems")
    p.add_argument("--as", dest="who", required=True)
    p.add_argument("--tier", required=True, choices=list(TIERS))
    p.add_argument("--low", type=float, required=True, help="money for one hour, low end")
    p.add_argument("--high", type=float, required=True, help="money for one hour, high end")
    p.add_argument("--most-likely", type=float)
    p.add_argument("--confidence", type=float, help="how sure of the range (default 0.9)")
    p.add_argument("--rationale", required=True)
    p = sub.add_parser("losses", help="loss events you can see")
    p.add_argument("--as", dest="who", required=True)
    p.add_argument("--status", choices=["pending", "confirmed", "rejected"])
    for name in ("confirm-loss", "reject-loss"):
        p = sub.add_parser(name, help=f"{name.split('-')[0]} a reported loss event, in person")
        p.add_argument("event_id")
        p.add_argument("--as", dest="who", required=True)
        if name == "confirm-loss":
            p.add_argument("--cost", type=float, help="the cost you know, in place of any reported")
            p.add_argument(
                "--cost-from-tier",
                action="store_true",
                help="take the cost offered from the price of its system's tier",
            )
    sub.add_parser("calibrate", help="score every source against outcomes (run monthly)")

    p = sub.add_parser("notifications", help="what you have been told")
    p.add_argument("--as", dest="who", required=True)
    p.add_argument("--status", choices=["queued", "sent", "failed"])
    sub.add_parser("deliver", help="post waiting notifications to their webhooks")

    sub.add_parser("tick", help="apply the passage of time: breaches and quiet periods")
    sub.add_parser(
        "publish-feeds",
        help="work out the risk feed from the register and publish what changed",
    )
    p = sub.add_parser(
        "worker", help="run tick repeatedly, and the scheduled reads and calibration"
    )
    p.add_argument("--interval", type=float, default=300.0, help="seconds between ticks")
    p.add_argument(
        "--schedule",
        default=os.environ.get("ALETHEIA_SCHEDULE"),
        help="a schedule of tasks (TOML); default: the one shipped with Aletheia "
        "(ALETHEIA_SCHEDULE); none for no tasks",
    )
    p = sub.add_parser(
        "serve",
        help="run the tool interface: on stdio for ALETHEIA_PRINCIPAL, or with --http "
        "for anyone signed in through the company identity provider",
    )
    p.add_argument("--http", action="store_true")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p = sub.add_parser(
        "agent-login", help="sign in an agent on this machine to act for you, by device code"
    )
    p.add_argument("--issuer", help="the identity provider; default ALETHEIA_OIDC_ISSUER")
    p.add_argument("--client", help="the agent client's id; default ALETHEIA_AGENT_CLIENT")
    p.add_argument("--scope", help="what to ask for; default 'openid email profile offline_access'")
    p.add_argument("--file", help="where to keep the token")
    p = sub.add_parser("login", help="sign in on this machine as yourself, by device code")
    p.add_argument("--issuer", help="the identity provider; default ALETHEIA_OIDC_ISSUER")
    p.add_argument("--client", help="the sign-in client's id; default ALETHEIA_CLI_CLIENT")
    p.add_argument("--scope", help="what to ask for; default 'openid email profile offline_access'")
    p.add_argument("--file", help="where to keep the token")
    p = sub.add_parser("agent-token", help="the agent's token, renewed if near its end")
    p.add_argument("--file", help="where the token is kept")
    p.add_argument("--headers", action="store_true", help="as JSON headers, for headersHelper")
    p = sub.add_parser("web", help="run the web view: read-only pages and approvals")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8080)

    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    if args.command in ("agent-login", "agent-token", "login"):
        return _agent_login(args)
    _sign_in(args)
    service, store = _service()
    try:
        out = _run(args, service, store)
    except AletheiaError as e:
        print(f"{e.code}: {e.message}", file=sys.stderr)
        raise SystemExit(1) from None
    if out is not None:
        print(json.dumps(out, indent=2, default=str))


def _run(args, service: Service, store: PostgresStore):
    agent = getattr(args, "agent", None)

    def person() -> Principal:
        # Where the deployment asks for a token (STACK 8), an agent's token
        # makes them its agent, never a person in person.
        return Principal(id=args.who, human=agent is None, agent=agent)

    match args.command:
        case "init-db":
            store.init_schema()
            return {"ok": True}
        case "bootstrap":
            return service.bootstrap(
                Principal(id=args.owner, human=agent is None, agent=agent),
                args.company,
                args.owner,
                {"currency": args.currency},
            )
        case "set-unmodelled":
            return service.set_unmodelled(person(), args.scope, args.share, args.why)
        case "set-diversification":
            return service.set_diversification(person(), args.scope, args.share, args.why)
        case "grant-role":
            return service.grant_role(person(), args.to, args.role)
        case "grant-feed":
            return service.grant_feed(person(), args.client, args.feed, args.revoke)
        case "set-driver":
            driver = {
                "id": args.id,
                "name": args.name,
                "description": args.description,
                "persistent": args.persistent,
            }
            if args.stays and ":" in args.stays:
                low, high = args.stays.split(":")
                driver["stays_range"] = {"low": float(low), "high": float(high)}
            elif args.stays:
                driver["stays"] = float(args.stays)
            if args.lasts_hours:
                low, high = args.lasts_hours.split(":")
                driver["lasts_hours"] = {"low": float(low), "high": float(high)}
            if args.third_party or args.event or args.tolerance:
                driver |= {
                    "third_party": args.third_party,
                    "event": args.event,
                    "tolerance": args.tolerance,
                }
            if args.low is not None or args.high is not None:
                driver["range"] = {"low": args.low, "high": args.high}
            else:
                driver["probability"] = args.probability
            if args.later:
                driver["later"] = [
                    {"from_year": int(x.split(":")[0]), "probability": float(x.split(":")[1])}
                    for x in args.later
                ]
            if args.within:
                driver["arrives_within"] = {
                    x.split(":")[0]: float(x.split(":")[1]) for x in args.within
                }
            driver["influenced_by"] = [
                {"driver_id": x.rsplit(":", 1)[0], "odds_multiplier": float(x.rsplit(":", 1)[1])}
                for x in args.influenced_by
            ]
            return service.set_driver(
                person(),
                driver,
                args.rationale,
                f"driver:{args.id}:{json.dumps(driver, sort_keys=True)}",
            )
        case "set-harm-class":
            harm: dict = {"id": args.id}
            for field in ("name", "description", "irreversible"):
                if getattr(args, field) is not None:
                    harm[field] = getattr(args, field)
            harm["status"] = "retired" if args.retire else "active"
            return service.set_harm_class(
                person(),
                harm,
                args.rationale,
                f"harm_class:{args.id}:{json.dumps(harm, sort_keys=True)}",
            )
        case "set-condition":
            condition = {
                "id": args.id,
                "name": args.name,
                "scope_id": args.scope,
                "description": args.description,
                "bands": [b.strip() for b in args.bands.split(",")],
                "chances": [float(x) for x in args.chances.split(",")],
                "stays": args.stays,
            }
            if args.control_odds:
                condition["control_odds"] = {
                    band.strip(): float(x)
                    for band, x in (pair.split("=", 1) for pair in args.control_odds.split(","))
                }
            if args.follows is not None:
                condition["follows"] = [
                    {
                        "driver_id": x.rsplit(":", 1)[0],
                        "odds_multiplier": float(x.rsplit(":", 1)[1]),
                    }
                    for x in args.follows
                ]
            return service.set_condition(
                person(),
                condition,
                args.rationale,
                f"condition:{args.id}:{json.dumps(condition, sort_keys=True)}",
            )
        case "set-indicator":
            indicator = {
                "id": args.id,
                "name": args.name,
                "condition_id": args.condition,
                "source_ref": args.source_ref.split(",")[0].strip(),
                "thresholds": [float(x) for x in args.thresholds.split(",")],
                "direction": args.direction,
                "unit": args.unit,
                "cadence_days": args.cadence_days,
            }
            refs = [r.strip() for r in args.source_ref.split(",") if r.strip()]
            if len(refs) > 1 or args.combine:
                indicator |= {"source_refs": refs, "combine": args.combine}
            return service.set_indicator(
                person(),
                indicator,
                args.rationale,
                f"indicator:{args.id}:{json.dumps(indicator, sort_keys=True)}",
            )
        case "offered-indicators":
            return service.list_offered_indicators(person(), args.source, args.match)
        case "approvals":
            return service.list_my_actions(person())
        case "approve":
            return service.commit_draft(person(), args.draft_id, "commit")
        case "decline":
            return service.commit_draft(person(), args.draft_id, "decline")
        case "verify":
            return service.verify()
        case "ingest":
            from . import connectors

            root = service.store.read().root()
            scope = getattr(args, "scope", None) or (root.id if root else "")
            if args.connector == "kev":
                signals = connectors.parse_kev(
                    connectors.fetch_kev(),
                    service.store.clock(),
                    args.since_days,
                    args.match.split(","),
                )
                return service.ingest("cisa-kev", scope, signals)
            if args.connector == "suppliers":
                rows = connectors.read_suppliers(args.path)
                signals = connectors.parse_suppliers(rows, service.store.clock(), args.criticality)
                return service.ingest("supplier-register", scope, signals)
            if args.connector == "sanctions":
                from pathlib import Path

                def text(local, url):
                    return Path(local).read_text() if local else connectors.fetch_text(url)

                if not args.suppliers:
                    state = service.store.read()
                    parties = [p for p in state.third_parties.values() if not p.ended]
                    if not parties:
                        return {"source": "ofac-sdn", "screened": 0, "new": 0,
                                "note": "no third parties have been read from Pallas"}  # fmt: skip
                    systems = {k: v.name for k, v in state.systems.items()}
                entries = connectors.parse_sdn(
                    text(args.sdn, connectors.SDN_URL), text(args.alt, connectors.ALT_URL)
                )
                now = service.store.clock()
                if args.suppliers:
                    rows = connectors.read_suppliers(args.suppliers)
                    signals = connectors.screen_suppliers(entries, rows, now)
                else:
                    signals = connectors.screen_third_parties(entries, parties, systems, now)
                screened = len(rows) if args.suppliers else len(parties)
                return service.ingest("ofac-sdn", scope, signals) | {"screened": screened}
            now = service.store.clock()
            if args.connector == "losses":
                signals = connectors.parse_losses(connectors.read_losses(args.path), now)
                return service.ingest("loss-log", scope, signals)
            if args.connector == "kris":
                rows = connectors.read_kris(args.path)
                read = service.record_readings("kri", connectors.kri_readings(rows, now))
                # Indicators that measure no condition keep the old path.
                rest = [r for r in rows if r["kri"] in read["unregistered"]]
                signals = service.ingest("kri", scope, connectors.parse_kris(rest, now))
                return {"readings": read, "signals": signals}
            if args.connector == "readings":
                return service.record_readings(args.source, connectors.read_readings(args.path))
            if args.connector == "feed":
                return _read_feed(args, service, scope)
            if args.connector == "findings":
                rows = connectors.read_findings(args.path)
                signals = connectors.parse_findings(rows, now, args.severity)
                return service.ingest("findings", scope, signals)
            return service.ingest(args.source, scope, connectors.read_jsonl(args.path))
        case "job":
            return service.create_job(args.role, args.scope, args.question, args.risk)
        case "plan-jobs":
            return service.plan_jobs()
        case "run-jobs":
            from .agents import ClaudeCodeRunner, run_queued

            if args.backend == "claude-api":
                from .agents.runners import DEFAULT_MODEL, ClaudeApiRunner

                runner = ClaudeApiRunner(service, model=args.model or DEFAULT_MODEL)
            elif args.backend == "managed-agents":
                from .agents.runners import ManagedAgentsRunner

                runner = ManagedAgentsRunner(service)
            else:
                runner = ClaudeCodeRunner(model=args.model)
            return run_queued(service, runner, args.limit)
        case "eval-draft":
            from .agents.runners import DEFAULT_MODEL
            from .evals import casedraft, draft

            if args.list or not args.proposal:
                return draft.waiting(service)
            model = args.model or DEFAULT_MODEL
            ask = (
                casedraft.claude_api_ask(model)
                if args.backend == "claude-api"
                else casedraft.claude_code_ask(model)
            )
            try:
                path = draft.draft(service, args.proposal, ask)
            except casedraft.DraftFailed as e:
                raise SystemExit(f"No draft: {e}") from e
            return {"draft": str(path), "next": f"read it, then: aletheia eval-confirm {path}"}
        case "eval-confirm":
            from pathlib import Path

            from .evals import casedraft, draft

            if not person().human:
                raise SystemExit(
                    "A person confirms a case, under their own name; an agent's token does not."
                )
            try:
                path = draft.confirm(Path(args.draft), args.held_out)
            except (casedraft.DraftFailed, OSError, ValueError) as e:
                raise SystemExit(f"Not confirmed: {e}") from e
            return {"confirmed_by": args.who, "case": str(path)}
        case "eval":
            if args.record_from:
                if not args.who:
                    raise SystemExit("--record-from needs --as: a person in the risk function")
                return _record_saved(args, service, person())
            if args.record and not args.who:
                raise SystemExit("--record needs --as: a person in the risk function")
            return _eval(args, service if args.record else None, person if args.record else None)
        case "agents":
            import anthropic

            from .agents.runners import DEFAULT_MODEL, sync_managed_agents

            return sync_managed_agents(
                service, anthropic.Anthropic(), model=args.model or DEFAULT_MODEL
            )
        case "jobs":
            return service.list_jobs(person(), args.status)
        case "report-loss":
            return service.report_loss_event(
                person(),
                args.kind,
                args.on,
                args.summary,
                "Reported in person.",
                f"loss:{args.kind}:{args.on}:{args.risk or args.scope}:{args.summary}",
                args.risk,
                args.scope,
                args.cost,
                args.cost_to_others,
                args.system,
                args.hours,
                args.cost_from_tier,
                args.third_party,
                args.incident,
                [] if args.no_driver_present else args.driver_present,
            )
        case "set-tier-price":
            price = {"low": args.low, "high": args.high}
            for field in ("most_likely", "confidence"):
                if getattr(args, field) is not None:
                    price[field] = getattr(args, field)
            return service.set_tier_price(
                person(),
                args.tier,
                price,
                args.rationale,
                f"tier_price:{args.tier}:{json.dumps(price, sort_keys=True)}",
            )
        case "losses":
            return service.list_losses(person(), args.status)
        case "confirm-loss":
            return service.decide_loss(
                person(), args.event_id, "confirm", args.cost, args.cost_from_tier
            )
        case "reject-loss":
            return service.decide_loss(person(), args.event_id, "reject")
        case "calibrate":
            return service.calibrate()
        case "notifications":
            return service.list_notifications(person(), args.status)
        case "deliver":
            return service.deliver()
        case "tick":
            return service.tick()
        case "publish-feeds":
            return service.publish_feeds()
        case "worker":
            import time

            tasks = schedule.load(args.schedule, _check_scheduled)
            while True:
                done = service.tick() | service.deliver()
                if any(done.values()):
                    print(json.dumps(done), flush=True)
                ran = _run_scheduled(service, store, tasks)
                if ran:
                    print(json.dumps({"scheduled": ran}, default=str), flush=True)
                time.sleep(args.interval)
        case "serve":
            from .tools import build_server, principal_from_env

            if not args.http:
                build_server(service, principal_from_env(service)).run("stdio")
                return None
            import uvicorn
            from mcp.server.auth.settings import AuthSettings

            from .auth import McpTokenVerifier, OidcSettings, OidcVerifier, transport_security

            settings = OidcSettings.from_env()
            server = build_server(
                service,
                token_verifier=McpTokenVerifier(OidcVerifier(settings)),
                auth=AuthSettings(
                    issuer_url=settings.issuer,
                    resource_server_url=settings.mcp_url,
                    # The verifier checks the audience and names this server as
                    # the token's resource; a token for anything else is refused.
                    validate_token_resource=True,
                ),
            )
            app = server.streamable_http_app(
                host=args.host, transport_security=transport_security(settings)
            )
            uvicorn.run(app, host=args.host, port=args.port)
            return None
        case "web":
            import uvicorn

            from .auth import OidcSettings
            from .web import create_app

            uvicorn.run(
                create_app(service, OidcSettings.from_env()), host=args.host, port=args.port
            )
            return None


if __name__ == "__main__":
    main()
