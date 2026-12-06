# SADC Line-of-Business App

A web app for a social adult day care (SADC) that turns daily attendance into billable claims and reports on them. Built with Flask and Azure SQL.

## Features

- Attendance and claim workflows, each run as one database transaction (all-or-nothing)
- Business-rule checks with plain-language error messages
- Participant, payer and staff records with soft delete (nothing is ever removed)
- Dashboard with revenue, denials and authorization usage, plus exception reports built on joins
- Sign-in with Admin, Billing and Clinical roles, hidden fields for roles that don't need them, and an append-only access log

## Tech

Python 3, Flask, pyodbc (ODBC Driver 18 for SQL Server), Azure SQL Database. Optional: MongoDB for care notes.

## Setup

1. In SSMS or Azure Data Studio, connect to your database and run `schema_and_seed.sql`. It creates a `sadc` schema with sample data and can be re-run safely.
2. Copy `.env.example` to `.env` and fill in your server, database, user and password. Never commit `.env`.
3. Install and start:
   ```
   python -m venv venv
   venv\Scripts\activate
   pip install -r requirements.txt
   python app.py
   ```
4. Open http://127.0.0.1:5000

## Demo sign-in

Sample accounts for local use only. Change them for anything real.

| Username | Password | Role |
|---|---|---|
| `admin` | `Sadc-Admin-2026!` | Admin |
| `billing` | `Sadc-Billing-2026!` | Billing |
| `nurse` | `Sadc-Clinical-2026!` | Clinical |

## Tests

```
python -m pytest tests -q
```

The tests run against a SQLite stand-in, so no Azure connection is needed.

## Project layout

```
app.py              routes and workflows
queries.py          all SQL (parameterized)
hipaa.py            security control map
schema_and_seed.sql database schema and sample data
templates/, static/ pages and styles
tests/              automated tests
```
