"""
Admin & Faculty Profile Page.

- Displays signed-in user's profile card, edit name/email, and password update.
- For administrators (`role == 'admin'`): provides faculty user management
  (create, promote/demote, disable/enable, reset password, delete), database overview,
  and a cross-exam review audit trail.
"""
import streamlit as st

from core.auth import (
    change_own_password,
    create_user,
    delete_user,
    get_registration_settings,
    get_user,
    list_users,
    save_registration_settings,
    set_user_active,
    set_user_role,
    update_user_password,
    update_user_profile,
)
from core.database import (
    get_database_stats,
    get_member_activity_summary,
    get_recent_review_logs,
    list_user_activity,
)


def render_admin_page():
    """Renders the Admin / User Profile and account management page."""
    auth_mode = st.session_state.get("auth_mode", "local_accounts")
    uname = st.session_state.get("authenticated_username", "")
    urole = st.session_state.get("authenticated_role", "faculty")
    display_name = st.session_state.get("authenticated_user", "Faculty")

    is_admin = urole == "admin"
    st.title("👑 Admin Profile & Account Management" if is_admin else "👤 My Profile")

    profile = get_user(uname) if (auth_mode == "local_accounts" and uname) else None
    full_name = profile["full_name"] if profile else display_name
    email = (profile.get("email") or "") if profile else ""
    created_at = (profile.get("created_at") or "")[:10] if profile else "—"
    last_login = (profile.get("last_login_at") or "")[:19].replace("T", " ") if (profile and profile.get("last_login_at")) else "Current session"

    role_badge = "ADMIN" if is_admin else "FACULTY"
    role_color = "#eb1c24" if is_admin else "#0f172a"

    st.markdown(
        f"""
        <div style="background:#ffffff; border:1px solid #e2e8f0; border-left:5px solid {role_color};
                    border-radius:10px; padding:18px 22px; margin-bottom:18px;">
            <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px;">
                <div>
                    <div style="font-size:1.35rem; font-weight:800; color:#0f172a;">{full_name}</div>
                    <div style="font-size:0.86rem; color:#64748b; margin-top:2px;">
                        Username: <code>{uname or auth_mode}</code>
                        {f" &bull; {email}" if email else ""}
                    </div>
                </div>
                <span style="background:{role_color}; color:#ffffff; font-weight:700; font-size:0.75rem;
                             padding:4px 12px; border-radius:999px; letter-spacing:0.06em;">
                    {role_badge}
                </span>
            </div>
            <div style="font-size:0.78rem; color:#94a3b8; margin-top:10px;">
                Account Created: <b>{created_at}</b> &bull; Last Login (UTC): <b>{last_login}</b>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    if auth_mode == "local_accounts" and profile:
        col_prof, col_pw = st.columns(2)
        with col_prof:
            with st.form("edit_profile_form"):
                st.subheader("✏️ Edit Profile")
                new_name = st.text_input("Full Name", value=full_name)
                new_email = st.text_input("Email", value=email)
                if st.form_submit_button("Save Profile", type="primary", use_container_width=True):
                    try:
                        update_user_profile(uname, new_name, new_email)
                        st.session_state["authenticated_user"] = new_name.strip()
                        st.success("✅ Profile updated.")
                        st.rerun()
                    except Exception as e:
                        st.error(str(e))

        with col_pw:
            with st.form("change_pw_form"):
                st.subheader("🔒 Change Password")
                curr_pw = st.text_input("Current Password", type="password")
                p1 = st.text_input("New Password (min 6 chars)", type="password")
                p2 = st.text_input("Confirm New Password", type="password")
                if st.form_submit_button("Update Password", use_container_width=True):
                    if p1 != p2:
                        st.error("Passwords do not match.")
                    else:
                        try:
                            change_own_password(uname, curr_pw, p1)
                            st.success("✅ Password updated.")
                        except Exception as e:
                            st.error(str(e))
    else:
        st.info(f"Signed in via `{auth_mode}` mode. Profile editing is managed by your identity provider.")

    if not is_admin:
        my_logs = list_user_activity(username=uname, limit=40)
        st.divider()
        st.subheader("📜 My Recent Activity")
        if not my_logs:
            st.info("No activity recorded yet.")
        else:
            st.dataframe(
                [
                    {
                        "Time (UTC)": (r["created_at"] or "")[:19].replace("T", " "),
                        "Action": r["action"],
                        "Target": r["target"] or "—",
                        "Session": r["session_id"] or "—",
                        "Status": r["status"],
                    }
                    for r in my_logs
                ],
                hide_index=True,
                use_container_width=True,
            )
        return

    st.divider()
    st.subheader("🏛️ System & Database Overview")
    stats = get_database_stats()
    users = list_users()
    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Database", stats["backend"])
    m2.metric("Saved Exams", stats["total_sessions"])
    m3.metric("Graded Sheets", stats["total_evaluations"])
    m4.metric("Stored Files", stats["total_files"])
    m5.metric("Registered Users", len(users))

    st.divider()
    tab_users, tab_add, tab_activity, tab_audit = st.tabs(
        ["👥 Manage Faculty Accounts", "➕ Create Account", "📊 Member Activity Logs", "📜 Review Audit Trail"]
    )

    with tab_users:
        if not users:
            st.info("No registered users found.")
        else:
            st.dataframe(
                [
                    {
                        "Username": u["username"],
                        "Full Name": u["full_name"],
                        "Email": u["email"] or "",
                        "Role": u["role"],
                        "Status": "Active" if u["is_active"] else "Disabled",
                        "Created": (u["created_at"] or "")[:10],
                        "Last Login": (u["last_login_at"] or "")[:19].replace("T", " "),
                    }
                    for u in users
                ],
                hide_index=True,
                use_container_width=True,
            )

            other_users = [u for u in users if u["username"] != uname]
            if other_users:
                st.markdown("##### Manage Selected Account")
                target_u = st.selectbox(
                    "Select user",
                    options=[u["username"] for u in other_users],
                    format_func=lambda un: next(f"{x['username']} — {x['full_name']} ({x['role']})" for x in other_users if x["username"] == un),
                    key="admin_manage_user_sel",
                )
                sel_obj = next(x for x in other_users if x["username"] == target_u)
                a1, a2, a3 = st.columns(3)
                with a1:
                    new_role = "faculty" if sel_obj["role"] == "admin" else "admin"
                    if st.button(f"Switch Role → {new_role}", key="btn_adm_role", use_container_width=True):
                        set_user_role(target_u, new_role)
                        st.success(f"Updated `{target_u}` role to `{new_role}`.")
                        st.rerun()
                with a2:
                    lbl = "Disable Account" if sel_obj["is_active"] else "Enable Account"
                    if st.button(lbl, key="btn_adm_toggle", use_container_width=True):
                        set_user_active(target_u, not bool(sel_obj["is_active"]))
                        st.rerun()
                with a3:
                    if st.button("🗑️ Delete Account", key="btn_adm_delete", use_container_width=True):
                        delete_user(target_u)
                        st.warning(f"Deleted `{target_u}`.")
                        st.rerun()

                with st.form("admin_reset_pw_form"):
                    rp = st.text_input(f"Reset password for `{target_u}` (min 6 chars)", type="password")
                    if st.form_submit_button("Reset User Password"):
                        try:
                            update_user_password(target_u, rp)
                            st.success(f"Password reset for `{target_u}`.")
                        except Exception as e:
                            st.error(str(e))

    with tab_add:
        reg_cfg = get_registration_settings(include_secret=False)
        with st.form("admin_reg_policy_form"):
            st.markdown("##### 🌐 Universal Self-Registration Settings")
            allow_signup = st.checkbox(
                "Allow any user to create login credentials from the Sign In screen",
                value=reg_cfg["allow_self_signup"],
            )
            inv_code = st.text_input(
                "Optional Invite Code (leave blank to allow open signup)",
                placeholder="Required only if set",
            )
            col_rp1, col_rp2 = st.columns(2)
            with col_rp1:
                if st.form_submit_button("💾 Save Registration Policy", use_container_width=True):
                    save_registration_settings(
                        allow_self_signup=allow_signup,
                        invite_code=inv_code.strip() or None,
                    )
                    st.success("Registration policy updated.")
                    st.rerun()
            with col_rp2:
                if st.form_submit_button("🗑️ Clear Invite Code", use_container_width=True):
                    save_registration_settings(clear_invite_code=True)
                    st.success("Invite code cleared.")
                    st.rerun()

        st.divider()
        with st.form("admin_create_user_form"):
            c_name = st.text_input("Full Name", placeholder="e.g. Prof. Sharma")
            c_email = st.text_input("Email (optional)", placeholder="sharma@upgrad.com")
            c_user = st.text_input("Username", placeholder="e.g. prof_sharma")
            c_role = st.selectbox("Role", ["faculty", "admin"])
            c_pw = st.text_input("Initial Password (min 6 chars)", type="password")
            if st.form_submit_button("➕ Create Account", type="primary", use_container_width=True):
                try:
                    create_user(c_user, c_pw, c_name, email=c_email, role=c_role)
                    st.success(f"✅ Created `{c_user.strip().lower()}` ({c_role}).")
                    st.rerun()
                except Exception as e:
                    st.error(str(e))

    with tab_activity:
        import io as _io
        import csv as _csv

        summary = get_member_activity_summary()
        if summary:
            st.markdown("##### 👥 Member Activity Summary")
            st.dataframe(
                [
                    {
                        "Member": s["username"],
                        "Full Name": s["full_name"] or "",
                        "Role": s["user_role"] or "",
                        "Total Actions": s["total_actions"],
                        "Last Action": f"{s['last_action']} {s.get('last_target') or ''}".strip(),
                        "Last Active (UTC)": (s["last_active_at"] or "")[:19].replace("T", " "),
                    }
                    for s in summary
                ],
                hide_index=True,
                use_container_width=True,
            )

        f1, f2, f3 = st.columns(3)
        member_opts = ["All"] + sorted({u["username"] for u in users} | {s["username"] for s in summary})
        sel_member = f1.selectbox("Filter Member", member_opts, key="act_log_mem_sel")
        sel_cat = f2.selectbox(
            "Filter Category",
            ["All", "auth.", "file.", "rubric.", "grading.", "review.", "export.", "accuracy.", "training.", "admin."],
            key="act_log_cat_sel",
        )
        search_q = f3.text_input("Search Target / Details", key="act_log_search")

        act_rows = list_user_activity(
            username=None if sel_member == "All" else sel_member,
            action=None if sel_cat == "All" else sel_cat,
            search=search_q or None,
            limit=250,
        )
        if not act_rows:
            st.info("No activity recorded matching those filters.")
        else:
            st.dataframe(
                [
                    {
                        "Time (UTC)": (r["created_at"] or "")[:19].replace("T", " "),
                        "Member": r["username"],
                        "Name": r["full_name"] or "",
                        "Action": r["action"],
                        "Target": r["target"] or "—",
                        "Session": r["session_id"] or "—",
                        "Status": r["status"],
                    }
                    for r in act_rows
                ],
                hide_index=True,
                use_container_width=True,
            )
            cbuf = _io.StringIO()
            cw = _csv.writer(cbuf)
            cw.writerow(["ID", "Timestamp (UTC)", "Username", "Full Name", "Role", "Action", "Target", "Session ID", "Status", "Details"])
            for r in act_rows:
                cw.writerow([r["id"], r["created_at"], r["username"], r["full_name"], r["user_role"], r["action"], r["target"], r["session_id"], r["status"], r["details"]])
            st.download_button(
                "⬇️ Download Member Activity Log (CSV)",
                data=cbuf.getvalue().encode("utf-8"),
                file_name="member_activity_log.csv",
                mime="text/csv",
            )

    with tab_audit:
        logs = get_recent_review_logs(limit=100)
        if not logs:
            st.info("No manual review actions logged yet.")
        else:
            st.dataframe(
                [
                    {
                        "When (UTC)": (r["created_at"] or "")[:19].replace("T", " "),
                        "Session": r["session_id"],
                        "Student": r["student_name_or_id"],
                        "Q": r["question_number"],
                        "AI Marks": r["ai_marks"],
                        "Old": r["old_marks"],
                        "New": r["new_marks"],
                        "Reviewer": r["reviewed_by"],
                        "Action": r["action"],
                        "Note": r["note"],
                    }
                    for r in logs
                ],
                hide_index=True,
                use_container_width=True,
            )
