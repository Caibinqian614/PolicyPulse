"""Read the verified policy transcript from M1."""

import csv
from dataclasses import dataclass
from pathlib import Path

from src.data.m1_snapshot import load_active_snapshot, verify_snapshot


@dataclass(frozen=True)
class PolicyCase:
    event_id: str
    snapshot_id: str
    title: str
    doc_id: str
    source_url: str
    paragraphs: dict[str, str]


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
