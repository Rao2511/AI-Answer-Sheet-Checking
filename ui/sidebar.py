import os
import streamlit as st
from core.theme_manager import get_theme
from core.database import save_api_key, get_saved_api_key, delete_saved_api_key


# Navigation items for Answer Sheet Grader
NAV_ITEMS = [
    ("📤", "Upload Documents", "upload"),
    ("📋", "Rubric Review", "rubric_review"),
    ("⚡", "Auto-Grade Exam", "grade"),
    ("🔍", "Manual Review", "review"),
    ("📑", "Student Reports", "student_reports"),
    ("📊", "Class Analytics", "dashboard"),
    ("📥", "Export & Downloads", "downloads"),
    ("🎯", "Accuracy Check", "accuracy"),
    ("🧠", "Model Training", "training"),
    ("👑", "Admin Profile", "admin_profile"),
]


def get_upgrad_logo_base64() -> str:
    """Reads the upGrad School of Technology logo and returns it as base64."""
    logo_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "assets", "upgrad_logo.jpg")
    try:
        if os.path.exists(logo_path):
            import base64
            with open(logo_path, "rb") as f:
                return base64.b64encode(f.read()).decode("utf-8")
    except Exception:
        pass
    return ""


def render_sidebar():
    """Renders the upGrad School of Technology Answer Sheet Grader sidebar."""
    theme = get_theme()

    with st.sidebar:
        # ── 1. upGrad School of Technology Logo & Header ──────────────
        logo_b64 = get_upgrad_logo_base64()

        if logo_b64:
            st.markdown(
                f"""
                <div style="padding: 12px 4px 14px 4px; text-align: center;">
                    <img src="data:image/jpeg;base64,{logo_b64}" 
                         style="width: 175px; max-width: 100%; height: auto; display: block; margin: 0 auto;" 
                         alt="upGrad School of Technology" />
                    <div style="
                        font-size: 0.96rem; 
                        color: #0f172a; 
                        font-weight: 800; 
                        letter-spacing: -0.02em; 
                        margin-top: 10px;
                    ">Answer Sheet Grader</div>
                </div>
                """,
                unsafe_allow_html=True,
            )
        else:
            st.markdown(
                f"""
                <div style="padding: 14px 4px 10px 4px;">
                    <div style="display: flex; align-items: center; gap: 10px;">
                        <div style="
                            width: 40px; 
                            height: 40px; 
                            border-radius: 10px; 
                            background: {theme['accent_primary']}; 
                            display: flex; 
                            align-items: center; 
                            justify-content: center;
                            font-size: 1.25rem;
                            color: white;
                            box-shadow: 0 4px 12px rgba(235, 28, 36, 0.25);
                        ">🎓</div>
                        <div>
                            <div style="font-size: 1.1rem; font-weight: 800; color: #0f172a; line-height: 1.15;">
                                upGrad <span style="color:#eb1c24;">SOT</span>
                            </div>
                            <div style="font-size: 0.72rem; color: #64748b; font-weight: 600;">
                                Answer Sheet Grader
                            </div>
                        </div>
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )

        st.markdown("<div style='height: 8px;'></div>", unsafe_allow_html=True)

        # ── 2. Navigation Menu ─────────────────────────────────────────
        current_page = st.session_state.get("current_page", "upload")
        session = st.session_state.get("grading_session")

        for icon, label, page_key in NAV_ITEMS:
            is_active = current_page == page_key
            display_label = label
            display_icon = icon
            if page_key == "admin_profile" and st.session_state.get("authenticated_role") != "admin":
                display_icon = "👤"
                display_label = "My Profile"

            # Badge indicator
            badge = ""
            if page_key == "review" and session and session.students_needing_review > 0:
                badge = f"  [{session.students_needing_review}]"
            elif page_key == "student_reports" and session and session.total_students > 0:
                badge = f"  [{session.total_students}]"

            if is_active:
                btn_label = f"{display_icon}  {display_label}{badge}  ✦"
            else:
                btn_label = f"{display_icon}  {display_label}{badge}"

            if st.button(
                btn_label,
                key=f"nav_{page_key}",
                use_container_width=True,
                type="primary" if is_active else "secondary",
            ):
                st.session_state["current_page"] = page_key
                st.rerun()

        st.divider()

        # ── 4. ⚡ AI Engine & Provider Configuration ───────────────────
        st.markdown(
            "<p style='font-size:0.72rem; color:#94a3b8; font-weight:700; "
            "text-transform:uppercase; letter-spacing:0.08em; margin-bottom:6px;'>⚡ AI Evaluation Engine</p>",
            unsafe_allow_html=True,
        )

        from core.ai_client import (
            is_claude_key,
            get_available_models,
            CLAUDE_MODELS,
            GEMINI_DEFAULT_MODELS,
            test_api_connection,
        )

        # Initialize stored keys from DB, then env or secrets if not present
        uname = st.session_state.get("authenticated_username", "")
        if not st.session_state.get("claude_api_key") and not st.session_state.get("claude_key_cleared"):
            c_env = get_saved_api_key("Anthropic Claude", uname)
            if not c_env:
                c_env = os.getenv("ANTHROPIC_API_KEY", "")
            if not c_env and hasattr(st, "secrets"):
                try:
                    c_env = st.secrets.get("ANTHROPIC_API_KEY", "")
                except Exception:
                    pass
            st.session_state["claude_api_key"] = c_env

        if not st.session_state.get("gemini_api_key") and not st.session_state.get("gemini_key_cleared"):
            g_env = get_saved_api_key("Google Gemini", uname)
            if not g_env:
                g_env = os.getenv("GEMINI_API_KEY", "")
            if not g_env and hasattr(st, "secrets"):
                try:
                    g_env = st.secrets.get("GEMINI_API_KEY", "")
                except Exception:
                    pass
            st.session_state["gemini_api_key"] = g_env

        raw_provider = st.session_state.get("ai_provider", "Anthropic Claude")
        provider_options = ["🔴 Anthropic Claude", "🟢 Google Gemini"]
        provider_idx = 1 if "Gemini" in raw_provider else 0

        selected_label = st.radio(
            "Select AI Provider",
            options=provider_options,
            index=provider_idx,
            horizontal=False,
            label_visibility="collapsed",
            key="radio_provider_selector",
        )
        if "Claude" in selected_label:
            active_provider = "Anthropic Claude"
            is_claude = True
            is_gemini = False
        else:
            active_provider = "Google Gemini"
            is_claude = False
            is_gemini = True

        # Handle provider switch
        if active_provider != st.session_state.get("ai_provider"):
            st.session_state["ai_provider"] = active_provider
            st.session_state.pop("cached_models", None)
            if is_claude:
                st.session_state["api_key"] = st.session_state.get("claude_api_key", "")
                st.session_state["selected_model"] = "claude-sonnet-4-6"
            else:
                st.session_state["api_key"] = st.session_state.get("gemini_api_key", "")
                st.session_state["selected_model"] = "gemini-2.5-flash"
            st.rerun()

        # Engine Settings
        if is_claude:
            st.markdown(
                "<p style='font-size:0.72rem; color:#64748b; font-weight:700; "
                "text-transform:uppercase; letter-spacing:0.06em; margin-top:6px; margin-bottom:4px;'>🔴 Claude API Key</p>",
                unsafe_allow_html=True,
            )
            if st.session_state.pop("clear_claude_input_pending", False):
                st.session_state["input_claude_active_key"] = ""
            c_key_input = st.text_input(
                "Claude API Key",
                type="password",
                value=st.session_state.get("claude_api_key", ""),
                placeholder="sk-ant-...",
                label_visibility="collapsed",
                key="input_claude_active_key",
            )
            if c_key_input != st.session_state.get("claude_api_key"):
                st.session_state["claude_api_key"] = c_key_input
                if c_key_input.strip():
                    st.session_state.pop("claude_key_cleared", None)
                st.session_state.pop("cached_models", None)
            st.session_state["api_key"] = c_key_input
            active_key = c_key_input

            kc1, kc2 = st.columns(2)
            with kc1:
                if st.button("💾 Save Key", key="btn_save_claude_key", use_container_width=True):
                    if c_key_input.strip():
                        save_api_key("Anthropic Claude", c_key_input.strip(), uname)
                        st.session_state["claude_api_key"] = c_key_input.strip()
                        st.session_state.pop("claude_key_cleared", None)
                        st.success("Claude key saved.")
                    else:
                        st.warning("Enter a key first.")
            with kc2:
                if st.button("🗑️ Clear", key="btn_clear_claude_key", use_container_width=True):
                    delete_saved_api_key("Anthropic Claude", uname)
                    st.session_state["claude_api_key"] = ""
                    st.session_state["api_key"] = ""
                    st.session_state["claude_key_cleared"] = True
                    st.session_state["clear_claude_input_pending"] = True
                    st.session_state.pop("cached_models", None)
                    st.rerun()
            if get_saved_api_key("Anthropic Claude", uname):
                st.caption("✓ Claude key saved")

        else:
            st.markdown(
                "<p style='font-size:0.72rem; color:#64748b; font-weight:700; "
                "text-transform:uppercase; letter-spacing:0.06em; margin-top:6px; margin-bottom:4px;'>🟢 Gemini API Key</p>",
                unsafe_allow_html=True,
            )
            if st.session_state.pop("clear_gemini_input_pending", False):
                st.session_state["input_gemini_active_key"] = ""
            g_key_input = st.text_input(
                "Gemini API Key",
                type="password",
                value=st.session_state.get("gemini_api_key", ""),
                placeholder="AIzaSy...",
                label_visibility="collapsed",
                key="input_gemini_active_key",
            )
            if g_key_input != st.session_state.get("gemini_api_key"):
                st.session_state["gemini_api_key"] = g_key_input
                if g_key_input.strip():
                    st.session_state.pop("gemini_key_cleared", None)
                st.session_state.pop("cached_models", None)
            st.session_state["api_key"] = g_key_input
            active_key = g_key_input

            kg1, kg2 = st.columns(2)
            with kg1:
                if st.button("💾 Save Key", key="btn_save_gemini_key", use_container_width=True):
                    if g_key_input.strip():
                        save_api_key("Google Gemini", g_key_input.strip(), uname)
                        st.session_state["gemini_api_key"] = g_key_input.strip()
                        st.session_state.pop("gemini_key_cleared", None)
                        st.success("Gemini key saved.")
                    else:
                        st.warning("Enter a key first.")
            with kg2:
                if st.button("🗑️ Clear", key="btn_clear_gemini_key", use_container_width=True):
                    delete_saved_api_key("Google Gemini", uname)
                    st.session_state["gemini_api_key"] = ""
                    st.session_state["api_key"] = ""
                    st.session_state["gemini_key_cleared"] = True
                    st.session_state["clear_gemini_input_pending"] = True
                    st.session_state.pop("cached_models", None)
                    st.rerun()
            if get_saved_api_key("Google Gemini", uname):
                st.caption("✓ Gemini key saved")

        # Model Selection
        cached_m = st.session_state.get("cached_models")
        ws_id = os.getenv("ANTHROPIC_WORKSPACE_ID", "")

        if cached_m:
            model_options = cached_m
        else:
            if is_claude:
                model_options = get_available_models(active_key, provider="Anthropic Claude", workspace_id=ws_id) if active_key else CLAUDE_MODELS
            else:
                model_options = get_available_models(active_key, provider="Google Gemini") if active_key else GEMINI_DEFAULT_MODELS

        default_model = model_options[0] if model_options else ("claude-sonnet-4-6" if is_claude else "gemini-2.5-flash")
        current_model = st.session_state.get("selected_model")
        if not current_model or (is_claude and "gemini" in current_model) or (is_gemini and "claude" in current_model):
            current_model = default_model

        selected_model = st.selectbox(
            "AI Model",
            options=model_options,
            index=model_options.index(current_model) if current_model in model_options else 0,
            label_visibility="collapsed",
        )
        st.session_state["selected_model"] = selected_model

        # Test Connection Button
        if active_key:
            test_label = "🔌 Test Claude" if is_claude else "🔌 Test Gemini"
            if st.button(test_label, use_container_width=True, key="btn_test_conn"):
                with st.spinner("Testing connection..."):
                    ok, msg, discovered_models = test_api_connection(
                        api_key=active_key,
                        model_name=selected_model,
                        workspace_id=ws_id,
                        provider=active_provider,
                    )
                    if ok:
                        st.success(f"✅ {msg}")
                        if discovered_models:
                            st.session_state["cached_models"] = discovered_models
                            st.rerun()
                    else:
                        st.error(f"❌ {msg}")

        st.divider()

        # ── 5. Live Status ─────────────────────────────────────────────
        st.markdown(
            "<p style='font-size:0.72rem; color:#94a3b8; font-weight:700; "
            "text-transform:uppercase; letter-spacing:0.08em; margin-bottom:6px;'>📊 Live Status</p>",
            unsafe_allow_html=True,
        )

        pdfs = st.session_state.get("uploaded_pdfs", [])
        qp_file = st.session_state.get("question_paper_file")
        rubric = st.session_state.get("parsed_rubric")

        from core.database import get_database_stats
        db_stats = get_database_stats()

        _status_item("Answer Sheets", f"{len(pdfs)} loaded" if pdfs else "Pending", bool(pdfs))
        _status_item("Question Paper", "Loaded ✓" if qp_file else "Optional", bool(qp_file))
        _status_item("Rubric Scheme", "Ready ✓" if rubric else "Not parsed", bool(rubric))
        if session and session.student_results:
            _status_item("Grading Status", f"{session.total_students} completed", True)
        else:
            _status_item("Grading Status", "Not started", False)
        _status_item(f"{db_stats['backend']} DB", f"{db_stats['total_sessions']} exams saved", True)

        active_sid = st.session_state.get("session_id", "default")
        st.markdown(
            f"<div style='font-size:0.71rem; color:#94a3b8; margin-top:10px; text-align:center;'>"
            f"Active Session: <code style='color:#eb1c24; font-weight:700;'>{active_sid[:8]}</code></div>",
            unsafe_allow_html=True,
        )

        auth_mode = st.session_state.get("auth_mode")
        if auth_mode == "sso":
            user_label = st.session_state.get("authenticated_user", "Faculty")
            st.caption(f"👤 Signed in: **{user_label}**")
            if st.button("🚪 Log out", key="btn_sso_logout", use_container_width=True):
                st.logout()
        elif auth_mode == "local_accounts":
            user_label = st.session_state.get("authenticated_user", "Faculty")
            uname = st.session_state.get("authenticated_username", "")
            urole = st.session_state.get("authenticated_role", "faculty")
            st.caption(f"👤 **{user_label}** (`{urole}`)")

            with st.expander("🔑 Account & Users", expanded=False):
                from core.auth import (
                    change_own_password,
                    create_user,
                    delete_user,
                    list_users,
                    set_user_active,
                )

                st.markdown("**Change My Password**")
                curr_pw = st.text_input("Current password", type="password", key="chg_curr_pw_input")
                new_pw = st.text_input("New password (min 6 chars)", type="password", key="chg_pw_input")
                if st.button("Update Password", key="btn_upd_pw", use_container_width=True):
                    try:
                        change_own_password(uname, curr_pw, new_pw)
                        st.success("Password updated.")
                    except Exception as e:
                        st.error(str(e))

                if urole == "admin":
                    st.divider()
                    st.markdown("**Add Faculty Account**")
                    f_name = st.text_input("Full Name", key="add_u_name")
                    f_user = st.text_input("Username", key="add_u_user")
                    f_role = st.selectbox("Role", ["faculty", "admin"], key="add_u_role")
                    f_pw = st.text_input("Initial Password", type="password", key="add_u_pw")
                    if st.button("➕ Create User", key="btn_add_user", use_container_width=True):
                        try:
                            create_user(f_user, f_pw, f_name, role=f_role)
                            st.success(f"Created user `{f_user.strip().lower()}`.")
                            st.rerun()
                        except Exception as e:
                            st.error(str(e))

                    st.markdown("**Registered Users**")
                    for u in list_users():
                        status_tag = "active" if u["is_active"] else "disabled"
                        st.caption(f"• `{u['username']}` — {u['full_name']} ({u['role']}, {status_tag})")
                        if u["username"] != uname:
                            c_u1, c_u2 = st.columns(2)
                            with c_u1:
                                toggle_lbl = "Disable" if u["is_active"] else "Enable"
                                if st.button(toggle_lbl, key=f"tog_{u['username']}", use_container_width=True):
                                    set_user_active(u["username"], not bool(u["is_active"]))
                                    st.rerun()
                            with c_u2:
                                if st.button("Delete", key=f"del_{u['username']}", use_container_width=True):
                                    delete_user(u["username"])
                                    st.rerun()

            if st.button("🚪 Log out", key="btn_local_logout", use_container_width=True):
                for k in ("authenticated", "authenticated_user", "authenticated_username", "authenticated_role", "auth_mode"):
                    st.session_state.pop(k, None)
                st.rerun()
        elif auth_mode == "password" and st.session_state.get("authenticated"):
            if st.button("🚪 Log out", key="btn_pwd_logout", use_container_width=True):
                st.session_state["authenticated"] = False
                st.rerun()

        st.markdown("<div style='height: 12px;'></div>", unsafe_allow_html=True)


def _status_item(label: str, value: str, is_ok: bool):
    """Renders a single sleek status indicator line."""
    dot_color = "#eb1c24" if is_ok else "#cbd5e1"
    val_color = "#0f172a" if is_ok else "#94a3b8"
    st.markdown(
        f"""
        <div style='display:flex; justify-content:space-between; align-items:center; 
                    padding:5px 0; font-size:0.80rem; border-bottom:1px solid #f1f5f9;'>
            <span style='display:flex; align-items:center; gap:7px; color:#334155;'>
                <span style='width:7px; height:7px; border-radius:50%; background:{dot_color}; 
                             box-shadow: 0 0 6px {dot_color if is_ok else "transparent"}; display:inline-block;'></span>
                {label}
            </span>
            <span style='color:{val_color}; font-weight:600;'>{value}</span>
        </div>
        """,
        unsafe_allow_html=True,
    )
