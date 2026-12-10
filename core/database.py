"""
Database Layer for upGrad School of Technology Answer Sheet Grader.

Supports:
- Local SQLite (`data/grader.db`, default for local runs / persistent volumes)
- PostgreSQL (`DATABASE_URL` env var or `.streamlit/secrets.toml`, recommended for cloud deployments)

Persists:
- Exam sessions & metadata (`exam_sessions`)
- Uploaded files as binary BLOB/BYTEA (`uploaded_files`)
- Student evaluation results (`student_evaluations`)
- Manual review audit trail (`review_log`)
- Overnight batch API jobs (`batch_jobs`)
"""
from contextlib import contextmanager
import datetime
import io
import json
import os
import sqlite3
from typing import Any, Dict, List, Optional

from core.models import ExamRubric, GradedQuestion, GradingSession, StudentGradingResult


# ─── Database Path & Backend Configuration ───────────────────────────────────
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = (
    "/tmp/answer_sheet_grader_data"
    if os.getenv("VERCEL")
    else os.path.join(BASE_DIR, "data")
)
DB_PATH = os.path.join(DATA_DIR, "grader.db")

_DB_INITIALIZED_KEY: Optional[str] = None


_NON_LIBPQ_PARAMS = {"supa", "pgbouncer", "connection_limit", "pool_timeout", "schema", "prisma"}


def _sanitize_pg_dsn(url: str) -> str:
    if not url:
        return ""
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if "?" not in url:
        return url
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
    parts = urlsplit(url)
    kept = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k.lower() not in _NON_LIBPQ_PARAMS]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(kept), parts.fragment))


def _get_database_url() -> str:
    url = ""
    for env_key in ("DATABASE_URL", "POSTGRES_URL", "POSTGRES_URL_NON_POOLING"):
        val = os.getenv(env_key, "").strip()
        if val:
            url = val
            break
    if not url:
        try:
            import streamlit as st
            if hasattr(st, "secrets"):
                for env_key in ("DATABASE_URL", "POSTGRES_URL", "POSTGRES_URL_NON_POOLING"):
                    val = str(st.secrets.get(env_key, "") or "").strip()
                    if val:
                        url = val
                        break
        except Exception:
            url = ""
    return _sanitize_pg_dsn(url)


def is_postgres() -> bool:
    return bool(_get_database_url())


def get_database_backend() -> str:
    return "PostgreSQL" if is_postgres() else "SQLite"


def _ensure_data_dir():
    db_dir = os.path.dirname(DB_PATH) or DATA_DIR
    if not os.path.exists(db_dir):
        os.makedirs(db_dir, exist_ok=True)


def _adapt_sql(sql: str, pg: bool) -> str:
    return sql.replace("?", "%s") if pg else sql


@contextmanager
def get_connection():
    """Yields `(conn, is_pg)` and closes cleanly on exit."""
    pg_url = _get_database_url()
    if pg_url:
        try:
            import psycopg2
            import psycopg2.extras
        except ImportError as e:
            raise RuntimeError(
                "DATABASE_URL is configured for PostgreSQL, but `psycopg2-binary` is not installed. "
                "Run `pip install psycopg2-binary`."
            ) from e
        conn = psycopg2.connect(pg_url, cursor_factory=psycopg2.extras.RealDictCursor)
        try:
            yield conn, True
        finally:
            conn.close()
    else:
        _ensure_data_dir()
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn, False
        finally:
            conn.close()


def _exec(cursor, sql: str, params: tuple = (), pg: bool = False):
    return cursor.execute(_adapt_sql(sql, pg), params)


def _ensure_parent_session(cursor, session_id: str, pg: bool):
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    if pg:
        _exec(
            cursor,
            """
            INSERT INTO exam_sessions (session_id, exam_title, total_marks, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(session_id) DO NOTHING;
            """,
            (session_id, "Examination", 100.0, "uploaded", now, now),
            pg=True,
        )
    else:
        _exec(
            cursor,
            """
            INSERT OR IGNORE INTO exam_sessions (session_id, exam_title, total_marks, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?);
            """,
            (session_id, "Examination", 100.0, "uploaded", now, now),
            pg=False,
        )


def init_db():
    """Initializes schema, indexes, and lightweight migrations (SQLite or PostgreSQL)."""
    global _DB_INITIALIZED_KEY
    pg_url = _get_database_url()
    backend_key = f"pg:{pg_url}" if pg_url else f"sqlite:{DB_PATH}"
    if _DB_INITIALIZED_KEY == backend_key and (pg_url or os.path.exists(DB_PATH)):
        return
    _DB_INITIALIZED_KEY = backend_key

    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        pk_auto = "SERIAL PRIMARY KEY" if pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
        blob_t = "BYTEA" if pg else "BLOB"
        real_t = "DOUBLE PRECISION" if pg else "REAL"

        cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS exam_sessions (
                session_id TEXT PRIMARY KEY,
                exam_title TEXT NOT NULL,
                subject TEXT,
                total_marks {real_t} DEFAULT 100.0,
                instructions TEXT,
                question_paper_filename TEXT,
                question_paper_text TEXT,
                rubric_filename TEXT,
                rubric_json TEXT,
                status TEXT DEFAULT 'uploaded',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )

        cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS uploaded_files (
                id {pk_auto},
                session_id TEXT NOT NULL,
                file_type TEXT NOT NULL,
                filename TEXT NOT NULL,
                file_size INTEGER NOT NULL,
                file_data {blob_t} NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES exam_sessions(session_id) ON DELETE CASCADE
            );
            """
        )

        cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS student_evaluations (
                id {pk_auto},
                session_id TEXT NOT NULL,
                student_name_or_id TEXT NOT NULL,
                total_marks_awarded {real_t} NOT NULL,
                total_max_marks {real_t} NOT NULL,
                percentage {real_t} NOT NULL,
                needs_review INTEGER NOT NULL DEFAULT 0,
                results_json TEXT NOT NULL,
                model_used TEXT,
                prompt_version TEXT,
                source_filename TEXT,
                detected_student_name TEXT,
                warnings_json TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES exam_sessions(session_id) ON DELETE CASCADE,
                UNIQUE(session_id, student_name_or_id)
            );
            """
        )

        cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS review_log (
                id {pk_auto},
                session_id TEXT NOT NULL,
                student_name_or_id TEXT NOT NULL,
                question_number TEXT NOT NULL,
                ai_marks {real_t},
                old_marks {real_t},
                new_marks {real_t} NOT NULL,
                reviewed_by TEXT NOT NULL,
                note TEXT,
                action TEXT NOT NULL DEFAULT 'override',
                created_at TEXT NOT NULL
            );
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS batch_jobs (
                batch_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                provider TEXT NOT NULL,
                model_name TEXT NOT NULL,
                stage TEXT NOT NULL,
                status TEXT NOT NULL,
                metadata_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )

        cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS users (
                id {pk_auto},
                username TEXT UNIQUE NOT NULL,
                full_name TEXT NOT NULL,
                email TEXT,
                role TEXT NOT NULL DEFAULT 'faculty',
                password_hash TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                last_login_at TEXT
            );
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS app_settings (
                setting_key TEXT PRIMARY KEY,
                setting_value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )

        cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS calibration_examples (
                id {pk_auto},
                subject TEXT,
                question_number TEXT,
                question_type TEXT,
                question_text TEXT,
                model_answer TEXT,
                student_answer TEXT NOT NULL,
                max_marks {real_t} NOT NULL,
                teacher_marks {real_t} NOT NULL,
                teacher_feedback TEXT,
                criterion_verdicts_json TEXT,
                source_session_id TEXT,
                created_by TEXT,
                created_at TEXT NOT NULL
            );
            """
        )

        cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS activity_log (
                id {pk_auto},
                username TEXT NOT NULL,
                full_name TEXT,
                user_role TEXT,
                action TEXT NOT NULL,
                target TEXT,
                session_id TEXT,
                details TEXT,
                status TEXT NOT NULL DEFAULT 'ok',
                ip_address TEXT,
                created_at TEXT NOT NULL
            );
            """
        )

        # Lightweight migrations for older SQLite/Postgres databases
        if pg:
            cursor.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name = 'student_evaluations';"
            )
            existing_cols = {r["column_name"] for r in cursor.fetchall()}
        else:
            existing_cols = {r[1] for r in cursor.execute("PRAGMA table_info(student_evaluations)").fetchall()}

        for col, ddl in [
            ("model_used", "TEXT"),
            ("prompt_version", "TEXT"),
            ("source_filename", "TEXT"),
            ("detected_student_name", "TEXT"),
            ("warnings_json", "TEXT"),
        ]:
            if col not in existing_cols:
                cursor.execute(f"ALTER TABLE student_evaluations ADD COLUMN {col} {ddl};")

        cursor.execute("CREATE INDEX IF NOT EXISTS idx_files_session ON uploaded_files(session_id);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_evals_session ON student_evaluations(session_id);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_sessions_created ON exam_sessions(created_at DESC);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_review_log_session ON review_log(session_id);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_batch_jobs_session ON batch_jobs(session_id);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_users_username ON users(username);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_calibration_subject ON calibration_examples(subject);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_activity_log_created ON activity_log(created_at DESC);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_activity_log_user ON activity_log(username);")
        conn.commit()


# ─── File Adapter Class ──────────────────────────────────────────────────────

class StoredFile:
    """
    Mimics Streamlit's UploadedFile (.getvalue(), .name, .size, .read())
    for files loaded back from SQLite or PostgreSQL.
    """
    def __init__(self, name: str, data: bytes):
        self.name = name
        self._data = bytes(data) if not isinstance(data, bytes) else data
        self.size = len(self._data)
        self._io = io.BytesIO(self._data)

    def getvalue(self) -> bytes:
        return self._data

    def read(self, *args, **kwargs) -> bytes:
        return self._io.read(*args, **kwargs)

    def seek(self, *args, **kwargs):
        return self._io.seek(*args, **kwargs)


# ─── Session CRUD Operations ─────────────────────────────────────────────────

def save_or_update_session(
    session_id: str,
    exam_title: str = "Examination",
    subject: Optional[str] = None,
    total_marks: float = 100.0,
    instructions: Optional[str] = None,
    rubric: Optional[ExamRubric] = None,
    question_paper_filename: Optional[str] = None,
    question_paper_text: Optional[str] = None,
    rubric_filename: Optional[str] = None,
    status: str = "uploaded",
) -> str:
    """Inserts or updates an exam session record."""
    init_db()
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    rubric_json = rubric.model_dump_json() if rubric else None

    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(
            cursor,
            """
            INSERT INTO exam_sessions (
                session_id, exam_title, subject, total_marks, instructions,
                question_paper_filename, question_paper_text, rubric_filename,
                rubric_json, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET
                exam_title = excluded.exam_title,
                subject = COALESCE(excluded.subject, exam_sessions.subject),
                total_marks = excluded.total_marks,
                instructions = COALESCE(excluded.instructions, exam_sessions.instructions),
                question_paper_filename = COALESCE(excluded.question_paper_filename, exam_sessions.question_paper_filename),
                question_paper_text = COALESCE(excluded.question_paper_text, exam_sessions.question_paper_text),
                rubric_filename = COALESCE(excluded.rubric_filename, exam_sessions.rubric_filename),
                rubric_json = COALESCE(excluded.rubric_json, exam_sessions.rubric_json),
                status = excluded.status,
                updated_at = excluded.updated_at;
            """,
            (
                session_id,
                exam_title,
                subject,
                total_marks,
                instructions,
                question_paper_filename,
                question_paper_text,
                rubric_filename,
                rubric_json,
                status,
                now,
                now,
            ),
            pg=pg,
        )
        conn.commit()
    return session_id


def save_file(session_id: str, file_type: str, filename: str, file_bytes: bytes) -> int:
    """Saves an uploaded file (answer sheet, question paper, or rubric) to the database."""
    init_db()
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()

    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _ensure_parent_session(cursor, session_id, pg)
        _exec(
            cursor,
            "DELETE FROM uploaded_files WHERE session_id = ? AND file_type = ? AND filename = ?",
            (session_id, file_type, filename),
            pg=pg,
        )
        if pg:
            import psycopg2
            _exec(
                cursor,
                """
                INSERT INTO uploaded_files (session_id, file_type, filename, file_size, file_data, created_at)
                VALUES (?, ?, ?, ?, ?, ?) RETURNING id;
                """,
                (session_id, file_type, filename, len(file_bytes), psycopg2.Binary(file_bytes), now),
                pg=True,
            )
            row_id = cursor.fetchone()["id"]
        else:
            _exec(
                cursor,
                """
                INSERT INTO uploaded_files (session_id, file_type, filename, file_size, file_data, created_at)
                VALUES (?, ?, ?, ?, ?, ?);
                """,
                (session_id, file_type, filename, len(file_bytes), file_bytes, now),
                pg=False,
            )
            row_id = cursor.lastrowid
        conn.commit()
        return row_id


def delete_file(session_id: str, file_type: str, filename: str) -> bool:
    """Deletes a specific uploaded file from a session."""
    init_db()
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(
            cursor,
            "DELETE FROM uploaded_files WHERE session_id = ? AND file_type = ? AND filename = ?",
            (session_id, file_type, filename),
            pg=pg,
        )
        conn.commit()
        return cursor.rowcount > 0


def delete_student_evaluation_by_file(session_id: str, filename: str) -> bool:
    """Deletes a student's evaluation linked to a specific answer sheet filename."""
    init_db()
    label = filename.rsplit(".", 1)[0].replace("_", " ").strip()
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(
            cursor,
            "DELETE FROM student_evaluations WHERE session_id = ? AND (source_filename = ? OR student_name_or_id = ?)",
            (session_id, filename, label),
            pg=pg,
        )
        conn.commit()
        return cursor.rowcount > 0


def delete_student_evaluation(
    session_id: str, student_name_or_id: str, source_filename: str = ""
) -> bool:
    """Deletes a single student's evaluation from a grading session."""
    init_db()
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        if source_filename:
            _exec(
                cursor,
                "DELETE FROM student_evaluations WHERE session_id = ? AND (student_name_or_id = ? OR source_filename = ?)",
                (session_id, student_name_or_id, source_filename),
                pg=pg,
            )
        else:
            _exec(
                cursor,
                "DELETE FROM student_evaluations WHERE session_id = ? AND student_name_or_id = ?",
                (session_id, student_name_or_id),
                pg=pg,
            )
        conn.commit()
        return cursor.rowcount > 0


def delete_all_student_evaluations(session_id: str) -> bool:
    """Deletes all student evaluations for a given grading session."""
    init_db()
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(
            cursor,
            "DELETE FROM student_evaluations WHERE session_id = ?",
            (session_id,),
            pg=pg,
        )
        conn.commit()
        return cursor.rowcount > 0


def save_uploaded_batch(
    session_id: str,
    answer_sheets: Optional[List[Any]] = None,
    question_paper_file: Optional[Any] = None,
    rubric_file: Optional[Any] = None,
):
    """Convenience method to save all uploaded files for an exam session at once."""
    init_db()
    if answer_sheets:
        for pdf in answer_sheets:
            try:
                save_file(session_id, "answer_sheet", pdf.name, pdf.getvalue())
            except Exception:
                pass
    if question_paper_file:
        try:
            save_file(session_id, "question_paper", question_paper_file.name, question_paper_file.getvalue())
        except Exception:
            pass
    if rubric_file:
        try:
            save_file(session_id, "rubric", rubric_file.name, rubric_file.getvalue())
        except Exception:
            pass


def get_files_for_session(session_id: str, file_type: Optional[str] = None) -> List[StoredFile]:
    """Retrieves stored files for a session as StoredFile objects."""
    init_db()
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        if file_type:
            _exec(
                cursor,
                "SELECT filename, file_data FROM uploaded_files WHERE session_id = ? AND file_type = ? ORDER BY id ASC",
                (session_id, file_type),
                pg=pg,
            )
        else:
            _exec(
                cursor,
                "SELECT filename, file_data FROM uploaded_files WHERE session_id = ? ORDER BY id ASC",
                (session_id,),
                pg=pg,
            )
        rows = cursor.fetchall()
        return [StoredFile(row["filename"], row["file_data"]) for row in rows]


# ─── Grading Results Persistence ─────────────────────────────────────────────

def save_student_evaluation(session_id: str, result: StudentGradingResult):
    """Saves or updates a single student's evaluation in the database."""
    init_db()
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    student_name = result.student_name_or_id or "Unknown Student"
    needs_review = 1 if result.has_flags() else 0
    results_json = json.dumps([q.model_dump() for q in result.results])

    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _ensure_parent_session(cursor, session_id, pg)
        _exec(
            cursor,
            """
            INSERT INTO student_evaluations (
                session_id, student_name_or_id, total_marks_awarded, total_max_marks,
                percentage, needs_review, results_json, model_used, prompt_version,
                source_filename, detected_student_name, warnings_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(session_id, student_name_or_id) DO UPDATE SET
                total_marks_awarded = excluded.total_marks_awarded,
                total_max_marks = excluded.total_max_marks,
                percentage = excluded.percentage,
                needs_review = excluded.needs_review,
                results_json = excluded.results_json,
                model_used = excluded.model_used,
                prompt_version = excluded.prompt_version,
                source_filename = excluded.source_filename,
                detected_student_name = excluded.detected_student_name,
                warnings_json = excluded.warnings_json,
                updated_at = excluded.updated_at;
            """,
            (
                session_id,
                student_name,
                result.total_marks_awarded,
                result.total_max_marks,
                result.percentage if result.percentage is not None else result.compute_percentage(),
                needs_review,
                results_json,
                result.model_used,
                result.prompt_version,
                result.source_filename,
                result.detected_student_name,
                json.dumps(result.warnings or []),
                now,
                now,
            ),
            pg=pg,
        )
        conn.commit()


def save_entire_grading_session(session: GradingSession):
    """Saves all student evaluations and updates the exam session status to 'graded'."""
    init_db()
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()

    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _ensure_parent_session(cursor, session.session_id, pg)
        _exec(
            cursor,
            """
            UPDATE exam_sessions SET
                status = 'graded',
                total_marks = ?,
                updated_at = ?
            WHERE session_id = ?;
            """,
            (session.exam_rubric.total_marks, now, session.session_id),
            pg=pg,
        )
        conn.commit()

    for result in session.student_results:
        save_student_evaluation(session.session_id, result)


def update_question_override(
    session_id: str,
    student_name_or_id: Optional[str],
    question_number: str,
    new_marks: float,
    reviewed_by: str = "unknown",
    note: Optional[str] = None,
    action: str = "override",
    confidence: float = 1.0,
):
    """
    Records a manual review of one question, re-applies any choice rules,
    preserves `ai_marks`, and writes to `review_log`.
    """
    init_db()
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    resolved_student = student_name_or_id or "Unknown Student"

    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(
            cursor,
            "SELECT results_json, total_max_marks FROM student_evaluations WHERE session_id = ? AND student_name_or_id = ?",
            (session_id, resolved_student),
            pg=pg,
        )
        row = cursor.fetchone()
        if not row:
            return

        _exec(cursor, "SELECT rubric_json FROM exam_sessions WHERE session_id = ?", (session_id,), pg=pg)
        srow = cursor.fetchone()
        rubric = None
        if srow and srow["rubric_json"]:
            try:
                rubric = ExamRubric.model_validate_json(srow["rubric_json"])
            except Exception:
                rubric = None

        questions = [GradedQuestion.model_validate(q) for q in json.loads(row["results_json"])]
        total_max = row["total_max_marks"]

        for q in questions:
            if str(q.question_number) == str(question_number):
                if q.ai_marks is None:
                    q.ai_marks = q.marks_awarded
                _exec(
                    cursor,
                    """
                    INSERT INTO review_log (session_id, student_name_or_id, question_number, ai_marks,
                                            old_marks, new_marks, reviewed_by, note, action, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        session_id, resolved_student, str(question_number), q.ai_marks,
                        q.marks_awarded, float(new_marks), reviewed_by, note, action, now,
                    ),
                    pg=pg,
                )
                q.marks_awarded = float(new_marks)
                q.is_correct = abs(q.marks_awarded - q.max_marks) < 0.01 and q.max_marks > 0
                q.manually_reviewed = True
                q.reviewed_by = reviewed_by
                q.reviewed_at = now
                q.review_note = note
                q.confidence_score = confidence

        if rubric and getattr(rubric, "choice_rules", None):
            from core.scoring import apply_choice_rules
            apply_choice_rules(rubric, questions)

        total_awarded = round(sum(q.marks_awarded for q in questions if getattr(q, "counted_in_total", True)), 2)
        if total_max > 0:
            total_awarded = min(total_awarded, float(total_max))
        pct = round((total_awarded / total_max * 100), 1) if total_max > 0 else 0.0
        flags = any(q.needs_review() for q in questions)

        _exec(
            cursor,
            """
            UPDATE student_evaluations SET
                results_json = ?,
                total_marks_awarded = ?,
                percentage = ?,
                needs_review = ?,
                updated_at = ?
            WHERE session_id = ? AND student_name_or_id = ?;
            """,
            (
                json.dumps([q.model_dump() for q in questions]),
                total_awarded,
                pct,
                1 if flags else 0,
                now,
                session_id,
                resolved_student,
            ),
            pg=pg,
        )
        conn.commit()


def get_review_log(session_id: str) -> List[Dict[str, Any]]:
    """Returns the audit trail of manual reviews for a session (newest first)."""
    init_db()
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(
            cursor,
            "SELECT * FROM review_log WHERE session_id = ? ORDER BY id DESC",
            (session_id,),
            pg=pg,
        )
        return [dict(r) for r in cursor.fetchall()]


def get_recent_review_logs(limit: int = 50) -> List[Dict[str, Any]]:
    """Returns recent manual review log entries across all sessions."""
    init_db()
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(
            cursor,
            "SELECT * FROM review_log ORDER BY id DESC LIMIT ?",
            (int(limit),),
            pg=pg,
        )
        return [dict(r) for r in cursor.fetchall()]


# ─── Batch Job Persistence (Overnight Batch API) ─────────────────────────────

def save_batch_job(
    batch_id: str,
    session_id: str,
    provider: str,
    model_name: str,
    stage: str,
    status: str,
    metadata: Dict[str, Any],
) -> None:
    init_db()
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    meta_json = json.dumps(metadata)
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(
            cursor,
            """
            INSERT INTO batch_jobs (
                batch_id, session_id, provider, model_name, stage, status, metadata_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(batch_id) DO UPDATE SET
                stage = excluded.stage,
                status = excluded.status,
                metadata_json = excluded.metadata_json,
                updated_at = excluded.updated_at;
            """,
            (batch_id, session_id, provider, model_name, stage, status, meta_json, now, now),
            pg=pg,
        )
        conn.commit()


def list_batch_jobs(session_id: Optional[str] = None) -> List[Dict[str, Any]]:
    init_db()
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        if session_id:
            _exec(
                cursor,
                "SELECT * FROM batch_jobs WHERE session_id = ? ORDER BY updated_at DESC",
                (session_id,),
                pg=pg,
            )
        else:
            _exec(cursor, "SELECT * FROM batch_jobs ORDER BY updated_at DESC", (), pg=pg)
        out = []
        for r in cursor.fetchall():
            d = dict(r)
            try:
                d["metadata"] = json.loads(d.get("metadata_json") or "{}")
            except Exception:
                d["metadata"] = {}
            out.append(d)
        return out


# ─── Load & List Sessions ───────────────────────────────────────────────────

def list_all_sessions() -> List[Dict[str, Any]]:
    """Lists all saved exam sessions ordered by latest first."""
    init_db()
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(
            cursor,
            """
            SELECT
                s.session_id,
                s.exam_title,
                s.subject,
                s.total_marks,
                s.status,
                s.created_at,
                s.updated_at,
                s.question_paper_filename,
                s.rubric_filename,
                COUNT(e.id) AS student_count,
                AVG(e.percentage) AS class_average,
                SUM(CASE WHEN e.needs_review = 1 THEN 1 ELSE 0 END) AS review_count,
                (SELECT COUNT(*) FROM uploaded_files f WHERE f.session_id = s.session_id AND f.file_type = 'answer_sheet') AS answer_sheet_count
            FROM exam_sessions s
            LEFT JOIN student_evaluations e ON s.session_id = e.session_id
            GROUP BY s.session_id, s.exam_title, s.subject, s.total_marks, s.status, s.created_at, s.updated_at, s.question_paper_filename, s.rubric_filename
            ORDER BY s.updated_at DESC;
            """,
            (),
            pg=pg,
        )
        rows = cursor.fetchall()
        sessions = []
        for r in rows:
            sessions.append({
                "session_id": r["session_id"],
                "exam_title": r["exam_title"],
                "subject": r["subject"] or "General",
                "total_marks": r["total_marks"],
                "status": r["status"],
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
                "question_paper_filename": r["question_paper_filename"],
                "rubric_filename": r["rubric_filename"],
                "student_count": r["student_count"],
                "class_average": round(r["class_average"], 1) if r["class_average"] is not None else None,
                "review_count": r["review_count"] or 0,
                "answer_sheet_count": r["answer_sheet_count"] or 0,
            })
        return sessions


def load_full_session(session_id: str) -> Optional[Dict[str, Any]]:
    """Loads session metadata, ExamRubric, GradingSession, and uploaded files."""
    init_db()
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(cursor, "SELECT * FROM exam_sessions WHERE session_id = ?", (session_id,), pg=pg)
        session_row = cursor.fetchone()
        if not session_row:
            return None

        rubric = None
        if session_row["rubric_json"]:
            try:
                rubric = ExamRubric.model_validate_json(session_row["rubric_json"])
            except Exception:
                pass

        if not rubric:
            rubric = ExamRubric(
                exam_title=session_row["exam_title"],
                subject=session_row["subject"],
                total_marks=session_row["total_marks"],
                instructions=session_row["instructions"],
                questions=[],
                question_paper_text=session_row["question_paper_text"],
            )

        _exec(
            cursor,
            "SELECT * FROM student_evaluations WHERE session_id = ? ORDER BY student_name_or_id ASC",
            (session_id,),
            pg=pg,
        )
        eval_rows = cursor.fetchall()
        student_results: List[StudentGradingResult] = []

        for row in eval_rows:
            try:
                raw_qs = json.loads(row["results_json"])
                questions = [GradedQuestion.model_validate(q) for q in raw_qs]
                keys = list(row.keys())
                warnings = []
                if "warnings_json" in keys and row["warnings_json"]:
                    try:
                        warnings = json.loads(row["warnings_json"])
                    except Exception:
                        warnings = []
                res = StudentGradingResult(
                    student_name_or_id=row["student_name_or_id"],
                    total_marks_awarded=row["total_marks_awarded"],
                    total_max_marks=row["total_max_marks"],
                    percentage=row["percentage"],
                    results=questions,
                    model_used=row["model_used"] if "model_used" in keys else None,
                    prompt_version=row["prompt_version"] if "prompt_version" in keys else None,
                    source_filename=row["source_filename"] if "source_filename" in keys else None,
                    detected_student_name=row["detected_student_name"] if "detected_student_name" in keys else None,
                    warnings=warnings,
                )
                student_results.append(res)
            except Exception as e:
                import sys
                sys.stderr.write(f"[DATABASE] Could not load result for '{row['student_name_or_id']}': {e}\n")

        grading_session = GradingSession(
            session_id=session_id,
            exam_rubric=rubric,
            student_results=student_results,
            total_students=len(student_results),
            students_needing_review=sum(1 for s in student_results if s.has_flags()),
        )

        answer_sheets = get_files_for_session(session_id, "answer_sheet")
        qp_files = get_files_for_session(session_id, "question_paper")
        rubric_files = get_files_for_session(session_id, "rubric")

        return {
            "session_id": session_id,
            "exam_title": session_row["exam_title"],
            "subject": session_row["subject"],
            "total_marks": session_row["total_marks"],
            "instructions": session_row["instructions"],
            "question_paper_text": session_row["question_paper_text"],
            "rubric": rubric,
            "grading_session": grading_session if student_results else None,
            "answer_sheets": answer_sheets,
            "question_paper_file": qp_files[0] if qp_files else None,
            "rubric_file": rubric_files[0] if rubric_files else None,
        }


def delete_session(session_id: str) -> bool:
    """Deletes an entire exam session and all associated files, evaluations, logs, and batch jobs."""
    init_db()
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(cursor, "DELETE FROM uploaded_files WHERE session_id = ?", (session_id,), pg=pg)
        _exec(cursor, "DELETE FROM student_evaluations WHERE session_id = ?", (session_id,), pg=pg)
        _exec(cursor, "DELETE FROM review_log WHERE session_id = ?", (session_id,), pg=pg)
        _exec(cursor, "DELETE FROM batch_jobs WHERE session_id = ?", (session_id,), pg=pg)
        _exec(cursor, "DELETE FROM exam_sessions WHERE session_id = ?", (session_id,), pg=pg)
        conn.commit()
        return True


def get_database_stats() -> Dict[str, Any]:
    """Returns high-level statistics about the stored database for the sidebar indicator."""
    init_db()
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) AS cnt FROM exam_sessions")
        total_sessions = int(cursor.fetchone()["cnt"])

        cursor.execute("SELECT COUNT(*) AS cnt FROM student_evaluations")
        total_evaluations = int(cursor.fetchone()["cnt"])

        cursor.execute("SELECT COUNT(*) AS cnt, COALESCE(SUM(file_size), 0) AS sz FROM uploaded_files")
        row = cursor.fetchone()
        file_count, total_bytes = int(row["cnt"]), int(row["sz"])

        db_size_mb = 0.0
        if not pg and os.path.exists(DB_PATH):
            db_size_mb = os.path.getsize(DB_PATH) / (1024 * 1024)

        return {
            "backend": get_database_backend(),
            "total_sessions": total_sessions,
            "total_evaluations": total_evaluations,
            "total_files": file_count,
            "storage_mb": round(db_size_mb + (total_bytes / (1024 * 1024)), 2),
        }


# ─── App Settings & Saved API Keys ──────────────────────────────────────────

def save_setting(key: str, value: str) -> None:
    """Persists a key-value setting in the database (SQLite or PostgreSQL)."""
    init_db()
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(
            cursor,
            """
            INSERT INTO app_settings (setting_key, setting_value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(setting_key) DO UPDATE SET
                setting_value = excluded.setting_value,
                updated_at = excluded.updated_at;
            """,
            (key, value, now),
            pg=pg,
        )
        conn.commit()


def get_setting(key: str) -> Optional[str]:
    """Retrieves a persisted setting value, or None if not found."""
    init_db()
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(
            cursor,
            "SELECT setting_value FROM app_settings WHERE setting_key = ?",
            (key,),
            pg=pg,
        )
        row = cursor.fetchone()
        return row["setting_value"] if row else None


def delete_setting(key: str) -> bool:
    """Deletes a persisted setting from the database."""
    init_db()
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(cursor, "DELETE FROM app_settings WHERE setting_key = ?", (key,), pg=pg)
        conn.commit()
        return cursor.rowcount > 0


def _api_key_setting_name(provider: str, username: str = "") -> str:
    prov = "claude" if "claude" in (provider or "").lower() else "gemini"
    clean_u = (username or "").strip().lower()
    return f"user:{clean_u}:api_key:{prov}" if clean_u else f"api_key:{prov}"


def save_api_key(provider: str, api_key: str, username: str = "") -> None:
    """Saves an API key for the provider (scoped to username if provided)."""
    clean_key = (api_key or "").strip()
    if not clean_key:
        raise ValueError("API key cannot be empty.")
    save_setting(_api_key_setting_name(provider, username), clean_key)


def get_saved_api_key(provider: str, username: str = "") -> str:
    """Returns saved API key (user-scoped first, then global), or ''."""
    if username:
        user_val = get_setting(_api_key_setting_name(provider, username))
        if user_val:
            return user_val
    return get_setting(_api_key_setting_name(provider, "")) or ""


def delete_saved_api_key(provider: str, username: str = "") -> None:
    """Deletes saved API key for the given provider and user scope."""
    if username:
        delete_setting(_api_key_setting_name(provider, username))
    delete_setting(_api_key_setting_name(provider, ""))


# ─── Calibration / Training Exemplars ────────────────────────────────────────

def add_calibration_example(
    student_answer: str,
    max_marks: float,
    teacher_marks: float,
    subject: str = "",
    question_number: str = "",
    question_type: str = "subjective",
    question_text: str = "",
    model_answer: str = "",
    teacher_feedback: str = "",
    criterion_verdicts: Optional[List[Dict[str, Any]]] = None,
    source_session_id: str = "",
    created_by: str = "Faculty",
) -> int:
    """Saves a faculty-verified grading calibration example and returns its row ID."""
    init_db()
    clean_ans = (student_answer or "").strip()
    if not clean_ans:
        raise ValueError("Student answer text cannot be empty.")

    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    verdicts_json = json.dumps(criterion_verdicts or [])

    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        sql = """
            INSERT INTO calibration_examples (
                subject, question_number, question_type, question_text, model_answer,
                student_answer, max_marks, teacher_marks, teacher_feedback,
                criterion_verdicts_json, source_session_id, created_by, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        if pg:
            sql += " RETURNING id;"
        else:
            sql += ";"
        _exec(
            cursor,
            sql,
            (
                (subject or "").strip(),
                (question_number or "").strip(),
                (question_type or "subjective").strip(),
                (question_text or "").strip(),
                (model_answer or "").strip(),
                clean_ans,
                float(max_marks),
                float(teacher_marks),
                (teacher_feedback or "").strip(),
                verdicts_json,
                (source_session_id or "").strip(),
                (created_by or "Faculty").strip(),
                now,
            ),
            pg=pg,
        )
        row_id = int(cursor.fetchone()["id"]) if pg else int(cursor.lastrowid)
        conn.commit()
        return row_id


def list_calibration_examples(subject: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
    """Lists saved calibration examples, prioritizing matching subject first when specified."""
    init_db()
    lim = max(1, min(500, int(limit or 100)))
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(
            cursor,
            """
            SELECT id, subject, question_number, question_type, question_text, model_answer,
                   student_answer, max_marks, teacher_marks, teacher_feedback,
                   criterion_verdicts_json, source_session_id, created_by, created_at
            FROM calibration_examples
            ORDER BY id DESC
            LIMIT ?
            """,
            (lim,),
            pg=pg,
        )
        rows = [dict(r) for r in cursor.fetchall()]

    clean_subj = (subject or "").strip().lower()
    if clean_subj:
        rows.sort(
            key=lambda r: (0 if (r.get("subject") or "").strip().lower() == clean_subj else 1, -int(r.get("id") or 0))
        )
    return rows


def delete_calibration_example(example_id: int) -> bool:
    """Deletes a single calibration example by ID."""
    init_db()
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(cursor, "DELETE FROM calibration_examples WHERE id = ?", (int(example_id),), pg=pg)
        conn.commit()
        return cursor.rowcount > 0


def clear_calibration_examples() -> int:
    """Deletes all saved calibration examples."""
    init_db()
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(cursor, "DELETE FROM calibration_examples", (), pg=pg)
        conn.commit()
        return int(cursor.rowcount or 0)


# ─── Member Activity Audit Log ───────────────────────────────────────────────

def log_user_activity(
    username: str,
    action: str,
    full_name: str = "",
    user_role: str = "",
    target: str = "",
    session_id: str = "",
    details: str = "",
    status: str = "ok",
    ip_address: str = "",
) -> None:
    """Records a member activity event in PostgreSQL or SQLite (best-effort, non-blocking)."""
    try:
        init_db()
        clean_user = (username or "unknown").strip().lower() or "unknown"
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with get_connection() as (conn, pg):
            cursor = conn.cursor()
            _exec(
                cursor,
                """
                INSERT INTO activity_log (
                    username, full_name, user_role, action, target, session_id,
                    details, status, ip_address, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    clean_user,
                    (full_name or "").strip(),
                    (user_role or "").strip(),
                    (action or "").strip(),
                    (target or "").strip()[:240],
                    (session_id or "").strip(),
                    (details or "").strip()[:800],
                    (status or "ok").strip(),
                    (ip_address or "").strip()[:80],
                    now,
                ),
                pg=pg,
            )
            conn.commit()
    except Exception:
        pass


def list_user_activity(
    username: Optional[str] = None,
    action: Optional[str] = None,
    session_id: Optional[str] = None,
    search: Optional[str] = None,
    limit: int = 200,
) -> List[Dict[str, Any]]:
    """Returns member activity log entries matching optional filters, newest first."""
    init_db()
    lim = max(1, min(1000, int(limit or 200)))
    clauses = []
    params: List[Any] = []

    if username and username.strip():
        clauses.append("LOWER(username) = ?")
        params.append(username.strip().lower())
    if action and action.strip():
        clauses.append("LOWER(action) LIKE ?")
        params.append(f"{action.strip().lower()}%")
    if session_id and session_id.strip():
        clauses.append("session_id = ?")
        params.append(session_id.strip())
    if search and search.strip():
        q = f"%{search.strip().lower()}%"
        clauses.append(
            "(LOWER(username) LIKE ? OR LOWER(full_name) LIKE ? OR LOWER(action) LIKE ? "
            "OR LOWER(target) LIKE ? OR LOWER(details) LIKE ?)"
        )
        params.extend([q, q, q, q, q])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"""
        SELECT id, username, full_name, user_role, action, target, session_id,
               details, status, ip_address, created_at
        FROM activity_log
        {where_sql}
        ORDER BY id DESC
        LIMIT ?
    """
    params.append(lim)

    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(cursor, sql, tuple(params), pg=pg)
        return [dict(r) for r in cursor.fetchall()]


def get_member_activity_summary() -> List[Dict[str, Any]]:
    """Returns per-member aggregated activity counts and most recent action."""
    init_db()
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(
            cursor,
            """
            SELECT username,
                   MAX(full_name) AS full_name,
                   MAX(user_role) AS user_role,
                   COUNT(*) AS total_actions,
                   MAX(created_at) AS last_active_at
            FROM activity_log
            GROUP BY username
            ORDER BY last_active_at DESC
            """,
            (),
            pg=pg,
        )
        summary = [dict(r) for r in cursor.fetchall()]

        # Attach last action string for quick glance
        for rec in summary:
            _exec(
                cursor,
                "SELECT action, target FROM activity_log WHERE username = ? ORDER BY id DESC LIMIT 1",
                (rec["username"],),
                pg=pg,
            )
            last_row = cursor.fetchone()
            if last_row:
                rec["last_action"] = last_row["action"]
                rec["last_target"] = last_row["target"] or ""
            else:
                rec["last_action"] = ""
                rec["last_target"] = ""
    return summary



