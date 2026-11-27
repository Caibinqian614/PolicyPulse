"""Policy facts, source quotes, and explicit human review."""

import streamlit as st

from src.data.policy_case import PolicyCase
from src.data.policy_store import PolicyStore
from src.policy.schemas import IMPORTED_INDUSTRIES, INDUSTRIES
from src.services.policy_analysis import review_hypothesis
from src.services.research_workspace import analyze_case


FACT_LABELS = {
    "policy_objectives": "政策目标", "policy_tools": "政策工具",
    "target_entities": "作用对象", "conditions": "适用条件",
}
DIRECTIONS = {"positive": "正向", "negative": "负向", "mixed": "混合", "unclear": "不明确"}
RELATIONS = {"direct": "直接", "indirect": "间接"}
DECISIONS = {"pending": "待复核", "approved": "确认", "edited": "修改后确认", "rejected": "驳回"}


def _location(case: PolicyCase, paragraph_id: str) -> str:
    page = case.pages.get(paragraph_id)
    return f"{paragraph_id} · 第 {page} 页" if page is not None else paragraph_id


def render_policy(store: PolicyStore, case: PolicyCase, analysis: dict | None) -> dict | None:
    st.header("政策识别与复核")
    if case.coverage_note:
        st.warning(case.coverage_note)
    imported = case.snapshot_id is None
    if imported and analysis is None:
        st.caption("运行识别会向已配置的模型发送本案正文。")
    if st.button("运行政策识别", key="m4_analyze", type="primary"):
        try:
            with st.spinner("正在从政策原文提取事实并生成行业假设…", show_time=True):
                analysis = analyze_case(store, case)
        except (OSError, RuntimeError, ValueError, KeyError) as error:
            st.error(f"政策识别失败。{error}")
    if analysis is None:
        st.info("选择「运行政策识别」查看政策解读与行业候选。")
        return None

    model = analysis["stage_runs"][-1].get("returned_model") or analysis["stage_runs"][-1].get("requested_model")
    st.caption(f"真实模型分析 {analysis['analysis_id']} · {model or '模型'} · 原文 {analysis['paragraph_count']} 段")
    _render_facts(analysis["extraction"], case)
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
    if notice := st.session_state.pop(f"m7_review_notice_{analysis['analysis_id']}", None):
        st.success(notice)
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
                st.text(f"{_location(case, paragraph_id)} · 引用  {evidence['quote']}")
                st.text(case.paragraphs[paragraph_id])

        reviews = [entry for entry in analysis["reviews"] if entry["hypothesis_id"] == selected]
        if reviews:
            with st.expander("复核历史"):
                st.table([
                    {"复核人": row["reviewer"], "决定": DECISIONS[row["action"]], "理由": row["reason"]}
                    for row in reviews
                ])
    return analysis


def _render_facts(extraction: dict, case: PolicyCase) -> None:
    for field, label in FACT_LABELS.items():
        facts = extraction[field]
        if not facts:
            continue
        with st.expander(f"{label}（{len(facts)} 项）", expanded=field == "policy_tools"):
            rows = []
            for fact in facts:
                refs = fact["evidence"]
                labels = (_location(case, ref["paragraph_id"]) for ref in refs)
                row = {"内容": fact["text"], "证据段落": "、".join(dict.fromkeys(labels))}
                if case.snapshot_id is None:
                    row["原文引句"] = " / ".join(ref["quote"] for ref in refs)
                rows.append(row)
            st.table(rows)
    if extraction["uncertainties"]:
        with st.expander("政策不确定性"):
            for entry in extraction["uncertainties"]:
                st.text(entry)


def _review_decision(key: str) -> str:
    return st.radio(
        "复核决定", ["approved", "edited", "rejected"],
        format_func=DECISIONS.__getitem__, horizontal=True, key=key,
    )


def _render_review_form(store: PolicyStore, case: PolicyCase, analysis_id: str, item: dict) -> dict | None:
    hypothesis_id = item["hypothesis_id"]
    form_key = f"m4_review_{analysis_id}_{hypothesis_id}_{item['review_id'] or 0}"
    imported = case.snapshot_id is None
    if imported:
        form_id = form_key
    else:
        decision = _review_decision(form_key + "_decision")
        form_id = form_key + "_" + decision

    with st.form(form_id):
        if imported:
            st.caption(f"本次复核 {hypothesis_id} · {item['industry_name']}")
            # Submit the decision and its inputs together rather than rerunning on a radio change.
            decision = _review_decision(form_key + "_decision")
        reviewer = st.text_input("复核人", key=form_key + "_reviewer")
        reason = st.text_area("复核理由", key=form_key + "_reason")

        edited = None
        if imported:
            with st.expander("编辑行业假设（用于修改后确认）"):
                edited = _edit_hypothesis(case, item["effective"], form_key)
        elif decision == "edited":
            edited = _edit_hypothesis(case, item["effective"], form_key)

        if not st.form_submit_button("保存复核", type="primary"):
            return
        try:
            updated = review_hypothesis(
                store, case, analysis_id, hypothesis_id, decision, reviewer, reason,
                edited if decision == "edited" else None,
            )
        except (OSError, RuntimeError, ValueError, KeyError) as error:
            st.error(f"复核未保存。{error}")
            return
        message = f"{hypothesis_id} 已保存为「{DECISIONS[decision]}」。"
        if imported:
            st.session_state[f"m7_review_notice_{analysis_id}"] = message
            st.rerun()
        st.success(message)
        return updated


def _edit_hypothesis(case: PolicyCase, candidate: dict, key: str) -> dict:
    industries = IMPORTED_INDUSTRIES if case.snapshot_id is None else INDUSTRIES
    codes = list(industries)
    directions = list(DIRECTIONS)
    relations = list(RELATIONS)
    industry = st.selectbox(
        "行业代码", codes, index=codes.index(candidate["industry_code"]),
        format_func=lambda code: f"{industries[code]} {code}", key=key + "_code",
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
    st.caption("可增删证据行。每条引文须出现在当前案例的对应段落。")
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
