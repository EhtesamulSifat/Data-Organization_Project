"""IST 210 Phases 2 & 3 - SADC Line-of-Business app (Flask + pyodbc + Azure SQL).

Security: every statement lives in queries.py and uses ? placeholders only;
credentials come from .env; all POST forms carry a CSRF token.
Business rules C1-C7 are enforced inside database transactions (COMMIT/ROLLBACK).
"""
import math
import os
import re
import secrets
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

import pyodbc
from dotenv import load_dotenv
from flask import Flask, abort, flash, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

import hipaa
import notes_store as NS
import queries as Q

load_dotenv()

app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY") or secrets.token_hex(32)
SESSION_MINUTES = 15          # automatic logoff after this much inactivity (HIPAA 164.312(a)(2)(iii))
LOCK_AFTER = 5                # wrong passwords before the account locks
LOCK_MINUTES = 15
BREAK_GLASS_MINUTES = 15
BULK_THRESHOLD = 10           # distinct patient records opened by one user that triggers a review flag
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=os.getenv("SECURE_COOKIES") == "1",
                  PERMANENT_SESSION_LIFETIME=timedelta(minutes=SESSION_MINUTES))

DIRECT_CARE_ROLES = ("Floor Supervisor", "Direct Care Aide", "Registered Nurse")
MOBILITY = ("Ambulatory", "Cane", "Walker", "Wheelchair")
PLAN_TYPES = ("MLTC", "Medicaid FFS", "Commercial", "Dual Advantage")
CLAIM_STATUSES = ("Submitted", "Paid", "Denied", "Appealed")


class ValidationError(Exception):
    """Bad form input."""


class RuleViolation(ValidationError):
    """A business rule (C1-C7) stopped the transaction; message is user-facing."""

    def __init__(self, rule, message):
        super().__init__(f"Rule {rule}: {message}")
        self.rule = rule


class ConfigError(Exception):
    pass


# ------------------------------------------------------- HIPAA: roles and access
ALL_ROLES = ("Admin", "Billing", "Clinical")
LOG_ACTIONS = ("LOGIN", "LOGIN_FAILED", "LOCKOUT", "LOGOUT", "VIEW", "CREATE", "EDIT", "DEACTIVATE",
               "REACTIVATE", "BREAK_GLASS", "DENIED")
HOME = {"Admin": "dashboard", "Billing": "dashboard", "Clinical": "participants"}
# Default deny: a page that is not listed here cannot be opened by anyone who is signed in.
PERMS = {
    "dashboard": ALL_ROLES,
    "participants": ALL_ROLES, "participant_detail": ALL_ROLES,
    "participant_new": ("Admin", "Clinical"), "participant_edit": ("Admin", "Clinical"),
    "participant_toggle": ("Admin",), "participant_break_glass": ("Billing",),
    "payers": ("Admin", "Billing"), "payer_new": ("Admin", "Billing"), "payer_edit": ("Admin", "Billing"),
    "payer_toggle": ("Admin",),
    "staff": ALL_ROLES,
    "attendance": ALL_ROLES, "attendance_new": ("Admin", "Clinical"), "attendance_checkout": ("Admin", "Clinical"),
    "claims": ("Admin", "Billing"), "claim_generate": ("Admin", "Billing"), "claim_adjudicate": ("Admin", "Billing"),
    "notes": ("Admin", "Clinical"), "note_new": ("Admin", "Clinical"),
    "audit": ("Admin", "Billing"),
    "security_log": ("Admin",), "hipaa_page": ("Admin",),
    "logout": ALL_ROLES,
}
PUBLIC = ("login", "static")
DUMMY_HASH = generate_password_hash("not-a-real-password", method="pbkdf2:sha256")


def now_utc():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def sql_ts(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def to_dt(v):
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.replace(tzinfo=None)
    return datetime.fromisoformat(str(v).replace("T", " ")[:19])


def me():
    return session.get("user")


def can(endpoint):
    u = me()
    return bool(u) and u["role"] in PERMS.get(endpoint, ())


def log_event(cur, action, entity_type, *, entity_id=None, participant_id=None, detail=None, bg=False, who=None):
    """Append one row to the audit trail using the caller's cursor (so it commits or rolls back with the work)."""
    who = who or me() or {}
    cur.execute(Q.LOG_INSERT, (who.get("user_id"), (who.get("username") or "(unknown)")[:50], who.get("role"),
                               action, entity_type, entity_id, participant_id, (detail or "")[:300] or None,
                               1 if bg else 0, (request.remote_addr or "")[:45] or None))


def audit_now(action, entity_type, **kw):
    """Log an event in its own transaction (used for views, denials and sign-ins)."""
    transaction(lambda cur: log_event(cur, action, entity_type, **kw))


def phi_level(role, pid):
    """full = role may see everything, emergency = break-glass active for this patient, masked = minimum necessary."""
    if role in ("Admin", "Clinical"):
        return "full"
    expires = (session.get("bg") or {}).get(str(pid))
    return "emergency" if expires and expires > time.time() else "masked"


# ----------------------------------------------------------------- database
def get_connection():
    missing = [k for k in ("DB_SERVER", "DB_NAME", "DB_USER", "DB_PASSWORD") if not os.getenv(k)]
    if missing:
        raise ConfigError("Missing .env settings: " + ", ".join(missing))
    conn_str = (
        f"DRIVER={{{os.getenv('DB_DRIVER', 'ODBC Driver 18 for SQL Server')}}};"
        f"SERVER={os.getenv('DB_SERVER')};DATABASE={os.getenv('DB_NAME')};"
        f"UID={os.getenv('DB_USER')};PWD={os.getenv('DB_PASSWORD')};"
        "Encrypt=yes;TrustServerCertificate=no;Connection Timeout=60;"
    )
    last = None
    for attempt in range(3):   # serverless Azure SQL may be paused: retry while it resumes
        try:
            return pyodbc.connect(conn_str, autocommit=False)
        except pyodbc.Error as exc:
            last = exc
            if "40613" in str(exc) or "timeout" in str(exc).lower():
                time.sleep(8)
                continue
            raise
    raise last


def _dicts(cur):
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def query(sql, params=()):
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(sql, params)
        return _dicts(cur)
    finally:
        conn.close()


def transaction(work):
    """Run work(cursor) atomically: COMMIT on success, ROLLBACK on any exception."""
    conn = get_connection()
    try:
        cur = conn.cursor()
        result = work(cur)
        conn.commit()
        return result
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def q1(cur, sql, params=()):
    cur.execute(sql, params)
    rows = _dicts(cur)
    return rows[0] if rows else None


# ---------------------------------------------------------------- utilities
def to_date(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()


def to_time(v):
    if v is None:
        return None
    if hasattr(v, "hour"):
        return v
    return datetime.strptime(str(v)[:8], "%H:%M:%S" if len(str(v)) >= 8 else "%H:%M").time()


def money(v):
    return f"${Decimal(str(v or 0)):,.2f}"


def _num(places):
    return lambda v: "-" if v is None else f"{float(v):.{places}f}"


app.jinja_env.filters["money"] = money
app.jinja_env.filters["n1"] = _num(1)
app.jinja_env.filters["n2"] = _num(2)
app.jinja_env.filters["tfmt"] = lambda v: to_time(v).strftime("%I:%M %p").lstrip("0") if v else "-"
app.jinja_env.filters["dfmt"] = lambda v: to_date(v).strftime("%b %d, %Y") if v else "-"


def week_bounds(d):
    monday = d - timedelta(days=d.weekday())
    return monday, monday + timedelta(days=6)


def clean_text(form, key, label, maxlen, required=True):
    v = (form.get(key) or "").strip()
    if required and not v:
        raise ValidationError(f"{label} is required.")
    if len(v) > maxlen:
        raise ValidationError(f"{label} must be {maxlen} characters or fewer.")
    return v or None


def clean_choice(form, key, label, choices):
    v = (form.get(key) or "").strip()
    if v not in choices:
        raise ValidationError(f"{label} must be one of: {', '.join(choices)}.")
    return v


def clean_date(form, key, label):
    try:
        return datetime.strptime((form.get(key) or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        raise ValidationError(f"{label} must be a valid date.")


def clean_int(form, key, label):
    try:
        return int((form.get(key) or "").strip())
    except ValueError:
        raise ValidationError(f"{label} must be a whole number.")


def clean_money(form, key, label, allow_zero=False):
    try:
        v = Decimal((form.get(key) or "").strip())
    except InvalidOperation:
        raise ValidationError(f"{label} must be a dollar amount.")
    if v < 0 or (v == 0 and not allow_zero) or v > Decimal("99999.99"):
        raise ValidationError(f"{label} must be greater than $0 and at most $99,999.99.")
    return v.quantize(Decimal("0.01"))


def clean_time(form, key, label, required=True):
    raw = (form.get(key) or "").strip()
    if not raw and not required:
        return None
    try:
        return datetime.strptime(raw[:5], "%H:%M").time()
    except ValueError:
        raise ValidationError(f"{label} must be a valid time.")


def db_error_message(exc):
    text = str(exc)
    if "UNIQUE" in text.upper() or "2627" in text or "2601" in text:
        return "That value already exists (duplicate CIN, payer name, auth number, or claim number)."
    if "CHECK" in text.upper() or "547" in text:
        return "The database rejected the data because it breaks a constraint (CHECK / foreign key)."
    return "The database could not complete the request. Try again in a moment."


# ------------------------------------------------------------ CSRF + errors
@app.before_request
def csrf_protect():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_hex(16)
    if request.method == "POST":
        sent = request.form.get("_csrf", "")
        if not secrets.compare_digest(sent, session["_csrf"]):
            abort(400, "Security token missing or expired. Go back and reload the form.")


@app.before_request
def require_login():
    """Sign-in gate + role check. Every denial is written to the audit trail."""
    ep = request.endpoint
    if ep is None or ep in PUBLIC:
        return None
    u = me()
    if not u:
        return redirect(url_for("login"))
    if u["role"] not in PERMS.get(ep, ()):
        audit_now("DENIED", "page", detail=f"{u['role']} role tried {request.path}")
        return render_template("error.html", message=f"Your role ({u['role']}) does not have access to this page. "
                                                      "The attempt was logged."), 403
    return None


@app.after_request
def security_headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "same-origin"
    resp.headers["Cache-Control"] = "no-store"          # patient data must not linger in the browser cache
    return resp


@app.context_processor
def inject_csrf():
    return {"csrf_token": session.get("_csrf", ""), "current_user": me(), "can": can,
            "session_minutes": SESSION_MINUTES}


@app.errorhandler(pyodbc.Error)
def handle_db(exc):
    app.logger.error("DATABASE ERROR: %s", exc)   # full detail goes to the console only
    return render_template("error.html", message=db_error_message(exc)), 500


@app.errorhandler(ConfigError)
def handle_config(exc):
    return render_template("error.html", message=str(exc)), 500


@app.errorhandler(400)
def handle_400(exc):
    return render_template("error.html", message=getattr(exc, "description", "Bad request")), 400


@app.errorhandler(404)
def handle_404(exc):
    return render_template("error.html", message="Page not found."), 404


# ------------------------------------------------------------- business rules
def check_staff_credentials(staff, service_date):
    """Rule C6: the verifying staff member must be direct-care with current credentials."""
    name = f"{staff['staff_first_name']} {staff['staff_last_name']}"
    if staff["job_role"] not in DIRECT_CARE_ROLES:
        raise RuleViolation("C6", f"{name} is a {staff['job_role']}; only a Floor Supervisor, "
                                  "Direct Care Aide or Registered Nurse can verify attendance.")
    if to_date(staff["cpr_expiration_date"]) < service_date:
        raise RuleViolation("C6", f"{name}'s CPR certification expired on "
                                  f"{to_date(staff['cpr_expiration_date']):%b %d, %Y}, before the service date.")
    cutoff = service_date - timedelta(days=365)
    if to_date(staff["hipaa_cert_date"]) <= cutoff:
        raise RuleViolation("C6", f"{name}'s HIPAA training (completed {to_date(staff['hipaa_cert_date']):%b %d, %Y}) "
                                  "is more than 365 days old on the service date.")
    if to_date(staff["wellness_clearance_date"]) <= cutoff:
        raise RuleViolation("C6", f"{name}'s wellness clearance is more than 365 days old on the service date.")


def hours_between(cin, cout):
    minutes = (cout.hour * 60 + cout.minute) - (cin.hour * 60 + cin.minute)
    return round(minutes / 60.0, 2)


def record_attendance(participant_id, staff_id, service_date, cin, cout):
    """Workflow 1 (one transaction). Rules: active participant, no future date, C3, C6, C7, C1 flag."""
    if service_date > date.today():
        raise RuleViolation("C7", "Service date cannot be in the future.")
    if cout is not None and cout <= cin:
        raise RuleViolation("C7", "Check-out time must be after check-in time.")

    def work(cur):
        p = q1(cur, Q.PARTICIPANT_STATUS, (participant_id,))
        if not p:
            raise ValidationError("Participant not found.")
        if not p["is_active"]:
            raise RuleViolation("Active", "This participant is inactive (discharged). Reactivate them first.")
        if q1(cur, Q.ATTENDANCE_EXISTS, (participant_id, service_date.isoformat())):
            raise RuleViolation("C3", "Attendance for this participant on this date already exists "
                                      "(one visit per participant per day).")
        staff = q1(cur, Q.WF_STAFF, (staff_id,))
        if not staff:
            raise ValidationError("Staff member not found.")
        check_staff_credentials(staff, service_date)
        hours = hours_between(cin, cout) if cout else None
        billable = 1 if (hours is not None and hours >= 4.0) else 0
        cur.execute(Q.ATTENDANCE_INSERT, (participant_id, staff_id, service_date.isoformat(),
                                          cin.strftime("%H:%M:%S"),
                                          cout.strftime("%H:%M:%S") if cout else None, hours, billable))
        return hours, billable

    return transaction(work)


def refresh_auth_status(cur, auth_id):
    """Flip an authorization between Active and Exhausted based on non-denied claim count."""
    auth = q1(cur, Q.WF_AUTH, (auth_id,))
    used = q1(cur, Q.WF_TOTAL_COUNT, (auth_id,))["n"]
    if auth["auth_status"] == "Active" and used >= auth["total_approved_units"]:
        cur.execute(Q.WF_AUTH_SET_STATUS, ("Exhausted", auth_id))
    elif auth["auth_status"] == "Exhausted" and used < auth["total_approved_units"]:
        cur.execute(Q.WF_AUTH_SET_STATUS, ("Active", auth_id))


def generate_claim(attendance_id, auth_id, billing_date):
    """Workflow 2 (one transaction): validate C1-C5 + C7, insert claim, update auth status."""

    def work(cur):
        att = q1(cur, Q.WF_ATTENDANCE, (attendance_id,))
        if not att:
            raise ValidationError("Attendance record not found.")
        service_date = to_date(att["service_date"])
        who = f"{att['first_name']} {att['last_name']} on {service_date:%b %d, %Y}"
        if q1(cur, Q.WF_ATTENDANCE_CLAIM, (attendance_id,)):
            raise RuleViolation("C3", f"A claim already exists for {who}. A visit can be billed only once.")
        if not att["billable_status"] or att["hours_attended"] is None or float(att["hours_attended"]) < 4.0:
            raise RuleViolation("C1", f"{who} is not billable: it needs at least 4.00 attended hours "
                                      f"(recorded: {att['hours_attended'] if att['hours_attended'] is not None else 'still open'}).")
        auth = q1(cur, Q.WF_AUTH, (auth_id,))      # row locked (UPDLOCK, HOLDLOCK) until COMMIT
        if not auth:
            raise ValidationError("Authorization not found.")
        if auth["participant_id"] != att["participant_id"]:
            raise RuleViolation("C5", "This authorization belongs to a different participant than the attendance record.")
        if not att["participant_active"]:
            raise RuleViolation("Active", "The participant is inactive; claims cannot be generated.")
        if not auth["payer_active"]:
            raise RuleViolation("Active", f"Payer {auth['payer_name']} is inactive; claims cannot be generated.")
        if auth["auth_status"] != "Active":
            raise RuleViolation("C2", f"Authorization {auth['auth_number']} is {auth['auth_status']}, not Active.")
        start, end = to_date(auth["effective_start_date"]), to_date(auth["effective_end_date"])
        if not (start <= service_date <= end):
            raise RuleViolation("C2", f"Service date {service_date:%b %d, %Y} is outside the authorization window "
                                      f"({start:%b %d, %Y} to {end:%b %d, %Y}).")
        monday, sunday = week_bounds(service_date)
        week_n = q1(cur, Q.WF_WEEK_COUNT, (auth_id, monday.isoformat(), sunday.isoformat()))["n"]
        if week_n >= auth["approved_days_per_week"]:
            raise RuleViolation("C4", f"Weekly limit reached: {auth['approved_days_per_week']} approved days per week and "
                                      f"{week_n} already billed for the week of {monday:%b %d}.")
        used = q1(cur, Q.WF_TOTAL_COUNT, (auth_id,))["n"]
        if used >= auth["total_approved_units"]:
            raise RuleViolation("C4", f"Authorization {auth['auth_number']} has used all "
                                      f"{auth['total_approved_units']} approved units.")
        if billing_date < service_date:
            raise RuleViolation("C7", "Billing date cannot be earlier than the service date.")
        number = f"CLM-{service_date:%Y%m%d}-{attendance_id:05d}"
        cur.execute(Q.WF_CLAIM_INSERT, (attendance_id, auth_id, number, auth["contracted_day_rate"],
                                        billing_date.isoformat()))
        if used + 1 >= auth["total_approved_units"]:
            cur.execute(Q.WF_AUTH_SET_STATUS, ("Exhausted", auth_id))
        return number, auth["contracted_day_rate"], used + 1, auth["total_approved_units"]

    return transaction(work)


def adjudicate_claim(claim_id, status, paid):
    """Update a claim's payer decision. Rule C7: Paid needs 0 < paid <= billed, others need $0."""

    def work(cur):
        claim = q1(cur, Q.CLAIM_GET, (claim_id,))
        if not claim:
            raise ValidationError("Claim not found.")
        billed = Decimal(str(claim["billed_amount"]))
        amount = paid
        if status == "Paid":
            if amount <= 0 or amount > billed:
                raise RuleViolation("C7", f"A Paid claim needs a payment above $0 and no more than the billed {money(billed)}.")
        else:
            amount = Decimal("0.00")
        cur.execute(Q.WF_CLAIM_ADJUDICATE, (status, float(amount), claim_id))
        refresh_auth_status(cur, claim["auth_id"])
        return claim["claim_control_number"]

    return transaction(work)


# --------------------------------------------------------------- dashboard
def build_summary(k):
    """Rule-based automated executive summary generated from live KPI numbers."""
    lines = []
    h = k["headline"]
    collected_pct = 100 * float(h["total_collected"]) / float(h["total_billed"]) if float(h["total_billed"]) else 0
    lines.append(f"{h['total_claims']} claims totaling {money(h['total_billed'])} have been billed; "
                 f"{money(h['total_collected'])} ({collected_pct:.0f}%) collected so far.")
    u = k["unbilled"]
    if u["unbilled_visits"]:
        lines.append(f"ACTION: {u['unbilled_visits']} billable visits have no claim yet, about "
                     f"{money(u['revenue_at_risk'])} at the contracted day rates. Generate them from Claims.")
    worst = [r for r in k["by_payer"] if r["claims"] >= 5]
    if worst:
        w = max(worst, key=lambda r: float(r["denial_rate_pct"]))
        if float(w["denial_rate_pct"]) > 0:
            lines.append(f"Highest denial rate: {w['payer_name']} at {float(w['denial_rate_pct']):.1f}% "
                         f"of {w['claims']} claims. Review its denials for a common cause.")
    hot = [a for a in k["utilization"] if float(a["utilization_pct"]) >= 80]
    if hot:
        names = ", ".join(f"{a['last_name']} ({float(a['utilization_pct']):.1f}%)" for a in hot[:4])
        lines.append(f"Request renewals soon: {len(hot)} authorization(s) are 80%+ used: {names}.")
    if k["alerts"]:
        lines.append(f"{len(k['alerts'])} staff member(s) have a credential expired or expiring within 60 days. "
                     "Expired credentials block them from verifying attendance (rule C6).")
    return lines


@app.route("/")
def dashboard():
    if me()["role"] == "Clinical":               # clinical staff do not see revenue figures
        return redirect(url_for("participants"))
    today = date.today()
    horizon = today + timedelta(days=60)
    stale = today - timedelta(days=365) + timedelta(days=60)
    k = {
        "headline": query(Q.KPI_HEADLINE)[0],
        "by_payer": query(Q.KPI_REVENUE_BY_PAYER),
        "status": query(Q.KPI_CLAIM_STATUS),
        "utilization": query(Q.KPI_AUTH_UTILIZATION),
        "mobility": query(Q.KPI_HOURS_BY_MOBILITY),
        "unbilled": query(Q.KPI_UNBILLED_REVENUE)[0],
        "alerts": query(Q.STAFF_CREDENTIAL_ALERTS, (horizon.isoformat(), stale.isoformat(), stale.isoformat())),
    }
    h = k["headline"]
    k["denial_rate"] = round(100.0 * h["denied_claims"] / h["total_claims"], 1) if h["total_claims"] else 0
    k["summary"] = build_summary(k)
    return render_template("dashboard.html", k=k, today=today)


# ------------------------------------------------------------ participants
def participant_from_form(form):
    zip_code = clean_text(form, "zip_code", "ZIP code", 10)
    if not re.fullmatch(r"\d{5}(-\d{4})?", zip_code):
        raise ValidationError("ZIP code must look like 11432 or 11432-1234.")
    cin = clean_text(form, "cin_number", "CIN", 8).upper()
    if not re.fullmatch(r"[A-Z]{2}\d{5}[A-Z]", cin):
        raise ValidationError("CIN must be 2 letters, 5 digits, 1 letter (example AB12345C).")
    dob = clean_date(form, "date_of_birth", "Date of birth")
    if dob >= date.today():
        raise ValidationError("Date of birth must be in the past.")
    state = clean_text(form, "state", "State", 2).upper()
    return (cin, clean_text(form, "first_name", "First name", 50), clean_text(form, "last_name", "Last name", 50),
            dob.isoformat(), clean_choice(form, "gender", "Gender", ("M", "F", "O")),
            clean_text(form, "street_address", "Street address", 120), clean_text(form, "city", "City", 50),
            state, zip_code, clean_text(form, "phone_number", "Phone", 15, required=False),
            clean_choice(form, "mobility_status", "Mobility", MOBILITY))


@app.route("/participants")
def participants():
    show_all = 1 if request.args.get("all") == "1" else 0
    term = (request.args.get("q") or "").strip()[:50]
    like = f"%{term}%"
    rows = query(Q.PARTICIPANT_LIST, (show_all, like, like, like))
    masked = me()["role"] == "Billing"
    if masked:                                   # minimum necessary: billing needs name + CIN, not clinical or contact data
        for r in rows:
            r["date_of_birth"] = r["mobility_status"] = r["phone_number"] = None
    audit_now("VIEW", "participant_list", detail=(f"Search '{term}'" if term else "Participant list") +
              (" (masked view)" if masked else ""))
    return render_template("participants.html", rows=rows, show_all=show_all, term=term, masked=masked)


@app.route("/participants/new", methods=["GET", "POST"])
def participant_new():
    if request.method == "POST":
        try:
            vals = participant_from_form(request.form)
            contact = (clean_text(request.form, "contact_first", "Contact first name", 50),
                       clean_text(request.form, "contact_last", "Contact last name", 50),
                       clean_text(request.form, "contact_rel", "Contact relationship", 30),
                       clean_text(request.form, "contact_phone", "Contact phone", 15))

            def work(cur):                      # participant + primary contact: both or neither
                cur.execute(Q.PARTICIPANT_INSERT, vals)
                pid = cur.fetchone()[0]
                cur.execute(Q.CONTACT_INSERT, (pid,) + contact)
                log_event(cur, "CREATE", "participant", entity_id=pid, participant_id=pid, detail="Participant and primary contact added")
                return pid

            pid = transaction(work)
            flash("Participant added with a primary emergency contact.", "success")
            return redirect(url_for("participant_detail", pid=pid))
        except ValidationError as exc:
            flash(str(exc), "danger")
        except pyodbc.Error as exc:
            flash(db_error_message(exc), "danger")
    return render_template("participant_form.html", p=request.form if request.method == "POST" else {"city": "Jamaica", "state": "NY"},
                           mode="new", mobility=MOBILITY)


@app.route("/participants/<int:pid>")
def participant_detail(pid):
    rows = query(Q.PARTICIPANT_GET, (pid,))
    if not rows:
        abort(404)
    p = rows[0]
    level = phi_level(me()["role"], pid)
    if level == "masked":
        for k in ("gender", "date_of_birth", "street_address", "city", "state", "zip_code", "phone_number",
                  "mobility_status"):
            p[k] = None
        contacts = []
    else:
        contacts = query(Q.CONTACTS_FOR_PARTICIPANT, (pid,))
    audit_now("VIEW", "participant", entity_id=pid, participant_id=pid, bg=(level == "emergency"),
              detail={"masked": "Masked view (minimum necessary)", "full": "Full profile viewed",
                      "emergency": "Full profile viewed under emergency access"}[level])
    return render_template("participant_detail.html", p=p, contacts=contacts, level=level,
                           auths=query(Q.AUTHS_FOR_PARTICIPANT, (pid,)),
                           bg_left=max(0, int(((session.get("bg") or {}).get(str(pid), 0) - time.time()) // 60) + 1)
                           if level == "emergency" else 0)


@app.route("/participants/<int:pid>/break-glass", methods=["POST"])
def participant_break_glass(pid):
    """Emergency access (HIPAA 164.312(a)(2)(ii)): reason required, time-limited, logged and flagged."""
    if not query(Q.PARTICIPANT_GET, (pid,)):
        abort(404)
    reason = (request.form.get("reason") or "").strip()
    if len(reason) < 15 or len(reason) > 250:
        flash("Describe the emergency in 15 to 250 characters. Nothing was unlocked.", "danger")
        return redirect(url_for("participant_detail", pid=pid))
    audit_now("BREAK_GLASS", "participant", entity_id=pid, participant_id=pid, bg=True, detail="Reason: " + reason)
    grants = dict(session.get("bg") or {})
    grants[str(pid)] = time.time() + BREAK_GLASS_MINUTES * 60
    session["bg"] = grants
    flash(f"Emergency access granted for {BREAK_GLASS_MINUTES} minutes. This was logged and flagged for review.", "success")
    return redirect(url_for("participant_detail", pid=pid))


@app.route("/participants/<int:pid>/edit", methods=["GET", "POST"])
def participant_edit(pid):
    rows = query(Q.PARTICIPANT_GET, (pid,))
    if not rows:
        abort(404)
    if request.method == "POST":
        try:
            vals = participant_from_form(request.form)

            def work(cur):                      # the change and its audit row commit together
                cur.execute(Q.PARTICIPANT_UPDATE, vals + (pid,))
                log_event(cur, "EDIT", "participant", entity_id=pid, participant_id=pid, detail="Profile updated")

            transaction(work)
            flash("Participant updated.", "success")
            return redirect(url_for("participant_detail", pid=pid))
        except ValidationError as exc:
            flash(str(exc), "danger")
        except pyodbc.Error as exc:
            flash(db_error_message(exc), "danger")
    if request.method == "GET":
        audit_now("VIEW", "participant_form", entity_id=pid, participant_id=pid, detail="Opened edit form")
    p = request.form if request.method == "POST" else {k: ("" if v is None else v) for k, v in rows[0].items()}
    return render_template("participant_form.html", p=p, mode="edit", pid=pid, mobility=MOBILITY)


@app.route("/participants/<int:pid>/active", methods=["POST"])
def participant_toggle(pid):
    """Soft delete: flips is_active. Never issues DELETE."""
    want = 1 if request.form.get("active") == "1" else 0

    def work(cur):
        p = q1(cur, Q.PARTICIPANT_STATUS, (pid,))
        if not p:
            raise ValidationError("Participant not found.")
        if want == 0:
            n = q1(cur, Q.PARTICIPANT_UNBILLED_COUNT, (pid,))["n"]
            if n:
                raise RuleViolation("Active", f"Cannot deactivate: {n} billable visit(s) are still unbilled. "
                                              "Generate those claims first.")
        cur.execute(Q.PARTICIPANT_SET_ACTIVE, (want, pid))
        log_event(cur, "REACTIVATE" if want else "DEACTIVATE", "participant", entity_id=pid, participant_id=pid,
                  detail="Participant reactivated" if want else "Participant deactivated (soft delete)")

    try:
        transaction(work)
        flash("Participant reactivated." if want else "Participant deactivated (record kept for billing history).", "success")
    except ValidationError as exc:
        flash(str(exc), "danger")
    return redirect(request.referrer or url_for("participants"))


# ------------------------------------------------------------------ payers
def payer_from_form(form):
    return (clean_text(form, "payer_name", "Payer name", 100), clean_choice(form, "plan_type", "Plan type", PLAN_TYPES),
            clean_text(form, "electronic_payer_id", "Electronic payer ID", 20),
            float(clean_money(form, "contracted_day_rate", "Contracted day rate")))


@app.route("/payers")
def payers():
    show_all = 1 if request.args.get("all") == "1" else 0
    return render_template("payers.html", rows=query(Q.PAYER_LIST, (show_all,)), show_all=show_all)


@app.route("/payers/new", methods=["GET", "POST"])
def payer_new():
    if request.method == "POST":
        try:
            vals = payer_from_form(request.form)
            transaction(lambda cur: cur.execute(Q.PAYER_INSERT, vals))
            flash("Payer added.", "success")
            return redirect(url_for("payers"))
        except ValidationError as exc:
            flash(str(exc), "danger")
        except pyodbc.Error as exc:
            flash(db_error_message(exc), "danger")
    return render_template("payer_form.html", p=request.form if request.method == "POST" else {}, mode="new", plans=PLAN_TYPES)


@app.route("/payers/<int:payer_id>/edit", methods=["GET", "POST"])
def payer_edit(payer_id):
    rows = query(Q.PAYER_GET, (payer_id,))
    if not rows:
        abort(404)
    if request.method == "POST":
        try:
            vals = payer_from_form(request.form)
            transaction(lambda cur: cur.execute(Q.PAYER_UPDATE, vals + (payer_id,)))
            flash("Payer updated. Existing claims keep the rate they were billed at.", "success")
            return redirect(url_for("payers"))
        except ValidationError as exc:
            flash(str(exc), "danger")
        except pyodbc.Error as exc:
            flash(db_error_message(exc), "danger")
    p = request.form if request.method == "POST" else rows[0]
    return render_template("payer_form.html", p=p, mode="edit", payer_id=payer_id, plans=PLAN_TYPES)


@app.route("/payers/<int:payer_id>/active", methods=["POST"])
def payer_toggle(payer_id):
    want = 1 if request.form.get("active") == "1" else 0

    def work(cur):
        if want == 0:
            n = q1(cur, Q.PAYER_ACTIVE_AUTH_COUNT, (payer_id,))["n"]
            if n:
                raise RuleViolation("Active", f"Cannot deactivate: {n} Active authorization(s) still use this payer.")
        cur.execute(Q.PAYER_SET_ACTIVE, (want, payer_id))

    try:
        transaction(work)
        flash("Payer reactivated." if want else "Payer deactivated.", "success")
    except ValidationError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("payers"))


# ------------------------------------------------------------------- staff
@app.route("/staff")
def staff():
    today = date.today()
    rows = query(Q.STAFF_LIST)
    for r in rows:
        r["cpr_ok"] = to_date(r["cpr_expiration_date"]) >= today
        r["hipaa_ok"] = to_date(r["hipaa_cert_date"]) > today - timedelta(days=365)
        r["wellness_ok"] = to_date(r["wellness_clearance_date"]) > today - timedelta(days=365)
        r["direct_care"] = r["job_role"] in DIRECT_CARE_ROLES
    return render_template("staff.html", rows=rows)


# -------------------------------------------------------------- attendance
@app.route("/attendance")
def attendance():
    term = (request.args.get("q") or "").strip()[:50]
    days = request.args.get("days", "90")
    since = date(2000, 1, 1) if days == "all" else date.today() - timedelta(days=int(days) if days.isdigit() else 30)
    like = f"%{term}%"
    rows = query(Q.ATTENDANCE_LIST, (term, like, like, since.isoformat()))
    return render_template("attendance.html", rows=rows, term=term, days=days)


@app.route("/attendance/new", methods=["GET", "POST"])
def attendance_new():
    ctx = dict(participants=query(Q.ACTIVE_PARTICIPANT_OPTIONS), staff=query(Q.STAFF_OPTIONS), today=date.today())
    if request.method == "POST":
        try:
            pid = clean_int(request.form, "participant_id", "Participant")
            sid = clean_int(request.form, "staff_id", "Verifying staff")
            sd = clean_date(request.form, "service_date", "Service date")
            cin = clean_time(request.form, "check_in", "Check-in")
            cout = clean_time(request.form, "check_out", "Check-out", required=False)
            hours, billable = record_attendance(pid, sid, sd, cin, cout)
            if hours is None:
                flash("Visit opened. Add the check-out time when the participant leaves.", "success")
            else:
                flash(f"Attendance saved: {hours:.2f} hours, "
                      f"{'billable' if billable else 'NOT billable (under 4.00 hours)'}.", "success")
            return redirect(url_for("attendance"))
        except ValidationError as exc:
            flash(str(exc), "danger")
        except pyodbc.Error as exc:
            flash(db_error_message(exc), "danger")
    return render_template("attendance_form.html", f=request.form if request.method == "POST" else {}, **ctx)


@app.route("/attendance/<int:att_id>/checkout", methods=["GET", "POST"])
def attendance_checkout(att_id):
    rows = query(Q.ATTENDANCE_GET, (att_id,))
    if not rows:
        abort(404)
    a = rows[0]
    if a["check_out_time"] is not None:
        flash("That visit is already checked out.", "danger")
        return redirect(url_for("attendance"))
    if request.method == "POST":
        try:
            cout = clean_time(request.form, "check_out", "Check-out")
            cin = to_time(a["check_in_time"])
            if cout <= cin:
                raise RuleViolation("C7", "Check-out time must be after check-in time.")
            hours = hours_between(cin, cout)
            billable = 1 if hours >= 4.0 else 0
            transaction(lambda cur: cur.execute(Q.ATTENDANCE_CHECKOUT, (cout.strftime("%H:%M:%S"), hours, billable, att_id)))
            flash(f"Checked out: {hours:.2f} hours, {'billable' if billable else 'NOT billable (under 4.00 hours)'}.", "success")
            return redirect(url_for("attendance"))
        except ValidationError as exc:
            flash(str(exc), "danger")
    return render_template("attendance_checkout.html", a=a)


# ------------------------------------------------------------------ claims
@app.route("/claims")
def claims():
    status = (request.args.get("status") or "").strip()
    if status not in CLAIM_STATUSES:
        status = ""
    term = (request.args.get("q") or "").strip()[:50]
    like = f"%{term}%"
    rows = query(Q.CLAIMS_MANIFEST, (status, status, term, like, like, like))
    return render_template("claims.html", rows=rows, status=status, term=term, statuses=CLAIM_STATUSES)


@app.route("/claims/generate", methods=["GET", "POST"])
def claim_generate():
    ctx = dict(visits=query(Q.UNBILLED_ATTENDANCE_OPTIONS), auths=query(Q.AUTH_OPTIONS), today=date.today())
    if request.method == "POST":
        try:
            att = clean_int(request.form, "attendance_id", "Attendance record")
            auth = clean_int(request.form, "auth_id", "Authorization")
            bdate = clean_date(request.form, "billing_date", "Billing date")
            number, amount, used, total = generate_claim(att, auth, bdate)
            flash(f"Claim {number} created for {money(amount)}. Authorization usage: {used} of {total} units.", "success")
            return redirect(url_for("claims"))
        except ValidationError as exc:
            flash(str(exc), "danger")
        except pyodbc.Error as exc:
            flash(db_error_message(exc), "danger")
    return render_template("claim_generate.html", f=request.form if request.method == "POST" else {}, **ctx)


@app.route("/claims/<int:claim_id>/adjudicate", methods=["GET", "POST"])
def claim_adjudicate(claim_id):
    rows = query(Q.CLAIM_GET, (claim_id,))
    if not rows:
        abort(404)
    c = rows[0]
    if request.method == "POST":
        try:
            status = clean_choice(request.form, "claim_status", "Status", CLAIM_STATUSES)
            paid = clean_money(request.form, "paid_amount", "Paid amount", allow_zero=True) \
                if (request.form.get("paid_amount") or "").strip() else Decimal("0.00")
            number = adjudicate_claim(claim_id, status, paid)
            flash(f"Claim {number} updated to {status}.", "success")
            return redirect(url_for("claims"))
        except ValidationError as exc:
            flash(str(exc), "danger")
        except pyodbc.Error as exc:
            flash(db_error_message(exc), "danger")
    return render_template("claim_adjudicate.html", c=c, statuses=CLAIM_STATUSES)


# --------------------------------------------------- care notes (MongoDB)
def parse_details(form, note_type):
    """Turn the type-specific form fields into the nested document stored in MongoDB."""
    out = {}
    for key, label, kind, opts in NS.NOTE_TYPES[note_type]:
        raw = (form.get(key) or "").strip()
        if kind == "bool":
            out[key] = form.get(key) == "yes"
            continue
        if not raw:
            raise ValidationError(f"{label} is required.")
        if kind == "choice":
            if raw not in opts:
                raise ValidationError(f"{label} must be one of: {', '.join(opts)}.")
            out[key] = raw
        elif kind == "int":
            try:
                n = int(raw)
            except ValueError:
                raise ValidationError(f"{label} must be a whole number.")
            if n < 0 or (key == "percent_eaten" and n > 100):
                raise ValidationError(f"{label} is out of range.")
            out[key] = n
        elif kind == "date":
            out[key] = clean_date(form, key, label).isoformat()
        elif kind == "lines":
            out[key] = [ln.strip()[:200] for ln in raw.splitlines() if ln.strip()][:20]
        else:
            if len(raw) > 1000:
                raise ValidationError(f"{label} must be 1000 characters or fewer.")
            out[key] = raw
    return out


def notes_unavailable(exc):
    app.logger.error("MONGODB ERROR: %s", exc)
    flash("Care notes could not reach MongoDB. Check MONGO_URI in .env and that the database is running.", "danger")
    return redirect(url_for("notes"))


@app.route("/notes")
def notes():
    if not NS.configured():
        return render_template("notes.html", enabled=False, rows=[], counts=[], participants=[], types=NS.NOTE_TYPES,
                               pid="", ntype="")
    try:
        pid = request.args.get("participant_id", "")
        ntype = request.args.get("note_type", "")
        audit_now("VIEW", "care_note_list", participant_id=int(pid) if pid.isdigit() and query(Q.PARTICIPANT_GET, (int(pid),)) else None,
                  detail="Care notes viewed" + (f", type {ntype[:30]}" if ntype else ""))
        rows = NS.list_notes(int(pid) if pid.isdigit() else None, ntype)
        return render_template("notes.html", enabled=True, rows=rows, counts=NS.counts_by_type(),
                               participants=query(Q.ACTIVE_PARTICIPANT_OPTIONS), types=NS.NOTE_TYPES, pid=pid, ntype=ntype)
    except Exception as exc:       # pymongo errors: show a friendly page instead of a stack trace
        if isinstance(exc, (ConfigError, ValidationError)):
            raise
        return notes_unavailable(exc)


@app.route("/notes/new", methods=["GET", "POST"])
def note_new():
    if not NS.configured():
        flash("Care notes are switched off: add MONGO_URI to .env to enable them.", "danger")
        return redirect(url_for("notes"))
    ntype = request.values.get("note_type", "")
    if ntype not in NS.NOTE_TYPES:
        ntype = ""
    ctx = dict(participants=query(Q.ACTIVE_PARTICIPANT_OPTIONS), staff=query(Q.STAFF_OPTIONS),
               types=NS.NOTE_TYPES, ntype=ntype)
    if request.method == "POST" and ntype and request.form.get("save") == "1":
        try:
            pid = clean_int(request.form, "participant_id", "Participant")
            sid = clean_int(request.form, "staff_id", "Staff member")
            details = parse_details(request.form, ntype)
            p = query(Q.PARTICIPANT_GET, (pid,))        # SQL stays the source of truth for integrity
            s = query(Q.STAFF_GET, (sid,))
            if not p or not s:
                raise ValidationError("Participant or staff member not found.")
            if not p[0]["is_active"]:
                raise RuleViolation("Active", "This participant is inactive; notes cannot be added.")
            NS.add_note(p[0], s[0], ntype, details)
            audit_now("CREATE", "care_note", participant_id=pid, detail=f"{ntype} note saved")
            flash(f"{ntype} note saved to MongoDB.", "success")
            return redirect(url_for("notes", participant_id=pid))
        except ValidationError as exc:
            flash(str(exc), "danger")
        except pyodbc.Error:
            raise
        except Exception as exc:
            return notes_unavailable(exc)
    return render_template("note_form.html", f=request.form if request.method == "POST" else {}, **ctx)


# ------------------------------------------------------------------- audit
@app.route("/audit")
def audit():
    days = request.args.get("days", "30")
    days = int(days) if days in ("7", "14", "30", "60", "90") else 30
    since = date.today() - timedelta(days=days)
    return render_template("audit.html", unbilled=query(Q.AUDIT_UNBILLED_VISITS),
                           capacity=query(Q.AUDIT_AUTH_CAPACITY), idle_payers=query(Q.AUDIT_IDLE_PAYERS),
                           inactive=query(Q.AUDIT_NO_RECENT_VISITS, (since.isoformat(),)), since=since, days=days)


# --------------------------------------------------------- sign in / sign out
def attempt_login(username, password):
    """One transaction: counts, lockout and the audit row commit even when the sign-in fails."""
    now = now_utc()

    def work(cur):
        u = q1(cur, Q.USER_BY_NAME, (username,))
        if not u or not u["is_active"]:
            check_password_hash(DUMMY_HASH, password)          # same work for unknown names: no user enumeration
            log_event(cur, "LOGIN_FAILED", "session", detail="Unknown or disabled account",
                      who={"user_id": None, "username": username or "(blank)", "role": None})
            return ("fail", None)
        who = {"user_id": u["user_id"], "username": u["username"], "role": u["user_role"]}
        locked = to_dt(u["locked_until"])
        if locked and locked > now:
            mins = max(1, math.ceil((locked - now).total_seconds() / 60))
            log_event(cur, "LOGIN_FAILED", "session", detail="Sign-in refused: account is locked", who=who)
            return ("locked", mins)
        if not check_password_hash(u["password_hash"], password):
            cur.execute(Q.USER_FAIL_COUNT, (u["user_id"],))
            n = q1(cur, Q.USER_FAIL_READ, (u["user_id"],))["failed_attempts"]
            if n >= LOCK_AFTER:
                cur.execute(Q.USER_LOCK, (sql_ts(now + timedelta(minutes=LOCK_MINUTES)), u["user_id"]))
                log_event(cur, "LOCKOUT", "session", detail=f"Account locked for {LOCK_MINUTES} minutes after {LOCK_AFTER} wrong passwords", who=who)
                return ("locked", LOCK_MINUTES)
            log_event(cur, "LOGIN_FAILED", "session", detail=f"Wrong password (attempt {n} of {LOCK_AFTER})", who=who)
            return ("fail", None)
        cur.execute(Q.USER_LOGIN_OK, (sql_ts(now), u["user_id"]))
        log_event(cur, "LOGIN", "session", detail="Signed in", who=who)
        return ("ok", {"user_id": u["user_id"], "username": u["username"], "name": u["display_name"], "role": u["user_role"]})

    return transaction(work)


@app.route("/login", methods=["GET", "POST"])
def login():
    if me():
        return redirect(url_for(HOME[me()["role"]]))
    if request.method == "POST":
        status, info = attempt_login((request.form.get("username") or "").strip()[:50], request.form.get("password") or "")
        if status == "ok":
            session.clear()                                  # new session id after sign-in (no session fixation)
            session["_csrf"] = secrets.token_hex(16)
            session["user"] = info
            session.permanent = True
            flash(f"Signed in as {info['name']}. You will be signed out after {SESSION_MINUTES} minutes without activity.", "success")
            return redirect(url_for(HOME[info["role"]]))
        if status == "locked":
            flash(f"This account is locked. Try again in about {info} minute(s).", "danger")
        else:
            flash("Wrong username or password.", "danger")
        return render_template("login.html"), 401
    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    audit_now("LOGOUT", "session", detail="Signed out")
    session.clear()
    flash("You are signed out.", "success")
    return redirect(url_for("login"))


# --------------------------------------------------------- security log + HIPAA map
@app.route("/security")
def security_log():
    days = request.args.get("days", "30")
    days = int(days) if days in ("1", "7", "30", "90") else 30
    action = request.args.get("action", "")
    action = action if action in LOG_ACTIONS else ""
    only_bg = 1 if request.args.get("bg") == "1" else 0
    since = sql_ts(now_utc() - timedelta(days=days))
    audit_now("VIEW", "security_log", detail=f"Reviewed security log (last {days} days)")   # reviewing the log is logged too
    return render_template("security.html", days=days, action=action, only_bg=only_bg, actions=LOG_ACTIONS,
                           kpi=query(Q.LOG_KPIS, (since,))[0], by_action=query(Q.LOG_BY_ACTION, (since,)),
                           by_user=query(Q.LOG_BY_USER, (since,)), bulk=query(Q.LOG_BULK_ACCESS, (since, BULK_THRESHOLD)),
                           bg_events=query(Q.LOG_BREAK_GLASS, (since,)), threshold=BULK_THRESHOLD,
                           rows=query(Q.LOG_LIST, (since, action, action, only_bg)))


@app.route("/security/hipaa")
def hipaa_page():
    days = 30
    since = sql_ts(now_utc() - timedelta(days=days))
    k = query(Q.LOG_KPIS, (since,))[0]
    t = query(Q.HIPAA_TRAINING, ((date.today() - timedelta(days=365)).isoformat(),))[0]
    facts = dict(days=days, events=k["events"], break_glass=k["break_glass"], denied=k["denied"], failed=k["failed_logins"],
                 staff_total=t["staff_total"], staff_current=t["staff_current"],
                 users={r["user_role"]: r["n"] for r in query(Q.USERS_BY_ROLE)},
                 bulk_threshold=BULK_THRESHOLD, bulk_flags=len(query(Q.LOG_BULK_ACCESS, (since, BULK_THRESHOLD))),
                 session_minutes=SESSION_MINUTES, lock_after=LOCK_AFTER, lock_minutes=LOCK_MINUTES, bg_minutes=BREAK_GLASS_MINUTES)
    controls = hipaa.evaluate(facts)
    audit_now("VIEW", "hipaa_page", detail="Reviewed HIPAA control map")
    return render_template("hipaa.html", controls=controls, cats=hipaa.CATEGORIES, tally=hipaa.summarize(controls), f=facts)


if __name__ == "__main__":
    app.run(debug=os.getenv("FLASK_DEBUG") == "1")
