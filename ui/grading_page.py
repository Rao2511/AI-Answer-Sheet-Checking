"""
Grading execution interface — runs the v2 two-step grading pipeline (parallel, pinned model).
"""
import streamlit as st
import uuid
from core.models import GradingSession
from core.pdf_processor import render_pdf_pages
from core.grading_engine import grade_student_exam
from core.pdf_annotator import find_source_pdf


def render_grading_page():
    """Renders the grading execution interface with real AI grading."""
    st.title("⚡ Execute Auto-Grading")

    pdfs = st.session_state.get("uploaded_pdfs", [])
    rubric = st.session_state.get("parsed_rubric")
    api_key = st.session_state.get("api_key", "")
    provider = st.session_state.get("ai_provider", "Anthropic Claude")

    if not pdfs:
        st.warning("📄 No answer sheets uploaded. Go to **Upload** page first.")
        return
    if not rubric or not hasattr(rubric, "questions"):
        st.warning("📋 No rubric parsed. Go to **Upload** page and parse your rubric first.")
        return
    if not api_key:
        st.warning("🔑 Please enter your AI API Key in the sidebar.")
        return

    ws_id = st.session_state.get("workspace_id", "")
    num_students = len(pdfs)
    num_questions = len(rubric.questions)
    questions_sum = sum(float(q.max_marks) for q in rubric.questions)
    current_total = float(rubric.total_marks if (rubric.total_marks and rubric.total_marks > 0) else questions_sum)

    from core.ai_client import is_claude_key
    if is_claude_key(api_key, provider):
        default_m = "claude-sonnet-5-5"
    else:
        default_m = "gemini-2.5-flash"
    selected_model_name = st.session_state.get("selected_model") or default_m

    # Summary metrics
    st.markdown("### 📊 Grading Summary")
    col1, col2, col3, col4, col5 = st.columns(5)
    col1.metric("📄 Students", num_students)
    col2.metric("❓ Questions", num_questions)
    col3.metric("📝 Total Marks", f"{current_total:.1f}")
    col4.metric("📑 Question Paper", "Active ✓" if getattr(rubric, "question_paper_text", None) else "Optional")
    col5.metric("🤖 AI Model", selected_model_name)

    if getattr(rubric, "question_paper_text", None):
        st.info("📑 **Official Question Paper Active**: AI evaluator will cross-verify student answers directly against the original question paper prompts, options, and constraints.")

    st.markdown("#### 🎯 Exam Total Marks (Scored Out Of)")
    col_tm1, col_tm2 = st.columns([2, 1])
    with col_tm1:
        st.markdown(
            f"**Detected questions sum:** `{questions_sum:.1f}` marks across `{num_questions}` questions.<br>"
            "If this exam has optional/choice questions (e.g. questions sum to 200 marks, but the exam is out of 100 marks), "
            "specify the **Official Exam Total Marks** here:",
            unsafe_allow_html=True,
        )
    with col_tm2:
        configured_total = st.number_input(
            "Official Exam Total Marks",
            min_value=1.0,
            max_value=2000.0,
            value=float(current_total),
            step=1.0,
            key="input_exam_total_marks",
        )
        if configured_total != rubric.total_marks:
            rubric.total_marks = configured_total
            st.session_state["parsed_rubric"].total_marks = configured_total

    # Instant recalculation if a grading session is already loaded with a different total
    existing_session = st.session_state.get("grading_session")
    if existing_session and existing_session.student_results:
        first_student = existing_session.student_results[0]
        if abs(first_student.total_max_marks - configured_total) > 0.01:
            st.info(
                f"💡 Current graded results are scored out of **{first_student.total_max_marks}**. "
                f"Click below to instantly recalculate all student scores and percentages out of **{configured_total:.1f}** without re-grading!"
            )
            if st.button(f"🔄 Recalculate Existing Scores out of {configured_total:.1f} Marks", type="secondary", use_container_width=True):
                for s in existing_session.student_results:
                    s.total_max_marks = float(configured_total)
                    s.compute_percentage()
                existing_session.exam_rubric.total_marks = float(configured_total)
                st.session_state["grading_session"] = existing_session
                st.success(f"✅ Recalculated all student scores out of {configured_total:.1f} marks!")
                st.rerun()

    st.divider()

    # Show per-student file listing
    with st.expander("📁 Answer sheets to be graded"):
        for i, pdf in enumerate(pdfs, 1):
            st.markdown(f"**{i}.** {pdf.name} ({pdf.size / 1024:.1f} KB)")

    st.divider()

    # Rubric sanity checks
    from core.scoring import rubric_warnings
    from core.grading_engine import question_paper_is_truncated, QUESTION_PAPER_CHAR_LIMIT
    for w in rubric_warnings(rubric):
        st.warning(f"Rubric: {w}")
    if question_paper_is_truncated(rubric):
        st.warning(
            f"The question paper text is longer than {QUESTION_PAPER_CHAR_LIMIT:,} characters; "
            "only the first part will be sent to the AI. Make sure the rubric contains each question's text."
        )

    with st.expander("⚙️ Grading settings & DPDP privacy", expanded=False):
        g1, g2, g3 = st.columns(3)
        with g1:
            grading_passes = st.radio(
                "Grading passes",
                options=[1, 2],
                index=1,
                format_func=lambda n: "1 (cheaper)" if n == 1 else "2 (flags disagreements — recommended)",
                key="cfg_grading_passes",
            )
        with g2:
            concurrency = st.slider(
                "Students graded in parallel", 1, 8, 3, key="cfg_concurrency",
                help="Higher is faster but may hit your API rate limit.",
            )
        with g3:
            pages_per_request = st.slider(
                "Pages per transcription request", 1, 8, 4, key="cfg_pages_per_request",
                help="Answers that continue across requests are stitched together automatically.",
            )
        c_opt1, c_opt2 = st.columns(2)
        with c_opt1:
            attach_images = st.checkbox(
                "Also send page images to the grading step (helps with diagrams; costs more)",
                value=True, key="cfg_attach_images",
            )
        with c_opt2:
            mask_header_band = st.checkbox(
                "DPDP Privacy: Mask top 14% header of Page 1 (hides student names before AI upload)",
                value=False, key="cfg_mask_header_band",
            )
        st.caption(
            f"Model is pinned to **{selected_model_name}** for every student in this run. "
            "Student identities come from file names (roll numbers), never from personal names in prompts."
        )

    def _build_jobs():
        jobs_list = []
        seen_labels = {}
        for pdf in pdfs:
            label = pdf.name.rsplit(".", 1)[0].replace("_", " ").strip()
            if label in seen_labels:
                seen_labels[label] += 1
                label = f"{label} ({seen_labels[label]})"
            else:
                seen_labels[label] = 1
            jobs_list.append({
                "label": label,
                "filename": pdf.name,
                "bytes": pdf.getvalue(),
                "rotation": st.session_state.get(f"rot_offset_{pdf.name}", 0),
            })
        return jobs_list

    mode_rt, mode_batch = st.tabs(["⚡ Real-Time Parallel Grading", "🌙 Overnight Batch API (~50% cheaper)"])

    with mode_rt:
        if st.button("🚀 Start Real-Time Grading", type="primary", use_container_width=True):
            from concurrent.futures import ThreadPoolExecutor, as_completed
            from core.ai_client import create_gemini_cache, delete_gemini_cache, is_claude_key, resolve_model_name
            from core.database import save_student_evaluation, save_entire_grading_session, save_or_update_session
            from core.grading_engine import build_grading_system_prompt

            rubric.total_marks = float(configured_total)
            current_sid = st.session_state.get("session_id") or str(uuid.uuid4())[:8]
            st.session_state["session_id"] = current_sid
            session = GradingSession(session_id=current_sid, exam_rubric=rubric)
            save_or_update_session(
                current_sid,
                exam_title=rubric.exam_title or "Examination",
                subject=rubric.subject,
                total_marks=float(configured_total),
                instructions=rubric.instructions,
                rubric=rubric,
                question_paper_text=getattr(rubric, "question_paper_text", None),
                status="grading",
            )

            jobs = _build_jobs()
            gemini_cache_name = None
            pinned = resolve_model_name(api_key, provider, selected_model_name)
            if not is_claude_key(api_key, provider):
                gemini_cache_name = create_gemini_cache(api_key, pinned, build_grading_system_prompt(rubric))

            def _grade_one(job):
                pages = render_pdf_pages(
                    job["bytes"], dpi=180, enhance_handwriting=True,
                    rotation_offset=job["rotation"], mask_header_band=mask_header_band,
                )
                result = grade_student_exam(
                    page_images=[p.image_bytes for p in pages],
                    rubric=rubric,
                    api_key=api_key,
                    model_name=selected_model_name,
                    workspace_id=ws_id,
                    exam_total_marks=configured_total,
                    provider=provider,
                    pages_per_request=pages_per_request,
                    attach_images_to_grading=attach_images,
                    grading_passes=grading_passes,
                    gemini_cache_name=gemini_cache_name,
                )
                result.student_name_or_id = job["label"]
                result.source_filename = job["filename"]
                return result

            progress_bar = st.progress(0, text=f"Grading {num_students} answer sheet(s)…")
            log_box = st.container()
            errors = []
            results_by_label = {}
            done = 0

            try:
                with ThreadPoolExecutor(max_workers=concurrency) as pool:
                    futures = {pool.submit(_grade_one, job): job for job in jobs}
                    for fut in as_completed(futures):
                        job = futures[fut]
                        done += 1
                        try:
                            result = fut.result()
                            results_by_label[job["label"]] = result
                            try:
                                save_student_evaluation(current_sid, result)
                            except Exception as db_err:
                                errors.append(f"{job['label']} was graded but could not be saved to the database: {db_err}")
                            flag_note = " — ⚠️ needs review" if result.has_flags() else ""
                            log_box.success(
                                f"✅ **{job['label']}** — {result.total_marks_awarded:g}/{result.total_max_marks:g} "
                                f"({result.percentage}%){flag_note}"
                            )
                        except Exception as e:
                            error_msg = f"Error grading {job['label']}: {e}"
                            errors.append(error_msg)
                            log_box.error(f"❌ {error_msg}")
                        progress_bar.progress(done / num_students, text=f"Graded {done}/{num_students}")
            finally:
                if gemini_cache_name:
                    delete_gemini_cache(api_key, gemini_cache_name)

            for job in jobs:
                if job["label"] in results_by_label:
                    session.add_result(results_by_label[job["label"]])

            try:
                save_entire_grading_session(session)
            except Exception as db_err:
                errors.append(f"Could not save the grading session to the database: {db_err}")
            st.session_state["grading_session"] = session
            st.session_state["grading_errors"] = errors
            st.session_state["pdf_bytes_map"] = {job["filename"]: job["bytes"] for job in jobs}
            st.rerun()

    with mode_batch:
        st.markdown(
            "Submit all students to Anthropic's Message Batches API or Gemini's Batch API (~50% lower API cost, "
            "usually finishes in minutes to a few hours). Step 1 transcribes asynchronously; then Step 2 grades and scores."
        )
        from core.batch_grader import advance_or_collect_batch, submit_transcription_batch
        from core.database import list_batch_jobs

        current_sid = st.session_state.get("session_id") or str(uuid.uuid4())[:8]
        st.session_state["session_id"] = current_sid

        if st.button("🌙 Submit Overnight Batch (Step 1: Transcribe)", use_container_width=True):
            try:
                jobs = _build_jobs()
                st.session_state["pdf_bytes_map"] = {job["filename"]: job["bytes"] for job in jobs}
                with st.spinner("Rendering answer sheets and submitting batch to AI provider..."):
                    b_id = submit_transcription_batch(
                        session_id=current_sid,
                        jobs=jobs,
                        rubric=rubric,
                        api_key=api_key,
                        model_name=selected_model_name,
                        provider=provider,
                        workspace_id=ws_id,
                        pages_per_request=pages_per_request,
                        exam_total_marks=configured_total,
                        grading_passes=grading_passes,
                        attach_images_to_grading=attach_images,
                        mask_header_band=mask_header_band,
                    )
                st.success(f"✅ Batch submitted! Batch ID: `{b_id}`")
                st.rerun()
            except Exception as be:
                st.error(f"Batch submission failed: {be}")

        active_batches = list_batch_jobs(current_sid)
        if active_batches:
            st.markdown("##### 📦 Submitted Batch Jobs (This Session)")
            for bj in active_batches:
                c_b1, c_b2 = st.columns([3, 1])
                c_b1.markdown(
                    f"**`{bj['batch_id']}`** — Stage: `{bj['stage']}` | Status: `{bj['status']}` | Model: `{bj['model_name']}`"
                )
                with c_b2:
                    if bj["status"] != "completed":
                        if st.button("🔄 Check / Advance", key=f"chk_batch_{bj['batch_id']}", use_container_width=True):
                            try:
                                pdf_map = st.session_state.get("pdf_bytes_map") or {p.name: p.getvalue() for p in pdfs}
                                outcome = advance_or_collect_batch(
                                    bj["batch_id"], rubric, api_key, ws_id, pdf_bytes_map=pdf_map
                                )
                                if outcome.get("completed"):
                                    st.session_state["grading_session"] = outcome["grading_session"]
                                    st.session_state["pdf_bytes_map"] = pdf_map
                                    st.success("🎉 Batch grading complete and saved!")
                                elif outcome.get("new_batch_id"):
                                    st.info(f"Step 1 complete! Submitted Step 2 grading batch: `{outcome['new_batch_id']}`")
                                else:
                                    st.info(f"Batch `{bj['batch_id']}` is still running (`{outcome.get('status')}`).")
                                st.rerun()
                            except Exception as ce:
                                st.error(f"Batch check failed: {ce}")

    # ── Render Completed Grading Results & Download Student Sheet Reports ──
    session = st.session_state.get("grading_session")
    if session and session.student_results:
        st.divider()
        st.markdown("### 🎉 Grading Complete!")

        sum_col1, sum_col2, sum_col3, sum_col4 = st.columns(4)
        sum_col1.metric("✅ Graded", session.total_students)
        sum_col2.metric("⚠️ Need Review", session.students_needing_review)
        sum_col3.metric("📊 Class Average", f"{session.get_class_average()}%")
        errors = st.session_state.get("grading_errors", [])
        sum_col4.metric("❌ Errors", len(errors))

        if errors:
            with st.expander("⚠️ Errors encountered"):
                for err in errors:
                    st.error(err)

        st.markdown("#### ⚡ Quick Actions")
        qa_col1, qa_col2, qa_col3 = st.columns(3)
        with qa_col1:
            if st.button("📑 View Detailed Student Reports", use_container_width=True, type="primary"):
                st.session_state["current_page"] = "student_reports"
                st.rerun()
        with qa_col2:
            if st.button("📊 View Analytics Dashboard", use_container_width=True):
                st.session_state["current_page"] = "dashboard"
                st.rerun()
        with qa_col3:
            if st.button("📥 All Export & Downloads Hub", use_container_width=True):
                st.session_state["current_page"] = "downloads"
                st.rerun()

        # ── 📥 Dedicated Student Sheet Reports Download Section ────────────
        st.divider()
        st.markdown("### 📥 Download Student Sheet Reports")
        st.markdown("Download individual graded answer sheets and diagnostic evaluation reports:")

        import io
        import zipfile
        from core.pdf_annotator import annotate_graded_pdf
        from core.report_generator import generate_student_report_card_pdf

        pdf_bytes_map = st.session_state.get("pdf_bytes_map", {})

        # Bulk Download ZIP
        zip_buffer = io.BytesIO()
        with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zf:
            for idx, res in enumerate(session.student_results):
                s_name = res.student_name_or_id or f"Student_{idx + 1}"
                clean_name = s_name.replace(" ", "_").replace("/", "_")
                # Add Report Card PDF
                try:
                    rc_pdf = generate_student_report_card_pdf(res, session.exam_rubric)
                    zf.writestr(f"{clean_name}_Report_Card.pdf", rc_pdf)
                except Exception:
                    pass
                # Add Graded Answer Sheet PDF
                matching_pdf = find_source_pdf(res, pdf_bytes_map)
                if matching_pdf:
                    try:
                        ann_pdf = annotate_graded_pdf(matching_pdf, res)
                        zf.writestr(f"{clean_name}_Graded_Sheet.pdf", ann_pdf)
                    except Exception:
                        pass

        col_zip, _ = st.columns([1, 1])
        with col_zip:
            st.download_button(
                label="📦 Download All Student Reports (ZIP Bundle)",
                data=zip_buffer.getvalue(),
                file_name="All_Students_Sheet_Reports.zip",
                mime="application/zip",
                use_container_width=True,
            )

        st.markdown("##### 📄 Individual Student Sheet Downloads:")
        for idx, res in enumerate(session.student_results):
            s_name = res.student_name_or_id or f"Student_{idx + 1}"
            pct = res.percentage if res.percentage is not None else res.compute_percentage()

            with st.container():
                st.markdown(
                    f"""
                    <div style="background:#ffffff; border:1px solid #e2e8f0; border-radius:8px; padding:10px 14px; margin-top:8px; margin-bottom:4px;">
                        <span style="font-weight:700; font-size:1.0rem; color:#0f172a;">👤 {s_name}</span>
                        <span style="margin-left:14px; font-weight:700; color:#e11d48; font-size:0.95rem;">
                            Score: {res.total_marks_awarded:.1f} / {res.total_max_marks:.1f} ({pct:.1f}%)
                        </span>
                    </div>
                    """,
                    unsafe_allow_html=True,
                )

                btn_c1, btn_c2 = st.columns(2)

                # 1. Diagnostic Report Card PDF
                with btn_c1:
                    try:
                        rc_bytes = generate_student_report_card_pdf(res, session.exam_rubric)
                        st.download_button(
                            label=f"📑 Report Card ({s_name})",
                            data=rc_bytes,
                            file_name=f"{s_name.replace(' ', '_')}_Report_Card.pdf",
                            mime="application/pdf",
                            key=f"dl_grade_rc_{idx}",
                            use_container_width=True,
                        )
                    except Exception as e:
                        st.error(f"Report card error: {e}")

                # 2. Graded Answer Sheet PDF
                with btn_c2:
                    matching_pdf = find_source_pdf(res, pdf_bytes_map)

                    if matching_pdf:
                        try:
                            ann_pdf_bytes = annotate_graded_pdf(matching_pdf, res)
                            st.download_button(
                                label=f"📝 Graded Sheet ({s_name})",
                                data=ann_pdf_bytes,
                                file_name=f"{s_name.replace(' ', '_')}_Graded_Sheet.pdf",
                                mime="application/pdf",
                                key=f"dl_grade_ann_{idx}",
                                use_container_width=True,
                            )
                        except Exception as e:
                            st.error(f"Annotation error: {e}")
                    else:
                        st.caption("Original sheet PDF not cached")
