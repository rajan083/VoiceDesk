"""Delete old call data. Run from the VoiceDesk folder. A dry run unless you add --apply.

  python purge.py                       what would go with the default of 90 days
  python purge.py --days 30 --apply     delete call logs and summaries older than 30 days, finished CRM jobs,
                                        and old wrong-code records
  python purge.py --days 90 --notes --bookings --apply     also the saved notes and past bookings

Call logs hold what callers said, and the database holds names and numbers, so decide how long to keep them.
Waiting and dead CRM jobs are never deleted here: they still need to be sent or looked at."""
import argparse, pathlib, time

from dotenv import load_dotenv

load_dotenv()                      # VOICEDESK_DB comes from .env, like the other scripts

import bookings
from crm.outbox import connect

CALLS_DIR = "calls"                # the test points this at a temporary folder

def old_files(cutoff):
    root = pathlib.Path(CALLS_DIR)
    if not root.is_dir():
        return []
    return [p for p in root.rglob("*") if p.is_file() and p.suffix in (".jsonl", ".txt")
            and p.stat().st_mtime < cutoff]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=90, help="keep this many days (default 90)")
    ap.add_argument("--apply", action="store_true", help="really delete; without it nothing changes")
    ap.add_argument("--notes", action="store_true", help="also delete saved caller notes")
    ap.add_argument("--bookings", action="store_true", help="also delete bookings whose time has passed")
    a = ap.parse_args()
    if a.days < 1:
        raise SystemExit("--days must be at least 1")
    cutoff = time.time() - a.days * 86400
    cutoff_text = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(cutoff))
    cutoff_slot = time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(cutoff))

    files = old_files(cutoff)
    print(f"{'Deleting' if a.apply else 'Would delete'} data older than {a.days} days:")
    print(f"  call log and summary files: {len(files)}")
    if a.apply:
        for p in files:
            p.unlink()

    c = connect()                                    # also creates crm_outbox if it is missing
    bookings.db().close()                            # creates the other tables if they are missing
    c.close()
    d = bookings.db()
    with d:
        steps = [("finished CRM jobs", "DELETE FROM crm_outbox WHERE status='done' AND created_at < ?", (cutoff,)),
                 ("wrong-code records", "DELETE FROM code_failures WHERE created_at < ?", (cutoff,))]
        if a.notes:
            steps.append(("notes", "DELETE FROM notes WHERE created_at < ?", (cutoff_text,)))
        if a.bookings:
            steps.append(("past bookings", "DELETE FROM bookings WHERE start_utc < ?", (cutoff_slot,)))
        for name, sql, args in steps:
            if a.apply:
                n = d.execute(sql, args).rowcount
            else:
                n = d.execute(sql.replace("DELETE FROM", "SELECT COUNT(*) FROM", 1), args).fetchone()[0]
            print(f"  {name}: {n}")
    d.close()
    if not a.apply:
        print("Nothing was changed. Add --apply to delete.")


if __name__ == "__main__":
    main()
