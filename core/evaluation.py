"""
Accuracy evaluation: compares AI marks with teacher marks.

Teacher CSV format (one row per student per question):
    student_id,question_number,teacher_marks
    Roll 101,1,4
    Roll 101,2a,2.5

`student_id` must match the student label used by the app (the PDF file name without
'.pdf', underscores replaced by spaces). Question numbers are matched leniently
('Q1' == '1', '2(a)' == '2a').

Use the AI's ORIGINAL marks (before any human override) so the numbers measure the AI.
"""
import io
from typing import Dict, List, Optional

import pandas as pd

from core.models import GradingSession
from core.scoring import normalize_question_number


def ai_marks_dataframe(session: GradingSession, use_original_ai_marks: bool = True) -> pd.DataFrame:
    rows = []
    rubric_types = {
        normalize_question_number(q.question_number): (q.question_type.value if hasattr(q.question_type, "value") else str(q.question_type))
        for q in (session.exam_rubric.questions if session.exam_rubric else [])
    }
    for r in session.student_results:
        for q in r.results:
            ai = q.ai_marks if (use_original_ai_marks and q.ai_marks is not None) else q.marks_awarded
            qn = normalize_question_number(q.question_number)
            rows.append({
                "student_key": (r.student_name_or_id or "").strip().lower(),
                "student_id": r.student_name_or_id,
                "question_key": qn,
                "question_number": str(q.question_number),
                "question_type": rubric_types.get(qn, "unknown"),
                "ai_marks": float(ai),
                "max_marks": float(q.max_marks),
                "flagged": bool(q.review_reasons),
            })
    return pd.DataFrame(rows)


def load_teacher_csv(data: bytes) -> pd.DataFrame:
    df = pd.read_csv(io.BytesIO(data))
    df.columns = [c.strip().lower() for c in df.columns]
    required = {"student_id", "question_number", "teacher_marks"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"Teacher CSV is missing column(s): {sorted(missing)}. Required: {sorted(required)}")
    df["student_key"] = df["student_id"].astype(str).str.replace("_", " ").str.strip().str.lower()
    df["question_key"] = df["question_number"].astype(str).map(normalize_question_number)
    df["teacher_marks"] = pd.to_numeric(df["teacher_marks"], errors="coerce")
    return df.dropna(subset=["teacher_marks"])


def compare(ai_df: pd.DataFrame, teacher_df: pd.DataFrame) -> Dict:
    merged = ai_df.merge(
        teacher_df[["student_key", "question_key", "teacher_marks"]],
        on=["student_key", "question_key"],
        how="inner",
    )
    unmatched_teacher = len(teacher_df) - len(merged)
    if merged.empty:
        return {"merged": merged, "n": 0, "unmatched_teacher_rows": unmatched_teacher}

    merged["diff"] = merged["ai_marks"] - merged["teacher_marks"]
    merged["abs_diff"] = merged["diff"].abs()

    def summarise(df: pd.DataFrame) -> Dict:
        return {
            "answers": int(len(df)),
            "mean_abs_error": round(float(df["abs_diff"].mean()), 3),
            "exact_match_pct": round(float((df["abs_diff"] < 0.01).mean() * 100), 1),
            "within_0_5_pct": round(float((df["abs_diff"] <= 0.5 + 1e-9).mean() * 100), 1),
            "within_1_pct": round(float((df["abs_diff"] <= 1 + 1e-9).mean() * 100), 1),
            "bias_ai_minus_teacher": round(float(df["diff"].mean()), 3),
        }

    overall = summarise(merged)

    # Student totals
    totals = merged.groupby("student_id")[["ai_marks", "teacher_marks"]].sum()
    totals["abs_diff"] = (totals["ai_marks"] - totals["teacher_marks"]).abs()
    overall["student_total_mae"] = round(float(totals["abs_diff"].mean()), 3)
    if len(totals) >= 3 and totals["teacher_marks"].std() > 0 and totals["ai_marks"].std() > 0:
        overall["student_total_correlation"] = round(float(totals["ai_marks"].corr(totals["teacher_marks"])), 3)

    # Did flagging catch the big errors?
    big = merged[merged["abs_diff"] > 1 + 1e-9]
    overall["big_errors"] = int(len(big))
    overall["big_errors_flagged_pct"] = round(float(big["flagged"].mean() * 100), 1) if len(big) else None

    by_type = {t: summarise(g) for t, g in merged.groupby("question_type")}
    by_question = {q: summarise(g) for q, g in merged.groupby("question_number")}
    worst = merged.sort_values("abs_diff", ascending=False).head(20)[
        ["student_id", "question_number", "ai_marks", "teacher_marks", "max_marks", "flagged"]
    ]
    return {
        "n": int(len(merged)),
        "unmatched_teacher_rows": int(unmatched_teacher),
        "overall": overall,
        "by_type": by_type,
        "by_question": by_question,
        "worst": worst,
        "merged": merged,
    }
