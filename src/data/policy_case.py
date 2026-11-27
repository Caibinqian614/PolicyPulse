"""Read the verified policy transcript from M1."""

import csv
from dataclasses import dataclass, field
from pathlib import Path

from src.data.imported_cases import ImportedCase
from src.data.m1_snapshot import load_active_snapshot, verify_snapshot


@dataclass(frozen=True)
class PolicyCase:
    event_id: str
    snapshot_id: str | None
    title: str
    doc_id: str
    source_url: str
    paragraphs: dict[str, str]
    pages: dict[str, int] = field(default_factory=dict)
    coverage_note: str = ""

    @property
    def version_filters(self) -> dict:
        if self.snapshot_id is None:
            return {"event_id": self.event_id, "document_version": self.doc_id}
        return {"event_id": self.event_id, "snapshot_id": self.snapshot_id}


def imported_policy_input(case: ImportedCase) -> PolicyCase:
    return PolicyCase(
        event_id=case.case_id, snapshot_id=None, title=case.title, doc_id=case.doc_id,
        source_url=case.final_url,
        paragraphs={segment.paragraph_id: segment.text for segment in case.segments},
        pages={segment.paragraph_id: segment.page_no for segment in case.segments if segment.page_no is not None},
        coverage_note=case.coverage_note,
    )


def read_active_policy_case() -> PolicyCase:
    folder, manifest = load_active_snapshot()
    verify_snapshot(folder, manifest)
    return read_policy_case(folder, manifest)


def read_policy_case(folder: Path, manifest: dict) -> PolicyCase:
    """Read policy paragraphs from an already verified M1 snapshot."""
    with (folder / "policy_segments.csv").open(encoding="utf-8", newline="") as transcript:
        rows = list(csv.DictReader(transcript))
    doc_ids = {row["doc_id"] for row in rows}
    paragraphs = {row["paragraph_id"]: row["text"] for row in rows}
    if (
        len(doc_ids) != 1
        or len(paragraphs) != len(rows)
        or len(rows) != manifest["policy_paragraphs"]
        or not all(paragraphs.values())
    ):
        raise ValueError("M1 政策段落清单不完整或存在重复。")
    return PolicyCase(
        event_id=manifest["event_id"],
        snapshot_id=manifest["snapshot_id"],
        title=manifest["event_title"],
        doc_id=doc_ids.pop(),
        source_url=manifest["time_evidence"]["transcript_url"],
        paragraphs=paragraphs,
    )
