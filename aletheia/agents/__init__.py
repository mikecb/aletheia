"""Platform agents: what each role is told, and how a job is run (STACK 7).

An agent definition is a file that does not mention a backend. A runner hands
a job to something that drives a model; all of the agent's effects come back
through Aletheia's own tools under an identity tied to that job."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from importlib import resources
from typing import Protocol

from ..service import Service
from ..tools import tools_for_role

KICKOFF = (
    "You have been assigned a job in Aletheia. Call get_job to read it, do the "
    "work it asks for, and finish by calling complete_job."
)


@dataclass(frozen=True)
class AgentDefinition:
    role: str
    instructions: str
    builtin_tools: tuple[str, ...]


def load_definition(role: str) -> AgentDefinition:
    text = resources.files(__package__).joinpath(f"{role}.md").read_text()
    _, header, body = text.split("---", 2)
    fields = dict(line.split(":", 1) for line in header.strip().splitlines())
    tools = fields.get("builtin_tools", "").strip().strip("[]")
    return AgentDefinition(
        role=fields["role"].strip(),
        instructions=body.strip(),
        builtin_tools=tuple(t.strip() for t in tools.split(",") if t.strip()),
    )


@dataclass(frozen=True)
class Outcome:
    ok: bool
    detail: str = ""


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

    def __init__(
        self, executable: str = "claude", timeout: float = 1800.0, model: str | None = None
    ):
        self.executable = executable
        self.timeout = timeout
        self.model = model

    def command(self, job_id: str, definition: AgentDefinition, config_path: str) -> list[str]:
        allowed = [f"mcp__aletheia__{name}" for name in sorted(tools_for_role(definition.role))]
        argv = [
            self.executable,
            "--print",
            KICKOFF,
            "--append-system-prompt",
            definition.instructions,
            "--mcp-config",
            config_path,
            "--strict-mcp-config",
            # Built-in tools the agent may use, and nothing else.
            "--tools",
            ",".join(definition.builtin_tools),
            "--allowedTools",
            *allowed,
            *definition.builtin_tools,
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
        return Outcome(True)


def run_job(service: Service, runner: Runner, job_id: str) -> dict:
    """Run one queued job to its end. A job whose agent stops without calling
    complete_job is recorded as failed, with the reason."""
    job = service.start_job(job_id)
    outcome = runner.run(job_id, load_definition(job.role))
    final = service.store.read().jobs[job_id]
    if final.status != "completed":
        reason = (
            outcome.detail if not outcome.ok else "the agent stopped without completing the job"
        )
        service.fail_job(job_id, reason or "the agent failed")
        final = service.store.read().jobs[job_id]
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
