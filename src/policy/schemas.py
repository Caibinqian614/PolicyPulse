"""Structured policy outputs and checks against the archived evidence."""

import re
import unicodedata
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from config.settings import DEMO_INDUSTRIES
from src.data.policy_case import PolicyCase


SCHEMA_VERSION = "v0-m3.1"
INDUSTRIES = {code: name for name, code in DEMO_INDUSTRIES}
IMPORTED_INDUSTRIES = {
    **INDUSTRIES,
    "801180": "房地产", "801080": "电子", "801730": "电力设备",
    "801880": "汽车", "801890": "机械设备", "801110": "家用电器",
}
PolicyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=400)]
EventType = Literal[
    "monetary_policy", "industrial_policy", "fiscal_investment",
    "consumption_support", "regulatory_policy", "other",
]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Evidence(StrictModel):
    doc_id: PolicyText
    paragraph_id: Annotated[str, StringConstraints(pattern=r"^P\d{3,}$")]
    quote: Annotated[str, StringConstraints(strip_whitespace=True, min_length=4, max_length=240)]


class PolicyFact(StrictModel):
    text: PolicyText
    evidence: list[Evidence] = Field(min_length=1, max_length=4)


class PolicyExtraction(StrictModel):
    event_type: EventType
    policy_objectives: list[PolicyFact]
    policy_tools: list[PolicyFact]
    target_entities: list[PolicyFact]
    conditions: list[PolicyFact]
    uncertainties: list[PolicyText]


class IndustryHypothesis(StrictModel):
    industry_code: Literal["801780", "801790"]
    relationship: Literal["direct", "indirect"]
    direction: Literal["positive", "negative", "mixed", "unclear"]
    mechanism: PolicyText
    evidence: list[Evidence] = Field(min_length=1, max_length=4)
    uncertainties: list[PolicyText]


class IndustryMapping(StrictModel):
    industry_hypotheses: list[IndustryHypothesis]


class ImportedIndustryHypothesis(IndustryHypothesis):
    industry_code: Literal["801780", "801790", "801180", "801080", "801730", "801880", "801890", "801110"]


class ImportedIndustryMapping(StrictModel):
    industry_hypotheses: list[ImportedIndustryHypothesis] = Field(max_length=8)


STAGE_SCHEMAS = {"extract": PolicyExtraction, "map": IndustryMapping}


def stage_schema(stage: str, case: PolicyCase) -> type[StrictModel]:
    if stage == "map" and case.snapshot_id is None:
        return ImportedIndustryMapping
    return STAGE_SCHEMAS[stage]



def normalize_quote(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", text)).strip()


def validate_evidence(references: list[Evidence], case: PolicyCase) -> None:
    for item in references:
        paragraph = case.paragraphs.get(item.paragraph_id)
        if item.doc_id != case.doc_id or paragraph is None:
            raise ValueError(f"{item.paragraph_id} 的文档或段落编号不在输入原文中。")
        quote = normalize_quote(item.quote)
        if len(quote) < 4 or quote not in normalize_quote(paragraph):
            raise ValueError(f"{item.paragraph_id} 的证据引文未在对应段落找到。")


def validate_stage(stage: str, text: str, case: PolicyCase) -> dict:
    result = stage_schema(stage, case).model_validate_json(text)
    if isinstance(result, PolicyExtraction):
        for fact in (*result.policy_objectives, *result.policy_tools, *result.target_entities, *result.conditions):
            validate_evidence(fact.evidence, case)
    else:
        seen = set()
        for hypothesis in result.industry_hypotheses:
            validate_evidence(hypothesis.evidence, case)
            key = (hypothesis.industry_code, normalize_quote(hypothesis.mechanism))
            if key in seen:
                raise ValueError(f"{hypothesis.industry_code} 出现重复行业假设。")
            seen.add(key)
    return result.model_dump()
