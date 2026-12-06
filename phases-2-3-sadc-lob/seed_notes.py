"""Optional: load sample care notes into MongoDB (run once after setting MONGO_URI in .env).
Usage:  python seed_notes.py
"""
import app  # loads .env and the SQL helpers
import notes_store as NS
import queries as Q

SAMPLES = [
    ("Incident", {"severity": "Minor", "location": "Dining room", "what_happened": "Slipped on a wet floor, no injury",
                  "actions_taken": ["Ice pack", "Nurse check"], "family_notified": True}),
    ("Care plan update", {"goal": "Walk 20 steps with walker", "intervention": "Daily supervised walking",
                          "review_date": "2027-01-15"}),
    ("Activity", {"activity": "Chair yoga", "engagement": "High", "minutes": 30}),
    ("Nutrition", {"meal": "Lunch", "percent_eaten": 80, "dietary_flags": ["Low sodium"]}),
]

if not NS.configured():
    raise SystemExit("Set MONGO_URI in .env first.")
people = app.query(Q.ACTIVE_PARTICIPANT_OPTIONS)
staff = app.query(Q.STAFF_GET, (3,))[0]
n = 0
for i, p in enumerate(people[:8]):
    full = app.query(Q.PARTICIPANT_GET, (p["participant_id"],))[0]
    ntype, details = SAMPLES[i % len(SAMPLES)]
    NS.add_note(full, staff, ntype, details)
    n += 1
print(f"Inserted {n} sample notes.")
