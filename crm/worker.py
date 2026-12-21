import json, os, time, sqlite3, logging
from .outbox import connect
from .base import RetryableError, PermanentError

MAX_ATTEMPTS= 3
log = logging.getLogger("voicedesk.crm.worker")
# Tests set DEAD_JOB_ALERTS=0 so a dead job in a test never sends a message.
DEAD_JOB_ALERTS = os.environ.get("DEAD_JOB_ALERTS", "1") != "0"

def _run(backend, kind, p, idem_key):
    if kind == "alert":                  # an owner alert whose first send failed; no CRM backend involved
        import notify
        res = notify.send(p["channel"], p["to"], p["body"], retry=False)
        if not res.get("ok"):
            raise RetryableError(res.get("error", "send failed"))
        return "sent"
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


def _tell_owner_dead(row, error):
    """A job will not be retried. Tell the owner, or for a failed alert leave it in outbox.jsonl. Never raises."""
    if not DEAD_JOB_ALERTS:
        return
    try:
        import notify, tenant_config as tc
        if row["kind"] == "alert":       # the alert itself failed for good: write it where the owner can find it
            p = json.loads(row["payload"])
            notify.send("outbox", p["to"], "[Telegram failed, not delivered] " + p["body"], retry=False)
            return
        n = tc.load_tenant(row["tenant_id"]).get("notify") or {}
        if n.get("owner_to"):
            notify.send(n.get("owner_channel", "outbox"), n["owner_to"],
                        f"CRM sync failed for good\nJob: {row['kind']} (#{row['id']})\n"
                        f"Error: {notify._clean(error, 100)}\n"
                        "After fixing the cause, run: python crm_admin.py requeue")
    except Exception:
        log.exception("could not alert the owner about dead job #%s", row["id"])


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
    error = ""
    try:
        ext = _run(backend, row["kind"], p, row["idem_key"])
    except RetryableError as e:
        error = str(e)
        if attempts >= MAX_ATTEMPTS:
            c.execute("UPDATE crm_outbox SET status='dead', attempts=?, last_error=? WHERE id=?", (attempts, str(e), row['id']))
            result= "dead"
        else:
            delay= 15 * 2 ** (attempts - 1)
            c.execute("UPDATE crm_outbox SET attempts=?, next_attempt_at=?, last_error=? WHERE id=?", (attempts, now + delay, str(e), row["id"]))
            result= "retry"
    except PermanentError as e:
        error = str(e)
        c.execute("UPDATE crm_outbox SET status='dead', attempts=?, last_error=? WHERE id=?",
                  (attempts, str(e), row["id"]))
        result = "dead"
    else:
        c.execute("UPDATE crm_outbox SET status='done', attempts=?, external_id=?, last_error=NULL"
                  " WHERE id=?", (attempts, ext, row["id"]))
        result = "done"
    c.commit()
    c.close()
    if result == "dead":                 # after the commit, so the alert's own queue write can't hit a lock
        _tell_owner_dead(row, error)
    return result