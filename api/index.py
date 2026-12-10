"""
FastAPI backend entry point for Vercel Serverless deployment.
Exposes all Answer Sheet Grader core capabilities over REST endpoints.
"""
import base64
import csv
import hashlib
import hmac
import io
import json
import os
import secrets
import sys
import time
import uuid
import zipfile
from typing import Any, Dict, List, Optional

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

from fastapi import Cookie, Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

import traceback as _traceback

_IMPORT_ERROR: Optional[str] = None
try:
    from core.ai_client import (
        CLAUDE_MODELS,
        GEMINI_DEFAULT_MODELS,
        get_available_models,
        is_claude_key,
        test_api_connection,
        test_custom_endpoint,
    )
    from core.auth import (
        authenticate_user,
        change_own_password,
        count_users,
        create_user,
        get_registration_settings,
        get_user,
        list_users,
        save_registration_settings,
        update_user_password,
        set_user_active,
        set_user_role,
    )
    from core.database import (
        add_calibration_example,
        delete_all_student_evaluations,
        delete_calibration_example,
        delete_file,
        delete_saved_api_key,
        delete_session,
        delete_student_evaluation,
        delete_student_evaluation_by_file,
        get_database_backend,
        get_database_stats,
        get_files_for_session,
        get_member_activity_summary,
        get_review_log,
        get_saved_api_key,
        get_setting,
        init_db,
        list_all_sessions,
        list_calibration_examples,
        list_user_activity,
        load_full_session,
        log_user_activity,
        save_api_key,
        save_file,
        save_or_update_session,
        save_setting,
        save_student_evaluation,
        update_question_override,
    )
    from core.evaluation import ai_marks_dataframe, compare, load_teacher_csv
    from core.grading_engine import grade_student_exam, question_paper_is_truncated
    from core.handwriting_ocr import transcribe_handwritten_sheet
    from core.models import ExamRubric, GradingSession
    from core.pdf_annotator import annotate_graded_pdf, find_source_pdf
    from core.pdf_processor import crop_question_region, normalize_uploaded_sheet_to_pdf, render_pdf_pages
    from core.report_generator import generate_report_bytes, generate_student_report_card_pdf
    from core.rubric_parser import extract_text_from_file_bytes, parse_rubric_document
    from core.scoring import apply_choice_rules, rubric_warnings
    from core.training import (
        collect_training_samples,
        export_training_jsonl,
        generate_training_script,
        get_training_config,
        save_training_config,
        sync_reviewed_examples_from_session,
    )
except Exception:
    _IMPORT_ERROR = _traceback.format_exc()
    ExamRubric = Any  # type: ignore

app = FastAPI(title="Answer Sheet Grader API", version="2.1")


@app.exception_handler(Exception)
def _unhandled_exception_handler(_request, exc: Exception):
    return JSONResponse(
        status_code=500,
        content={"detail": f"{type(exc).__name__}: {exc}"},
    )

_COOKIE_NAME = "grader_auth_token"
_EPHEMERAL_SECRET = secrets.token_hex(32)


def _signing_secret() -> str:
    env_sec = (os.getenv("APP_AUTH_SECRET") or os.getenv("APP_PASSWORD") or "").strip()
    if env_sec:
        return env_sec
    try:
        stored = get_setting("vercel_auth_signing_secret")
        if stored:
            return stored
        fresh = secrets.token_hex(32)
        save_setting("vercel_auth_signing_secret", fresh)
        return fresh
    except Exception:
        return _EPHEMERAL_SECRET


def _sign_token(payload: Dict[str, Any]) -> str:
    raw = base64.urlsafe_b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")
    sig = hmac.new(_signing_secret().encode("utf-8"), raw.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{raw}.{sig}"


def _verify_token(token: Optional[str]) -> Optional[Dict[str, Any]]:
    if not token or "." not in token:
        return None
    try:
        raw, sig = token.rsplit(".", 1)
        expected = hmac.new(_signing_secret().encode("utf-8"), raw.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        data = json.loads(base64.urlsafe_b64decode(raw.encode("ascii")).decode("utf-8"))
        if data.get("exp", 0) < time.time():
            return None
        return data
    except Exception:
        return None


def _current_user(grader_auth_token: Optional[str] = Cookie(default=None)) -> Dict[str, Any]:
    init_db()
    if os.getenv("ALLOW_NO_PASSWORD", "").strip() == "1":
        return {"username": "local", "full_name": "Local Faculty", "role": "admin"}

    user = _verify_token(grader_auth_token)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return user


def _resolve_api_key(provider: str, provided_key: str = "", username: str = "") -> str:
    if provider == "Custom Model":
        cfg = get_training_config(include_secret=True)
        if (provided_key or "").strip():
            return provided_key.strip()
        if (cfg.get("custom_endpoint_api_key") or "").strip():
            return cfg["custom_endpoint_api_key"].strip()
        return "custom-endpoint" if (cfg.get("custom_endpoint_url") or "").strip() else ""
    if (provided_key or "").strip():
        return provided_key.strip()
    saved = get_saved_api_key(provider, username)
    if saved:
        return saved
    if is_claude_key("", provider):
        return (os.getenv("ANTHROPIC_API_KEY") or "").strip()
    return (os.getenv("GEMINI_API_KEY") or "").strip()


# ─── Request Models ──────────────────────────────────────────────────────────

class LoginReq(BaseModel):
    username: str = ""
    password: str


class SetupAdminReq(BaseModel):
    username: str
    full_name: str
    email: str = ""
    password: str


class AdminCreateUserReq(BaseModel):
    username: str
    full_name: str
    email: str = ""
    password: str
    role: str = "faculty"


class AdminUpdateUserReq(BaseModel):
    is_active: Optional[bool] = None
    role: Optional[str] = None
    new_password: Optional[str] = None


class ChangePasswordReq(BaseModel):
    current_password: str
    new_password: str


class SaveKeyReq(BaseModel):
    provider: str
    api_key: str


class ModelsReq(BaseModel):
    provider: str
    api_key: str = ""
    workspace_id: str = ""


class TestAIReq(BaseModel):
    provider: str
    api_key: str = ""
    model_name: Optional[str] = None
    workspace_id: str = ""


class CreateSessionReq(BaseModel):
    exam_title: str = "New Examination"


class ParseRubricReq(BaseModel):
    provider: str = "Anthropic Claude"
    api_key: str = ""
    model_name: Optional[str] = None
    workspace_id: str = ""


class GradeStudentReq(BaseModel):
    filename: str
    provider: str = "Anthropic Claude"
    api_key: str = ""
    model_name: Optional[str] = None
    workspace_id: str = ""
    rotation_offset: int = 0
    exam_total_marks: Optional[float] = None
    grading_passes: int = 1


class RecalcTotalReq(BaseModel):
    total_marks: float


class ReviewReq(BaseModel):
    student_name_or_id: str
    question_number: str
    new_marks: float
    note: str = ""
    action: str = "override"


class TrainingConfigReq(BaseModel):
    use_calibration_few_shot: Optional[bool] = None
    custom_gemini_tuned_model: Optional[str] = None
    custom_endpoint_url: Optional[str] = None
    custom_endpoint_model: Optional[str] = None
    custom_endpoint_api_key: Optional[str] = None
    clear_endpoint_key: bool = False


class CalibrationExampleReq(BaseModel):
    subject: str = ""
    question_number: str = ""
    question_type: str = "subjective"
    question_text: str = ""
    model_answer: str = ""
    student_answer: str
    max_marks: float
    teacher_marks: float
    teacher_feedback: str = ""


class TestCustomEndpointReq(BaseModel):
    custom_endpoint_url: str = ""
    custom_endpoint_model: str = ""
    custom_endpoint_api_key: str = ""


class RegisterReq(BaseModel):
    username: str
    full_name: str
    email: str = ""
    password: str
    invite_code: str = ""


class RegistrationSettingsReq(BaseModel):
    allow_self_signup: Optional[bool] = None
    invite_code: Optional[str] = None
    clear_invite_code: bool = False


# ─── Health & Auth ───────────────────────────────────────────────────────────

@app.get("/api/health")
def health():
    if _IMPORT_ERROR:
        return JSONResponse(status_code=500, content={"ok": False, "import_error": _IMPORT_ERROR})
    try:
        init_db()
        return {"ok": True, "backend": get_database_backend(), "vercel": bool(os.getenv("VERCEL"))}
    except Exception:
        return JSONResponse(status_code=500, content={"ok": False, "runtime_error": _traceback.format_exc()})


def _issue_session_cookie(response: Response, user_profile: Dict[str, Any]) -> None:
    token = _sign_token({
        "username": user_profile["username"],
        "full_name": user_profile.get("full_name", user_profile["username"]),
        "role": user_profile.get("role", "faculty"),
        "exp": int(time.time()) + 86400 * 7,
    })
    response.set_cookie(
        key=_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=bool(os.getenv("VERCEL")),
        max_age=86400 * 7,
    )


@app.get("/api/auth/me")
def auth_me(grader_auth_token: Optional[str] = Cookie(default=None)):
    if _IMPORT_ERROR:
        raise HTTPException(status_code=500, detail=f"Backend import failed: {_IMPORT_ERROR.splitlines()[-1]}")
    try:
        init_db()
        stats = get_database_stats()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Database error: {e}")
    allow_no_pw = os.getenv("ALLOW_NO_PASSWORD", "").strip() == "1"
    app_pw_enabled = bool((os.getenv("APP_PASSWORD") or "").strip())
    has_users = count_users() > 0
    reg_cfg = get_registration_settings(include_secret=False)

    user = _verify_token(grader_auth_token)
    if allow_no_pw and not user:
        user = {"username": "local", "full_name": "Local Faculty", "role": "admin"}

    uname = user.get("username", "") if user else ""
    claude_saved = bool(get_saved_api_key("Anthropic Claude", uname)) if user else False
    gemini_saved = bool(get_saved_api_key("Google Gemini", uname)) if user else False
    claude_ready = bool(_resolve_api_key("Anthropic Claude", "", uname)) if user else False
    gemini_ready = bool(_resolve_api_key("Google Gemini", "", uname)) if user else False
    custom_ready = bool(_resolve_api_key("Custom Model", "", uname)) if user else False

    is_registered = bool(get_user(uname)) if uname else False

    return {
        "authenticated": bool(user),
        "user": user,
        "is_registered_user": is_registered,
        "needs_setup": (not has_users) and (not app_pw_enabled) and (not allow_no_pw),
        "has_users": has_users,
        "allow_self_signup": reg_cfg["allow_self_signup"],
        "requires_invite_code": reg_cfg["requires_invite_code"],
        "app_password_enabled": app_pw_enabled,
        "backend": stats["backend"],
        "stats": stats,
        "keys": {
            "claude_saved": claude_saved,
            "gemini_saved": gemini_saved,
            "claude_ready": claude_ready,
            "gemini_ready": gemini_ready,
            "custom_ready": custom_ready,
        },
    }


def _client_ip(request: Optional[Request]) -> str:
    if request is None:
        return ""
    fwd = request.headers.get("x-forwarded-for", "")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else ""


@app.post("/api/auth/setup-admin")
def setup_admin(req: SetupAdminReq, response: Response, request: Request):
    init_db()
    if count_users() > 0:
        raise HTTPException(status_code=400, detail="Admin account already exists. Please sign in.")
    try:
        profile = create_user(
            username=req.username,
            password=req.password,
            full_name=req.full_name,
            email=req.email,
            role="admin",
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    _issue_session_cookie(response, profile)
    log_user_activity(
        profile["username"], "auth.setup_admin",
        full_name=profile.get("full_name", ""), user_role="admin",
        details="Initial administrator created", ip_address=_client_ip(request),
    )
    return {"user": profile}


@app.post("/api/auth/register")
def register_user(req: RegisterReq, response: Response, request: Request):
    """Universal self-service login credential creation endpoint."""
    init_db()
    reg_cfg = get_registration_settings(include_secret=True)
    user_count = count_users()

    if user_count > 0:
        if not reg_cfg["allow_self_signup"]:
            raise HTTPException(
                status_code=403,
                detail="Self-registration is currently disabled by the administrator.",
            )
        if reg_cfg["requires_invite_code"]:
            expected = reg_cfg.get("invite_code") or ""
            provided = (req.invite_code or "").strip()
            if not provided or not hmac.compare_digest(provided, expected):
                log_user_activity(
                    req.username or "guest", "auth.register",
                    details="Invalid invite code", status="error", ip_address=_client_ip(request),
                )
                raise HTTPException(status_code=403, detail="Invalid or missing registration invite code.")

    assigned_role = "admin" if user_count == 0 else "faculty"
    try:
        profile = create_user(
            username=req.username,
            password=req.password,
            full_name=req.full_name,
            email=req.email,
            role=assigned_role,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    _issue_session_cookie(response, profile)
    log_user_activity(
        profile["username"], "auth.register",
        full_name=profile.get("full_name", ""), user_role=assigned_role,
        details="Self-registered account", ip_address=_client_ip(request),
    )
    return {"user": profile}


@app.post("/api/auth/login")
def login(req: LoginReq, response: Response, request: Request):
    init_db()
    app_pw = (os.getenv("APP_PASSWORD") or "").strip()
    user_profile = None

    if req.username.strip():
        user_profile = authenticate_user(req.username.strip(), req.password)
    if not user_profile and app_pw and hmac.compare_digest(req.password or "", app_pw):
        user_profile = {
            "username": (req.username or "faculty").strip() or "faculty",
            "full_name": (req.username or "Faculty Evaluator").strip() or "Faculty Evaluator",
            "role": "admin",
        }
    if not user_profile:
        log_user_activity(
            req.username or "unknown", "auth.login_failed",
            details="Invalid credentials or disabled account", status="error",
            ip_address=_client_ip(request),
        )
        raise HTTPException(status_code=401, detail="Invalid username or password.")

    _issue_session_cookie(response, user_profile)
    log_user_activity(
        user_profile["username"], "auth.login",
        full_name=user_profile.get("full_name", ""), user_role=user_profile.get("role", "faculty"),
        details="Signed in", ip_address=_client_ip(request),
    )
    return {"user": user_profile}


@app.post("/api/auth/logout")
def logout(response: Response, request: Request, grader_auth_token: Optional[str] = Cookie(default=None)):
    u = _verify_token(grader_auth_token)
    if u:
        log_user_activity(
            u.get("username", "unknown"), "auth.logout",
            full_name=u.get("full_name", ""), user_role=u.get("role", ""),
            details="Signed out", ip_address=_client_ip(request),
        )
    response.delete_cookie(_COOKIE_NAME)
    return {"ok": True}


@app.post("/api/auth/change-password")
def change_password(req: ChangePasswordReq, request: Request, user: Dict[str, Any] = Depends(_current_user)):
    uname = (user.get("username") or "").strip().lower()
    if not get_user(uname):
        raise HTTPException(
            status_code=400,
            detail="Password change is only available for registered user accounts.",
        )
    try:
        change_own_password(uname, req.current_password, req.new_password)
        log_user_activity(
            uname, "auth.change_password",
            full_name=user.get("full_name", ""), user_role=user.get("role", ""),
            details="Password updated", ip_address=_client_ip(request),
        )
        return {"ok": True, "message": "Password updated successfully."}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/auth/my-activity")
def my_activity(limit: int = 50, user: Dict[str, Any] = Depends(_current_user)):
    return {"logs": list_user_activity(username=user.get("username"), limit=limit)}


# ─── Admin Users & Member Activity Logs ──────────────────────────────────────

def _require_admin(user: Dict[str, Any] = Depends(_current_user)) -> Dict[str, Any]:
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin role required.")
    return user


@app.get("/api/admin/activity-log")
def admin_activity_log(
    username: Optional[str] = None,
    action: Optional[str] = None,
    session_id: Optional[str] = None,
    search: Optional[str] = None,
    limit: int = 200,
    user: Dict[str, Any] = Depends(_require_admin),
):
    return {
        "logs": list_user_activity(
            username=username, action=action, session_id=session_id, search=search, limit=limit,
        ),
        "member_summary": get_member_activity_summary(),
    }


@app.get("/api/admin/activity-log/export")
def admin_export_activity_log(
    username: Optional[str] = None,
    action: Optional[str] = None,
    search: Optional[str] = None,
    limit: int = 1000,
    user: Dict[str, Any] = Depends(_require_admin),
):
    rows = list_user_activity(username=username, action=action, search=search, limit=limit)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["ID", "Timestamp (UTC)", "Username", "Full Name", "Role", "Action", "Target", "Session ID", "Status", "IP Address", "Details"])
    for r in rows:
        writer.writerow([
            r.get("id", ""), r.get("created_at", ""), r.get("username", ""), r.get("full_name", ""),
            r.get("user_role", ""), r.get("action", ""), r.get("target", ""), r.get("session_id", ""),
            r.get("status", ""), r.get("ip_address", ""), r.get("details", ""),
        ])
    return StreamingResponse(
        io.BytesIO(buf.getvalue().encode("utf-8")),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="member_activity_log.csv"'},
    )


@app.get("/api/admin/users")
def admin_list_users(user: Dict[str, Any] = Depends(_require_admin)):
    return {
        "users": list_users(),
        "registration": get_registration_settings(include_secret=False),
    }


@app.get("/api/admin/registration-settings")
def admin_get_registration_settings(user: Dict[str, Any] = Depends(_require_admin)):
    return get_registration_settings(include_secret=False)


@app.put("/api/admin/registration-settings")
def admin_save_registration_settings(
    req: RegistrationSettingsReq,
    user: Dict[str, Any] = Depends(_require_admin),
):
    return save_registration_settings(
        allow_self_signup=req.allow_self_signup,
        invite_code=req.invite_code,
        clear_invite_code=req.clear_invite_code,
    )


@app.post("/api/admin/users")
def admin_create_user(req: AdminCreateUserReq, user: Dict[str, Any] = Depends(_require_admin)):
    try:
        created = create_user(
            username=req.username,
            password=req.password,
            full_name=req.full_name,
            email=req.email,
            role=req.role,
        )
        return {"user": created}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.patch("/api/admin/users/{username}")
def admin_update_user(username: str, req: AdminUpdateUserReq, user: Dict[str, Any] = Depends(_require_admin)):
    try:
        if req.is_active is not None:
            set_user_active(username, req.is_active)
        if req.role is not None:
            set_user_role(username, req.role)
        if req.new_password:
            update_user_password(username, req.new_password)
        return {"ok": True}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


# ─── API Key Persistence & AI Model Discovery ────────────────────────────────

@app.post("/api/settings/api-key")
def save_user_api_key(req: SaveKeyReq, user: Dict[str, Any] = Depends(_current_user)):
    try:
        save_api_key(req.provider, req.api_key, user["username"])
        return {"ok": True}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.delete("/api/settings/api-key/{provider_slug}")
def clear_user_api_key(provider_slug: str, user: Dict[str, Any] = Depends(_current_user)):
    prov = "Anthropic Claude" if "claude" in provider_slug.lower() else "Google Gemini"
    delete_saved_api_key(prov, user["username"])
    return {"ok": True}


@app.post("/api/ai/models")
def list_ai_models(req: ModelsReq, user: Dict[str, Any] = Depends(_current_user)):
    key = _resolve_api_key(req.provider, req.api_key, user["username"])
    if not key:
        defaults = CLAUDE_MODELS if is_claude_key("", req.provider) else GEMINI_DEFAULT_MODELS
        return {"models": defaults, "has_key": False}
    models = get_available_models(key, provider=req.provider, workspace_id=req.workspace_id)
    return {"models": models, "has_key": True}


@app.post("/api/ai/test")
def test_ai(req: TestAIReq, user: Dict[str, Any] = Depends(_current_user)):
    key = _resolve_api_key(req.provider, req.api_key, user["username"])
    if not key:
        raise HTTPException(status_code=400, detail="API key is empty. Enter or save an API key first.")
    ok, msg, models = test_api_connection(
        api_key=key,
        model_name=req.model_name,
        workspace_id=req.workspace_id,
        provider=req.provider,
    )
    return {"ok": ok, "message": msg, "models": models}


# ─── Sessions & Files ────────────────────────────────────────────────────────

@app.get("/api/sessions")
def get_sessions(user: Dict[str, Any] = Depends(_current_user)):
    return {"sessions": list_all_sessions(), "stats": get_database_stats()}


@app.post("/api/sessions")
def create_session(req: CreateSessionReq, user: Dict[str, Any] = Depends(_current_user)):
    sid = str(uuid.uuid4())[:8]
    save_or_update_session(sid, exam_title=req.exam_title or "New Examination", status="draft")
    return {"session_id": sid}


@app.get("/api/sessions/{session_id}")
def get_session_detail(session_id: str, user: Dict[str, Any] = Depends(_current_user)):
    bundle = load_full_session(session_id)
    if not bundle:
        raise HTTPException(status_code=404, detail="Session not found.")
    rubric: Optional[ExamRubric] = bundle.get("rubric")
    gs: Optional[GradingSession] = bundle.get("grading_session")
    return {
        "session_id": session_id,
        "meta": {
            "exam_title": bundle.get("exam_title"),
            "subject": bundle.get("subject"),
            "total_marks": bundle.get("total_marks"),
            "instructions": bundle.get("instructions"),
        },
        "answer_sheets": [
            {"name": f.name, "size": f.size} for f in bundle.get("answer_sheets", [])
        ],
        "question_paper_file": (
            {"name": bundle["question_paper_file"].name, "size": bundle["question_paper_file"].size}
            if bundle.get("question_paper_file")
            else None
        ),
        "rubric_file": (
            {"name": bundle["rubric_file"].name, "size": bundle["rubric_file"].size}
            if bundle.get("rubric_file")
            else None
        ),
        "parsed_rubric": rubric.model_dump(mode="json") if rubric else None,
        "rubric_warnings": rubric_warnings(rubric) if rubric else [],
        "qp_truncated": question_paper_is_truncated(rubric) if rubric else False,
        "grading_session": gs.model_dump(mode="json") if gs else None,
    }


@app.delete("/api/sessions/{session_id}")
def remove_session(session_id: str, user: Dict[str, Any] = Depends(_current_user)):
    ok = delete_session(session_id)
    return {"ok": ok}


@app.post("/api/sessions/{session_id}/files")
async def upload_session_file(
    session_id: str,
    file_type: str = Form(...),
    file: UploadFile = File(...),
    user: Dict[str, Any] = Depends(_current_user),
):
    if file_type not in ("answer_sheet", "question_paper", "rubric"):
        raise HTTPException(status_code=400, detail="Invalid file_type.")
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    stored_name = file.filename or "document.pdf"
    if file_type == "answer_sheet":
        try:
            raw, stored_name = normalize_uploaded_sheet_to_pdf(raw, stored_name)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Could not preprocess answer sheet image: {e}")

    save_file(session_id, file_type, stored_name, raw)

    preview_text = None
    if file_type == "question_paper":
        try:
            preview_text = extract_text_from_file_bytes(raw, stored_name)
            save_or_update_session(
                session_id,
                question_paper_filename=stored_name,
                question_paper_text=preview_text,
            )
        except Exception:
            preview_text = ""

    return {
        "ok": True,
        "filename": stored_name,
        "size": len(raw),
        "file_type": file_type,
        "preview_text": (preview_text[:1500] if preview_text else None),
    }


@app.delete("/api/sessions/{session_id}/files/{file_type}/{filename:path}")
def remove_session_file(
    session_id: str,
    file_type: str,
    filename: str,
    user: Dict[str, Any] = Depends(_current_user),
):
    deleted = delete_file(session_id, file_type, filename)
    if file_type == "answer_sheet":
        delete_student_evaluation_by_file(session_id, filename)
    return {"ok": deleted}


@app.post("/api/sessions/{session_id}/files/preview-ocr")
def preview_sheet_ocr(
    session_id: str,
    req: GradeStudentReq,
    user: Dict[str, Any] = Depends(_current_user),
):
    key = _resolve_api_key(req.provider, req.api_key, user["username"])
    if not key:
        raise HTTPException(status_code=400, detail="API key is required.")
    files = get_files_for_session(session_id, "answer_sheet")
    match = next((f for f in files if f.name == req.filename), None)
    if not match:
        raise HTTPException(status_code=404, detail=f"File '{req.filename}' not found.")
    pages = render_pdf_pages(
        match.getvalue(), dpi=200, enhance_handwriting=True, rotation_offset=req.rotation_offset
    )
    transcript = transcribe_handwritten_sheet(
        [p.image_bytes for p in pages[:4]],
        api_key=key,
        model_name=req.model_name,
        workspace_id=req.workspace_id,
        provider=req.provider,
    )
    return {"filename": req.filename, "page_count": len(pages), "transcript": transcript}


# ─── Rubric Parse & Edit ─────────────────────────────────────────────────────

@app.post("/api/sessions/{session_id}/parse-rubric")
def parse_session_rubric(
    session_id: str,
    req: ParseRubricReq,
    user: Dict[str, Any] = Depends(_current_user),
):
    key = _resolve_api_key(req.provider, req.api_key, user["username"])
    if not key:
        raise HTTPException(status_code=400, detail="Please enter or save your AI API Key first.")

    r_files = get_files_for_session(session_id, "rubric")
    qp_files = get_files_for_session(session_id, "question_paper")
    if not r_files and not qp_files:
        raise HTTPException(status_code=400, detail="Upload at least a Question Paper or a Rubric Document first.")

    r_file = r_files[-1] if r_files else None
    qp_file = qp_files[-1] if qp_files else None

    try:
        parsed = parse_rubric_document(
            file_bytes=r_file.getvalue() if r_file else None,
            filename=r_file.name if r_file else None,
            api_key=key,
            model_name=req.model_name,
            workspace_id=req.workspace_id,
            provider=req.provider,
            question_paper_bytes=qp_file.getvalue() if qp_file else None,
            question_paper_filename=qp_file.name if qp_file else None,
        )
        save_or_update_session(
            session_id=session_id,
            exam_title=parsed.exam_title or "Examination",
            subject=parsed.subject,
            total_marks=parsed.total_marks,
            instructions=parsed.instructions,
            rubric=parsed,
            question_paper_filename=qp_file.name if qp_file else None,
            question_paper_text=parsed.question_paper_text,
            rubric_filename=r_file.name if r_file else None,
            status="parsed",
        )
        return {"rubric": parsed.model_dump(mode="json"), "warnings": rubric_warnings(parsed)}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.put("/api/sessions/{session_id}/rubric")
def update_session_rubric(
    session_id: str,
    rubric: ExamRubric,
    user: Dict[str, Any] = Depends(_current_user),
):
    bundle = load_full_session(session_id)
    if bundle and bundle.get("rubric") and not rubric.question_paper_text:
        rubric.question_paper_text = bundle["rubric"].question_paper_text

    save_or_update_session(
        session_id=session_id,
        exam_title=rubric.exam_title or "Examination",
        subject=rubric.subject,
        total_marks=float(rubric.total_marks),
        instructions=rubric.instructions,
        rubric=rubric,
        question_paper_text=rubric.question_paper_text,
        status="parsed",
    )
    return {"ok": True, "rubric": rubric.model_dump(mode="json"), "warnings": rubric_warnings(rubric)}


# ─── Grading & Student Reports ───────────────────────────────────────────────

@app.post("/api/sessions/{session_id}/grade-student")
def grade_single_student(
    session_id: str,
    req: GradeStudentReq,
    user: Dict[str, Any] = Depends(_current_user),
):
    key = _resolve_api_key(req.provider, req.api_key, user["username"])
    if not key:
        raise HTTPException(status_code=400, detail="API key is required.")

    bundle = load_full_session(session_id)
    if not bundle or not bundle.get("rubric"):
        raise HTTPException(status_code=400, detail="Parse a rubric for this session first.")
    rubric: ExamRubric = bundle["rubric"]
    if req.exam_total_marks and float(req.exam_total_marks) > 0:
        rubric.total_marks = float(req.exam_total_marks)

    sheets = bundle.get("answer_sheets", [])
    match = next((f for f in sheets if f.name == req.filename), None)
    if not match:
        raise HTTPException(status_code=404, detail=f"Answer sheet '{req.filename}' not found in session.")

    label = match.name.rsplit(".", 1)[0].replace("_", " ").strip()
    try:
        pages = render_pdf_pages(
            match.getvalue(),
            dpi=220,
            enhance_handwriting=True,
            rotation_offset=req.rotation_offset,
            mask_header_band=False,
        )
        result = grade_student_exam(
            page_images=[p.image_bytes for p in pages],
            rubric=rubric,
            api_key=key,
            model_name=req.model_name,
            workspace_id=req.workspace_id,
            exam_total_marks=rubric.total_marks,
            provider=req.provider,
            pages_per_request=6,
            attach_images_to_grading=True,
            grading_passes=max(1, min(2, int(req.grading_passes or 1))),
        )
        result.student_name_or_id = label
        result.source_filename = match.name
        save_student_evaluation(session_id, result)
        save_or_update_session(
            session_id,
            exam_title=rubric.exam_title or "Examination",
            subject=rubric.subject,
            total_marks=float(rubric.total_marks),
            instructions=rubric.instructions,
            rubric=rubric,
            status="completed",
        )
        return {"student": result.model_dump(mode="json")}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/sessions/{session_id}/recalculate-total")
def recalc_total(
    session_id: str,
    req: RecalcTotalReq,
    user: Dict[str, Any] = Depends(_current_user),
):
    bundle = load_full_session(session_id)
    if not bundle or not bundle.get("rubric"):
        raise HTTPException(status_code=404, detail="Session or rubric not found.")
    rubric: ExamRubric = bundle["rubric"]
    rubric.total_marks = float(req.total_marks)
    save_or_update_session(session_id, total_marks=float(req.total_marks), rubric=rubric)

    gs: Optional[GradingSession] = bundle.get("grading_session")
    if gs:
        for res in gs.student_results:
            res.total_max_marks = float(req.total_marks)
            res.compute_percentage()
            save_student_evaluation(session_id, res)
    return {"ok": True}


@app.delete("/api/sessions/{session_id}/students/{student_name_or_id:path}")
def delete_single_student_report(
    session_id: str,
    student_name_or_id: str,
    source_filename: str = "",
    user: Dict[str, Any] = Depends(_current_user),
):
    ok = delete_student_evaluation(session_id, student_name_or_id, source_filename)
    return {"ok": ok}


@app.delete("/api/sessions/{session_id}/students")
def delete_all_reports(session_id: str, user: Dict[str, Any] = Depends(_current_user)):
    ok = delete_all_student_evaluations(session_id)
    return {"ok": ok}


# ─── Manual Review ───────────────────────────────────────────────────────────

@app.post("/api/sessions/{session_id}/review")
def submit_review(
    session_id: str,
    req: ReviewReq,
    user: Dict[str, Any] = Depends(_current_user),
):
    bundle = load_full_session(session_id)
    if not bundle or not bundle.get("grading_session"):
        raise HTTPException(status_code=404, detail="Grading session not found.")
    gs: GradingSession = bundle["grading_session"]
    student = next((s for s in gs.student_results if s.student_name_or_id == req.student_name_or_id), None)
    if not student:
        raise HTTPException(status_code=404, detail="Student not found.")
    q = next((x for x in student.results if str(x.question_number) == str(req.question_number)), None)
    if not q:
        raise HTTPException(status_code=404, detail="Question not found.")

    reviewer = user.get("full_name") or user.get("username") or "Faculty"
    if q.ai_marks is None:
        q.ai_marks = q.marks_awarded
    q.marks_awarded = float(req.new_marks)
    q.is_correct = abs(q.marks_awarded - q.max_marks) < 0.01 and q.max_marks > 0
    q.manually_reviewed = True
    q.reviewed_by = reviewer
    q.review_note = req.note or None
    q.confidence_score = 1.0

    if gs.exam_rubric and getattr(gs.exam_rubric, "choice_rules", None):
        apply_choice_rules(gs.exam_rubric, student.results)

    raw_awarded = round(sum(x.marks_awarded for x in student.results if getattr(x, "counted_in_total", True)), 2)
    if student.total_max_marks > 0:
        raw_awarded = min(raw_awarded, float(student.total_max_marks))
    student.total_marks_awarded = raw_awarded
    student.compute_percentage()

    update_question_override(
        session_id=session_id,
        student_name_or_id=student.student_name_or_id,
        question_number=str(q.question_number),
        new_marks=float(req.new_marks),
        reviewed_by=reviewer,
        note=req.note or None,
        action=req.action,
    )
    save_student_evaluation(session_id, student)
    return {"ok": True, "student": student.model_dump(mode="json")}


@app.get("/api/sessions/{session_id}/review-log")
def review_log(session_id: str, user: Dict[str, Any] = Depends(_current_user)):
    return {"logs": get_review_log(session_id)}


# ─── Downloads & Reports ─────────────────────────────────────────────────────

def _load_gs_or_404(session_id: str):
    bundle = load_full_session(session_id)
    if not bundle or not bundle.get("grading_session"):
        raise HTTPException(status_code=404, detail="No grading results available.")
    return bundle


@app.get("/api/sessions/{session_id}/download/excel")
def download_excel(session_id: str, user: Dict[str, Any] = Depends(_current_user)):
    bundle = _load_gs_or_404(session_id)
    excel_bytes, _ = generate_report_bytes(bundle["grading_session"])
    return StreamingResponse(
        io.BytesIO(excel_bytes),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="grading_report_{session_id}.xlsx"'},
    )


@app.get("/api/sessions/{session_id}/download/csv")
def download_csv(session_id: str, user: Dict[str, Any] = Depends(_current_user)):
    bundle = _load_gs_or_404(session_id)
    _, csv_bytes = generate_report_bytes(bundle["grading_session"])
    return StreamingResponse(
        io.BytesIO(csv_bytes),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="grading_report_{session_id}.csv"'},
    )


@app.get("/api/sessions/{session_id}/download/report-card/{student_idx}")
def download_report_card(session_id: str, student_idx: int, user: Dict[str, Any] = Depends(_current_user)):
    bundle = _load_gs_or_404(session_id)
    gs: GradingSession = bundle["grading_session"]
    if student_idx < 0 or student_idx >= len(gs.student_results):
        raise HTTPException(status_code=404, detail="Student not found.")
    student = gs.student_results[student_idx]
    pdf_bytes = generate_student_report_card_pdf(student, gs.exam_rubric)
    safe_name = (student.student_name_or_id or f"Student_{student_idx + 1}").replace(" ", "_")
    return StreamingResponse(
        io.BytesIO(pdf_bytes),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}_Report_Card.pdf"'},
    )


@app.get("/api/sessions/{session_id}/download/annotated/{student_idx}")
def download_annotated(session_id: str, student_idx: int, user: Dict[str, Any] = Depends(_current_user)):
    bundle = _load_gs_or_404(session_id)
    gs: GradingSession = bundle["grading_session"]
    if student_idx < 0 or student_idx >= len(gs.student_results):
        raise HTTPException(status_code=404, detail="Student not found.")
    student = gs.student_results[student_idx]
    pdf_map = {f.name: f.getvalue() for f in bundle.get("answer_sheets", [])}
    src = find_source_pdf(student, pdf_map)
    if not src:
        raise HTTPException(status_code=404, detail="Original answer sheet PDF not found.")
    ann = annotate_graded_pdf(src, student)
    safe_name = (student.student_name_or_id or f"Student_{student_idx + 1}").replace(" ", "_")
    return StreamingResponse(
        io.BytesIO(ann),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}_Graded_Sheet.pdf"'},
    )


@app.get("/api/sessions/{session_id}/students/{student_idx}/question-crop/{question_number:path}")
def download_question_crop(
    session_id: str,
    student_idx: int,
    question_number: str,
    user: Dict[str, Any] = Depends(_current_user),
):
    bundle = _load_gs_or_404(session_id)
    gs: GradingSession = bundle["grading_session"]
    if student_idx < 0 or student_idx >= len(gs.student_results):
        raise HTTPException(status_code=404, detail="Student not found.")
    student = gs.student_results[student_idx]
    q = next((x for x in student.results if str(x.question_number) == str(question_number)), None)
    if not q or not q.box_2d or all(v == 0 for v in q.box_2d):
        raise HTTPException(status_code=404, detail="No cropped region available for this question.")

    pdf_map = {f.name: f.getvalue() for f in bundle.get("answer_sheets", [])}
    src = find_source_pdf(student, pdf_map)
    if not src:
        raise HTTPException(status_code=404, detail="Original answer sheet PDF not found.")
    try:
        crop_bytes = crop_question_region(src, q.page_number, q.box_2d)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return StreamingResponse(
        io.BytesIO(crop_bytes),
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=300"},
    )


@app.get("/api/sessions/{session_id}/download/zip")
def download_zip(session_id: str, user: Dict[str, Any] = Depends(_current_user)):
    bundle = _load_gs_or_404(session_id)
    gs: GradingSession = bundle["grading_session"]
    excel_bytes, csv_bytes = generate_report_bytes(gs)
    pdf_map = {f.name: f.getvalue() for f in bundle.get("answer_sheets", [])}

    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("grading_report.xlsx", excel_bytes)
        zf.writestr("grading_report.csv", csv_bytes)
        for idx, st_res in enumerate(gs.student_results):
            clean = (st_res.student_name_or_id or f"Student_{idx + 1}").replace(" ", "_")
            try:
                zf.writestr(f"report_cards/{clean}_Report_Card.pdf", generate_student_report_card_pdf(st_res, gs.exam_rubric))
            except Exception:
                pass
            src = find_source_pdf(st_res, pdf_map)
            if src:
                try:
                    zf.writestr(f"graded_sheets/{clean}_Graded_Sheet.pdf", annotate_graded_pdf(src, st_res))
                except Exception:
                    pass

    return StreamingResponse(
        io.BytesIO(zbuf.getvalue()),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="grading_bundle_{session_id}.zip"'},
    )


# ─── Accuracy Benchmark ──────────────────────────────────────────────────────

@app.post("/api/sessions/{session_id}/accuracy")
async def check_accuracy(
    session_id: str,
    file: UploadFile = File(...),
    use_original_ai_marks: bool = Form(default=True),
    user: Dict[str, Any] = Depends(_current_user),
):
    bundle = _load_gs_or_404(session_id)
    raw = await file.read()
    try:
        teacher_df = load_teacher_csv(raw)
        ai_df = ai_marks_dataframe(bundle["grading_session"], use_original_ai_marks=use_original_ai_marks)
        report = compare(ai_df, teacher_df)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

    # Convert DataFrame fields if pandas was active locally
    worst = report.get("worst")
    if hasattr(worst, "to_dict"):
        report["worst"] = worst.to_dict("records")
    report.pop("merged", None)
    return JSONResponse(report)


# ─── Model Training & Faculty Calibration ────────────────────────────────────

@app.get("/api/training/overview")
def training_overview(
    session_id: Optional[str] = None,
    user: Dict[str, Any] = Depends(_current_user),
):
    cfg = get_training_config(include_secret=False)
    all_samples = collect_training_samples(session_id=None, reviewed_only=False)
    session_samples = collect_training_samples(session_id=session_id, reviewed_only=False) if session_id else all_samples
    reviewed_total = sum(1 for s in all_samples if s.get("manually_reviewed"))
    examples = list_calibration_examples(limit=100)
    return {
        "config": cfg,
        "stats": {
            "total_samples": len(all_samples),
            "session_samples": len(session_samples),
            "reviewed_samples": reviewed_total,
            "calibration_count": len(examples),
            "recommended_target": 100,
        },
        "calibration_examples": examples,
        "sample_preview": session_samples[:12],
    }


@app.put("/api/training/config")
def update_training_config(
    req: TrainingConfigReq,
    user: Dict[str, Any] = Depends(_current_user),
):
    cfg = save_training_config(
        use_calibration_few_shot=req.use_calibration_few_shot,
        custom_gemini_tuned_model=req.custom_gemini_tuned_model,
        custom_endpoint_url=req.custom_endpoint_url,
        custom_endpoint_model=req.custom_endpoint_model,
        custom_endpoint_api_key=req.custom_endpoint_api_key,
        clear_endpoint_key=req.clear_endpoint_key,
    )
    return {"ok": True, "config": cfg}


@app.post("/api/training/calibration/sync/{session_id}")
def sync_session_calibration(
    session_id: str,
    user: Dict[str, Any] = Depends(_current_user),
):
    reviewer = user.get("full_name") or user.get("username") or "Faculty"
    added = sync_reviewed_examples_from_session(session_id, created_by=reviewer)
    return {"ok": True, "added": added}


@app.post("/api/training/calibration")
def create_calibration_example(
    req: CalibrationExampleReq,
    user: Dict[str, Any] = Depends(_current_user),
):
    reviewer = user.get("full_name") or user.get("username") or "Faculty"
    try:
        row_id = add_calibration_example(
            student_answer=req.student_answer,
            max_marks=req.max_marks,
            teacher_marks=req.teacher_marks,
            subject=req.subject,
            question_number=req.question_number,
            question_type=req.question_type,
            question_text=req.question_text,
            model_answer=req.model_answer,
            teacher_feedback=req.teacher_feedback,
            created_by=reviewer,
        )
        return {"ok": True, "id": row_id}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.delete("/api/training/calibration/{example_id}")
def remove_calibration_example(
    example_id: int,
    user: Dict[str, Any] = Depends(_current_user),
):
    return {"ok": delete_calibration_example(example_id)}


@app.post("/api/training/test-endpoint")
def test_training_endpoint(
    req: TestCustomEndpointReq,
    user: Dict[str, Any] = Depends(_current_user),
):
    cfg = get_training_config(include_secret=True)
    url = (req.custom_endpoint_url or cfg.get("custom_endpoint_url") or "").strip()
    model = (req.custom_endpoint_model or cfg.get("custom_endpoint_model") or "").strip()
    key = (req.custom_endpoint_api_key or cfg.get("custom_endpoint_api_key") or "").strip()
    ok, msg = test_custom_endpoint(url, model, key)
    return {"ok": ok, "message": msg}


@app.get("/api/training/export/jsonl")
def download_training_jsonl(
    fmt: str = "gemini",
    reviewed_only: bool = False,
    session_id: Optional[str] = None,
    user: Dict[str, Any] = Depends(_current_user),
):
    clean_fmt = "openai_qwen" if fmt == "openai_qwen" else "gemini"
    data = export_training_jsonl(
        session_id=(session_id or None),
        fmt=clean_fmt,
        reviewed_only=bool(reviewed_only),
    )
    fname = f"answer_sheet_sft_{clean_fmt}.jsonl"
    return StreamingResponse(
        io.BytesIO(data),
        media_type="application/x-ndjson",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@app.get("/api/training/export/script")
def download_training_script(user: Dict[str, Any] = Depends(_current_user)):
    script_bytes = generate_training_script().encode("utf-8")
    return StreamingResponse(
        io.BytesIO(script_bytes),
        media_type="text/x-python",
        headers={"Content-Disposition": 'attachment; filename="train_grader_model.py"'},
    )


# ─── Static SPA Frontend Serving (Vercel fallback) ───────────────────────────

_PUBLIC_DIR = os.path.join(BASE_DIR, "public")


@app.get("/")
def serve_root():
    return FileResponse(os.path.join(_PUBLIC_DIR, "index.html"), media_type="text/html")


@app.get("/{full_path:path}")
def serve_spa_assets(full_path: str):
    if full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail=f"API route not found: /{full_path}")
    candidate = os.path.normpath(os.path.join(_PUBLIC_DIR, full_path))
    if candidate.startswith(_PUBLIC_DIR) and os.path.isfile(candidate):
        return FileResponse(candidate)
    return FileResponse(os.path.join(_PUBLIC_DIR, "index.html"), media_type="text/html")


def _classify_activity(method: str, path: str) -> Optional[tuple]:
    """Maps mutating/export API calls into (action, session_id, target) for member activity logging."""
    if not path.startswith("/api/"):
        return None
    skip_exact = {
        "/api/health", "/api/auth/me", "/api/auth/login", "/api/auth/register",
        "/api/auth/setup-admin", "/api/auth/logout", "/api/auth/change-password",
        "/api/auth/my-activity", "/api/admin/activity-log", "/api/ai/models",
    }
    if path in skip_exact:
        return None
    if "/question-crop/" in path:
        return None
    if method == "GET" and not (
        "/download/" in path or path.startswith("/api/training/export/") or path == "/api/admin/activity-log/export"
    ):
        return None

    parts = [p for p in path.split("/") if p]  # ['api', ...]
    sid = ""
    if len(parts) >= 3 and parts[1] == "sessions" and not parts[2].startswith("download"):
        sid = parts[2]

    if path == "/api/sessions" and method == "POST":
        return ("session.create", "", "Exam Session")
    if len(parts) == 3 and parts[1] == "sessions" and method == "DELETE":
        return ("session.delete", sid, f"Session {sid}")
    if len(parts) >= 4 and parts[1] == "sessions" and parts[3] == "files":
        if "preview-ocr" in path:
            return ("file.preview_ocr", sid, "Handwriting OCR Preview")
        if method == "POST":
            return ("file.upload", sid, "Uploaded Document")
        if method == "DELETE":
            return ("file.delete", sid, "/".join(parts[4:]))
    if path.endswith("/parse-rubric"):
        return ("rubric.parse", sid, "Parse Rubric & Paper")
    if path.endswith("/rubric") and method == "PUT":
        return ("rubric.update", sid, "Edit Rubric")
    if path.endswith("/grade-student"):
        return ("grading.grade_student", sid, "Grade Answer Sheet")
    if path.endswith("/recalculate-total"):
        return ("grading.recalculate_total", sid, "Recalculate Exam Total")
    if len(parts) >= 4 and parts[3] == "students" and method == "DELETE":
        return ("report.delete_student" if len(parts) > 4 else "report.delete_all", sid, parts[4] if len(parts) > 4 else "All Reports")
    if path.endswith("/review") and method == "POST":
        return ("review.override", sid, "Manual Review Override")
    if path.endswith("/accuracy") and method == "POST":
        return ("accuracy.benchmark", sid, "AI vs Teacher Benchmark")
    if "/download/" in path:
        kind = parts[-2] if len(parts) >= 5 and parts[-1].isdigit() else parts[-1]
        return (f"export.{kind}", sid, f"Download {kind}")
    if path.startswith("/api/settings/api-key"):
        act = "settings.save_api_key" if method == "POST" else "settings.clear_api_key"
        return (act, "", parts[-1] if len(parts) > 3 else "AI Key")
    if path == "/api/ai/test":
        return ("ai.test_connection", "", "Test AI Connection")
    if path.startswith("/api/training/"):
        if "sync" in path:
            return ("training.sync_calibration", parts[-1], "Sync Calibration")
        if "calibration" in path:
            return ("training.add_calibration" if method == "POST" else "training.delete_calibration", "", parts[-1])
        if "config" in path:
            return ("training.update_config", "", "Model Training Config")
        if "test-endpoint" in path:
            return ("training.test_endpoint", "", "Test Custom Endpoint")
        if "export" in path:
            return ("training.export", "", parts[-1])
    if path.startswith("/api/admin/"):
        if path == "/api/admin/activity-log/export":
            return ("admin.export_activity_log", "", "CSV Export")
        if path == "/api/admin/registration-settings":
            return ("admin.update_registration_settings", "", "Registration Policy")
        if path == "/api/admin/users":
            return ("admin.create_user", "", "Create Member")
        if path.startswith("/api/admin/users/"):
            return ("admin.update_user", "", parts[-1])

    return (f"{method.lower()}.{parts[1] if len(parts) > 1 else 'api'}", sid, path)


@app.middleware("http")
async def _member_activity_middleware(request: Request, call_next):
    response = await call_next(request)
    if _IMPORT_ERROR:
        return response
    info = _classify_activity(request.method, request.url.path)
    if info is None:
        return response

    action, sid, target = info
    token = request.cookies.get(_COOKIE_NAME)
    user = _verify_token(token)
    if not user and os.getenv("ALLOW_NO_PASSWORD", "").strip() == "1":
        user = {"username": "local", "full_name": "Local Faculty", "role": "admin"}

    uname = user.get("username", "anonymous") if user else "anonymous"
    fname = user.get("full_name", "") if user else ""
    urole = user.get("role", "") if user else ""
    status = "ok" if response.status_code < 400 else f"error ({response.status_code})"
    log_user_activity(
        username=uname,
        action=action,
        full_name=fname,
        user_role=urole,
        target=target,
        session_id=sid,
        details=f"{request.method} {request.url.path}",
        status=status,
        ip_address=_client_ip(request),
    )
    return response


class _VercelPathMiddleware:
    """Restores original /api/* path passed via __vpath when Vercel rewrites to /api/index.py."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            from urllib.parse import parse_qsl, urlencode

            raw_qs = scope.get("query_string", b"").decode("latin-1")
            pairs = parse_qsl(raw_qs, keep_blank_values=True)
            vpath = None
            kept = []
            for k, v in pairs:
                if k == "__vpath" and not vpath:
                    vpath = v
                else:
                    kept.append((k, v))
            if vpath:
                if not vpath.startswith("/"):
                    vpath = "/" + vpath
                scope["path"] = vpath
                scope["raw_path"] = vpath.encode("latin-1")
                scope["query_string"] = urlencode(kept).encode("latin-1")
        await self.app(scope, receive, send)


app.add_middleware(_VercelPathMiddleware)
