import io
import os
import re
from typing import List, Optional

from docx import Document
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph
from pydantic import BaseModel, Field

from core.ai_client import (
    CLAUDE_MODELS,
    _safe_log,
    generate_content_with_fallback,
    is_claude_key,
)
from core.models import (
    ChoiceRule,
    ExamRubric,
    GradingCriterion,
    QuestionRubric,
    QuestionType,
)
from core.pdf_processor import extract_text_from_pdf, get_pdf_page_count, render_pdf_pages


class _CriterionAIOutput(BaseModel):
    step_description: str = Field(description="Concise description of expected step, concept, or keyword")
    allocated_marks: float = Field(description="Marks allocated for this step")
    keywords_or_formula: List[str] = Field(default_factory=list)


class _QuestionAIOutput(BaseModel):
    question_number: str = Field(description="Question identifier such as '1', '2a', '3.i'")
    question_type: str = Field(
        default="subjective",
        description="One of: mcq, subjective, numerical, mathematical",
    )
    question_text: str = Field(default="", description="Question prompt/statement and options if MCQ")
    max_marks: float = Field(description="Maximum marks for this question")
    model_answer: str = Field(default="", description="Expected correct answer or model solution")
    criteria: List[_CriterionAIOutput] = Field(default_factory=list)


class _ChoiceRuleAIOutput(BaseModel):
    group_name: str = Field(default="Optional Section")
    question_numbers: List[str] = Field(default_factory=list)
    required_count: int = Field(default=1)


class _RubricAIOutput(BaseModel):
    exam_title: str = Field(default="Examination")
    subject: str = Field(default="")
    total_marks: float = Field(default=0.0)
    instructions: str = Field(default="")
    questions: List[_QuestionAIOutput] = Field(default_factory=list)
    choice_rules: List[_ChoiceRuleAIOutput] = Field(default_factory=list)


def _normalize_question_type(raw_type: Optional[str]) -> QuestionType:
    """Normalizes free-form question type strings into QuestionType enum values."""
    val = (raw_type or "").strip().lower()
    if any(k in val for k in ("mcq", "multiple", "choice", "objective")):
        return QuestionType.MCQ
    if any(k in val for k in ("math", "algebra", "calculus", "proof", "equation", "derive", "derivation")):
        return QuestionType.MATHEMATICAL
    if any(k in val for k in ("num", "calc", "compute", "integer")):
        return QuestionType.NUMERICAL
    return QuestionType.SUBJECTIVE


def _to_exam_rubric(ai_out: _RubricAIOutput, question_paper_text: Optional[str] = None) -> ExamRubric:
    """Validates and normalizes AI-extracted rubric structure into ExamRubric."""
    if not ai_out.questions:
        raise ValueError("AI did not extract any questions from the uploaded document(s).")

    questions: List[QuestionRubric] = []
    for idx, q in enumerate(ai_out.questions, 1):
        q_num = (q.question_number or "").strip() or str(idx)
        max_m = max(0.0, float(q.max_marks or 0.0))
        q_type = _normalize_question_type(q.question_type)
        q_text = (q.question_text or "").strip() or None
        model_ans = (q.model_answer or "").strip() or (q_text or "Refer to marking scheme.")

        criteria: List[GradingCriterion] = []
        for c in (q.criteria or []):
            desc = (c.step_description or "").strip()
            marks = max(0.0, float(c.allocated_marks or 0.0))
            if desc:
                criteria.append(
                    GradingCriterion(
                        step_description=desc,
                        allocated_marks=marks,
                        keywords_or_formula=[k for k in (c.keywords_or_formula or []) if str(k).strip()] or None,
                    )
                )

        if not criteria and max_m > 0:
            criteria.append(
                GradingCriterion(
                    step_description="Correct answer and supporting reasoning",
                    allocated_marks=max_m,
                    keywords_or_formula=None,
                )
            )

        questions.append(
            QuestionRubric(
                question_number=q_num,
                question_type=q_type,
                question_text=q_text,
                max_marks=max_m,
                model_answer=model_ans,
                criteria=criteria,
            )
        )

    choice_rules: List[ChoiceRule] = []
    for r in (ai_out.choice_rules or []):
        q_nums = [str(qn).strip() for qn in (r.question_numbers or []) if str(qn).strip()]
        req = int(r.required_count or 0)
        if q_nums and req >= 1:
            choice_rules.append(
                ChoiceRule(
                    group_name=(r.group_name or "").strip() or "Optional Section",
                    question_numbers=q_nums,
                    required_count=req,
                )
            )

    q_sum = sum(q.max_marks for q in questions)
    total_m = float(ai_out.total_marks or 0.0)
    if total_m <= 0:
        total_m = q_sum if q_sum > 0 else 100.0

    return ExamRubric(
        exam_title=(ai_out.exam_title or "").strip() or "Examination",
        subject=(ai_out.subject or "").strip() or None,
        total_marks=total_m,
        instructions=(ai_out.instructions or "").strip() or None,
        questions=questions,
        choice_rules=choice_rules,
        question_paper_text=question_paper_text,
    )


def _extract_table_lines(table: Table) -> List[str]:
    """Extracts rows from a Word table while deduplicating merged cells."""
    lines: List[str] = []
    for row in table.rows:
        seen_tcs = set()
        row_cells: List[str] = []
        for cell in row.cells:
            if cell._tc in seen_tcs:
                continue
            seen_tcs.add(cell._tc)
            cell_txt = " ".join(part.strip() for part in cell.text.splitlines() if part.strip())
            if cell_txt:
                row_cells.append(cell_txt)
        if row_cells:
            lines.append(" | ".join(row_cells))
    return lines


def _extract_text_from_docx(file_bytes: bytes) -> str:
    """Extracts all text from a Word (.docx) document in true document order."""
    try:
        doc = Document(io.BytesIO(file_bytes))
        full_text: List[str] = []

        # Include header text (often holds exam title / subject / total marks)
        for section in doc.sections:
            for p in section.header.paragraphs:
                if p.text.strip():
                    full_text.append(p.text.strip())

        for child in doc.element.body.iterchildren():
            if isinstance(child, CT_P):
                para = Paragraph(child, doc)
                txt = para.text.strip()
                if txt:
                    full_text.append(txt)
            elif isinstance(child, CT_Tbl):
                table = Table(child, doc)
                full_text.extend(_extract_table_lines(table))

        return "\n".join(full_text)
    except Exception as e:
        raise RuntimeError(f"Failed to extract text from DOCX: {e}")


def _extract_text_from_pdf(file_bytes: bytes) -> str:
    """Extracts all text from a PDF document."""
    try:
        return extract_text_from_pdf(file_bytes)
    except Exception as e:
        raise RuntimeError(f"Failed to extract text from PDF: {e}")


def _is_sparse_pdf_text(text: str, page_count: int) -> bool:
    """Returns True when PDF text extraction yielded too little text (likely a scanned PDF)."""
    non_ws = len(re.sub(r"\s+", "", text or ""))
    pages = max(1, int(page_count or 1))
    return non_ws < 80 or (non_ws / pages) < 40


def _build_fallback_rubric(raw_text: str) -> ExamRubric:
    """
    Basic regex fallback parser (retained for offline heuristics/tests).
    """
    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
    title = lines[0][:80] if lines else "Uploaded Examination"

    questions = []
    q_pattern = re.compile(
        r"^(?:Question|Q\.?|Que\.?)\s*(\d+[a-z]?|[a-z]|\d+)|^\s*(\d+)\.\s+",
        re.IGNORECASE,
    )
    marks_pattern = re.compile(
        r"\[(\d+(?:\.\d+)?)\s*(?:marks?|pts?|m)\]|\((\d+(?:\.\d+)?)\s*(?:marks?|pts?|m)\)|(\d+(?:\.\d+)?)\s*(?:marks?|pts?)",
        re.IGNORECASE,
    )

    for line in lines:
        match = q_pattern.search(line)
        if match:
            q_num = match.group(1) or match.group(2)
            marks_match = marks_pattern.search(line)
            marks = float(marks_match.group(1) or marks_match.group(2) or marks_match.group(3)) if marks_match else 5.0
            questions.append(
                QuestionRubric(
                    question_number=str(q_num),
                    question_type=QuestionType.SUBJECTIVE,
                    question_text=line[:250],
                    max_marks=marks,
                    model_answer="Refer to rubric document.",
                    criteria=[
                        GradingCriterion(
                            step_description="Correct reasoning and final answer",
                            allocated_marks=marks,
                            keywords_or_formula=[],
                        )
                    ],
                )
            )

    if not questions:
        questions.append(
            QuestionRubric(
                question_number="1",
                question_type=QuestionType.SUBJECTIVE,
                question_text="Exam Questions (Review Scheme in Editor)",
                max_marks=100.0,
                model_answer="Refer to document.",
                criteria=[
                    GradingCriterion(
                        step_description="Overall correctness and methodology",
                        allocated_marks=100.0,
                        keywords_or_formula=[],
                    )
                ],
            )
        )

    tot_marks = sum(q.max_marks for q in questions)
    return ExamRubric(
        exam_title=title,
        subject="General",
        total_marks=tot_marks,
        instructions="Extracted via fallback parser. Please review questions and marks in the Rubric Review tab.",
        questions=questions,
    )


def extract_text_from_file_bytes(file_bytes: bytes, filename: str) -> str:
    """Extracts raw text from either a PDF or DOCX file."""
    ext = os.path.splitext(filename.lower())[1]
    if ext == ".pdf":
        return _extract_text_from_pdf(file_bytes)
    elif ext == ".docx":
        return _extract_text_from_docx(file_bytes)
    else:
        raise ValueError(f"Unsupported file format: {ext}. Only .pdf and .docx are supported.")


def _structure_rubric_with_ai(
    raw_text: str,
    api_key: str,
    model_name: Optional[str] = None,
    workspace_id: Optional[str] = None,
    provider: Optional[str] = None,
    question_paper_text: Optional[str] = None,
    images: Optional[List[bytes]] = None,
    image_context_note: str = "",
) -> ExamRubric:
    """
    Converts raw text and/or scanned page images (rubric, question paper, or both)
    into a structured ExamRubric using Claude or Gemini.
    """
    if not (api_key or "").strip():
        raise ValueError("API key is required to parse the rubric.")

    trimmed_rubric = raw_text[:25000] if len(raw_text) > 25000 else raw_text
    trimmed_qp = (
        question_paper_text[:25000]
        if (question_paper_text and len(question_paper_text) > 25000)
        else question_paper_text
    )

    schema_rules = (
        "Extract an accurate, structured exam rubric matching the schema:\n"
        "1. 'exam_title', 'subject', 'total_marks' (numeric exam total), and 'instructions' (if any).\n"
        "2. 'questions': extract EVERY question and sub-question (e.g. '1', '2a', '2b', '3') completely:\n"
        "   - 'question_number': string identifier\n"
        "   - 'question_type': one of 'mcq', 'subjective', 'numerical', 'mathematical'\n"
        "   - 'question_text': exact question statement, MCQ options, and constraints\n"
        "   - 'max_marks': float marks allocated to this question\n"
        "   - 'model_answer': exact expected answer / solution steps\n"
        "   - 'criteria': 1-4 step-by-step marking criteria whose allocated_marks sum to max_marks\n"
        "3. 'choice_rules': if any section specifies 'Attempt any N of M questions' or optional groups, "
        "include {group_name, question_numbers, required_count}; otherwise [].\n"
    )

    sections: List[str] = []
    if trimmed_qp and trimmed_rubric:
        sections.append(
            "You are given BOTH the Official Question Paper and the Grading Rubric / Marking Scheme. "
            "Cross-reference both carefully so every question has its full prompt from the Question Paper "
            "and its marking criteria/model answer from the Rubric."
        )
        sections.append(f"### OFFICIAL QUESTION PAPER:\n{trimmed_qp}")
        sections.append(f"### GRADING RUBRIC / MARKING SCHEME:\n{trimmed_rubric}")
    elif trimmed_qp:
        sections.append(
            "You are given the Official Question Paper. Extract every question, its marks, and synthesize "
            "an accurate model answer and step-by-step marking criteria."
        )
        sections.append(f"### OFFICIAL QUESTION PAPER:\n{trimmed_qp}")
    elif trimmed_rubric:
        sections.append(
            "You are given the Grading Rubric / Marking Scheme. Extract every question, its marks, "
            "model answer, and step-by-step marking criteria."
        )
        sections.append(f"### GRADING RUBRIC / MARKING SCHEME:\n{trimmed_rubric}")
    else:
        sections.append(
            "The uploaded document(s) are scanned PDFs attached as page images. Read every attached page carefully "
            "to extract all questions, marks, model answers, and marking criteria."
        )

    if image_context_note:
        sections.append(f"### ATTACHED DOCUMENT IMAGES:\n{image_context_note}")

    prompt = (
        "You are an expert academic evaluator.\n\n"
        f"{schema_rules}\n"
        + "\n\n".join(sections)
    )

    default_claude = CLAUDE_MODELS[0] if CLAUDE_MODELS else "claude-sonnet-4-6"
    default_pref = default_claude if is_claude_key(api_key, provider) else "gemini-2.5-flash"

    json_text = generate_content_with_fallback(
        api_key=api_key,
        prompt=prompt,
        response_schema=_RubricAIOutput,
        images=images or [],
        preferred_model=model_name or default_pref,
        provider=provider,
        workspace_id=workspace_id,
        max_tokens=16000,
        allow_model_fallback=True,
    )

    ai_out = _RubricAIOutput.model_validate_json(json_text)
    return _to_exam_rubric(ai_out, question_paper_text=question_paper_text)


def parse_rubric_document(
    file_bytes: Optional[bytes] = None,
    filename: Optional[str] = None,
    api_key: str = "",
    model_name: Optional[str] = None,
    workspace_id: Optional[str] = None,
    provider: Optional[str] = None,
    question_paper_bytes: Optional[bytes] = None,
    question_paper_filename: Optional[str] = None,
) -> ExamRubric:
    """
    Main entry point to parse examination documents (Rubric Document, Question Paper, or both)
    and return a structured ExamRubric. Supports DOCX, text PDFs, and scanned PDFs.
    """
    if not file_bytes and not question_paper_bytes:
        raise ValueError("Please provide at least a Question Paper or a Rubric Document.")

    rubric_text = ""
    qp_text = ""
    attached_images: List[bytes] = []
    image_notes: List[str] = []

    if question_paper_bytes and question_paper_filename:
        qp_text = extract_text_from_file_bytes(question_paper_bytes, question_paper_filename)
        if question_paper_filename.lower().endswith(".pdf"):
            qp_pages = get_pdf_page_count(question_paper_bytes)
            if _is_sparse_pdf_text(qp_text, qp_pages):
                rendered = render_pdf_pages(
                    question_paper_bytes, dpi=160, enhance_handwriting=False
                )[:12]
                if rendered:
                    start_idx = len(attached_images) + 1
                    attached_images.extend(p.image_bytes for p in rendered)
                    end_idx = len(attached_images)
                    image_notes.append(
                        f"Images {start_idx}-{end_idx}: Official Question Paper ({question_paper_filename})"
                    )
                    _safe_log(
                        f"[RUBRIC_PARSER] Scanned Question Paper PDF detected ({len(rendered)} pages attached)."
                    )

    if file_bytes and filename:
        rubric_text = extract_text_from_file_bytes(file_bytes, filename)
        if filename.lower().endswith(".pdf"):
            r_pages = get_pdf_page_count(file_bytes)
            if _is_sparse_pdf_text(rubric_text, r_pages):
                remaining_slots = max(0, 16 - len(attached_images))
                if remaining_slots > 0:
                    rendered = render_pdf_pages(
                        file_bytes, dpi=160, enhance_handwriting=False
                    )[:remaining_slots]
                    if rendered:
                        start_idx = len(attached_images) + 1
                        attached_images.extend(p.image_bytes for p in rendered)
                        end_idx = len(attached_images)
                        image_notes.append(
                            f"Images {start_idx}-{end_idx}: Grading Rubric / Marking Scheme ({filename})"
                        )
                        _safe_log(
                            f"[RUBRIC_PARSER] Scanned Rubric PDF detected ({len(rendered)} pages attached)."
                        )

    if not rubric_text.strip() and not qp_text.strip() and not attached_images:
        raise ValueError("No text or readable pages could be extracted from the uploaded document(s).")

    return _structure_rubric_with_ai(
        raw_text=rubric_text,
        api_key=api_key,
        model_name=model_name,
        workspace_id=workspace_id,
        provider=provider,
        question_paper_text=qp_text if qp_text.strip() else None,
        images=attached_images,
        image_context_note="\n".join(image_notes),
    )
