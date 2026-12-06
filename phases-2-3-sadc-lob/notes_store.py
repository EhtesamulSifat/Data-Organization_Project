"""Polyglot persistence: care notes live in MongoDB (document store).

Why a document store: each note type has different fields (an incident report is not a
nutrition log) and a note is always read as one complete record. Participants, staff,
authorizations and claims stay in Azure SQL, which owns integrity (ACID, foreign keys).
The note keeps participant_id as the SQL key plus a name snapshot taken at writing time.
Optional: with no MONGO_URI in .env the rest of the app works unchanged.
"""
import os
from datetime import datetime, timezone

NOTE_TYPES = {
    "Incident": [
        ("severity", "Severity", "choice", ["Minor", "Moderate", "Serious"]),
        ("location", "Where it happened", "text", None),
        ("what_happened", "What happened", "textarea", None),
        ("actions_taken", "Actions taken (one per line)", "lines", None),
        ("family_notified", "Family notified", "bool", None),
    ],
    "Care plan update": [
        ("goal", "Goal", "text", None),
        ("intervention", "Intervention", "textarea", None),
        ("review_date", "Review date", "date", None),
    ],
    "Activity": [
        ("activity", "Activity", "text", None),
        ("engagement", "Engagement", "choice", ["Low", "Medium", "High"]),
        ("minutes", "Minutes", "int", None),
    ],
    "Nutrition": [
        ("meal", "Meal", "choice", ["Breakfast", "Lunch", "Snack"]),
        ("percent_eaten", "Percent eaten (0-100)", "int", None),
        ("dietary_flags", "Dietary flags (one per line)", "lines", None),
    ],
}

_collection = None


def configured():
    return bool(os.getenv("MONGO_URI"))


def get_collection():
    """Lazy connection. Tests can replace this with a mongomock collection."""
    global _collection
    if _collection is None:
        from pymongo import MongoClient
        client = MongoClient(os.getenv("MONGO_URI"), serverSelectionTimeoutMS=8000)
        _collection = client[os.getenv("MONGO_DB", "sadc_notes")]["care_notes"]
    return _collection


def add_note(participant, staff, note_type, details):
    doc = {
        "participant_id": int(participant["participant_id"]),
        "participant": {"name": f"{participant['first_name']} {participant['last_name']}",
                        "cin": participant["cin_number"]},          # snapshot at writing time
        "recorded_by": {"staff_id": int(staff["staff_id"]),
                        "name": f"{staff['staff_first_name']} {staff['staff_last_name']}",
                        "role": staff["job_role"]},
        "note_type": note_type,
        "recorded_at": datetime.now(timezone.utc),
        "details": details,
    }
    return get_collection().insert_one(doc).inserted_id


def list_notes(participant_id=None, note_type=None, limit=100):
    flt = {}
    if participant_id is not None:
        flt["participant_id"] = int(participant_id)       # always cast: no operator injection
    if note_type in NOTE_TYPES:
        flt["note_type"] = note_type                      # only whitelisted values
    return list(get_collection().find(flt).sort("recorded_at", -1).limit(limit))


def counts_by_type():
    """Aggregation pipeline: notes per type, with the latest note time."""
    pipe = [{"$group": {"_id": "$note_type", "notes": {"$sum": 1}, "latest": {"$max": "$recorded_at"}}},
            {"$sort": {"notes": -1}}]
    return list(get_collection().aggregate(pipe))
