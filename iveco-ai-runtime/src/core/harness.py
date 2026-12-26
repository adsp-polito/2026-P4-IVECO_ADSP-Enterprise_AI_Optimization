"""Agentic Harness (IVECO, 6 steps), configuration-driven: behaviour comes from the agent profile
(config/agents/<id>.yaml), not from code.

  1 Initialize execution    profile -> model, generation settings, limits (rounds, time, tokens)
  2 Prepare model input     instructions + multi-shot examples + history + input, within a token budget
  3 Request model response  through the Core API gateway checks (approved model, caps, audit)
  4 Select continuation     final answer | tool calls | stop at the round or time limit
  5 Execute actions         registered tools, concurrently; a failing tool is reported to the model
  6 Return outcome          answer + usage (tokens, cost, latency, rounds) + warnings
Tools, skills, sub-agents and retrieval are registered here by the multi-agent and indexing steps;
none is registered yet.
"""
from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable

import yaml
from fastapi import HTTPException

from src.platform import config

AGENTS = config.ROOT / "config" / "agents"
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


@dataclass
class Tool:
    spec: dict                              # OpenAI tool schema
    fn: Callable[[dict], str]               # arguments -> text for the model


TOOLS: dict[str, Tool] = {}


def list_profiles() -> list[str]:
    return sorted(p.stem for p in AGENTS.glob("*.yaml"))


def load_profile(agent_id: str) -> dict:
    path = AGENTS / f"{agent_id}.yaml"
    if not ID_RE.match(agent_id) or not path.exists():
        raise HTTPException(404, "unknown agent")
    p = yaml.safe_load(path.read_text(encoding="utf-8"))
    p["id"] = agent_id
    return p


def _tokens(text: str) -> int:
    return len(text) // 4 + 1                   # rough budget estimate, no tokenizer download


def prepare_input(profile: dict, run: dict) -> list[dict]:
    """Step 2."""
    msgs = [{"role": "system", "content": profile["instructions"].strip()}]
    for ex in profile.get("examples") or []:
        msgs += [{"role": "user", "content": ex["input"]}, {"role": "assistant", "content": ex["output"]}]
    budget = int((profile.get("execution") or {}).get("input_token_budget", 6000))
    used = sum(_tokens(m["content"]) for m in msgs) + _tokens(run["input"])
    history: list[dict] = []
    for m in reversed(run.get("history") or []):
        if m.get("role") not in ("user", "assistant") or not isinstance(m.get("content"), str):
            continue
        t = _tokens(m["content"])
        if used + t > budget:
            break
        history.insert(0, {"role": m["role"], "content": m["content"]})
        used += t
    return msgs + history + [{"role": "user", "content": run["input"]}]


def _execute(calls: list[dict]) -> list[dict]:
    """Step 5: tools run concurrently; a failure becomes information for the model."""
    def one(c):
        name = (c.get("function") or {}).get("name", "")
        try:
            args = json.loads((c.get("function") or {}).get("arguments") or "{}")
            out = TOOLS[name].fn(args) if name in TOOLS else f"tool '{name}' is not available"
        except Exception as e:
            out = f"tool '{name}' failed: {type(e).__name__}"
        return {"role": "tool", "tool_call_id": c.get("id", ""), "content": str(out)[:20000]}
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(calls)))) as ex:
        return list(ex.map(one, calls))


def run(profile: dict, req: dict, call_model: Callable[[dict], tuple[dict, dict]]) -> dict:
    t0 = time.perf_counter()
    gen, exe = profile.get("generation") or {}, profile.get("execution") or {}          # step 1
    max_rounds = int(exe.get("max_rounds", 1))
    deadline = t0 + float(exe.get("timeout_s", 20))
    tools = [t for t in (profile.get("capabilities") or {}).get("tools") or [] if t in TOOLS]
    messages = prepare_input(profile, req)                                              # step 2
    usage = {"prompt_tokens": 0, "completion_tokens": 0}
    cost, answer, model_used, warnings, rounds = 0.0, "", "", [], 0
    while True:
        if rounds >= max_rounds:
            warnings.append("round limit reached")
            break
        if time.perf_counter() > deadline:
            warnings.append("time budget reached")
            break
        rounds += 1
        call = {"project": profile["project"], "model": profile.get("model"), "messages": messages,
                "user": req.get("user", "anonymous"), "session_id": req.get("session_id"),
                **{k: gen[k] for k in ("temperature", "max_tokens", "top_p", "reasoning_effort") if k in gen}}
        if tools:
            call["tools"] = [TOOLS[t].spec for t in tools]
        body, rec = call_model(call)                                                    # step 3
        usage["prompt_tokens"] += int(rec.get("prompt_tokens") or 0)
        usage["completion_tokens"] += int(rec.get("completion_tokens") or 0)
        cost += float(rec.get("cost_usd") or 0.0)
        model_used = rec.get("served_model") or rec.get("model", "")
        msg = ((body.get("choices") or [{}])[0]).get("message") or {}
        calls = msg.get("tool_calls") or []
        if calls and tools:                                                             # step 4
            messages = messages + [msg] + _execute(calls)                               # step 5
            continue
        answer = msg.get("content") or ""
        break
    return {"agent": profile["id"], "answer": answer, "model": model_used, "rounds": rounds,     # step 6
            "kbs": list(req.get("kbs") or []), "usage": usage, "cost_usd": round(cost, 6),
            "latency_ms": int((time.perf_counter() - t0) * 1000), "warnings": warnings}
