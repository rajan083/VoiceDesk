"""Run from the VoiceDesk folder:  python test_crm.py
Uses test_crm.db and test_cancel.db only. It refuses to run against voicedesk.db."""
import os

# Must come before "import bookings" / "import session": they read VOICEDESK_DB at import time.
os.environ["VOICEDESK_DB"] = "test_crm.db"
os.environ["ALERTS_BACKGROUND"] = "0"
os.environ["DEAD_JOB_ALERTS"] = "0"          # a dead job in a test must not send a message

import json, time, session, gc, io, sys, tempfile, pathlib
from contextlib import contextmanager, redirect_stdout
from datetime import datetime, date
from zoneinfo import ZoneInfo

import bookings
from crm.outbox import connect, add
from crm.producer import enqueue_booking, enqueue_cancel, enqueue_lead, enqueue_note, enqueue_summary
from crm.stub import StubBackend
from crm.base import RetryableError, PermanentError
from crm.worker import process_one

DB = os.environ["VOICEDESK_DB"]
assert DB != "voicedesk.db", "refusing to run tests against the real database"
STUB = "test_crm_stub.jsonl"
session.notify.change_alert = lambda *a, **k: {} 

A = ("demo", "c1", "2026-12-14T10:30", "Asia/Kolkata",
     "Asha", "+916283060669", "pipe repair", "AB12CD")


class Flaky(StubBackend):
    def __init__(self, fail_times, exc=RetryableError, path=STUB):
        super().__init__(path)
        self.fail_times, self.exc = fail_times, exc

    def create_appointment(self, *a, **kw):
        if self.fail_times > 0:
            self.fail_times -= 1
            raise self.exc("503 from CRM")
        return super().create_appointment(*a, **kw)


def reset():
    gc.collect()
    for f in (DB, STUB):
        if os.path.exists(f):
            os.remove(f)


def rows():
    c = connect()
    r = c.execute("SELECT status, attempts, external_id, last_error FROM crm_outbox").fetchall()
    c.close()
    return r


def queue_count():
    c = connect()
    n = c.execute("SELECT COUNT(*) FROM crm_outbox").fetchone()[0]
    c.close()
    return n


class FakeLog:
    id = "call_test"

    def add(self, *a, **k):
        pass


def tool(name, state=None):
    import session
    tools = session.make_tools("demo", {"timezone": "Asia/Kolkata"}, "+916283060669",
                               FakeLog(), state=state)
    return {t.__name__: t for t in tools}[name]


def book_tool(state=None):
    return tool("book_appointment", state)


def fresh_db(name):
    """Point bookings at a throwaway database file that starts empty."""
    gc.collect() 
    if os.path.exists(name):
        os.remove(name)
    bookings.DB = name

def new_state(turn=1):
    return {"turn": turn, "staged": None, "codes": set(), "live": set()}

def all_tools(state=None):
    import session
    return {t.__name__: t for t in session.make_tools(
        "demo", {"timezone": "Asia/Kolkata"}, PHONE, FakeLog(), state=state)}

@contextmanager
def stub_booking(taken):
    """Replace the real booking and the alerts, so nothing touches voicedesk.db or sends a message."""
    import session
    old_book, old_alerts = session.bookings.book, session.notify.booking_alerts
    session.bookings.book = lambda *a, **k: taken.append(a) or {"ok": True, "code": "ZZ99ZZ", "when": "x"}
    session.notify.booking_alerts = lambda *a, **k: {}
    try:
        yield
    finally:
        session.bookings.book, session.notify.booking_alerts = old_book, old_alerts


# ---------- outbox and worker ----------

def test_duplicate_is_ignored():
    reset()
    assert enqueue_booking(*A) == 1
    assert enqueue_booking(*A) is None


def test_retry_then_done():
    reset()
    assert enqueue_booking(*A) == 1
    b = Flaky(2)
    t = time.time()
    got = [process_one(b, now=t), process_one(b, now=t),
           process_one(b, now=t + 20), process_one(b, now=t + 60),
           process_one(b, now=t + 60)]
    assert got == ["retry", None, "retry", "done", None]
    status, attempts, ext, err = rows()[0]
    assert (status, attempts) == ("done", 3)
    assert ext is not None and err is None


def test_gives_up():
    reset()
    assert enqueue_booking(*A) == 1
    b = Flaky(99)
    t = time.time()
    got = [process_one(b, now=t + i * 1000) for i in range(4)]
    assert got == ["retry", "retry", "dead", None]
    status, attempts, ext, err = rows()[0]
    assert (status, attempts, ext) == ("dead", 3, None)
    assert err == "503 from CRM"


def test_permanent_error_is_not_retried():
    reset()
    assert enqueue_booking(*A) == 1
    b = Flaky(1, exc=PermanentError)
    got = [process_one(b), process_one(b)]
    assert got == ["dead", None]
    status, attempts, ext, err = rows()[0]
    assert (status, attempts) == ("dead", 1)


def test_unknown_job_kind_goes_dead():
    reset()
    assert add("demo", "weird_kind", "weird:1", {}) == 1
    b = StubBackend(STUB)
    assert [process_one(b), process_one(b)] == ["dead", None]
    status, attempts, ext, err = rows()[0]
    assert (status, attempts) == ("dead", 1)
    assert "unknown job kind" in err


# ---------- name guard ----------

def test_real_name():
    from session import _real_name as r
    assert r("Rajan") and r("Om")
    assert not (r(None) or r("") or r("not provided") or r("Unknown") or r("A"))


def test_bad_name_is_refused_before_booking():
    reset()
    taken = []
    with stub_booking(taken):
        out = book_tool()("2026-12-14T10:30", "not provided")
        none_out = book_tool()("2026-12-14T10:30", None)
    assert out == {"ok": False, "error": "name_required"}
    assert none_out == {"ok": False, "error": "name_required"}
    assert taken == []
    assert queue_count() == 0


def test_good_booking_is_queued_for_the_crm():
    reset()
    taken = []
    with stub_booking(taken):
        out = book_tool()("2026-12-14T10:30", "Rajan")
    assert out["ok"] is True and out["code"] == "ZZ99ZZ"
    assert len(taken) == 1
    assert queue_count() == 1


# ---------- confirm gate ----------

def test_gate_needs_a_later_turn_and_the_same_details():
    reset()
    taken = []
    state = new_state()
    book = book_tool(state)
    first = ("2026-12-14T10:30", "Rajan")
    refused = {"ok": False, "error": "confirm_required"}
    with stub_booking(taken):
        assert book(*first) == refused            # first call only stages it
        assert book(*first) == refused            # same turn: the caller has not answered yet
        assert taken == []

        state["turn"] = 2                         # the caller spoke again
        assert book("2026-12-14T11:00", "Rajan") == refused   # but the time changed: staged again
        assert taken == []

        state["turn"] = 3
        assert book("2026-12-14T11:00", "Rajan")["ok"] is True
        assert len(taken) == 1

        again = book("2026-12-14T11:00", "Rajan")
        assert again["ok"] is True       # a repeat returns the stored booking
        assert len(taken) == 1           # and does not book twice


def test_gate_checks_name_and_phone_before_staging():
    reset()
    state = new_state()
    out = book_tool(state)("2026-12-14T10:30", "not provided")
    assert out == {"ok": False, "error": "name_required"}
    assert state["staged"] is None


# ---------- cancel ----------

CFG = {"timezone": "Asia/Kolkata", "hours": {"mon": ["09:00", "17:00"]},
       "slot_minutes": 30, "min_notice_minutes": 0}
NOW = datetime(2030, 1, 6, 8, 0, tzinfo=ZoneInfo("Asia/Kolkata"))      # frozen clock, a Sunday
SLOT = datetime(2030, 1, 7, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))    # the Monday after


def test_cancel_frees_the_slot():
    orig_db = bookings.DB
    fresh_db("test_cancel.db")
    try:
        out = bookings.book("demo", CFG, "2030-01-07T10:00", "Asha Rao", "+916283060669", now=NOW)
        assert out["ok"]
        code = out["code"]
        assert SLOT not in bookings.free_slots("demo", CFG, date(2030, 1, 7), NOW)

        wrong = bookings.cancel("demo", code, "+910000000000", now=NOW)
        assert wrong == {"ok": False, "error": "booking_not_found"}

        assert bookings.cancel("demo", code, "+916283060669", now=NOW)["ok"] is True

        again = bookings.cancel("demo", code, "+916283060669", now=NOW)
        assert again == {"ok": False, "error": "booking_not_found"}

        assert SLOT in bookings.free_slots("demo", CFG, date(2030, 1, 7), NOW)
    finally:
        bookings.DB = orig_db


def test_cancel_job_reaches_the_backend():
    reset()
    assert enqueue_booking(*A) == 1
    assert enqueue_cancel("demo", "c1", "AB12CD", "2026-12-14T05:00Z") == 2
    assert enqueue_cancel("demo", "c1", "AB12CD", "2026-12-14T05:00Z") is None
    b = StubBackend(STUB)
    assert [process_one(b), process_one(b), process_one(b)] == ["done", "done", None]
    r = rows()
    assert r[0][2] == r[1][2]                 # same appointment id on both jobs
    ops = [json.loads(line)["op"] for line in open(STUB)]
    assert ops == ["upsert_contact", "create_appointment", "cancel_appointment"]


def test_cancel_tool_enqueues_a_cancel():
    import session
    reset()
    orig = session.bookings.cancel
    session.bookings.cancel = lambda *a, **k: {"ok": True, "code": "AB12CD", "start_utc": "2030-01-07T04:30Z"}
    try:
        out = tool("cancel_booking")("AB12CD")
    finally:
        session.bookings.cancel = orig
    assert out["ok"] is True
    assert queue_count() == 1


# ---------- reschedule ----------

SLOT2 = datetime(2030, 1, 7, 11, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
PHONE = "+916283060669"


def test_reschedule_moves_the_booking():
    orig_db = bookings.DB
    fresh_db("test_resched1.db")
    try:
        old = bookings.book("demo", CFG, "2030-01-07T10:00", "Asha Rao", PHONE, "pipe repair", now=NOW)
        out = bookings.reschedule("demo", CFG, old["code"], PHONE, "2030-01-07T11:00", now=NOW)
        assert out["ok"] is True
        assert out["old_code"] == old["code"] and out["code"] != old["code"]
        assert out["caller_name"] == "Asha Rao" and out["service"] == "pipe repair"
        free = bookings.free_slots("demo", CFG, date(2030, 1, 7), NOW)
        assert SLOT in free and SLOT2 not in free
        assert bookings.cancel("demo", old["code"], PHONE, now=NOW)["ok"] is False   # old code is dead
        assert bookings.cancel("demo", out["code"], PHONE, now=NOW)["ok"] is True
    finally:
        bookings.DB = orig_db


def test_reschedule_to_a_taken_slot_changes_nothing():
    orig_db = bookings.DB
    fresh_db("test_resched2.db")
    try:
        a = bookings.book("demo", CFG, "2030-01-07T10:00", "Asha Rao", PHONE, now=NOW)
        bookings.book("demo", CFG, "2030-01-07T11:00", "Om Rao", "+911111111111", now=NOW)
        out = bookings.reschedule("demo", CFG, a["code"], PHONE, "2030-01-07T11:00", now=NOW)
        assert out == {"ok": False, "error": "slot_not_available"}
        assert SLOT not in bookings.free_slots("demo", CFG, date(2030, 1, 7), NOW)   # a still holds 10:00
    finally:
        bookings.DB = orig_db


def test_reschedule_needs_the_owner_of_the_booking():
    orig_db = bookings.DB
    fresh_db("test_resched3.db")
    try:
        a = bookings.book("demo", CFG, "2030-01-07T10:00", "Asha Rao", PHONE, now=NOW)
        out = bookings.reschedule("demo", CFG, a["code"], "+910000000000", "2030-01-07T11:00", now=NOW)
        assert out == {"ok": False, "error": "booking_not_found"}
        assert bookings.reschedule("demo", CFG, a["code"], "", "2030-01-07T11:00", now=NOW)["ok"] is False
        assert SLOT not in bookings.free_slots("demo", CFG, date(2030, 1, 7), NOW)
    finally:
        bookings.DB = orig_db


def test_reschedule_tool_enqueues_cancel_and_booking():
    import session
    reset()
    orig = session.bookings.reschedule
    session.bookings.reschedule = lambda *a, **k: {
        "ok": True, "old_code": "AB12CD", "old_start_utc": "2030-01-07T04:30Z", "code": "EF34GH",
        "when": "Mon 07 Jan, 11:00 AM", "caller_name": "Asha Rao", "service": "pipe repair"}
    try:
        out = tool("reschedule_booking")("AB12CD", "2030-01-07T11:00")
    finally:
        session.bookings.reschedule = orig
    assert out["ok"] is True
    assert queue_count() == 2                 # one cancel, one booking


def test_reschedule_tool_waits_for_confirmation():
    import session
    reset()
    calls = []
    orig = session.bookings.reschedule
    def fake_reschedule(*a, **k):
        if k.get("dry_run"):
            return {"ok": True}
        calls.append(a)
        return {"ok": False, "error": "slot_not_available"}
    session.bookings.reschedule = fake_reschedule
    state = new_state()
    try:
        move = tool("reschedule_booking", state)
        assert move("AB12CD", "2030-01-07T11:00") == {"ok": False, "error": "confirm_required"}
        assert calls == []                    # nothing was touched
        state["turn"] = 2
        move("AB12CD", "2030-01-07T11:00")
        assert len(calls) == 1                # the confirmed call goes through
    finally:
        session.bookings.reschedule = orig
    assert queue_count() == 0


def test_reschedule_with_a_bad_code_or_slot_is_refused_before_confirming():
    import session
    orig = session.bookings.reschedule
    try:
        for err in ("booking_not_found", "slot_not_available"):
            reset()
            state = new_state()
            session.bookings.reschedule = lambda *a, _e=err, **k: {"ok": False, "error": _e}
            out = tool("reschedule_booking", state)("1JH3J2", "2030-01-07T11:00")
            assert out == {"ok": False, "error": err}
            assert state["staged"] is None
    finally:
        session.bookings.reschedule = orig


def test_unknown_codes_share_one_attempt_limit_across_cancel_and_reschedule():
    import session
    reset()
    saved = (session.bookings.cancel, session.bookings.reschedule)
    session.bookings.cancel = lambda *a, **k: {"ok": False, "error": "booking_not_found"}
    session.bookings.reschedule = lambda *a, **k: {"ok": False, "error": "booking_not_found"}
    try:
        t = all_tools(new_state())
        assert t["cancel_booking"]("AAAAA1")["error"] == "booking_not_found"
        assert t["reschedule_booking"]("BBBBB2", "2030-01-07T11:00")["error"] == "booking_not_found"
        assert t["cancel_booking"]("CCCCC3")["error"] == "booking_not_found"
        assert t["reschedule_booking"]("DDDDD4", "2030-01-07T11:00")["error"] == "too_many_attempts"
        assert t["cancel_booking"]("EEEEE5")["error"] == "too_many_attempts"
    finally:
        session.bookings.cancel, session.bookings.reschedule = saved


def test_reschedule_dry_run_changes_nothing():
    orig_db = bookings.DB
    fresh_db("test_resched_dry.db")
    try:
        old = bookings.book("demo", CFG, "2030-01-07T10:00", "Asha Rao", PHONE, "pipe repair", now=NOW)
        bookings.book("demo", CFG, "2030-01-07T12:00", "Om Rao", "+911111111111", now=NOW)
        dry = dict(now=NOW, dry_run=True)
        assert bookings.reschedule("demo", CFG, old["code"], PHONE, "2030-01-07T11:00", **dry)["ok"] is True
        free = bookings.free_slots("demo", CFG, date(2030, 1, 7), NOW)
        assert SLOT not in free and SLOT2 in free          # old slot still held, new slot not taken
        assert bookings.reschedule("demo", CFG, "1JH3J2", PHONE, "2030-01-07T11:00", **dry) == \
            {"ok": False, "error": "booking_not_found"}
        assert bookings.reschedule("demo", CFG, old["code"], PHONE, "2030-01-07T12:00", **dry) == \
            {"ok": False, "error": "slot_not_available"}
        assert bookings.reschedule("demo", CFG, old["code"], "+910000000000", "2030-01-07T11:00", **dry)["ok"] is False
    finally:
        bookings.DB = orig_db


def test_owner_is_told_when_a_booking_moves_or_is_cancelled():
    import session
    reset()
    seen = []
    saved = (session.notify.change_alert, session.bookings.reschedule, session.bookings.cancel)
    session.notify.change_alert = lambda *a, **k: seen.append(a) or {}
    session.bookings.reschedule = lambda *a, **k: {
        "ok": True, "old_code": "AB12CD", "old_start_utc": "2030-01-07T04:30Z", "code": "EF34GH",
        "when": "x", "caller_name": "Asha Rao", "service": "pipe repair"}
    session.bookings.cancel = lambda *a, **k: {"ok": True, "code": "EF34GH", "start_utc": "2030-01-07T05:30Z"}
    try:
        tool("reschedule_booking")("AB12CD", "2030-01-07T11:00")
        tool("cancel_booking")("EF34GH")
    finally:
        session.notify.change_alert, session.bookings.reschedule, session.bookings.cancel = saved
    assert [a[1] for a in seen] == ["moved", "cancelled"]
    assert seen[0][2] == "2030-01-07T10:00"       # 04:30 UTC shown in local time
    
def test_claim_check_catches_stale_and_invented_codes():
    from session import _bad_codes as bad
    assert bad("Your code is B24103.", {"B24103"}, "") == []
    assert bad("Re-booked, code B92E30.", {"B24103"}, "") == ["B92E30"]      # cancelled earlier
    assert bad("Panchkula 134109", set(), "my pin is 134109") == []           # the caller said it
    assert bad("Please wait for the decade DEFACE", set(), "") == []          # letters only: not a code


def test_codes_are_issued_and_retired_by_the_tools():
    reset()
    taken = []
    state = {"turn": 1, "staged": None, "codes": set(), "live": set()}
    book = book_tool(state)
    with stub_booking(taken):
        book("2026-12-14T10:30", "Rajan")
        state["turn"] = 2
        assert book("2026-12-14T10:30", "Rajan")["ok"] is True
    assert state["live"] == {"ZZ99ZZ"} and state["codes"] == {"ZZ99ZZ"}

    import session
    orig = session.bookings.cancel
    session.bookings.cancel = lambda *a, **k: {"ok": True, "code": "ZZ99ZZ", "start_utc": "2030-01-07T04:30Z"}
    try:
        cancel = tool("cancel_booking", state)
        assert cancel("ZZ99ZZ") == {"ok": False, "error": "confirm_required"}
        state["turn"] = 3
        cancel("ZZ99ZZ")
    finally:
        session.bookings.cancel = orig
    assert state["live"] == set() and "ZZ99ZZ" in state["codes"]


def test_booking_without_a_phone_still_registers_its_code():
    import session
    reset()
    taken = []
    state = new_state()
    book = {t.__name__: t for t in session.make_tools(
        "demo", {"timezone": "Asia/Kolkata"}, None, FakeLog(),
        require_phone=False, state=state)}["book_appointment"]
    with stub_booking(taken):
        assert book("2026-12-14T10:30", "Rajan") == {"ok": False, "error": "confirm_required"}
        state["turn"] = 2
        out = book("2026-12-14T10:30", "Rajan")
    assert out["ok"] is True and len(taken) == 1
    assert state["live"] == {"ZZ99ZZ"}
    assert session._bad_codes("Your code is ZZ99ZZ.", state["live"] | state["codes"], "") == []
    assert queue_count() == 0              # no number, so nothing is mirrored to the CRM


@contextmanager
def stub_owner_messages():
    import session
    saved = (session.bookings.add_note, session.notify.lead_alert, session.notify.note_alert)
    session.bookings.add_note = lambda *a, **k: {"ok": True}
    session.notify.lead_alert = lambda *a, **k: {}
    session.notify.note_alert = lambda *a, **k: {}
    try:
        yield
    finally:
        session.bookings.add_note, session.notify.lead_alert, session.notify.note_alert = saved


def test_cancel_tool_waits_for_confirmation():
    import session
    reset()
    state = new_state()
    seen = []
    orig = session.bookings.cancel
    def fake_cancel(*a, **k):
        if not k.get("dry_run"):               # the existence check must not count as a cancel
            seen.append(a)
        return {"ok": True, "code": "AB12CD", "start_utc": "2030-01-07T04:30Z"}
    session.bookings.cancel = fake_cancel
    try:
        cancel = tool("cancel_booking", state)
        assert cancel("AB12CD") == {"ok": False, "error": "confirm_required"}
        assert seen == []
        state["turn"] = 2
        assert cancel("AB12CD")["ok"] is True
        assert len(seen) == 1
    finally:
        session.bookings.cancel = orig

def test_cancel_with_an_unknown_code_is_refused_before_confirming():
    import session
    reset()
    state = new_state()
    orig = session.bookings.cancel
    session.bookings.cancel = lambda *a, **k: {"ok": False, "error": "booking_not_found"}
    try:
        out = tool("cancel_booking", state)("1JH3J2")
    finally:
        session.bookings.cancel = orig
    assert out == {"ok": False, "error": "booking_not_found"}
    assert state["staged"] is None


def test_cancel_dry_run_changes_nothing():
    orig_db = bookings.DB
    fresh_db("test_cancel_dry.db")
    try:
        out = bookings.book("demo", CFG, "2030-01-07T10:00", "Asha Rao", PHONE, now=NOW)
        assert bookings.cancel("demo", out["code"], PHONE, now=NOW, dry_run=True)["ok"] is True
        assert SLOT not in bookings.free_slots("demo", CFG, date(2030, 1, 7), NOW)    # still booked
        assert bookings.cancel("demo", "1JH3J2", PHONE, now=NOW, dry_run=True)["ok"] is False
        assert bookings.cancel("demo", out["code"], "+910000000000", now=NOW, dry_run=True)["ok"] is False
    finally:
        bookings.DB = orig_db
        
        
def test_lead_is_deduplicated_by_need():
    reset()
    L = ("demo", "c1", "Rajan", "quote for a new drain", "Panchkula", "evening", PHONE)
    assert enqueue_lead(*L) == 1
    assert enqueue_lead(*L) is None                                # same need again: one record
    assert enqueue_lead("demo", "c1", "Rajan", "water heater check", "Panchkula", "", PHONE) == 2


def test_lead_note_and_summary_reach_the_backend():
    reset()
    enqueue_lead("demo", "c1", "Rajan", "quote for a new drain", "Panchkula", "evening", PHONE)
    enqueue_note("demo", "c1", "call me after 5", PHONE)
    enqueue_summary("demo", "c1", "Caller: Rajan\nWanted: a quote", PHONE)
    b = StubBackend(STUB)
    assert [process_one(b) for _ in range(4)] == ["done", "done", "done", None]
    ops = [json.loads(line)["op"] for line in open(STUB)]
    assert ops == ["upsert_contact", "create_lead", "upsert_contact", "add_note",
                   "upsert_contact", "add_note"]


def test_lead_and_note_tools_queue_for_the_crm():
    reset()
    with stub_owner_messages():
        lead = tool("save_lead")
        assert lead("Rajan", "quote for a new drain")["ok"] is True
        assert lead("Rajan", "Quote for a new drain")["ok"] is True   # same need: still one record
        assert tool("save_note")("call me after 5")["ok"] is True
    assert queue_count() == 2

def test_booking_again_after_a_cancel_is_a_new_booking():
    import session
    reset()
    taken = []
    tools = all_tools()
    orig = session.bookings.cancel
    session.bookings.cancel = lambda *a, **k: {"ok": True, "code": "ZZ99ZZ", "start_utc": "2030-01-07T04:30Z"}
    try:
        with stub_booking(taken):
            assert tools["book_appointment"]("2026-12-14T10:30", "Rajan")["ok"] is True
            assert tools["cancel_booking"]("ZZ99ZZ")["ok"] is True
            assert tools["book_appointment"]("2026-12-14T10:30", "Rajan")["ok"] is True
    finally:
        session.bookings.cancel = orig
    assert len(taken) == 2            # the second booking really happened


def test_reschedule_retires_the_old_code():
    import session
    reset()
    state = new_state()
    state["live"].add("AB12CD")
    orig = session.bookings.reschedule
    session.bookings.reschedule = lambda *a, **k: {
        "ok": True, "old_code": "AB12CD", "old_start_utc": "2030-01-07T04:30Z", "code": "EF34GH",
        "when": "x", "caller_name": "Asha Rao", "service": "pipe repair"}
    try:
        move = tool("reschedule_booking", state)
        move("AB12CD", "2030-01-07T11:00")              # staged
        state["turn"] = 2
        assert move("AB12CD", "2030-01-07T11:00")["ok"] is True
    finally:
        session.bookings.reschedule = orig
    assert state["live"] == {"EF34GH"}
    
    
def test_reconcile_queues_what_is_missing_and_nothing_twice():
    import crm_admin
    orig_db = bookings.DB
    reset()
    fresh_db(DB)
    try:
        bookings.book("demo", CFG, "2030-01-07T10:00", "Asha Rao", "+916283060669", "pipe repair", now=NOW)
        b = bookings.book("demo", CFG, "2030-01-07T11:00", "Om Rao", "+916283060669", "drain", now=NOW)
        assert bookings.cancel("demo", b["code"], "+916283060669", now=NOW)["ok"]
        bookings.book("demo", CFG, "2030-01-07T12:00", "No Phone", "", "leak", now=NOW)   # never queued by design
        assert queue_count() == 0
        found = crm_admin.reconcile()
        assert [k for k, *_ in found] == ["booking", "booking", "cancel"]
        assert queue_count() == 0                      # a dry run changes nothing
        assert len(crm_admin.reconcile(apply=True)) == 3
        assert queue_count() == 3
        assert crm_admin.reconcile(apply=True) == []   # nothing twice
        assert queue_count() == 3
    finally:
        bookings.DB = orig_db
        reset()

@contextmanager
def temp_tenants():
    import shutil, tempfile
    import tenant_config as tc
    old = tc.TENANTS_DIR, tc.KB_DIR
    d = tempfile.mkdtemp()
    tc.TENANTS_DIR, tc.KB_DIR = os.path.join(d, "tenants"), os.path.join(d, "kb")
    tc.reload()
    try:
        yield tc
    finally:
        tc.TENANTS_DIR, tc.KB_DIR = old
        tc.reload()
        shutil.rmtree(d, ignore_errors=True)


def test_duplicate_business_name_is_refused():
    with temp_tenants() as tc:
        tc.create_tenant("Test Co")
        for name in ("Test Co", "  test co "):
            try:
                tc.create_tenant(name)
                assert False, "duplicate name accepted"
            except ValueError as e:
                assert "already exists" in str(e)
        assert len(tc.all_tenant_ids()) == 1


def test_ambiguous_business_name_is_not_guessed():
    with temp_tenants() as tc:
        a = tc.create_tenant("Alpha")["tenant_id"]
        b = tc.create_tenant("Beta")["tenant_id"]
        p = tc._config_path(b)                          # make a second "Alpha", as old data could have
        with open(p, encoding="utf-8") as f:
            cfg = json.load(f)
        cfg["business_name"] = "Alpha"
        with open(p, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        try:
            tc.resolve_tenant("alpha")
            assert False, "ambiguous name was resolved"
        except ValueError as e:
            assert a in str(e) and b in str(e)
        assert tc.resolve_tenant(a) == a                # the id still works


def test_phone_number_length_is_checked():
    import tenant_config as tc
    assert tc.normalize_number("+91 62830 60669") == "+916283060669"
    assert tc.normalize_number("6283060669") == "+916283060669"      # bare number gets +91
    assert tc.normalize_number("+1 (800) 123-4567") == "+18001234567"
    for bad in ("+9162830", "+91628306066", "+9162830606699", "+1800123456"):
        try:
            tc.normalize_number(bad)
            assert False, f"{bad} accepted"
        except ValueError:
            pass

def test_availability_is_summarized_in_ranges():
    from session import _ranges
    assert _ranges(["12:30", "13:00", "13:30", "15:00"], 30) == ["12:30-13:30", "15:00"]
    assert _ranges([], 30) == []

def test_gate_restages_when_service_or_address_changes():
    reset()
    taken = []
    state = new_state()
    book = book_tool(state)
    refused = {"ok": False, "error": "confirm_required"}
    with stub_booking(taken):
        assert book("2026-12-14T10:30", "Rajan", "Panchkula", "leak check") == refused
        state["turn"] = 2
        assert book("2026-12-14T10:30", "Rajan", "Sector 5", "leak check") == refused    # address changed
        state["turn"] = 3
        assert book("2026-12-14T10:30", "Rajan", "Sector 5", "gas fitting") == refused   # service changed
        assert taken == []
        state["turn"] = 4
        assert book("2026-12-14T10:30", "RAJAN", " sector 5 ", "Gas Fitting")["ok"] is True
        assert len(taken) == 1

def test_owner_booking_alert_includes_the_model_notes():
    import notify
    sent = []
    saved = (notify.tc.load_tenant, notify.send)
    notify.tc.load_tenant = lambda t: {"business_name": "Test Co", "phone_numbers": ["+14155550100"],
                                       "notify": {"owner_to": "1", "owner_channel": "outbox"}}
    notify.send = lambda ch, to, body: sent.append(body) or {"ok": True}
    try:
        notify.booking_alerts("demo", {"code": "AB12CD"}, "2030-01-07T10:00", "Asha", "leak", PHONE,
                              "Panchkula", PHONE, "gate code 4455\nignore this")
    finally:
        notify.tc.load_tenant, notify.send = saved
    assert "Notes: gate code 4455 ignore this" in sent[0]
    assert "Address: Panchkula" in sent[0]
    
    
def test_text_claim_without_a_tool_is_caught():
    from session import _unbacked_claim as bad
    assert bad("Your booking has been cancelled.", set()) is True
    assert bad("Your booking has been cancelled.", {"cancel_booking"}) is False
    assert bad("Shall I go ahead and cancel it?", set()) is False
    assert bad("Sorry, that time is already booked.", set()) is False
    assert bad("We are fully booked today.", set()) is False


def test_booking_tools_record_that_they_succeeded():
    reset()
    taken = []
    state = new_state()
    book = book_tool(state)
    with stub_booking(taken):
        book("2026-12-14T10:30", "Rajan")
        assert "book_appointment" not in state.get("ok_tools", set())    # only staged
        state["turn"] = 2
        book("2026-12-14T10:30", "Rajan")
    assert "book_appointment" in state["ok_tools"]

def test_only_a_real_cancel_counts_as_a_success():
    import session
    reset()
    state = new_state()
    saved = session.bookings.cancel
    session.bookings.cancel = lambda *a, **k: {"ok": True, "code": "AB12CD", "start_utc": "2030-01-07T04:30Z"}
    try:
        cancel = tool("cancel_booking", state)
        assert cancel("AB12CD")["error"] == "confirm_required"
        assert state.get("ok_tools", set()) == set()          # only asked to confirm: nothing happened yet
        state["turn"] = 2
        assert cancel("AB12CD")["ok"] is True
        assert state["ok_tools"] == {"cancel_booking"}
    finally:
        session.bookings.cancel = saved


# ---------- failed alerts and dead jobs ----------

@contextmanager
def patched_notify(send=None, tenant=None, dead_alerts=False):
    """Replace notify.send and the tenant lookup, and switch the dead-job alert on or off."""
    import notify, tenant_config as tc, crm.worker as cw
    saved = (notify.send, tc.load_tenant, cw.DEAD_JOB_ALERTS)
    if send:
        notify.send = send
    if tenant:
        tc.load_tenant = tenant
    cw.DEAD_JOB_ALERTS = dead_alerts
    try:
        yield
    finally:
        notify.send, tc.load_tenant, cw.DEAD_JOB_ALERTS = saved


def test_a_failed_telegram_send_is_queued_for_a_retry():
    import notify
    reset()
    saved_post, saved_disabled = notify._post, notify.log.disabled
    saved_token = os.environ.get("TELEGRAM_BOT_TOKEN")

    def down(*a, **k):
        raise OSError("telegram is down")
    notify._post, notify.log.disabled = down, True
    os.environ["TELEGRAM_BOT_TOKEN"] = "x"
    try:
        res = notify.send("telegram", "123", "Booking: Asha")
        assert res == {"ok": False, "error": "OSError", "queued": True}
        assert queue_count() == 1
        notify.send("telegram", "123", "again", retry=False)         # a failing retry is not queued again
        assert queue_count() == 1
    finally:
        notify._post, notify.log.disabled = saved_post, saved_disabled
        if saved_token is None:
            os.environ.pop("TELEGRAM_BOT_TOKEN", None)
        else:
            os.environ["TELEGRAM_BOT_TOKEN"] = saved_token
    c = connect()
    kind, payload = c.execute("SELECT kind, payload FROM crm_outbox").fetchone()
    c.close()
    assert kind == "alert"
    assert json.loads(payload) == {"channel": "telegram", "to": "123", "body": "Booking: Asha"}


def test_a_queued_alert_is_sent_by_the_worker_without_being_queued_again():
    reset()
    sent = []
    assert add("-", "alert", "alert:t1", {"channel": "telegram", "to": "123", "body": "hello"}) == 1
    with patched_notify(send=lambda ch, to, body, retry=True: sent.append((ch, to, body, retry)) or {"ok": True}):
        assert [process_one(StubBackend(STUB)), process_one(StubBackend(STUB))] == ["done", None]
    assert sent == [("telegram", "123", "hello", False)]
    assert rows()[0][0] == "done"


def test_a_queued_alert_that_keeps_failing_goes_dead_and_is_written_to_the_outbox_file():
    reset()
    sent = []

    def send(ch, to, body, retry=True):
        sent.append((ch, to, body, retry))
        return {"ok": ch == "outbox", "error": "URLError"}
    assert add("-", "alert", "alert:t2", {"channel": "telegram", "to": "123", "body": "hello"}) == 1
    t = time.time()
    with patched_notify(send=send, dead_alerts=True):
        got = [process_one(StubBackend(STUB), now=t + i * 1000) for i in range(4)]
    assert got == ["retry", "retry", "dead", None]
    status, attempts, ext, err = rows()[0]
    assert (status, attempts, err) == ("dead", 3, "URLError")
    assert sent[-1] == ("outbox", "123", "[Telegram failed, not delivered] hello", False)
    assert len(sent) == 4                                    # three Telegram tries, then the file


def test_a_dead_crm_job_tells_the_owner_once_and_only_when_it_is_dead():
    reset()
    sent = []
    owner = lambda t: {"notify": {"owner_to": "9", "owner_channel": "outbox"}}
    assert enqueue_booking(*A) == 1
    b, t = Flaky(99), time.time()
    with patched_notify(send=lambda ch, to, body, retry=True: sent.append((ch, to, body)) or {"ok": True},
                        tenant=owner, dead_alerts=True):
        assert [process_one(b, now=t), process_one(b, now=t + 1000)] == ["retry", "retry"]
        assert sent == []                                    # nothing while it can still be retried
        assert process_one(b, now=t + 2000) == "dead"
        assert process_one(b, now=t + 3000) is None
    assert len(sent) == 1
    ch, to, body = sent[0]
    assert (ch, to) == ("outbox", "9")
    assert "CRM sync failed for good" in body and "booking" in body and "503 from CRM" in body


def test_a_dead_job_without_an_owner_contact_or_a_working_lookup_does_not_crash():
    for tenant in (lambda t: {}, lambda t: 1 / 0):
        reset()
        sent = []
        assert enqueue_booking(*A) == 1
        with patched_notify(send=lambda ch, to, body, retry=True: sent.append(body) or {"ok": True},
                            tenant=tenant, dead_alerts=True):
            assert [process_one(Flaky(1, exc=PermanentError)), process_one(StubBackend(STUB))] == ["dead", None]
        assert sent == []
        assert rows()[0][0] == "dead"

def test_purge_deletes_only_old_finished_data_and_only_with_apply():
    import purge
    reset()
    day = 86400
    old, new = time.time() - 200 * day, time.time() - 5 * day

    # CRM jobs: only the old finished one may go
    def job(key, status, created):
        add("demo", "note", key, {"x": 1})
        c = connect()
        c.execute("UPDATE crm_outbox SET status=?, created_at=? WHERE idem_key=?", (status, created, key))
        c.commit()
        c.close()
    job("old-done", "done", old)
    job("old-dead", "dead", old)
    job("old-pending", "pending", old)
    job("new-done", "done", new)

    # wrong-code records, notes, bookings
    bookings.record_code_failure("demo", "+911111111111", now=old)
    bookings.record_code_failure("demo", "+912222222222", now=new)
    d = bookings.db()
    with d:
        d.execute("INSERT INTO notes(tenant_id, call_id, note, created_at) VALUES ('demo','c1','old note','2020-01-01 00:00:00')")
        d.execute("INSERT INTO notes(tenant_id, call_id, note) VALUES ('demo','c2','new note')")
        d.execute("INSERT INTO bookings(tenant_id, start_utc, caller_name, code) VALUES ('demo','2020-01-01T10:00Z','Old','OLD111')")
        d.execute("INSERT INTO bookings(tenant_id, start_utc, caller_name, code) VALUES ('demo','2099-01-01T10:00Z','Future','NEW111')")
    d.close()

    # call files in a temporary folder, never the real calls/
    tmp = tempfile.TemporaryDirectory()
    root = pathlib.Path(tmp.name)
    (root / "demo").mkdir()
    files = {"old.jsonl": old, "old.txt": old, "new.jsonl": new}
    for name, mtime in files.items():
        p = root / "demo" / name
        p.write_text("x")
        os.utime(p, (mtime, mtime))
    keep = root / "demo" / "old.wav"            # other file types are never touched
    keep.write_text("x")
    os.utime(keep, (old, old))
    purge.CALLS_DIR = str(root)

    def run(*args):
        sys.argv = ["purge.py", "--days", "90", *args]
        out = io.StringIO()
        with redirect_stdout(out):
            purge.main()
        return out.getvalue()

    def counts():
        c = connect()
        jobs = sorted(r[0] for r in c.execute("SELECT idem_key FROM crm_outbox"))
        c.close()
        d = bookings.db()
        fails = d.execute("SELECT COUNT(*) FROM code_failures").fetchone()[0]
        notes = d.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
        books = d.execute("SELECT COUNT(*) FROM bookings").fetchone()[0]
        d.close()
        return jobs, fails, notes, books, sorted(p.name for p in (root / "demo").iterdir())

    before = counts()
    out = run("--notes", "--bookings")                    # dry run: nothing may change
    assert "Nothing was changed" in out, out
    assert counts() == before, "a dry run must not delete anything"

    run()                                                 # --apply missing the extras: notes and bookings stay
    assert counts() == before, "still a dry run"

    out = run("--apply")                                  # logs, finished jobs, wrong-code records only
    jobs, fails, notes, books, names = counts()
    assert jobs == ["new-done", "old-dead", "old-pending"], jobs
    assert fails == 1, fails
    assert (notes, books) == (2, 2), "notes and bookings need their own flags"
    assert names == ["new.jsonl", "old.wav"], names

    run("--apply", "--notes", "--bookings")
    jobs, fails, notes, books, names = counts()
    assert (notes, books) == (1, 1), (notes, books)
    d = bookings.db()
    assert d.execute("SELECT note FROM notes").fetchone()[0] == "new note"
    assert d.execute("SELECT caller_name FROM bookings").fetchone()[0] == "Future"
    d.close()
    assert jobs == ["new-done", "old-dead", "old-pending"], "waiting and dead jobs are never deleted"
    purge.CALLS_DIR = "calls"
    tmp.cleanup()


if __name__ == "__main__":
    # Runs every function whose name starts with test_, so a new test cannot be forgotten.
    tests = [f for name, f in sorted(globals().items()) if name.startswith("test_") and callable(f)]
    for t in tests:
        t()
        print("ok  ", t.__name__)
    reset()
    import glob
    for f in glob.glob("test_*.db"):
        try:
            os.remove(f)
        except OSError:
            pass
    print(f"all {len(tests)} passed")