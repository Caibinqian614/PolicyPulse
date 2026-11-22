"""Keep imported materials and their reviewed publication information together."""

from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import date, datetime, time
import hashlib
import json
from pathlib import Path
import re
import sqlite3

from src.data.policy_import import BEIJING, PolicyDraft, PublicationClue, Segment


CASES_DB = Path(__file__).resolve().parents[2] / "data" / "processed" / "v02_m6" / "cases.db"
SCHEMA = """
CREATE TABLE IF NOT EXISTS imported_cases (
    case_id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL,
    title TEXT NOT NULL,
    content_sha256 TEXT NOT NULL UNIQUE,
    raw_sha256 TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    source_name TEXT NOT NULL,
    source_url TEXT NOT NULL,
    final_url TEXT NOT NULL,
    segments TEXT NOT NULL,
    publication_clue TEXT NOT NULL,
    published_date TEXT NOT NULL,
    published_at TEXT NOT NULL,
    time_precision TEXT NOT NULL,
    time_evidence TEXT NOT NULL,
    saved_at TEXT NOT NULL,
    original BLOB NOT NULL
)
"""


@dataclass(frozen=True)
class ImportedCase:
    case_id: str
    doc_id: str
    title: str
    source_kind: str
    source_name: str
    source_url: str
    final_url: str
    segments: tuple[Segment, ...]
    clue: PublicationClue
    published_date: str
    published_at: str
    time_precision: str
    time_evidence: str


def _publication(day: str, clock: str) -> tuple[str, str, str]:
    day = day.strip()
    clock = clock.strip()
    if not day and not clock:
        return "", "", "unknown"
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            raise ValueError
        parsed_day = date.fromisoformat(day)
        if not clock:
            return day, "", "date"
        if not re.fullmatch(r"\d{2}:\d{2}(?::\d{2})?", clock):
            raise ValueError
        stamp = datetime.combine(parsed_day, time.fromisoformat(clock), tzinfo=BEIJING)
    except ValueError as error:
        raise ValueError("请填写有效的公开日期 YYYY-MM-DD。公开时间可留空或使用 HH:MM[:SS]。") from error
    return day, stamp.isoformat(timespec="seconds"), "datetime"


def save_imported_case(
    path: Path, draft: PolicyDraft, *, title: str, day: str, clock: str, evidence: str,
) -> tuple[str, bool]:
    title = title.strip()
    if not title or len(title) > 240:
        raise ValueError("需要填写 1 至 240 字的案例标题。")
    published_date, published_at, precision = _publication(day, clock)
    serialized = json.dumps([asdict(segment) for segment in draft.segments], ensure_ascii=False)
    content = json.dumps([segment.text for segment in draft.segments], ensure_ascii=False)
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    raw_digest = hashlib.sha256(draft.raw).hexdigest()
    case_id = f"case-{digest[:24]}"
    doc_id = f"doc-{raw_digest[:24]}"
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(SCHEMA)
        inserted = conn.execute(
            """INSERT INTO imported_cases (
                case_id, doc_id, title, content_sha256, raw_sha256, source_kind, source_name,
                source_url, final_url, segments, publication_clue, published_date, published_at,
                time_precision, time_evidence, saved_at, original
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(content_sha256) DO NOTHING""",
            (
                case_id, doc_id, title, digest, raw_digest, draft.source_kind, draft.source_name,
                draft.source_url, draft.final_url, serialized, json.dumps(asdict(draft.clue), ensure_ascii=False),
                published_date, published_at, precision, evidence.strip(),
                datetime.now(BEIJING).isoformat(timespec="seconds"), draft.raw,
            ),
        ).rowcount == 1
    return case_id, inserted


def list_imported_cases(path: Path) -> list[tuple[str, str]]:
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute("SELECT case_id, title FROM imported_cases ORDER BY saved_at DESC, case_id").fetchall()


def load_imported_case(path: Path, case_id: str) -> ImportedCase | None:
    if not path.is_file():
        return None
    with closing(sqlite3.connect(path)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            """SELECT case_id, doc_id, title, source_kind, source_name, source_url, final_url,
                segments, publication_clue, published_date, published_at, time_precision, time_evidence
                FROM imported_cases WHERE case_id = ?""",
            (case_id,),
        ).fetchone()
    if row is None:
        return None
    fields = dict(row)
    fields["clue"] = PublicationClue(**json.loads(fields.pop("publication_clue")))
    fields["segments"] = tuple(Segment(**item) for item in json.loads(fields["segments"]))
    return ImportedCase(**fields)
