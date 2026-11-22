"""Analyze and review policy hypotheses for V0 M3."""

import argparse
import json
import sqlite3
from pathlib import Path

from src.data.policy_case import read_active_policy_case
from src.data.policy_store import PolicyStore
from src.policy.llm_client import ChatCompletionsClient, LLMConfig
from src.policy.local_fixture import FIXTURE_VERSION, fixture_complete
from src.services.policy_analysis import (
    analyze_policy,
    review_hypothesis,
    review_view,
    reviewed_industry_handoff,
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    analyze = commands.add_parser("analyze", help="call the configured live model")
    analyze.add_argument("--refresh", action="store_true", help="bypass the cache and issue fresh requests")
    commands.add_parser("demo", help="replay hand-authored fixture responses offline")
    show = commands.add_parser("show", help="show an analysis and its review history")
    show.add_argument("--analysis-id", help="defaults to the latest live analysis")
    review = commands.add_parser("review", help="approve, edit or reject one candidate")
    review.add_argument("--analysis-id", required=True)
    review.add_argument("--hypothesis-id", required=True)
    review.add_argument("--decision", choices=("approved", "edited", "rejected"), required=True)
    review.add_argument("--reviewer", required=True)
    review.add_argument("--reason", required=True)
    review.add_argument("--edit-file", type=Path, help="UTF-8 JSON with the complete edited candidate")
    handoff = commands.add_parser("handoff", help="list approved, live industry codes for M2")
    handoff.add_argument("--analysis-id", help="defaults to the latest live analysis")
    args = parser.parse_args()

    try:
        result = execute(args)
    except (OSError, ValueError, KeyError, RuntimeError, sqlite3.Error) as error:
        parser.exit(1, f"M3 操作失败：{error}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


def execute(args: argparse.Namespace) -> dict:
    config = LLMConfig.from_environment() if args.action == "analyze" else None
    store = PolicyStore()
    if args.action == "show":
        return review_view(store.read_analysis(args.analysis_id))

    case = read_active_policy_case()
    if args.action == "analyze":
        return analyze_policy(
            store, case, ChatCompletionsClient(config).complete,
            source="live", provider=config.provider, model=config.model,
            endpoint=config.endpoint, refresh=args.refresh,
        )
    if args.action == "demo":
        return analyze_policy(
            store, case, lambda stage, messages: fixture_complete(case, stage),
            source="fixture", provider="local-fixture", model=FIXTURE_VERSION,
        )
    if args.action == "review":
        edited = None
        if args.edit_file is not None:
            edited = json.loads(args.edit_file.read_text(encoding="utf-8-sig"))
            if not isinstance(edited, dict):
                raise ValueError("修改文件须是一个行业假设 JSON 对象。")
        return review_hypothesis(
            store, case, args.analysis_id, args.hypothesis_id, args.decision,
            args.reviewer, args.reason, edited,
        )
    return reviewed_industry_handoff(review_view(store.read_analysis(args.analysis_id)), case)


if __name__ == "__main__":
    main()
