"""
Deterministic scoring & merging logic for the v2 grading pipeline.

Everything in this module is plain Python with no AI calls, so it is fully unit-testable.
The AI only decides *which rubric criteria are met*; this module turns those verdicts
into marks using the rubric, so marks can never exceed the rubric's limits.
"""
import re
from typing import Dict, List, Optional, Tuple

from core.models import (
    CriterionResult,
    ExamRubric,
    GradedQuestion,
    GradingCriterion,
    GradingOutput,
    QuestionAssessment,
    QuestionRubric,
    QuestionType,
    SheetTranscription,
    StudentGradingResult,
    TranscribedSegment,
)

# Confidence values used when deriving confidence_score from review signals
CONFIDENCE_CLEAN = 1.0
CONFIDENCE_FLAGGED = 0.6


# ─── Question-number normalisation ───────────────────────────────────────────

_PREFIXES = ("question", "ques", "que", "qno", "qn", "q", "answer", "ans", "no")


def normalize_question_number(label: Optional[str]) -> str:
    """
    'Q.1 (a)' -> '1a', 'Ans 2.ii' -> '2ii', 'Question 3' -> '3', 'Q. No. 4' -> '4'.
    Returns '' for empty/None labels.
    """
    if not label:
        return ""
    s = re.sub(r"[\s.:\-#()\[\]{}_,;]+", "", str(label).strip().lower())
    changed = True
    while changed:
        changed = False
        for p in _PREFIXES:
            rest = s[len(p):]
            if s.startswith(p) and rest and (rest[0].isdigit() or rest[0] in "ivx"):
                s, changed = rest, True
                break
    return s


# ─── Transcription merging (fixes answers split across pages / chunks) ───────

def merge_transcriptions(
    chunk_transcriptions: List[Tuple[int, SheetTranscription]],
) -> Tuple[List[Dict], Optional[str]]:
    """
    Merges per-chunk transcriptions into a single ordered list of segments with
    absolute page numbers and stable IDs (S1, S2, ...).

    chunk_transcriptions: list of (page_offset, SheetTranscription) where page_offset
    is the number of pages before this chunk.

    Unlabelled segments (continuations) inherit the label of the previous labelled
    segment, even across chunk boundaries.
    """
    merged: List[Dict] = []
    detected_name: Optional[str] = None
    last_label: Optional[str] = None

    for page_offset, tr in chunk_transcriptions:
        if not detected_name and tr.student_name_or_id:
            detected_name = tr.student_name_or_id.strip() or None
        segs = sorted(tr.segments, key=lambda s: (s.page_number, (s.box_2d or [0])[0]))
        for seg in segs:
            label = (seg.question_label or "").strip() or None
            is_continuation = label is None
            if label is None:
                label = last_label
            else:
                last_label = label
            merged.append({
                "id": f"S{len(merged) + 1}",
                "label": label or "unlabelled",
                "is_continuation": is_continuation,
                "page_number": page_offset + max(1, seg.page_number),
                "text": seg.text or "",
                "has_illegible_parts": bool(seg.has_illegible_parts) or "[illegible]" in (seg.text or "").lower(),
                "has_diagram": bool(seg.has_diagram),
                "diagram_description": seg.diagram_description,
                "box_2d": list(seg.box_2d or [0, 0, 0, 0])[:4],
            })
    return merged, detected_name


def format_segments_for_prompt(segments: List[Dict]) -> str:
    """Renders merged segments as text for the grading prompt."""
    lines = []
    for s in segments:
        head = f"[{s['id']}] label: {s['label']} | page {s['page_number']}"
        if s["is_continuation"]:
            head += " | (continued from previous page)"
        if s["has_illegible_parts"]:
            head += " | contains [illegible] parts"
        lines.append(head)
        lines.append(s["text"].strip() or "(blank)")
        if s["has_diagram"] and s.get("diagram_description"):
            lines.append(f"(Diagram: {s['diagram_description']})")
        lines.append("")
    return "\n".join(lines).strip() or "(No handwriting was transcribed from this answer sheet.)"


# ─── Rubric helpers ──────────────────────────────────────────────────────────

def effective_criteria(q: QuestionRubric) -> List[GradingCriterion]:
    """Questions without explicit criteria get one implicit all-or-partial criterion."""
    if q.criteria:
        return list(q.criteria)
    return [GradingCriterion(
        step_description=f"Answer matches the model answer: {q.model_answer}",
        allocated_marks=float(q.max_marks),
    )]


def rubric_warnings(rubric: ExamRubric) -> List[str]:
    """Problems in the rubric that would make scoring unreliable."""
    warnings = []
    seen = {}
    for q in rubric.questions:
        key = normalize_question_number(q.question_number)
        if key in seen:
            warnings.append(f"Q{q.question_number}: duplicate question number (also '{seen[key]}').")
        seen[key] = q.question_number
        if q.criteria:
            crit_sum = sum(float(c.allocated_marks) for c in q.criteria)
            if abs(crit_sum - float(q.max_marks)) > 0.01:
                warnings.append(
                    f"Q{q.question_number}: criteria add up to {crit_sum:g} but max marks is {float(q.max_marks):g}. "
                    "Marks will be capped at max marks."
                )
    for rule in getattr(rubric, "choice_rules", None) or []:
        matched = [qn for qn in rule.question_numbers if normalize_question_number(qn) in seen]
        missing = [qn for qn in rule.question_numbers if normalize_question_number(qn) not in seen]
        if missing:
            warnings.append(f"Choice rule '{rule.group_name}' references unknown question(s): {missing}.")
        if rule.required_count > len(matched):
            warnings.append(
                f"Choice rule '{rule.group_name}' requires {rule.required_count} question(s) "
                f"but only {len(matched)} valid question(s) are listed."
            )
    return warnings


# ─── MCQ deterministic check ─────────────────────────────────────────────────

_OPTION_RE = re.compile(r"(?<![a-z])\(?([a-e])\)?(?![a-z])", re.IGNORECASE)
_MULTI_OPT_RE = re.compile(
    r"\(([a-e])\)|\b([a-e])\s*(?:,|/|or|and)\s*([a-e])\b",
    re.IGNORECASE,
)
_LEADING_OPT_RE = re.compile(
    r"^\s*(?:(?:q\.?\s*\d+\s*[:.\-]?\s*)?(?:ans(?:wer)?|option|opt)\s*[:.\-]?\s*)?\(?([a-e])\)?(?:\s*[:.\-)]|\s|$)",
    re.IGNORECASE,
)


def _has_multiple_options(text: str) -> bool:
    paren_opts = {m.lower() for m in re.findall(r"\(([a-e])\)", text, re.IGNORECASE)}
    if len(paren_opts) > 1:
        return True
    if re.search(r"\b([a-e])\b\s*(?:,|/|or|&)\s*\b([a-e])\b", text, re.IGNORECASE):
        pairs = re.findall(r"\b([a-e])\b\s*(?:,|/|or|&)\s*\b([a-e])\b", text, re.IGNORECASE)
        for x, y in pairs:
            if x.lower() != y.lower():
                return True
    if len(text.strip()) <= 12:
        raw_letters = {m.group(1).lower() for m in _OPTION_RE.finditer(text)}
        if len(raw_letters) > 1:
            return True
    return False


def _single_option(text: str) -> Optional[str]:
    """Returns the single option letter in an answer, or None if absent/ambiguous."""
    if not text:
        return None
    t = text.strip()
    if _has_multiple_options(t):
        return None
    # Explicit leading option marker e.g. '(b) a constant', 'Answer: c) Ohm', 'Option B'
    m_lead = _LEADING_OPT_RE.match(t)
    if m_lead:
        # Avoid mistaking English word 'a ...' as option 'a' unless explicitly marked like '(a)', 'a)', 'a.', or standalone 'a'/'A'
        letter = m_lead.group(1).lower()
        rest = t[m_lead.end():].strip()
        explicit_marker = bool(re.match(r"^\s*(?:(?:ans(?:wer)?|option|opt)\b|\([a-e]\)|[a-e]\s*[).:\-])", t, re.IGNORECASE))
        if explicit_marker or not rest:
            return letter
    t_low = re.sub(r"^(ans(wer)?|option|opt)\s*[:.\-]?\s*", "", t.lower())
    if len(t_low) > 25:
        return None
    letters = {m.group(1).lower() for m in _OPTION_RE.finditer(t_low)}
    return letters.pop() if len(letters) == 1 else None


def mcq_expected_option(q: QuestionRubric) -> Optional[str]:
    if q.question_type != QuestionType.MCQ:
        return None
    return _single_option(q.model_answer or "")


# ─── Scoring ─────────────────────────────────────────────────────────────────

def _round_marks(x: float) -> float:
    return round(float(x) + 1e-9, 2)


def score_question(
    q: QuestionRubric,
    assessment: Optional[QuestionAssessment],
    segments_by_id: Dict[str, Dict],
) -> GradedQuestion:
    """Computes marks for one rubric question from the AI's criterion verdicts."""
    criteria = effective_criteria(q)
    max_marks = float(q.max_marks)
    review_reasons: List[str] = []

    if assessment is None:
        return GradedQuestion(
            question_number=str(q.question_number),
            transcription="",
            marks_awarded=0.0,
            ai_marks=0.0,
            max_marks=max_marks,
            is_correct=False,
            attempted=False,
            step_by_step_feedback="The AI did not return an assessment for this question.",
            review_reasons=["AI returned no assessment for this question — check whether it was attempted."],
            confidence_score=CONFIDENCE_FLAGGED,
        )

    segs = [segments_by_id[sid] for sid in assessment.segment_ids if sid in segments_by_id]
    transcription = "\n".join(s["text"] for s in segs).strip()
    page_number = segs[0]["page_number"] if segs else 1
    box = segs[0]["box_2d"] if segs else [0, 0, 0, 0]
    if any(s["has_illegible_parts"] for s in segs):
        review_reasons.append("Parts of the handwriting could not be read ([illegible]).")
    unknown_ids = [sid for sid in assessment.segment_ids if sid not in segments_by_id]
    if unknown_ids:
        review_reasons.append(f"AI referenced unknown segments {unknown_ids}.")

    verdict_by_idx = {}
    for v in assessment.criterion_verdicts:
        if 0 <= v.criterion_index < len(criteria) and v.criterion_index not in verdict_by_idx:
            verdict_by_idx[v.criterion_index] = v

    crit_results: List[CriterionResult] = []
    if assessment.attempted:
        missing = [i for i in range(len(criteria)) if i not in verdict_by_idx]
        if missing:
            review_reasons.append(f"AI gave no verdict for criteria {[i + 1 for i in missing]} (scored 0).")

    for i, c in enumerate(criteria):
        alloc = float(c.allocated_marks)
        v = verdict_by_idx.get(i) if assessment.attempted else None
        if v is None:
            verdict, awarded, evidence = "not_met", 0.0, ""
        elif v.verdict == "met":
            verdict, awarded, evidence = "met", alloc, v.evidence
        elif v.verdict == "partially_met":
            pm = v.partial_marks
            if pm is None or pm <= 0 or pm >= alloc:
                pm = alloc / 2.0
            verdict, awarded, evidence = "partially_met", _round_marks(pm), v.evidence
        else:
            verdict, awarded, evidence = "not_met", 0.0, v.evidence
        crit_results.append(CriterionResult(
            criterion_index=i,
            step_description=c.step_description,
            allocated_marks=alloc,
            verdict=verdict,
            marks_awarded=awarded,
            evidence=evidence or "",
        ))

    marks = sum(cr.marks_awarded for cr in crit_results)
    marks = _round_marks(min(max(marks, 0.0), max_marks))

    # Deterministic MCQ override
    expected = mcq_expected_option(q)
    if expected and assessment.attempted:
        chosen = _single_option(transcription)
        if chosen is None:
            if _has_multiple_options(transcription) or len(transcription) <= 3:
                review_reasons.append("MCQ: could not identify exactly one chosen option.")
        else:
            det_marks = max_marks if chosen == expected else 0.0
            if abs(det_marks - marks) > 0.01:
                marks = det_marks
                for cr in crit_results:
                    cr.verdict = "met" if det_marks > 0 else "not_met"
                    cr.marks_awarded = cr.allocated_marks if det_marks > 0 else 0.0
                if marks > 0:
                    marks = max_marks

    # Symbolic/numeric formula check for mathematical and numerical questions
    feedback_text = assessment.feedback or ""
    if q.question_type in (QuestionType.MATHEMATICAL, QuestionType.NUMERICAL) and assessment.attempted:
        try:
            from core.math_parser import verify_math_answer
            math_check = verify_math_answer(transcription, q.model_answer or "")
            if math_check is not None:
                if math_check["matched"]:
                    note = f"Symbolic formula verification confirmed equivalence ({math_check['student_expr']})."
                    feedback_text = f"{feedback_text} {note}".strip() if feedback_text else note
                elif abs(marks - max_marks) < 0.01 and max_marks > 0:
                    review_reasons.append(
                        f"Symbolic check mismatch: student '{math_check['student_expr']}' vs model '{math_check['model_expr']}'."
                    )
        except Exception:
            pass

    if not assessment.attempted and segs:
        review_reasons.append("AI marked as not attempted, but handwriting was linked to it.")
    if assessment.needs_human_review:
        review_reasons.append(assessment.review_note or "AI flagged this answer as uncertain.")

    return GradedQuestion(
        question_number=str(q.question_number),
        transcription=transcription,
        marks_awarded=marks,
        ai_marks=marks,
        max_marks=max_marks,
        is_correct=abs(marks - max_marks) < 0.01 and max_marks > 0,
        attempted=bool(assessment.attempted),
        step_by_step_feedback=feedback_text,
        deduction_reasons=list(assessment.deduction_reasons or []),
        criterion_results=crit_results,
        review_reasons=review_reasons,
        confidence_score=CONFIDENCE_FLAGGED if review_reasons else CONFIDENCE_CLEAN,
        box_2d=[int(x) for x in box],
        page_number=int(page_number),
    )


def match_assessments(
    rubric: ExamRubric, output: GradingOutput
) -> Dict[str, QuestionAssessment]:
    """Maps rubric question numbers -> assessment, tolerant of 'Q1' vs '1' formatting."""
    by_norm: Dict[str, QuestionAssessment] = {}
    for a in output.assessments:
        key = normalize_question_number(a.question_number)
        if key and key not in by_norm:
            by_norm[key] = a
    result = {}
    for q in rubric.questions:
        a = by_norm.get(normalize_question_number(q.question_number))
        if a is not None:
            result[str(q.question_number)] = a
    return result


def apply_choice_rules(
    rubric: ExamRubric,
    graded: List[GradedQuestion],
) -> List[str]:
    """
    Applies optional/choice rules ('best N of M') by marking excess attempts as
    counted_in_total=False. Returns informational warnings for any excluded attempts.
    """
    for g in graded:
        g.counted_in_total = True

    rules = getattr(rubric, "choice_rules", None) or []
    if not rules:
        return []

    norm_to_indices: Dict[str, List[int]] = {}
    for idx, g in enumerate(graded):
        norm_to_indices.setdefault(normalize_question_number(g.question_number), []).append(idx)

    notes: List[str] = []
    for rule in rules:
        group_indices: List[int] = []
        seen_idx = set()
        for qn in rule.question_numbers:
            for idx in norm_to_indices.get(normalize_question_number(qn), []):
                if idx not in seen_idx:
                    seen_idx.add(idx)
                    group_indices.append(idx)

        if not group_indices:
            continue

        # Best N: highest marks first, then attempted, then rubric order
        ranked = sorted(
            group_indices,
            key=lambda i: (-float(graded[i].marks_awarded), -int(bool(graded[i].attempted)), i),
        )
        keep_n = max(1, int(rule.required_count))
        excluded = [graded[i] for i in ranked[keep_n:]]
        excluded_attempted = []
        for g in excluded:
            g.counted_in_total = False
            if g.attempted or g.marks_awarded > 0:
                excluded_attempted.append(f"Q{g.question_number} ({g.marks_awarded:g}/{g.max_marks:g})")

        if excluded_attempted:
            kept = [f"Q{graded[i].question_number}" for i in ranked[:keep_n]]
            notes.append(
                f"{rule.group_name} (best {keep_n}): counted {', '.join(kept)}; "
                f"excluded extra attempt(s): {', '.join(excluded_attempted)}."
            )
    return notes


def _effective_rubric_max(rubric: ExamRubric) -> float:
    rules = getattr(rubric, "choice_rules", None) or []
    if not rules:
        return sum(float(q.max_marks) for q in rubric.questions)
    in_any_group = set()
    choice_max = 0.0
    q_by_norm = {normalize_question_number(q.question_number): float(q.max_marks) for q in rubric.questions}
    for rule in rules:
        group_marks = []
        for qn in rule.question_numbers:
            k = normalize_question_number(qn)
            if k in q_by_norm and k not in in_any_group:
                in_any_group.add(k)
                group_marks.append(q_by_norm[k])
        group_marks.sort(reverse=True)
        choice_max += sum(group_marks[: max(1, int(rule.required_count))])
    mandatory_max = sum(
        float(q.max_marks)
        for q in rubric.questions
        if normalize_question_number(q.question_number) not in in_any_group
    )
    return mandatory_max + choice_max


def build_student_result(
    rubric: ExamRubric,
    output: GradingOutput,
    segments: List[Dict],
    exam_total_marks: Optional[float] = None,
) -> StudentGradingResult:
    """Scores every rubric question (unanswered ones get 0), applies choice rules, and totals them."""
    segments_by_id = {s["id"]: s for s in segments}
    matched = match_assessments(rubric, output)
    graded = [
        score_question(q, matched.get(str(q.question_number)), segments_by_id)
        for q in rubric.questions
    ]

    choice_notes = apply_choice_rules(rubric, graded)
    awarded = _round_marks(sum(g.marks_awarded for g in graded if g.counted_in_total))

    if exam_total_marks and float(exam_total_marks) > 0:
        total_max = float(exam_total_marks)
    elif rubric.total_marks and float(rubric.total_marks) > 0:
        total_max = float(rubric.total_marks)
    else:
        total_max = _effective_rubric_max(rubric)

    warnings = list(choice_notes)
    if awarded > total_max + 1e-6:
        warnings.append(
            f"Raw total {awarded:g} exceeds the exam total {total_max:g} (choice questions?). "
            "Total capped — please check which questions should count."
        )
        awarded = total_max

    # Handwriting that the AI did not attach to any question
    used = {sid for a in output.assessments for sid in a.segment_ids}
    orphan = [s for s in segments if s["id"] not in used and s["text"].strip()]
    if orphan:
        warnings.append(
            f"{len(orphan)} block(s) of handwriting were not linked to any question "
            f"(pages {sorted({s['page_number'] for s in orphan})}). Check for mis-numbered answers."
        )

    result = StudentGradingResult(
        total_marks_awarded=awarded,
        total_max_marks=total_max,
        results=graded,
        warnings=warnings,
    )
    result.compute_percentage()
    return result


def apply_second_pass(
    first: StudentGradingResult,
    second: StudentGradingResult,
    abs_threshold: float = 1.5,
    rel_threshold: float = 0.30,
) -> StudentGradingResult:
    """
    Flags questions where two independent grading passes disagree.
    Disagreement = |diff| >= max(abs_threshold, rel_threshold * max_marks) — but never
    more than the question's max marks, so small questions still get checked.
    Keeps first-pass marks; the reviewer decides.
    """
    second_by_q = {g.question_number: g for g in second.results}
    for g in first.results:
        other = second_by_q.get(g.question_number)
        if other is None:
            continue
        threshold = min(max(abs_threshold, rel_threshold * g.max_marks), max(g.max_marks, 0.01))
        if abs(g.marks_awarded - other.marks_awarded) >= threshold - 1e-9:
            g.review_reasons.append(
                f"Two grading passes disagreed: {g.marks_awarded:g} vs {other.marks_awarded:g} marks."
            )
            g.confidence_score = CONFIDENCE_FLAGGED
    return first
