"""
Tests for the v2 grading pipeline. The AI is mocked, so these run offline:
    python -m pytest -q
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import grading_engine  # noqa: E402
from core.models import (  # noqa: E402
    CriterionVerdict,
    ExamRubric,
    GradingCriterion,
    GradingOutput,
    QuestionAssessment,
    QuestionRubric,
    QuestionType,
    SheetTranscription,
    TranscribedSegment,
)
from core.scoring import (  # noqa: E402
    apply_second_pass,
    build_student_result,
    merge_transcriptions,
    normalize_question_number,
    rubric_warnings,
)


# ─── Fixtures ────────────────────────────────────────────────────────────────

def make_rubric():
    return ExamRubric(
        exam_title="Maths Test",
        total_marks=0,
        questions=[
            QuestionRubric(
                question_number="1", question_type=QuestionType.MATHEMATICAL, max_marks=5,
                model_answer="x = 2",
                criteria=[
                    GradingCriterion(step_description="Correct equation set up", allocated_marks=2),
                    GradingCriterion(step_description="Correct solving steps", allocated_marks=2),
                    GradingCriterion(step_description="Correct final answer", allocated_marks=1),
                ],
            ),
            QuestionRubric(
                question_number="2a", question_type=QuestionType.MCQ, max_marks=1, model_answer="(c)",
            ),
            QuestionRubric(
                question_number="3", question_type=QuestionType.SUBJECTIVE, max_marks=4,
                model_answer="Definition of a group",
            ),
        ],
    )


def seg(id_, label, page, text, illegible=False):
    return {
        "id": id_, "label": label, "is_continuation": False, "page_number": page, "text": text,
        "has_illegible_parts": illegible, "has_diagram": False, "diagram_description": None,
        "box_2d": [100, 100, 300, 900],
    }


# ─── normalisation ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw,expected", [
    ("Q1", "1"), ("Q.1", "1"), ("1.", "1"), ("Question 3", "3"), ("Ans 2(a)", "2a"),
    ("2 (a)", "2a"), ("Q2-a", "2a"), ("3.ii", "3ii"), ("Q. No. 4", "4"), ("", ""), (None, ""),
])
def test_normalize_question_number(raw, expected):
    assert normalize_question_number(raw) == expected


# ─── merging across chunks ───────────────────────────────────────────────────

def test_answer_split_across_chunks_is_stitched():
    chunk1 = SheetTranscription(student_name_or_id="Roll 7", segments=[
        TranscribedSegment(question_label="Q1", page_number=4, text="2x + 1 = 5"),
    ])
    chunk2 = SheetTranscription(segments=[
        TranscribedSegment(question_label=None, page_number=1, text="2x = 4, x = 2"),
        TranscribedSegment(question_label="Q2(a)", page_number=1, text="(c)"),
    ])
    segments, name = merge_transcriptions([(0, chunk1), (4, chunk2)])
    assert name == "Roll 7"
    assert [s["id"] for s in segments] == ["S1", "S2", "S3"]
    assert segments[1]["label"] == "Q1" and segments[1]["is_continuation"]
    assert segments[1]["page_number"] == 5  # absolute page number


# ─── scoring ─────────────────────────────────────────────────────────────────

def test_marks_computed_from_rubric_and_capped():
    rubric = make_rubric()
    segments = [seg("S1", "Q1", 1, "2x+1=5 ... x=2"), seg("S2", "2(a)", 2, "(c)")]
    out = GradingOutput(assessments=[
        QuestionAssessment(
            question_number="Q1", attempted=True, segment_ids=["S1"],
            criterion_verdicts=[
                CriterionVerdict(criterion_index=0, verdict="met"),
                CriterionVerdict(criterion_index=1, verdict="partially_met", partial_marks=1),
                CriterionVerdict(criterion_index=2, verdict="met"),
                CriterionVerdict(criterion_index=7, verdict="met"),  # bogus index → ignored
            ],
        ),
        QuestionAssessment(
            question_number="2a", attempted=True, segment_ids=["S2"],
            criterion_verdicts=[CriterionVerdict(criterion_index=0, verdict="met")],
        ),
        # Q3 missing from AI output
    ])
    res = build_student_result(rubric, out, segments)
    by_q = {g.question_number: g for g in res.results}

    assert by_q["1"].marks_awarded == 4.0           # 2 + 1 + 1
    assert by_q["1"].page_number == 1
    assert by_q["2a"].marks_awarded == 1.0
    assert by_q["3"].marks_awarded == 0.0           # missing → 0, and flagged
    assert by_q["3"].needs_review()
    assert res.total_marks_awarded == 5.0
    assert res.total_max_marks == 10.0              # sum of rubric, not AI's numbers
    assert len(res.results) == 3                    # every rubric question present


def test_partial_marks_out_of_range_are_halved():
    rubric = make_rubric()
    out = GradingOutput(assessments=[QuestionAssessment(
        question_number="1", attempted=True, segment_ids=["S1"],
        criterion_verdicts=[CriterionVerdict(criterion_index=0, verdict="partially_met", partial_marks=99)],
    )])
    res = build_student_result(rubric, out, [seg("S1", "1", 1, "work")])
    assert res.results[0].criterion_results[0].marks_awarded == 1.0


def test_mcq_is_checked_deterministically():
    rubric = make_rubric()
    out = GradingOutput(assessments=[QuestionAssessment(
        question_number="2a", attempted=True, segment_ids=["S1"],
        criterion_verdicts=[CriterionVerdict(criterion_index=0, verdict="met")],  # AI says correct…
    )])
    res = build_student_result(rubric, out, [seg("S1", "2a", 1, "(b)")])  # …but student wrote (b)
    q = [g for g in res.results if g.question_number == "2a"][0]
    assert q.marks_awarded == 0.0


def test_mcq_two_options_marked_is_flagged():
    rubric = make_rubric()
    out = GradingOutput(assessments=[QuestionAssessment(
        question_number="2a", attempted=True, segment_ids=["S1"],
        criterion_verdicts=[CriterionVerdict(criterion_index=0, verdict="met")],
    )])
    res = build_student_result(rubric, out, [seg("S1", "2a", 1, "(b) (c)")])
    q = [g for g in res.results if g.question_number == "2a"][0]
    assert q.needs_review()


def test_illegible_and_orphan_segments_are_flagged():
    rubric = make_rubric()
    out = GradingOutput(assessments=[QuestionAssessment(
        question_number="3", attempted=True, segment_ids=["S1"],
        criterion_verdicts=[CriterionVerdict(criterion_index=0, verdict="met")],
    )])
    segments = [seg("S1", "3", 1, "A group is a set with [illegible]", illegible=True),
                seg("S2", "7", 3, "some stray answer")]
    res = build_student_result(rubric, out, segments)
    q3 = [g for g in res.results if g.question_number == "3"][0]
    assert q3.needs_review()
    assert any("not linked" in w for w in res.warnings)


def test_choice_exam_total_is_capped():
    rubric = make_rubric()
    out = GradingOutput(assessments=[
        QuestionAssessment(question_number="1", attempted=True, segment_ids=["S1"],
                           criterion_verdicts=[CriterionVerdict(criterion_index=i, verdict="met") for i in range(3)]),
        QuestionAssessment(question_number="3", attempted=True, segment_ids=["S1"],
                           criterion_verdicts=[CriterionVerdict(criterion_index=0, verdict="met")]),
    ])
    res = build_student_result(rubric, out, [seg("S1", "1", 1, "x")], exam_total_marks=6)
    assert res.total_marks_awarded == 6
    assert res.warnings


def test_second_pass_disagreement_flags():
    rubric = make_rubric()
    segs = [seg("S1", "1", 1, "work")]
    full = GradingOutput(assessments=[QuestionAssessment(
        question_number="1", attempted=True, segment_ids=["S1"],
        criterion_verdicts=[CriterionVerdict(criterion_index=i, verdict="met") for i in range(3)])])
    low = GradingOutput(assessments=[QuestionAssessment(
        question_number="1", attempted=True, segment_ids=["S1"],
        criterion_verdicts=[CriterionVerdict(criterion_index=0, verdict="met")])])
    r1 = build_student_result(rubric, full, segs)
    r2 = build_student_result(rubric, low, segs)
    merged = apply_second_pass(r1, r2)
    q1 = [g for g in merged.results if g.question_number == "1"][0]
    assert q1.needs_review()
    assert q1.marks_awarded == 5.0


def test_rubric_warnings():
    rubric = make_rubric()
    rubric.questions[0].criteria[0].allocated_marks = 3  # criteria now sum to 6 ≠ 5
    assert any("criteria add up" in w for w in rubric_warnings(rubric))


# ─── End-to-end with mocked AI ───────────────────────────────────────────────

def test_grade_student_exam_end_to_end(monkeypatch):
    calls = []

    def fake_ai(prompt, response_schema, images=None, system_prompt=None, **kw):
        calls.append({"schema": response_schema.__name__, "n_images": len(images or []),
                      "system": system_prompt, "prompt": prompt})
        if response_schema is SheetTranscription:
            # Rubric must NOT be visible during transcription
            assert "x = 2" not in prompt and system_prompt is None
            first = len([c for c in calls if c["schema"] == "SheetTranscription"]) == 1
            if first:
                return SheetTranscription(segments=[
                    TranscribedSegment(question_label="Q1", page_number=2, text="2x+1=5"),
                ]).model_dump_json()
            return SheetTranscription(segments=[
                TranscribedSegment(question_label=None, page_number=1, text="x=2"),
                TranscribedSegment(question_label="2a", page_number=1, text="(c)"),
            ]).model_dump_json()
        assert "OFFICIAL RUBRIC" in system_prompt
        return GradingOutput(assessments=[
            QuestionAssessment(question_number="1", attempted=True, segment_ids=["S1", "S2"],
                               criterion_verdicts=[CriterionVerdict(criterion_index=i, verdict="met") for i in range(3)]),
            QuestionAssessment(question_number="2a", attempted=True, segment_ids=["S3"],
                               criterion_verdicts=[CriterionVerdict(criterion_index=0, verdict="met")]),
            QuestionAssessment(question_number="3", attempted=False),
        ]).model_dump_json()

    monkeypatch.setattr(grading_engine, "generate_content_with_fallback", fake_ai)
    pages = [b"\xff\xd8fake"] * 3
    res = grading_engine.grade_student_exam(
        pages, make_rubric(), api_key="sk-ant-test", model_name="claude-sonnet-5-5",
        provider="Anthropic Claude", pages_per_request=2, grading_passes=2,
    )
    by_q = {g.question_number: g for g in res.results}
    assert by_q["1"].transcription == "2x+1=5\nx=2"      # stitched across chunks
    assert by_q["1"].marks_awarded == 5
    assert by_q["3"].attempted is False and by_q["3"].marks_awarded == 0
    assert res.total_marks_awarded == 6
    assert res.model_used == "claude-sonnet-5-5"
    assert res.prompt_version == grading_engine.PROMPT_VERSION
    schemas = [c["schema"] for c in calls]
    assert schemas == ["SheetTranscription", "SheetTranscription", "GradingOutput", "GradingOutput"]


# ─── Database audit trail ────────────────────────────────────────────────────

def test_override_preserves_ai_marks_and_logs(tmp_path, monkeypatch):
    from core import database
    monkeypatch.setattr(database, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(database, "_DB_INITIALIZED_KEY", None)

    rubric = make_rubric()
    out = GradingOutput(assessments=[QuestionAssessment(
        question_number="3", attempted=True, segment_ids=["S1"],
        criterion_verdicts=[CriterionVerdict(criterion_index=0, verdict="partially_met", partial_marks=1)],
        needs_human_review=True, review_note="unclear",
    )])
    res = build_student_result(rubric, out, [seg("S1", "3", 1, "answer")])
    res.student_name_or_id = "Roll 1"
    database.save_or_update_session("s1", exam_title="T", rubric=rubric)
    database.save_student_evaluation("s1", res)
    database.update_question_override("s1", "Roll 1", "3", 3.0, reviewed_by="Dr. Rao", note="ok")

    loaded = database.load_full_session("s1")["grading_session"]
    q3 = [g for g in loaded.student_results[0].results if g.question_number == "3"][0]
    assert q3.marks_awarded == 3.0 and q3.ai_marks == 1.0
    assert q3.manually_reviewed and q3.reviewed_by == "Dr. Rao"
    assert not q3.needs_review()
    log = database.get_review_log("s1")
    assert log[0]["old_marks"] == 1.0 and log[0]["new_marks"] == 3.0


# ─── Evaluation ──────────────────────────────────────────────────────────────

def test_accuracy_comparison():
    from core.evaluation import ai_marks_dataframe, compare, load_teacher_csv
    from core.models import GradingSession

    rubric = make_rubric()
    out = GradingOutput(assessments=[QuestionAssessment(
        question_number="1", attempted=True, segment_ids=["S1"],
        criterion_verdicts=[CriterionVerdict(criterion_index=i, verdict="met") for i in range(3)])])
    res = build_student_result(rubric, out, [seg("S1", "1", 1, "x")])
    res.student_name_or_id = "Roll 1"
    session = GradingSession(session_id="x", exam_rubric=rubric)
    session.add_result(res)
    csv = b"student_id,question_number,teacher_marks\nRoll_1,Q1,4\nRoll 1,2(a),0\nRoll 1,3,0\nRoll 9,1,3\n"
    report = compare(ai_marks_dataframe(session), load_teacher_csv(csv))
    assert report["n"] == 3
    assert report["unmatched_teacher_rows"] == 1
    assert report["overall"]["mean_abs_error"] == pytest.approx(1 / 3, abs=1e-3)


# ─── Choice rules (Best N of M), DPDP privacy, Ollama cleanup & Batch API ────

def test_best_n_choice_rule_scoring():
    from core.models import ChoiceRule

    rubric = ExamRubric(
        exam_title="Optional Exam",
        total_marks=0,
        questions=[
            QuestionRubric(question_number="1", question_type=QuestionType.SUBJECTIVE, max_marks=5, model_answer="A"),
            QuestionRubric(question_number="2", question_type=QuestionType.SUBJECTIVE, max_marks=5, model_answer="B"),
            QuestionRubric(question_number="3", question_type=QuestionType.SUBJECTIVE, max_marks=5, model_answer="C"),
        ],
        choice_rules=[ChoiceRule(group_name="Section A", question_numbers=["1", "2", "3"], required_count=2)],
    )
    out = GradingOutput(assessments=[
        QuestionAssessment(question_number="1", attempted=True, segment_ids=["S1"],
                           criterion_verdicts=[CriterionVerdict(criterion_index=0, verdict="partially_met", partial_marks=2)]),
        QuestionAssessment(question_number="2", attempted=True, segment_ids=["S2"],
                           criterion_verdicts=[CriterionVerdict(criterion_index=0, verdict="met")]),
        QuestionAssessment(question_number="3", attempted=True, segment_ids=["S3"],
                           criterion_verdicts=[CriterionVerdict(criterion_index=0, verdict="partially_met", partial_marks=4)]),
    ])
    segs = [seg("S1", "1", 1, "a"), seg("S2", "2", 1, "b"), seg("S3", "3", 1, "c")]
    res = build_student_result(rubric, out, segs)
    by_q = {q.question_number: q for q in res.results}

    # Best 2 are Q2 (5) and Q3 (4) = 9; Q1 (2) excluded; max marks = 10
    assert by_q["2"].counted_in_total is True
    assert by_q["3"].counted_in_total is True
    assert by_q["1"].counted_in_total is False
    assert res.total_marks_awarded == 9.0
    assert res.total_max_marks == 10.0
    assert any("excluded extra attempt" in w for w in res.warnings)


def test_dpdp_header_masking_and_prompt():
    import io
    from PIL import Image
    from core.pdf_processor import mask_top_header_band

    assert "personal student names" in grading_engine.TRANSCRIPTION_PROMPT.lower()
    assert "[redacted_name]" in grading_engine.TRANSCRIPTION_PROMPT.lower()

    img = Image.new("RGB", (200, 200), color=(0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    masked = mask_top_header_band(buf.getvalue(), fraction=0.2)
    out_img = Image.open(io.BytesIO(masked))
    # Top band becomes white while bottom stays dark
    assert out_img.getpixel((100, 10))[0] > 240
    assert out_img.getpixel((100, 150))[0] < 20


def test_no_ollama_left_in_core():
    core_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "core")
    for fn in ("ai_client.py", "handwriting_ocr.py", "rubric_parser.py", "grading_engine.py"):
        text = open(os.path.join(core_dir, fn)).read().lower()
        assert "ollama" not in text, f"Found leftover 'ollama' reference in {fn}"


def test_batch_grader_two_stage_flow(tmp_path, monkeypatch):
    import fitz
    from core import batch_grader, database

    monkeypatch.setattr(database, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "batch.db"))
    monkeypatch.setattr(database, "_DB_INITIALIZED_KEY", None)

    doc = fitz.open()
    doc.new_page()
    pdf_bytes = doc.tobytes()

    submitted = []
    def fake_submit(provider, model_name, api_key, workspace_id, items, response_schema, system_prompt=None, display_name=""):
        bid = f"batch_{len(submitted) + 1}"
        submitted.append({"id": bid, "items": items, "schema": response_schema.__name__})
        return bid

    def fake_status(batch_id, provider, api_key, workspace_id=""):
        return {"done": True, "failed": False, "raw_state": "ended", "succeeded": 1, "errored": 0}

    def fake_fetch(batch_id, provider, api_key, workspace_id, ordered_custom_ids):
        if batch_id == "batch_1":
            return {
                ordered_custom_ids[0]: SheetTranscription(segments=[
                    TranscribedSegment(question_label="1", page_number=1, text="2x=4, x=2"),
                    TranscribedSegment(question_label="2a", page_number=1, text="(c)"),
                ]).model_dump_json()
            }
        return {
            cid: GradingOutput(assessments=[
                QuestionAssessment(question_number="1", attempted=True, segment_ids=["S1"],
                                   criterion_verdicts=[CriterionVerdict(criterion_index=i, verdict="met") for i in range(3)]),
                QuestionAssessment(question_number="2a", attempted=True, segment_ids=["S2"],
                                   criterion_verdicts=[CriterionVerdict(criterion_index=0, verdict="met")]),
            ]).model_dump_json()
            for cid in ordered_custom_ids
        }

    monkeypatch.setattr(batch_grader, "_submit_provider_batch", fake_submit)
    monkeypatch.setattr(batch_grader, "get_batch_status", fake_status)
    monkeypatch.setattr(batch_grader, "_fetch_batch_outputs", fake_fetch)

    rubric = make_rubric()
    jobs = [{"label": "Roll 101", "filename": "Roll_101.pdf", "bytes": pdf_bytes, "rotation": 0}]
    b1 = batch_grader.submit_transcription_batch(
        "sess_b", jobs, rubric, api_key="sk-ant-test", model_name="claude-sonnet-5-5",
        provider="Anthropic Claude", grading_passes=2,
    )
    assert b1 == "batch_1"

    step1 = batch_grader.advance_or_collect_batch(b1, rubric, api_key="sk-ant-test", pdf_bytes_map={"Roll_101.pdf": pdf_bytes})
    assert step1["stage"] == "grade" and step1["new_batch_id"] == "batch_2"

    step2 = batch_grader.advance_or_collect_batch("batch_2", rubric, api_key="sk-ant-test", pdf_bytes_map={"Roll_101.pdf": pdf_bytes})
    assert step2["completed"] is True
    loaded = database.load_full_session("sess_b")["grading_session"]
    assert loaded.total_students == 1
    assert loaded.student_results[0].total_marks_awarded == 6.0


def test_faculty_authentication(tmp_path, monkeypatch):
    from core import auth, database

    monkeypatch.setattr(database, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "auth.db"))
    monkeypatch.setattr(database, "_DB_INITIALIZED_KEY", None)

    assert auth.count_users() == 0
    u = auth.create_user("DrRao", "secret123", "Dr. Rao", email="rao@upgrad.com", role="admin")
    assert u["username"] == "drrao" and u["role"] == "admin"
    assert auth.count_users() == 1

    assert auth.authenticate_user("drrao", "wrongpass") is None
    logged_in = auth.authenticate_user("DrRao", "secret123")
    assert logged_in is not None and logged_in["full_name"] == "Dr. Rao"

    auth.update_user_password("drrao", "newpass456")
    assert auth.authenticate_user("drrao", "secret123") is None
    assert auth.authenticate_user("drrao", "newpass456") is not None

    auth.set_user_active("drrao", False)
    assert auth.authenticate_user("drrao", "newpass456") is None
    auth.set_user_active("drrao", True)
    assert auth.authenticate_user("drrao", "newpass456") is not None

    auth.update_user_profile("drrao", "Prof. Bhavinhya Rao", email="b.rao@upgrad.com")
    auth.set_user_role("drrao", "faculty")
    prof = auth.get_user("drrao")
    assert prof["full_name"] == "Prof. Bhavinhya Rao" and prof["email"] == "b.rao@upgrad.com" and prof["role"] == "faculty"

    assert auth.delete_user("drrao") is True
    assert auth.count_users() == 0

    monkeypatch.setenv("ADMIN_USERNAME", "superadmin")
    monkeypatch.setenv("ADMIN_PASSWORD", "AdminPass99")
    monkeypatch.setenv("ADMIN_NAME", "System Admin")
    assert auth.ensure_admin_from_env() is True
    assert auth.authenticate_user("superadmin", "AdminPass99")["role"] == "admin"


def test_delete_and_replace_answer_sheet(tmp_path, monkeypatch):
    from core import database

    monkeypatch.setattr(database, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "sheets.db"))
    monkeypatch.setattr(database, "_DB_INITIALIZED_KEY", None)

    rubric = make_rubric()
    database.save_or_update_session("s_del", exam_title="Exam", rubric=rubric)
    database.save_file("s_del", "answer_sheet", "Roll_101.pdf", b"%PDF-old-101")
    database.save_file("s_del", "answer_sheet", "Roll_102.pdf", b"%PDF-102")

    out = GradingOutput(assessments=[QuestionAssessment(
        question_number="1", attempted=True, segment_ids=["S1"],
        criterion_verdicts=[CriterionVerdict(criterion_index=0, verdict="met")],
    )])
    res = build_student_result(rubric, out, [seg("S1", "1", 1, "ans")])
    res.student_name_or_id = "Roll 101"
    res.source_filename = "Roll_101.pdf"
    database.save_student_evaluation("s_del", res)

    # Re-upload / replace Roll_101.pdf
    database.save_file("s_del", "answer_sheet", "Roll_101.pdf", b"%PDF-new-101")
    database.delete_student_evaluation_by_file("s_del", "Roll_101.pdf")
    files = {f.name: f.getvalue() for f in database.get_files_for_session("s_del", "answer_sheet")}
    assert files["Roll_101.pdf"] == b"%PDF-new-101"
    assert database.load_full_session("s_del")["grading_session"] is None

    # Delete Roll_102.pdf only
    assert database.delete_file("s_del", "answer_sheet", "Roll_102.pdf") is True
    remaining = [f.name for f in database.get_files_for_session("s_del", "answer_sheet")]
    assert remaining == ["Roll_101.pdf"]


def test_save_and_clear_api_key(tmp_path, monkeypatch):
    from core import database

    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "test_keys.db"))
    monkeypatch.setattr(database, "DATABASE_URL", "")
    database.init_db()

    # Global fallback key
    database.save_api_key("Anthropic Claude", "sk-ant-global-123")
    assert database.get_saved_api_key("Anthropic Claude") == "sk-ant-global-123"
    assert database.get_saved_api_key("Anthropic Claude", "prof_a") == "sk-ant-global-123"

    # Per-user key overrides global fallback
    database.save_api_key("Anthropic Claude", "sk-ant-user-456", "prof_a")
    database.save_api_key("Google Gemini", "AIzaSy-user-789", "prof_a")
    assert database.get_saved_api_key("Anthropic Claude", "prof_a") == "sk-ant-user-456"
    assert database.get_saved_api_key("Google Gemini", "prof_a") == "AIzaSy-user-789"
    assert database.get_saved_api_key("Anthropic Claude", "prof_b") == "sk-ant-global-123"

    # Clearing user key removes user-scoped entry (falls back to global if present)
    database.delete_saved_api_key("Google Gemini", "prof_a")
    assert database.get_saved_api_key("Google Gemini", "prof_a") == ""

    database.delete_saved_api_key("Anthropic Claude", "prof_a")
    assert database.get_saved_api_key("Anthropic Claude", "prof_a") == ""
    assert database.get_saved_api_key("Anthropic Claude") == ""


def test_delete_student_evaluations(tmp_path, monkeypatch):
    from core import database
    from core.models import GradingSession, StudentGradingResult, GradedQuestion, ExamRubric, QuestionRubric

    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "test_del_eval.db"))
    monkeypatch.setattr(database, "DATABASE_URL", "")
    database.init_db()

    rubric = ExamRubric(
        exam_title="Midterm",
        total_marks=10.0,
        questions=[QuestionRubric(question_number="1", question_type="subjective", max_marks=10.0, model_answer="A")],
    )
    s1 = StudentGradingResult(
        student_name_or_id="Roll 101",
        source_filename="Roll_101.pdf",
        total_marks_awarded=8.0,
        total_max_marks=10.0,
        percentage=80.0,
        results=[GradedQuestion(question_number="1", marks_awarded=8.0, max_marks=10.0)],
    )
    s2 = StudentGradingResult(
        student_name_or_id="Roll 102",
        source_filename="Roll_102.pdf",
        total_marks_awarded=6.0,
        total_max_marks=10.0,
        percentage=60.0,
        results=[GradedQuestion(question_number="1", marks_awarded=6.0, max_marks=10.0)],
    )
    session = GradingSession(session_id="s_eval_del", exam_rubric=rubric, student_results=[s1, s2])
    database.save_entire_grading_session(session)

    loaded = database.load_full_session("s_eval_del")
    assert len(loaded["grading_session"].student_results) == 2

    # Delete single student evaluation
    assert database.delete_student_evaluation("s_eval_del", "Roll 101", "Roll_101.pdf") is True
    loaded2 = database.load_full_session("s_eval_del")
    remaining = [r.student_name_or_id for r in loaded2["grading_session"].student_results]
    assert remaining == ["Roll 102"]

    # Delete all remaining student evaluations
    assert database.delete_all_student_evaluations("s_eval_del") is True
    loaded3 = database.load_full_session("s_eval_del")
    assert loaded3["grading_session"] is None or loaded3["grading_session"].student_results == []


def test_rubric_parser_docx_normalization_and_scanned_pdf(monkeypatch):
    import io
    import json
    import fitz
    from docx import Document
    from core import rubric_parser

    # 1. Build a DOCX with paragraph + table with merged cells in order
    doc = Document()
    doc.add_paragraph("Q1. State Ohm's Law. [2 marks]")
    tbl = doc.add_table(rows=1, cols=2)
    tbl.cell(0, 0).text = "Formula"
    tbl.cell(0, 1).text = "V = I * R (2 marks)"
    buf = io.BytesIO()
    doc.save(buf)
    extracted = rubric_parser.extract_text_from_file_bytes(buf.getvalue(), "rubric.docx")
    assert "State Ohm's Law" in extracted
    assert "V = I * R" in extracted

    # 2. Verify AI output normalization (case-insensitive question_type, missing criteria, computed total_marks)
    captured = {}

    def fake_gen(**kwargs):
        captured["images"] = kwargs.get("images")
        captured["schema"] = kwargs.get("response_schema")
        captured["fallback"] = kwargs.get("allow_model_fallback")
        return json.dumps({
            "exam_title": "Physics Quiz",
            "subject": "Physics",
            "total_marks": 0,
            "instructions": "",
            "questions": [
                {
                    "question_number": "1",
                    "question_type": "Multiple Choice",
                    "question_text": "Unit of resistance?",
                    "max_marks": 2.0,
                    "model_answer": "(b) Ohm",
                    "criteria": [],
                },
                {
                    "question_number": "2",
                    "question_type": "Math Derivation",
                    "question_text": "Derive V=IR",
                    "max_marks": 8.0,
                    "model_answer": "V = IR",
                    "criteria": [{"step_description": "Correct proof", "allocated_marks": 8.0}],
                },
            ],
            "choice_rules": [
                {"group_name": "BadRule", "question_numbers": [], "required_count": 0},
            ],
        })

    monkeypatch.setattr(rubric_parser, "generate_content_with_fallback", fake_gen)

    # Create a blank scanned PDF (0 text -> triggers image rendering)
    pdf_doc = fitz.open()
    pdf_doc.new_page(width=400, height=400)
    scanned_pdf_bytes = pdf_doc.tobytes()
    pdf_doc.close()

    parsed = rubric_parser.parse_rubric_document(
        file_bytes=buf.getvalue(),
        filename="rubric.docx",
        api_key="AIza-test-key",
        question_paper_bytes=scanned_pdf_bytes,
        question_paper_filename="qp_scanned.pdf",
    )
    assert captured["fallback"] is True
    assert len(captured["images"]) == 1  # scanned PDF page was attached as an image
    assert "question_paper_text" not in captured["schema"].model_fields
    assert parsed.total_marks == 10.0
    assert parsed.questions[0].question_type.value == "mcq"
    assert parsed.questions[1].question_type.value == "mathematical"
    assert len(parsed.questions[0].criteria) == 1
    assert parsed.choice_rules == []  # invalid rule filtered safely

    # 3. Verify AI failures are surfaced instead of silently returning dummy questions
    def fake_fail(**kwargs):
        raise RuntimeError("Invalid API key")

    monkeypatch.setattr(rubric_parser, "generate_content_with_fallback", fake_fail)
    try:
        rubric_parser.parse_rubric_document(
            file_bytes=buf.getvalue(),
            filename="rubric.docx",
            api_key="AIza-bad-key",
        )
        raise AssertionError("Expected RuntimeError when AI fails")
    except RuntimeError as exc:
        assert "Invalid API key" in str(exc)


def test_claude_tool_choice_auto_fallback(monkeypatch):
    import json
    from types import SimpleNamespace
    from pydantic import BaseModel
    from core import ai_client

    class _Out(BaseModel):
        value: int

    ai_client._NO_FORCED_TOOL_MODELS.clear()
    seen_choices = []

    class _FakeMessages:
        def __init__(self):
            self.calls = 0

        def create(self, **kwargs):
            seen_choices.append(kwargs.get("tool_choice"))
            self.calls += 1
            if kwargs.get("tool_choice") == {"type": "tool", "name": "submit_result"}:
                raise RuntimeError(
                    "Error code: 400 - {'type': 'error', 'error': {'type': 'invalid_request_error', "
                    "'message': 'tool_choice: type \"tool\" and \"any\" are not supported for this model.'}}"
                )
            if self.calls == 2:
                return SimpleNamespace(
                    stop_reason="end_turn",
                    content=[SimpleNamespace(type="tool_use", input={"value": 42})],
                )
            return SimpleNamespace(
                stop_reason="end_turn",
                content=[SimpleNamespace(type="text", text="Here is JSON:\n```json\n{\"value\": 99}\n```")],
            )

    fake_client = SimpleNamespace(messages=_FakeMessages())
    monkeypatch.setattr(ai_client, "_claude_client", lambda api_key, ws_id=None: fake_client)

    out1 = ai_client._call_claude_multimodal(
        api_key="sk-ant-test",
        prompt="test",
        images=[],
        response_schema=_Out,
        preferred_model="claude-opus-5-5",
    )
    assert json.loads(out1) == {"value": 42}
    assert "claude-opus-5-5" in ai_client._NO_FORCED_TOOL_MODELS
    assert seen_choices == [{"type": "tool", "name": "submit_result"}, {"type": "auto"}]

    # Subsequent call uses 'auto' immediately and handles plain JSON text response
    out2 = ai_client._call_claude_multimodal(
        api_key="sk-ant-test",
        prompt="test2",
        images=[],
        response_schema=_Out,
        preferred_model="claude-opus-5-5",
    )
    assert json.loads(out2) == {"value": 99}
    assert seen_choices[-1] == {"type": "auto"}


def test_mcq_option_with_text_not_falsely_flagged():
    rubric = make_rubric()  # 2a has model_answer '(c)'
    out = GradingOutput(assessments=[QuestionAssessment(
        question_number="2a", attempted=True, segment_ids=["S1"],
        criterion_verdicts=[CriterionVerdict(criterion_index=0, verdict="not_met")],  # AI misread
    )])
    res = build_student_result(rubric, out, [seg("S1", "2a", 1, "(c) a constant value of 5")])
    q = [g for g in res.results if g.question_number == "2a"][0]
    assert q.marks_awarded == 1.0
    assert not q.needs_review()


def test_vercel_serverless_compatibility(tmp_path, monkeypatch):
    from core import evaluation, report_generator, database
    from core.models import GradingSession, StudentGradingResult, GradedQuestion

    # 1. Pure-Python evaluation fallback when pandas is absent (Vercel bundle)
    rubric = make_rubric()
    out = GradingOutput(assessments=[QuestionAssessment(
        question_number="1", attempted=True, segment_ids=["S1"],
        criterion_verdicts=[CriterionVerdict(criterion_index=i, verdict="met") for i in range(3)],
    )])
    res = build_student_result(rubric, out, [seg("S1", "1", 1, "x")])
    res.student_name_or_id = "Roll 1"
    session = GradingSession(session_id="v_test", exam_rubric=rubric)
    session.add_result(res)

    monkeypatch.setattr(evaluation, "pd", None)
    csv_data = b"student_id,question_number,teacher_marks\nRoll_1,Q1,4\nRoll 1,2(a),0\nRoll 1,3,0\nRoll 9,1,3\n"
    report = evaluation.compare(evaluation.ai_marks_dataframe(session), evaluation.load_teacher_csv(csv_data))
    assert report["n"] == 3
    assert report["unmatched_teacher_rows"] == 1
    assert report["overall"]["mean_abs_error"] == pytest.approx(1 / 3, abs=1e-3)

    # 2. Report generator (Excel + CSV + PDF report card) without pandas
    excel_bytes, csv_bytes = report_generator.generate_report_bytes(session)
    assert excel_bytes[:2] == b"PK"  # valid .xlsx zip container
    assert b"Roll 1" in csv_bytes

    # 3. Database directory creation for arbitrary writable paths (/tmp on Vercel)
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "nested_tmp" / "grader.db"))
    monkeypatch.setattr(database, "DATABASE_URL", "")
    database.init_db()
    assert (tmp_path / "nested_tmp" / "grader.db").exists()

    # 4. Sanitize Supabase/Vercel Postgres DSN query params unsupported by libpq
    cleaned = database._sanitize_pg_dsn(
        "postgres://u:p@aws-0-ap-south-1.pooler.supabase.com:6543/postgres?sslmode=require&supa=base-pooler.x&pgbouncer=true"
    )
    assert cleaned == "postgresql://u:p@aws-0-ap-south-1.pooler.supabase.com:6543/postgres?sslmode=require"






