"""Every SQL statement the SADC app runs, in one place.

All statements use ? placeholders: user input is only ever passed as parameters,
never concatenated into the SQL text. The Architecture & SQL Mapping Brief quotes
these exact strings.
"""

# ---------------------------------------------------------------- dashboard
KPI_HEADLINE = """
SELECT COUNT(c.claim_id)                                              AS total_claims,
       COALESCE(SUM(c.billed_amount), 0)                              AS total_billed,
       COALESCE(SUM(c.paid_amount), 0)                                AS total_collected,
       COALESCE(SUM(CASE WHEN c.claim_status = 'Denied' THEN 1 ELSE 0 END), 0) AS denied_claims
FROM sadc.billing_claim AS c
"""

KPI_REVENUE_BY_PAYER = """
SELECT py.payer_name,
       COUNT(c.claim_id)                                              AS claims,
       SUM(c.billed_amount)                                           AS billed,
       SUM(c.paid_amount)                                             AS collected,
       ROUND(100.0 * SUM(CASE WHEN c.claim_status = 'Denied' THEN 1 ELSE 0 END)
             / COUNT(c.claim_id), 1)                                  AS denial_rate_pct
FROM sadc.billing_claim AS c
INNER JOIN sadc.prior_authorization AS pa ON pa.auth_id = c.auth_id
INNER JOIN sadc.payer AS py ON py.payer_id = pa.payer_id
GROUP BY py.payer_id, py.payer_name
HAVING COUNT(c.claim_id) > 0
ORDER BY SUM(c.billed_amount) DESC
"""

KPI_CLAIM_STATUS = """
SELECT c.claim_status,
       COUNT(*)            AS claims,
       SUM(c.billed_amount) AS billed,
       SUM(c.paid_amount)   AS collected
FROM sadc.billing_claim AS c
GROUP BY c.claim_status
ORDER BY COUNT(*) DESC
"""

KPI_AUTH_UTILIZATION = """
SELECT pa.auth_id, pa.auth_number, p.first_name, p.last_name, py.payer_name,
       pa.auth_status, pa.total_approved_units,
       COUNT(c.claim_id) AS units_used,
       ROUND(100.0 * COUNT(c.claim_id) / pa.total_approved_units, 1) AS utilization_pct
FROM sadc.prior_authorization AS pa
INNER JOIN sadc.participant AS p  ON p.participant_id = pa.participant_id
INNER JOIN sadc.payer AS py       ON py.payer_id = pa.payer_id
LEFT OUTER JOIN sadc.billing_claim AS c
       ON c.auth_id = pa.auth_id AND c.claim_status <> 'Denied'
WHERE pa.auth_status IN ('Active', 'Exhausted')
GROUP BY pa.auth_id, pa.auth_number, p.first_name, p.last_name, py.payer_name,
         pa.auth_status, pa.total_approved_units
HAVING 100.0 * COUNT(c.claim_id) / pa.total_approved_units >= 50
ORDER BY utilization_pct DESC
"""

KPI_HOURS_BY_MOBILITY = """
SELECT p.mobility_status,
       COUNT(a.attendance_id)                                          AS visits,
       ROUND(AVG(a.hours_attended), 2)                                 AS avg_hours,
       MIN(a.hours_attended)                                           AS min_hours,
       MAX(a.hours_attended)                                           AS max_hours,
       ROUND(100.0 * SUM(CASE WHEN a.billable_status = 1 THEN 1 ELSE 0 END)
             / COUNT(a.attendance_id), 1)                              AS billable_pct
FROM sadc.attendance_record AS a
INNER JOIN sadc.participant AS p ON p.participant_id = a.participant_id
WHERE a.hours_attended IS NOT NULL
GROUP BY p.mobility_status
HAVING COUNT(a.attendance_id) > 0
ORDER BY AVG(a.hours_attended) DESC
"""

KPI_UNBILLED_REVENUE = """
SELECT COUNT(a.attendance_id)               AS unbilled_visits,
       COALESCE(SUM(py.contracted_day_rate), 0) AS revenue_at_risk
FROM sadc.attendance_record AS a
LEFT OUTER JOIN sadc.billing_claim AS c ON c.attendance_id = a.attendance_id
LEFT OUTER JOIN sadc.prior_authorization AS pa
       ON pa.participant_id = a.participant_id
      AND a.service_date BETWEEN pa.effective_start_date AND pa.effective_end_date
      AND pa.auth_status = 'Active'
LEFT OUTER JOIN sadc.payer AS py ON py.payer_id = pa.payer_id
WHERE c.claim_id IS NULL AND a.billable_status = 1
"""

STAFF_CREDENTIAL_ALERTS = """
SELECT s.staff_id, s.staff_first_name, s.staff_last_name, s.job_role,
       s.cpr_expiration_date, s.hipaa_cert_date, s.wellness_clearance_date
FROM sadc.staff AS s
WHERE s.cpr_expiration_date < ?        -- :cpr_horizon  (today + 60 days)
   OR s.hipaa_cert_date <= ?           -- :hipaa_cutoff (today - 365 + 60 days)
   OR s.wellness_clearance_date <= ?   -- :wellness_cutoff
ORDER BY s.cpr_expiration_date
"""

# ----------------------------------------------------------- participants
PARTICIPANT_LIST = """
SELECT p.participant_id, p.cin_number, p.first_name, p.last_name, p.date_of_birth,
       p.mobility_status, p.phone_number, p.is_active,
       COUNT(a.attendance_id) AS visits
FROM sadc.participant AS p
LEFT OUTER JOIN sadc.attendance_record AS a ON a.participant_id = p.participant_id
WHERE (? = 1 OR p.is_active = 1)
  AND (p.last_name LIKE ? OR p.first_name LIKE ? OR p.cin_number LIKE ?)
GROUP BY p.participant_id, p.cin_number, p.first_name, p.last_name, p.date_of_birth,
         p.mobility_status, p.phone_number, p.is_active
ORDER BY p.last_name, p.first_name
"""

PARTICIPANT_GET = """
SELECT participant_id, cin_number, first_name, last_name, date_of_birth, gender,
       street_address, city, state, zip_code, phone_number, mobility_status, is_active
FROM sadc.participant WHERE participant_id = ?
"""

PARTICIPANT_INSERT = """
INSERT INTO sadc.participant (cin_number, first_name, last_name, date_of_birth, gender,
       street_address, city, state, zip_code, phone_number, mobility_status, is_active)
OUTPUT INSERTED.participant_id
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
"""

CONTACT_INSERT = """
INSERT INTO sadc.emergency_contact (participant_id, contact_first_name, contact_last_name,
       relationship_type, primary_phone, is_primary_contact)
VALUES (?, ?, ?, ?, ?, 1)
"""

PARTICIPANT_UPDATE = """
UPDATE sadc.participant
SET cin_number = ?, first_name = ?, last_name = ?, date_of_birth = ?, gender = ?,
    street_address = ?, city = ?, state = ?, zip_code = ?, phone_number = ?, mobility_status = ?
WHERE participant_id = ?
"""

PARTICIPANT_SET_ACTIVE = "UPDATE sadc.participant SET is_active = ? WHERE participant_id = ?"

PARTICIPANT_UNBILLED_COUNT = """
SELECT COUNT(*) AS n
FROM sadc.attendance_record AS a
LEFT OUTER JOIN sadc.billing_claim AS c ON c.attendance_id = a.attendance_id
WHERE a.participant_id = ? AND a.billable_status = 1 AND c.claim_id IS NULL
"""

CONTACTS_FOR_PARTICIPANT = """
SELECT contact_first_name, contact_last_name, relationship_type, primary_phone, is_primary_contact
FROM sadc.emergency_contact WHERE participant_id = ? ORDER BY is_primary_contact DESC
"""

AUTHS_FOR_PARTICIPANT = """
SELECT pa.auth_id, pa.auth_number, py.payer_name, pa.approved_days_per_week,
       pa.total_approved_units, pa.effective_start_date, pa.effective_end_date, pa.auth_status,
       COUNT(c.claim_id) AS units_used
FROM sadc.prior_authorization AS pa
INNER JOIN sadc.payer AS py ON py.payer_id = pa.payer_id
LEFT OUTER JOIN sadc.billing_claim AS c ON c.auth_id = pa.auth_id AND c.claim_status <> 'Denied'
WHERE pa.participant_id = ?
GROUP BY pa.auth_id, pa.auth_number, py.payer_name, pa.approved_days_per_week,
         pa.total_approved_units, pa.effective_start_date, pa.effective_end_date, pa.auth_status
ORDER BY pa.effective_start_date DESC
"""

# ----------------------------------------------------------------- payers
PAYER_LIST = """
SELECT py.payer_id, py.payer_name, py.plan_type, py.electronic_payer_id,
       py.contracted_day_rate, py.is_active,
       COUNT(pa.auth_id) AS authorizations
FROM sadc.payer AS py
LEFT OUTER JOIN sadc.prior_authorization AS pa ON pa.payer_id = py.payer_id
WHERE (? = 1 OR py.is_active = 1)
GROUP BY py.payer_id, py.payer_name, py.plan_type, py.electronic_payer_id,
         py.contracted_day_rate, py.is_active
ORDER BY py.payer_name
"""

PAYER_GET = """
SELECT payer_id, payer_name, plan_type, electronic_payer_id, contracted_day_rate, is_active
FROM sadc.payer WHERE payer_id = ?
"""

PAYER_INSERT = """
INSERT INTO sadc.payer (payer_name, plan_type, electronic_payer_id, contracted_day_rate, is_active)
VALUES (?, ?, ?, ?, 1)
"""

PAYER_UPDATE = """
UPDATE sadc.payer
SET payer_name = ?, plan_type = ?, electronic_payer_id = ?, contracted_day_rate = ?
WHERE payer_id = ?
"""

PAYER_SET_ACTIVE = "UPDATE sadc.payer SET is_active = ? WHERE payer_id = ?"

PAYER_ACTIVE_AUTH_COUNT = """
SELECT COUNT(*) AS n FROM sadc.prior_authorization WHERE payer_id = ? AND auth_status = 'Active'
"""

# ------------------------------------------------------------------ staff
STAFF_LIST = """
SELECT staff_id, staff_first_name, staff_last_name, job_role, hourly_rate,
       cpr_expiration_date, hipaa_cert_date, wellness_clearance_date, work_phone, email_address
FROM sadc.staff ORDER BY staff_last_name, staff_first_name
"""

STAFF_GET = """
SELECT staff_id, staff_first_name, staff_last_name, job_role,
       cpr_expiration_date, hipaa_cert_date, wellness_clearance_date
FROM sadc.staff WHERE staff_id = ?
"""

STAFF_OPTIONS = """
SELECT staff_id, staff_first_name, staff_last_name, job_role
FROM sadc.staff ORDER BY staff_last_name, staff_first_name
"""

# ------------------------------------------------------------- attendance
ATTENDANCE_LIST = """
SELECT a.attendance_id, a.service_date, p.first_name, p.last_name, a.check_in_time,
       a.check_out_time, a.hours_attended, a.billable_status,
       s.staff_first_name, s.staff_last_name, c.claim_id, c.claim_control_number
FROM sadc.attendance_record AS a
INNER JOIN sadc.participant AS p ON p.participant_id = a.participant_id
INNER JOIN sadc.staff AS s       ON s.staff_id = a.staff_id
LEFT OUTER JOIN sadc.billing_claim AS c ON c.attendance_id = a.attendance_id
WHERE (? = '' OR p.last_name LIKE ? OR p.first_name LIKE ?)
  AND a.service_date >= ?
ORDER BY a.service_date DESC, p.last_name
"""

ATTENDANCE_GET = """
SELECT a.attendance_id, a.participant_id, a.staff_id, a.service_date, a.check_in_time,
       a.check_out_time, a.hours_attended, a.billable_status,
       p.first_name, p.last_name, c.claim_id
FROM sadc.attendance_record AS a
INNER JOIN sadc.participant AS p ON p.participant_id = a.participant_id
LEFT OUTER JOIN sadc.billing_claim AS c ON c.attendance_id = a.attendance_id
WHERE a.attendance_id = ?
"""

ACTIVE_PARTICIPANT_OPTIONS = """
SELECT participant_id, first_name, last_name, cin_number
FROM sadc.participant WHERE is_active = 1 ORDER BY last_name, first_name
"""

PARTICIPANT_STATUS = "SELECT participant_id, is_active FROM sadc.participant WHERE participant_id = ?"

ATTENDANCE_EXISTS = """
SELECT attendance_id FROM sadc.attendance_record WHERE participant_id = ? AND service_date = ?
"""

ATTENDANCE_INSERT = """
INSERT INTO sadc.attendance_record (participant_id, staff_id, service_date, check_in_time,
       check_out_time, hours_attended, billable_status)
VALUES (?, ?, ?, ?, ?, ?, ?)
"""

ATTENDANCE_CHECKOUT = """
UPDATE sadc.attendance_record
SET check_out_time = ?, hours_attended = ?, billable_status = ?
WHERE attendance_id = ? AND check_out_time IS NULL
"""

# ----------------------------------------------------------------- claims
CLAIMS_MANIFEST = """
SELECT c.claim_id, c.claim_control_number, a.service_date, p.first_name, p.last_name,
       p.cin_number, py.payer_name, pa.auth_number, c.procedure_code,
       a.hours_attended, c.billed_amount, c.paid_amount, c.claim_status, c.billing_date
FROM sadc.billing_claim AS c
INNER JOIN sadc.attendance_record AS a     ON a.attendance_id = c.attendance_id
INNER JOIN sadc.participant AS p           ON p.participant_id = a.participant_id
INNER JOIN sadc.prior_authorization AS pa  ON pa.auth_id = c.auth_id
INNER JOIN sadc.payer AS py                ON py.payer_id = pa.payer_id
WHERE (? = '' OR c.claim_status = ?)
  AND (? = '' OR p.last_name LIKE ? OR p.first_name LIKE ? OR c.claim_control_number LIKE ?)
ORDER BY a.service_date DESC, p.last_name
"""

CLAIM_GET = """
SELECT c.claim_id, c.claim_control_number, c.billed_amount, c.paid_amount, c.claim_status,
       c.auth_id, a.service_date, p.first_name, p.last_name
FROM sadc.billing_claim AS c
INNER JOIN sadc.attendance_record AS a ON a.attendance_id = c.attendance_id
INNER JOIN sadc.participant AS p ON p.participant_id = a.participant_id
WHERE c.claim_id = ?
"""

UNBILLED_ATTENDANCE_OPTIONS = """
SELECT a.attendance_id, a.service_date, p.first_name, p.last_name, a.hours_attended
FROM sadc.attendance_record AS a
INNER JOIN sadc.participant AS p ON p.participant_id = a.participant_id
LEFT OUTER JOIN sadc.billing_claim AS c ON c.attendance_id = a.attendance_id
WHERE c.claim_id IS NULL
ORDER BY a.service_date DESC, p.last_name
"""

AUTH_OPTIONS = """
SELECT pa.auth_id, pa.auth_number, pa.auth_status, p.first_name, p.last_name, py.payer_name
FROM sadc.prior_authorization AS pa
INNER JOIN sadc.participant AS p ON p.participant_id = pa.participant_id
INNER JOIN sadc.payer AS py ON py.payer_id = pa.payer_id
ORDER BY p.last_name, pa.effective_start_date DESC
"""

# claim-generation workflow ------------------------------------------------
WF_ATTENDANCE = """
SELECT a.attendance_id, a.participant_id, a.service_date, a.billable_status, a.hours_attended,
       p.is_active AS participant_active, p.first_name, p.last_name
FROM sadc.attendance_record AS a
INNER JOIN sadc.participant AS p ON p.participant_id = a.participant_id
WHERE a.attendance_id = ?
"""

WF_ATTENDANCE_CLAIM = "SELECT claim_id FROM sadc.billing_claim WHERE attendance_id = ?"

# UPDLOCK/HOLDLOCK serializes two people generating claims on the same authorization.
WF_AUTH = """
SELECT pa.auth_id, pa.participant_id, pa.payer_id, pa.auth_number, pa.approved_days_per_week,
       pa.total_approved_units, pa.effective_start_date, pa.effective_end_date, pa.auth_status,
       py.contracted_day_rate, py.is_active AS payer_active, py.payer_name
FROM sadc.prior_authorization AS pa WITH (UPDLOCK, HOLDLOCK)
INNER JOIN sadc.payer AS py ON py.payer_id = pa.payer_id
WHERE pa.auth_id = ?
"""

WF_WEEK_COUNT = """
SELECT COUNT(*) AS n
FROM sadc.billing_claim AS c
INNER JOIN sadc.attendance_record AS a ON a.attendance_id = c.attendance_id
WHERE c.auth_id = ? AND a.service_date BETWEEN ? AND ?
"""

WF_TOTAL_COUNT = """
SELECT COUNT(*) AS n FROM sadc.billing_claim WHERE auth_id = ? AND claim_status <> 'Denied'
"""

WF_CLAIM_INSERT = """
INSERT INTO sadc.billing_claim (attendance_id, auth_id, claim_control_number, procedure_code,
       billed_amount, billing_date, claim_status, paid_amount)
VALUES (?, ?, ?, 'S5102', ?, ?, 'Submitted', 0.00)
"""

WF_AUTH_SET_STATUS = "UPDATE sadc.prior_authorization SET auth_status = ? WHERE auth_id = ?"

WF_CLAIM_ADJUDICATE = "UPDATE sadc.billing_claim SET claim_status = ?, paid_amount = ? WHERE claim_id = ?"

# staff credential check (rule C6)
WF_STAFF = """
SELECT staff_id, staff_first_name, staff_last_name, job_role, cpr_expiration_date,
       hipaa_cert_date, wellness_clearance_date
FROM sadc.staff WHERE staff_id = ?
"""

# ------------------------------------------------------------------ audit
AUDIT_UNBILLED_VISITS = """
SELECT a.attendance_id, a.service_date, p.first_name, p.last_name, a.hours_attended,
       pa.auth_number, pa.auth_status, py.payer_name, py.contracted_day_rate,
       CASE WHEN p.is_active = 0 THEN 'Participant inactive'
            WHEN pa.auth_id IS NULL THEN 'No active authorization on this date'
            ELSE 'Ready to bill' END AS blocker
FROM sadc.attendance_record AS a
INNER JOIN sadc.participant AS p ON p.participant_id = a.participant_id
LEFT OUTER JOIN sadc.billing_claim AS c ON c.attendance_id = a.attendance_id
LEFT OUTER JOIN sadc.prior_authorization AS pa
       ON pa.participant_id = a.participant_id
      AND a.service_date BETWEEN pa.effective_start_date AND pa.effective_end_date
      AND pa.auth_status = 'Active'
LEFT OUTER JOIN sadc.payer AS py ON py.payer_id = pa.payer_id
WHERE c.claim_id IS NULL AND a.billable_status = 1
ORDER BY a.service_date, p.last_name
"""

AUDIT_AUTH_CAPACITY = """
SELECT pa.auth_id, pa.auth_number, p.first_name, p.last_name, py.payer_name, pa.auth_status,
       pa.effective_end_date, pa.total_approved_units,
       COUNT(c.claim_id) AS units_used,
       pa.total_approved_units - COUNT(c.claim_id) AS units_left
FROM sadc.prior_authorization AS pa
INNER JOIN sadc.participant AS p ON p.participant_id = pa.participant_id
INNER JOIN sadc.payer AS py ON py.payer_id = pa.payer_id
LEFT OUTER JOIN sadc.billing_claim AS c ON c.auth_id = pa.auth_id AND c.claim_status <> 'Denied'
WHERE pa.auth_status = 'Active'
GROUP BY pa.auth_id, pa.auth_number, p.first_name, p.last_name, py.payer_name, pa.auth_status,
         pa.effective_end_date, pa.total_approved_units
ORDER BY pa.total_approved_units - COUNT(c.claim_id) DESC
"""

AUDIT_NO_RECENT_VISITS = """
SELECT p.participant_id, p.first_name, p.last_name, p.cin_number, p.mobility_status,
       MAX(a_all.service_date) AS last_visit
FROM sadc.participant AS p
LEFT OUTER JOIN sadc.attendance_record AS a
       ON a.participant_id = p.participant_id AND a.service_date >= ?
LEFT OUTER JOIN sadc.attendance_record AS a_all ON a_all.participant_id = p.participant_id
WHERE p.is_active = 1 AND a.attendance_id IS NULL
GROUP BY p.participant_id, p.first_name, p.last_name, p.cin_number, p.mobility_status
ORDER BY p.last_name
"""

AUDIT_IDLE_PAYERS = """
SELECT py.payer_id, py.payer_name, py.plan_type, py.is_active,
       COUNT(DISTINCT pa.auth_id) AS authorizations,
       COUNT(c.claim_id)          AS claims
FROM sadc.payer AS py
LEFT OUTER JOIN sadc.prior_authorization AS pa ON pa.payer_id = py.payer_id
LEFT OUTER JOIN sadc.billing_claim AS c ON c.auth_id = pa.auth_id
GROUP BY py.payer_id, py.payer_name, py.plan_type, py.is_active
HAVING COUNT(c.claim_id) = 0
ORDER BY py.payer_name
"""


# ------------------------------------------------- HIPAA: users and audit trail
USER_BY_NAME = """
SELECT user_id, username, display_name, user_role, password_hash, is_active, failed_attempts, locked_until
FROM sadc.app_user WHERE username = ?
"""

USER_FAIL_COUNT = """
UPDATE sadc.app_user SET failed_attempts = failed_attempts + 1 WHERE user_id = ?
"""

USER_FAIL_READ = """
SELECT failed_attempts FROM sadc.app_user WHERE user_id = ?
"""

USER_LOCK = """
UPDATE sadc.app_user SET locked_until = ?, failed_attempts = 0 WHERE user_id = ?
"""

USER_LOGIN_OK = """
UPDATE sadc.app_user SET failed_attempts = 0, locked_until = NULL, last_login = ? WHERE user_id = ?
"""

LOG_INSERT = """
INSERT INTO sadc.phi_access_log (user_id, username, user_role, action, entity_type, entity_id,
       participant_id, detail, is_break_glass, ip_address)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

# LEFT OUTER JOIN: rows that are not about a participant (logins, denied pages) must stay in the list
LOG_LIST = """
SELECT TOP (200) l.log_id, l.event_time, l.username, l.user_role, l.action, l.entity_type, l.detail,
       l.is_break_glass, l.ip_address, p.participant_id, p.first_name, p.last_name
FROM sadc.phi_access_log AS l
LEFT OUTER JOIN sadc.participant AS p ON p.participant_id = l.participant_id
WHERE l.event_time >= ?
  AND (? = '' OR l.action = ?)
  AND (? = 0 OR l.is_break_glass = 1)
ORDER BY l.log_id DESC
"""

LOG_KPIS = """
SELECT COUNT(*)                                                                AS events,
       COUNT(DISTINCT l.username)                                              AS users,
       COALESCE(SUM(CASE WHEN l.action = 'BREAK_GLASS' THEN 1 ELSE 0 END), 0)  AS break_glass,
       COALESCE(SUM(CASE WHEN l.action = 'DENIED' THEN 1 ELSE 0 END), 0)       AS denied,
       COALESCE(SUM(CASE WHEN l.action IN ('LOGIN_FAILED', 'LOCKOUT') THEN 1 ELSE 0 END), 0) AS failed_logins
FROM sadc.phi_access_log AS l
WHERE l.event_time >= ?
"""

LOG_BY_ACTION = """
SELECT l.action, COUNT(*) AS n
FROM sadc.phi_access_log AS l
WHERE l.event_time >= ?
GROUP BY l.action
HAVING COUNT(*) > 0
ORDER BY COUNT(*) DESC, l.action
"""

LOG_BY_USER = """
SELECT l.username, l.user_role, COUNT(*) AS events,
       COALESCE(SUM(CASE WHEN l.action = 'VIEW' THEN 1 ELSE 0 END), 0) AS views,
       COUNT(DISTINCT l.participant_id)                                AS participants_touched
FROM sadc.phi_access_log AS l
WHERE l.event_time >= ? AND l.user_role IS NOT NULL
GROUP BY l.username, l.user_role
ORDER BY COUNT(*) DESC
"""

# HAVING flags anyone who touched an unusually large number of different patient records
LOG_BULK_ACCESS = """
SELECT l.username, l.user_role, COUNT(DISTINCT l.participant_id) AS participants_touched, COUNT(*) AS events
FROM sadc.phi_access_log AS l
WHERE l.event_time >= ? AND l.participant_id IS NOT NULL
GROUP BY l.username, l.user_role
HAVING COUNT(DISTINCT l.participant_id) >= ?
ORDER BY COUNT(DISTINCT l.participant_id) DESC
"""

LOG_BREAK_GLASS = """
SELECT l.log_id, l.event_time, l.username, l.user_role, l.detail, p.first_name, p.last_name
FROM sadc.phi_access_log AS l
LEFT OUTER JOIN sadc.participant AS p ON p.participant_id = l.participant_id
WHERE l.action = 'BREAK_GLASS' AND l.event_time >= ?
ORDER BY l.log_id DESC
"""

HIPAA_TRAINING = """
SELECT COUNT(*) AS staff_total,
       COALESCE(SUM(CASE WHEN s.hipaa_cert_date > ? THEN 1 ELSE 0 END), 0) AS staff_current
FROM sadc.staff AS s
"""

USERS_BY_ROLE = """
SELECT u.user_role, COUNT(*) AS n
FROM sadc.app_user AS u
WHERE u.is_active = 1
GROUP BY u.user_role
"""
