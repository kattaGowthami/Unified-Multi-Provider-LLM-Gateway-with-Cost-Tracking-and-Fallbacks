"""SQLite tables for the optimizer: progress per task type, comparisons, and an audit trail."""

from datetime import UTC, datetime, timedelta
from typing import Any

from ..database import Database, now_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS opt_segments (
    experiment     TEXT NOT NULL,
    segment        TEXT NOT NULL,
    fingerprint    TEXT NOT NULL,
    stage          INTEGER NOT NULL DEFAULT 0,
    status         TEXT NOT NULL DEFAULT 'active',
    ready          INTEGER NOT NULL DEFAULT 0,
    epoch          INTEGER NOT NULL DEFAULT 1,
    reason         TEXT,
    updated_at     TEXT NOT NULL,
    PRIMARY KEY (experiment, segment)
);
CREATE TABLE IF NOT EXISTS opt_pairs (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at         TEXT NOT NULL,
    experiment         TEXT NOT NULL,
    segment            TEXT NOT NULL,
    fingerprint        TEXT NOT NULL,
    epoch              INTEGER NOT NULL,
    served_by          TEXT NOT NULL,
    verdict            TEXT NOT NULL,
    method             TEXT NOT NULL,
    reason             TEXT,
    baseline_cost      REAL NOT NULL DEFAULT 0,
    candidate_cost     REAL NOT NULL DEFAULT 0,
    shadow_cost        REAL NOT NULL DEFAULT 0,
    judge_cost         REAL NOT NULL DEFAULT 0,
    baseline_ms        INTEGER,
    candidate_ms       INTEGER,
    prompt             TEXT,
    baseline_text      TEXT,
    candidate_text     TEXT,
    human_verdict      TEXT
);
CREATE INDEX IF NOT EXISTS idx_opt_pairs ON opt_pairs(experiment, segment, epoch);
CREATE TABLE IF NOT EXISTS opt_served (
    experiment  TEXT NOT NULL,
    segment     TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    requests    INTEGER NOT NULL DEFAULT 0,
    cost        REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (experiment, segment, fingerprint)
);
CREATE TABLE IF NOT EXISTS opt_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at  TEXT NOT NULL,
    experiment  TEXT NOT NULL,
    segment     TEXT NOT NULL,
    action      TEXT NOT NULL,
    from_share  REAL NOT NULL,
    to_share    REAL NOT NULL,
    reason      TEXT NOT NULL
);
"""

BOTH = "method NOT IN ('error', 'limit')"  # comparisons where both models answered


class Store:
    def __init__(self, db: Database):
        self.db = db
        with db._lock:
            db._conn.executescript(SCHEMA)
            db._conn.commit()

    # ---- progress ----------------------------------------------------------

    def segment(self, experiment: str, segment: str) -> dict[str, Any] | None:
        rows = self.db._query("SELECT * FROM opt_segments WHERE experiment=? AND segment=?", (experiment, segment))
        return rows[0] if rows else None

    def segments(self, experiment: str) -> list[dict[str, Any]]:
        return self.db._query("SELECT * FROM opt_segments WHERE experiment=? ORDER BY segment", (experiment,))

    def add_segment(self, experiment: str, segment: str, fingerprint: str) -> None:
        self.db._execute(
            "INSERT OR IGNORE INTO opt_segments (experiment, segment, fingerprint, updated_at) VALUES (?,?,?,?)",
            (experiment, segment, fingerprint, now_iso()),
        )

    def move(self, experiment: str, segment: str, **changes: Any) -> None:
        """Changes the state and starts a new round, so old comparisons no longer count."""
        changes["updated_at"] = now_iso()
        sets = ", ".join(f"{k} = :{k}" for k in changes)
        self.db._execute(
            f"UPDATE opt_segments SET {sets}, epoch = epoch + 1 WHERE experiment = :experiment AND segment = :segment",
            {**changes, "experiment": experiment, "segment": segment},
        )

    # ---- comparisons -------------------------------------------------------

    def add_pair(self, **fields: Any) -> int:
        fields.setdefault("created_at", now_iso())
        cols, marks = ", ".join(fields), ", ".join(f":{k}" for k in fields)
        return self.db._execute(f"INSERT INTO opt_pairs ({cols}) VALUES ({marks})", fields)

    def round_totals(self, experiment: str, segment: str, epoch: int) -> dict[str, Any]:
        """Counts for the current round. Costs only use pairs where both models answered."""
        return self.db._query(
            f"""SELECT COUNT(*) AS total,
                      COALESCE(SUM(verdict != 'unscored'), 0) AS scored,
                      COALESCE(SUM(verdict IN ('better', 'tie')), 0) AS passes,
                      COALESCE(SUM(CASE WHEN {BOTH} THEN baseline_cost END), 0) AS baseline_cost,
                      COALESCE(SUM(CASE WHEN {BOTH} THEN candidate_cost END), 0) AS candidate_cost
               FROM opt_pairs WHERE experiment=? AND segment=? AND epoch=? AND method != 'limit'""",
            (experiment, segment, epoch),
        )[0]

    def lifetime(self, experiment: str, segment: str, fingerprint: str) -> dict[str, Any]:
        key = (experiment, segment, fingerprint)
        row = self.db._query(
            f"""SELECT COUNT(*) AS pairs,
                      COALESCE(SUM(CASE WHEN {BOTH} THEN baseline_cost END), 0) AS baseline_cost,
                      COALESCE(SUM(CASE WHEN {BOTH} THEN candidate_cost END), 0) AS candidate_cost,
                      COALESCE(SUM(shadow_cost + judge_cost), 0) AS overhead,
                      COALESCE(AVG(CASE WHEN {BOTH} THEN baseline_cost END), 0)
                          AS baseline_avg,
                      AVG(CASE WHEN {BOTH} THEN baseline_ms END) AS baseline_ms,
                      AVG(CASE WHEN {BOTH} THEN candidate_ms END) AS candidate_ms
               FROM opt_pairs WHERE experiment=? AND segment=? AND fingerprint=?""", key)[0]
        served = self.db._query(
            "SELECT requests, cost FROM opt_served WHERE experiment=? AND segment=? AND fingerprint=?", key)
        row["served_requests"] = served[0]["requests"] if served else 0
        row["served_cost"] = served[0]["cost"] if served else 0.0
        return row

    def add_served(self, experiment: str, segment: str, fingerprint: str, cost: float) -> None:
        self.db._execute(
            """INSERT INTO opt_served (experiment, segment, fingerprint, requests, cost) VALUES (?,?,?,1,?)
               ON CONFLICT DO UPDATE SET requests = requests + 1, cost = cost + excluded.cost""",
            (experiment, segment, fingerprint, cost),
        )

    # ---- audit trail ---------------------------------------------------------

    def add_event(
        self, experiment: str, segment: str, action: str, from_share: float, to_share: float, reason: str
    ) -> None:
        self.db._execute(
            """INSERT INTO opt_events (created_at, experiment, segment, action, from_share, to_share, reason)
               VALUES (?,?,?,?,?,?,?)""",
            (now_iso(), experiment, segment, action, from_share, to_share, reason),
        )

    def events(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.db._query("SELECT * FROM opt_events ORDER BY id DESC LIMIT ?", (limit,))

    # ---- human review -----------------------------------------------------------

    def next_review(self) -> dict[str, Any] | None:
        rows = self.db._query(
            """SELECT * FROM opt_pairs WHERE human_verdict IS NULL AND prompt IS NOT NULL
               AND method = 'judge' AND verdict != 'unscored' ORDER BY RANDOM() LIMIT 1""")
        return rows[0] if rows else None

    def pair(self, pair_id: int) -> dict[str, Any] | None:
        rows = self.db._query("SELECT * FROM opt_pairs WHERE id=?", (pair_id,))
        return rows[0] if rows else None

    def set_human_verdict(self, pair_id: int, verdict: str) -> None:
        self.db._execute("UPDATE opt_pairs SET human_verdict=? WHERE id=?", (verdict, pair_id))

    def judge_agreement(self) -> dict[str, Any]:
        """How often people agree with the judge on pass/fail, and how often it let a bad answer through."""
        return self.db._query(
            """SELECT COUNT(*) AS reviewed,
                      COALESCE(SUM((verdict = 'worse') = (human_verdict = 'worse')), 0) AS agreed,
                      COALESCE(SUM(human_verdict = 'worse'), 0) AS human_fails,
                      COALESCE(SUM(human_verdict = 'worse' AND verdict != 'worse'), 0) AS missed_fails
               FROM opt_pairs WHERE human_verdict IS NOT NULL AND method = 'judge'""")[0]

    def purge_text(self, experiment: str, days: float) -> None:
        cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="seconds")
        self.db._execute(
            """UPDATE opt_pairs SET prompt=NULL, baseline_text=NULL, candidate_text=NULL, reason=NULL
               WHERE experiment=? AND created_at < ? AND prompt IS NOT NULL""", (experiment, cutoff))
