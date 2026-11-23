"""Evaluate saved policy-model drafts against versioned, source-based labels."""

from pathlib import Path
from typing import Annotated, Literal
import re
import unicodedata

from pydantic import Field, StringConstraints

from src.data.imported_cases import load_imported_case
from src.data.m1_snapshot import json_bytes, read_snapshot, sha256, verify_snapshot
from src.data.policy_case import PolicyCase, imported_policy_input, read_policy_case
from src.data.policy_store import AnalysisNotFound, PolicyStore
from src.policy.schemas import EventType, Evidence, IMPORTED_INDUSTRIES, INDUSTRIES, StrictModel, validate_evidence


Token = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Code = Annotated[str, StringConstraints(pattern=r"^[0-9]{6}$")]
Paragraph = Annotated[str, StringConstraints(pattern=r"^P[0-9]{3,}$")]


class Label(StrictModel):
    label: Token
    paragraph_id: Paragraph
    aliases: list[Annotated[list[Token], Field(min_length=1)]] = Field(min_length=1)


class Sample(StrictModel):
    event_id: Token
    doc_id: Token
    snapshot_id: Annotated[str, StringConstraints(pattern=r"^v0m1-[0-9a-f]{16}$")] | None
    analysis_id: Token
    split: Literal["pilot", "development", "test"]
    event_type: EventType
    type_paragraph_id: Paragraph
    tools: list[Label]
    targets: list[Label]
    industries: dict[Code, Paragraph]


class Corpus(StrictModel):
    version: Token
    samples: list[Sample] = Field(min_length=1)


class Claim(StrictModel):
    text: Token
    evidence: list[Evidence] = Field(default_factory=list)


class Hypothesis(Claim):
    industry_code: Code


class Prediction(StrictModel):
    event_type: EventType | None = None
    tools: list[Claim] = Field(default_factory=list)
    targets: list[Claim] = Field(default_factory=list)
    other_facts: list[Claim] = Field(default_factory=list)
    industries: list[Hypothesis] = Field(default_factory=list)


class Baseline(StrictModel):
    input_sha256: Digest
    provider: Token
    model: Token
    raw_output: str
    prediction: Prediction | None
    calls: int = Field(ge=1)
    total_tokens: int | None = Field(default=None, ge=0)
    elapsed_ms: int | None = Field(default=None, ge=0)


class Judgments(StrictModel):
    reviewer: Token
    prediction_sha256: Digest
    evidence_support: dict[Token, bool]
    mechanism_quality: dict[Token, Annotated[int, Field(ge=0, le=2)]]


def _unique(items: list[str], label: str) -> None:
    if len(set(items)) != len(items):
        raise ValueError(f"{label}存在重复。")


def _read_case(archive: Path, sample: Sample) -> tuple[PolicyCase, Path]:
    processed = archive / "data" / "processed"
    if sample.snapshot_id is None:
        case = load_imported_case(processed / "v02_m6" / "cases.db", sample.event_id)
        if case is None:
            raise FileNotFoundError("缺少对应的导入案例或案例库。")
        return imported_policy_input(case), processed / "v02_m7" / "policy.db"
    folder, manifest = read_snapshot(processed / "v0_m1", sample.snapshot_id)
    verify_snapshot(folder, manifest)
    return read_policy_case(folder, manifest), processed / "v0_m3" / "policy.db"


def _validate_labels(case: PolicyCase, sample: Sample) -> None:
    if (case.event_id, case.doc_id, case.snapshot_id) != (sample.event_id, sample.doc_id, sample.snapshot_id):
        raise ValueError(f"{sample.event_id} 的标注与归档材料版本不符。")
    for labels in (sample.tools, sample.targets):
        _unique([item.label for item in labels], "人工标签")
    paragraphs = {sample.type_paragraph_id, *sample.industries.values(),
                  *(item.paragraph_id for item in (*sample.tools, *sample.targets))}
    allowed = INDUSTRIES if case.snapshot_id else IMPORTED_INDUSTRIES
    if paragraphs.difference(case.paragraphs) or set(sample.industries).difference(allowed):
        raise ValueError(f"{sample.event_id} 的标注引用了不存在的段落或字典外行业。")


def _read_prediction(analysis: dict, case: PolicyCase) -> tuple[Prediction, dict]:
    if analysis["source"] != "live" or any(analysis.get(k) != v for k, v in case.version_filters.items()):
        raise ValueError("要求与当前材料绑定的真实模型原始候选。")
    extraction = analysis["extraction"]
    prediction = Prediction(
        event_type=extraction["event_type"], tools=extraction["policy_tools"], targets=extraction["target_entities"],
        other_facts=[*extraction["policy_objectives"], *extraction["conditions"]],
        industries=[{
            "text": row["candidate"]["mechanism"], "industry_code": row["candidate"]["industry_code"],
            "evidence": row["candidate"]["evidence"],
        } for row in analysis["hypotheses"]],
    )
    stage_keys = ("stage", "llm_run_id", "provider", "requested_model", "returned_model",
                  "elapsed_ms", "usage", "prompt_version", "schema_version", "dictionary_version")
    stages = [{key: row.get(key) for key in stage_keys} for row in analysis["stage_runs"]]
    if {row["stage"] for row in stages} != {"extract", "map"}:
        raise ValueError("归档模型阶段不完整。")
    elapsed = [row["elapsed_ms"] for row in stages]
    tokens = [(row["usage"] or {}).get("total_tokens") for row in stages]
    return prediction, {"analysis_id": analysis["analysis_id"], "stages": stages,
                        "successful_stages": len(stages),
                        "saved_stage_elapsed_ms": sum(elapsed) if None not in elapsed else None,
                        "saved_stage_total_tokens": sum(tokens) if None not in tokens else None}


def _contains_alias(label: Label, claim: Claim) -> bool:
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", claim.text)).casefold()
    return any(all(unicodedata.normalize("NFKC", token).casefold() in text for token in group)
               for group in label.aliases)


def _matched(labels: list[Label], claims: list[Claim]) -> dict:
    matched = [label.label for label in labels if any(_contains_alias(label, claim) for claim in claims)]
    missed = [label.label for label in labels if label.label not in matched]
    return {"matched": matched, "missed": missed}


def _exists(ref: Evidence, case: PolicyCase) -> bool:
    try:
        validate_evidence([ref], case)
    except ValueError:
        return False
    return True


def score_prediction(sample: Sample, case: PolicyCase, prediction: Prediction, judgment: Judgments | None) -> dict:
    output_hash = sha256(json_bytes(prediction.model_dump()))
    claims = {f"{kind}:{i}": claim for kind in ("tools", "targets", "other_facts", "industries")
              for i, claim in enumerate(getattr(prediction, kind), 1)}
    mapping_keys = {key for key in claims if key.startswith("industries:")}
    checks = {key: {
        "text": claim.text,
        "evidence": [{**ref.model_dump(), "exists": _exists(ref, case)} for ref in claim.evidence],
    } for key, claim in claims.items()}
    refs = [ref for item in checks.values() for ref in item["evidence"]]
    manual = None
    if judgment:
        if (judgment.prediction_sha256 != output_hash or judgment.evidence_support.keys() != claims.keys()
                or judgment.mechanism_quality.keys() != mapping_keys):
            raise ValueError("人工评分必须绑定原始预测哈希并覆盖全部断言和行业机制。")
        if any(supported and not any(ref["exists"] for ref in checks[key]["evidence"])
               for key, supported in judgment.evidence_support.items()):
            raise ValueError("判为有依据的断言需要至少一条可定位的原文引文。")
        manual = judgment.model_dump()

    expected = set(sample.industries)
    found = {item.industry_code for item in prediction.industries}
    return {
        "prediction_sha256": output_hash,
        "event_type": {"expected": sample.event_type, "predicted": prediction.event_type,
                       "match": prediction.event_type == sample.event_type},
        "tools": _matched(sample.tools, prediction.tools), "targets": _matched(sample.targets, prediction.targets),
        "industries": {"tp": sorted(expected & found), "fp": sorted(found - expected), "fn": sorted(expected - found)},
        "references": {"exists": sum(ref["exists"] for ref in refs), "total": len(refs),
                       "claims_without_valid_quote": sum(not any(ref["exists"] for ref in row["evidence"])
                                                         for row in checks.values())},
        "claims": checks,
        "manual": manual,
    }


def _rate(count: int, total: int) -> dict:
    return {"count": count, "total": total, "value": count / total if total else None}


def summarize(group: list[dict]) -> dict:
    scores = [row["score"] for row in group if row["status"] == "scored"]
    votes = [score["manual"] for score in scores if score["manual"] is not None]
    tp, fp, fn = (sum(len(score["industries"][key]) for score in scores) for key in ("tp", "fp", "fn"))
    support = [value for vote in votes for value in vote["evidence_support"].values()]
    mechanism = [value for vote in votes for value in vote["mechanism_quality"].values()]
    return {
        "scored": len(scores), "blocked": sum(row["status"] == "blocked" for row in group),
        "failed": sum(row["status"] == "failed" for row in group),
        "availability": _rate(len(scores), len(group)),
        "event_type_accuracy": _rate(sum(s["event_type"]["match"] for s in scores), len(scores)),
        **{field: _rate(sum(len(s[field]["matched"]) for s in scores),
                        sum(len(s[field]["matched"]) + len(s[field]["missed"]) for s in scores))
           for field in ("tools", "targets")},
        "industries": {"tp": tp, "fp": fp, "fn": fn, "micro_precision": _rate(tp, tp + fp),
                       "micro_recall": _rate(tp, tp + fn), "micro_f1": _rate(2 * tp, 2 * tp + fp + fn)},
        "quote_existence": _rate(sum(s["references"]["exists"] for s in scores),
                                 sum(s["references"]["total"] for s in scores)),
        "manual_judged_samples": len(votes), "evidence_support": _rate(sum(support), len(support)),
        "mechanism_quality_mean": _rate(sum(mechanism), len(mechanism)),
    }


def evaluate(corpus: Corpus, archive: Path, baselines: dict[str, Baseline],
             judgments: dict[str, dict[str, Judgments]]) -> dict:
    ids = [sample.event_id for sample in corpus.samples]
    _unique(ids, "样本或事件簇")
    if (set(baselines).difference(ids) or set(judgments).difference(ids)
            or any(set(groups).difference({"A", "B"}) for groups in judgments.values())):
        raise ValueError("输入包含评价清单之外的样本或组别。")
    rows = []
    for sample in corpus.samples:
        row = {"event_id": sample.event_id, "doc_id": sample.doc_id, "split": sample.split,
               "expected": sample.model_dump(), "A": {"status": "blocked", "reason": "缺少自由分析归档"}}
        rows.append(row)
        try:
            case, database = _read_case(archive, sample)
            _validate_labels(case, sample)
        except FileNotFoundError as error:
            row["A"] = row["B"] = {"status": "blocked", "reason": str(error)}
            continue
        fingerprint = sha256(json_bytes({"doc_id": case.doc_id, "paragraphs": list(case.paragraphs.items())}))
        row.update(input_sha256=fingerprint, source_url=case.source_url)
        used = judgments.get(sample.event_id, {})
        try:
            if not database.is_file():
                raise FileNotFoundError("缺少模型归档数据库。")
            analysis = PolicyStore(database, read_only=True).read_analysis(sample.analysis_id)
            prediction, metadata = _read_prediction(analysis, case)
            row["B"] = {"status": "scored", "score": score_prediction(sample, case, prediction, used.get("B")),
                        "metadata": metadata}
        except (FileNotFoundError, AnalysisNotFound) as error:
            row["B"] = {"status": "blocked", "reason": str(error)}

        baseline = baselines.get(sample.event_id)
        if baseline:
            if baseline.input_sha256 != fingerprint:
                raise ValueError(f"{sample.event_id} 的 A 组输入正文哈希不符。")
            stages = row["B"].get("metadata", {}).get("stages", [])
            if stages and {(item["provider"], item["requested_model"]) for item in stages} != {(baseline.provider, baseline.model)}:
                raise ValueError(f"{sample.event_id} 的 A/B 请求模型或供应商不一致。")
            details = baseline.model_dump(exclude={"prediction", "raw_output"})
            details["raw_output_sha256"] = sha256(baseline.raw_output.encode("utf-8"))
            if baseline.prediction is None:
                row["A"] = {"status": "failed", "metadata": details}
            else:
                if not baseline.raw_output.strip():
                    raise ValueError(f"{sample.event_id} 的 A 组缺少自由分析原始输出。")
                scored = score_prediction(sample, case, baseline.prediction, used.get("A"))
                row["A"] = {"status": "scored", "score": scored, "metadata": details}

    def summary(samples: list[dict]) -> dict:
        paired = [row for row in samples if row["A"]["status"] == row["B"]["status"] == "scored"]
        return {
            "groups": {group: summarize([row[group] for row in samples]) for group in ("A", "B")},
            "paired": {"samples": len(paired), "groups": {group: summarize([row[group] for row in paired])
                                                          for group in ("A", "B")}},
        }

    splits = sorted({row["split"] for row in rows})
    return {"corpus_version": corpus.version, "samples": rows, **summary(rows),
            "splits": {split: summary([row for row in rows if row["split"] == split]) for split in splits}}
