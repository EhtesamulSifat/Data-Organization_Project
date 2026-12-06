/* ============================================================================
   IST 210 Phases 2 & 3 - Social Adult Day Care (SADC) Line-of-Business App
   schema_and_seed.sql  (T-SQL for Azure SQL Database)

   Updated Phase 1 schema: the same seven relations from the Phase 1 data
   dictionary (participant, emergency_contact, staff, payer, prior_authorization,
   attendance_record, billing_claim) plus the Phase 2 & 3 additions:
     * participant.is_active and payer.is_active  -> soft-delete / deactivation
     * supporting indexes on foreign-key columns
     * HIPAA technical safeguards: app_user (unique user ID + role + hashed
       password + lockout) and phi_access_log (append-only audit trail,
       protected by an INSTEAD OF trigger)
   Cross-table rules C1, C2, C4, C5, C6 and C7(billing_date) are enforced by the
   application's transactional logic (COMMIT / ROLLBACK, see app.py); everything
   a CHECK or UNIQUE constraint can express stays in the database (C1 stored
   flag, C3, C7).

   RUN: open a NEW QUERY on your database (not master) and execute the whole
   script. It is safe to re-run: it only drops and recreates objects in the
   [sadc] schema, so other tables in the database are never touched.
   ============================================================================ */
SET NOCOUNT ON;
GO

IF SCHEMA_ID('sadc') IS NULL EXEC('CREATE SCHEMA sadc');
GO

/* ---- 0. clean start (children first) ------------------------------------ */
DROP TABLE IF EXISTS sadc.phi_access_log;
DROP TABLE IF EXISTS sadc.app_user;
DROP TABLE IF EXISTS sadc.billing_claim;
DROP TABLE IF EXISTS sadc.attendance_record;
DROP TABLE IF EXISTS sadc.prior_authorization;
DROP TABLE IF EXISTS sadc.emergency_contact;
DROP TABLE IF EXISTS sadc.staff;
DROP TABLE IF EXISTS sadc.participant;
DROP TABLE IF EXISTS sadc.payer;
GO

/* ---- 1. tables ----------------------------------------------------------- */
CREATE TABLE sadc.payer (
    payer_id             INT IDENTITY(1,1) NOT NULL,
    payer_name           VARCHAR(100)  NOT NULL,
    plan_type            VARCHAR(25)   NOT NULL,
    electronic_payer_id  VARCHAR(20)   NOT NULL,
    contracted_day_rate  DECIMAL(8,2)  NOT NULL,
    is_active            BIT           NOT NULL CONSTRAINT DF_payer_active DEFAULT 1,
    CONSTRAINT PK_payer PRIMARY KEY (payer_id),
    CONSTRAINT UQ_payer_name UNIQUE (payer_name),
    CONSTRAINT CK_payer_type CHECK (plan_type IN ('MLTC','Medicaid FFS','Commercial','Dual Advantage')),
    CONSTRAINT CK_payer_rate CHECK (contracted_day_rate > 0.00)
);

CREATE TABLE sadc.participant (
    participant_id   INT IDENTITY(1,1) NOT NULL,
    cin_number       CHAR(8)       NOT NULL,
    first_name       VARCHAR(50)   NOT NULL,
    last_name        VARCHAR(50)   NOT NULL,
    date_of_birth    DATE          NOT NULL,
    gender           CHAR(1)       NOT NULL,
    street_address   VARCHAR(120)  NOT NULL,
    city             VARCHAR(50)   NOT NULL CONSTRAINT DF_participant_city  DEFAULT 'Jamaica',
    state            CHAR(2)       NOT NULL CONSTRAINT DF_participant_state DEFAULT 'NY',
    zip_code         VARCHAR(10)   NOT NULL,
    phone_number     VARCHAR(15)   NULL,
    mobility_status  VARCHAR(25)   NOT NULL,
    is_active        BIT           NOT NULL CONSTRAINT DF_participant_active DEFAULT 1,
    CONSTRAINT PK_participant PRIMARY KEY (participant_id),
    CONSTRAINT UQ_participant_cin UNIQUE (cin_number),
    CONSTRAINT CK_participant_cin CHECK (cin_number LIKE '[A-Z][A-Z][0-9][0-9][0-9][0-9][0-9][A-Z]'),
    CONSTRAINT CK_participant_gender CHECK (gender IN ('M','F','O')),
    CONSTRAINT CK_participant_zip CHECK (zip_code LIKE '[0-9][0-9][0-9][0-9][0-9]'
                                      OR zip_code LIKE '[0-9][0-9][0-9][0-9][0-9]-[0-9][0-9][0-9][0-9]'),
    CONSTRAINT CK_participant_mobility CHECK (mobility_status IN ('Ambulatory','Cane','Walker','Wheelchair'))
);

CREATE TABLE sadc.emergency_contact (
    contact_id          INT IDENTITY(1,1) NOT NULL,
    participant_id      INT          NOT NULL,
    contact_first_name  VARCHAR(50)  NOT NULL,
    contact_last_name   VARCHAR(50)  NOT NULL,
    relationship_type   VARCHAR(30)  NOT NULL,
    primary_phone       VARCHAR(15)  NOT NULL,
    is_primary_contact  BIT          NOT NULL CONSTRAINT DF_contact_primary DEFAULT 0,
    CONSTRAINT PK_emergency_contact PRIMARY KEY (contact_id),
    CONSTRAINT FK_contact_participant FOREIGN KEY (participant_id)
        REFERENCES sadc.participant(participant_id) ON DELETE CASCADE
);

CREATE TABLE sadc.staff (
    staff_id                 INT IDENTITY(1,1) NOT NULL,
    staff_first_name         VARCHAR(50)   NOT NULL,
    staff_last_name          VARCHAR(50)   NOT NULL,
    job_role                 VARCHAR(35)   NOT NULL,
    hourly_rate              DECIMAL(6,2)  NOT NULL,
    cpr_expiration_date      DATE          NOT NULL,
    hipaa_cert_date          DATE          NOT NULL,
    wellness_clearance_date  DATE          NOT NULL,
    work_phone               VARCHAR(15)   NOT NULL,
    email_address            VARCHAR(100)  NOT NULL,
    CONSTRAINT PK_staff PRIMARY KEY (staff_id),
    CONSTRAINT UQ_staff_email UNIQUE (email_address),
    CONSTRAINT CK_staff_role CHECK (job_role IN ('Floor Supervisor','Direct Care Aide',
                                                 'Billing Specialist','Intake Coordinator','Registered Nurse')),
    CONSTRAINT CK_staff_rate CHECK (hourly_rate > 0.00)
);

CREATE TABLE sadc.prior_authorization (
    auth_id                 INT IDENTITY(1,1) NOT NULL,
    participant_id          INT          NOT NULL,
    payer_id                INT          NOT NULL,
    auth_number             VARCHAR(40)  NOT NULL,
    approved_days_per_week  INT          NOT NULL,
    total_approved_units    INT          NOT NULL,
    effective_start_date    DATE         NOT NULL,
    effective_end_date      DATE         NOT NULL,
    auth_status             VARCHAR(20)  NOT NULL CONSTRAINT DF_auth_status DEFAULT 'Active',
    CONSTRAINT PK_prior_authorization PRIMARY KEY (auth_id),
    CONSTRAINT FK_auth_participant FOREIGN KEY (participant_id) REFERENCES sadc.participant(participant_id) ON DELETE NO ACTION,
    CONSTRAINT FK_auth_payer       FOREIGN KEY (payer_id)       REFERENCES sadc.payer(payer_id)             ON DELETE NO ACTION,
    CONSTRAINT UQ_auth_payer_number UNIQUE (payer_id, auth_number),
    CONSTRAINT CK_auth_days   CHECK (approved_days_per_week BETWEEN 1 AND 7),
    CONSTRAINT CK_auth_units  CHECK (total_approved_units > 0),
    CONSTRAINT CK_auth_dates  CHECK (effective_end_date >= effective_start_date),
    CONSTRAINT CK_auth_status CHECK (auth_status IN ('Active','Exhausted','Expired','Revoked'))
);

CREATE TABLE sadc.attendance_record (
    attendance_id    INT IDENTITY(1,1) NOT NULL,
    participant_id   INT           NOT NULL,
    staff_id         INT           NOT NULL,
    service_date     DATE          NOT NULL,
    check_in_time    TIME(0)       NOT NULL,
    check_out_time   TIME(0)       NULL,
    hours_attended   DECIMAL(4,2)  NULL,
    billable_status  BIT           NOT NULL CONSTRAINT DF_attendance_billable DEFAULT 0,
    CONSTRAINT PK_attendance_record PRIMARY KEY (attendance_id),
    CONSTRAINT FK_attendance_participant FOREIGN KEY (participant_id) REFERENCES sadc.participant(participant_id) ON DELETE NO ACTION,
    CONSTRAINT FK_attendance_staff       FOREIGN KEY (staff_id)       REFERENCES sadc.staff(staff_id)             ON DELETE NO ACTION,
    CONSTRAINT UQ_attendance_participant_date UNIQUE (participant_id, service_date),            -- C3 layer 1
    CONSTRAINT CK_attendance_hours    CHECK (hours_attended IS NULL OR hours_attended >= 0.00),
    CONSTRAINT CK_attendance_times    CHECK (check_out_time IS NULL OR check_out_time > check_in_time),   -- C7
    CONSTRAINT CK_attendance_billable CHECK (billable_status = 0 OR hours_attended >= 4.00)             -- C1
);

CREATE TABLE sadc.billing_claim (
    claim_id              INT IDENTITY(1,1) NOT NULL,
    attendance_id         INT           NOT NULL,
    auth_id               INT           NOT NULL,
    claim_control_number  VARCHAR(50)   NOT NULL,
    procedure_code        VARCHAR(10)   NOT NULL CONSTRAINT DF_claim_proc DEFAULT 'S5102',
    billed_amount         DECIMAL(8,2)  NOT NULL,
    billing_date          DATE          NOT NULL,
    claim_status          VARCHAR(20)   NOT NULL CONSTRAINT DF_claim_status DEFAULT 'Submitted',
    paid_amount           DECIMAL(8,2)  NOT NULL CONSTRAINT DF_claim_paid DEFAULT 0.00,
    CONSTRAINT PK_billing_claim PRIMARY KEY (claim_id),
    CONSTRAINT FK_claim_attendance FOREIGN KEY (attendance_id) REFERENCES sadc.attendance_record(attendance_id) ON DELETE NO ACTION,
    CONSTRAINT FK_claim_auth       FOREIGN KEY (auth_id)       REFERENCES sadc.prior_authorization(auth_id)     ON DELETE NO ACTION,
    CONSTRAINT UQ_claim_attendance UNIQUE (attendance_id),                                       -- C3 layer 2
    CONSTRAINT UQ_claim_control    UNIQUE (claim_control_number),
    CONSTRAINT CK_claim_billed CHECK (billed_amount > 0.00),
    CONSTRAINT CK_claim_paid   CHECK (paid_amount >= 0.00),
    CONSTRAINT CK_claim_status CHECK (claim_status IN ('Submitted','Paid','Denied','Appealed')),
    CONSTRAINT CK_claim_paid_status CHECK (claim_status <> 'Paid' OR paid_amount > 0.00)        -- C7
);
GO

/* ---- 1b. HIPAA safeguards: users, roles and the audit trail --------------- */
CREATE TABLE sadc.app_user (
    user_id          INT IDENTITY(1,1) NOT NULL,
    username         VARCHAR(50)  NOT NULL,
    display_name     VARCHAR(80)  NOT NULL,
    user_role        VARCHAR(10)  NOT NULL,
    password_hash    VARCHAR(255) NOT NULL,      -- salted PBKDF2-SHA256 hash, never the password
    is_active        BIT          NOT NULL CONSTRAINT DF_user_active DEFAULT 1,
    failed_attempts  INT          NOT NULL CONSTRAINT DF_user_fail DEFAULT 0,
    locked_until     DATETIME2(0) NULL,
    last_login       DATETIME2(0) NULL,
    CONSTRAINT PK_app_user PRIMARY KEY (user_id),
    CONSTRAINT UQ_app_user_name UNIQUE (username),
    CONSTRAINT CK_app_user_role CHECK (user_role IN ('Admin', 'Billing', 'Clinical')),
    CONSTRAINT CK_app_user_fail CHECK (failed_attempts >= 0)
);

CREATE TABLE sadc.phi_access_log (
    log_id          BIGINT IDENTITY(1,1) NOT NULL,
    event_time      DATETIME2(0) NOT NULL CONSTRAINT DF_log_time DEFAULT SYSUTCDATETIME(),
    user_id         INT          NULL,           -- NULL when the login name did not exist
    username        VARCHAR(50)  NOT NULL,       -- copy kept so the trail survives user changes
    user_role       VARCHAR(10)  NULL,
    action          VARCHAR(15)  NOT NULL,
    entity_type     VARCHAR(30)  NOT NULL,
    entity_id       INT          NULL,
    participant_id  INT          NULL,
    detail          VARCHAR(300) NULL,
    is_break_glass  BIT          NOT NULL CONSTRAINT DF_log_bg DEFAULT 0,
    ip_address      VARCHAR(45)  NULL,
    CONSTRAINT PK_phi_access_log PRIMARY KEY (log_id),
    CONSTRAINT FK_log_user FOREIGN KEY (user_id) REFERENCES sadc.app_user (user_id),
    CONSTRAINT FK_log_participant FOREIGN KEY (participant_id) REFERENCES sadc.participant (participant_id),
    CONSTRAINT CK_log_action CHECK (action IN ('LOGIN', 'LOGIN_FAILED', 'LOCKOUT', 'LOGOUT', 'VIEW', 'CREATE',
                                               'EDIT', 'DEACTIVATE', 'REACTIVATE', 'BREAK_GLASS', 'DENIED'))
);
CREATE INDEX IX_log_time        ON sadc.phi_access_log (event_time);
CREATE INDEX IX_log_user        ON sadc.phi_access_log (user_id, action);
CREATE INDEX IX_log_participant ON sadc.phi_access_log (participant_id);
GO

/* Tamper protection (HIPAA 164.312(b) audit controls): the log can be added to but never changed or deleted. */
CREATE TRIGGER sadc.trg_phi_log_append_only ON sadc.phi_access_log
INSTEAD OF UPDATE, DELETE
AS
BEGIN
    SET NOCOUNT ON;
    THROW 51000, 'phi_access_log is append-only: audit rows cannot be changed or deleted.', 1;
END;
GO

/* ---- 2. indexes on foreign-key / filter columns (used in the execution-plan review) ---- */
CREATE INDEX IX_auth_participant    ON sadc.prior_authorization (participant_id);
CREATE INDEX IX_auth_payer          ON sadc.prior_authorization (payer_id);
CREATE INDEX IX_attendance_staff    ON sadc.attendance_record (staff_id);
CREATE INDEX IX_attendance_date     ON sadc.attendance_record (service_date);
CREATE INDEX IX_claim_auth          ON sadc.billing_claim (auth_id, claim_status);
CREATE INDEX IX_contact_participant ON sadc.emergency_contact (participant_id);
-- Phase 1 rule: at most one primary contact per participant (filtered unique index, no trigger needed)
CREATE UNIQUE INDEX UX_contact_one_primary ON sadc.emergency_contact (participant_id) WHERE is_primary_contact = 1;
GO

/* ---- 3. seed data (identity values restart at 1 after the drop/create above) ---- */
-- payer (10 rows)
INSERT INTO sadc.payer (payer_name, plan_type, electronic_payer_id, contracted_day_rate, is_active) VALUES
    ('Healthfirst MLTC', 'MLTC', 'HF0013265', 98.5, 1),
    ('Centers Plan for Healthy Living (CPHL)', 'MLTC', 'CPHL80814', 105.0, 1),
    ('Anthem BCBS HealthPlus', 'MLTC', 'ABHP77030', 92.75, 1),
    ('Senior Whole Health', 'MLTC', 'SWH120004', 101.25, 1),
    ('Hamaspik Choice', 'MLTC', 'HMC245312', 96.0, 1),
    ('Medicaid Fee-for-Service', 'Medicaid FFS', 'NYMED0001', 88.0, 1),
    ('Fidelis Care MLTC', 'MLTC', 'FID11315', 99.4, 1),
    ('VNS Health Total', 'MLTC', 'VNS131550', 103.1, 1),
    ('MetroPlus Health Plan', 'MLTC', 'MPL138890', 94.3, 1),
    ('Elderplan Advantage', 'Dual Advantage', 'ELD110240', 97.8, 1);

-- participant (12 rows; the last one is discharged / inactive)
INSERT INTO sadc.participant (cin_number, first_name, last_name, date_of_birth, gender, street_address, city, state, zip_code, phone_number, mobility_status, is_active) VALUES
    ('AB12345C', 'Marjorie', 'Campbell', '1941-03-14', 'F', '148-22 Liberty Ave', 'Jamaica', 'NY', '11435', '718-555-0101', 'Ambulatory', 1),
    ('CD23456D', 'Winston', 'Thompson', '1938-07-02', 'M', '90-15 Merrick Blvd', 'Jamaica', 'NY', '11432', '718-555-0102', 'Cane', 1),
    ('EF34567E', 'Lucille', 'Henry', '1944-11-21', 'F', '89-04 164th St', 'Jamaica', 'NY', '11432', NULL, 'Walker', 1),
    ('GH45678F', 'Rafael', 'Mendoza', '1940-01-30', 'M', '107-33 Sutphin Blvd', 'Jamaica', 'NY', '11435', '718-555-0104', 'Wheelchair', 1),
    ('JK56789G', 'Savitri', 'Persaud', '1942-05-09', 'F', '143-10 Hillside Ave', 'Jamaica', 'NY', '11435', '718-555-0105', 'Ambulatory', 1),
    ('LM67890H', 'Clement', 'Rowe', '1939-09-17', 'M', '170-04 Jamaica Ave', 'Jamaica', 'NY', '11432', NULL, 'Walker', 1),
    ('NP78901J', 'Hyacinth', 'Brown', '1943-02-25', 'F', '88-20 Parsons Blvd', 'Jamaica', 'NY', '11432', '718-555-0107', 'Cane', 1),
    ('QR89012K', 'Ahmed', 'Rahman', '1946-12-04', 'M', '150-26 89th Ave', 'Jamaica', 'NY', '11432', '718-555-0108', 'Ambulatory', 1),
    ('ST90123L', 'Beatrice', 'Sinclair', '1937-06-18', 'F', '109-15 Guy R Brewer Blvd', 'Jamaica', 'NY', '11433', '718-555-0109', 'Wheelchair', 1),
    ('UV01234M', 'Dennis', 'Alleyne', '1945-08-12', 'M', '119-40 Merrick Blvd', 'Jamaica', 'NY', '11434', NULL, 'Cane', 1),
    ('WX12345N', 'Gloria', 'Fernandez', '1941-10-29', 'F', '92-10 168th St', 'Jamaica', 'NY', '11433', '718-555-0111', 'Walker', 1),
    ('YZ23456P', 'Eustace', 'Morgan', '1936-04-07', 'M', '104-02 Sutphin Blvd', 'Jamaica', 'NY', '11435', '718-555-0112', 'Cane', 0);

-- emergency_contact
INSERT INTO sadc.emergency_contact (participant_id, contact_first_name, contact_last_name, relationship_type, primary_phone, is_primary_contact) VALUES
    (1, 'Denise', 'Campbell', 'Daughter', '917-555-0201', 1),
    (2, 'Marcus', 'Thompson', 'Son', '917-555-0202', 1),
    (2, 'Joyce', 'Thompson', 'Daughter', '917-555-0212', 0),
    (3, 'Paulette', 'Henry-Grant', 'Daughter', '646-555-0203', 1),
    (4, 'Elena', 'Mendoza', 'Spouse', '718-555-0204', 1),
    (5, 'Ravi', 'Persaud', 'Son', '347-555-0205', 1),
    (6, 'Tanya', 'Rowe', 'Granddaughter', '917-555-0206', 1),
    (6, 'Leon', 'Rowe', 'Son', '917-555-0216', 0),
    (7, 'Carlton', 'Brown', 'Son', '646-555-0207', 1),
    (8, 'Nadia', 'Rahman', 'Daughter', '347-555-0208', 1),
    (9, 'Keisha', 'Sinclair', 'Niece', '917-555-0209', 1),
    (10, 'Marva', 'Alleyne', 'Spouse', '718-555-0210', 1),
    (11, 'Luis', 'Fernandez', 'Son', '646-555-0211', 1),
    (12, 'Andre', 'Morgan', 'Son', '917-555-0213', 1);

-- staff (12 rows). #9 has an expired CPR card and #10 an expired HIPAA training, #11/#12 are not direct-care roles: used to demo rule C6
INSERT INTO sadc.staff (staff_first_name, staff_last_name, job_role, hourly_rate, cpr_expiration_date, hipaa_cert_date, wellness_clearance_date, work_phone, email_address) VALUES
    ('Dolores', 'Whitfield', 'Floor Supervisor', 28.5, '2027-05-31', '2026-03-10', '2026-02-12', '718-555-0301', 'd.whitfield@jamaicasadc.example'),
    ('Reginald', 'Ocampo', 'Floor Supervisor', 27.75, '2027-03-15', '2026-04-02', '2026-02-20', '718-555-0302', 'r.ocampo@jamaicasadc.example'),
    ('Tamika', 'Brathwaite', 'Direct Care Aide', 19.25, '2027-02-28', '2026-03-18', '2026-03-01', '718-555-0303', 't.brathwaite@jamaicasadc.example'),
    ('Joseph', 'Persaud', 'Direct Care Aide', 18.9, '2027-06-30', '2026-05-06', '2026-04-14', '718-555-0304', 'j.persaud@jamaicasadc.example'),
    ('Anita', 'Ramdeen', 'Direct Care Aide', 19.0, '2027-01-20', '2026-03-25', '2026-03-09', '718-555-0305', 'a.ramdeen@jamaicasadc.example'),
    ('Winston', 'Clarke', 'Direct Care Aide', 18.75, '2026-12-15', '2026-04-19', '2026-02-27', '718-555-0306', 'w.clarke@jamaicasadc.example'),
    ('Grace', 'Okonkwo', 'Registered Nurse', 48.0, '2027-04-12', '2026-02-24', '2026-01-30', '718-555-0307', 'g.okonkwo@jamaicasadc.example'),
    ('Patricia', 'Delgado', 'Registered Nurse', 46.5, '2027-08-01', '2026-06-01', '2026-05-11', '718-555-0308', 'p.delgado@jamaicasadc.example'),
    ('Samuel', 'Greene', 'Direct Care Aide', 18.5, '2026-06-30', '2026-03-30', '2026-03-16', '718-555-0309', 's.greene@jamaicasadc.example'),
    ('Linda', 'Fong', 'Direct Care Aide', 19.1, '2027-03-01', '2025-09-15', '2026-02-02', '718-555-0310', 'l.fong@jamaicasadc.example'),
    ('Marcus', 'Bell', 'Billing Specialist', 26.0, '2027-01-31', '2026-05-20', '2026-04-28', '718-555-0311', 'm.bell@jamaicasadc.example'),
    ('Yolanda', 'Reyes', 'Intake Coordinator', 24.5, '2027-02-14', '2026-06-10', '2026-05-02', '718-555-0312', 'y.reyes@jamaicasadc.example');

-- prior_authorization (14 rows)
INSERT INTO sadc.prior_authorization (participant_id, payer_id, auth_number, approved_days_per_week, total_approved_units, effective_start_date, effective_end_date, auth_status) VALUES
    (1, 1, 'HF-2026-100231', 5, 120, '2026-09-01', '2027-02-28', 'Active'),
    (2, 2, 'CP-2026-044120', 3, 70, '2026-09-01', '2027-02-28', 'Active'),
    (3, 3, 'AB-2026-000871', 4, 80, '2026-09-01', '2027-02-28', 'Active'),
    (4, 4, 'SW-2026-310552', 5, 100, '2026-09-01', '2027-02-28', 'Active'),
    (5, 5, 'HC-2026-075519', 2, 40, '2026-09-01', '2027-02-28', 'Active'),
    (6, 1, 'HF-2026-100877', 3, 8, '2026-09-01', '2027-02-28', 'Active'),
    (7, 6, 'FF-2026-900114', 5, 6, '2026-09-01', '2027-02-28', 'Exhausted'),
    (8, 7, 'FC-2026-558204', 4, 90, '2026-09-01', '2027-02-28', 'Active'),
    (9, 8, 'VN-2026-221907', 3, 60, '2026-09-01', '2027-02-28', 'Active'),
    (10, 9, 'MP-2026-640318', 5, 100, '2026-07-01', '2026-12-31', 'Revoked'),
    (11, 10, 'EA-2026-118452', 3, 60, '2026-09-01', '2027-02-28', 'Active'),
    (12, 2, 'CP-2026-031007', 2, 40, '2026-03-01', '2026-10-31', 'Expired'),
    (3, 3, 'AB-2026-000114', 4, 60, '2026-03-01', '2026-08-31', 'Expired'),
    (2, 2, 'CP-2026-020331', 3, 60, '2026-03-01', '2026-08-31', 'Expired');

-- attendance_record (163 rows)
INSERT INTO sadc.attendance_record (participant_id, staff_id, service_date, check_in_time, check_out_time, hours_attended, billable_status) VALUES
    (1, 5, '2026-10-26', '08:45:00', '13:05:00', 4.33, 1),
    (2, 3, '2026-10-26', '08:45:00', '13:06:00', 4.35, 1),
    (3, 7, '2026-10-26', '09:40:00', '14:56:00', 5.27, 1),
    (4, 8, '2026-10-26', '08:30:00', '14:53:00', 6.38, 1),
    (5, 8, '2026-10-26', '08:30:00', '14:02:00', 5.53, 1),
    (6, 5, '2026-10-26', '08:30:00', '13:46:00', 5.27, 1),
    (7, 5, '2026-10-26', '08:00:00', '13:57:00', 5.95, 1),
    (9, 7, '2026-10-26', '09:20:00', '13:55:00', 4.58, 1),
    (10, 6, '2026-10-26', '08:30:00', '13:29:00', 4.98, 1),
    (12, 3, '2026-10-26', '08:45:00', '14:41:00', 5.93, 1),
    (1, 2, '2026-10-27', '08:00:00', '14:18:00', 6.3, 1),
    (4, 2, '2026-10-27', '08:45:00', '15:19:00', 6.57, 1),
    (7, 8, '2026-10-27', '08:30:00', '13:18:00', 4.8, 1),
    (8, 1, '2026-10-27', '09:00:00', '13:54:00', 4.9, 1),
    (10, 6, '2026-10-27', '08:15:00', '14:25:00', 6.17, 1),
    (12, 4, '2026-10-27', '08:30:00', '13:57:00', 5.45, 1),
    (1, 2, '2026-10-28', '08:45:00', '14:27:00', 5.7, 1),
    (2, 1, '2026-10-28', '09:40:00', '16:02:00', 6.37, 1),
    (3, 1, '2026-10-28', '08:45:00', '13:37:00', 4.87, 1),
    (4, 1, '2026-10-28', '09:20:00', '15:33:00', 6.22, 1),
    (5, 2, '2026-10-28', '08:15:00', '14:08:00', 5.88, 1),
    (6, 7, '2026-10-28', '08:00:00', '12:58:00', 4.97, 1),
    (7, 6, '2026-10-28', '08:00:00', '11:02:00', 3.03, 0),
    (8, 8, '2026-10-28', '08:45:00', '14:20:00', 5.58, 1),
    (9, 8, '2026-10-28', '09:00:00', '14:31:00', 5.52, 1),
    (11, 3, '2026-10-28', '09:20:00', '15:39:00', 6.32, 1),
    (1, 5, '2026-10-29', '08:30:00', '13:04:00', 4.57, 1),
    (3, 4, '2026-10-29', '08:15:00', '13:15:00', 5.0, 1),
    (4, 5, '2026-10-29', '09:00:00', '15:10:00', 6.17, 1),
    (7, 1, '2026-10-29', '08:45:00', '13:36:00', 4.85, 1),
    (8, 6, '2026-10-29', '08:15:00', '14:23:00', 6.13, 1),
    (10, 1, '2026-10-29', '08:00:00', '12:35:00', 4.58, 1),
    (2, 6, '2026-10-30', '08:45:00', '14:57:00', 6.2, 1),
    (4, 6, '2026-10-30', '08:45:00', '15:21:00', 6.6, 1),
    (6, 6, '2026-10-30', '08:45:00', '15:09:00', 6.4, 1),
    (7, 3, '2026-10-30', '08:45:00', '14:50:00', 6.08, 1),
    (8, 2, '2026-10-30', '09:20:00', '13:49:00', 4.48, 1),
    (9, 2, '2026-10-30', '08:00:00', '13:38:00', 5.63, 1),
    (10, 4, '2026-10-30', '08:15:00', '13:22:00', 5.12, 1),
    (1, 1, '2026-11-02', '08:30:00', '12:48:00', 4.3, 1),
    (2, 3, '2026-11-02', '08:00:00', '11:23:00', 3.38, 0),
    (3, 1, '2026-11-02', '08:45:00', '15:05:00', 6.33, 1),
    (4, 6, '2026-11-02', '08:30:00', '14:39:00', 6.15, 1),
    (6, 1, '2026-11-02', '09:20:00', '15:19:00', 5.98, 1),
    (9, 6, '2026-11-02', '08:00:00', '13:25:00', 5.42, 1),
    (10, 4, '2026-11-02', '08:30:00', '15:05:00', 6.58, 1),
    (1, 3, '2026-11-03', '08:45:00', '14:39:00', 5.9, 1),
    (3, 6, '2026-11-03', '08:30:00', '14:30:00', 6.0, 1),
    (4, 8, '2026-11-03', '08:15:00', '13:31:00', 5.27, 1),
    (7, 5, '2026-11-03', '08:30:00', '13:02:00', 4.53, 1),
    (10, 1, '2026-11-03', '08:15:00', '13:37:00', 5.37, 1),
    (1, 3, '2026-11-04', '08:15:00', '12:46:00', 4.52, 1),
    (2, 1, '2026-11-04', '09:40:00', '14:59:00', 5.32, 1),
    (3, 4, '2026-11-04', '08:15:00', '13:22:00', 5.12, 1),
    (4, 3, '2026-11-04', '08:00:00', '14:24:00', 6.4, 1),
    (5, 3, '2026-11-04', '09:00:00', '13:27:00', 4.45, 1),
    (6, 5, '2026-11-04', '08:00:00', '14:24:00', 6.4, 1),
    (7, 4, '2026-11-04', '08:45:00', '15:23:00', 6.63, 1),
    (8, 7, '2026-11-04', '08:45:00', '13:28:00', 4.72, 1),
    (9, 1, '2026-11-04', '08:15:00', '12:33:00', 4.3, 1),
    (10, 4, '2026-11-04', '08:00:00', '14:35:00', 6.58, 1),
    (1, 3, '2026-11-05', '08:45:00', '15:20:00', 6.58, 1),
    (3, 1, '2026-11-05', '08:45:00', '14:18:00', 5.55, 1),
    (4, 4, '2026-11-05', '08:15:00', '13:43:00', 5.47, 1),
    (7, 7, '2026-11-05', '09:40:00', '14:41:00', 5.02, 1),
    (8, 6, '2026-11-05', '09:00:00', '14:44:00', 5.73, 1),
    (1, 1, '2026-11-06', '08:15:00', '13:00:00', 4.75, 1),
    (2, 6, '2026-11-06', '08:45:00', '14:54:00', 6.15, 1),
    (4, 3, '2026-11-06', '08:45:00', '14:51:00', 6.1, 1),
    (6, 5, '2026-11-06', '08:45:00', '15:03:00', 6.3, 1),
    (7, 7, '2026-11-06', '08:45:00', '13:29:00', 4.73, 1),
    (8, 7, '2026-11-06', '08:00:00', '12:18:00', 4.3, 1),
    (9, 3, '2026-11-06', '08:30:00', '14:15:00', 5.75, 1),
    (10, 4, '2026-11-06', '08:30:00', '14:19:00', 5.82, 1),
    (1, 7, '2026-11-09', '08:30:00', '15:07:00', 6.62, 1),
    (2, 5, '2026-11-09', '08:30:00', '13:47:00', 5.28, 1),
    (3, 8, '2026-11-09', '08:15:00', '13:14:00', 4.98, 1),
    (4, 6, '2026-11-09', '08:00:00', '14:19:00', 6.32, 1),
    (5, 2, '2026-11-09', '08:00:00', '12:41:00', 4.68, 1),
    (6, 1, '2026-11-09', '08:15:00', '12:39:00', 4.4, 1),
    (7, 5, '2026-11-09', '08:30:00', '11:59:00', 3.48, 0),
    (9, 5, '2026-11-09', '09:20:00', '15:41:00', 6.35, 1),
    (10, 2, '2026-11-09', '08:00:00', '12:37:00', 4.62, 1),
    (1, 1, '2026-11-10', '08:00:00', '14:39:00', 6.65, 1),
    (3, 8, '2026-11-10', '08:00:00', '12:24:00', 4.4, 1),
    (7, 3, '2026-11-10', '09:00:00', '13:25:00', 4.42, 1),
    (8, 8, '2026-11-10', '09:00:00', '14:31:00', 5.52, 1),
    (10, 2, '2026-11-10', '08:45:00', '12:09:00', 3.4, 0),
    (1, 3, '2026-11-11', '08:30:00', '15:05:00', 6.58, 1),
    (2, 2, '2026-11-11', '08:15:00', '14:38:00', 6.38, 1),
    (3, 5, '2026-11-11', '08:00:00', '12:46:00', 4.77, 1),
    (4, 2, '2026-11-11', '08:45:00', '13:10:00', 4.42, 1),
    (5, 2, '2026-11-11', '08:45:00', '14:30:00', 5.75, 1),
    (7, 5, '2026-11-11', '08:45:00', '14:34:00', 5.82, 1),
    (8, 1, '2026-11-11', '09:00:00', '12:23:00', 3.38, 0),
    (9, 7, '2026-11-11', '08:45:00', '11:58:00', 3.22, 0),
    (10, 4, '2026-11-11', '09:40:00', '14:16:00', 4.6, 1),
    (3, 7, '2026-11-12', '09:20:00', '13:52:00', 4.53, 1),
    (4, 5, '2026-11-12', '08:30:00', '13:18:00', 4.8, 1),
    (7, 2, '2026-11-12', '08:45:00', '15:19:00', 6.57, 1),
    (8, 7, '2026-11-12', '08:45:00', '14:01:00', 5.27, 1),
    (10, 5, '2026-11-12', '08:30:00', '13:41:00', 5.18, 1),
    (1, 7, '2026-11-13', '09:00:00', '15:15:00', 6.25, 1),
    (2, 1, '2026-11-13', '08:45:00', '13:58:00', 5.22, 1),
    (4, 2, '2026-11-13', '08:30:00', '13:23:00', 4.88, 1),
    (5, 1, '2026-11-13', '09:00:00', '13:57:00', 4.95, 1),
    (6, 3, '2026-11-13', '09:40:00', '14:35:00', 4.92, 1),
    (7, 8, '2026-11-13', '08:45:00', '14:53:00', 6.13, 1),
    (8, 3, '2026-11-13', '08:45:00', '14:12:00', 5.45, 1),
    (9, 3, '2026-11-13', '09:20:00', '15:25:00', 6.08, 1),
    (10, 4, '2026-11-13', '08:00:00', '14:21:00', 6.35, 1),
    (2, 8, '2026-11-16', '09:20:00', '11:41:00', 2.35, 0),
    (3, 8, '2026-11-16', '09:00:00', '14:04:00', 5.07, 1),
    (4, 5, '2026-11-16', '08:00:00', '14:23:00', 6.38, 1),
    (5, 6, '2026-11-16', '08:15:00', '14:24:00', 6.15, 1),
    (6, 8, '2026-11-16', '08:30:00', '15:03:00', 6.55, 1),
    (7, 4, '2026-11-16', '09:40:00', '12:38:00', 2.97, 0),
    (10, 6, '2026-11-16', '09:00:00', '14:08:00', 5.13, 1),
    (1, 1, '2026-11-17', '08:00:00', '14:27:00', 6.45, 1),
    (3, 5, '2026-11-17', '08:15:00', '14:38:00', 6.38, 1),
    (4, 3, '2026-11-17', '09:20:00', '15:16:00', 5.93, 1),
    (8, 5, '2026-11-17', '08:00:00', '12:23:00', 4.38, 1),
    (10, 3, '2026-11-17', '09:20:00', '13:37:00', 4.28, 1),
    (1, 7, '2026-11-18', '08:30:00', '14:09:00', 5.65, 1),
    (2, 2, '2026-11-18', '08:00:00', '11:12:00', 3.2, 0),
    (3, 5, '2026-11-18', '09:40:00', '15:05:00', 5.42, 1),
    (4, 7, '2026-11-18', '08:15:00', '13:44:00', 5.48, 1),
    (5, 1, '2026-11-18', '08:15:00', '13:14:00', 4.98, 1),
    (6, 5, '2026-11-18', '08:45:00', '13:45:00', 5.0, 1),
    (7, 8, '2026-11-18', '08:00:00', '14:27:00', 6.45, 1),
    (8, 5, '2026-11-18', '09:20:00', '14:52:00', 5.53, 1),
    (9, 2, '2026-11-18', '08:45:00', '11:36:00', 2.85, 0),
    (10, 3, '2026-11-18', '08:15:00', '14:35:00', 6.33, 1),
    (1, 8, '2026-11-19', '09:00:00', '15:18:00', 6.3, 1),
    (3, 2, '2026-11-19', '08:00:00', '14:10:00', 6.17, 1),
    (4, 1, '2026-11-19', '08:15:00', '10:59:00', 2.73, 0),
    (7, 5, '2026-11-19', '09:00:00', '13:23:00', 4.38, 1),
    (10, 6, '2026-11-19', '08:30:00', '14:29:00', 5.98, 1),
    (1, 2, '2026-11-20', '09:00:00', '15:06:00', 6.1, 1),
    (2, 5, '2026-11-20', '08:30:00', '14:53:00', 6.38, 1),
    (4, 7, '2026-11-20', '09:40:00', '16:02:00', 6.37, 1),
    (5, 7, '2026-11-20', '08:45:00', '14:04:00', 5.32, 1),
    (6, 1, '2026-11-20', '08:30:00', '14:22:00', 5.87, 1),
    (7, 5, '2026-11-20', '08:45:00', '14:52:00', 6.12, 1),
    (8, 3, '2026-11-20', '09:40:00', '14:03:00', 4.38, 1),
    (10, 5, '2026-11-20', '08:30:00', '14:06:00', 5.6, 1),
    (1, 4, '2026-11-23', '08:30:00', '14:17:00', 5.78, 1),
    (2, 2, '2026-11-23', '08:45:00', '11:29:00', 2.73, 0),
    (3, 7, '2026-11-23', '08:45:00', '15:24:00', 6.65, 1),
    (4, 6, '2026-11-23', '08:30:00', '13:29:00', 4.98, 1),
    (5, 7, '2026-11-23', '08:30:00', '14:47:00', 6.28, 1),
    (6, 7, '2026-11-23', '09:00:00', '11:26:00', 2.43, 0),
    (9, 2, '2026-11-23', '08:45:00', '11:15:00', 2.5, 0),
    (10, 7, '2026-11-23', '09:00:00', '11:28:00', 2.47, 0),
    (1, 2, '2026-11-24', '08:45:00', '13:31:00', 4.77, 1),
    (3, 5, '2026-11-24', '09:00:00', '13:51:00', 4.85, 1),
    (4, 7, '2026-11-24', '09:00:00', '13:27:00', 4.45, 1),
    (8, 1, '2026-11-24', '08:30:00', '14:54:00', 6.4, 1),
    (2, 1, '2026-11-25', '08:15:00', '12:42:00', 4.45, 1),
    (3, 7, '2026-11-25', '08:00:00', '13:47:00', 5.78, 1),
    (4, 8, '2026-11-25', '08:45:00', '13:08:00', 4.38, 1),
    (8, 2, '2026-11-25', '09:40:00', '15:31:00', 5.85, 1),
    (10, 6, '2026-11-25', '08:00:00', '13:59:00', 5.98, 1);

-- billing_claim (86 rows)
INSERT INTO sadc.billing_claim (attendance_id, auth_id, claim_control_number, procedure_code, billed_amount, billing_date, claim_status, paid_amount) VALUES
    (1, 1, 'CLM-20261026-0001', 'S5102', 98.5, '2026-10-29', 'Paid', 98.5),
    (2, 2, 'CLM-20261026-0002', 'S5102', 105.0, '2026-10-29', 'Paid', 105.0),
    (3, 3, 'CLM-20261026-0003', 'S5102', 92.75, '2026-11-02', 'Paid', 92.75),
    (4, 4, 'CLM-20261026-0004', 'S5102', 101.25, '2026-11-03', 'Submitted', 0.0),
    (5, 5, 'CLM-20261026-0005', 'S5102', 96.0, '2026-11-01', 'Paid', 96.0),
    (6, 6, 'CLM-20261026-0006', 'S5102', 98.5, '2026-10-30', 'Denied', 0.0),
    (7, 7, 'CLM-20261026-0007', 'S5102', 88.0, '2026-10-30', 'Paid', 84.0),
    (8, 9, 'CLM-20261026-0008', 'S5102', 103.1, '2026-11-04', 'Appealed', 0.0),
    (10, 12, 'CLM-20261026-0010', 'S5102', 105.0, '2026-11-04', 'Paid', 105.0),
    (11, 1, 'CLM-20261027-0011', 'S5102', 98.5, '2026-11-03', 'Paid', 98.5),
    (12, 4, 'CLM-20261027-0012', 'S5102', 101.25, '2026-11-02', 'Paid', 101.25),
    (13, 7, 'CLM-20261027-0013', 'S5102', 88.0, '2026-11-01', 'Paid', 88.0),
    (14, 8, 'CLM-20261027-0014', 'S5102', 99.4, '2026-11-02', 'Paid', 99.4),
    (16, 12, 'CLM-20261027-0016', 'S5102', 105.0, '2026-10-31', 'Submitted', 0.0),
    (17, 1, 'CLM-20261028-0017', 'S5102', 98.5, '2026-11-02', 'Paid', 98.5),
    (18, 2, 'CLM-20261028-0018', 'S5102', 105.0, '2026-11-03', 'Denied', 0.0),
    (19, 3, 'CLM-20261028-0019', 'S5102', 92.75, '2026-11-03', 'Paid', 92.75),
    (20, 4, 'CLM-20261028-0020', 'S5102', 101.25, '2026-11-01', 'Appealed', 0.0),
    (21, 5, 'CLM-20261028-0021', 'S5102', 96.0, '2026-11-05', 'Paid', 96.0),
    (22, 6, 'CLM-20261028-0022', 'S5102', 98.5, '2026-10-31', 'Paid', 98.5),
    (24, 8, 'CLM-20261028-0024', 'S5102', 99.4, '2026-11-06', 'Paid', 95.4),
    (25, 9, 'CLM-20261028-0025', 'S5102', 103.1, '2026-11-02', 'Paid', 103.1),
    (26, 11, 'CLM-20261028-0026', 'S5102', 97.8, '2026-11-06', 'Paid', 97.8),
    (27, 1, 'CLM-20261029-0027', 'S5102', 98.5, '2026-11-04', 'Submitted', 0.0),
    (28, 3, 'CLM-20261029-0028', 'S5102', 92.75, '2026-11-07', 'Paid', 92.75),
    (29, 4, 'CLM-20261029-0029', 'S5102', 101.25, '2026-11-03', 'Denied', 0.0),
    (30, 7, 'CLM-20261029-0030', 'S5102', 88.0, '2026-11-01', 'Paid', 88.0),
    (31, 8, 'CLM-20261029-0031', 'S5102', 99.4, '2026-11-06', 'Appealed', 0.0),
    (33, 2, 'CLM-20261030-0033', 'S5102', 105.0, '2026-11-06', 'Paid', 105.0),
    (34, 4, 'CLM-20261030-0034', 'S5102', 101.25, '2026-11-02', 'Paid', 101.25),
    (35, 6, 'CLM-20261030-0035', 'S5102', 98.5, '2026-11-07', 'Paid', 98.5),
    (36, 7, 'CLM-20261030-0036', 'S5102', 88.0, '2026-11-05', 'Paid', 88.0),
    (37, 8, 'CLM-20261030-0037', 'S5102', 99.4, '2026-11-07', 'Paid', 99.4),
    (38, 9, 'CLM-20261030-0038', 'S5102', 103.1, '2026-11-03', 'Submitted', 0.0),
    (40, 1, 'CLM-20261102-0040', 'S5102', 98.5, '2026-11-07', 'Paid', 94.5),
    (42, 3, 'CLM-20261102-0042', 'S5102', 92.75, '2026-11-08', 'Denied', 0.0),
    (43, 4, 'CLM-20261102-0043', 'S5102', 101.25, '2026-11-11', 'Paid', 101.25),
    (44, 6, 'CLM-20261102-0044', 'S5102', 98.5, '2026-11-09', 'Appealed', 0.0),
    (45, 9, 'CLM-20261102-0045', 'S5102', 103.1, '2026-11-11', 'Paid', 103.1),
    (47, 1, 'CLM-20261103-0047', 'S5102', 98.5, '2026-11-12', 'Paid', 98.5),
    (48, 3, 'CLM-20261103-0048', 'S5102', 92.75, '2026-11-07', 'Paid', 92.75),
    (49, 4, 'CLM-20261103-0049', 'S5102', 101.25, '2026-11-07', 'Paid', 97.25),
    (50, 7, 'CLM-20261103-0050', 'S5102', 88.0, '2026-11-10', 'Paid', 88.0),
    (52, 1, 'CLM-20261104-0052', 'S5102', 98.5, '2026-11-07', 'Submitted', 0.0),
    (53, 2, 'CLM-20261104-0053', 'S5102', 105.0, '2026-11-11', 'Paid', 105.0),
    (54, 3, 'CLM-20261104-0054', 'S5102', 92.75, '2026-11-08', 'Denied', 0.0),
    (55, 4, 'CLM-20261104-0055', 'S5102', 101.25, '2026-11-11', 'Paid', 101.25),
    (56, 5, 'CLM-20261104-0056', 'S5102', 96.0, '2026-11-08', 'Appealed', 0.0),
    (57, 6, 'CLM-20261104-0057', 'S5102', 98.5, '2026-11-12', 'Paid', 94.5),
    (58, 7, 'CLM-20261104-0058', 'S5102', 88.0, '2026-11-09', 'Paid', 88.0),
    (59, 8, 'CLM-20261104-0059', 'S5102', 99.4, '2026-11-11', 'Paid', 99.4),
    (60, 9, 'CLM-20261104-0060', 'S5102', 103.1, '2026-11-07', 'Paid', 103.1),
    (62, 1, 'CLM-20261105-0062', 'S5102', 98.5, '2026-11-12', 'Paid', 98.5),
    (63, 3, 'CLM-20261105-0063', 'S5102', 92.75, '2026-11-08', 'Submitted', 0.0),
    (64, 4, 'CLM-20261105-0064', 'S5102', 101.25, '2026-11-10', 'Paid', 101.25),
    (66, 8, 'CLM-20261105-0066', 'S5102', 99.4, '2026-11-10', 'Denied', 0.0),
    (67, 1, 'CLM-20261106-0067', 'S5102', 98.5, '2026-11-13', 'Paid', 98.5),
    (68, 2, 'CLM-20261106-0068', 'S5102', 105.0, '2026-11-14', 'Appealed', 0.0),
    (69, 4, 'CLM-20261106-0069', 'S5102', 101.25, '2026-11-09', 'Paid', 101.25),
    (70, 6, 'CLM-20261106-0070', 'S5102', 98.5, '2026-11-15', 'Paid', 98.5),
    (72, 8, 'CLM-20261106-0072', 'S5102', 99.4, '2026-11-13', 'Paid', 99.4),
    (73, 9, 'CLM-20261106-0073', 'S5102', 103.1, '2026-11-09', 'Paid', 103.1),
    (75, 1, 'CLM-20261109-0075', 'S5102', 98.5, '2026-11-18', 'Submitted', 0.0),
    (76, 2, 'CLM-20261109-0076', 'S5102', 105.0, '2026-11-17', 'Submitted', 0.0),
    (77, 3, 'CLM-20261109-0077', 'S5102', 92.75, '2026-11-12', 'Submitted', 0.0),
    (78, 4, 'CLM-20261109-0078', 'S5102', 101.25, '2026-11-12', 'Submitted', 0.0),
    (79, 5, 'CLM-20261109-0079', 'S5102', 96.0, '2026-11-16', 'Submitted', 0.0),
    (80, 6, 'CLM-20261109-0080', 'S5102', 98.5, '2026-11-14', 'Submitted', 0.0),
    (82, 9, 'CLM-20261109-0082', 'S5102', 103.1, '2026-11-17', 'Submitted', 0.0),
    (84, 1, 'CLM-20261110-0084', 'S5102', 98.5, '2026-11-13', 'Submitted', 0.0),
    (85, 3, 'CLM-20261110-0085', 'S5102', 92.75, '2026-11-13', 'Submitted', 0.0),
    (87, 8, 'CLM-20261110-0087', 'S5102', 99.4, '2026-11-18', 'Submitted', 0.0),
    (89, 1, 'CLM-20261111-0089', 'S5102', 98.5, '2026-11-18', 'Submitted', 0.0),
    (90, 2, 'CLM-20261111-0090', 'S5102', 105.0, '2026-11-16', 'Submitted', 0.0),
    (91, 3, 'CLM-20261111-0091', 'S5102', 92.75, '2026-11-18', 'Submitted', 0.0),
    (92, 4, 'CLM-20261111-0092', 'S5102', 101.25, '2026-11-19', 'Submitted', 0.0),
    (93, 5, 'CLM-20261111-0093', 'S5102', 96.0, '2026-11-18', 'Submitted', 0.0),
    (98, 3, 'CLM-20261112-0098', 'S5102', 92.75, '2026-11-17', 'Submitted', 0.0),
    (99, 4, 'CLM-20261112-0099', 'S5102', 101.25, '2026-11-20', 'Submitted', 0.0),
    (101, 8, 'CLM-20261112-0101', 'S5102', 99.4, '2026-11-18', 'Submitted', 0.0),
    (103, 1, 'CLM-20261113-0103', 'S5102', 98.5, '2026-11-19', 'Submitted', 0.0),
    (104, 2, 'CLM-20261113-0104', 'S5102', 105.0, '2026-11-21', 'Submitted', 0.0),
    (105, 4, 'CLM-20261113-0105', 'S5102', 101.25, '2026-11-21', 'Submitted', 0.0),
    (107, 6, 'CLM-20261113-0107', 'S5102', 98.5, '2026-11-19', 'Submitted', 0.0),
    (109, 8, 'CLM-20261113-0109', 'S5102', 99.4, '2026-11-20', 'Submitted', 0.0),
    (110, 9, 'CLM-20261113-0110', 'S5102', 103.1, '2026-11-21', 'Submitted', 0.0);

/* ---- 3b. HIPAA seed: three demo users (passwords in README, hashes only here) + sample audit trail ---- */
INSERT INTO sadc.app_user (username, display_name, user_role, password_hash) VALUES
    ('admin', 'Practice Manager (Admin)', 'Admin', 'pbkdf2:sha256:1000000$Tc2LD30unDas3I6v$9aacc18a80ea75a3379154312a41c012b100f8fa0a45e61cc8d937028a008011'),
    ('billing', 'Billing Coordinator', 'Billing', 'pbkdf2:sha256:1000000$iAIFo8sJGIkIWegI$7752aec79436c5c63d5ce5c6acd93daa7247640b991d19cdec802546af1f33fb'),
    ('nurse', 'Registered Nurse (Clinical)', 'Clinical', 'pbkdf2:sha256:1000000$jz1vRmbEU7q6hu21$392a6152d28963206f37da1af9288f3a9e4f10a14a29ae6add4c4b35dfe4ecac');

INSERT INTO sadc.phi_access_log (event_time, user_id, username, user_role, action, entity_type, entity_id, participant_id, detail, is_break_glass, ip_address) VALUES
    ('2026-11-23 08:50:10', 3, 'nurse', 'Clinical', 'LOGIN', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-11-23 09:10:05', 2, 'billing', 'Billing', 'LOGIN', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-11-23 09:20:00', 3, 'nurse', 'Clinical', 'VIEW', 'participant', 1, 1, 'Full profile viewed', 0, '10.0.0.21'),
    ('2026-11-23 09:28:00', 3, 'nurse', 'Clinical', 'VIEW', 'participant', 9, 9, 'Full profile viewed', 0, '10.0.0.21'),
    ('2026-11-23 15:30:40', 3, 'nurse', 'Clinical', 'LOGOUT', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-11-23 16:00:22', 2, 'billing', 'Billing', 'LOGOUT', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-11-24 08:51:10', 3, 'nurse', 'Clinical', 'LOGIN', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-11-24 09:11:05', 2, 'billing', 'Billing', 'LOGIN', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-11-24 09:21:00', 3, 'nurse', 'Clinical', 'VIEW', 'participant', 2, 2, 'Full profile viewed', 0, '10.0.0.21'),
    ('2026-11-24 09:29:00', 3, 'nurse', 'Clinical', 'VIEW', 'participant', 10, 10, 'Full profile viewed', 0, '10.0.0.21'),
    ('2026-11-24 15:31:40', 3, 'nurse', 'Clinical', 'LOGOUT', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-11-24 16:01:22', 2, 'billing', 'Billing', 'LOGOUT', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-11-25 08:52:10', 3, 'nurse', 'Clinical', 'LOGIN', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-11-25 09:12:05', 2, 'billing', 'Billing', 'LOGIN', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-11-25 09:22:00', 3, 'nurse', 'Clinical', 'VIEW', 'participant', 3, 3, 'Full profile viewed', 0, '10.0.0.21'),
    ('2026-11-25 09:30:00', 3, 'nurse', 'Clinical', 'VIEW', 'participant', 11, 11, 'Full profile viewed', 0, '10.0.0.21'),
    ('2026-11-25 10:10:30', 2, 'billing', 'Billing', 'VIEW', 'participant', 1, 1, 'Masked view (minimum necessary)', 0, '10.0.0.21'),
    ('2026-11-25 15:32:40', 3, 'nurse', 'Clinical', 'LOGOUT', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-11-25 16:02:22', 2, 'billing', 'Billing', 'LOGOUT', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-11-30 08:53:10', 3, 'nurse', 'Clinical', 'LOGIN', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-11-30 09:13:05', 2, 'billing', 'Billing', 'LOGIN', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-11-30 09:23:00', 3, 'nurse', 'Clinical', 'VIEW', 'participant', 4, 4, 'Full profile viewed', 0, '10.0.0.21'),
    ('2026-11-30 10:11:30', 2, 'billing', 'Billing', 'VIEW', 'participant', 2, 2, 'Masked view (minimum necessary)', 0, '10.0.0.21'),
    ('2026-11-30 14:05:51', 1, 'admin', 'Admin', 'DEACTIVATE', 'participant', 12, 12, 'Participant deactivated (soft delete)', 0, '10.0.0.21'),
    ('2026-11-30 15:33:40', 3, 'nurse', 'Clinical', 'LOGOUT', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-11-30 16:03:22', 2, 'billing', 'Billing', 'LOGOUT', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-12-01 08:54:10', 3, 'nurse', 'Clinical', 'LOGIN', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-12-01 09:14:05', 2, 'billing', 'Billing', 'LOGIN', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-12-01 09:24:00', 3, 'nurse', 'Clinical', 'VIEW', 'participant', 5, 5, 'Full profile viewed', 0, '10.0.0.21'),
    ('2026-12-01 10:12:30', 2, 'billing', 'Billing', 'VIEW', 'participant', 3, 3, 'Masked view (minimum necessary)', 0, '10.0.0.21'),
    ('2026-12-01 11:00:15', 1, 'admin', 'Admin', 'VIEW', 'participant', 2, 2, 'Full profile viewed', 0, '10.0.0.21'),
    ('2026-12-01 13:42:09', 3, 'nurse', 'Clinical', 'EDIT', 'participant', 4, 4, 'Updated mobility status and phone', 0, '10.0.0.21'),
    ('2026-12-01 15:34:40', 3, 'nurse', 'Clinical', 'LOGOUT', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-12-01 16:04:22', 2, 'billing', 'Billing', 'LOGOUT', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-12-02 08:55:10', 3, 'nurse', 'Clinical', 'LOGIN', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-12-02 09:15:05', 2, 'billing', 'Billing', 'LOGIN', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-12-02 09:25:00', 3, 'nurse', 'Clinical', 'VIEW', 'participant', 6, 6, 'Full profile viewed', 0, '10.0.0.21'),
    ('2026-12-02 10:13:30', 2, 'billing', 'Billing', 'VIEW', 'participant', 4, 4, 'Masked view (minimum necessary)', 0, '10.0.0.21'),
    ('2026-12-02 11:01:15', 1, 'admin', 'Admin', 'VIEW', 'participant', 5, 5, 'Full profile viewed', 0, '10.0.0.21'),
    ('2026-12-02 12:15:33', 2, 'billing', 'Billing', 'DENIED', 'page', NULL, NULL, 'Billing role tried /participants/new', 0, '10.0.0.21'),
    ('2026-12-02 15:35:40', 3, 'nurse', 'Clinical', 'LOGOUT', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-12-02 16:05:22', 2, 'billing', 'Billing', 'LOGOUT', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-12-02 17:21:40', 2, 'billing', 'Billing', 'BREAK_GLASS', 'participant', 7, 7, 'Reason: Participant fell at the center and the family could not be reached; needed emergency contact details for the ambulance crew.', 1, '10.0.0.21'),
    ('2026-12-02 17:21:41', 2, 'billing', 'Billing', 'VIEW', 'participant', 7, 7, 'Full profile viewed under emergency access', 1, '10.0.0.21'),
    ('2026-12-03 03:12:44', NULL, 'jsmith', NULL, 'LOGIN_FAILED', 'session', NULL, NULL, 'Unknown username', 0, '203.0.113.50'),
    ('2026-12-03 03:12:58', NULL, 'administrator', NULL, 'LOGIN_FAILED', 'session', NULL, NULL, 'Unknown username', 0, '203.0.113.50'),
    ('2026-12-03 08:50:10', 3, 'nurse', 'Clinical', 'LOGIN', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-12-03 09:10:05', 2, 'billing', 'Billing', 'LOGIN', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-12-03 09:26:00', 3, 'nurse', 'Clinical', 'VIEW', 'participant', 7, 7, 'Full profile viewed', 0, '10.0.0.21'),
    ('2026-12-03 09:48:02', 2, 'billing', 'Billing', 'DENIED', 'page', NULL, NULL, 'Billing role tried /notes', 0, '10.0.0.21'),
    ('2026-12-03 10:14:30', 2, 'billing', 'Billing', 'VIEW', 'participant', 6, 6, 'Masked view (minimum necessary)', 0, '10.0.0.21'),
    ('2026-12-03 11:02:15', 1, 'admin', 'Admin', 'VIEW', 'participant', 9, 9, 'Full profile viewed', 0, '10.0.0.21'),
    ('2026-12-03 15:30:40', 3, 'nurse', 'Clinical', 'LOGOUT', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-12-03 16:00:22', 2, 'billing', 'Billing', 'LOGOUT', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-12-04 07:30:12', 2, 'billing', 'Billing', 'LOGIN_FAILED', 'session', NULL, NULL, 'Wrong password (attempt 1 of 5)', 0, '10.0.0.21'),
    ('2026-12-04 08:51:10', 3, 'nurse', 'Clinical', 'LOGIN', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-12-04 09:11:05', 2, 'billing', 'Billing', 'LOGIN', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-12-04 09:27:00', 3, 'nurse', 'Clinical', 'VIEW', 'participant', 8, 8, 'Full profile viewed', 0, '10.0.0.21'),
    ('2026-12-04 10:15:30', 2, 'billing', 'Billing', 'VIEW', 'participant', 8, 8, 'Masked view (minimum necessary)', 0, '10.0.0.21'),
    ('2026-12-04 15:31:40', 3, 'nurse', 'Clinical', 'LOGOUT', 'session', NULL, NULL, NULL, 0, '10.0.0.21'),
    ('2026-12-04 16:01:22', 2, 'billing', 'Billing', 'LOGOUT', 'session', NULL, NULL, NULL, 0, '10.0.0.21');
GO

/* ---- 4. verification: expected counts payer 10, participant 12, staff 12, auth 14, app_user 3, phi_access_log 61 ---- */
SELECT 'payer' AS TableName, COUNT(*) AS Rows FROM sadc.payer
UNION ALL SELECT 'participant',         COUNT(*) FROM sadc.participant
UNION ALL SELECT 'emergency_contact',   COUNT(*) FROM sadc.emergency_contact
UNION ALL SELECT 'staff',               COUNT(*) FROM sadc.staff
UNION ALL SELECT 'prior_authorization', COUNT(*) FROM sadc.prior_authorization
UNION ALL SELECT 'attendance_record',   COUNT(*) FROM sadc.attendance_record
UNION ALL SELECT 'billing_claim',       COUNT(*) FROM sadc.billing_claim
UNION ALL SELECT 'app_user',            COUNT(*) FROM sadc.app_user
UNION ALL SELECT 'phi_access_log',      COUNT(*) FROM sadc.phi_access_log;
GO
