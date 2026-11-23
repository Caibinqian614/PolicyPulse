"""SQLite persistence for model attempts, selected analyses and review history."""

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


DB_PATH = Path(__file__).resolve().parents[2] / "data" / "processed" / "v0_m3" / "policy.db"
IMPORTED_POLICY_DB = DB_PATH.parents[1] / "v02_m7" / "policy.db"
SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_runs (
    llm_run_id TEXT PRIMARY KEY,
    input_hash TEXT NOT NULL,
    source TEXT NOT NULL CHECK(source IN ('live', 'fixture')),
    stage TEXT NOT NULL CHECK(stage IN ('extract', 'map')),
    status TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    result_json TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS matching_stage_runs
    ON llm_runs (input_hash, source, stage, status);
CREATE TABLE IF NOT EXISTS policy_analyses (
    analysis_id TEXT PRIMARY KEY,
    source TEXT NOT NULL CHECK(source IN ('live', 'fixture')),
    extract_id TEXT NOT NULL REFERENCES llm_runs(llm_run_id),
    map_id TEXT NOT NULL REFERENCES llm_runs(llm_run_id),
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS review_records (
    review_id INTEGER PRIMARY KEY,
    analysis_id TEXT NOT NULL REFERENCES policy_analyses(analysis_id),
    hypothesis_id TEXT NOT NULL,
    action TEXT NOT NULL CHECK(action IN ('approved', 'edited', 'rejected')),
    reviewer TEXT NOT NULL,
    reason TEXT NOT NULL,
    before_json TEXT NOT NULL,
    after_json TEXT NOT NULL,
    reviewed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS reviews_by_analysis ON review_records (analysis_id, review_id);
"""


def canonical_json(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class AnalysisNotFound(ValueError):
    """No saved policy analysis matches the requested case or ID."""


class PolicyStore:
    def __init__(self, path: Path = DB_PATH, *, read_only: bool = False):
        self.path = path
        self.read_only = read_only
        if not read_only:
            path.parent.mkdir(parents=True, exist_ok=True)
            with self.connect() as connection:
                connection.executescript(SCHEMA)

    @contextmanager
    def connect(self):
        connection = (
            sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True)
            if self.read_only else sqlite3.connect(self.path)
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def record_attempt(
        self, input_hash: str, source: str, stage: str, status: str,
        metadata: dict, result: dict | None = None,
    ) -> str:
        run_id = uuid4().hex
        with self.connect() as connection:
            connection.execute(
                "INSERT INTO llm_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (run_id, input_hash, source, stage, status, canonical_json(metadata),
                 canonical_json(result) if result is not None else None, utc_now()),
            )
        return run_id

    def cached_stage(self, input_hash: str, source: str, stage: str) -> tuple[str, dict] | None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT llm_run_id, result_json FROM llm_runs "
                "WHERE input_hash = ? AND source = ? AND stage = ? AND status = 'succeeded' "
                "ORDER BY rowid DESC LIMIT 1",
                (input_hash, source, stage),
            ).fetchone()
        if row is not None:
            return row["llm_run_id"], json.loads(row["result_json"])
        return None

    def save_analysis(self, analysis: dict, extract_id: str, map_id: str) -> None:
        with self.connect() as connection:
            connection.execute(
                "INSERT INTO policy_analyses VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(analysis_id) DO NOTHING",
                (analysis["analysis_id"], analysis["source"], extract_id, map_id,
                 canonical_json(analysis), utc_now()),
            )

    def read_analysis(
        self, analysis_id: str | None = None, *, snapshot_id: str | None = None,
        event_id: str | None = None, document_version: str | None = None,
    ) -> dict:
        with self.connect() as connection:
            if analysis_id is None:
                row = connection.execute(
                    "SELECT * FROM policy_analyses WHERE source = 'live' "
                    "AND (? IS NULL OR json_extract(payload_json, '$.snapshot_id') = ?) "
                    "AND (? IS NULL OR json_extract(payload_json, '$.event_id') = ?) "
                    "AND (? IS NULL OR json_extract(payload_json, '$.document_version') = ?) "
                    "ORDER BY rowid DESC LIMIT 1",
                    (snapshot_id, snapshot_id, event_id, event_id, document_version, document_version),
                ).fetchone()
            else:
                row = connection.execute(
                    "SELECT * FROM policy_analyses WHERE analysis_id = ?", (analysis_id,)
                ).fetchone()
            if row is None:
                raise AnalysisNotFound("找不到对应分析。查看本地演练时请指定其分析 ID。")
            result = json.loads(row["payload_json"])
            stage_ids = result.get("stage_ids", [row["extract_id"], row["map_id"]])
            placeholders = ",".join("?" for _ in stage_ids)
            stages = connection.execute(
                "SELECT llm_run_id, stage, metadata_json, created_at "
                f"FROM llm_runs WHERE llm_run_id IN ({placeholders}) ORDER BY rowid",
                stage_ids,
            ).fetchall()
            reviews = connection.execute(
                "SELECT * FROM review_records WHERE analysis_id = ? ORDER BY review_id",
                (row["analysis_id"],),
            ).fetchall()

        result["created_at"] = row["created_at"]
        result["stage_runs"] = [
            {"llm_run_id": stage["llm_run_id"], "stage": stage["stage"], "created_at": stage["created_at"],
             **json.loads(stage["metadata_json"])}
            for stage in stages
        ]
        result["reviews"] = [
            {"review_id": review["review_id"], "hypothesis_id": review["hypothesis_id"],
             "reviewer": review["reviewer"], "action": review["action"], "reason": review["reason"],
             "reviewed_at": review["reviewed_at"], "before": json.loads(review["before_json"]),
             "after": json.loads(review["after_json"])}
            for review in reviews
        ]
        return result

    def add_review(
        self, analysis_id: str, hypothesis_id: str, action: str,
        reviewer: str, reason: str, edited: dict | None,
    ) -> int:
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            analysis = connection.execute(
                "SELECT payload_json FROM policy_analyses WHERE analysis_id = ?", (analysis_id,)
            ).fetchone()
            if analysis is None:
                raise ValueError("找不到指定分析。")
            candidate = next(
                (item["candidate"] for item in json.loads(analysis["payload_json"])["hypotheses"]
                 if item["hypothesis_id"] == hypothesis_id),
                None,
            )
            if candidate is None:
                raise ValueError("该行业假设不属于指定分析。")
            latest = connection.execute(
                "SELECT after_json FROM review_records WHERE analysis_id = ? AND hypothesis_id = ? "
                "ORDER BY review_id DESC LIMIT 1",
                (analysis_id, hypothesis_id),
            ).fetchone()
            before = latest["after_json"] if latest else canonical_json(candidate)
            after = canonical_json(edited) if edited is not None else before
            cursor = connection.execute(
                "INSERT INTO review_records "
                "(analysis_id, hypothesis_id, action, reviewer, reason, before_json, after_json, reviewed_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (analysis_id, hypothesis_id, action, reviewer, reason, before, after, utc_now()),
            )
            return cursor.lastrowid
