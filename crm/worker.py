import json, time, sqlite3
from .outbox import connect
from .base import RetryableError, PermanentError

MAX_ATTEMPTS= 3

def _run(backend, kind, p, idem_key):
    if kind == "booking":
        cid = backend.upsert_contact(p["phone"], p["caller_name"])
        return backend.create_appointment(cid, start_utc=p["start_utc"], service=p["service"], code=p["code"], idem_key=idem_key)
    if kind == "cancel":
        return backend.cancel_appointment(booking_idem_key=p["booking_idem_key"], code=p["code"], idem_key=idem_key)
    
    if kind == "lead":
        cid = backend.upsert_contact(p["phone"], p["caller_name"])
        return backend.create_lead(cid, need=p["need"], address=p["address"],
                                   callback_time=p["callback_time"], idem_key=idem_key)
    if kind in ("note", "summary"):
        cid = backend.upsert_contact(p["phone"], None)       # name unknown here
        return backend.add_note(cid, kind=kind, text=p["text"], call_id=p["call_id"], idem_key=idem_key)
    
    raise PermanentError(f"unknown job kind {kind!r}")


def process_one(backend, now=None):
    now= time.time() if now is None else now
    c= connect()
    c.row_factory= sqlite3.Row
    row= c.execute("SELECT * FROM crm_outbox WHERE status='pending' AND next_attempt_at <=? ORDER BY id LIMIT 1", (now,)).fetchone()
    if row is None:
        c.close()
        return None
    p= json.loads(row['payload'])
    attempts= row["attempts"]+1
    try:
        ext = _run(backend, row["kind"], p, row["idem_key"])
    except RetryableError as e:
        if attempts >= MAX_ATTEMPTS:
            c.execute("UPDATE crm_outbox SET status='dead', attempts=?, last_error=? WHERE id=?", (attempts, str(e), row['id']))
            result= "dead"
        else:
            delay= 15 * 2 ** (attempts - 1)
            c.execute("UPDATE crm_outbox SET attempts=?, next_attempt_at=?, last_error=? WHERE id=?", (attempts, now + delay, str(e), row["id"]))
            result= "retry"
    except PermanentError as e:
        c.execute("UPDATE crm_outbox SET status='dead', attempts=?, last_error=? WHERE id=?",
                  (attempts, str(e), row["id"]))
        result = "dead"
    else:
        c.execute("UPDATE crm_outbox SET status='done', attempts=?, external_id=?, last_error=NULL"
                  " WHERE id=?", (attempts, ext, row["id"]))
        result = "done"
    c.commit()
    c.close()
    return result