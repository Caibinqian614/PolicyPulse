"""Prepare online or verify the published V0 M1 snapshot offline."""

import argparse
import json

from src.data.m1_snapshot import load_active_snapshot, prepare_snapshot, verify_snapshot


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "verify"))
    args = parser.parse_args()

    try:
        if args.action == "prepare":
            folder, manifest = prepare_snapshot()
        else:
            folder, manifest = load_active_snapshot()
            verify_snapshot(folder, manifest)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"M1 验收失败：{error}\n")

    summary = {
        "status": "PASS",
        "snapshot_id": manifest["snapshot_id"],
        "snapshot_path": str(folder),
        "event_id": manifest["event_id"],
        "event_date": manifest["event_date"],
        "time_confidence": manifest["time_confidence"],
        "announcement_marker_at": manifest["time_evidence"]["announcement_marker_at"],
        "policy_paragraphs": manifest["policy_paragraphs"],
        "span": [manifest["span_start"], manifest["span_end"]],
        "required_span": [manifest["required_start"], manifest["required_end"]],
        "required_trading_days": manifest["required_trading_days"],
        "series": manifest["series"],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
