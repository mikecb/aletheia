"""Platform agents: what each role is told, and how a job is run (STACK 7).

An agent definition is a file that does not mention a backend. A runner hands
a job to something that drives a model; all of the agent's effects come back
through Aletheia's own tools under an identity tied to that job."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from importlib import resources
from typing import Protocol

from .. import agentwork
from ..service import Service
from ..tools import AGENT_INSTRUCTIONS, tools_for_role

KICKOFF = (
    "You have been assigned a job in Aletheia. Call get_job to read it, do the "
    "work it asks for, and finish by calling complete_job."
)


@dataclass(frozen=True)
class AgentDefinition:
    role: str
    instructions: str
    builtin_tools: tuple[str, ...]
    # "open": the role's work reaches across the whole web (pages a signal
    # links to, wherever they are), so it has any site unless the deployment
    # says otherwise. "named": only the sites the deployment names.
    web: str = "named"


def load_definition(role: str) -> AgentDefinition:
    text = resources.files(__package__).joinpath(f"{role}.md").read_text()
    _, header, body = text.split("---", 2)
    fields = dict(line.split(":", 1) for line in header.strip().splitlines())
    tools = fields.get("builtin_tools", "").strip().strip("[]")
    web = fields.get("web", "named").strip()
    if web not in ("open", "named"):
        raise ValueError(f"{role}.md: web is open or named")
    return AgentDefinition(
        role=fields["role"].strip(),
        instructions=body.strip(),
        builtin_tools=tuple(t.strip() for t in tools.split(",") if t.strip()),
        web=web,
    )


WEB_HOSTS_ENV = "ALETHEIA_AGENT_WEB_HOSTS"
WEB_TOOLS = ("WebFetch", "WebSearch")
NO_WEB_NOTE = (
    "This deployment gives you no web tools: work from the register, the "
    "signals and the job. Where your instructions say to read a page or search "
    "the web, say in your summary what you would have checked."
)
_HOST = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


@dataclass(frozen=True)
class WebAccess:
    """Which sites an agent may reach with its web tools. An agent reads text
    that others wrote, and a page it fetches is a request it chose the address
    of, so each site it can reach is a way out for what it has read.

    By default each role has what its work needs: a role whose definition says
    `web: open` (its work follows signals to pages anywhere) has any site, and
    every other role has none. ALETHEIA_AGENT_WEB_HOSTS overrides that for all
    roles: comma-separated hostnames (each covering its subdomains) hold every
    role to those sites, `*` opens the web to every role, and `none` closes
    it."""

    hosts: tuple[str, ...] = ()
    any_host: bool = False
    # Unset: each role's own default, from its definition.
    by_role: bool = False

    @classmethod
    def parse(cls, text: str | None) -> WebAccess:
        items = [h.strip().lower().rstrip("/") for h in (text or "").split(",") if h.strip()]
        if not items:
            return cls(by_role=True)
        if items == ["*"]:
            return cls(any_host=True)
        if items == ["none"]:
            return cls()
        for h in items:
            if h in ("*", "none") or not _HOST.match(h) or _is_ip(h):
                raise ValueError(
                    f"{WEB_HOSTS_ENV}: {h!r} is not a hostname; list hostnames such as "
                    "nvd.nist.gov, or * alone for any site, or none for no site"
                )
        return cls(hosts=tuple(dict.fromkeys(items)))

    def for_role(self, definition: AgentDefinition) -> WebAccess:
        """What one role may reach here."""
        if not self.by_role:
            return self
        return WebAccess(any_host=True) if definition.web == "open" else WebAccess()

    @classmethod
    def from_env(cls, environ=os.environ) -> WebAccess:
        try:
            return cls.parse(environ.get(WEB_HOSTS_ENV))
        except ValueError as e:
            raise SystemExit(str(e)) from None

    @property
    def open(self) -> bool:
        return self.any_host or bool(self.hosts)

    def tools(self, definition: AgentDefinition) -> tuple[str, ...]:
        """The web tools a role asks for that it may have here."""
        if not self.for_role(definition).open:
            return ()
        return tuple(t for t in definition.builtin_tools if t in WEB_TOOLS)

    def instructions(self, definition: AgentDefinition) -> str:
        if definition.builtin_tools and not self.for_role(definition).open:
            return f"{definition.instructions}\n\n{NO_WEB_NOTE}"
        return definition.instructions


def _is_ip(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


@dataclass(frozen=True)
class Outcome:
    ok: bool
    detail: str = ""
    # What drove the job, as far as the backend says: model, usage (token
    # counts) and cost_usd. Kept beside the job (AGENTS-CONVENTION 2).
    run: dict | None = None


class Runner(Protocol):
    def run(self, job_id: str, definition: AgentDefinition) -> Outcome: ...


def server_command(job_id: str) -> dict:
    """How an agent's MCP client starts Aletheia's server for one job."""
    env = {"ALETHEIA_JOB": job_id}
    if "ALETHEIA_DATABASE_URL" in os.environ:
        env["ALETHEIA_DATABASE_URL"] = os.environ["ALETHEIA_DATABASE_URL"]
    return {"command": sys.executable, "args": ["-m", "aletheia.cli", "serve"], "env": env}


class ClaudeCodeRunner:
    """Runs a job with Claude Code in headless mode, under whatever Claude
    login the machine has. For testing and early development only: it is one
    person's login, not a production identity."""

    backend = "claude-code"

    def __init__(
        self,
        executable: str = "claude",
        timeout: float = 1800.0,
        model: str | None = None,
        web: WebAccess | None = None,
    ):
        self.executable = executable
        self.timeout = timeout
        self.model = model
        self.web = web if web is not None else WebAccess.from_env()

    def command(self, job_id: str, definition: AgentDefinition, config_path: str) -> list[str]:
        allowed = [f"mcp__aletheia__{name}" for name in sorted(tools_for_role(definition.role))]
        access = self.web.for_role(definition)
        web = access.tools(definition)
        # A fetch is allowed only to the sites named; anything else is denied,
        # since nobody is there to approve it.
        web_rules = []
        for tool in web:
            if tool == "WebFetch" and not access.any_host:
                web_rules += [f"WebFetch(domain:{h})" for h in access.hosts]
            else:
                web_rules.append(tool)
        argv = [
            self.executable,
            "--print",
            KICKOFF,
            "--append-system-prompt",
            self.web.instructions(definition),
            "--mcp-config",
            config_path,
            "--strict-mcp-config",
            # Built-in tools the agent may use, and nothing else.
            "--tools",
            ",".join(web),
            "--allowedTools",
            *allowed,
            *web_rules,
            "--output-format",
            "json",
            "--no-session-persistence",
        ]
        if self.model:
            argv += ["--model", self.model]
        return argv

    def run(self, job_id: str, definition: AgentDefinition) -> Outcome:
        config = {"mcpServers": {"aletheia": server_command(job_id)}}
        with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
            json.dump(config, f)
            f.flush()
            try:
                done = subprocess.run(
                    self.command(job_id, definition, f.name),
                    capture_output=True,
                    text=True,
                    timeout=self.timeout,
                )
            except FileNotFoundError:
                return Outcome(False, f"{self.executable} is not installed")
            except subprocess.TimeoutExpired:
                return Outcome(False, f"the agent did not finish within {self.timeout:g}s")
        if done.returncode != 0:
            return Outcome(False, (done.stderr or done.stdout).strip()[-500:])
        return Outcome(True, run=agentwork.reported(done.stdout, self.model))


def told_digest(definition: AgentDefinition, web: object = None) -> str:
    """One name for what a run of this definition is told: its words, with
    the deployment's note on the web, and the names of the tools it holds."""
    access = web if isinstance(web, WebAccess) else WebAccess()
    told = f"{access.instructions(definition)}\n\n{AGENT_INSTRUCTIONS}"
    held = sorted(tools_for_role(definition.role)) + sorted(access.tools(definition))
    return agentwork.prompt_digest(told, held)


def run_job(service: Service, runner: Runner, job_id: str) -> dict:
    """Run one queued job to its end. A job whose agent stops without calling
    complete_job is recorded as failed, with the reason."""
    job = service.start_job(job_id)
    definition = load_definition(job.role or "")
    outcome = runner.run(job_id, definition)
    # A runner that changed what the agent was told (an evaluation trying
    # other instructions) says so itself; otherwise it was the definition.
    run = {
        "backend": getattr(runner, "backend", None),
        "prompt": told_digest(definition, getattr(runner, "web", None)),
    } | (outcome.run or {})
    service.record_run(job_id, run)
    final = service.store.read().jobs[job_id]
    if final.status != "completed":
        reason = (
            outcome.detail if not outcome.ok else "the agent stopped without completing the job"
        )
        service.fail_job(job_id, reason or "the agent failed")
        final = service.store.read().jobs[job_id]
    service.publish_agent_work()
    return {
        "job_id": job_id,
        "status": final.status,
        "failure": final.failure,
        "calls": len(final.calls),
    }


def run_queued(service: Service, runner: Runner, limit: int | None = None) -> list[dict]:
    queued = sorted(
        (j for j in service.store.read().jobs.values() if j.status == "queued"),
        key=lambda j: j.created_at,
    )
    return [run_job(service, runner, j.id) for j in queued[:limit]]
