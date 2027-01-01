"""The production runners (STACK 7).

Both run a job's agent through the Claude API and execute Aletheia's tools in
this process, under the job's own identity, so the register is never exposed
on the network and no credential for it leaves the worker.

- `ClaudeApiRunner`: this process drives the model loop with the Messages API.
- `ManagedAgentsRunner`: Anthropic hosts the loop and the session; this
  process answers the agent's tool calls as they arrive.

Neither has been run against the live API. They are written from the SDK's
documentation and tested here against stand-ins."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

from .. import agentwork
from ..model import Principal
from ..service import Service
from ..tools import AGENT_INSTRUCTIONS, build_server
from . import KICKOFF, AgentDefinition, Outcome, WebAccess, load_definition

DEFAULT_MODEL = "claude-opus-5-5"
ROLES = ("discovery", "update", "calibration", "briefing")


class ToolBox:
    """Aletheia's tools for one principal, run in this process."""

    def __init__(self, service: Service, principal: Principal):
        self._server = build_server(service, principal)

    def definitions(self) -> list[dict]:
        tools = asyncio.run(self._server.list_tools())
        return [
            {"name": t.name, "description": t.description, "input_schema": t.input_schema}
            for t in sorted(tools, key=lambda t: t.name)  # a fixed order keeps the prompt cache
        ]

    def call(self, name: str, arguments: dict) -> tuple[str, bool]:
        """Run one tool. Returns its text and whether it was an error."""
        try:
            result = asyncio.run(self._server.call_tool(name, arguments or {}))
        except ToolError as e:
            return str(e), True
        except Exception:  # an unexpected failure is not described to the model
            return f"Error executing tool {name}", True
        content = result[0] if isinstance(result, tuple) else result
        content = getattr(content, "content", content)
        return content[0].text, False


def system_prompt(definition: AgentDefinition, web: WebAccess | None = None) -> str:
    instructions = (web or WebAccess()).instructions(definition)
    return f"{instructions}\n\n{AGENT_INSTRUCTIONS}"


# --- Claude API -------------------------------------------------------------

# Anthropic-hosted web tools, for definitions that ask for them.
SERVER_TOOLS = {
    "WebSearch": {"type": "web_search_20260209", "name": "web_search", "max_uses": 10},
    "WebFetch": {"type": "web_fetch_20260209", "name": "web_fetch", "max_uses": 10},
}


def server_tools(definition: AgentDefinition, web: WebAccess) -> list[dict]:
    """The hosted web tools a role may have here, held to the sites named."""
    out, access = [], web.for_role(definition)
    for name in access.tools(definition):
        tool = dict(SERVER_TOOLS[name])
        if not access.any_host:
            tool["allowed_domains"] = list(access.hosts)
        out.append(tool)
    return out


class ClaudeApiRunner:
    """Drives a job with the Messages API: ask the model, run the tools it
    calls, return the results, until it stops."""

    backend = "claude-api"

    def __init__(
        self,
        service: Service,
        client: Any = None,
        model: str = DEFAULT_MODEL,
        effort: str = "high",
        max_turns: int = 60,
        fallbacks: bool = True,
        web: WebAccess | None = None,
    ):
        self.service, self.model, self.effort = service, model, effort
        self.max_turns, self.fallbacks = max_turns, fallbacks
        self.web = web if web is not None else WebAccess.from_env()
        self._client = client

    @property
    def client(self):
        if self._client is None:
            import anthropic

            self._client = anthropic.Anthropic()
        return self._client

    def request(self, definition: AgentDefinition, tools: list[dict], messages: list) -> dict:
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": 16000,
            "system": system_prompt(definition, self.web),
            "tools": tools,
            "messages": messages,
            # Thinking is adaptive by default on this model; effort sets its depth.
            "output_config": {"effort": self.effort},
            "cache_control": {"type": "ephemeral"},
        }
        if self.fallbacks:
            # If the model declines on policy grounds, the API re-runs the
            # request on a fallback model inside the same call.
            params |= {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
        return params

    def run(self, job_id: str, definition: AgentDefinition) -> Outcome:
        """Run the job, and say with the outcome what it used."""
        seen: dict[str, Any] = {"model": self.model, "usage": dict.fromkeys(agentwork.USAGE, 0)}
        return replace(self._run(job_id, definition, seen), run=seen)

    def _run(self, job_id: str, definition: AgentDefinition, seen: dict[str, Any]) -> Outcome:
        import anthropic

        box = ToolBox(self.service, self.service.principal_for_job(job_id))
        tools = box.definitions() + server_tools(definition, self.web)
        messages: list = [{"role": "user", "content": KICKOFF}]
        create = self.client.beta.messages.create if self.fallbacks else self.client.messages.create
        for _ in range(self.max_turns):
            try:
                response = create(**self.request(definition, tools, messages))
            except anthropic.RateLimitError:
                return Outcome(False, "rate limited by the Claude API")
            except anthropic.APIStatusError as e:
                return Outcome(False, f"the Claude API answered {e.status_code}")
            except anthropic.APIConnectionError:
                return Outcome(False, "could not reach the Claude API")
            agentwork.count(seen, response)

            if response.stop_reason == "refusal":
                details = getattr(response, "stop_details", None)
                category = getattr(details, "category", None) or "unspecified"
                return Outcome(False, f"the model declined the request ({category})")
            if response.stop_reason == "end_turn":
                return Outcome(True)
            if response.stop_reason == "max_tokens":
                return Outcome(False, "the model's reply was cut off at the output limit")

            messages.append({"role": "assistant", "content": response.content})
            if response.stop_reason == "pause_turn":
                continue  # a hosted tool paused; sending the turn back resumes it
            results = []
            for block in response.content:
                if block.type != "tool_use":
                    continue
                text, is_error = box.call(block.name, block.input)
                result = {"type": "tool_result", "tool_use_id": block.id, "content": text}
                if is_error:
                    result["is_error"] = True
                results.append(result)
            if not results:
                return Outcome(
                    False, f"the model stopped for an unexpected reason: {response.stop_reason}"
                )
            # Every result goes back in one message.
            messages.append({"role": "user", "content": results})
        return Outcome(False, f"the agent did not finish within {self.max_turns} turns")


# --- Claude Managed Agents --------------------------------------------------

DEFAULT_LOCK = ".aletheia/managed-agents.json"
TOOLSET_NAMES = {"WebSearch": "web_search", "WebFetch": "web_fetch"}


def agent_config(
    service: Service, role: str, model: str = DEFAULT_MODEL, web: WebAccess | None = None
) -> dict:
    """What one role's agent is on the platform: its instructions, Aletheia's
    tools for that role as custom tools (answered by this process), and the
    platform's own tools all off except the web tools the role asks for, held
    to the sites the deployment names."""
    definition = load_definition(role)
    web = (web or WebAccess()).for_role(definition)
    schema_principal = Principal(id=f"agent:{role}", job_id="schema", role=role)
    custom = [
        {"type": "custom", **tool} for tool in ToolBox(service, schema_principal).definitions()
    ]
    toolset = {
        "type": "agent_toolset_20260401",
        "default_config": {"enabled": False, "permission_policy": {"type": "auto"}},
        "configs": [
            {"name": TOOLSET_NAMES[t], "enabled": True}
            | ({} if web.any_host else {"allowed_domains": list(web.hosts)})
            for t in web.tools(definition)
        ],
    }
    return {
        "name": f"aletheia-{role}",
        "model": model,
        "system": system_prompt(definition, web),
        "tools": [toolset, *custom],
    }


def _digest(config: dict) -> str:
    return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()


def environment_config(web: WebAccess) -> dict:
    """The sandbox holds nothing of Aletheia's and runs none of its tools. Its
    network is closed but for the sites the web tools may reach, which limited
    networking also holds the hosted web tools to."""
    if web.any_host:
        return {"type": "cloud", "networking": {"type": "unrestricted"}}
    return {
        "type": "cloud",
        "networking": {
            "type": "limited",
            "allowed_hosts": list(web.hosts),
            "allow_package_managers": False,
            "allow_mcp_servers": False,
        },
    }


def sync_managed_agents(
    service: Service,
    client: Any,
    lock_path: str = DEFAULT_LOCK,
    model: str = DEFAULT_MODEL,
    web: WebAccess | None = None,
) -> dict:
    """Create the environments and one agent per role, once, and update an
    agent when its definition or tools have changed. Each role runs in an
    environment whose network is what that role may reach, since limited
    networking also holds the hosted web tools to it: roles that may reach the
    same sites share one, and a role whose sites change moves to another. Their
    ids are kept in a lock file; sessions refer to them by id and version."""
    web = web if web is not None else WebAccess.from_env()
    path = Path(lock_path)
    lock = json.loads(path.read_text()) if path.exists() else {"agents": {}}
    lock.pop("environment_id", None)  # one environment for every role, before
    lock.pop("environment_digest", None)
    environments = lock.setdefault("environments", {})
    changed = []
    for role in ROLES:
        access = web.for_role(load_definition(role))
        env_config = environment_config(access)
        env_digest = _digest(env_config)
        if env_digest not in environments:
            name = "aletheia-open-web" if access.any_host else "aletheia"
            environment = client.beta.environments.create(name=name, config=env_config)
            environments[env_digest] = environment.id
            changed.append(f"environment:{name}")
        config = agent_config(service, role, model, web)
        digest, held = _digest(config), lock["agents"].get(role)
        if not (held and held["digest"] == digest):
            if held:
                agent = client.beta.agents.update(agent_id=held["id"], **config)
            else:
                agent = client.beta.agents.create(**config)
            held = {"id": agent.id, "version": agent.version, "digest": digest}
            changed.append(role)
        lock["agents"][role] = held | {"environment_id": environments[env_digest]}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(lock, indent=2, sort_keys=True) + "\n")
    return {"lock": str(path), "changed": changed}


class ManagedAgentsRunner:
    """Runs a job as a session on Claude Managed Agents. Anthropic hosts the
    model loop; this process stays connected and answers the agent's calls to
    Aletheia's tools. The session's history is kept by Anthropic until it is
    deleted."""

    def __init__(
        self,
        service: Service,
        client: Any = None,
        lock_path: str = DEFAULT_LOCK,
        max_cost_usd: float | None = 5.0,
        timeout: float = 1800.0,
    ):
        self.service, self.lock_path = service, lock_path
        self.max_cost_usd, self.timeout = max_cost_usd, timeout
        self._client = client

    @property
    def client(self):
        if self._client is None:
            import anthropic

            self._client = anthropic.Anthropic()
        return self._client

    def session_params(self, job_id: str, role: str, lock: dict) -> dict:
        held = lock["agents"][role]
        params: dict[str, Any] = {
            "agent": {"type": "agent", "id": held["id"], "version": held["version"]},
            "environment_id": held["environment_id"],
            "title": f"aletheia {role} {job_id}",
        }
        if self.max_cost_usd is not None:
            # A hard cap on what one job may spend, in cents as a string.
            params["budget"] = {
                "type": "limit",
                "max_list_cost": {"amount": str(round(self.max_cost_usd * 100)), "currency": "USD"},
            }
        return params

    backend = "managed-agents"

    def run(self, job_id: str, definition: AgentDefinition) -> Outcome:
        """Run the job, and say with the outcome what the session reported
        it used. Which model answered is the synced agent's, not known here."""
        seen: dict[str, Any] = {}
        return replace(self._run(job_id, definition, seen), run=seen or None)

    def _run(self, job_id: str, definition: AgentDefinition, seen: dict[str, Any]) -> Outcome:
        path = Path(self.lock_path)
        lock = json.loads(path.read_text()) if path.exists() else {}
        if "environment_id" not in lock.get("agents", {}).get(definition.role, {}):
            return Outcome(False, "run `aletheia agents sync` first to create the agents")
        box = ToolBox(self.service, self.service.principal_for_job(job_id))
        events = self.client.beta.sessions.events
        deadline = time.monotonic() + self.timeout
        try:
            session = self.client.beta.sessions.create(
                **self.session_params(job_id, definition.role, lock)
            )
            # Open the stream first, then send, so nothing is missed.
            with events.stream(session_id=session.id) as stream:
                events.send(
                    session_id=session.id,
                    events=[
                        {"type": "user.message", "content": [{"type": "text", "text": KICKOFF}]}
                    ],
                )
                for event in stream:
                    if time.monotonic() > deadline:
                        return Outcome(
                            False, f"the session did not finish within {self.timeout:g}s"
                        )
                    if event.type == "agent.custom_tool_use":
                        text, _ = box.call(event.name, event.input)
                        events.send(
                            session_id=session.id,
                            events=[
                                {
                                    "type": "user.custom_tool_result",
                                    "custom_tool_use_id": event.id,
                                    "content": [{"type": "text", "text": text}],
                                }
                            ],
                        )
                    elif (
                        event.type in ("agent.tool_use", "agent.mcp_tool_use")
                        and getattr(event, "evaluated_permission", None) == "ask"
                    ):
                        # Nobody is watching this run, so a call that needs
                        # approval is refused.
                        events.send(
                            session_id=session.id,
                            events=[
                                {
                                    "type": "user.tool_confirmation",
                                    "tool_use_id": event.id,
                                    "result": "deny",
                                }
                            ],
                        )
                    elif event.type == "session.usage":
                        # The session's running totals, sent before it idles.
                        seen.update(agentwork.session_usage(getattr(event, "usage", None)))
                    elif event.type == "session.status_idle":
                        reason = getattr(event.stop_reason, "type", None)
                        if reason == "requires_action":
                            continue  # waiting on an answer we have just sent
                        if reason == "budget_reached":
                            return Outcome(False, "the session reached its spending cap")
                        return Outcome(True)
                    elif event.type == "session.status_terminated":
                        return Outcome(False, "the session was terminated")
        except Exception as e:
            return Outcome(False, f"Managed Agents: {type(e).__name__}: {str(e)[:300]}")
        return Outcome(False, "the event stream ended before the session finished")
