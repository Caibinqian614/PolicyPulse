"""Hand-authored responses for exercising M3 against the verified V0 case."""

from src.data.policy_case import PolicyCase
from src.data.policy_store import canonical_json
from src.policy.llm_client import Completion


FIXTURE_VERSION = "policy-fixture-v1"


def fixture_complete(case: PolicyCase, stage: str) -> Completion:
    if case.event_id != "CN-FIN-20240924":
        raise ValueError("本地验收夹具只适用于 2024 年 9 月 24 日发布会。")

    def evidence(paragraph: str, quote: str) -> dict:
        return {"doc_id": case.doc_id, "paragraph_id": paragraph, "quote": quote}

    if stage == "extract":
        result = {
            "event_type": "monetary_policy",
            "policy_objectives": [
                {"text": "支持股票市场稳定发展", "evidence": [evidence("P018", "支持股票市场稳定发展")]},
            ],
            "policy_tools": [
                {"text": "下调存款准备金率", "evidence": [evidence("P019", "近期将下调存款准备金率")]},
                {"text": "创设证券、基金、保险公司互换便利",
                 "evidence": [evidence("P021", "创设证券、基金、保险公司互换便利")]},
            ],
            "target_entities": [
                {"text": "符合条件的证券、基金和保险机构",
                 "evidence": [evidence("P021", "符合条件的证券、基金、保险公司")]},
            ],
            "conditions": [
                {"text": "通过资产质押获取流动性", "evidence": [evidence("P021", "通过资产质押")]},
            ],
            "uncertainties": ["实施安排需查阅后续正式文件。"],
        }
    else:
        result = {"industry_hypotheses": [
            {
                "industry_code": "801780",
                "relationship": "direct",
                "direction": "mixed",
                "mechanism": "降准可释放银行流动性，贷款和存款利率同步下行时净息差影响取决于重定价节奏。",
                "evidence": [evidence("P019", "保持商业银行净息差的稳定")],
                "uncertainties": ["实际净息差变化取决于资产和负债定价。"],
            },
            {
                "industry_code": "801790",
                "relationship": "direct",
                "direction": "positive",
                "mechanism": "符合条件的证券和保险机构可通过资产质押获得流动性，资金调度能力可能改善。",
                "evidence": [evidence("P021", "从中央银行获取流动性")],
                "uncertainties": ["取决于机构参与条件和使用规模。"],
            },
        ]}
    return Completion(canonical_json(result), None, FIXTURE_VERSION, "stop", {}, 0)
