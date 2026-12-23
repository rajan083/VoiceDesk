import os, sqlite3, secrets
import time as _time
from dotenv import load_dotenv
from datetime import datetime, timedelta, time
from zoneinfo import ZoneInfo

load_dotenv()

DB = os.environ.get("VOICEDESK_DB", "voicedesk.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS bookings(
  id INTEGER PRIMARY KEY,
  tenant_id TEXT NOT NULL, start_utc TEXT NOT NULL,
  caller_name TEXT NOT NULL, caller_phone TEXT, service TEXT, notes TEXT,
  code TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'booked',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE UNIQUE INDEX IF NOT EXISTS one_booking_per_slot
  ON bookings(tenant_id, start_utc) WHERE status = 'booked';
CREATE TABLE IF NOT EXISTS notes(
  id INTEGER PRIMARY KEY,
  tenant_id TEXT NOT NULL, call_id TEXT NOT NULL, note TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS notes_by_tenant ON notes(tenant_id, created_at);
CREATE TABLE IF NOT EXISTS code_failures(
  id INTEGER PRIMARY KEY,
  tenant_id TEXT NOT NULL, phone TEXT NOT NULL, created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS code_failures_by_phone ON code_failures(tenant_id, phone, created_at);
"""

MAX_CODE_FAILURES = 3            # wrong confirmation codes allowed per phone number ...
CODE_FAILURE_WINDOW = 3600       # ... within this many seconds, across all calls

def db():
    c = sqlite3.connect(DB, timeout=5)
    c.executescript(SCHEMA)
    return c

def _slots(cfg, day):
    """All slot starts (aware datetimes) the business offers on `day`."""
    tz = ZoneInfo(cfg["timezone"])
    window = cfg["hours"].get(day.strftime("%a").lower())      # e.g. ["09:00","17:00"] or None
    if not window:
        return []
    start = datetime.combine(day, time.fromisoformat(window[0]), tz)
    end = datetime.combine(day, time.fromisoformat(window[1]), tz)
    step, out = timedelta(minutes=cfg["slot_minutes"]), []
    while start + step <= end:
        out.append(start); start += step
    return out

def _utc(dt):
    return dt.astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%MZ")

def free_slots(tenant_id, cfg, day, now=None):
    tz = ZoneInfo(cfg["timezone"])
    now = now or datetime.now(tz)
    earliest = now + timedelta(minutes=cfg.get("min_notice_minutes", 60))
    with db() as c:
        taken = {r[0] for r in c.execute(
            "SELECT start_utc FROM bookings WHERE tenant_id=? AND status='booked'", (tenant_id,))}
    return [s for s in _slots(cfg, day) if s >= earliest and _utc(s) not in taken]

def book(tenant_id, cfg, slot_local_iso, caller_name, phone=None, service=None, notes=None, now=None):
    tz = ZoneInfo(cfg["timezone"])
    try:
        want = datetime.fromisoformat(slot_local_iso).replace(tzinfo=tz)
    except ValueError:
        return {"ok": False, "error": "bad_time_format"}
    # never trust the model's slot: it must be one we would have offered
    if want not in free_slots(tenant_id, cfg, want.date(), now):
        return {"ok": False, "error": "slot_not_available"}
    code = secrets.token_hex(3).upper()
    try:
        with db() as c:
            c.execute("INSERT INTO bookings(tenant_id,start_utc,caller_name,caller_phone,service,notes,code)"
                      " VALUES (?,?,?,?,?,?,?)",
                      (tenant_id, _utc(want), caller_name[:80], (phone or "")[:20],
                       (service or "")[:80], (notes or "")[:500], code))
    except sqlite3.IntegrityError:
        return {"ok": False, "error": "slot_not_available"}   # lost a race
    return {"ok": True, "code": code, "when": want.strftime("%a %d %b, %I:%M %p")}


def cancel(tenant_id, code, phone, now=None, dry_run=False):
    code = (code or "").strip().upper()
    if not phone:
        return {"ok": False, "error": "booking_not_found"}
    now_utc = _utc(now or datetime.now(ZoneInfo("UTC")))
    with db() as c:
        row = c.execute(
            "SELECT start_utc FROM bookings WHERE tenant_id=? AND code=? AND caller_phone=? "
            "AND status='booked' AND start_utc > ?", (tenant_id, code, phone, now_utc)).fetchone()
        if row is None:
            return {"ok": False, "error": "booking_not_found"}
        result = {"ok": True, "code": code, "start_utc": row[0]}
        if dry_run:
            return result                      # it exists and is this caller's; nothing is changed
        cur = c.execute("UPDATE bookings SET status='cancelled' WHERE tenant_id=? AND code=? "
                        "AND status='booked'", (tenant_id, code))
        if cur.rowcount != 1:
            return {"ok": False, "error": "booking_not_found"}
    return result


def reschedule(tenant_id, cfg, code, phone, new_slot_local_iso, now=None, dry_run=False):
    code = (code or "").strip().upper()
    if not phone:
        return {"ok": False, "error": "booking_not_found"}
    tz = ZoneInfo(cfg["timezone"])
    try:
        want = datetime.fromisoformat(new_slot_local_iso).replace(tzinfo=tz)
    except ValueError:
        return {"ok": False, "error": "bad_time_format"}
    if want not in free_slots(tenant_id, cfg, want.date(), now):
        return {"ok": False, "error": "slot_not_available"}
    now_utc = _utc(now or datetime.now(ZoneInfo("UTC")))
    new_code = secrets.token_hex(3).upper()
    try:
        with db() as c:   # one transaction: old booking cancelled and new one made, or neither
            old = c.execute(
                "SELECT start_utc, caller_name, service, notes FROM bookings WHERE tenant_id=? AND code=?"
                " AND caller_phone=? AND status='booked' AND start_utc > ?",
                (tenant_id, code, phone, now_utc)).fetchone()
            if old is None:
                return {"ok": False, "error": "booking_not_found"}
            if dry_run:
                return {"ok": True}
            c.execute("UPDATE bookings SET status='cancelled' WHERE tenant_id=? AND code=? AND status='booked'",
                      (tenant_id, code))
            c.execute("INSERT INTO bookings(tenant_id,start_utc,caller_name,caller_phone,service,notes,code)"
                      " VALUES (?,?,?,?,?,?,?)",
                      (tenant_id, _utc(want), old[1], phone, old[2], old[3], new_code))
    except sqlite3.IntegrityError:
        return {"ok": False, "error": "slot_not_available"}
    return {"ok": True, "old_code": code, "old_start_utc": old[0], "code": new_code,
            "when": want.strftime("%a %d %b, %I:%M %p"), "caller_name": old[1], "service": old[2]}


def code_failures(tenant_id, phone, now=None):
    """Wrong-code attempts by this number in the last hour, across calls."""
    since = (_time.time() if now is None else now) - CODE_FAILURE_WINDOW
    with db() as c:
        return c.execute("SELECT COUNT(*) FROM code_failures WHERE tenant_id=? AND phone=? AND created_at>?",
                         (tenant_id, phone, since)).fetchone()[0]


def record_code_failure(tenant_id, phone, now=None):
    with db() as c:
        c.execute("INSERT INTO code_failures(tenant_id, phone, created_at) VALUES (?,?,?)",
                  (tenant_id, phone, _time.time() if now is None else now))


# ---------- notes ----------
MAX_NOTES_PER_CALL = 10

def add_note(tenant_id, call_id, note):
    # caller-influenced text: one line, printable characters only, capped
    note = "".join(ch for ch in " ".join((note or "").split()) if ch.isprintable())[:500]
    if not note:
        return {"ok": False, "error": "empty_note"}
    with db() as c:
        n = c.execute("SELECT COUNT(*) FROM notes WHERE tenant_id=? AND call_id=?",
                      (tenant_id, call_id)).fetchone()[0]
        if n >= MAX_NOTES_PER_CALL:
            return {"ok": False, "error": "note_limit_reached"}
        c.execute("INSERT INTO notes(tenant_id, call_id, note) VALUES (?,?,?)",
                  (tenant_id, call_id, note))
    return {"ok": True}


# ---------- read side: used by report.py, never exposed to the model ----------
def recent_notes(tenant_id, limit=50):
    with db() as c:
        return c.execute("SELECT created_at, call_id, note FROM notes WHERE tenant_id=?"
                         " ORDER BY id DESC LIMIT ?", (tenant_id, limit)).fetchall()

def upcoming_bookings(tenant_id, now=None):
    now_utc = (now or datetime.now(ZoneInfo("UTC"))).astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%MZ")
    with db() as c:
        return c.execute("SELECT start_utc, caller_name, caller_phone, service, notes, code FROM bookings"
                         " WHERE tenant_id=? AND status='booked' AND start_utc>=? ORDER BY start_utc",
                         (tenant_id, now_utc)).fetchall()

def known_caller(tenant_id, phone, now=None):
    """What the records say about a number from caller ID: the last name and service used, and up to 3
    upcoming bookings. Never returns confirmation codes."""
    if not phone:
        return None
    now_utc = _utc(now or datetime.now(ZoneInfo("UTC")))
    with db() as c:
        last = c.execute("SELECT caller_name, service FROM bookings WHERE tenant_id=? AND caller_phone=? "
                         "ORDER BY id DESC LIMIT 1", (tenant_id, phone)).fetchone()
        if last is None:
            return None
        upcoming = c.execute("SELECT start_utc, service FROM bookings WHERE tenant_id=? AND caller_phone=? "
                             "AND status='booked' AND start_utc>? ORDER BY start_utc LIMIT 3",
                             (tenant_id, phone, now_utc)).fetchall()
    return {"name": last[0], "last_service": last[1] or "", "upcoming": upcoming}
