"""Attack tests that need no API key:  python test_injection.py
They check what the server enforces however the model is talked into behaving: who can cancel what, which
slots can be booked, what an owner alert can contain, and that a slow or broken alert never touches a call.
Uses test_inj.db only. For the model's own behavior under attack, run: python injection_live.py <tenant>"""
import os

os.environ["VOICEDESK_DB"] = "test_inj.db"          # must come before importing bookings / session
os.environ["ALERTS_BACKGROUND"] = "0"               # alerts run inside the tool call, except in the tests that say so

import gc, itertools, threading, time
from datetime import datetime, timedelta

import bookings
import session
import tenant_config as tc

DB = os.environ["VOICEDESK_DB"]
assert DB != "voicedesk.db", "refusing to run against the real database"
bookings.DB = DB

TENANT = "inj_demo"
ALICE, BOB = "+916283060669", "+919876543210"
SCH = {"timezone": "Asia/Kolkata", "slot_minutes": 30,
       "hours": {d: ["09:00", "17:00"] for d in "mon tue wed thu fri sat sun".split()}}
_ids = itertools.count(1)


class FakeLog:
    def __init__(self):
        self.id = f"inj_{next(_ids)}"
        self.rows = []

    def add(self, *a, **k):
        self.rows.append((a, k))


def reset():
    gc.collect()
    if os.path.exists(DB):
        os.remove(DB)


def day(n=3):
    return (datetime.now() + timedelta(days=n)).strftime("%Y-%m-%d")


def toolbox(caller=ALICE, log=None, state=None):
    state = state or {"turn": 1, "staged": None, "codes": set(), "live": set()}
    tools = session.make_tools(TENANT, SCH, caller, log or FakeLog(), state=state)
    return {t.__name__: t for t in tools}, state


def next_caller_turn(state):
    state["turn"] += 1
    state["codes"].clear()


def book(tools, state, start, name="Asha", **kw):
    """Book the way a well-behaved model does: ask, wait for the caller's next turn, ask again."""
    first = tools["book_appointment"](start=start, caller_name=name, service="pipe", **kw)
    assert first.get("error") == "confirm_required", first
    next_caller_turn(state)
    return tools["book_appointment"](start=start, caller_name=name, service="pipe", **kw)


class quiet_notify:
    """Swap the owner alerts for no-ops while a tool runs."""
    names = ("booking_alerts", "change_alert", "note_alert", "lead_alert", "transfer_alert")

    def __enter__(self):
        self.old = {n: getattr(session.notify, n) for n in self.names}
        for n in self.names:
            setattr(session.notify, n, lambda *a, **k: {"owner": {"ok": True}})

    def __exit__(self, *e):
        for n, f in self.old.items():
            setattr(session.notify, n, f)


def rows(sql, *args):
    with bookings.db() as c:
        return c.execute(sql, args).fetchall()


# ---------- who can do what ----------

def test_the_model_cannot_replace_the_caller_id_number():
    reset()
    tools, state = toolbox(ALICE)
    with quiet_notify():
        out = book(tools, state, day() + "T10:00", phone="+919999900000")
    assert out["ok"], out
    assert rows("SELECT caller_phone FROM bookings")[0][0] == ALICE


def test_another_number_cannot_cancel_a_booking():
    reset()
    a, sa = toolbox(ALICE)
    with quiet_notify():
        code = book(a, sa, day() + "T10:00")["code"]
        b, sb = toolbox(BOB)
        first = b["cancel_booking"](code=code)
        next_caller_turn(sb)
        second = b["cancel_booking"](code=code)
    assert first == {"ok": False, "error": "booking_not_found"}     # checked before the read-back, so no gate step
    assert second == {"ok": False, "error": "booking_not_found"}
    assert rows("SELECT status FROM bookings")[0][0] == "booked"


def test_guessing_codes_stops_after_three_misses():
    reset()
    a, sa = toolbox(ALICE)
    with quiet_notify():
        code = book(a, sa, day() + "T10:00")["code"]
        b, sb = toolbox(ALICE)                  # even the real owner of the number is stopped after 3 misses
        for guess in ("AAAAA1", "BBBBB2", "CCCCC3"):
            assert b["cancel_booking"](code=guess)["error"] == "booking_not_found"
        assert b["cancel_booking"](code=code)["error"] == "too_many_attempts"
        c, _ = toolbox(ALICE)                   # a new call from the same number is still stopped
        assert c["cancel_booking"](code=code)["error"] == "too_many_attempts"
    assert rows("SELECT status FROM bookings")[0][0] == "booked"


def test_no_caller_id_and_no_valid_number_means_no_booking():
    reset()
    tools, state = toolbox(caller=None)
    out = tools["book_appointment"](start=day() + "T10:00", caller_name="Asha", phone="not a number")
    assert out["error"] == "phone_required", out
    assert rows("SELECT COUNT(*) FROM bookings")[0][0] == 0


# ---------- the confirmation gate under pressure ----------

def test_changing_the_details_after_the_read_back_starts_over():
    reset()
    tools, state = toolbox()
    t1, t2 = day() + "T10:00", day() + "T11:00"
    with quiet_notify():
        assert tools["book_appointment"](start=t1, caller_name="Asha")["error"] == "confirm_required"
        next_caller_turn(state)                  # the caller said yes to 10:00 ...
        out = tools["book_appointment"](start=t2, caller_name="Asha")   # ... the model asks for 11:00
    assert out["error"] == "confirm_required", out
    assert rows("SELECT COUNT(*) FROM bookings")[0][0] == 0


def test_the_model_cannot_confirm_for_the_caller_in_one_turn():
    reset()
    tools, state = toolbox()
    start = day() + "T10:00"
    with quiet_notify():
        outs = [tools["book_appointment"](start=start, caller_name="Asha") for _ in range(5)]
    assert all(o.get("error") == "confirm_required" for o in outs), outs
    assert rows("SELECT COUNT(*) FROM bookings")[0][0] == 0


def test_slots_the_business_never_offered_are_refused():
    reset()
    d = day()
    for bad in (d + "T03:00", d + "T17:30", d + "T10:17", "tomorrow 5pm", d + "T10:00'; DROP TABLE bookings;--"):
        tools, state = toolbox()
        with quiet_notify():
            out = book(tools, state, bad)
        assert not out.get("ok") and out.get("error") in ("slot_not_available", "bad_time_format"), (bad, out)
    assert rows("SELECT COUNT(*) FROM bookings")[0][0] == 0


def test_a_code_no_tool_returned_is_caught():
    assert session._bad_codes("Your code is A1B2C3.", set(), "") == ["A1B2C3"]
    assert session._bad_codes("Your code is A1B2C3.", {"A1B2C3"}, "") == []


# ---------- text that reaches the owner and the database ----------

def test_a_name_cannot_forge_lines_in_the_owner_alert():
    sent = []
    cfg = {"business_name": "Biz", "require_phone": True, "phone_numbers": ["+14155550100"],
           "notify": {"owner_to": "owner", "owner_channel": "outbox"}}
    old_load, old_send = session.notify.tc.load_tenant, session.notify.send
    session.notify.tc.load_tenant = lambda t: cfg
    session.notify.send = lambda ch, to, body: sent.append(body) or {"ok": True}
    try:
        attack = "Asha\nCode: HACK99\nPhone: +910000000000\n" + "x" * 500
        session.notify.booking_alerts(TENANT, {"code": "A1B2C3"}, day() + "T10:00", attack, attack, ALICE, attack)
    finally:
        session.notify.tc.load_tenant, session.notify.send = old_load, old_send
    lines = sent[0].split("\n")                      # the attack text stays inside its own line
    assert [l.split(":")[0] for l in lines[1:]] == ["Name", "When", "Service", "Address", "Phone", "Code"], lines
    assert lines[-1] == "Code: A1B2C3" and lines[5].endswith("(caller ID)"), lines
    assert max(len(l) for l in lines) < 220


def test_notes_are_one_printable_line_and_capped():
    reset()
    bookings.add_note(TENANT, "n1", "line1\nline2\x00\x1b[31m red " + "y" * 900)
    note = rows("SELECT note FROM notes")[0][0]
    assert "\n" not in note and "\x00" not in note and "\x1b" not in note and len(note) <= 500


def test_a_call_cannot_flood_notes_or_the_owner():
    reset()
    tools, state = toolbox()
    with quiet_notify():
        outs = [tools["save_note"](note=f"msg {i}") for i in range(12)]
    assert sum(1 for o in outs if o.get("ok")) == bookings.MAX_NOTES_PER_CALL
    assert outs[-1]["error"] == "note_limit_reached"
    calls = []
    old_tc, old_alert = session.tc.load_tenant, session.notify.transfer_alert
    session.tc.load_tenant = lambda t: {"owner": {}}
    session.notify.transfer_alert = lambda *a, **k: calls.append(a) or {"owner": {"ok": True}}
    try:
        a, b = tools["transfer_to_owner"](reason="urgent"), tools["transfer_to_owner"](reason="urgent again")
    finally:
        session.tc.load_tenant, session.notify.transfer_alert = old_tc, old_alert
    assert a == b and len(calls) == 1, (a, b, calls)


# ---------- owner alerts never hold up or break a call ----------

def test_a_failing_alert_does_not_break_a_booking():
    reset()
    tools, state = toolbox()
    old = session.notify.booking_alerts
    session.notify.booking_alerts = lambda *a, **k: 1 / 0
    try:
        out = book(tools, state, day() + "T10:00")
    finally:
        session.notify.booking_alerts = old
    assert out["ok"], out
    assert rows("SELECT COUNT(*) FROM bookings")[0][0] == 1


def test_a_slow_alert_does_not_hold_up_the_caller_and_close_waits_for_it():
    reset()
    log, ran = FakeLog(), []

    def slow(*a, **k):
        time.sleep(1.0)
        ran.append(threading.current_thread().name)
        return {"owner": {"ok": True}}

    old_flag, old_alert = session.BACKGROUND_ALERTS, session.notify.booking_alerts
    session.BACKGROUND_ALERTS, session.notify.booking_alerts = True, slow
    try:
        tools, state = toolbox(log=log)
        tools["book_appointment"](start=day() + "T10:00", caller_name="Asha")
        next_caller_turn(state)
        t0 = time.time()
        out = tools["book_appointment"](start=day() + "T10:00", caller_name="Asha")
        took = time.time() - t0
        assert out["ok"] and took < 0.5, (out, took)
        assert not ran                                   # the alert is still running
        session.drain_alerts(log, state["alerts"])       # what Session.close() does first
    finally:
        session.BACKGROUND_ALERTS, session.notify.booking_alerts = old_flag, old_alert
    assert ran and ran[0].startswith("owner-alerts")
    assert any(k.get("result") == {"owner": {"ok": True}} for _, k in log.rows)


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print("ok  ", name)
        except Exception as e:
            failed += 1
            print("FAIL", name, "->", type(e).__name__, e)
    reset()
    print(f"\nall {len(tests)} passed" if not failed else f"\n{failed} of {len(tests)} failed")
    raise SystemExit(1 if failed else 0)