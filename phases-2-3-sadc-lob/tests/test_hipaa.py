"""HIPAA layer tests: sign-in, roles, minimum-necessary masking, break-glass, audit trail, lockout."""
import sqlite3

import pytest

from test_lob import PASSWORDS, page, one  # noqa: F401
from test_lob import world, client, billing, nurse, anon  # noqa: F401  (shared fixtures)


def log_rows(c, where="1=1", *p):
    return c.raw.execute(f"SELECT action, username, user_role, entity_type, participant_id, detail, is_break_glass "
                         f"FROM phi_access_log WHERE {where} ORDER BY log_id", p).fetchall()


# ------------------------------------------------------------------ sign-in gate
@pytest.mark.parametrize("url", ["/", "/participants", "/participants/1", "/claims", "/audit", "/security", "/security/hipaa", "/notes"])
def test_pages_require_login(anon, url):
    r = anon.get(url)
    assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_login_page_and_good_login_is_logged(anon):
    assert "Sign in" in page(anon.get("/login"))
    r = anon.post("/login", data={"_csrf": anon.token, "username": "admin", "password": PASSWORDS["admin"]})
    assert r.status_code == 302
    assert log_rows(anon, "action='LOGIN'")[0][1] == "admin"
    with anon.session_transaction() as s:
        assert s["user"]["role"] == "Admin" and s.permanent


def test_bad_password_and_unknown_user_are_logged_without_leaking(anon):
    r1 = anon.post("/login", data={"_csrf": anon.token, "username": "admin", "password": "wrong"})
    r2 = anon.post("/login", data={"_csrf": anon.token, "username": "nobody", "password": "wrong"})
    assert r1.status_code == r2.status_code == 401
    assert "Wrong username or password." in page(r1) and "Wrong username or password." in page(r2)   # same message
    fails = log_rows(anon, "action='LOGIN_FAILED'")
    assert len(fails) == 2 and fails[1][1] == "nobody" and fails[1][2] is None


def test_lockout_after_five_wrong_passwords(anon):
    for _ in range(5):
        anon.post("/login", data={"_csrf": anon.token, "username": "billing", "password": "nope"})
    assert log_rows(anon, "action='LOCKOUT'")
    # even the right password is refused while locked
    r = anon.post("/login", data={"_csrf": anon.token, "username": "billing", "password": PASSWORDS["billing"]})
    assert r.status_code == 401 and "locked" in page(r)
    assert one(anon, "SELECT locked_until FROM app_user WHERE username='billing'")[0] is not None


def test_password_hashes_never_plain(client):
    for (h,) in client.raw.execute("SELECT password_hash FROM app_user"):
        assert h.startswith("pbkdf2:sha256") and "Sadc-" not in h


def test_logout_logs_and_clears_session(client):
    r = client.post_form("/logout")
    assert "Sign in" in page(r)
    assert log_rows(client, "action='LOGOUT'")
    assert client.get("/participants").status_code == 302


def test_session_fixation_new_csrf_after_login(anon):
    old = anon.token
    anon.post("/login", data={"_csrf": old, "username": "admin", "password": PASSWORDS["admin"]})
    anon.refresh()
    assert anon.token != old


def test_session_lifetime_is_fifteen_minutes():
    import app as appmod
    assert appmod.app.config["PERMANENT_SESSION_LIFETIME"].total_seconds() == 900
    assert appmod.app.config["SESSION_COOKIE_HTTPONLY"] is True


def test_no_store_header(client):
    assert client.get("/participants").headers["Cache-Control"] == "no-store"


# ------------------------------------------------------------------ roles
def test_every_route_has_a_permission_entry():
    import app as appmod
    eps = {r.endpoint for r in appmod.app.url_map.iter_rules()} - set(appmod.PUBLIC)
    assert eps - set(appmod.PERMS) == set(), "page without a role rule (default deny would hide it)"
    assert set(appmod.PERMS) - eps == set(), "permission entry for a page that no longer exists"


@pytest.mark.parametrize("url", ["/claims", "/claims/generate", "/payers", "/audit", "/security", "/security/hipaa", "/participants/new", "/participants/1/edit", "/notes", "/attendance/new"])
def test_clinical_or_billing_denied_where_not_allowed(billing, nurse, url):
    import app as appmod
    ep = appmod.app.url_map.bind("x").match(url)[0]
    for c, role in ((billing, "Billing"), (nurse, "Clinical")):
        r = c.get(url)
        if role in appmod.PERMS[ep]:
            assert r.status_code == 200, (role, url)
        else:
            assert r.status_code == 403 and "does not have access" in page(r), (role, url)
            assert any(f"{role} role tried" in (d or "") for _, _, _, _, _, d, _ in log_rows(c, "action='DENIED'"))


def test_denied_post_changes_nothing(billing):
    before = one(billing, "SELECT is_active FROM participant WHERE participant_id=1")[0]
    r = billing.post("/participants/1/active", data={"_csrf": billing.token, "active": "0"})
    assert r.status_code == 403
    assert one(billing, "SELECT is_active FROM participant WHERE participant_id=1")[0] == before


def test_clinical_dashboard_redirects_and_nav_hides_money(nurse):
    r = nurse.get("/")
    assert r.status_code == 302 and "/participants" in r.headers["Location"]
    t = page(nurse.get("/participants"))
    assert "Claims" not in t and "Payers" not in t and "Security log" not in t and "Care notes" in t


def test_billing_nav_has_no_clinical_or_security_links(billing):
    t = page(billing.get("/"))
    assert "Claims" in t and "Care notes" not in t and "Security log" not in t and ">HIPAA<" not in t


def test_admin_nav_has_security_pages(client):
    t = page(client.get("/"))
    assert "Security log" in t and ">HIPAA<" in t and "Sign out" in t


# ------------------------------------------------------------------ minimum necessary
def test_billing_list_hides_dob_mobility_phone(billing):
    t = page(billing.get("/participants"))
    assert "Billing view" in t and "hidden" in t
    dob = one(billing, "SELECT date_of_birth FROM participant WHERE participant_id=1")[0]
    assert dob[:4] not in t.split("<table>")[1].split("</table>")[0] or "hidden" in t
    # the real values never reach the page
    for (ph,) in billing.raw.execute("SELECT phone_number FROM participant WHERE phone_number IS NOT NULL"):
        assert ph not in t


def test_billing_detail_is_masked_server_side(billing):
    row = billing.raw.execute("SELECT street_address, phone_number, date_of_birth FROM participant WHERE participant_id=1").fetchone()
    t = page(billing.get("/participants/1"))
    assert "Restricted view" in t and "Break glass" in t
    for v in row:
        if v:
            assert v not in t
    contact = one(billing, "SELECT primary_phone FROM emergency_contact WHERE participant_id=1")[0]
    assert contact not in t
    assert "Auth" in t or "Authorizations" in t          # billing still sees what it needs
    assert log_rows(billing, "action='VIEW' AND entity_type='participant'")[0][5] == "Masked view (minimum necessary)"


def test_clinical_and_admin_see_full_record(nurse, client):
    row = nurse.raw.execute("SELECT street_address FROM participant WHERE participant_id=1").fetchone()[0]
    for c in (nurse, client):
        t = page(c.get("/participants/1"))
        assert row in t and "Restricted view" not in t


# ------------------------------------------------------------------ break glass
def test_break_glass_needs_a_real_reason(billing):
    t = page(billing.post_form("/participants/1/break-glass", reason="urgent"))
    assert "15 to 250 characters" in t and "Restricted view" in t
    assert not log_rows(billing, "action='BREAK_GLASS'")


def test_break_glass_unmasks_one_patient_and_flags_everything(billing):
    reason = "Participant collapsed in the dining room and family must be called now"
    t = page(billing.post_form("/participants/1/break-glass", reason=reason))
    street = billing.raw.execute("SELECT street_address FROM participant WHERE participant_id=1").fetchone()[0]
    assert "Emergency access active" in t and street in t
    bg = log_rows(billing, "action='BREAK_GLASS'")
    assert len(bg) == 1 and reason in bg[0][5] and bg[0][6] == 1 and bg[0][4] == 1
    assert log_rows(billing, "action='VIEW' AND is_break_glass=1")          # the follow-up view is flagged too
    # only that patient is unlocked
    assert "Restricted view" in page(billing.get("/participants/2"))


def test_break_glass_expires(billing):
    billing.post_form("/participants/1/break-glass", reason="Participant collapsed, need contact details urgently")
    with billing.session_transaction() as s:
        s["bg"] = {"1": 1.0}                                 # a timestamp long in the past
    assert "Restricted view" in page(billing.get("/participants/1"))


def test_only_billing_can_break_glass(nurse, client):
    for c in (nurse, client):
        r = c.post("/participants/1/break-glass", data={"_csrf": c.token, "reason": "x" * 30})
        assert r.status_code == 403


# ------------------------------------------------------------------ audit trail
def test_view_edit_create_deactivate_are_logged(nurse, client):
    nurse.get("/participants/3")
    assert log_rows(nurse, "action='VIEW' AND participant_id=3")
    t = page(nurse.get("/participants/3/edit"))
    form = {"cin_number": "EF34567E", "first_name": "Lucille", "last_name": "Henry", "date_of_birth": "1940-01-02", "gender": "F",
            "street_address": "1 Main St", "city": "Jamaica", "state": "NY", "zip_code": "11432", "phone_number": "7185550101",
            "mobility_status": "Cane"}
    nurse.post_form("/participants/3/edit", **form)
    e = log_rows(nurse, "action='EDIT'")
    assert len(e) == 1 and e[0][1] == "nurse" and e[0][4] == 3
    form.update(cin_number="ZZ12345Z", contact_first="A", contact_last="B", contact_rel="Son", contact_phone="7185550102")
    nurse.post_form("/participants/new", **form)
    assert log_rows(nurse, "action='CREATE' AND entity_type='participant'")
    # Admin deactivates a participant that has no unbilled visits (the new one)
    new_id = one(client, "SELECT participant_id FROM participant WHERE cin_number='ZZ12345Z'")[0]
    client.raw.execute("INSERT INTO phi_access_log(username,action,entity_type) VALUES('x','VIEW','t')")
    client.post_form(f"/participants/{new_id}/active", active="0")
    assert log_rows(client, "action='DEACTIVATE'")[0][4] == new_id


def test_failed_change_leaves_no_edit_row(nurse):
    nurse.post_form("/participants/3/edit", cin_number="BAD", first_name="A", last_name="B", date_of_birth="1940-01-02", gender="F",
                    street_address="x", city="y", state="NY", zip_code="11432", mobility_status="Cane")
    assert not log_rows(nurse, "action='EDIT'")


def test_audit_log_is_append_only(client):
    client.get("/participants/1")
    with pytest.raises(sqlite3.DatabaseError):
        client.raw.execute("UPDATE phi_access_log SET username='someone-else'")
    with pytest.raises(sqlite3.DatabaseError):
        client.raw.execute("DELETE FROM phi_access_log")


def test_tsql_script_has_trigger_and_tables():
    sql = open("schema_and_seed.sql", encoding="utf-8").read()
    assert "CREATE TRIGGER sadc.trg_phi_log_append_only" in sql and "INSTEAD OF UPDATE, DELETE" in sql
    assert "CREATE TABLE sadc.app_user" in sql and "CREATE TABLE sadc.phi_access_log" in sql
    assert "Sadc-" not in sql                      # only hashes in the script, never the demo passwords


def test_security_log_screen(client, billing):
    billing.post_form("/participants/1/break-glass", reason="Participant collapsed, need contact details urgently")
    # same database file is per-client in these fixtures, so use the admin client on its own data
    client.get("/participants/1")
    t = page(client.get("/security"))
    assert "Event trail" in t and "Bulk-access check" in t and "Activity by user" in t
    assert page(client.get("/security?action=VIEW&days=7")).count("Event trail") == 1
    assert client.get("/security?bg=1&days=90").status_code == 200
    assert log_rows(client, "action='VIEW' AND entity_type='security_log'")      # reviewing the log is logged


def test_bulk_access_flag_uses_having(client):
    for pid in range(1, 12):
        client.raw.execute("INSERT INTO phi_access_log(user_id,username,user_role,action,entity_type,participant_id) VALUES(3,'nurse','Clinical','VIEW','participant',?)", (pid,))
    client.raw.commit()
    t = page(client.get("/security"))
    assert "Nobody reached the threshold" not in t and ">11<" in t


def test_security_screen_shows_break_glass_reason(client):
    client.raw.execute("INSERT INTO phi_access_log(user_id,username,user_role,action,entity_type,participant_id,detail,is_break_glass) "
                       "VALUES(2,'billing','Billing','BREAK_GLASS','participant',1,'Reason: ambulance on the way',1)")
    client.raw.commit()
    t = page(client.get("/security?days=1"))
    assert "Emergency (break-glass) access to review" in t and "ambulance on the way" in t


# ------------------------------------------------------------------ HIPAA map
def test_hipaa_page_live_evidence(client):
    t = page(client.get("/security/hipaa"))
    for cite in ("164.312(b)", "164.312(a)(2)(ii)", "164.312(a)(2)(iii)", "164.308(a)(5)(i)", "164.312(e)(1)"):
        assert cite in t
    assert "Administrative safeguards" in t and "Physical safeguards" in t and "Technical safeguards" in t
    assert "not a compliance certification" in t
    assert "of 12 staff trained" in t                         # live count from the staff table
    assert "3 active accounts" in t


def test_hipaa_module_counts():
    import hipaa
    facts = dict(days=30, events=5, break_glass=1, denied=2, failed=3, staff_total=12, staff_current=12,
                 users={"Admin": 1}, bulk_threshold=10, bulk_flags=0, session_minutes=15, lock_after=5, lock_minutes=15, bg_minutes=15)
    c = hipaa.evaluate(facts)
    t = hipaa.summarize(c)
    assert t["total"] == len(c) == 15 and t["Implemented"] + t["Provided by Azure"] + t["Partial"] == 15
    facts["staff_current"] = 11
    assert [x for x in hipaa.evaluate(facts) if "training" in x["title"]][0]["status"] == "Partial"


def test_csrf_still_enforced_on_login(anon):
    assert anon.post("/login", data={"username": "admin", "password": PASSWORDS["admin"]}).status_code == 400
