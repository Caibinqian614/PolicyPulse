"""Link the current policy review to an immutable event-study run."""

import csv
import io
import json
from pathlib import Path

from config.settings import ESTIMATION_WINDOW, EVENT_WINDOW
from src.data.m1_snapshot import sha256
from src.data.policy_case import PolicyCase
from src.data.policy_store import AnalysisNotFound, PolicyStore
from src.market.event_study import DATE_RULE_VERSION, MODEL_VERSION
from src.policy.llm_client import ChatCompletionsClient, LLMConfig
from src.services.event_study_run import EXPORT_ROOT, run_active_study
from src.services.policy_analysis import analyze_policy, review_view, reviewed_industry_handoff


def load_case_analysis(store: PolicyStore, case: PolicyCase) -> dict | None:
    try:
        analysis = store.read_analysis(**case.version_filters)
    except AnalysisNotFound:
        return None
    return review_view(analysis)


def analyze_case(store: PolicyStore, case: PolicyCase) -> dict:
    config = LLMConfig.from_environment()
    return analyze_policy(
        store, case, ChatCompletionsClient(config).complete,
        source="live", provider=config.provider, model=config.model, endpoint=config.endpoint,
    )


def run_reviewed_study(
    store: PolicyStore, case: PolicyCase, analysis_id: str, industry_codes: list[str],
    output_root: Path = EXPORT_ROOT,
) -> tuple[Path, dict]:
    if case.snapshot_id is None:
        raise ValueError("该入口用于 V0 体验示例的行情快照。")
    analysis = review_view(store.read_analysis(analysis_id))
    handoff = reviewed_industry_handoff(analysis, case, industry_codes)
    return run_active_study(handoff["industry_codes"], output_root, reviewed_handoff=handoff)


def find_reviewed_result(handoff: dict, output_root: Path = EXPORT_ROOT) -> tuple[Path, dict] | None:
    """Restore only current results for the exact review and industry selection."""
    for folder in sorted(output_root.glob("v0m2-*")):
        try:
            result = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
            inputs = result["inputs"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if (
            isinstance(inputs, dict)
            and result.get("run_id") == folder.name
            and inputs.get("industry_selection") == "reviewed_policy"
            and inputs.get("policy_analysis_id") == handoff["analysis_id"]
            and inputs.get("policy_review_ids") == handoff["review_ids"]
            and inputs.get("industry_codes") == handoff["industry_codes"]
            and inputs.get("snapshot_id") == handoff["snapshot_id"]
            and inputs.get("event_id") == handoff["event_id"]
            and inputs.get("algorithm_version") == MODEL_VERSION
            and inputs.get("event_date_rule") == DATE_RULE_VERSION
            and inputs.get("estimation_window") == list(ESTIMATION_WINDOW)
            and inputs.get("event_window") == list(EVENT_WINDOW)
        ):
            return folder, result
    return None


def read_daily_rows(folder: Path, result: dict, industry_code: str) -> list[dict]:
    payload = (folder / "daily_results.csv").read_bytes()
    if sha256(payload) != result["daily_results_sha256"]:
        raise ValueError("逐日结果文件的校验值与运行清单不一致。")
    inputs = result["inputs"]
    rows = []
    with io.StringIO(payload.decode("utf-8"), newline="") as source:
        for row in csv.DictReader(source):
            if row["index_code"] != industry_code:
                continue
            if (
                row["run_id"] != result["run_id"]
                or row["snapshot_id"] != inputs["snapshot_id"]
                or row["event_id"] != inputs["event_id"]
            ):
                raise ValueError("逐日结果与运行的案例或快照版本不一致。")
            rows.append(row)
    offsets = [int(row["relative_day"]) for row in rows]
    first, last = inputs["event_window"]
    if offsets != list(range(first, last + 1)):
        raise ValueError("逐日结果与运行的事件窗口不一致。")
    return rows
