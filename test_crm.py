import os, time, json
from datetime import datetime, date
from zoneinfo import ZoneInfo
import bookings

os.environ["VOICEDESK_DB"] = "test_crm.db"     # tests never touch voicedesk.db
STUB = "test_crm_stub.jsonl"

from crm.outbox import connect
from crm.producer import enqueue_booking, enqueue_cancel
from crm.stub import StubBackend
from crm.base import RetryableError, PermanentError
from crm.worker import process_one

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
    for f in ("test_crm.db", STUB):
        if os.path.exists(f):
            os.remove(f)


def rows():
    c = connect()
    r = c.execute("SELECT status, attempts, external_id, last_error FROM crm_outbox").fetchall()
    c.close()
    return r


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
    
def test_real_name():
    from session import _real_name as r
    assert r("Rajan") and r("Om")
    assert not (r(None) or r("") or r("not provided") or r("Unknown") or r("A"))


class FakeLog:
    id = "call_test"
    def add(self, *a, **k):
        pass

def book_tool():
    import session
    tools = session.make_tools("demo", {"timezone": "Asia/Kolkata"}, "+916283060669", FakeLog())
    return {t.__name__: t for t in tools}["book_appointment"]

def queue_count():
    c = connect()
    n = c.execute("SELECT COUNT(*) FROM crm_outbox").fetchone()[0]
    c.close()
    return n

def test_bad_name_is_refused_before_booking():
    import session
    reset()
    taken = []
    orig_book = session.bookings.book
    orig_alerts = session.notify.booking_alerts
    session.bookings.book = lambda *a, **k: taken.append(a) or {"ok": True, "code": "ZZ99ZZ"}
    session.notify.booking_alerts = lambda *a, **k: {}
    try:
        out = book_tool()("2026-12-14T10:30", "not provided")
    finally:
        session.bookings.book = orig_book
        session.notify.booking_alerts = orig_alerts
    assert out == {"ok": False, "error": "name_required"}
    assert taken == []
    assert queue_count() == 0



CFG = {"timezone": "Asia/Kolkata", "hours": {"mon": ["09:00", "17:00"]},
       "slot_minutes": 30, "min_notice_minutes": 0}
NOW = datetime(2030, 1, 6, 8, 0, tzinfo=ZoneInfo("Asia/Kolkata"))      # frozen clock, a Sunday
SLOT = datetime(2030, 1, 7, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))    # the Monday after

def test_cancel_frees_the_slot():
    orig_db = bookings.DB
    bookings.DB = "test_cancel.db"
    if os.path.exists("test_cancel.db"):
        os.remove("test_cancel.db")
    try:
        out = bookings.book("demo", CFG, "2030-01-07T10:00", "Asha Rao", "+916283060669", now=NOW)
        assert out["ok"]
        code = out["code"]
        assert SLOT not in bookings.free_slots("demo", CFG, date(2030, 1, 7), NOW)

        wrong = bookings.cancel("demo", code, "+910000000000", now=NOW)
        assert wrong == {"ok": False, "error": "booking_not_found"}

        assert bookings.cancel("demo", code, "+916283060669", now=NOW)["ok"] is True

        again = bookings.cancel("demo", code, "+916283060669", now=NOW)
        assert again == {"ok": False, "error": "booking_not_found" }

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
    

def tool(name):
    import session
    tools = session.make_tools("demo", {"timezone": "Asia/Kolkata"}, "+916283060669", FakeLog())
    return {t.__name__: t for t in tools}[name]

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
    
    

if __name__ == "__main__":
    test_duplicate_is_ignored()
    test_retry_then_done()
    test_gives_up()
    test_permanent_error_is_not_retried()
    test_bad_name_is_refused_before_booking()
    test_real_name()
    test_cancel_frees_the_slot()
    reset()
    print("all passed")