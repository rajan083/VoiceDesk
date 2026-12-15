"""CRM queue tools. Run from the VoiceDesk folder.

  python crm_admin.py status                 counts by status, the age of the oldest waiting job, every dead job
  python crm_admin.py requeue                put dead jobs back in the queue (after you fixed the cause)
  python crm_admin.py reconcile              list bookings that never reached the queue (changes nothing)
  python crm_admin.py reconcile --apply      queue them
  python crm_admin.py reconcile --since 2026-12-15 [--apply]    only bookings created on or after that date

`status` exits with code 1 when a dead job exists, so a scheduled task can notice it.
Reconcile skips bookings without a phone number, because the booking tools never queue those either.
Run it with --since before the first real CRM backend goes live, or every old test booking is sent."""
import sys, time

from dotenv import load_dotenv

load_dotenv()                      # VOICEDESK_DB comes from .env, like the other scripts

import bookings
from crm.outbox import connect, add


def status():
    c = connect()
    counts = dict(c.execute("SELECT status, COUNT(*) FROM crm_outbox GROUP BY status").fetchall())
    oldest = c.execute("SELECT MIN(created_at) FROM crm_outbox WHERE status='pending'").fetchone()[0]
    dead = c.execute("SELECT id, tenant_id, kind, attempts, last_error FROM crm_outbox"
                     " WHERE status='dead' ORDER BY id").fetchall()
    c.close()
    print("queue:", counts or "empty")
    if oldest:
        print(f"oldest waiting job: {(time.time() - oldest) / 60:.0f} minutes old")
    for r in dead:
        print(f"  dead #{r[0]}  {r[2]}  tenant={r[1]}  tries={r[3]}  error={r[4]}")
    return 1 if dead else 0


def requeue():
    c = connect()
    n = c.execute("UPDATE crm_outbox SET status='pending', attempts=0, next_attempt_at=0"
                  " WHERE status='dead'").rowcount
    c.commit()
    c.close()
    print(f"{n} dead job(s) put back in the queue")
    return 0


def reconcile(apply=False, since=None):
    """Return (kind, tenant, key, payload) for every booking or cancel the queue has never seen."""
    q = connect()
    have = {r[0] for r in q.execute("SELECT idem_key FROM crm_outbox")}
    q.close()
    sql = "SELECT tenant_id, start_utc, caller_name, caller_phone, service, code, status FROM bookings"
    args = ()
    if since:
        sql += " WHERE created_at >= ?"
        args = (since,)
    with bookings.db() as c:
        rows = c.execute(sql + " ORDER BY id", args).fetchall()

    missing = []
    for tenant, start, name, phone, service, code, state in rows:
        if not phone:
            continue                                   # never queued by design
        bkey = f"booking:{tenant}:{start}:{code}"
        ckey = f"cancel:{tenant}:{start}:{code}"
        if bkey not in have:
            missing.append(("booking", tenant, bkey, {
                "call_id": "reconcile", "caller_name": name, "phone": phone,
                "start_utc": start, "service": service, "code": code}))
        if state == "cancelled" and ckey not in have:
            missing.append(("cancel", tenant, ckey, {
                "call_id": "reconcile", "code": code, "start_utc": start, "booking_idem_key": bkey}))
    if apply:
        for kind, tenant, key, payload in missing:      # booking first, then its cancel: ids stay in order
            add(tenant, kind, key, payload)
    return missing


def main(argv):
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "status":
        return status()
    if cmd == "requeue":
        return requeue()
    if cmd == "reconcile":
        since = argv[argv.index("--since") + 1] if "--since" in argv else None
        apply = "--apply" in argv
        missing = reconcile(apply=apply, since=since)
        for kind, tenant, key, _ in missing:
            print(("queued   " if apply else "missing  ") + key)
        print(f"{len(missing)} job(s) {'queued' if apply else 'missing (nothing changed; add --apply to queue them)'}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))