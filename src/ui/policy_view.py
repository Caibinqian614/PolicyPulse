"""Policy facts, source quotes, and explicit human review."""

import streamlit as st

from src.data.policy_case import PolicyCase
from src.data.policy_store import PolicyStore
from src.policy.schemas import INDUSTRIES
from src.services.policy_analysis import review_hypothesis
from src.services.research_workspace import analyze_case


FACT_LABELS = {
    "policy_objectives": "政策目标", "policy_tools": "政策工具",
    "target_entities": "作用对象", "conditions": "适用条件",
}
DIRECTIONS = {"positive": "正向", "negative": "负向", "mixed": "混合", "unclear": "不明确"}
RELATIONS = {"direct": "直接", "indirect": "间接"}
DECISIONS = {"pending": "待复核", "approved": "确认", "edited": "修改后确认", "rejected": "驳回"}


def render_policy(store: PolicyStore, case: PolicyCase, analysis: dict | None) -> dict | None:
    st.header("政策识别与复核")
    if st.button("运行政策识别", key="m4_analyze", type="primary"):
        try:
            with st.spinner("正在从官方实录提取政策事实并生成行业假设…"):
                analysis = analyze_case(store, case)
        except (OSError, RuntimeError, ValueError, KeyError) as error:
            st.error(f"政策识别失败。{error}")
    if analysis is None:
        st.info("选择「运行政策识别」生成候选，或加载此快照已保存的真实分析。")
        return None

    model = analysis["stage_runs"][-1].get("returned_model") or analysis["stage_runs"][-1].get("requested_model")
    st.caption(f"真实模型分析 {analysis['analysis_id']} · {model or '模型'} · 原文 {analysis['paragraph_count']} 段")
    _render_facts(analysis["extraction"])
    if not analysis["hypotheses"]:
        st.info("当前分析没有带证据的行业候选。")
        return analysis

    st.subheader("行业假设")
    hypotheses = {item["hypothesis_id"]: item for item in analysis["hypotheses"]}
    selected = st.selectbox(
        "待查看的行业假设",
        list(hypotheses),
        format_func=lambda item: (
            f"{hypotheses[item]['industry_name']} {hypotheses[item]['effective']['industry_code']} · {item}"
        ),
        key=f"m4_hypothesis_{analysis['analysis_id']}",
    )
    detail = st.container()
    updated = _render_review_form(store, case, analysis["analysis_id"], hypotheses[selected])
    if updated is not None:
        analysis = updated
        hypotheses = {item["hypothesis_id"]: item for item in analysis["hypotheses"]}

    with detail:
        item = hypotheses[selected]
        candidate = item["effective"]
        st.caption(
            f"{DECISIONS[item['review_status']]} · "
            f"{RELATIONS[candidate['relationship']]}影响 · {DIRECTIONS[candidate['direction']]}"
        )
        st.text(candidate["mechanism"])
        if candidate["uncertainties"]:
            st.text("不确定性  " + "；".join(candidate["uncertainties"]))
        with st.expander("原文证据", expanded=True):
            for evidence in candidate["evidence"]:
                paragraph_id = evidence["paragraph_id"]
                st.text(f"{paragraph_id} · 引用  {evidence['quote']}")
                st.text(case.paragraphs[paragraph_id])

        reviews = [entry for entry in analysis["reviews"] if entry["hypothesis_id"] == selected]
        if reviews:
            with st.expander("复核历史"):
                st.table([
                    {"复核人": row["reviewer"], "决定": DECISIONS[row["action"]], "理由": row["reason"]}
                    for row in reviews
                ])
    return analysis


def _render_facts(extraction: dict) -> None:
    for field, label in FACT_LABELS.items():
        facts = extraction[field]
        if not facts:
            continue
        with st.expander(f"{label}（{len(facts)} 项）", expanded=field == "policy_tools"):
            st.table([
                {"内容": fact["text"], "证据段落": "、".join(ref["paragraph_id"] for ref in fact["evidence"])}
                for fact in facts
            ])
    if extraction["uncertainties"]:
        with st.expander("政策不确定性"):
            for entry in extraction["uncertainties"]:
                st.text(entry)


def _render_review_form(store: PolicyStore, case: PolicyCase, analysis_id: str, item: dict) -> dict | None:
    hypothesis_id = item["hypothesis_id"]
    form_key = f"m4_review_{analysis_id}_{hypothesis_id}_{item['review_id'] or 0}"
    decision = st.radio(
        "复核决定", ["approved", "edited", "rejected"],
        format_func=DECISIONS.__getitem__, horizontal=True, key=form_key + "_decision",
    )
    with st.form(form_key + "_" + decision):
        reviewer = st.text_input("复核人", key=form_key + "_reviewer")
        reason = st.text_area("复核理由", key=form_key + "_reason")
        edited = _edit_hypothesis(case, item["effective"], form_key) if decision == "edited" else None
        if not st.form_submit_button("保存复核", type="primary"):
            return
        try:
            updated = review_hypothesis(store, case, analysis_id, hypothesis_id, decision, reviewer, reason, edited)
        except (OSError, RuntimeError, ValueError, KeyError) as error:
            st.error(f"复核未保存。{error}")
            return
        st.success(f"{hypothesis_id} 已保存为「{DECISIONS[decision]}」。")
        return updated


def _edit_hypothesis(case: PolicyCase, candidate: dict, key: str) -> dict:
    codes = list(INDUSTRIES)
    directions = list(DIRECTIONS)
    relations = list(RELATIONS)
    industry = st.selectbox(
        "行业代码", codes, index=codes.index(candidate["industry_code"]),
        format_func=lambda code: f"{INDUSTRIES[code]} {code}", key=key + "_code",
    )
    relationship = st.selectbox(
        "传导关系", relations, index=relations.index(candidate["relationship"]),
        format_func=RELATIONS.__getitem__, key=key + "_relationship",
    )
    direction = st.selectbox(
        "影响方向", directions, index=directions.index(candidate["direction"]),
        format_func=DIRECTIONS.__getitem__, key=key + "_direction",
    )
    mechanism = st.text_area("传导机制", value=candidate["mechanism"], key=key + "_mechanism")
    uncertainties = st.text_area(
        "不确定性（每行一项）", value="\n".join(candidate["uncertainties"]), key=key + "_uncertainties",
    )
    st.caption("可增删证据行。段号来自官方实录，引文须出现在对应段落。")
    references = st.data_editor(
        [{"paragraph_id": row["paragraph_id"], "quote": row["quote"]} for row in candidate["evidence"]],
        column_config={"paragraph_id": "段号", "quote": "原文引句"},
        num_rows="dynamic", hide_index=True, key=key + "_evidence",
    )
    return {
        "industry_code": industry, "relationship": relationship, "direction": direction, "mechanism": mechanism,
        "uncertainties": [line.strip() for line in uncertainties.splitlines() if line.strip()],
        "evidence": [
            {"doc_id": case.doc_id, "paragraph_id": row.get("paragraph_id"), "quote": row.get("quote")}
            for row in references
        ],
    }
