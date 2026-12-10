"""
Main Streamlit application entry point.
"""
import streamlit as st
import os

try:  # Load .env for local development (python-dotenv is in requirements.txt)
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

from ui.sidebar import render_sidebar
from ui.upload_page import render_upload_page
from ui.rubric_editor import render_rubric_editor
from ui.grading_page import render_grading_page
from ui.review_page import render_review_page
from ui.results_page import render_results_page
from ui.dashboard_page import render_dashboard_page
from ui.student_reports_page import render_student_reports_page
from ui.accuracy_page import render_accuracy_page
from ui.training_page import render_training_page
from ui.admin_page import render_admin_page

import hmac
import uuid
from core.database import init_db, get_saved_api_key
from core.theme_manager import generate_theme_css

def load_css():
    """Loads custom CSS styles and injects White & Red theme CSS variables."""
    theme_vars = generate_theme_css()
    st.markdown(theme_vars, unsafe_allow_html=True)

    css_path = os.path.join(os.path.dirname(__file__), 'assets', 'styles.css')
    try:
        with open(css_path, 'r') as f:
            st.markdown(f"<style>{f.read()}</style>", unsafe_allow_html=True)
    except FileNotFoundError:
        pass # Ignore if css file doesn't exist yet

def init_session_state():
    """Initializes Streamlit session state variables."""
    if 'current_page' not in st.session_state:
        st.session_state['current_page'] = 'upload'
    if 'ai_provider' not in st.session_state:
        st.session_state['ai_provider'] = 'Anthropic Claude'

    uname = st.session_state.get("authenticated_username", "")
    if ('claude_api_key' not in st.session_state or not st.session_state['claude_api_key']) and not st.session_state.get('claude_key_cleared'):
        c_key = get_saved_api_key("Anthropic Claude", uname)
        if not c_key:
            c_key = os.getenv("ANTHROPIC_API_KEY", "")
        if not c_key and hasattr(st, "secrets"):
            try:
                c_key = st.secrets.get("ANTHROPIC_API_KEY", "")
            except Exception:
                pass
        st.session_state['claude_api_key'] = c_key

    if ('gemini_api_key' not in st.session_state or not st.session_state['gemini_api_key']) and not st.session_state.get('gemini_key_cleared'):
        g_key = get_saved_api_key("Google Gemini", uname)
        if not g_key:
            g_key = os.getenv("GEMINI_API_KEY", "")
        if not g_key and hasattr(st, "secrets"):
            try:
                g_key = st.secrets.get("GEMINI_API_KEY", "")
            except Exception:
                pass
        st.session_state['gemini_api_key'] = g_key

    # Active API key and selected model based on active provider
    if st.session_state['ai_provider'] == 'Google Gemini':
        st.session_state['api_key'] = st.session_state.get('gemini_api_key', '')
        if 'selected_model' not in st.session_state or 'claude' in st.session_state.get('selected_model', ''):
            st.session_state['selected_model'] = 'gemini-2.5-flash'
    else:
        st.session_state['ai_provider'] = 'Anthropic Claude'
        st.session_state['api_key'] = st.session_state.get('claude_api_key', '')
        if 'selected_model' not in st.session_state or 'gemini' in st.session_state.get('selected_model', ''):
            st.session_state['selected_model'] = 'claude-sonnet-4-6'

    if 'session_id' not in st.session_state:
        st.session_state['session_id'] = str(uuid.uuid4())[:8]
    if 'uploaded_pdfs' not in st.session_state:
        st.session_state['uploaded_pdfs'] = []
    if 'rubric_file' not in st.session_state:
        st.session_state['rubric_file'] = None
    if 'question_paper_file' not in st.session_state:
        st.session_state['question_paper_file'] = None
    if 'question_paper_text' not in st.session_state:
        st.session_state['question_paper_text'] = None
    if 'parsed_rubric' not in st.session_state:
        st.session_state['parsed_rubric'] = None
    if 'grading_session' not in st.session_state:
        st.session_state['grading_session'] = None

def _get_setting(name: str) -> str:
    val = os.getenv(name, "")
    if not val:
        try:
            val = st.secrets.get(name, "")
        except Exception:
            val = ""
    return val or ""


def _sso_configured() -> bool:
    try:
        return bool(hasattr(st, "login") and hasattr(st, "secrets") and st.secrets.get("auth"))
    except Exception:
        return False


def require_login() -> bool:
    """
    Authentication gate:
    1. University OIDC / SSO (`st.login()`) if `[auth]` is configured in `.streamlit/secrets.toml`.
    2. Built-in Faculty Accounts (SQLite/PostgreSQL `users` table) with first-time Admin setup.
    3. Shared `APP_PASSWORD` fallback if configured in env/secrets.
    """
    if _sso_configured():
        if getattr(st.user, "is_logged_in", False):
            st.session_state["auth_mode"] = "sso"
            st.session_state["authenticated_user"] = (
                getattr(st.user, "name", None) or getattr(st.user, "email", None) or "Faculty"
            )
            return True
        st.title("🎓 Faculty Sign In (University SSO)")
        st.markdown("Sign in with your institutional account to access exam grading and student records.")
        if st.button("🔐 Sign in with SSO", type="primary"):
            st.login()
        return False

    if st.session_state.get("authenticated"):
        if not st.session_state.get("auth_mode"):
            st.session_state["auth_mode"] = "local_accounts"
        return True

    from core.auth import authenticate_user, count_users, create_user, ensure_admin_from_env, get_registration_settings
    from core.database import log_user_activity

    ensure_admin_from_env()
    n_users = count_users()
    expected = _get_setting("APP_PASSWORD")
    reg_cfg = get_registration_settings(include_secret=True)

    if n_users == 0 and not expected and _get_setting("ALLOW_NO_PASSWORD") == "1":
        st.session_state["auth_mode"] = "local_dev"
        st.sidebar.warning("🔓 Running without a password (ALLOW_NO_PASSWORD=1). Local use only.")
        return True

    col_spacer1, col_card, col_spacer2 = st.columns([1, 1.6, 1])
    with col_card:
        if n_users == 0:
            st.title("🎓 upGrad SOT — Setup Admin Account")
            st.markdown(
                "Create the first **Administrator** account to secure the Answer Sheet Grader. "
                "You can add more faculty/reviewer accounts after signing in."
            )
            with st.form("setup_admin_form"):
                full_name = st.text_input("Full Name", placeholder="e.g. Dr. Bhavinhya Rao")
                email = st.text_input("Email (optional)", placeholder="faculty@upgrad.com")
                username = st.text_input("Username", placeholder="e.g. admin")
                pw1 = st.text_input("Password (min 6 chars)", type="password")
                pw2 = st.text_input("Confirm Password", type="password")
                submitted = st.form_submit_button("🚀 Create Admin & Sign In", type="primary", use_container_width=True)
                if submitted:
                    if pw1 != pw2:
                        st.error("Passwords do not match.")
                    else:
                        try:
                            user = create_user(username, pw1, full_name, email=email, role="admin")
                            log_user_activity(user["username"], "auth.setup_admin", full_name=user["full_name"], user_role="admin", details="Streamlit initial admin created")
                            st.session_state["authenticated"] = True
                            st.session_state["auth_mode"] = "local_accounts"
                            st.session_state["authenticated_user"] = user["full_name"]
                            st.session_state["authenticated_username"] = user["username"]
                            st.session_state["authenticated_role"] = user["role"]
                            st.rerun()
                        except Exception as e:
                            st.error(str(e))
        else:
            st.title("🔐 Faculty Portal")
            st.markdown("Sign in or create your own login credentials for Answer Sheet Grader.")
            if reg_cfg["allow_self_signup"]:
                tab_in, tab_up = st.tabs(["🔐 Sign In", "➕ Create Account"])
            else:
                tab_in = st.container()
                tab_up = None

            with tab_in:
                with st.form("faculty_login_form"):
                    username = st.text_input("Username", placeholder="username")
                    pwd = st.text_input("Password", type="password")
                    submitted = st.form_submit_button("🔓 Sign In", type="primary", use_container_width=True)
                    if submitted:
                        user = authenticate_user(username, pwd)
                        if user:
                            log_user_activity(user["username"], "auth.login", full_name=user["full_name"], user_role=user["role"], details="Streamlit sign in")
                            st.session_state["authenticated"] = True
                            st.session_state["auth_mode"] = "local_accounts"
                            st.session_state["authenticated_user"] = user["full_name"]
                            st.session_state["authenticated_username"] = user["username"]
                            st.session_state["authenticated_role"] = user["role"]
                            st.rerun()
                        else:
                            log_user_activity(username or "unknown", "auth.login_failed", details="Streamlit invalid credentials", status="error")
                            st.error("Invalid username or password, or account is disabled.")

            if tab_up is not None:
                with tab_up:
                    with st.form("universal_register_form"):
                        r_name = st.text_input("Full Name", placeholder="Prof. Sharma")
                        r_user = st.text_input("Username (min 3 chars, no spaces)", placeholder="prof_sharma")
                        r_email = st.text_input("Email (optional)", placeholder="sharma@university.edu")
                        r_pw1 = st.text_input("Password (min 6 chars)", type="password")
                        r_pw2 = st.text_input("Confirm Password", type="password")
                        r_inv = st.text_input("Registration Invite Code", type="password") if reg_cfg["requires_invite_code"] else ""
                        if st.form_submit_button("➕ Create Account & Sign In", type="primary", use_container_width=True):
                            if r_pw1 != r_pw2:
                                st.error("Passwords do not match.")
                            elif reg_cfg["requires_invite_code"] and not hmac.compare_digest((r_inv or "").strip(), reg_cfg.get("invite_code") or ""):
                                st.error("Invalid or missing registration invite code.")
                            else:
                                try:
                                    user = create_user(r_user, r_pw1, r_name, email=r_email, role="faculty")
                                    log_user_activity(user["username"], "auth.register", full_name=user["full_name"], user_role="faculty", details="Streamlit self-registration")
                                    st.session_state["authenticated"] = True
                                    st.session_state["auth_mode"] = "local_accounts"
                                    st.session_state["authenticated_user"] = user["full_name"]
                                    st.session_state["authenticated_username"] = user["username"]
                                    st.session_state["authenticated_role"] = user["role"]
                                    st.rerun()
                                except Exception as e:
                                    st.error(str(e))

        if expected:
            with st.expander("Or sign in with shared Access Password", expanded=(n_users == 0)):
                shared_pwd = st.text_input("Shared Access Password", type="password", key="shared_app_pwd")
                if st.button("Log in with Access Password", key="btn_shared_pwd"):
                    if hmac.compare_digest(shared_pwd.encode(), expected.encode()):
                        st.session_state["authenticated"] = True
                        st.session_state["auth_mode"] = "password"
                        st.rerun()
                    else:
                        st.error("Incorrect access password.")
    return False


def main():
    init_db()
    st.set_page_config(
        page_title='upGrad School of Technology — Answer Sheet Grader', 
        page_icon='🎓', 
        layout='wide',
        initial_sidebar_state="expanded"
    )
    
    load_css()
    if not require_login():
        return
    init_session_state()
    render_sidebar()
    
    page = st.session_state['current_page']
    
    if page == 'upload':
        render_upload_page()
    elif page == 'rubric_review':
        render_rubric_editor()
    elif page == 'grade':
        render_grading_page()
    elif page == 'review':
        render_review_page()
    elif page == 'dashboard':
        render_dashboard_page()
    elif page == 'student_reports':
        render_student_reports_page()
    elif page == 'downloads':
        render_results_page()
    elif page == 'accuracy':
        render_accuracy_page()
    elif page == 'training':
        render_training_page()
    elif page == 'admin_profile':
        render_admin_page()
    else:
        render_upload_page()

if __name__ == "__main__":
    main()
