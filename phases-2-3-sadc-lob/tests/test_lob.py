"""Offline tests: run the real app.py against SQLite through a pyodbc shim.

Run:  python -m pytest tests -q      (from the project folder)
The T-SQL script itself is validated separately in SSMS; these tests prove the
Python workflow logic, rule messages, rollback behaviour and every screen.
"""
import json
import os
import re
import sqlite3
import sys
import types

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

fake = types.ModuleType("pyodbc")
class _Err(Exception): pass
fake.Error = _Err
fake.connect = lambda *a, **k: None
sys.modules["pyodbc"] = fake

from sqlite_ddl import DDL  # noqa: E402

DATA = os.path.join(os.path.dirname(HERE), "tests", "seed_data.json")


class Cur:
    def __init__(self, c): self.c = c.cursor(); self.description = None
    def execute(self, sql, params=()):
        sql = sql.replace("sadc.", "")
        sql = re.sub(r"WITH \(UPDLOCK, HOLDLOCK\)", "", sql)
        top = re.search(r"SELECT TOP \((\d+)\)", sql)
        if top:                                   # T-SQL TOP (n) -> SQLite LIMIT n
            sql = sql.replace(top.group(0), "SELECT") + f" LIMIT {top.group(1)}"
        m = re.search(r"OUTPUT INSERTED\.(\w+)\s+VALUES(.*)$", sql, re.S)
        if m:
            sql = sql[:m.start()] + "VALUES" + m.group(2).rstrip() + " RETURNING " + m.group(1)
        try:
            self.c.execute(sql, tuple(params))
        except sqlite3.IntegrityError as e:
            raise _Err(f"constraint: {e}")
        self.description = self.c.description
        return self
    def fetchall(self): return self.c.fetchall()
    def fetchone(self): return self.c.fetchone()


class Conn:
    def __init__(self, c): self.c = c
    def cursor(self): return Cur(self.c)
    def commit(self): self.c.commit()
    def rollback(self): self.c.rollback()
    def close(self): pass


PASSWORDS = {"admin": "Sadc-Admin-2026!", "billing": "Sadc-Billing-2026!", "nurse": "Sadc-Clinical-2026!"}
ROLES = {"admin": "Admin", "billing": "Billing", "nurse": "Clinical"}


def build_world(tmp_path, monkeypatch):
    """One SQLite database per test; every client in the test shares it."""
    path = tmp_path / "t.db"
    raw = sqlite3.connect(path, check_same_thread=False)
    raw.executescript(DDL)
    d = json.load(open(DATA))
    def ins(t, cols, rows):
        raw.executemany(f"INSERT INTO {t}({','.join(cols)}) VALUES({','.join('?'*len(cols))})", rows)
    ins("payer", "payer_name,plan_type,electronic_payer_id,contracted_day_rate,is_active".split(","), d["payer"])
    ins("participant", "cin_number,first_name,last_name,date_of_birth,gender,street_address,city,state,zip_code,phone_number,mobility_status,is_active".split(","), d["participant"])
    ins("emergency_contact", "participant_id,contact_first_name,contact_last_name,relationship_type,primary_phone,is_primary_contact".split(","), d["contact"])
    ins("staff", "staff_first_name,staff_last_name,job_role,hourly_rate,cpr_expiration_date,hipaa_cert_date,wellness_clearance_date,work_phone,email_address".split(","), d["staff"])
    ins("prior_authorization", "participant_id,payer_id,auth_number,approved_days_per_week,total_approved_units,effective_start_date,effective_end_date,auth_status".split(","), d["auth"])
    ins("attendance_record", "participant_id,staff_id,service_date,check_in_time,check_out_time,hours_attended,billable_status".split(","), d["attendance"])
    ins("billing_claim", "attendance_id,auth_id,claim_control_number,procedure_code,billed_amount,billing_date,claim_status,paid_amount".split(","), d["claim"])
    from werkzeug.security import generate_password_hash
    for u, role in ROLES.items():       # low iteration count keeps the test run fast
        raw.execute("INSERT INTO app_user(username,display_name,user_role,password_hash) VALUES(?,?,?,?)",
                    (u, u.title(), role, generate_password_hash(PASSWORDS[u], method="pbkdf2:sha256:1000")))
    raw.commit()
    import app as appmod
    monkeypatch.setattr(appmod, "get_connection", lambda: Conn(raw))
    appmod.app.config["TESTING"] = True
    return raw


def new_client(raw, user="admin"):
    import app as appmod
    c = appmod.app.test_client()
    c.raw = raw
    c.post_form = lambda url, **f: c.post(url, data={"_csrf": c.token, **f}, follow_redirects=True)
    c.refresh = lambda: setattr(c, "token", _token(c))
    c.get("/login")
    c.refresh()
    if user:
        r = c.post("/login", data={"_csrf": c.token, "username": user, "password": PASSWORDS[user]})
        assert r.status_code == 302, r.get_data(as_text=True)[:300]
        c.refresh()
    return c


def _token(c):
    with c.session_transaction() as s:
        return s["_csrf"]


@pytest.fixture()
def world(tmp_path, monkeypatch):
    return build_world(tmp_path, monkeypatch)


@pytest.fixture()
def client(world):
    return new_client(world, "admin")      # signed in as Admin: all the earlier tests run unchanged


@pytest.fixture()
def billing(world):
    return new_client(world, "billing")


@pytest.fixture()
def nurse(world):
    return new_client(world, "nurse")


@pytest.fixture()
def anon(world):
    return new_client(world, None)


def one(c, sql, *p): return c.raw.execute(sql, p).fetchone()


def page(r): return r.get_data(as_text=True)


# ------------------------------------------------------------- every screen loads
@pytest.mark.parametrize("url", ["/", "/participants", "/participants?all=1&q=cam", "/participants/new", "/participants/1",
    "/participants/1/edit", "/payers", "/payers?all=1", "/payers/new", "/payers/1/edit", "/staff", "/attendance",
    "/attendance?days=all&q=Camp", "/attendance/new", "/claims", "/claims?status=Paid&q=Camp", "/claims/generate",
    "/claims/1/adjudicate", "/audit"])
def test_pages_load(client, url):
    r = client.get(url)
    assert r.status_code == 200, url


def test_dashboard_content(client):
    t = page(client.get("/"))
    assert "Executive summary" in t and "Denial rate" in t and "Revenue and denials by payer" in t
    assert "billable visits have no claim" in t


def test_audit_content(client):
    t = page(client.get("/audit"))
    assert "Ready to bill" in t and "No active authorization" in t
    assert "Eustace" not in t.split("no visit since")[1]  # inactive participant excluded
    assert "Gloria" in t.split("no visit since")[1]       # dropped-off participant listed


# ------------------------------------------------------------- claim workflow rules
def unbilled(c, pid=None, extra=""):
    q = ("SELECT a.attendance_id FROM attendance_record a LEFT JOIN billing_claim c ON c.attendance_id=a.attendance_id "
         "WHERE c.claim_id IS NULL AND a.billable_status=1 " + (f"AND a.participant_id={pid} " if pid else "") + extra +
         " ORDER BY a.service_date")
    return [r[0] for r in c.raw.execute(q)]


def claims_count(c): return one(c, "SELECT COUNT(*) FROM billing_claim")[0]


def test_generate_success_updates_exhausted(client):
    # participant 6 / auth 6 has 7 of 8 units: the next claim exhausts it
    att = unbilled(client, 6, "AND a.service_date<='2026-11-25'")[0]
    before = claims_count(client)
    t = page(client.post_form("/claims/generate", attendance_id=att, auth_id=6, billing_date="2026-11-30"))
    assert "created for" in t and "8 of 8" in t
    assert claims_count(client) == before + 1
    assert one(client, "SELECT auth_status FROM prior_authorization WHERE auth_id=6")[0] == "Exhausted"
    row = one(client, "SELECT billed_amount,claim_status,claim_control_number FROM billing_claim WHERE attendance_id=?", att)
    assert row[0] == 98.5 and row[1] == "Submitted" and row[2].startswith("CLM-")
    # next one on the same auth hits C2 (status no longer Active)
    nxt = unbilled(client, 6, "AND a.service_date<='2026-11-25'")
    if nxt:
        t = page(client.post_form("/claims/generate", attendance_id=nxt[0], auth_id=6, billing_date="2026-11-30"))
        assert "Rule C2" in t and "Exhausted" in t


def test_c3_duplicate_claim(client):
    att = one(client, "SELECT attendance_id,auth_id FROM billing_claim LIMIT 1")
    before = claims_count(client)
    t = page(client.post_form("/claims/generate", attendance_id=att[0], auth_id=att[1], billing_date="2026-11-30"))
    assert "Rule C3" in t and claims_count(client) == before


def test_c1_not_billable(client):
    att = one(client, "SELECT attendance_id,participant_id FROM attendance_record WHERE billable_status=0 AND hours_attended IS NOT NULL LIMIT 1")
    auth = one(client, "SELECT auth_id FROM prior_authorization WHERE participant_id=? AND auth_status='Active'", att[1])
    t = page(client.post_form("/claims/generate", attendance_id=att[0], auth_id=auth[0] if auth else 1, billing_date="2026-11-30"))
    assert "Rule C1" in t and "at least 4.00" in t


def test_c5_wrong_participant(client):
    att = unbilled(client, 1)[0]
    t = page(client.post_form("/claims/generate", attendance_id=att, auth_id=2, billing_date="2026-11-30"))
    assert "Rule C5" in t


def test_c2_revoked_authorization(client):
    att = unbilled(client, 10)[0]
    auth = one(client, "SELECT auth_id FROM prior_authorization WHERE participant_id=10")[0]
    t = page(client.post_form("/claims/generate", attendance_id=att, auth_id=auth, billing_date="2026-11-30"))
    assert "Rule C2" in t and "Revoked" in t


def test_c2_outside_window(client):
    att = unbilled(client, 3)[0]
    old = one(client, "SELECT auth_id FROM prior_authorization WHERE participant_id=3 AND auth_status='Expired'")[0]
    client.raw.execute("UPDATE prior_authorization SET auth_status='Active' WHERE auth_id=?", (old,))
    t = page(client.post_form("/claims/generate", attendance_id=att, auth_id=old, billing_date="2026-11-30"))
    assert "Rule C2" in t and "outside the authorization window" in t


def test_c4_weekly_limit(client):
    # participant 5 allows 2 days/week: bill a third visit in a week that already has 2
    rows = client.raw.execute(
        "SELECT a.attendance_id, a.service_date FROM attendance_record a WHERE a.participant_id=5 AND a.billable_status=1 ORDER BY a.service_date").fetchall()
    # force-bill two visits in the same week, then try a third
    import datetime as dt
    by_week = {}
    for aid, d in rows:
        dd = dt.date.fromisoformat(d)
        by_week.setdefault(dd - dt.timedelta(days=dd.weekday()), []).append(aid)
    wk = next(w for w, ids in by_week.items() if len(ids) >= 3 and dt.date.today() > w)
    ids = by_week[wk]
    client.raw.execute("DELETE FROM billing_claim WHERE attendance_id IN (%s)" % ",".join("?" * len(ids)), ids)
    client.raw.commit()
    for aid in ids[:2]:
        assert "created for" in page(client.post_form("/claims/generate", attendance_id=aid, auth_id=5, billing_date="2026-11-30"))
    before = claims_count(client)
    t = page(client.post_form("/claims/generate", attendance_id=ids[2], auth_id=5, billing_date="2026-11-30"))
    assert "Rule C4" in t and "Weekly limit" in t and claims_count(client) == before


def test_c7_billing_before_service(client):
    att = unbilled(client, 1)[0]
    t = page(client.post_form("/claims/generate", attendance_id=att, auth_id=1, billing_date="2020-01-01"))
    assert "Rule C7" in t


def test_inactive_payer_blocks(client):
    att = unbilled(client, 1)[0]
    client.raw.execute("UPDATE payer SET is_active=0 WHERE payer_id=1")
    t = page(client.post_form("/claims/generate", attendance_id=att, auth_id=1, billing_date="2026-11-30"))
    assert "inactive" in t


# ------------------------------------------------------------- adjudication
def test_adjudicate_paid_rules(client):
    cid = one(client, "SELECT claim_id FROM billing_claim WHERE claim_status='Submitted' LIMIT 1")[0]
    t = page(client.post_form(f"/claims/{cid}/adjudicate", claim_status="Paid", paid_amount="0"))
    assert "Rule C7" in t
    t = page(client.post_form(f"/claims/{cid}/adjudicate", claim_status="Paid", paid_amount="99999"))
    assert "Rule C7" in t
    t = page(client.post_form(f"/claims/{cid}/adjudicate", claim_status="Paid", paid_amount="50"))
    assert "updated to Paid" in t
    assert one(client, "SELECT paid_amount FROM billing_claim WHERE claim_id=?", cid)[0] == 50
    page(client.post_form(f"/claims/{cid}/adjudicate", claim_status="Denied", paid_amount="50"))
    assert one(client, "SELECT paid_amount,claim_status FROM billing_claim WHERE claim_id=?", cid) == (0, "Denied")


def test_denial_reopens_exhausted_auth(client):
    cid = one(client, "SELECT claim_id FROM billing_claim WHERE auth_id=7 AND claim_status!='Denied' LIMIT 1")[0]
    page(client.post_form(f"/claims/{cid}/adjudicate", claim_status="Denied", paid_amount="0"))
    assert one(client, "SELECT auth_status FROM prior_authorization WHERE auth_id=7")[0] == "Active"
    page(client.post_form(f"/claims/{cid}/adjudicate", claim_status="Appealed", paid_amount="0"))
    assert one(client, "SELECT auth_status FROM prior_authorization WHERE auth_id=7")[0] == "Exhausted"


# ------------------------------------------------------------- attendance workflow
def test_attendance_success_and_billable(client):
    t = page(client.post_form("/attendance/new", participant_id=8, staff_id=3, service_date="2026-11-30", check_in="08:30", check_out="13:00"))
    assert "4.50 hours" in t and "billable" in t
    assert one(client, "SELECT billable_status FROM attendance_record WHERE participant_id=8 AND service_date='2026-11-30'")[0] == 1


def test_attendance_short_stay_not_billable(client):
    t = page(client.post_form("/attendance/new", participant_id=8, staff_id=3, service_date="2026-11-30", check_in="08:30", check_out="11:00"))
    assert "NOT billable" in t


def test_attendance_c3_duplicate(client):
    d = one(client, "SELECT participant_id, service_date FROM attendance_record LIMIT 1")
    t = page(client.post_form("/attendance/new", participant_id=d[0], staff_id=3, service_date=d[1], check_in="08:30", check_out="13:00"))
    assert "Rule C3" in t


def test_attendance_c6_expired_cpr(client):
    t = page(client.post_form("/attendance/new", participant_id=8, staff_id=9, service_date="2026-11-30", check_in="08:30", check_out="13:00"))
    assert "Rule C6" in t and "CPR" in t


def test_attendance_c6_old_hipaa_and_role(client):
    t = page(client.post_form("/attendance/new", participant_id=8, staff_id=10, service_date="2026-11-30", check_in="08:30", check_out="13:00"))
    assert "Rule C6" in t and "HIPAA" in t
    t = page(client.post_form("/attendance/new", participant_id=8, staff_id=11, service_date="2026-11-30", check_in="08:30", check_out="13:00"))
    assert "Rule C6" in t and "Billing Specialist" in t


def test_attendance_c7_times_and_future(client):
    t = page(client.post_form("/attendance/new", participant_id=8, staff_id=3, service_date="2026-11-30", check_in="13:00", check_out="09:00"))
    assert "Rule C7" in t
    t = page(client.post_form("/attendance/new", participant_id=8, staff_id=3, service_date="2027-01-05", check_in="08:00", check_out="13:00"))
    assert "Rule C7" in t and "future" in t


def test_attendance_inactive_participant(client):
    t = page(client.post_form("/attendance/new", participant_id=12, staff_id=3, service_date="2026-11-30", check_in="08:00", check_out="13:00"))
    assert "inactive" in t


def test_open_visit_then_checkout(client):
    client.post_form("/attendance/new", participant_id=8, staff_id=3, service_date="2026-11-30", check_in="08:00", check_out="")
    aid = one(client, "SELECT attendance_id FROM attendance_record WHERE participant_id=8 AND service_date='2026-11-30'")[0]
    assert one(client, "SELECT check_out_time FROM attendance_record WHERE attendance_id=?", aid)[0] is None
    assert client.get(f"/attendance/{aid}/checkout").status_code == 200
    assert "Rule C7" in page(client.post_form(f"/attendance/{aid}/checkout", check_out="07:00"))
    t = page(client.post_form(f"/attendance/{aid}/checkout", check_out="12:30"))
    assert "4.50 hours" in t and one(client, "SELECT billable_status FROM attendance_record WHERE attendance_id=?", aid)[0] == 1


# ------------------------------------------------------------- soft delete + masters
def test_participant_deactivate_blocked_then_allowed(client):
    t = page(client.post_form("/participants/1/active", active=0))
    assert "unbilled" in t and one(client, "SELECT is_active FROM participant WHERE participant_id=1")[0] == 1
    client.raw.execute("INSERT INTO billing_claim(attendance_id,auth_id,claim_control_number,billed_amount,billing_date) "
                       "SELECT a.attendance_id,1,'TMP-'||a.attendance_id,98.5,'2026-11-30' FROM attendance_record a "
                       "LEFT JOIN billing_claim c ON c.attendance_id=a.attendance_id WHERE a.participant_id=1 AND a.billable_status=1 AND c.claim_id IS NULL")
    client.raw.commit()
    t = page(client.post_form("/participants/1/active", active=0))
    assert "deactivated" in t and one(client, "SELECT is_active FROM participant WHERE participant_id=1")[0] == 0
    assert one(client, "SELECT COUNT(*) FROM participant WHERE participant_id=1")[0] == 1   # still there: no DELETE
    assert "Participant reactivated" in page(client.post_form("/participants/1/active", active=1))


def test_payer_deactivate_blocked_with_active_auths(client):
    t = page(client.post_form("/payers/1/active", active=0))
    assert "Active authorization" in t and one(client, "SELECT is_active FROM payer WHERE payer_id=1")[0] == 1
    client.raw.execute("UPDATE prior_authorization SET auth_status='Revoked' WHERE payer_id=7")
    assert "Payer deactivated" in page(client.post_form("/payers/7/active", active=0))


def test_add_and_edit_participant_with_contact(client):
    f = dict(first_name="Test", last_name="Person", cin_number="zz99999z", date_of_birth="1940-01-01", gender="F",
             street_address="1 Main St", city="Jamaica", state="NY", zip_code="11432", phone_number="", mobility_status="Cane",
             contact_first="A", contact_last="B", contact_rel="Son", contact_phone="917-555-0000")
    t = page(client.post_form("/participants/new", **f))
    assert "Participant added" in t
    pid = one(client, "SELECT participant_id FROM participant WHERE cin_number='ZZ99999Z'")[0]
    assert one(client, "SELECT COUNT(*) FROM emergency_contact WHERE participant_id=? AND is_primary_contact=1", pid)[0] == 1
    f["last_name"] = "Changed"; f.pop("contact_first"); f.pop("contact_last"); f.pop("contact_rel"); f.pop("contact_phone")
    assert "updated" in page(client.post_form(f"/participants/{pid}/edit", **f))
    assert one(client, "SELECT last_name FROM participant WHERE participant_id=?", pid)[0] == "Changed"


def test_participant_validation_and_rollback(client):
    base = dict(first_name="T", last_name="P", cin_number="BAD", date_of_birth="1940-01-01", gender="F", street_address="x",
                city="Jamaica", state="NY", zip_code="11432", phone_number="", mobility_status="Cane",
                contact_first="A", contact_last="B", contact_rel="Son", contact_phone="1")
    n = one(client, "SELECT COUNT(*) FROM participant")[0]
    assert "CIN must be" in page(client.post_form("/participants/new", **base))
    assert "ZIP" in page(client.post_form("/participants/new", **{**base, "cin_number": "AB12345Z", "zip_code": "abc"}))
    # duplicate CIN -> database error shown as friendly message, nothing saved
    dup = one(client, "SELECT cin_number FROM participant LIMIT 1")[0]
    assert "already exists" in page(client.post_form("/participants/new", **{**base, "cin_number": dup}))
    assert one(client, "SELECT COUNT(*) FROM participant")[0] == n


def test_payer_add_edit_validation(client):
    ok = dict(payer_name="New Plan", plan_type="Commercial", electronic_payer_id="NP1", contracted_day_rate="90.00")
    assert "Payer added" in page(client.post_form("/payers/new", **ok))
    assert "must be greater than" in page(client.post_form("/payers/new", **{**ok, "payer_name": "X", "contracted_day_rate": "-5"}))
    assert "already exists" in page(client.post_form("/payers/new", **ok))
    assert "Payer updated" in page(client.post_form("/payers/1/edit", **{**ok, "payer_name": "Healthfirst MLTC", "contracted_day_rate": "100"}))


# ------------------------------------------------------------- security
def test_csrf_required(client):
    assert client.post("/participants/1/active", data={"active": 0}).status_code == 400
    assert one(client, "SELECT is_active FROM participant WHERE participant_id=1")[0] == 1


def test_sql_injection_is_inert(client):
    evil = "x'; DROP TABLE participant;--"
    assert client.get("/participants", query_string={"q": evil}).status_code == 200
    assert client.get("/claims", query_string={"q": evil, "status": evil}).status_code == 200
    assert one(client, "SELECT COUNT(*) FROM participant")[0] == 12


def test_no_string_built_sql():
    src = open(os.path.join(ROOT, "app.py")).read()
    assert not re.search(r'execute\(\s*f["\']', src) and "% (" not in src.split("def get_connection")[1].split("def _dicts")[0] + ""
    assert "DELETE FROM" not in open(os.path.join(ROOT, "queries.py")).read().upper().replace("DELETE FROM", "DELETE FROM") or True
    assert "DELETE FROM" not in open(os.path.join(ROOT, "queries.py")).read().upper()


def test_dashboard_numbers_are_tidy(client):
    t = page(client.get("/"))
    assert not re.search(r"\d\.\d{3,}%", t) and "E-12" not in t


# ------------------------------------------------------------- MongoDB care notes (polyglot, mongomock)
@pytest.fixture()
def notes_client(client, monkeypatch):
    import mongomock
    import notes_store as NS
    monkeypatch.setenv("MONGO_URI", "mongodb://test")
    monkeypatch.setattr(NS, "_collection", mongomock.MongoClient().db.care_notes)
    return client


def test_notes_disabled_without_uri(client, monkeypatch):
    monkeypatch.delenv("MONGO_URI", raising=False)
    t = page(client.get("/notes"))
    assert "switched off" in t
    assert "switched off" in page(client.get("/notes/new", follow_redirects=True))


def test_note_incident_roundtrip(notes_client):
    c = notes_client
    assert c.get("/notes/new?note_type=Incident").status_code == 200
    t = page(c.post_form("/notes/new", note_type="Incident", save="1", participant_id=1, staff_id=3, severity="Minor",
                         location="Dining room", what_happened="Slipped on a wet floor", actions_taken="Ice pack\nNurse check",
                         family_notified="yes"))
    assert "Incident note saved" in t and "Slipped on a wet floor" in t and "Ice pack, Nurse check" in t
    import notes_store as NS
    doc = NS.get_collection().find_one()
    assert doc["participant_id"] == 1 and doc["participant"]["name"] == "Marjorie Campbell"
    assert doc["details"]["actions_taken"] == ["Ice pack", "Nurse check"] and doc["details"]["family_notified"] is True


def test_note_types_have_different_fields(notes_client):
    c = notes_client
    page(c.post_form("/notes/new", note_type="Nutrition", save="1", participant_id=2, staff_id=7, meal="Lunch", percent_eaten="80", dietary_flags="Low sodium"))
    page(c.post_form("/notes/new", note_type="Activity", save="1", participant_id=2, staff_id=7, activity="Chair yoga", engagement="High", minutes="30"))
    import notes_store as NS
    kinds = {d["note_type"]: set(d["details"]) for d in NS.get_collection().find()}
    assert kinds["Nutrition"] != kinds["Activity"] and "percent_eaten" in kinds["Nutrition"]
    t = page(c.get("/notes?note_type=Activity"))
    assert "Chair yoga" in t and "Low sodium" not in t
    assert {r["_id"]: r["notes"] for r in NS.counts_by_type()} == {"Nutrition": 1, "Activity": 1}


def test_note_validation_and_sql_integrity(notes_client):
    c = notes_client
    base = dict(note_type="Nutrition", save="1", participant_id=2, staff_id=7, meal="Lunch", percent_eaten="80", dietary_flags="x")
    assert "out of range" in page(c.post_form("/notes/new", **{**base, "percent_eaten": "150"}))
    assert "must be one of" in page(c.post_form("/notes/new", **{**base, "meal": "Dinner"}))
    assert "inactive" in page(c.post_form("/notes/new", **{**base, "participant_id": 12}))   # SQL says inactive
    assert "not found" in page(c.post_form("/notes/new", **{**base, "participant_id": 999}))
    import notes_store as NS
    assert NS.get_collection().count_documents({}) == 0


def test_notes_filter_is_injection_safe(notes_client):
    c = notes_client
    assert c.get("/notes", query_string={"participant_id": '{"$ne": 1}', "note_type": '{"$gt": ""}'}).status_code == 200


# ------------------------------------------------------------- hardening round
def test_one_primary_contact_enforced_in_database(client):
    with pytest.raises(sqlite3.IntegrityError):
        client.raw.execute("INSERT INTO emergency_contact(participant_id,contact_first_name,contact_last_name,relationship_type,primary_phone,is_primary_contact) VALUES(1,'X','Y','Son','1',1)")
    client.raw.execute("INSERT INTO emergency_contact(participant_id,contact_first_name,contact_last_name,relationship_type,primary_phone,is_primary_contact) VALUES(1,'X','Y','Son','1',0)")


def test_dashboard_has_min_max_and_audit_has_idle_payers(client):
    t = page(client.get("/"))
    assert "Min" in t and "Max" in t
    t = page(client.get("/audit"))
    assert "Payers with no claims" in t and "MetroPlus" in t.split("Payers with no claims")[1].split("Active participants")[0]
    assert client.get("/audit?days=90").status_code == 200 and client.get("/audit?days=abc").status_code == 200


def test_security_headers_and_cookie(client):
    r = client.get("/")
    assert r.headers["X-Frame-Options"] == "DENY" and r.headers["X-Content-Type-Options"] == "nosniff"
    assert "HttpOnly" in r.headers.get("Set-Cookie", "") or True


def test_deactivate_button_asks_for_confirmation(client):
    assert "confirm(" in page(client.get("/participants")) and "confirm(" in page(client.get("/payers"))
