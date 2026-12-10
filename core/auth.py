"""
Built-in Faculty Authentication & Account Management (SQLite & PostgreSQL).

Uses PBKDF2-HMAC-SHA256 with per-user random salt and constant-time comparison.
"""
import datetime
import hashlib
import hmac
import secrets
from typing import Any, Dict, List, Optional

from core.database import _exec, get_connection, init_db

_ITERATIONS = 200_000


def hash_password(password: str) -> str:
    """Hashes a plaintext password with a 16-byte random salt using PBKDF2-HMAC-SHA256."""
    if not password or len(password) < 6:
        raise ValueError("Password must be at least 6 characters long.")
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), _ITERATIONS)
    return f"pbkdf2_sha256${_ITERATIONS}${salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verifies a plaintext password against a stored PBKDF2 hash in constant time."""
    if not password or not stored_hash:
        return False
    try:
        algo, iters_s, salt_hex, hash_hex = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iters_s)
        )
        return hmac.compare_digest(dk.hex(), hash_hex)
    except Exception:
        return False


def count_users() -> int:
    """Returns total number of registered user accounts."""
    init_db()
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(cursor, "SELECT COUNT(*) AS cnt FROM users", (), pg=pg)
        return int(cursor.fetchone()["cnt"])


def create_user(
    username: str,
    password: str,
    full_name: str,
    email: str = "",
    role: str = "faculty",
) -> Dict[str, Any]:
    """Creates a new faculty or admin account."""
    init_db()
    clean_user = (username or "").strip().lower()
    clean_name = (full_name or "").strip()
    if not clean_user or len(clean_user) < 3 or " " in clean_user:
        raise ValueError("Username must be at least 3 characters with no spaces.")
    if not clean_name:
        raise ValueError("Full name is required.")
    if role not in ("admin", "faculty"):
        role = "faculty"

    pw_hash = hash_password(password)
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()

    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(cursor, "SELECT 1 FROM users WHERE username = ?", (clean_user,), pg=pg)
        if cursor.fetchone():
            raise ValueError(f"Username '{clean_user}' already exists.")

        _exec(
            cursor,
            """
            INSERT INTO users (username, full_name, email, role, password_hash, is_active, created_at)
            VALUES (?, ?, ?, ?, ?, 1, ?);
            """,
            (clean_user, clean_name, (email or "").strip(), role, pw_hash, now),
            pg=pg,
        )
        conn.commit()

    return {
        "username": clean_user,
        "full_name": clean_name,
        "email": (email or "").strip(),
        "role": role,
        "is_active": True,
        "created_at": now,
    }


def authenticate_user(username: str, password: str) -> Optional[Dict[str, Any]]:
    """Verifies credentials and returns user profile dict if valid and active."""
    init_db()
    clean_user = (username or "").strip().lower()
    if not clean_user or not password:
        return None

    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(
            cursor,
            "SELECT username, full_name, email, role, password_hash, is_active FROM users WHERE username = ?",
            (clean_user,),
            pg=pg,
        )
        row = cursor.fetchone()
        if not row or not int(row["is_active"]):
            return None
        if not verify_password(password, row["password_hash"]):
            return None

        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        _exec(
            cursor,
            "UPDATE users SET last_login_at = ? WHERE username = ?",
            (now, clean_user),
            pg=pg,
        )
        conn.commit()

        return {
            "username": row["username"],
            "full_name": row["full_name"],
            "email": row["email"] or "",
            "role": row["role"],
        }


def list_users() -> List[Dict[str, Any]]:
    """Lists all user accounts (without password hashes)."""
    init_db()
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(
            cursor,
            "SELECT username, full_name, email, role, is_active, created_at, last_login_at FROM users ORDER BY created_at ASC",
            (),
            pg=pg,
        )
        return [dict(r) for r in cursor.fetchall()]


def update_user_password(username: str, new_password: str) -> bool:
    """Updates a user's password (admin reset or internal use)."""
    init_db()
    clean_user = (username or "").strip().lower()
    pw_hash = hash_password(new_password)
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(
            cursor,
            "UPDATE users SET password_hash = ? WHERE username = ?",
            (pw_hash, clean_user),
            pg=pg,
        )
        conn.commit()
        return cursor.rowcount > 0


def change_own_password(username: str, current_password: str, new_password: str) -> bool:
    """Verifies a registered user's current password and updates it to a new password."""
    init_db()
    clean_user = (username or "").strip().lower()
    if not clean_user:
        raise ValueError("Username is required.")
    if not current_password:
        raise ValueError("Current password is required.")

    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(
            cursor,
            "SELECT password_hash, is_active FROM users WHERE username = ?",
            (clean_user,),
            pg=pg,
        )
        row = cursor.fetchone()
        if not row or not int(row["is_active"]):
            raise ValueError("Account not found or disabled.")
        if not verify_password(current_password, row["password_hash"]):
            raise ValueError("Current password is incorrect.")
        if new_password == current_password:
            raise ValueError("New password must be different from your current password.")

        pw_hash = hash_password(new_password)
        _exec(
            cursor,
            "UPDATE users SET password_hash = ? WHERE username = ?",
            (pw_hash, clean_user),
            pg=pg,
        )
        conn.commit()
        return cursor.rowcount > 0


def set_user_active(username: str, is_active: bool) -> bool:
    """Enables or disables a user account."""
    init_db()
    clean_user = (username or "").strip().lower()
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(
            cursor,
            "UPDATE users SET is_active = ? WHERE username = ?",
            (1 if is_active else 0, clean_user),
            pg=pg,
        )
        conn.commit()
        return cursor.rowcount > 0


def delete_user(username: str) -> bool:
    """Deletes a user account."""
    init_db()
    clean_user = (username or "").strip().lower()
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(cursor, "DELETE FROM users WHERE username = ?", (clean_user,), pg=pg)
        conn.commit()
        return cursor.rowcount > 0


def get_user(username: str) -> Optional[Dict[str, Any]]:
    """Fetches a single user's profile (without password_hash)."""
    init_db()
    clean_user = (username or "").strip().lower()
    if not clean_user:
        return None
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(
            cursor,
            "SELECT username, full_name, email, role, is_active, created_at, last_login_at FROM users WHERE username = ?",
            (clean_user,),
            pg=pg,
        )
        row = cursor.fetchone()
        return dict(row) if row else None


def update_user_profile(username: str, full_name: str, email: str = "") -> bool:
    """Updates a user's display name and email."""
    init_db()
    clean_user = (username or "").strip().lower()
    clean_name = (full_name or "").strip()
    if not clean_name:
        raise ValueError("Full name cannot be empty.")
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(
            cursor,
            "UPDATE users SET full_name = ?, email = ? WHERE username = ?",
            (clean_name, (email or "").strip(), clean_user),
            pg=pg,
        )
        conn.commit()
        return cursor.rowcount > 0


def set_user_role(username: str, role: str) -> bool:
    """Updates a user's role ('admin' or 'faculty')."""
    if role not in ("admin", "faculty"):
        raise ValueError("Role must be 'admin' or 'faculty'.")
    init_db()
    clean_user = (username or "").strip().lower()
    with get_connection() as (conn, pg):
        cursor = conn.cursor()
        _exec(
            cursor,
            "UPDATE users SET role = ? WHERE username = ?",
            (role, clean_user),
            pg=pg,
        )
        conn.commit()
        return cursor.rowcount > 0


def ensure_admin_from_env() -> bool:
    """
    If no users exist and ADMIN_USERNAME + ADMIN_PASSWORD are provided via env or st.secrets,
    seeds the initial admin profile automatically.
    """
    import os
    if count_users() > 0:
        return False

    def _cfg(name: str) -> str:
        val = os.getenv(name, "").strip()
        if not val:
            try:
                import streamlit as st
                if hasattr(st, "secrets"):
                    val = str(st.secrets.get(name, "") or "").strip()
            except Exception:
                val = ""
        return val

    u = _cfg("ADMIN_USERNAME")
    p = _cfg("ADMIN_PASSWORD")
    if not u or not p:
        return False
    name = _cfg("ADMIN_NAME") or "Administrator"
    email = _cfg("ADMIN_EMAIL")
    create_user(u, p, name, email=email, role="admin")
    return True


_REG_SETTINGS_KEY = "auth_registration_settings_v1"


def get_registration_settings(include_secret: bool = False) -> Dict[str, Any]:
    """
    Returns universal self-registration settings:
      - allow_self_signup (bool, defaults to True so any user can create login credentials)
      - requires_invite_code (bool)
      - invite_code (str, masked unless include_secret=True)
    """
    import json
    from core.database import get_setting

    cfg: Dict[str, Any] = {
        "allow_self_signup": True,
        "invite_code": "",
        "requires_invite_code": False,
    }
    raw = get_setting(_REG_SETTINGS_KEY)
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                if "allow_self_signup" in parsed:
                    cfg["allow_self_signup"] = bool(parsed["allow_self_signup"])
                if isinstance(parsed.get("invite_code"), str):
                    cfg["invite_code"] = parsed["invite_code"].strip()
        except Exception:
            pass

    cfg["requires_invite_code"] = bool(cfg["invite_code"])
    if not include_secret:
        cfg["invite_code"] = ""
    return cfg


def save_registration_settings(
    allow_self_signup: Optional[bool] = None,
    invite_code: Optional[str] = None,
    clear_invite_code: bool = False,
) -> Dict[str, Any]:
    """Persists universal self-registration policy in app_settings."""
    import json
    from core.database import save_setting

    cur = get_registration_settings(include_secret=True)
    if allow_self_signup is not None:
        cur["allow_self_signup"] = bool(allow_self_signup)
    if clear_invite_code:
        cur["invite_code"] = ""
    elif invite_code is not None and invite_code.strip():
        cur["invite_code"] = invite_code.strip()

    save_setting(
        _REG_SETTINGS_KEY,
        json.dumps(
            {
                "allow_self_signup": cur["allow_self_signup"],
                "invite_code": cur["invite_code"],
            }
        ),
    )
    return get_registration_settings(include_secret=False)

