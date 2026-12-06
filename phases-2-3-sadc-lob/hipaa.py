"""HIPAA Security Rule control map for the SADC app.

Each row ties a control that is really built into this application (or provided by
Azure) to the Security Rule section it supports, with live evidence pulled from the
database. Status values: Implemented, Provided by Azure, Partial.
This is a teaching map, not a compliance certification.
"""

CATEGORIES = (
    ("Administrative", "45 CFR 164.308: policies, people and procedures"),
    ("Physical", "45 CFR 164.310: buildings, devices and workstations"),
    ("Technical", "45 CFR 164.312: technology that protects ePHI"),
)


def evaluate(f):
    """f: dict of live facts (see app.hipaa_page). Returns a list of control dicts."""
    users = sum(f["users"].values())
    roles = ", ".join(f"{n} {r}" for r, n in sorted(f["users"].items())) or "none"
    t_ok = f["staff_current"] == f["staff_total"]
    c = []

    def add(cat, cite, title, how, status, evidence, cost):
        c.append(dict(category=cat, cite=cite, title=title, how=how, status=status, evidence=evidence, cost=cost))

    add("Administrative", "164.308(a)(1)(ii)(D)", "Information system activity review",
        "Security log screen: filters, break-glass list, and a bulk-access check (HAVING) that flags anyone who opened "
        f"{f['bulk_threshold']}+ different patient records.",
        "Implemented", f"{f['events']} events in the last {f['days']} days, {f['bulk_flags']} bulk-access flag(s)",
        "$0, built with SQL GROUP BY / HAVING")
    add("Administrative", "164.308(a)(3)", "Workforce clearance",
        "Rule C6: only direct-care staff with current CPR, HIPAA and wellness records can verify a visit.",
        "Implemented", "Enforced inside the attendance transaction", "$0, one rule in the app")
    add("Administrative", "164.308(a)(4) and 164.502(b)", "Minimum necessary access",
        "Billing sees names, CIN and authorizations only. Date of birth, address, phone, mobility and emergency "
        "contacts are masked on the server before the page is built.",
        "Implemented", f"Active users: {roles}", "$0, role check in Python")
    add("Administrative", "164.308(a)(5)(i)", "Security awareness training",
        "Staff screen shows each person's HIPAA training date; older than 365 days is flagged.",
        "Implemented" if t_ok else "Partial",
        f"{f['staff_current']} of {f['staff_total']} staff trained within 365 days",
        "$0 to track; training itself is a practice cost")
    add("Physical", "164.310(a)(1)", "Facility access controls",
        "The database runs in Microsoft's Azure datacenters, which control physical entry. The practice still owns "
        "its own office, screens and printers.",
        "Provided by Azure", "Shared responsibility model", "Included in the Azure SQL price")
    add("Physical", "164.310(d)(1)", "Device and media controls",
        "No patient data is stored on the web server or in files; all of it stays in Azure SQL. Staff laptops need "
        "screen lock and disk encryption.",
        "Partial", "Data stays in the database; workstation settings are a practice policy", "$0 (BitLocker / FileVault)")
    add("Technical", "164.312(a)(1)", "Access control",
        "Three roles (Admin, Billing, Clinical). Every page has an explicit allow-list, so a new page is denied "
        "by default and every denial is logged.",
        "Implemented", f"{f['denied']} denied attempt(s) in the last {f['days']} days", "$0, built into the app")
    add("Technical", "164.312(a)(2)(i)", "Unique user identification",
        "One account per person. Every log row stores the user name and role.",
        "Implemented", f"{users} active accounts", "$0")
    add("Technical", "164.312(a)(2)(ii)", "Emergency access procedure",
        f"Break-glass: a Billing user can unmask one patient for {f['bg_minutes']} minutes after typing a reason. "
        "The event is logged and flagged in red.",
        "Implemented", f"{f['break_glass']} break-glass event(s) in the last {f['days']} days", "$0")
    add("Technical", "164.312(a)(2)(iii)", "Automatic logoff",
        f"Sessions end after {f['session_minutes']} minutes without activity.",
        "Implemented", "Session cookie lifetime refreshed on every request", "$0, one Flask setting")
    add("Technical", "164.312(a)(2)(iv)", "Encryption at rest",
        "Azure SQL encrypts the database files with Transparent Data Encryption.",
        "Provided by Azure", "On by default for Azure SQL databases", "Included in the Azure SQL price")
    add("Technical", "164.312(b)", "Audit controls",
        "phi_access_log records who, what, which patient and when. An INSTEAD OF trigger blocks UPDATE and DELETE, "
        "and each change to a record is logged in the same transaction as the change.",
        "Implemented", f"{f['events']} events in the last {f['days']} days; trigger blocks edits", "$0, one table and one trigger")
    add("Technical", "164.312(c)(1)", "Integrity",
        "CHECK, UNIQUE and foreign-key constraints, COMMIT/ROLLBACK transactions, soft delete instead of DELETE.",
        "Implemented", "Rules C1-C7 plus constraints in schema_and_seed.sql", "$0")
    add("Technical", "164.312(d)", "Person or entity authentication",
        f"Salted PBKDF2-SHA256 password hashes. The account locks for {f['lock_minutes']} minutes after "
        f"{f['lock_after']} wrong passwords. Failed logins are logged.",
        "Implemented", f"{f['failed']} failed login event(s) in the last {f['days']} days", "$0")
    add("Technical", "164.312(e)(1)", "Transmission security",
        "App to database uses TLS (Encrypt=yes, certificate checked). Browser to app needs HTTPS, which is a "
        "hosting step for production (free certificate behind a reverse proxy).",
        "Partial", "Database link encrypted; local demo runs on http://127.0.0.1", "$0 with a free TLS certificate")
    return c


def summarize(controls):
    out = {"Implemented": 0, "Provided by Azure": 0, "Partial": 0}
    for x in controls:
        out[x["status"]] += 1
    out["total"] = len(controls)
    return out
