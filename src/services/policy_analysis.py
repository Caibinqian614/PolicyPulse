"""Analyze policy evidence and expose reviewed candidates for handoff."""

from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import replace

from pydantic import ValidationError

from src.data.m1_snapshot import sha256
from src.data.policy_case import PolicyCase
from src.data.policy_store import PolicyStore, canonical_json
from src.policy.llm_client import MAX_TOKENS, TEMPERATURE, Completion, LLMError
from src.policy.prompts import (
    DICTIONARY_VERSION, IMPORTED_DICTIONARY_VERSION, IMPORTED_PROMPT_VERSION, IMPORTED_SCHEMA_VERSION,
    PROMPT_VERSION, build_messages,
)
from src.policy.schemas import (
    IMPORTED_INDUSTRIES, INDUSTRIES, SCHEMA_VERSION, ImportedIndustryHypothesis, IndustryHypothesis,
    normalize_quote, validate_evidence, validate_stage,
)


Complete = Callable[[str, list[dict[str, str]]], Completion]
DOCUMENT_CHUNK_CHARS = 12_000
FACT_FIELDS = ("policy_objectives", "policy_tools", "target_entities", "conditions")


def _policy_chunks(case: PolicyCase) -> Iterator[PolicyCase]:
    if case.snapshot_id is not None:
        yield case
        return

    paragraphs: dict[str, str] = {}
    size = 0
    for paragraph_id, text in case.paragraphs.items():
        if paragraphs and size + len(text) > DOCUMENT_CHUNK_CHARS:
            yield replace(case, paragraphs=paragraphs)
            paragraphs, size = {}, 0
        while len(text) > DOCUMENT_CHUNK_CHARS:
            # Retain the original paragraph ID even if one paragraph spans multiple requests.
            end = max(text.rfind(char, DOCUMENT_CHUNK_CHARS // 2, DOCUMENT_CHUNK_CHARS) for char in "。！？. ")
            cut = end + 1 if end >= 0 else DOCUMENT_CHUNK_CHARS
            yield replace(case, paragraphs={paragraph_id: text[:cut]})
            text = text[cut:]
        if text.strip():
            paragraphs[paragraph_id] = text
            size += len(text)
    if paragraphs:
        yield replace(case, paragraphs=paragraphs)


def _unique(items, key) -> list:
    values = {}
    for item in items:
        values.setdefault(key(item), item)
    return list(values.values())


def _merge_extractions(parts: list[dict]) -> dict:
    if len(parts) == 1:
        return parts[0]
    categories = Counter(part["event_type"] for part in parts if part["event_type"] != "other")
    return {
        "event_type": categories.most_common(1)[0][0] if categories else "other",
        **{
            field: _unique((fact for part in parts for fact in part[field]), lambda fact: normalize_quote(fact["text"]))
            for field in FACT_FIELDS
        },
        "uncertainties": _unique((item for part in parts for item in part["uncertainties"]), normalize_quote),
    }


def _matches_case(analysis: dict, case: PolicyCase) -> bool:
    return all(analysis.get(key) == value for key, value in case.version_filters.items())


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
    imported = case.snapshot_id is None
    context = {
        "source": source,
        "provider": provider,
        "requested_model": model,
        **case.version_filters,
        "prompt_version": IMPORTED_PROMPT_VERSION if imported else PROMPT_VERSION,
        "schema_version": IMPORTED_SCHEMA_VERSION if imported else SCHEMA_VERSION,
        "dictionary_version": IMPORTED_DICTIONARY_VERSION if imported else DICTIONARY_VERSION,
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
    stage_ids = []
    extractions = []
    candidates = []
    for chunk in _policy_chunks(case):
        extract_id, extraction = _run_stage(
            store, chunk, "extract", source, complete, provider, model, endpoint, None, refresh
        )
        map_id, mapping = _run_stage(
            store, chunk, "map", source, complete, provider, model, endpoint, extraction, refresh
        )
        stage_ids.extend((extract_id, map_id))
        extractions.append(extraction)
        candidates.extend(mapping["industry_hypotheses"])

    if not stage_ids:
        raise ValueError("材料没有可分析的政策正文。")
    imported = case.snapshot_id is None
    if imported:
        fingerprint = _fingerprint({"stage_ids": stage_ids})
        analysis_id = "m7-" + fingerprint[:16]
        candidates = _unique(candidates, lambda item: (item["industry_code"], normalize_quote(item["mechanism"])))
    else:
        fingerprint = _fingerprint({"extract_id": stage_ids[0], "map_id": stage_ids[1]})
        analysis_id = "v0m3-" + fingerprint[:16]

    analysis = {
        "analysis_id": analysis_id,
        "source": source,
        **case.version_filters,
        "event_title": case.title,
        "source_url": case.source_url,
        "paragraph_count": len(case.paragraphs),
        "extraction": _merge_extractions(extractions),
        "hypotheses": [
            {"hypothesis_id": f"H{index:03d}", "candidate": hypothesis}
            for index, hypothesis in enumerate(candidates, 1)
        ],
    }
    if imported:
        analysis["chunk_count"] = len(extractions)
        analysis["stage_ids"] = stage_ids
    store.save_analysis(analysis, stage_ids[0], stage_ids[1])
    return review_view(store.read_analysis(analysis_id))


def review_view(analysis: dict) -> dict:
    latest = {record["hypothesis_id"]: record for record in analysis["reviews"]}
    industries = IMPORTED_INDUSTRIES if analysis.get("document_version") else INDUSTRIES
    for hypothesis in analysis["hypotheses"]:
        review = latest.get(hypothesis["hypothesis_id"])
        effective = hypothesis["candidate"] if review is None else review["after"]
        hypothesis["effective"] = effective
        hypothesis["industry_name"] = industries[effective["industry_code"]]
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
    if not _matches_case(analysis, case):
        raise ValueError("复核需要对应分析所属的案例与材料版本。")
    if action == "edited":
        if edited is None:
            raise ValueError("编辑复核需要完整的行业假设 JSON。")
        schema = ImportedIndustryHypothesis if case.snapshot_id is None else IndustryHypothesis
        replacement = schema.model_validate(edited)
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
    if not _matches_case(analysis, case):
        raise ValueError("政策分析与当前案例或材料版本不一致。")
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
        **case.version_filters,
        "analysis_id": analysis["analysis_id"],
        "industry_codes": sorted(selected),
        "review_ids": sorted(
            item["review_id"] for item in accepted if item["effective"]["industry_code"] in selected
        ),
    }
