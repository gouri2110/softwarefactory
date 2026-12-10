"""Records every LLM call (DB row + redacted prompt/response blob)."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from factory.llm.costs import CallCost
from factory.llm.registry import Deployment
from factory.llm.types import Message, Usage
from factory.state.db import Store, new_id


def request_hash(dep_id: str, messages: list[Message], schema: dict | None) -> str:
    raw = json.dumps({"d": dep_id, "m": [m.model_dump() for m in messages], "s": schema}, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


class Redactor:
    def __init__(self, secrets: list[str]):
        self.secrets = sorted({s for s in secrets if s and len(s) >= 8}, key=len, reverse=True)

    def __call__(self, text: str) -> str:
        for s in self.secrets:
            text = text.replace(s, "***REDACTED***")
        return text


class CallRecorder:
    def __init__(self, store: Store, blob_root: Path, redactor: Redactor | None = None):
        self.store = store
        self.blob_root = blob_root
        self.redact = redactor or Redactor([])

    def record(self, *, run_id: str | None, task_id: str | None, agent: str, task_type: str,
               dep: Deployment, tier: str, reason: str, attempt: int, is_fallback: bool,
               is_escalation: bool, is_repair: bool, usage: Usage | None, cost: CallCost | None,
               estimated_cost: float | None, latency_ms: int, http_attempts: int, status: str,
               error: str | None, messages: list[Message], response_text: str | None,
               schema: dict | None, generation_id: str | None, background: bool, profile: str) -> str:
        call_id = new_id("llm_")
        blob_dir = self.blob_root / "runs" / (run_id or "adhoc") / "blobs"
        blob_dir.mkdir(parents=True, exist_ok=True)
        blob_path = blob_dir / f"{call_id}.json"
        blob = {"messages": [m.model_dump() for m in messages], "response": response_text, "error": error}
        blob_path.write_text(self.redact(json.dumps(blob, ensure_ascii=False, indent=1)))
        u = usage or Usage()
        self.store.insert("llm_calls", {
            "id": call_id, "run_id": run_id, "task_id": task_id, "agent": agent, "task_type": task_type,
            "provider": dep.provider, "model": dep.model, "deployment": dep.id, "tier": tier,
            "selection_reason": reason, "attempt": attempt, "is_fallback": int(is_fallback),
            "is_escalation": int(is_escalation), "is_repair": int(is_repair),
            "input_tokens": u.input_tokens, "output_tokens": u.output_tokens, "total_tokens": u.total_tokens,
            "cached_tokens": u.cached_tokens,
            "actual_cost_usd": cost.actual_usd if cost else None,
            "actual_cost_source": cost.actual_source if cost else None,
            "estimated_cost_usd": cost.equivalent_usd if cost else estimated_cost,
            "latency_ms": latency_ms, "http_attempts": http_attempts, "status": status,
            "error": self.redact(error) if error else None,
            "request_hash": request_hash(dep.id, messages, schema),
            "provider_generation_id": generation_id, "blob_path": str(blob_path),
            "background": int(background), "profile": profile, "started_at": time.time(),
        })
        return call_id
