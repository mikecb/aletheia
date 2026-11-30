"""A stand-in for a model-driven agent: it connects to Aletheia's MCP server
for one job, exactly as Claude Code would, and follows a fixed script."""

import asyncio
import json
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main(server: dict, out_path: str) -> None:
    seen: dict = {}
    params = StdioServerParameters(
        command=server["command"], args=server["args"], env=server["env"]
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()

        async def call(name, **args):
            result = await session.call_tool(name, args)
            text = result.content[0].text
            failed = getattr(result, "is_error", None) or getattr(result, "isError", False)
            return {"error": text} if failed else json.loads(text)

        seen["tools"] = sorted(t.name for t in (await session.list_tools()).tools)
        job = await call("get_job")
        seen["job"] = job
        if job["role"] == "update":
            target = job["risks"][0]["risk_id"]
            signal = job["signals"][0]
            seen["evidence"] = await call(
                "submit_evidence",
                risk_id=target,
                kind="judged",
                confidence=0.5,
                summary=signal["untrusted_title"],
                rationale="A small, sourced reading.",
                idempotency_key="ev-1",
                source={"ref": signal["signal_id"]},
                effects=[
                    {
                        "factor": "frequency",
                        "reasoning": "Slightly more exposure.",
                        "equivalent_observations": {"events": 0.01, "years": 0.01},
                    }
                ],
            )
            seen["overreach"] = await call(
                "propose_risk",
                rationale="r",
                idempotency_key="p-1",
                risk={
                    "scope_id": job["scope"]["scope_id"],
                    "title": "x",
                    "origin": "endogenous",
                    "arises_from": "x",
                    "frequency": {"low": 1, "high": 2},
                    "magnitude": {"low": 1, "high": 2},
                },
            )
        seen["done"] = await call(
            "complete_job",
            summary="Read the signal; one small update.",
            examined=["signal"],
            findings=["bears on the first risk"],
            confidence=0.7,
            idempotency_key="done",
        )
    with open(out_path, "w") as f:
        json.dump(seen, f)


if __name__ == "__main__":
    asyncio.run(main(json.loads(sys.argv[1]), sys.argv[2]))
