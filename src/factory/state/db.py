"""SQLite persistence (WAL). Schema covers all phases; Phase 2 uses llm_calls + model_stats."""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS repositories (
  id TEXT PRIMARY KEY, source TEXT NOT NULL, fingerprint TEXT, default_branch TEXT,
  primary_languages TEXT, discovery TEXT, repo_map_version INTEGER DEFAULT 0, created_at REAL);

CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY, repository_id TEXT, parent_run_id TEXT, change_request TEXT,
  acceptance_criteria TEXT, standards TEXT, status TEXT NOT NULL DEFAULT 'pending',
  current_stage TEXT, complexity TEXT, active_agents TEXT, profile TEXT, execution_mode TEXT,
  workspace_path TEXT, branch TEXT, base_commit TEXT, head_commit TEXT,
  budget TEXT, estimate TEXT, started_at REAL, finished_at REAL);

CREATE TABLE IF NOT EXISTS checkpoints (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, stage TEXT, seq INTEGER,
  state TEXT, created_at REAL);

CREATE TABLE IF NOT EXISTS artifacts (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, kind TEXT NOT NULL,
  content TEXT, version INTEGER DEFAULT 1, created_at REAL);

CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY, run_id TEXT NOT NULL, seq INTEGER, title TEXT, description TEXT, kind TEXT,
  depends_on TEXT, target_files TEXT, acceptance_refs TEXT, complexity TEXT,
  status TEXT DEFAULT 'pending', attempts INTEGER DEFAULT 0, lane TEXT, result TEXT,
  started_at REAL, finished_at REAL);

CREATE TABLE IF NOT EXISTS llm_calls (
  id TEXT PRIMARY KEY, run_id TEXT, task_id TEXT, agent TEXT, task_type TEXT,
  provider TEXT, model TEXT, deployment TEXT, tier TEXT, selection_reason TEXT,
  attempt INTEGER, is_fallback INTEGER DEFAULT 0, is_escalation INTEGER DEFAULT 0, is_repair INTEGER DEFAULT 0,
  input_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0, total_tokens INTEGER DEFAULT 0,
  cached_tokens INTEGER DEFAULT 0, actual_cost_usd REAL, actual_cost_source TEXT,
  estimated_cost_usd REAL, latency_ms INTEGER, http_attempts INTEGER DEFAULT 1,
  status TEXT, error TEXT, request_hash TEXT, provider_generation_id TEXT,
  blob_path TEXT, background INTEGER DEFAULT 0, profile TEXT, started_at REAL);
CREATE INDEX IF NOT EXISTS ix_llm_calls_run ON llm_calls(run_id);

CREATE TABLE IF NOT EXISTS tool_executions (
  id TEXT PRIMARY KEY, run_id TEXT, task_id TEXT, tool TEXT, command TEXT, exit_code INTEGER,
  duration_ms INTEGER, stdout_ref TEXT, stderr_ref TEXT, timed_out INTEGER DEFAULT 0,
  sandboxed INTEGER DEFAULT 1, started_at REAL);

CREATE TABLE IF NOT EXISTS test_runs (
  id TEXT PRIMARY KEY, run_id TEXT, phase TEXT, command TEXT, framework TEXT,
  passed INTEGER, failed INTEGER, errored INTEGER, skipped INTEGER, duration_ms INTEGER, raw_ref TEXT,
  started_at REAL);

CREATE TABLE IF NOT EXISTS test_results (
  id INTEGER PRIMARY KEY AUTOINCREMENT, test_run_id TEXT, test_id TEXT, status TEXT, message TEXT,
  trace_excerpt TEXT, baseline_status TEXT, classification TEXT);

CREATE TABLE IF NOT EXISTS fix_attempts (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, failure_fingerprint TEXT, patch_hash TEXT,
  deployment TEXT, outcome TEXT, created_at REAL, UNIQUE(failure_fingerprint, patch_hash));

CREATE TABLE IF NOT EXISTS quality_gates (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, gate TEXT, kind TEXT, blocking INTEGER,
  status TEXT, evidence TEXT, created_at REAL);

CREATE TABLE IF NOT EXISTS context_entries (
  id INTEGER PRIMARY KEY AUTOINCREMENT, repository_id TEXT, path TEXT, content_hash TEXT,
  symbols TEXT, imports TEXT, summary TEXT, summary_model TEXT, token_count INTEGER, updated_at REAL,
  UNIQUE(repository_id, path));

CREATE TABLE IF NOT EXISTS model_stats (
  deployment TEXT NOT NULL, task_type TEXT NOT NULL, provider TEXT, model TEXT,
  attempts INTEGER DEFAULT 0, successes INTEGER DEFAULT 0,
  calls INTEGER DEFAULT 0, errors INTEGER DEFAULT 0, rate_limited INTEGER DEFAULT 0,
  sum_latency_ms INTEGER DEFAULT 0, sum_input_tokens INTEGER DEFAULT 0, sum_output_tokens INTEGER DEFAULT 0,
  sum_cost_usd REAL DEFAULT 0, last_success_at REAL, last_failure_at REAL, updated_at REAL,
  PRIMARY KEY (deployment, task_type));

CREATE TABLE IF NOT EXISTS approvals (
  id TEXT PRIMARY KEY, run_id TEXT, trigger TEXT, question TEXT, options TEXT, recommended TEXT,
  context TEXT, status TEXT DEFAULT 'pending', answer TEXT, decided_by TEXT, decided_at REAL, created_at REAL);

CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, kind TEXT, message TEXT, data TEXT, created_at REAL);
"""


def new_id(prefix: str = "") -> str:
    return f"{prefix}{uuid.uuid4().hex[:12]}"


@dataclass
class DeploymentStats:
    attempts: int = 0
    successes: int = 0
    calls: int = 0
    errors: int = 0
    rate_limited: int = 0
    avg_latency_ms: float | None = None
    avg_input_tokens: float | None = None
    avg_output_tokens: float | None = None
    last_success_at: float | None = None


class Store:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)
        self.conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)",
                          (str(SCHEMA_VERSION),))

    def close(self) -> None:
        self.conn.close()

    # ------------------------------------------------------------------ generic
    def insert(self, table: str, row: dict[str, Any]) -> None:
        cols = ", ".join(row)
        qs = ", ".join("?" for _ in row)
        vals = [json.dumps(v) if isinstance(v, (dict, list)) else v for v in row.values()]
        self.conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({qs})", vals)

    def query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        return self.conn.execute(sql, params).fetchall()

    def event(self, run_id: str | None, kind: str, message: str, data: dict | None = None) -> None:
        self.insert("events", {"run_id": run_id, "kind": kind, "message": message,
                               "data": data or {}, "created_at": time.time()})

    # ------------------------------------------------------------------ model stats
    def _ensure_stats(self, deployment: str, task_type: str) -> None:
        prov, _, model = deployment.partition(":")
        self.conn.execute(
            "INSERT OR IGNORE INTO model_stats(deployment, task_type, provider, model, updated_at) "
            "VALUES (?,?,?,?,?)", (deployment, task_type, prov, model, time.time()))

    def record_call_stats(self, deployment: str, task_type: str, *, ok: bool, rate_limited: bool,
                          latency_ms: int, input_tokens: int, output_tokens: int, cost: float | None) -> None:
        """Operational stats from every call (latency/tokens feed the time & cost estimates)."""
        self._ensure_stats(deployment, task_type)
        self.conn.execute(
            """UPDATE model_stats SET calls = calls + 1, errors = errors + ?, rate_limited = rate_limited + ?,
                 sum_latency_ms = sum_latency_ms + ?, sum_input_tokens = sum_input_tokens + ?,
                 sum_output_tokens = sum_output_tokens + ?, sum_cost_usd = sum_cost_usd + ?, updated_at = ?
               WHERE deployment = ? AND task_type = ?""",
            (0 if ok else 1, 1 if rate_limited else 0, latency_ms if ok else 0, input_tokens if ok else 0,
             output_tokens if ok else 0, cost or 0.0, time.time(), deployment, task_type))

    def record_outcome(self, deployment: str, task_type: str, success: bool) -> None:
        """Verified outcome (e.g. tests passed / output unusable). This is what the router learns from."""
        self._ensure_stats(deployment, task_type)
        now = time.time()
        if success:
            self.conn.execute(
                "UPDATE model_stats SET attempts = attempts + 1, successes = successes + 1, "
                "last_success_at = ?, updated_at = ? WHERE deployment = ? AND task_type = ?",
                (now, now, deployment, task_type))
        else:
            self.conn.execute(
                "UPDATE model_stats SET attempts = attempts + 1, last_failure_at = ?, updated_at = ? "
                "WHERE deployment = ? AND task_type = ?", (now, now, deployment, task_type))

    def get_stats(self, deployment: str, task_type: str) -> DeploymentStats:
        rows = self.query("SELECT * FROM model_stats WHERE deployment = ? AND task_type = ?",
                          (deployment, task_type))
        if not rows:
            return DeploymentStats()
        r = rows[0]
        ok_calls = r["calls"] - r["errors"]
        return DeploymentStats(
            attempts=r["attempts"], successes=r["successes"], calls=r["calls"], errors=r["errors"],
            rate_limited=r["rate_limited"],
            avg_latency_ms=r["sum_latency_ms"] / ok_calls if ok_calls > 0 else None,
            avg_input_tokens=r["sum_input_tokens"] / ok_calls if ok_calls > 0 else None,
            avg_output_tokens=r["sum_output_tokens"] / ok_calls if ok_calls > 0 else None,
            last_success_at=r["last_success_at"],
        )

    def incumbent(self, task_type: str, candidates: list[str]) -> str | None:
        """Deployment with the most recent verified success for this task type."""
        if not candidates:
            return None
        qs = ",".join("?" for _ in candidates)
        rows = self.query(
            f"SELECT deployment FROM model_stats WHERE task_type = ? AND deployment IN ({qs}) "
            f"AND last_success_at IS NOT NULL ORDER BY last_success_at DESC LIMIT 1",
            (task_type, *candidates))
        return rows[0]["deployment"] if rows else None
