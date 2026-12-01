"""
Manual review interface for flagged answers (human-in-the-loop).

- Shows WHY each answer was flagged, the transcription and the per-criterion breakdown.
- The reviewer must enter their name; every decision is written to the review_log audit table.
- The original AI marks are always preserved (ai_marks) so accuracy can be measured later.
"""
import streamlit as st

from core.database import get_review_log, update_question_override


def _recompute(session, student):
    if getattr(session, "exam_rubric", None) and getattr(session.exam_rubric, "choice_rules", None):
        from core.scoring import apply_choice_rules
        apply_choice_rules(session.exam_rubric, student.results)
    raw_awarded = round(sum(x.marks_awarded for x in student.results if getattr(x, "counted_in_total", True)), 2)
    if student.total_max_marks > 0:
        raw_awarded = min(raw_awarded, float(student.total_max_marks))
    student.total_marks_awarded = raw_awarded
    student.compute_percentage()


def _apply_review(session, student, q, new_score, reviewer, note, action):
    update_question_override(
        session_id=session.session_id,
        student_name_or_id=student.student_name_or_id,
        question_number=str(q.question_number),
        new_marks=float(new_score),
        reviewed_by=reviewer,
        note=note or None,
        action=action,
    )
    if q.ai_marks is None:
        q.ai_marks = q.marks_awarded
    q.marks_awarded = float(new_score)
    q.is_correct = abs(q.marks_awarded - q.max_marks) < 0.01 and q.max_marks > 0
    q.manually_reviewed = True
    q.reviewed_by = reviewer
    q.review_note = note or None
    q.confidence_score = 1.0
    _recompute(session, student)
    session.students_needing_review = sum(1 for r in session.student_results if r.has_flags())


def render_review_page():
    """Renders the manual review interface for flagged answers."""
    st.title("🔍 Manual Review")

    session = st.session_state.get("grading_session")
    if not session or not session.student_results:
        st.warning("No grading results found. Please run grading first.")
        return

    default_reviewer = st.session_state.get("reviewer_name") or st.session_state.get("authenticated_user") or ""
    reviewer = st.text_input(
        "Reviewer name (required — recorded in the audit log)",
        value=default_reviewer,
        key="reviewer_name_input",
    ).strip()
    st.session_state["reviewer_name"] = reviewer

    # Sheet-level warnings (e.g. handwriting not linked to any question, capped totals)
    warn_students = [s for s in session.student_results if getattr(s, "warnings", None)]
    if warn_students:
        with st.expander(f"⚠️ Sheet-level warnings for {len(warn_students)} student(s)", expanded=True):
            for s in warn_students:
                for w in s.warnings:
                    st.warning(f"**{s.student_name_or_id}**: {w}")

    students_with_flags = [
        (s_idx, s) for s_idx, s in enumerate(session.student_results) if s.has_flags()
    ]
    if not students_with_flags:
        st.success("🎉 No answers are waiting for review.")
    else:
        total_flags = sum(len(s.get_flagged_questions()) for _, s in students_with_flags)
        st.markdown(f"**{total_flags}** answer(s) across **{len(students_with_flags)}** student(s) need review.")

    if not reviewer and students_with_flags:
        st.info("Enter your name above to start reviewing.")
        return

    for s_idx, student in students_with_flags:
        label = student.student_name_or_id or f"Student {s_idx + 1}"
        detected = getattr(student, "detected_student_name", None)
        st.subheader(f"Student: {label}")
        if detected and detected.lower() not in label.lower():
            st.caption(f"Name/roll no. read from the sheet: **{detected}** — please confirm it matches the file.")

        for q_idx, q in enumerate(student.results):
            if not q.needs_review():
                continue
            key = f"{s_idx}_{q_idx}"
            icon = "🔴" if q.confidence_score < 0.5 else "🟠"
            with st.expander(f"{icon} Q{q.question_number} | AI score: {q.marks_awarded:g}/{q.max_marks:g}", expanded=False):
                st.markdown("**Why flagged:**")
                for r in (q.review_reasons or ["Low confidence."]):
                    st.markdown(f"- {r}")

                st.markdown("**Transcription (exactly as read by the AI):**")
                st.info(q.transcription or "(no handwriting linked to this question)")

                if q.criterion_results:
                    st.markdown("**Rubric criteria:**")
                    rows = [
                        {
                            "#": c.criterion_index + 1,
                            "Criterion": c.step_description,
                            "Verdict": c.verdict.replace("_", " "),
                            "Marks": f"{c.marks_awarded:g}/{c.allocated_marks:g}",
                            "Evidence": c.evidence,
                        }
                        for c in q.criterion_results
                    ]
                    st.dataframe(rows, hide_index=True, use_container_width=True)

                st.markdown("**AI feedback:**")
                st.write(q.step_by_step_feedback or "—")
                st.caption(f"Answer is on page {q.page_number} of the original sheet.")

                c1, c2 = st.columns([1, 2])
                with c1:
                    new_score = st.number_input(
                        "Final marks",
                        min_value=0.0,
                        max_value=float(q.max_marks),
                        value=float(q.marks_awarded),
                        step=0.5,
                        key=f"override_{key}",
                    )
                with c2:
                    note = st.text_input("Note (optional)", key=f"note_{key}")

                b1, b2 = st.columns(2)
                with b1:
                    if st.button("✅ Save reviewed marks", key=f"save_{key}", type="primary"):
                        action = "accept_ai" if abs(new_score - q.marks_awarded) < 1e-9 else "override"
                        _apply_review(session, student, q, new_score, reviewer, note, action)
                        st.success("Saved.")
                        st.rerun()
                with b2:
                    if st.button(f"👍 AI marks are correct ({q.marks_awarded:g})", key=f"accept_{key}"):
                        _apply_review(session, student, q, q.marks_awarded, reviewer, note, "accept_ai")
                        st.rerun()

    if students_with_flags:
        st.divider()
        with st.expander("Bulk accept (use with care)"):
            st.write(
                "Accepts the AI marks for **every** remaining flagged answer without individual review. "
                "Each acceptance is recorded in the audit log under your name."
            )
            confirm = st.checkbox(
                "I confirm I have checked these answers and accept the AI marks.",
                key="bulk_confirm",
            )
            if st.button("Accept all remaining AI marks", disabled=not confirm):
                for _, student in students_with_flags:
                    for q in list(student.get_flagged_questions()):
                        _apply_review(session, student, q, q.marks_awarded, reviewer, "bulk accept", "bulk_accept")
                st.success("All remaining answers accepted.")
                st.rerun()

    # Audit trail
    log = get_review_log(session.session_id)
    if log:
        st.divider()
        with st.expander(f"📜 Review audit log ({len(log)} entries)"):
            st.dataframe(
                [
                    {
                        "When (UTC)": r["created_at"][:19].replace("T", " "),
                        "Student": r["student_name_or_id"],
                        "Q": r["question_number"],
                        "AI marks": r["ai_marks"],
                        "Old": r["old_marks"],
                        "New": r["new_marks"],
                        "Reviewer": r["reviewed_by"],
                        "Action": r["action"],
                        "Note": r["note"],
                    }
                    for r in log
                ],
                hide_index=True,
                use_container_width=True,
            )
