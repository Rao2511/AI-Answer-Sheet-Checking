"""
Model Training & Faculty Calibration page (Streamlit UI).
"""
import streamlit as st

from core.database import add_calibration_example, delete_calibration_example, list_calibration_examples
from core.training import (
    collect_training_samples,
    export_training_jsonl,
    generate_training_script,
    get_training_config,
    save_training_config,
    sync_reviewed_examples_from_session,
)


def render_training_page():
    st.title("🧠 Model Training & Faculty Calibration")
    st.markdown(
        "Calibrate AI grading with teacher-reviewed examples, export `.jsonl` fine-tuning datasets, "
        "or connect your own tuned Gemini / Qwen2.5-VL LoRA endpoint."
    )

    sid = st.session_state.get("session_id")
    cfg = get_training_config(include_secret=False)
    all_samples = collect_training_samples(session_id=None, reviewed_only=False)
    reviewed_total = sum(1 for s in all_samples if s.get("manually_reviewed"))
    examples = list_calibration_examples(limit=100)

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Verified Samples", len(all_samples))
    c2.metric("Faculty Reviewed", reviewed_total)
    c3.metric("Active Exemplars", len(examples))
    custom_on = bool(cfg.get("custom_gemini_tuned_model") or (cfg.get("custom_endpoint_url") and cfg.get("custom_endpoint_model")))
    c4.metric("Custom Model", "Configured" if custom_on else "Not Set")

    st.progress(min(1.0, len(all_samples) / 100.0), text=f"Fine-Tuning Readiness: {len(all_samples)} / 100 recommended samples")

    tab_cal, tab_export, tab_model = st.tabs([
        "🎯 In-Context Calibration",
        "📦 Export Dataset & Script",
        "🚀 Connect Tuned Model",
    ])

    with tab_cal:
        use_cal = st.checkbox(
            "Enable automatic few-shot faculty calibration during grading",
            value=cfg.get("use_calibration_few_shot", True),
        )
        if use_cal != cfg.get("use_calibration_few_shot", True):
            save_training_config(use_calibration_few_shot=use_cal)
            st.rerun()

        if sid and st.button("🔄 Sync Reviewed Answers from Current Session"):
            added = sync_reviewed_examples_from_session(
                sid, created_by=st.session_state.get("authenticated_user", "Faculty")
            )
            st.success(f"Imported {added} new calibration example(s)." if added else "No new reviewed answers to import.")
            st.rerun()

        with st.expander("➕ Add Manual Calibration Example"):
            with st.form("st_add_cal_form"):
                subj = st.text_input("Subject", placeholder="Mathematics / Physics")
                qnum = st.text_input("Question Number", value="1")
                qtype = st.selectbox("Type", ["subjective", "mathematical", "numerical", "mcq"])
                col_m1, col_m2 = st.columns(2)
                t_marks = col_m1.number_input("Teacher Marks", min_value=0.0, value=3.5, step=0.5)
                m_marks = col_m2.number_input("Max Marks", min_value=0.5, value=5.0, step=0.5)
                mod_ans = st.text_input("Model Answer (optional)")
                stu_ans = st.text_area("Student Answer Sample")
                fb = st.text_input("Faculty Rationale / Feedback")
                if st.form_submit_button("Save Calibration Example"):
                    try:
                        add_calibration_example(
                            student_answer=stu_ans,
                            max_marks=m_marks,
                            teacher_marks=t_marks,
                            subject=subj,
                            question_number=qnum,
                            question_type=qtype,
                            model_answer=mod_ans,
                            teacher_feedback=fb,
                            created_by=st.session_state.get("authenticated_user", "Faculty"),
                        )
                        st.success("Calibration example saved!")
                        st.rerun()
                    except Exception as e:
                        st.error(str(e))

        if examples:
            for ex in examples[:20]:
                col_a, col_b = st.columns([5, 1])
                col_a.markdown(
                    f"**{ex.get('subject') or 'General'} — Q{ex.get('question_number') or '—'}** "
                    f"(`{ex['teacher_marks']}/{ex['max_marks']}`): {ex['student_answer'][:140]}"
                )
                if col_b.button("🗑️", key=f"del_cal_{ex['id']}"):
                    delete_calibration_example(ex["id"])
                    st.rerun()
        else:
            st.info("No calibration examples saved yet.")

    with tab_export:
        fmt_choice = st.selectbox("Dataset Format", ["gemini", "openai_qwen"], format_func=lambda x: "Google Gemini SFT (.jsonl)" if x == "gemini" else "Qwen2.5 / OpenAI Chat (.jsonl)")
        rev_only = st.checkbox("Include human-reviewed answers only", value=False)
        jsonl_bytes = export_training_jsonl(fmt=fmt_choice, reviewed_only=rev_only)
        st.download_button(
            "⬇️ Download Training Dataset (.jsonl)",
            data=jsonl_bytes,
            file_name=f"answer_sheet_sft_{fmt_choice}.jsonl",
            mime="application/x-ndjson",
        )
        st.download_button(
            "🐍 Download Colab / GPU Training Script (.py)",
            data=generate_training_script().encode("utf-8"),
            file_name="train_grader_model.py",
            mime="text/x-python",
        )

    with tab_model:
        with st.form("st_custom_model_form"):
            gem_tuned = st.text_input("Gemini Tuned Model ID", value=cfg.get("custom_gemini_tuned_model", ""), placeholder="tunedModels/answer-sheet-grader-v1")
            ep_url = st.text_input("Custom OpenAI-Compatible Endpoint URL", value=cfg.get("custom_endpoint_url", ""), placeholder="https://your-vllm-endpoint/v1")
            ep_model = st.text_input("Custom Endpoint Model Name", value=cfg.get("custom_endpoint_model", ""), placeholder="Qwen/Qwen2.5-VL-7B-Instruct-LoRA")
            ep_key = st.text_input("Endpoint API Key (optional)", type="password")
            if st.form_submit_button("💾 Save Custom Model Config"):
                save_training_config(
                    custom_gemini_tuned_model=gem_tuned,
                    custom_endpoint_url=ep_url,
                    custom_endpoint_model=ep_model,
                    custom_endpoint_api_key=ep_key or None,
                )
                st.success("Custom trained model settings saved!")
                st.rerun()
