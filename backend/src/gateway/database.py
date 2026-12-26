"""SQLite storage for virtual API keys and the request log (which is where costs live)."""

import hashlib
import json
import secrets
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS api_keys (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    key_hash    TEXT NOT NULL UNIQUE,
    key_preview TEXT NOT NULL,
    max_budget  REAL,
    spend       REAL NOT NULL DEFAULT 0,
    models      TEXT,
    revoked     INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS request_logs (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at        TEXT NOT NULL,
    key_id            INTEGER,
    key_name          TEXT,
    model_requested   TEXT NOT NULL,
    model_used        TEXT,
    deployment        TEXT,
    provider          TEXT,
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cost              REAL NOT NULL DEFAULT 0,
    latency_ms        INTEGER NOT NULL DEFAULT 0,
    status            TEXT NOT NULL,
    error             TEXT,
    fallback_used     INTEGER NOT NULL DEFAULT 0,
    attempts          INTEGER NOT NULL DEFAULT 1,
    stream            INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_logs_created ON request_logs(created_at);
"""

KEY_PREFIX = "sk-gw-"


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._conn.executescript(SCHEMA)
            columns = {r["name"] for r in self._conn.execute("PRAGMA table_info(request_logs)")}
            if "cached" not in columns:  # database made by an older version
                self._conn.execute("ALTER TABLE request_logs ADD COLUMN cached INTEGER NOT NULL DEFAULT 0")
                self._conn.execute("ALTER TABLE request_logs ADD COLUMN cache_saved REAL NOT NULL DEFAULT 0")
            columns = {r["name"] for r in self._conn.execute("PRAGMA table_info(api_keys)")}
            if "rpm" not in columns:
                self._conn.execute("ALTER TABLE api_keys ADD COLUMN rpm INTEGER")
                self._conn.execute("ALTER TABLE api_keys ADD COLUMN rpd INTEGER")
                self._conn.execute("ALTER TABLE api_keys ADD COLUMN default_model TEXT")
            self._conn.commit()

    def _query(self, sql: str, params: tuple | dict = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def _execute(self, sql: str, params: tuple | dict = ()) -> int:
        with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return cur.lastrowid or cur.rowcount

    def close(self) -> None:
        self._conn.close()

    # ---- virtual keys ---------------------------------------------------

    @staticmethod
    def _key_row(row: dict[str, Any]) -> dict[str, Any]:
        row = dict(row)
        row.pop("key_hash", None)
        row["models"] = json.loads(row["models"]) if row.get("models") else None
        row["revoked"] = bool(row["revoked"])
        return row

    def create_key(
        self, name: str, max_budget: float | None = None, models: list[str] | None = None,
        rpm: int | None = None, rpd: int | None = None, default_model: str | None = None,
    ) -> tuple[str, dict]:
        raw = KEY_PREFIX + secrets.token_urlsafe(24)
        preview = raw[:10] + "..." + raw[-4:]
        key_id = self._execute(
            """INSERT INTO api_keys (name, key_hash, key_preview, max_budget, models, rpm, rpd, default_model,
                                     created_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (name, hash_key(raw), preview, max_budget, json.dumps(models) if models else None, rpm, rpd,
             default_model, now_iso()),
        )
        return raw, self.get_key(key_id)

    def get_key(self, key_id: int) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM api_keys WHERE id = ?", (key_id,))
        return self._key_row(rows[0]) if rows else None

    def find_key(self, raw: str) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM api_keys WHERE key_hash = ?", (hash_key(raw),))
        return self._key_row(rows[0]) if rows else None

    def list_keys(self) -> list[dict[str, Any]]:
        return [self._key_row(r) for r in self._query("SELECT * FROM api_keys ORDER BY id DESC")]

    def revoke_key(self, key_id: int) -> bool:
        return self._execute("UPDATE api_keys SET revoked = 1 WHERE id = ?", (key_id,)) > 0

    def set_key_limits(self, key_id: int, rpm: int | None, rpd: int | None) -> bool:
        return self._execute("UPDATE api_keys SET rpm = ?, rpd = ? WHERE id = ?", (rpm, rpd, key_id)) > 0

    def recent_request_times(self, key_id: int, since: str) -> list[str]:
        rows = self._query("SELECT created_at FROM request_logs WHERE key_id = ? AND created_at > ? ORDER BY id",
                           (key_id, since))
        return [r["created_at"] for r in rows]

    def add_spend(self, key_id: int, cost: float) -> None:
        self._execute("UPDATE api_keys SET spend = spend + ? WHERE id = ?", (cost, key_id))

    # ---- request log -------------------------------------------------------

    def log_request(self, **fields: Any) -> int:
        fields.setdefault("created_at", now_iso())
        cols = ", ".join(fields)
        marks = ", ".join(f":{k}" for k in fields)
        return self._execute(f"INSERT INTO request_logs ({cols}) VALUES ({marks})", fields)

    def list_logs(
        self, limit: int = 50, offset: int = 0, model: str | None = None, status: str | None = None
    ) -> dict[str, Any]:
        where, params = [], {}
        if model:
            where.append("(model_requested = :model OR model_used = :model)")
            params["model"] = model
        if status:
            where.append("status = :status")
            params["status"] = status
        clause = ("WHERE " + " AND ".join(where)) if where else ""
        total = self._query(f"SELECT COUNT(*) AS n FROM request_logs {clause}", params)[0]["n"]
        rows = self._query(
            f"SELECT * FROM request_logs {clause} ORDER BY id DESC LIMIT :limit OFFSET :offset",
            {**params, "limit": limit, "offset": offset},
        )
        for r in rows:
            r["fallback_used"] = bool(r["fallback_used"])
            r["stream"] = bool(r["stream"])
            r["cached"] = bool(r["cached"])
        return {"total": total, "items": rows}

    def stats(self, days: int = 7) -> dict[str, Any]:
        since = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="seconds")
        p = {"since": since}
        totals = self._query(
            """SELECT COUNT(*) AS requests,
                      COALESCE(SUM(status = 'success'), 0) AS successes,
                      COALESCE(SUM(status = 'error'), 0) AS errors,
                      COALESCE(SUM(fallback_used), 0) AS fallbacks,
                      COALESCE(SUM(cost), 0) AS cost,
                      COALESCE(SUM(cached), 0) AS cached,
                      COALESCE(SUM(cache_saved), 0) AS cache_saved,
                      COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                      COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                      COALESCE(AVG(CASE WHEN status = 'success' AND NOT cached THEN latency_ms END), 0)
                          AS avg_latency_ms
               FROM request_logs WHERE created_at >= :since""",
            p,
        )[0]
        by_model = self._query(
            """SELECT COALESCE(model_used, model_requested) AS model, COUNT(*) AS requests,
                      SUM(cost) AS cost, SUM(prompt_tokens + completion_tokens) AS tokens,
                      SUM(status = 'error') AS errors
               FROM request_logs WHERE created_at >= :since
               GROUP BY 1 ORDER BY cost DESC, requests DESC""",
            p,
        )
        by_provider = self._query(
            """SELECT provider, COUNT(*) AS requests, SUM(cost) AS cost
               FROM request_logs WHERE created_at >= :since AND provider IS NOT NULL
               GROUP BY 1 ORDER BY cost DESC""",
            p,
        )
        by_key = self._query(
            """SELECT COALESCE(key_name, 'master') AS key_name, COUNT(*) AS requests, SUM(cost) AS cost
               FROM request_logs WHERE created_at >= :since
               GROUP BY 1 ORDER BY cost DESC""",
            p,
        )
        daily = {r["day"]: r for r in self._query(
            """SELECT substr(created_at, 1, 10) AS day, COUNT(*) AS requests,
                      SUM(status = 'error') AS errors, SUM(cost) AS cost
               FROM request_logs WHERE created_at >= :since GROUP BY 1""",
            p,
        )}
        today = datetime.now(UTC).date()
        by_day = []
        for i in range(days - 1, -1, -1):
            day = (today - timedelta(days=i)).isoformat()
            by_day.append(daily.get(day, {"day": day, "requests": 0, "errors": 0, "cost": 0.0}))
        return {
            "days": days,
            "totals": totals,
            "by_model": by_model,
            "by_provider": by_provider,
            "by_key": by_key,
            "by_day": by_day,
        }
