"""Report offline model-evaluation counts using existing local case archives."""

from argparse import ArgumentParser
from pathlib import Path
import json
import sqlite3
import sys

from pydantic import TypeAdapter

from src.services.model_evaluation import Baseline, Corpus, Judgments, evaluate


ROOT = Path(__file__).resolve().parents[1]


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--archive-root", type=Path, default=ROOT, help="Workspace containing data/processed")
    parser.add_argument("--corpus", type=Path, default=ROOT / "evaluation" / "pilot.json")
    parser.add_argument("--baseline", type=Path, help="A-group predictions keyed by event ID")
    parser.add_argument("--judgments", type=Path, help="Evidence and mechanism judgments keyed by event ID and A/B")
    parser.add_argument("--output", type=Path, help="New JSON report file, or stdout if omitted")
    args = parser.parse_args(argv)

    try:
        corpus = Corpus.model_validate_json(args.corpus.read_bytes())
        baselines = TypeAdapter(dict[str, Baseline]).validate_json(args.baseline.read_bytes()) if args.baseline else {}
        judgments = (TypeAdapter(dict[str, dict[str, Judgments]]).validate_json(args.judgments.read_bytes())
                     if args.judgments else {})
        report = evaluate(corpus, args.archive_root, baselines, judgments)
        body = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        if args.output:
            if args.output.suffix.lower() != ".json":
                raise ValueError("评价输出文件扩展名应为 .json。")
            with args.output.open("x", encoding="utf-8") as file:
                file.write(body)
            print(f"A={report['groups']['A']['scored']} B={report['groups']['B']['scored']} paired={report['paired']['samples']}")
        else:
            sys.stdout.write(body)
        return 0 if report["groups"]["B"]["scored"] == len(corpus.samples) else 2
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as error:
        print(f"评价失败：{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
