"""
Grading engine — v2 two-step pipeline.

Step 1  TRANSCRIBE  The AI reads the handwriting WITHOUT seeing the rubric or model answers,
                    so it cannot "read" the expected answer into messy handwriting.
                    Pages are sent in chunks; answers that continue across pages/chunks are
                    stitched together in code (core.scoring.merge_transcriptions).

Step 2  GRADE       The AI receives the rubric (cached system prompt), the transcription and
                    (optionally) the page images, and returns a verdict per rubric criterion.
                    Marks are then computed in code from the rubric (core.scoring), so they
                    can never exceed the rubric's limits and skipped questions score 0.

Optional second grading pass: questions where two passes disagree are flagged for review.
"""
import json
from typing import Callable, List, Optional

from core.ai_client import generate_content_with_fallback, resolve_model_name
from core.models import ExamRubric, GradingOutput, SheetTranscription, StudentGradingResult
from core.scoring import (
    apply_second_pass,
    build_student_result,
    effective_criteria,
    format_segments_for_prompt,
    merge_transcriptions,
)

PROMPT_VERSION = "v2.1-2026-12"

# Question paper text above this length is truncated (with a visible warning).
QUESTION_PAPER_CHAR_LIMIT = 40000


# ─── Prompts ─────────────────────────────────────────────────────────────────

TRANSCRIPTION_PROMPT = """You are transcribing a student's handwritten exam answer sheet. You are NOT grading.

The images are pages {first_page}–{last_page} of the answer sheet (page numbers in your output must be 1–{n_pages}, relative to THIS set of images).
{continuation_hint}
Instructions:
1. Split the handwriting into segments: one segment per question/sub-question attempt, in reading order.
2. `question_label`: copy the label exactly as the student wrote it ("Q1", "2(a)", "Ans 3", "iv)"). If a block at the top of a page has no label because it continues the previous answer, set question_label to null.
3. `text`: transcribe VERBATIM, line by line. Use stroke geometry and surrounding sentence/equation context carefully to decipher cursive or messy handwriting accurately — never alter correct/incorrect numbers or fix mistakes, but do not give up prematurely on legible cursive words.
4. Maths: write every step clearly (or in LaTeX, e.g. $\\frac{{dy}}{{dx}} = 2x$). Pay special attention to signs (+ / -), exponents, subscripts, decimals, and fractions. Write "[struck out]" only where work is clearly crossed out.
5. Reserve `[illegible]` and `has_illegible_parts=true` ONLY for truly undecipherable smudges or garbled symbols where no coherent reading can be formed. Do NOT set `has_illegible_parts=true` if the words/symbols are readable from context.
6. MCQs: record the option letter and option text if written (e.g. "(b)" or "(b) Ohm's Law"). If two options are clearly marked/circled, record both.
7. Diagrams/graphs/tables: set `has_diagram=true` and describe all labels, axes, values, and relationships objectively.
8. `box_2d`: [ymin, xmin, ymax, xmax] of the segment on its page, normalised to 0–1000.
9. Privacy (DPDP): do NOT extract or output personal student names. Replace any visible personal name in the text with [REDACTED_NAME]. Put only a numeric roll/seat ID in `student_name_or_id` if visible, otherwise null.
"""

GRADING_SYSTEM_PROMPT = """You are an experienced, impartial academic examiner grading a student's answer sheet against the official rubric.

How to grade accurately:
- Grade EVERY rubric question independently. Return EXACTLY ONE assessment for EVERY rubric question using its exact `question_number`.
- If a question was not attempted anywhere on the sheet (including unchosen optional questions), set `attempted=false`, `segment_ids=[]`, `criterion_verdicts=[]`, and `needs_human_review=false`.
- Whenever `attempted=true`, you MUST return a verdict for EVERY `criterion_index` (`0` through `N-1`, where `N` is the number of criteria; a question with no explicit criteria has one criterion at index `0`):
    met            – clearly satisfied. Accept equivalent wording, equivalent mathematical forms/simplifications, valid alternative methods/proofs, and correct units even if worded differently from the model answer.
    partially_met  – partly satisfied; set `partial_marks` strictly between `0` and the criterion's `allocated_marks` proportional to how much of the step is right.
    not_met        – absent or fundamentally incorrect.
- Visual verification: when page images are attached, cross-check BOTH the transcription AND the page images directly (especially math signs, exponents, fractions, numbers, diagrams, and boxed final answers). If the transcription misread a symbol/word that is legible in the image, grade based on what is actually written on the page image without flagging minor OCR typos.
- `segment_ids`: link EVERY relevant segment ID (e.g. "S3", "S4") making up that answer — including continuations at the back/end of the booklet. Match by question content as well as labels if a student misnumbered or skipped prefixes.
- Quote brief supporting evidence from the answer in `evidence`.
- Follow any faculty grading instructions carefully (strictness, error-carried-forward, unit penalties, etc.).
- Reserve `needs_human_review=true` (with a concise `review_note`) STRICTLY for genuine blockers affecting >= 1 mark: e.g., a key formula/word is genuinely unreadable even in the attached page image, or two conflicting answers exist for the same question. Do NOT set `needs_human_review=true` simply because an answer is wrong, skipped, short, uses a valid alternative method, or has ordinary messy handwriting.
- `feedback`: 1–3 clear, constructive sentences addressed to the student explaining marks earned/deducted.

{instructions_section}{question_paper_section}OFFICIAL RUBRIC (JSON):
{rubric_json}
"""

GRADING_USER_PROMPT = """STUDENT ANSWER SHEET — TRANSCRIPTION ({n_pages} page(s)).
Each segment has an ID in [brackets]. Cross-check attached page images for equations, numbers, diagrams, and final answers.

{segments_text}

{images_note}Return one assessment for every rubric question: {question_numbers}."""


def _rubric_for_prompt(rubric: ExamRubric) -> str:
    """Rubric JSON with explicit criterion indices (and implicit criteria made explicit)."""
    questions = []
    for q in rubric.questions:
        crits = effective_criteria(q)
        questions.append({
            "question_number": q.question_number,
            "question_type": q.question_type.value if hasattr(q.question_type, "value") else str(q.question_type),
            "question_text": q.question_text,
            "max_marks": q.max_marks,
            "model_answer": q.model_answer,
            "criteria": [
                {
                    "criterion_index": i,
                    "step_description": c.step_description,
                    "allocated_marks": c.allocated_marks,
                    "keywords_or_formula": c.keywords_or_formula,
                }
                for i, c in enumerate(crits)
            ],
        })
    return json.dumps(
        {"exam_title": rubric.exam_title, "subject": rubric.subject, "questions": questions},
        indent=2,
        ensure_ascii=False,
    )


def question_paper_is_truncated(rubric: ExamRubric) -> bool:
    return len(getattr(rubric, "question_paper_text", None) or "") > QUESTION_PAPER_CHAR_LIMIT


def build_grading_system_prompt(rubric: ExamRubric) -> str:
    qp = getattr(rubric, "question_paper_text", None) or ""
    qp_section = ""
    if qp:
        qp_section = "OFFICIAL QUESTION PAPER:\n" + qp[:QUESTION_PAPER_CHAR_LIMIT]
        if len(qp) > QUESTION_PAPER_CHAR_LIMIT:
            qp_section += "\n[...question paper truncated...]"
        qp_section += "\n\n"
    instr = (rubric.instructions or "").strip()
    cal_section = ""
    try:
        from core.training import format_calibration_examples_for_prompt
        cal_section = format_calibration_examples_for_prompt(subject=rubric.subject, limit=5)
    except Exception:
        cal_section = ""
    instructions_section = (
        (f"GRADING INSTRUCTIONS FROM FACULTY:\n{instr}\n\n" if instr else "")
        + cal_section
    )
    return GRADING_SYSTEM_PROMPT.format(
        instructions_section=instructions_section,
        question_paper_section=qp_section,
        rubric_json=_rubric_for_prompt(rubric),
    )


# ─── Pipeline steps ──────────────────────────────────────────────────────────

def _chunk_pages(pages: List[bytes], chunk_size: int) -> List[List[bytes]]:
    chunk_size = max(1, int(chunk_size))
    return [pages[i:i + chunk_size] for i in range(0, len(pages), chunk_size)]


def transcribe_pages(
    page_images: List[bytes],
    ai_kwargs: dict,
    pages_per_request: int = 4,
):
    """Step 1: rubric-blind transcription, chunked, stitched across chunk boundaries."""
    chunk_results = []
    offset = 0
    last_label = None
    for chunk in _chunk_pages(page_images, pages_per_request):
        hint = ""
        if offset > 0:
            hint = (
                f"Earlier pages exist. The previous page ended inside the answer labelled "
                f"'{last_label}'. A block at the top of page 1 without its own label is a continuation — set its question_label to null.\n"
                if last_label else
                "Earlier pages exist. A block at the top of page 1 without its own label is a continuation — set its question_label to null.\n"
            )
        prompt = TRANSCRIPTION_PROMPT.format(
            first_page=offset + 1,
            last_page=offset + len(chunk),
            n_pages=len(chunk),
            continuation_hint=hint,
        )
        raw = generate_content_with_fallback(
            prompt=prompt,
            response_schema=SheetTranscription,
            images=chunk,
            **ai_kwargs,
        )
        tr = SheetTranscription.model_validate_json(raw)
        for seg in tr.segments:
            seg.page_number = min(max(1, seg.page_number), len(chunk))
        chunk_results.append((offset, tr))
        labelled = [s for s in sorted(tr.segments, key=lambda s: s.page_number) if s.question_label]
        if labelled:
            last_label = labelled[-1].question_label
        offset += len(chunk)
    return merge_transcriptions(chunk_results)


def grade_transcription(
    rubric: ExamRubric,
    segments: List[dict],
    page_images: List[bytes],
    ai_kwargs: dict,
    system_prompt: str,
    attach_images: bool,
    gemini_cache_name: Optional[str] = None,
) -> GradingOutput:
    """Step 2: rubric-based criterion verdicts."""
    images = page_images if attach_images else []
    images_note = (
        f"The {len(page_images)} page image(s) are attached in page order for checking diagrams or doubtful readings.\n\n"
        if images else ""
    )
    prompt = GRADING_USER_PROMPT.format(
        n_pages=len(page_images),
        segments_text=format_segments_for_prompt(segments),
        images_note=images_note,
        question_numbers=", ".join(str(q.question_number) for q in rubric.questions),
    )
    call_kwargs = dict(ai_kwargs)
    if gemini_cache_name:
        call_kwargs["gemini_cache_name"] = gemini_cache_name
    raw = generate_content_with_fallback(
        prompt=prompt,
        response_schema=GradingOutput,
        images=images,
        system_prompt=system_prompt,
        **call_kwargs,
    )
    return GradingOutput.model_validate_json(raw)


def grade_student_exam(
    page_images: List[bytes],
    rubric: ExamRubric,
    api_key: str,
    model_name: Optional[str] = None,
    workspace_id: Optional[str] = None,
    exam_total_marks: Optional[float] = None,
    provider: Optional[str] = None,
    pages_per_request: int = 6,
    attach_images_to_grading: bool = True,
    max_pages_with_images: int = 20,
    grading_passes: int = 1,
    progress: Optional[Callable[[str], None]] = None,
    gemini_cache_name: Optional[str] = None,
) -> StudentGradingResult:
    """
    Grades one student's answer sheet with the two-step pipeline.
    Raises RuntimeError on failure (the caller records it and moves on).
    """
    if not rubric.questions:
        raise RuntimeError("Rubric has no questions.")
    if not page_images:
        raise RuntimeError("Answer sheet has no pages.")

    ai_kwargs = dict(
        api_key=api_key,
        preferred_model=model_name,
        provider=provider,
        workspace_id=workspace_id,
    )
    say = progress or (lambda _m: None)

    try:
        say("Transcribing handwriting…")
        segments, detected_name = transcribe_pages(page_images, ai_kwargs, pages_per_request)

        system_prompt = build_grading_system_prompt(rubric)
        attach = attach_images_to_grading and len(page_images) <= max_pages_with_images

        say("Grading against rubric…")
        out1 = grade_transcription(
            rubric, segments, page_images, ai_kwargs, system_prompt, attach,
            gemini_cache_name=gemini_cache_name,
        )
        result = build_student_result(rubric, out1, segments, exam_total_marks)

        if grading_passes >= 2:
            say("Second grading pass (consistency check)…")
            out2 = grade_transcription(
                rubric, segments, page_images, ai_kwargs, system_prompt, attach,
                gemini_cache_name=gemini_cache_name,
            )
            result2 = build_student_result(rubric, out2, segments, exam_total_marks)
            result = apply_second_pass(result, result2)

        result.detected_student_name = detected_name
        result.model_used = resolve_model_name(api_key, provider, model_name)
        result.prompt_version = PROMPT_VERSION
        if question_paper_is_truncated(rubric):
            result.warnings.append(
                f"Question paper text was longer than {QUESTION_PAPER_CHAR_LIMIT} characters and was truncated for the AI."
            )
        return result
    except Exception as e:
        raise RuntimeError(f"Error grading student exam: {e}") from e
