"""
Pydantic data models for the Answer Sheet Auto-Grading System.

Defines structured schemas for:
- Exam rubrics (questions, criteria, marks)
- Grading results (transcriptions, scores, bounding boxes)
- Student results aggregation
"""

from pydantic import BaseModel, Field
from typing import List, Optional, Literal
from enum import Enum


# ─── Enums ────────────────────────────────────────────────────────────────────

class QuestionType(str, Enum):
    """Type of question on the answer sheet."""
    MCQ = "mcq"
    SUBJECTIVE = "subjective"
    NUMERICAL = "numerical"
    MATHEMATICAL = "mathematical"


class ReviewStatus(str, Enum):
    """Review status for a graded answer."""
    AUTO_APPROVED = "auto_approved"
    NEEDS_REVIEW = "needs_review"
    MANUALLY_REVIEWED = "manually_reviewed"


# ─── Rubric Models ───────────────────────────────────────────────────────────

class GradingCriterion(BaseModel):
    """A single grading criterion within a question's rubric."""
    step_description: str = Field(
        description="Description of the expected step, concept, or keyword"
    )
    allocated_marks: float = Field(
        description="Marks allocated for this specific criterion/step"
    )
    keywords_or_formula: Optional[List[str]] = Field(
        default=None,
        description="Key terms, formulas, or phrases that indicate this criterion is met"
    )


class QuestionRubric(BaseModel):
    """Rubric definition for a single question."""
    question_number: str = Field(
        description="Question identifier (e.g., '1', '2a', '3.ii')"
    )
    question_type: QuestionType = Field(
        description="Type of question: mcq, subjective, numerical, or mathematical"
    )
    question_text: Optional[str] = Field(
        default=None,
        description="The question text itself, if available"
    )
    max_marks: float = Field(
        description="Maximum marks for this question"
    )
    model_answer: str = Field(
        description="The expected correct answer or model solution"
    )
    criteria: List[GradingCriterion] = Field(
        default_factory=list,
        description="Detailed grading criteria for step-by-step marking"
    )


class ChoiceRule(BaseModel):
    """Defines an optional/choice section rule (e.g. attempt best N out of M questions)."""
    group_name: str = Field(
        default="Optional Section",
        description="Section or group label (e.g. 'Section B')"
    )
    question_numbers: List[str] = Field(
        default_factory=list,
        description="List of question numbers in this choice group (e.g. ['4', '5', '6', '7'])"
    )
    required_count: int = Field(
        ge=1,
        description="Maximum number of questions from this group that count toward total marks (best N)"
    )


class ExamRubric(BaseModel):
    """Complete rubric for an entire exam."""
    exam_title: str = Field(
        description="Title or name of the examination"
    )
    subject: Optional[str] = Field(
        default=None,
        description="Subject name (e.g., 'Physics', 'Mathematics')"
    )
    total_marks: float = Field(
        description="Total maximum marks for the entire exam"
    )
    instructions: Optional[str] = Field(
        default=None,
        description="Any special grading instructions"
    )
    questions: List[QuestionRubric] = Field(
        description="List of all question rubrics"
    )
    choice_rules: List[ChoiceRule] = Field(
        default_factory=list,
        description="Optional best-N-of-M choice section rules"
    )
    question_paper_text: Optional[str] = Field(
        default=None,
        description="Full text or content of the official Question Paper, if provided"
    )


# ─── Grading Result Models ───────────────────────────────────────────────────

class CriterionResult(BaseModel):
    """Per-criterion outcome, with marks computed in code from the rubric (not by the AI)."""
    criterion_index: int = Field(description="0-based index into the rubric question's criteria")
    step_description: str = Field(default="", description="Rubric criterion text")
    allocated_marks: float = Field(default=0.0, description="Marks allocated in the rubric")
    verdict: str = Field(default="not_met", description="met | partially_met | not_met")
    marks_awarded: float = Field(default=0.0, description="Marks awarded for this criterion")
    evidence: str = Field(default="", description="Quote from the student's answer supporting the verdict")


class GradedQuestion(BaseModel):
    """Result of grading a single question for a student."""
    question_number: str = Field(
        description="Question identifier matching the rubric"
    )
    transcription: str = Field(
        default="",
        description="AI-transcribed text of the student's handwritten answer"
    )
    marks_awarded: float = Field(
        description="Final marks for this answer (AI marks, or the reviewer's override)"
    )
    max_marks: float = Field(
        description="Maximum possible marks (from rubric)"
    )
    is_correct: bool = Field(
        default=False,
        description="Whether the answer is fully correct"
    )
    step_by_step_feedback: str = Field(
        default="",
        description="Detailed feedback explaining marks awarded/deducted"
    )
    deduction_reasons: List[str] = Field(
        default_factory=list,
        description="Specific reasons for any mark deductions"
    )
    confidence_score: float = Field(
        default=1.0,
        ge=0.0, le=1.0,
        description="Derived from review signals (illegible text, pass disagreement, AI self-flag). Below 0.85 = review"
    )
    box_2d: List[int] = Field(
        default_factory=lambda: [0, 0, 0, 0],
        description="Bounding box [ymin, xmin, ymax, xmax] normalized to 0-1000 scale"
    )
    page_number: int = Field(
        default=1,
        description="Page number where this answer appears (1-indexed)"
    )
    # ── Reliability / audit fields (added in v2 pipeline) ──
    attempted: bool = Field(default=True, description="False if the student did not attempt this question")
    counted_in_total: bool = Field(
        default=True,
        description="False when excluded from exam total by a best-N choice rule"
    )
    criterion_results: List[CriterionResult] = Field(
        default_factory=list, description="Per-criterion verdicts and marks"
    )
    ai_marks: Optional[float] = Field(
        default=None, description="Original AI-computed marks, preserved even after a manual override"
    )
    review_reasons: List[str] = Field(
        default_factory=list, description="Why this answer was flagged for human review"
    )
    manually_reviewed: bool = Field(default=False, description="True once a faculty member has reviewed it")
    reviewed_by: Optional[str] = Field(default=None)
    reviewed_at: Optional[str] = Field(default=None)
    review_note: Optional[str] = Field(default=None)

    def needs_review(self) -> bool:
        if self.manually_reviewed:
            return False
        return bool(self.review_reasons) or self.confidence_score < 0.85


class StudentGradingResult(BaseModel):
    """Complete grading result for a single student's answer sheet."""
    student_name_or_id: Optional[str] = Field(
        default=None,
        description="Student's name or roll number (extracted from sheet or filename)"
    )
    total_marks_awarded: float = Field(
        description="Sum of all marks awarded"
    )
    total_max_marks: float = Field(
        description="Sum of all max marks"
    )
    percentage: Optional[float] = Field(
        default=None,
        description="Percentage score"
    )
    results: List[GradedQuestion] = Field(
        description="Per-question grading results"
    )
    detected_student_name: Optional[str] = Field(
        default=None, description="Name/roll number the AI read from the sheet (for cross-checking only)"
    )
    source_filename: Optional[str] = Field(default=None, description="Uploaded PDF filename")
    model_used: Optional[str] = Field(default=None, description="Exact AI model used for this student")
    prompt_version: Optional[str] = Field(default=None, description="Grading prompt version")
    warnings: List[str] = Field(default_factory=list, description="Sheet-level warnings")

    def compute_percentage(self) -> float:
        """Calculate and set percentage."""
        if self.total_max_marks > 0:
            self.percentage = round(
                (self.total_marks_awarded / self.total_max_marks) * 100, 1
            )
        else:
            self.percentage = 0.0
        return self.percentage

    def get_flagged_questions(self) -> List[GradedQuestion]:
        """Get questions that still need manual review."""
        return [q for q in self.results if q.needs_review()]

    def has_flags(self) -> bool:
        """Check if any questions need manual review."""
        return len(self.get_flagged_questions()) > 0


# ─── Page Data Models ────────────────────────────────────────────────────────

class PageData(BaseModel):
    """Rendered page data from a PDF."""
    page_number: int = Field(description="1-indexed page number")
    width_pts: float = Field(description="Page width in PDF points")
    height_pts: float = Field(description="Page height in PDF points")
    image_bytes: bytes = Field(description="PNG image bytes of the rendered page")

    class Config:
        # Allow bytes field
        arbitrary_types_allowed = True


# ─── Session / Batch Models ──────────────────────────────────────────────────

class GradingSession(BaseModel):
    """Represents a complete grading session with multiple students."""
    session_id: str = Field(description="Unique session identifier")
    exam_rubric: ExamRubric = Field(description="The rubric used for grading")
    student_results: List[StudentGradingResult] = Field(
        default_factory=list,
        description="All student grading results"
    )
    total_students: int = Field(default=0, description="Total number of students graded")
    students_needing_review: int = Field(
        default=0, description="Count of students with flagged answers"
    )

    def add_result(self, result: StudentGradingResult):
        """Add a student result and update counts."""
        result.compute_percentage()
        self.student_results.append(result)
        self.total_students = len(self.student_results)
        self.students_needing_review = sum(
            1 for r in self.student_results if r.has_flags()
        )

    def get_class_average(self) -> float:
        """Calculate the class average percentage."""
        if not self.student_results:
            return 0.0
        percentages = [r.percentage or 0.0 for r in self.student_results]
        return round(sum(percentages) / len(percentages), 1)


# ─── LLM Output Schemas (v2 two-step pipeline) ───────────────────────────────
# These are what the AI returns. Marks are NOT taken from here directly; they are
# computed in core/scoring.py from the rubric.

class TranscribedSegment(BaseModel):
    """One contiguous block of student handwriting belonging to a single question."""
    question_label: Optional[str] = Field(
        default=None,
        description="Question label exactly as the student wrote it (e.g. 'Q1', '2(a)', 'Ans 3'). "
                    "null if the block has no label because it continues an answer from an earlier page."
    )
    page_number: int = Field(description="1-indexed page number within the images provided in THIS request")
    text: str = Field(
        description="Verbatim transcription. Use LaTeX for maths. Write [illegible] for any word/symbol you cannot read. "
                    "Never correct the student's mistakes."
    )
    has_illegible_parts: bool = Field(default=False, description="True if any part could not be read confidently")
    has_diagram: bool = Field(default=False, description="True if the block contains a diagram, graph or figure")
    diagram_description: Optional[str] = Field(default=None, description="Objective description of any diagram")
    box_2d: List[int] = Field(
        default_factory=lambda: [0, 0, 0, 0],
        description="[ymin, xmin, ymax, xmax] of the block, normalized 0-1000"
    )


class SheetTranscription(BaseModel):
    """Transcription of a set of answer-sheet pages."""
    student_name_or_id: Optional[str] = Field(
        default=None, description="Name or roll number written on the sheet header, if visible"
    )
    segments: List[TranscribedSegment] = Field(default_factory=list)


class CriterionVerdict(BaseModel):
    criterion_index: int = Field(description="0-based index of the rubric criterion")
    verdict: Literal["met", "partially_met", "not_met"]
    partial_marks: Optional[float] = Field(
        default=None, description="Only for partially_met: marks to award, strictly between 0 and allocated marks"
    )
    evidence: str = Field(
        default="", description="Short quote from the transcription that justifies the verdict ('' if not_met)"
    )


class QuestionAssessment(BaseModel):
    question_number: str = Field(description="Rubric question number EXACTLY as given in the rubric")
    attempted: bool = Field(description="Whether the student attempted this question at all")
    segment_ids: List[str] = Field(
        default_factory=list, description="IDs of transcription segments (e.g. 'S3') that contain this answer"
    )
    criterion_verdicts: List[CriterionVerdict] = Field(default_factory=list)
    feedback: str = Field(default="", description="Concise, specific feedback for the student")
    deduction_reasons: List[str] = Field(default_factory=list)
    needs_human_review: bool = Field(
        default=False,
        description="True ONLY if a grading-critical portion affecting >=1 mark is genuinely unreadable/ambiguous or conflicting answers exist"
    )
    review_note: Optional[str] = Field(default=None, description="Why a human should review (if needs_human_review)")


class GradingOutput(BaseModel):
    assessments: List[QuestionAssessment]
