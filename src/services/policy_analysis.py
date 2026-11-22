"""Orchestrate V0 M3 and expose only reviewed candidates for handoff."""

from collections.abc import Callable

from pydantic import ValidationError

from src.data.m1_snapshot import sha256
from src.data.policy_case import PolicyCase
from src.data.policy_store import PolicyStore, canonical_json
from src.policy.llm_client import MAX_TOKENS, TEMPERATURE, Completion, LLMError
from src.policy.prompts import DICTIONARY_VERSION, PROMPT_VERSION, build_messages
from src.policy.schemas import INDUSTRIES, SCHEMA_VERSION, IndustryHypothesis, validate_evidence, validate_stage


Complete = Callable[[str, list[dict[str, str]]], Completion]


def _fingerprint(payload: dict) -> str:
    return sha256(canonical_json(payload).encode("utf-8"))


def _validation_detail(error: ValueError) -> str:
    if isinstance(error, ValidationError):
        return "、".join(
            f"{'.'.join(map(str, item['loc'])) or 'JSON'} ({item['type']})"
            for item in error.errors(include_input=False, include_url=False, include_context=False)[:5]
        )
    return str(error)


def _run_stage(
    store: PolicyStore,
    case: PolicyCase,
    stage: str,
    source: str,
    complete: Complete,
    provider: str,
    model: str,
    endpoint: str,
    extraction: dict | None,
    refresh: bool,
) -> tuple[str, dict]:
    messages = build_messages(stage, case, extraction)
    context = {
        "source": source,
        "provider": provider,
        "requested_model": model,
        "event_id": case.event_id,
        "snapshot_id": case.snapshot_id,
        "prompt_version": PROMPT_VERSION,
        "schema_version": SCHEMA_VERSION,
        "dictionary_version": DICTIONARY_VERSION,
        "temperature": TEMPERATURE,
        "max_tokens": MAX_TOKENS,
    }
    input_hash = _fingerprint({**context, "endpoint": endpoint, "stage": stage, "messages": messages})
    if not refresh:
        cached = store.cached_stage(input_hash, source, stage)
        if cached is not None:
            return cached

    request_messages = messages
    for attempt in (1, 2):
        metadata = {**context, "attempt": attempt, "input_hash": input_hash}
        try:
            completion = complete(stage, request_messages)
        except LLMError as error:
            store.record_attempt(input_hash, source, stage, "failed", {**metadata, "error": str(error)})
            if attempt == 2 or not error.retryable:
                raise RuntimeError(f"{stage} 阶段失败，已记录调用状态。{error}") from None
            continue

        metadata.update(
            request_id=completion.request_id, returned_model=completion.returned_model,
            finish_reason=completion.finish_reason, usage=completion.usage, elapsed_ms=completion.elapsed_ms,
        )
        try:
            if completion.finish_reason == "length":
                raise ValueError("JSON 输出被截断，请缩短条目文字。")
            result = validate_stage(stage, completion.content, case)
        except ValueError as error:
            detail = _validation_detail(error)
            store.record_attempt(input_hash, source, stage, "invalid", {**metadata, "error": detail})
            if attempt == 2:
                raise RuntimeError(f"{stage} 阶段两次未通过校验。{detail}") from None
            request_messages = [
                *messages, {"role": "user", "content": f"上次输出未通过校验：{detail}。请返回修正后的完整 JSON。"},
            ]
            continue
        run_id = store.record_attempt(input_hash, source, stage, "succeeded", metadata, result)
        return run_id, result

    raise RuntimeError(f"{stage} 阶段未返回结果。")


def analyze_policy(
    store: PolicyStore, case: PolicyCase, complete: Complete,
    *, source: str, provider: str, model: str, endpoint: str = "", refresh: bool = False,
) -> dict:
    extract_id, extraction = _run_stage(
        store, case, "extract", source, complete, provider, model, endpoint, None, refresh
    )
    map_id, mapping = _run_stage(
        store, case, "map", source, complete, provider, model, endpoint, extraction, refresh
    )
    analysis_id = "v0m3-" + _fingerprint({"extract_id": extract_id, "map_id": map_id})[:16]
    analysis = {
        "analysis_id": analysis_id,
        "source": source,
        "event_id": case.event_id,
        "event_title": case.title,
        "snapshot_id": case.snapshot_id,
        "source_url": case.source_url,
        "paragraph_count": len(case.paragraphs),
        "extraction": extraction,
        "hypotheses": [
            {"hypothesis_id": f"H{index:03d}", "candidate": hypothesis}
            for index, hypothesis in enumerate(mapping["industry_hypotheses"], 1)
        ],
    }
    store.save_analysis(analysis, extract_id, map_id)
    return review_view(store.read_analysis(analysis_id))


def review_view(analysis: dict) -> dict:
    latest = {record["hypothesis_id"]: record for record in analysis["reviews"]}
    for hypothesis in analysis["hypotheses"]:
        review = latest.get(hypothesis["hypothesis_id"])
        effective = hypothesis["candidate"] if review is None else review["after"]
        hypothesis["effective"] = effective
        hypothesis["industry_name"] = INDUSTRIES[effective["industry_code"]]
        hypothesis["review_status"] = "pending" if review is None else review["action"]
        hypothesis["review_id"] = None if review is None else review["review_id"]
    return analysis


def review_hypothesis(
    store: PolicyStore, case: PolicyCase, analysis_id: str, hypothesis_id: str,
    action: str, reviewer: str, reason: str, edited: dict | None = None,
) -> dict:
    if action not in {"approved", "edited", "rejected"}:
        raise ValueError("复核动作须为 approved、edited 或 rejected。")
    if not reviewer.strip() or not reason.strip():
        raise ValueError("复核人和理由不能为空。")
    analysis = store.read_analysis(analysis_id)
    if analysis["snapshot_id"] != case.snapshot_id or analysis["event_id"] != case.event_id:
        raise ValueError("分析源快照已变更，复核需要对应原始快照。")
    if action == "edited":
        if edited is None:
            raise ValueError("编辑复核需要完整的行业假设 JSON。")
        replacement = IndustryHypothesis.model_validate(edited)
        validate_evidence(replacement.evidence, case)
        edited = replacement.model_dump()
    elif edited is not None:
        raise ValueError("只有 edited 动作可以提交修改后的行业假设。")

    store.add_review(analysis_id, hypothesis_id, action, reviewer.strip(), reason.strip(), edited)
    return review_view(store.read_analysis(analysis_id))


def reviewed_industry_handoff(
    analysis: dict, case: PolicyCase, industry_codes: list[str] | None = None
) -> dict:
    if analysis["source"] != "live":
        raise ValueError("本地演练的候选与复核记录仅用于验收，不能交给 M2。")
    if analysis["snapshot_id"] != case.snapshot_id or analysis["event_id"] != case.event_id:
        raise ValueError("政策分析与当前 M1 快照不一致。")
    accepted = [
        item for item in analysis["hypotheses"] if item["review_status"] in {"approved", "edited"}
    ]
    allowed = {item["effective"]["industry_code"] for item in accepted}
    if not allowed:
        raise ValueError("当前分析尚无已确认的行业假设。")
    selected = allowed if industry_codes is None else set(industry_codes)
    if not selected or not selected.issubset(allowed):
        raise ValueError("请选择本分析中已确认的行业。")
    return {
        "event_id": analysis["event_id"],
        "snapshot_id": analysis["snapshot_id"],
        "analysis_id": analysis["analysis_id"],
        "industry_codes": sorted(selected),
        "review_ids": sorted(
            item["review_id"] for item in accepted if item["effective"]["industry_code"] in selected
        ),
    }
