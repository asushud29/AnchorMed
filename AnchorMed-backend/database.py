import sqlite3
import json
from datetime import datetime

DB_NAME = "achormed.db"

def get_connection():
    """Opens a connection to our SQLite database file."""
    conn = sqlite3.connect(DB_NAME)
    # Lets us read database rows like clean Python dictionaries instead of tuples
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    """Creates both tables automatically if they don't exist yet."""
    conn = get_connection()
    cur = conn.cursor()

    # Table 1: Permanent timeline of every symptom check
    cur.execute("""
        CREATE TABLE IF NOT EXISTS symptom_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            symptoms TEXT NOT NULL,
            severity INTEGER NOT NULL,
            duration_days INTEGER NOT NULL,
            case_group TEXT NOT NULL,
            status TEXT DEFAULT 'Active'
        )
    """)

    # Table 2: Living summary card that auto-updates when new data affects an older issue
    cur.execute("""
        CREATE TABLE IF NOT EXISTS active_assessments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            case_group TEXT NOT NULL,
            latest_summary TEXT NOT NULL,
            what_changed_note TEXT,
            linked_log_ids TEXT NOT NULL,
            last_updated TEXT NOT NULL,
            UNIQUE(user_id, case_group)
        )
    """)

    conn.commit()
    conn.close()

def get_active_logs(user_id: str):
    """Fetches all ongoing ('Active') symptoms for this user so Gemini can spot patterns."""
    conn = get_connection()
    rows = conn.execute(
        "SELECT id, timestamp, symptoms, severity, duration_days, case_group FROM symptom_logs WHERE user_id=? AND status='Active' ORDER BY id DESC",
        (user_id,)
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]

def save_and_update_records(
    user_id: str,
    symptoms: str,
    severity: int,
    duration_days: int,
    case_group: str,
    matched_old_ids: list,
    old_logs_new_status: str,
    updated_summary: str,
    what_changed_note: str
):
    """
    1. Saves today's new symptom entry.
    2. Automatically updates the status of any connected past logs.
    3. Automatically inserts OR updates the living assessment card (UPSERT).
    """
    conn = get_connection()
    cur = conn.cursor()
    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    # 1. Insert today's check into the permanent diary
    cur.execute(
        """INSERT INTO symptom_logs (user_id, timestamp, symptoms, severity, duration_days, case_group, status)
           VALUES (?, ?, ?, ?, ?, ?, 'Active')""",
        (user_id, now, symptoms, severity, duration_days, case_group)
    )
    new_log_id = cur.lastrowid

    # 2. Update older connected rows (e.g., changing Day 1 from 'Active' to 'Escalated')
    if matched_old_ids:
        placeholders = ",".join("?" for _ in matched_old_ids)
        cur.execute(
            f"UPDATE symptom_logs SET status=?, case_group=? WHERE id IN ({placeholders})",
            [old_logs_new_status, case_group, *matched_old_ids]
        )

    # 3. Auto-update the living summary card using SQLite UPSERT
    all_linked_ids = sorted(list(set(matched_old_ids + [new_log_id])))
    cur.execute("""
        INSERT INTO active_assessments (user_id, case_group, latest_summary, what_changed_note, linked_log_ids, last_updated)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id, case_group) DO UPDATE SET
            latest_summary = excluded.latest_summary,
            what_changed_note = excluded.what_changed_note,
            linked_log_ids = excluded.linked_log_ids,
            last_updated = excluded.last_updated
    """, (
        user_id,
        case_group,
        updated_summary,
        what_changed_note,
        json.dumps(all_linked_ids),
        now
    ))

    conn.commit()
    conn.close()
    return new_log_id

def get_full_history(user_id: str):
    """Returns both the chronological diary and the living assessments for your frontend."""
    conn = get_connection()
    logs = conn.execute(
        "SELECT * FROM symptom_logs WHERE user_id=? ORDER BY id DESC", (user_id,)
    ).fetchall()
    assessments = conn.execute(
        "SELECT * FROM active_assessments WHERE user_id=? ORDER BY last_updated DESC", (user_id,)
    ).fetchall()
    conn.close()
    return {
        "timeline_logs": [dict(r) for r in logs],
        "living_assessments": [dict(r) for r in assessments]
    }