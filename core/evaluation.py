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
import csv
import io
import math
import statistics
from collections import defaultdict
from typing import Any, Dict, List

try:
    import pandas as pd
except ImportError:  # Vercel serverless slimmer bundle without pandas
    pd = None

from core.models import GradingSession
from core.scoring import normalize_question_number


def _ai_marks_rows(session: GradingSession, use_original_ai_marks: bool = True) -> List[Dict[str, Any]]:
    rows = []
    rubric_types = {
        normalize_question_number(q.question_number): (
            q.question_type.value if hasattr(q.question_type, "value") else str(q.question_type)
        )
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
    return rows


def ai_marks_dataframe(session: GradingSession, use_original_ai_marks: bool = True) -> Any:
    rows = _ai_marks_rows(session, use_original_ai_marks=use_original_ai_marks)
    if pd is not None:
        return pd.DataFrame(rows)
    return rows


def load_teacher_csv(data: bytes) -> Any:
    if pd is not None:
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

    text = data.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValueError("Teacher CSV is empty.")
    fields = {c.strip().lower(): c for c in reader.fieldnames}
    required = {"student_id", "question_number", "teacher_marks"}
    missing = required - set(fields.keys())
    if missing:
        raise ValueError(f"Teacher CSV is missing column(s): {sorted(missing)}. Required: {sorted(required)}")

    parsed = []
    for row in reader:
        try:
            t_val = float(str(row[fields["teacher_marks"]]).strip())
        except (ValueError, TypeError):
            continue
        sid = str(row[fields["student_id"]]).replace("_", " ").strip().lower()
        qkey = normalize_question_number(str(row[fields["question_number"]]))
        parsed.append({"student_key": sid, "question_key": qkey, "teacher_marks": t_val})
    return parsed


def _pearson(xs: List[float], ys: List[float]) -> float:
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den_x = math.sqrt(sum((x - mx) ** 2 for x in xs))
    den_y = math.sqrt(sum((y - my) ** 2 for y in ys))
    return num / (den_x * den_y) if den_x > 0 and den_y > 0 else 0.0


def _flagged_sheets_from_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Aggregates AI vs human grade divergence per student and flags divergent sheets."""
    per_stu: Dict[str, Dict[str, Any]] = {}
    for x in rows:
        sid = str(x["student_id"])
        rec = per_stu.setdefault(sid, {
            "student_id": sid,
            "ai_total": 0.0,
            "teacher_total": 0.0,
            "max_total": 0.0,
            "divergent_questions": 0,
            "questions_checked": 0,
        })
        ai_m = float(x["ai_marks"])
        t_m = float(x["teacher_marks"])
        rec["ai_total"] += ai_m
        rec["teacher_total"] += t_m
        rec["max_total"] += float(x.get("max_marks") or 0.0)
        rec["questions_checked"] += 1
        if abs(ai_m - t_m) >= 1.0 - 1e-9:
            rec["divergent_questions"] += 1

    flagged = []
    for rec in per_stu.values():
        diff = round(rec["ai_total"] - rec["teacher_total"], 2)
        abs_diff = abs(diff)
        max_tot = rec["max_total"]
        pct_gap = round((abs_diff / max_tot * 100.0) if max_tot > 0 else 0.0, 1)
        if abs_diff >= max(2.0, 0.10 * max_tot) - 1e-9 or rec["divergent_questions"] > 0:
            rec["ai_total"] = round(rec["ai_total"], 2)
            rec["teacher_total"] = round(rec["teacher_total"], 2)
            rec["max_total"] = round(max_tot, 2)
            rec["diff"] = diff
            rec["abs_diff"] = round(abs_diff, 2)
            rec["pct_gap"] = pct_gap
            flagged.append(rec)
    flagged.sort(key=lambda r: r["abs_diff"], reverse=True)
    return flagged


def compare(ai_df: Any, teacher_df: Any) -> Dict:
    if pd is not None and isinstance(ai_df, pd.DataFrame) and isinstance(teacher_df, pd.DataFrame):
        merged = ai_df.merge(
            teacher_df[["student_key", "question_key", "teacher_marks"]],
            on=["student_key", "question_key"],
            how="inner",
        )
        unmatched_teacher = len(teacher_df) - len(merged)
        if merged.empty:
            return {"merged": merged, "n": 0, "unmatched_teacher_rows": unmatched_teacher, "flagged_sheets": []}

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
        totals = merged.groupby("student_id")[["ai_marks", "teacher_marks"]].sum()
        totals["abs_diff"] = (totals["ai_marks"] - totals["teacher_marks"]).abs()
        overall["student_total_mae"] = round(float(totals["abs_diff"].mean()), 3)
        if len(totals) >= 3 and totals["teacher_marks"].std() > 0 and totals["ai_marks"].std() > 0:
            overall["student_total_correlation"] = round(float(totals["ai_marks"].corr(totals["teacher_marks"])), 3)

        big = merged[merged["abs_diff"] > 1 + 1e-9]
        overall["big_errors"] = int(len(big))
        overall["big_errors_flagged_pct"] = round(float(big["flagged"].mean() * 100), 1) if len(big) else None

        by_type = {t: summarise(g) for t, g in merged.groupby("question_type")}
        by_question = {q: summarise(g) for q, g in merged.groupby("question_number")}
        worst = merged.sort_values("abs_diff", ascending=False).head(20)[
            ["student_id", "question_number", "ai_marks", "teacher_marks", "max_marks", "flagged"]
        ]
        flagged_sheets = _flagged_sheets_from_rows(merged.to_dict("records"))
        overall["flagged_sheets_count"] = len(flagged_sheets)
        return {
            "n": int(len(merged)),
            "unmatched_teacher_rows": int(unmatched_teacher),
            "overall": overall,
            "by_type": by_type,
            "by_question": by_question,
            "worst": worst,
            "flagged_sheets": flagged_sheets,
            "merged": merged,
        }

    # Pure-Python path (used on Vercel serverless without pandas)
    ai_rows = ai_df.to_dict("records") if (pd is not None and isinstance(ai_df, pd.DataFrame)) else list(ai_df)
    t_rows = teacher_df.to_dict("records") if (pd is not None and isinstance(teacher_df, pd.DataFrame)) else list(teacher_df)

    ai_index: Dict[tuple, List[Dict[str, Any]]] = defaultdict(list)
    for row in ai_rows:
        ai_index[(row["student_key"], row["question_key"])].append(row)

    merged_rows: List[Dict[str, Any]] = []
    for t in t_rows:
        for a in ai_index.get((t["student_key"], t["question_key"]), []):
            diff = float(a["ai_marks"]) - float(t["teacher_marks"])
            merged_rows.append({
                **a,
                "teacher_marks": float(t["teacher_marks"]),
                "diff": diff,
                "abs_diff": abs(diff),
            })

    unmatched_teacher = len(t_rows) - len(merged_rows)
    if not merged_rows:
        return {"merged": [], "n": 0, "unmatched_teacher_rows": unmatched_teacher, "flagged_sheets": []}

    def summarise_list(items: List[Dict[str, Any]]) -> Dict[str, Any]:
        n = len(items)
        return {
            "answers": n,
            "mean_abs_error": round(sum(x["abs_diff"] for x in items) / n, 3),
            "exact_match_pct": round(sum(1 for x in items if x["abs_diff"] < 0.01) / n * 100, 1),
            "within_0_5_pct": round(sum(1 for x in items if x["abs_diff"] <= 0.5 + 1e-9) / n * 100, 1),
            "within_1_pct": round(sum(1 for x in items if x["abs_diff"] <= 1 + 1e-9) / n * 100, 1),
            "bias_ai_minus_teacher": round(sum(x["diff"] for x in items) / n, 3),
        }

    overall = summarise_list(merged_rows)
    by_student: Dict[Any, List[float]] = defaultdict(lambda: [0.0, 0.0])
    for x in merged_rows:
        by_student[x["student_id"]][0] += x["ai_marks"]
        by_student[x["student_id"]][1] += x["teacher_marks"]
    overall["student_total_mae"] = round(
        sum(abs(v[0] - v[1]) for v in by_student.values()) / len(by_student), 3
    )
    if len(by_student) >= 3:
        ai_tots = [v[0] for v in by_student.values()]
        t_tots = [v[1] for v in by_student.values()]
        if statistics.stdev(ai_tots) > 0 and statistics.stdev(t_tots) > 0:
            overall["student_total_correlation"] = round(_pearson(ai_tots, t_tots), 3)

    big = [x for x in merged_rows if x["abs_diff"] > 1 + 1e-9]
    overall["big_errors"] = len(big)
    overall["big_errors_flagged_pct"] = (
        round(sum(1 for x in big if x["flagged"]) / len(big) * 100, 1) if big else None
    )

    by_type_groups: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    by_q_groups: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for x in merged_rows:
        by_type_groups[x["question_type"]].append(x)
        by_q_groups[x["question_number"]].append(x)

    by_type = {k: summarise_list(v) for k, v in by_type_groups.items()}
    by_question = {k: summarise_list(v) for k, v in by_q_groups.items()}
    worst = sorted(merged_rows, key=lambda x: x["abs_diff"], reverse=True)[:20]
    flagged_sheets = _flagged_sheets_from_rows(merged_rows)
    overall["flagged_sheets_count"] = len(flagged_sheets)
    return {
        "n": len(merged_rows),
        "unmatched_teacher_rows": int(unmatched_teacher),
        "overall": overall,
        "by_type": by_type,
        "by_question": by_question,
        "worst": [
            {k: x[k] for k in ("student_id", "question_number", "ai_marks", "teacher_marks", "max_marks", "flagged")}
            for x in worst
        ],
        "flagged_sheets": flagged_sheets,
        "merged": merged_rows,
    }
