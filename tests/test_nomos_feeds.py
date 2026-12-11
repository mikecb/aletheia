"""Reading Nomos's findings and control results, signed in as a service
client of the identity provider (connectors, control_results, auth)."""

import json
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import jwt
import pytest

from aletheia import auth, cli, connectors, control_results
from aletheia.model import AletheiaError
from tests.conftest import agent

CONTROL = {
    "name": "Encryption at rest",
    "factor": "frequency",
    "reduction": {"low": 0.3, "high": 0.5},
    "reliability": {"low": 0.8, "high": 0.99},
}


class Publisher:
    """A fake publisher: each feed's snapshot and changes, by cursor, and a
    fake identity provider with a token endpoint. Records every request."""

    def __init__(self):
        self.snapshots: dict[str, list[dict]] = {}
        self.changes: dict[str, list[dict]] = {}
        self.seen: list[tuple[str, dict, str | None]] = []
        self.page: int | None = None
        self.minted = 0
        self.forms: list[dict] = []
        publisher = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, status, body, kind="application/json"):
                data = body.encode()
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                url = urlparse(self.path)
                query = parse_qs(url.query)
                if url.path == "/.well-known/openid-configuration":
                    issuer = publisher.url
                    doc = {"issuer": issuer, "jwks_uri": f"{issuer}/jwks",
                           "token_endpoint": f"{issuer}/token"}  # fmt: skip
                    return self._send(200, json.dumps(doc))
                publisher.seen.append((url.path, query, self.headers.get("Authorization")))
                parts = url.path.strip("/").split("/")
                if len(parts) != 4 or parts[:2] != ["feeds", "v1"]:
                    return self._send(404, "")
                feed, what = parts[2], parts[3]
                if what == "snapshot":
                    rows = publisher.snapshots.get(feed, [])
                else:
                    after = int(query["after"][0])
                    rows = [x for x in publisher.changes.get(feed, []) if int(x["cursor"]) > after]
                    if publisher.page:  # FEED-CONVENTION v0.3: a page, then a trailer
                        rest, rows = rows, rows[: publisher.page]
                        last = rows[-1]["cursor"] if rows else str(after)
                        more = len(rest) > len(rows)
                        rows = [*rows, trailer(feed, last, len(rows)) | {"more": more}]
                self._send(200, "\n".join(json.dumps(r) for r in rows), "application/x-ndjson")

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                form = {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode()).items()}
                publisher.forms.append(form)
                if form.get("client_secret") != "s3cret":
                    return self._send(401, json.dumps({"error": "invalid_client"}))
                publisher.minted += 1
                now = datetime.now(UTC)
                token = jwt.encode(
                    {"sub": f"client-{form['client_id']}", "aud": form["client_id"],
                     "client_id": form["client_id"], "n": publisher.minted,
                     "iat": now, "exp": now + timedelta(hours=1)},
                    "not-a-real-key-but-long-enough-for-hs256", algorithm="HS256",
                )  # fmt: skip
                self._send(200, json.dumps({"access_token": token, "token_type": "Bearer",
                                            "expires_in": 3600}))  # fmt: skip

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def publisher(company, monkeypatch):
    p = Publisher()
    monkeypatch.setattr(cli, "_service", lambda: (company.service, company.store))
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setenv("ALETHEIA_FEED_TOKEN", "static-token")
    monkeypatch.setattr(auth, "_clients", {})
    yield p
    p.server.shutdown()


def run(capsys, *args):
    cli.main(["ingest", "feed", *args])
    return json.loads(capsys.readouterr().out)


def envelope(feed, cursor, key, record, at, op="upsert"):
    return {"feed": feed, "v": 1, "cursor": str(cursor), "op": op, "recorded_at": at,
            "effective_at": at, "key": key, "record": record}  # fmt: skip


def trailer(feed, cursor, count):
    return {"feed": feed, "v": 1, "trailer": True, "cursor": str(cursor), "count": count}


# --- findings ----------------------------------------------------------------------


def finding(cursor, fid, state, effective="high", op="upsert"):
    record = {
        "kind": "deviating",
        "state": state,
        "state_since": "2026-11-30T10:05:00Z",
        "opened_at": "2026-11-30T10:05:00Z",
        "norm": {"id": "nrm_4KD", "version": 5, "origin": "cis",
                 "title": "Datastores are encrypted with a company-managed key"},
        "severity": {"base": "medium", "effective": effective, "raised_for": ["tier_1_system"]},
        "system": "sys_01JE6Z3K8Q",
        "items": [{"item": "itm_5TQ0", "class": "Datastore", "type": "aws_rds_instance"}],
        "sub_controls": ["CC-ENC-01.2"],
        "cause": {"kind": "fact_change", "at": "2026-11-30T09:58:31Z", "actor_kind": "pipeline"},
        "group": None, "waiver": None, "remediation": None,
        "resolved_at": "2026-12-01T08:00:00Z" if state == "resolved" else None,
        "resolved_by": "remediated" if state == "resolved" else None,
    }  # fmt: skip
    return envelope("findings", cursor, {"finding": fid}, record, "2026-11-30T10:05:00Z", op)


def test_findings_are_followed_from_nomos_and_a_new_state_is_a_new_signal(
    company, publisher, capsys
):
    publisher.snapshots["findings"] = [
        finding(7, "fnd_9M1X", "open"),
        finding(9, "fnd_9M1Y", "acknowledged", effective="low"),
        trailer("findings", 12, 2),
    ]
    publisher.changes["findings"] = [
        finding(15, "fnd_9M1X", "open"),  # republished with nothing new to Aletheia
        finding(18, "fnd_9M1X", "resolved", op="retire"),
    ]
    args = ["--url", publisher.url, "--feed", "findings", "--source", "nomos",
            "--kind", "findings", "--scope", company.platform]  # fmt: skip
    first = run(capsys, *args)
    assert first == {"source": "nomos", "received": 2, "new": 2, "cursor": "12", "read": "snapshot"}
    second = run(capsys, *args)
    assert second["read"] == "changes" and second["received"] == 2 and second["new"] == 1
    assert second["cursor"] == "18"
    third = run(capsys, *args)
    assert third["received"] == 0 and third["new"] == 0 and third["cursor"] == "18"

    s = company.service
    signals = s.store.read().signals
    assert sorted(signals) == [
        "nomos:fnd_9M1X:open", "nomos:fnd_9M1X:resolved", "nomos:fnd_9M1Y:acknowledged",
    ]  # fmt: skip
    opened = signals["nomos:fnd_9M1X:open"]
    assert opened.kind == "finding" and opened.scope_id == company.platform
    assert opened.title == (
        "Finding fnd_9M1X (high, open): Datastores are encrypted with a company-managed key"
    )
    for line in ("Control: CC-ENC-01.2", "System: sys_01JE6Z3K8Q", "Raised on: 2026-11-30",
                 "Severity raised from medium for: tier_1_system"):  # fmt: skip
        assert line in opened.body
    assert "Resolved at 2026-12-01T08:00:00Z: remediated" in signals["nomos:fnd_9M1X:resolved"].body
    assert [(p, q.get("after"), a) for p, q, a in publisher.seen] == [
        ("/feeds/v1/findings/snapshot", None, "Bearer static-token"),
        ("/feeds/v1/findings/changes", ["12"], "Bearer static-token"),
        ("/feeds/v1/findings/changes", ["18"], "Bearer static-token"),
    ]
    # Kept by source and feed, beside a readings cursor kept by source alone.
    assert s.feed_cursor("nomos", "findings") == "18" and s.feed_cursor("nomos") is None
    assert s.verify()["consistent"]

    # --severity keeps the CSV path's meaning.
    rows, _ = connectors.nomos_findings([json.dumps(finding(1, "f", "open", "low"))])
    assert connectors.parse_findings(rows, datetime.now(UTC), "medium") == []


def test_a_finding_line_is_checked():
    def bad(line, match):
        with pytest.raises(AletheiaError, match=match):
            connectors.nomos_findings([json.dumps(line)])

    good = finding(1, "fnd_1", "open")
    bad(good | {"v": 2}, "schema version 1")
    bad(good | {"feed": "catalog"}, "a line of catalog, not findings")
    bad(finding(1, "fnd_1", "open", effective="urgent"), "severity of")
    bad(good | {"op": "delete"}, "op is upsert or retire")


# --- control results --------------------------------------------------------------


def result(cursor, system, sub, value, since, op="upsert", at=None):
    record = {"result": value, "since": since, "evaluated_at": since, "exception": None,
              "bindings": [], "coverage": {"in_scope": 3, "evaluated": 3, "deviating": 0,
              "unknown": 0}, "evidence": [], "unbound_reason": None, "unbound_classes": []}  # fmt: skip
    return envelope(
        "control-results", cursor, {"system": system, "sub_control": sub}, record, at or since, op
    )


def with_ref(company, ref, risk="outage", key="c", who="pat"):
    s = company.service
    out = s.record_control(
        agent(who), company.risks[risk], "checked by Nomos", key,
        control=CONTROL | {"outside_ref": ref, "in_place_since": "2026-01-01"},
    )  # fmt: skip
    assert out["control"]["outside_ref"] == ref
    s.decide_proposal(agent(who), out["proposal_id"], "accept", "agreed", f"d-{key}")
    (c,) = s.get_risk(agent(who), company.risks[risk])["controls"]
    return c["control_id"]


def test_control_results_are_counted_as_weekly_tests_of_the_controls_that_name_them(
    company, publisher, capsys
):
    s, clock = company.service, company.store.clock
    every = with_ref(company, "nomos:CC-ENC-01.2")  # on every system
    one = with_ref(company, "nomos:sys_A/CC-ENC-01.2", risk="leak", key="c2", who="dee")
    assert s.get_risk(agent("pat"), company.risks["outage"])["controls"][0]["outside_ref"] == (
        "nomos:CC-ENC-01.2"
    )
    feed = "control-results"
    old = "2026-11-20T00:00:00Z"
    publisher.snapshots[feed] = [
        result(3, "sys_A", "CC-ENC-01.2", "conforms", old),
        result(4, "sys_B", "CC-ENC-01.2", "conforms", old),
        result(5, "sys_C", "CC-ENC-01.2", "unknown", old),  # never a pass
        result(6, "sys_A", "CC-LOG-02.1", "deviates", old),  # no control names it
        trailer(feed, 6, 4),
    ]
    publisher.changes[feed] = [
        result(8, "sys_B", "CC-ENC-01.2", "deviates", "2026-12-09T10:00:00Z"),
        result(9, "sys_B", "CC-ENC-01.2", "conforms", "2026-12-10T08:00:00Z"),
        # Something else in the record changed; the result did not.
        result(10, "sys_A", "CC-ENC-01.2", "conforms", old),
    ]
    args = ["--url", publisher.url, "--feed", feed, "--source", "nomos",
            "--kind", "control-results"]  # fmt: skip

    # Tuesday 1 December: the snapshot. This week is not over; nothing is counted.
    first = run(capsys, *args)
    assert first["read"] == "snapshot" and first["received"] == 4 and first["cursor"] == "6"
    assert first["weeks_counted"] == [] and first["tests_recorded"] == []
    assert first["unmatched"] == 1

    # Friday 11 December: the week of 30 November is over and has settled.
    clock.now = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)
    second = run(capsys, *args)
    assert second["read"] == "changes" and second["cursor"] == "10"
    assert second["weeks_counted"] == ["2026-11-30"]
    assert sorted((t["control_id"], t["tests"], t["failures"]) for t in second["tests_recorded"]) == (
        sorted([(every, 2, 0), (one, 1, 0)])
    )  # fmt: skip
    assert second["unmatched"] == 1

    # Tuesday 15 December: the week of 7 December, in which sys_B deviated for a day.
    clock.now = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
    third = run(capsys, *args)
    assert third["received"] == 0 and third["weeks_counted"] == ["2026-12-07"]
    assert sorted((t["control_id"], t["tests"], t["failures"]) for t in third["tests_recorded"]) == (
        sorted([(every, 2, 1), (one, 1, 0)])
    )  # fmt: skip

    # Run again: nothing is counted twice.
    again = run(capsys, *args)
    assert again["weeks_counted"] == [] and again["tests_recorded"] == []

    shown = {
        c["control_id"]: c["reliability"]
        for r in ("outage", "leak")
        for c in s.get_risk(agent("ceo"), company.risks[r])["controls"]
    }
    assert (shown[every]["tests_recorded"], shown[every]["failures_recorded"]) == (4, 1)
    assert (shown[one]["tests_recorded"], shown[one]["failures_recorded"]) == (2, 0)
    entries = [e for e in company.store.entries() if e.type == "control_tested"]
    assert {e.principal for e in entries} == {"aletheia:connector:nomos"}
    assert {e.payload["evidence"][0]["source_ref"] for e in entries} == {
        "nomos:control-results:2026-11-30", "nomos:control-results:2026-12-07",
    }  # fmt: skip
    assert s.feed_cursor("nomos", feed) == "10"
    assert s.verify()["consistent"]

    # Read from the start again (a lost cursor, a new snapshot): the weeks
    # already counted stay counted once.
    state = company.store.read()
    assert state.results_counted_to["nomos"] == datetime(2026, 12, 14, tzinfo=UTC)
    out = s.record_control_results(
        "nomos", feed, connectors.nomos_control_results(
            [json.dumps(x) for x in publisher.snapshots[feed]])[0], "6"
    )  # fmt: skip
    assert out["tests_recorded"] == []


def test_a_week_is_judged_by_what_held_in_it():
    monday = datetime(2026, 11, 30, tzinfo=UTC)
    tracks: dict = {}

    def take(value, since, read_at=monday, retired=False):
        line = {"system": "s", "control": "c"}
        line |= {"retired_at": since} if retired else {"result": value, "since": since}
        control_results.take(tracks, "nomos", line, read_at)
        return tracks[control_results.key("nomos", "s", "c")]

    track = take("conforms", "2026-11-01T00:00:00+00:00")
    assert track.known_from == monday  # nothing is taken from before the week first read
    assert control_results.outcome(track, monday - timedelta(days=7)) is None
    assert control_results.outcome(track, monday) == "passed"
    take("partial", "2026-12-08T00:00:00+00:00")
    take("conforms", "2026-12-09T00:00:00+00:00")
    assert control_results.outcome(track, monday + timedelta(days=7)) is None  # partial: no test
    take("deviates", "2026-12-15T00:00:00+00:00")
    take("unknown", "2026-12-16T00:00:00+00:00")
    assert control_results.outcome(track, monday + timedelta(days=14)) == "failed"
    take(None, "2026-12-22T00:00:00+00:00", retired=True)
    assert control_results.outcome(track, monday + timedelta(days=21)) is None
    control_results.trim(tracks, "nomos", monday + timedelta(days=28))
    assert tracks == {}
    assert control_results.week_start(datetime(2026, 12, 6, 23, 59, tzinfo=UTC)) == monday
    assert control_results.counted_through(datetime(2026, 12, 7, 12, tzinfo=UTC)) == monday


def test_a_control_result_line_is_checked(company):
    with pytest.raises(AletheiaError, match="result is one of"):
        connectors.nomos_control_results(
            [json.dumps(result(1, "s", "c", "passing", "2026-11-30T00:00:00Z"))]
        )
    rows, cursor = connectors.nomos_control_results(
        [
            json.dumps(
                result(
                    2,
                    "s",
                    "c",
                    "conforms",
                    "2026-11-30T00:00:00Z",
                    op="retire",
                    at="2026-12-02T00:00:00Z",
                )
            )
        ]  # fmt: skip
    )
    assert rows == [{"system": "s", "control": "c", "retired_at": "2026-12-02T00:00:00+00:00"}]
    assert cursor == "2"
    with pytest.raises(AletheiaError, match="system and control are names"):
        company.service.record_control_results(
            "nomos",
            "control-results",
            [
                {"system": "", "control": "c", "result": "conforms", "since": "2026-11-30"}
            ],  # fmt: skip
        )
    with pytest.raises(AletheiaError, match="outside_ref is how"):
        company.service.record_control(
            agent("pat"), company.risks["outage"], "x", "bad",
            control=CONTROL | {"outside_ref": "CC-ENC-01.2"},
        )  # fmt: skip


# --- signing in as a service client ----------------------------------------------------


def test_a_service_client_token_is_asked_for_kept_and_renewed():
    now = [1000.0]
    issued = []

    def post(url, form):
        issued.append((url, form))
        exp = now[0] + 3600
        return {
            "access_token": jwt.encode({"exp": exp, "n": len(issued)}, "k" * 32),
            "expires_in": 3600,
        }

    client = auth.ClientToken(
        "https://login.example",
        "aletheia-reader",
        "s3cret",
        fetch=lambda url: {"issuer": "https://login.example", "jwks_uri": "x",
                           "token_endpoint": "https://login.example/api/oidc/token"},
        post=post,
        clock=lambda: now[0],
    )  # fmt: skip
    first = client.token()
    assert issued == [
        ("https://login.example/api/oidc/token",
         {"grant_type": "client_credentials", "client_id": "aletheia-reader",
          "client_secret": "s3cret"}),
    ]  # fmt: skip
    now[0] += 3600 - 61
    assert client.token() == first and len(issued) == 1  # kept until a minute before it ends
    now[0] += 2
    assert client.token() != first and len(issued) == 2

    def refused(url, form):
        raise auth.http.FetchError(f"{url} answered 401")

    client = auth.ClientToken("https://login.example", "aletheia-reader", "s3cret",
                              fetch=client._discovery._fetch, post=refused)  # fmt: skip
    with pytest.raises(auth.AuthError) as e:
        client.token()
    assert "answered 401" in str(e.value) and "s3cret" not in str(e.value)


def test_a_feed_is_read_with_a_service_clients_token(company, publisher, capsys, monkeypatch):
    publisher.snapshots["findings"] = [trailer("findings", 3, 0)]
    args = ["--url", publisher.url, "--feed", "findings", "--source", "nomos",
            "--kind", "findings", "--client-env", "ALETHEIA_NOMOS"]  # fmt: skip
    # Not set: the static token, as before.
    monkeypatch.delenv("ALETHEIA_NOMOS_CLIENT_ID", raising=False)
    monkeypatch.delenv("ALETHEIA_NOMOS_CLIENT_SECRET", raising=False)
    run(capsys, *args)
    monkeypatch.setenv("ALETHEIA_OIDC_ISSUER", publisher.url)
    monkeypatch.setenv("ALETHEIA_NOMOS_CLIENT_ID", "aletheia-reader")
    monkeypatch.setenv("ALETHEIA_NOMOS_CLIENT_SECRET", "s3cret")
    run(capsys, *args)
    run(capsys, *args)
    assert publisher.minted == 1  # the second read reused the token
    tokens = [a for _, _, a in publisher.seen]
    assert tokens[0] == "Bearer static-token"
    assert tokens[1] == tokens[2] and tokens[1] != tokens[0]
    claims = jwt.decode(tokens[1].split()[1], options={"verify_signature": False})
    assert claims["aud"] == "aletheia-reader" and claims["sub"] == "client-aletheia-reader"
    assert publisher.forms[0]["grant_type"] == "client_credentials"

    monkeypatch.setattr(auth, "_clients", {})
    monkeypatch.setenv("ALETHEIA_NOMOS_CLIENT_SECRET", "wrong")
    with pytest.raises(SystemExit):
        run(capsys, *args)
    err = capsys.readouterr().err
    assert "gave no token for client aletheia-reader" in err and "wrong" not in err


def test_inventory_changes_are_followed_from_nomos_as_signals(company, publisher, capsys):
    def event(cursor, type_, **more):
        record = {"type": type_, "system": "sys_01JE6Z3K8Q", "subject": None, "sources": []}
        return envelope(
            "inventory-changes", cursor, {"event": f"evt_{cursor}"}, record | more,
            "2026-12-09T11:58:00Z", "upsert",
        )  # fmt: skip

    device = {"item": "dev", "class": "Host", "type": "unifi_client", "label": "laptop",
              "mac": "aa:bb:cc:00:11:22"}  # fmt: skip
    publisher.snapshots["inventory-changes"] = [
        event(3, "system.confirmed"),
        event(4, "asset.added", subject=device, initial=True),
        trailer("inventory-changes", 4, 2),
    ]
    publisher.changes["inventory-changes"] = [
        event(6, "asset.added", subject=device | {"item": "new"}, initial=False),
        event(7, "system.retired"),
    ]
    args = ["--url", publisher.url, "--feed", "inventory-changes", "--source", "nomos",
            "--kind", "inventory-changes", "--scope", company.platform]  # fmt: skip
    first = run(capsys, *args)
    assert first["read"] == "snapshot" and first["new"] == 1 and first["cursor"] == "4"
    second = run(capsys, *args)
    assert second["read"] == "changes" and second["new"] == 1 and second["cursor"] == "7"
    signals = company.service.store.read().signals
    assert sorted(signals) == ["nomos:evt_3", "nomos:evt_7"]
    assert signals["nomos:evt_7"].kind == "inventory"
    assert company.service.feed_cursor("nomos", "inventory-changes") == "7"


def test_changes_are_read_a_page_at_a_time(company, publisher, capsys):
    """Issue #75: the reader follows `more`, recording the cursor after each
    page, so a long run of changes is read in bounded pieces."""
    publisher.snapshots["findings"] = [trailer("findings", 12, 0)]
    publisher.changes["findings"] = [finding(13 + i, f"fnd_{i}", "open") for i in range(5)]
    publisher.page = 2
    args = ["--url", publisher.url, "--feed", "findings", "--source", "nomos",
            "--kind", "findings", "--scope", company.platform]  # fmt: skip
    assert run(capsys, *args)["read"] == "snapshot"
    second = run(capsys, *args)
    assert second["received"] == 5 and second["new"] == 5 and second["pages"] == 3
    assert second["cursor"] == "17"
    afters = [q.get("after") for p, q, _ in publisher.seen if p.endswith("/changes")]
    assert afters == [["12"], ["14"], ["16"]]
    assert company.service.feed_cursor("nomos", "findings") == "17"
    assert run(capsys, *args)["received"] == 0


def test_the_reader_keeps_the_convention(company, publisher, capsys, monkeypatch):
    """The family's conformance kit (tests/feedcheck.py, a copy of mikecb/pallas
    conformance/): the reader takes the snapshot, follows the changes from its
    cursor, keeps asking while there is more, and sends no other parameter."""
    import feedcheck

    fake = feedcheck.FakePublisher("readings")
    for line in fake.change_lines:
        line["record"] = {"indicator": line["key"]["id"], "value": line["record"]["value"],
                          "at": line["recorded_at"]}  # fmt: skip

    def fetch(base_url, feed, after=None, token=None, **_):
        path = f"/feeds/v1/{feed}/" + ("snapshot" if after is None else "changes")
        status, text = fake.get(path, {} if after is None else {"after": after})
        assert status == 200
        return text.splitlines()

    monkeypatch.setattr(connectors, "fetch_feed", fetch)
    args = ["--url", "http://x", "--feed", "readings", "--source", "fake", "--kind", "readings"]
    run(capsys, *args)
    run(capsys, *args)
    assert fake.problems_with_reader() == []
