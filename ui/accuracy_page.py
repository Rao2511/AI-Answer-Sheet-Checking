"""
Accuracy Check page — compare AI marks with teacher marks for a calibration set.
"""
import pandas as pd
import streamlit as st

from core.evaluation import ai_marks_dataframe, compare, load_teacher_csv


def render_accuracy_page():
    st.title("🎯 Accuracy Check (AI vs Teacher)")
    st.markdown(
        "Grade ~30–50 answer sheets that teachers have **already marked**, then upload the teachers' marks here. "
        "Re-run this whenever you change the model, prompt or rubric format."
    )

    session = st.session_state.get("grading_session")
    if not session or not session.student_results:
        st.warning("Run grading (or load a graded exam) first.")
        return

    template = pd.DataFrame(
        [
            {"student_id": r.student_name_or_id, "question_number": q.question_number, "teacher_marks": ""}
            for r in session.student_results
            for q in r.results
        ]
    )
    st.download_button(
        "⬇️ Download blank teacher-marks template (CSV)",
        template.to_csv(index=False).encode("utf-8"),
        file_name="teacher_marks_template.csv",
        mime="text/csv",
    )

    uploaded = st.file_uploader("Upload completed teacher marks CSV", type=["csv"])
    use_original = st.checkbox(
        "Use the AI's original marks (ignore faculty overrides)", value=True,
        help="Keep this on to measure the AI itself.",
    )
    if not uploaded:
        return

    try:
        teacher_df = load_teacher_csv(uploaded.getvalue())
    except Exception as e:
        st.error(str(e))
        return

    report = compare(ai_marks_dataframe(session, use_original), teacher_df)
    if report["n"] == 0:
        st.error("No rows matched. Check that student_id values match the student names shown in the app.")
        return
    if report["unmatched_teacher_rows"]:
        st.warning(f"{report['unmatched_teacher_rows']} teacher row(s) did not match any graded answer.")

    o = report["overall"]
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Answers compared", o["answers"])
    c2.metric("Mean abs. error (marks)", o["mean_abs_error"])
    c3.metric("Within ±1 mark", f"{o['within_1_pct']}%")
    c4.metric("Bias (AI − teacher)", o["bias_ai_minus_teacher"],
              help="Positive = AI is more lenient than teachers on average.")
    c5, c6, c7 = st.columns(3)
    c5.metric("Exact match", f"{o['exact_match_pct']}%")
    c6.metric("Student total MAE", o["student_total_mae"])
    if o.get("big_errors_flagged_pct") is not None:
        c7.metric("Big errors (>1 mark) caught by review flags", f"{o['big_errors_flagged_pct']}%",
                  help=f"{o['big_errors']} answers differed from the teacher by more than 1 mark.")
    if "student_total_correlation" in o:
        st.caption(f"Correlation of student totals (AI vs teacher): **{o['student_total_correlation']}**")

    # Calibration Readiness Scorecard
    st.markdown("#### ✅ Calibration Readiness")
    mae_ok = o["mean_abs_error"] <= 0.5
    w1_ok = o["within_1_pct"] >= 90.0
    corr = o.get("student_total_correlation")
    corr_ok = (corr is None) or (corr >= 0.90)
    r1, r2, r3 = st.columns(3)
    r1.metric("Target MAE ≤ 0.50", f"{o['mean_abs_error']}", delta="PASS" if mae_ok else "Needs tuning",
              delta_color="normal" if mae_ok else "inverse")
    r2.metric("Target Within ±1 ≥ 90%", f"{o['within_1_pct']}%", delta="PASS" if w1_ok else "Needs tuning",
              delta_color="normal" if w1_ok else "inverse")
    r3.metric("Target Correlation ≥ 0.90", f"{corr if corr is not None else 'N/A (<3 students)'}",
              delta=("PASS" if corr_ok else "Needs tuning") if corr is not None else None,
              delta_color="normal" if corr_ok else "inverse")

    st.markdown("#### By question type")
    st.dataframe(pd.DataFrame(report["by_type"]).T, use_container_width=True)
    st.markdown("#### By question")
    st.dataframe(pd.DataFrame(report["by_question"]).T, use_container_width=True)
    if report.get("flagged_sheets"):
        st.markdown("#### 🚩 Flagged Sheets (AI vs Human Score Divergence)")
        st.dataframe(report["flagged_sheets"], hide_index=True, use_container_width=True)
    st.markdown("#### Largest disagreements")
    st.dataframe(report["worst"], hide_index=True, use_container_width=True)

    st.download_button(
        "⬇️ Download full comparison (CSV)",
        report["merged"].to_csv(index=False).encode("utf-8"),
        file_name="ai_vs_teacher_comparison.csv",
        mime="text/csv",
    )
