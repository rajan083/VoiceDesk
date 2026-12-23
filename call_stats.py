"""Numbers from the call logs: calls, minutes, how calls ended, outcomes, and what the documents could not answer.
Run from the VoiceDesk folder.

  python call_stats.py <tenant>              all calls
  python call_stats.py <tenant> --days 7     only calls from the last 7 days
  python call_stats.py <tenant> > stats.md   save it

Set AUDIO_COST_PER_MIN in .env to your price per minute of live audio to get a cost estimate. Without it, no cost
is shown. Minutes run from the first to the last line of a call log, so quiet time after the last logged event is
not counted: read them as a minimum. Calls with no "end" line show as hung_up."""

import collections, os, pathlib, sys, time, statistics
from datetime import datetime
from zoneinfo import ZoneInfo
from dotenv import load_dotenv

import tenant_config as tc
from calllog import read_call

load_dotenv()

EARLY= ("silence", "time_wasting")

def _ok(r, name):
    return r.get("role") == "tool" and r.get("text") == name and (r.get("result") or {}).get("ok") is True

def one_call(path):
    rows= read_call(path)
    if not rows:
        return None
    booked= {r["result"].get("code") for r in rows if _ok(r, "book_appointment") and not r["result"].get("cached") and r["result"].get("code")}
    outcome= ""
    summary= path.with_suffix(".summary.txt")
    if summary.exists():
        for line in summary.read_text(encoding="utf-8").splitlines():
            if line.lower().startswith("outcome:"):
                outcome= line.split(":", 1)[1].strip().lower()
    return{
        "start": rows[0]["t"],
        "secs": max(0.0, rows[-1]["t"] - rows[0]["t"]),
        "spoke": any(r.get("role") == "caller" for r in rows),
        "end": next((r["text"] for r in reversed(rows) if r.get("role") == "end"), "hung_up"),
        "booked": len(booked),
        "moved": sum(_ok(r, "reschedule_booking") for r in rows),
        "cancelled": sum(_ok(r, "cancel_booking") for r in rows),
        "leads": sum(_ok(r, "save_lead") for r in rows),
        "notes": sum(_ok(r, "save_note") for r in rows),
        "transfers": sum(_ok(r, "transfer_to_owner") for r in rows),
        "guards": [r.get("text") for r in rows if r.get("role")=="guard"],
        "latency": [r["ms"] for r in rows if r.get("role") == "metric" and r.get("text") == "first_audio_ms" and "ms" in r],
        "unanswered": [" ".join(str((r.get("args") or {}).get("query", "")).lower().split()) for r in rows if r.get("role")=="tool" and r.get("text")=="search_documents" and not (r.get("result") or {}).get("hits")],
        "outcome": outcome or "(no summary)",
    }

def load(tenant_id, days=None):
    sch= tc.load_tenant(tenant_id).get("scheduling") or {}
    tz= ZoneInfo(sch.get("timezone", "UTC"))
    cutoff= time.time()-days*86400 if days else 0
    calls=[]
    for p in sorted(pathlib.Path("calls", tenant_id).glob("*.jsonl")):
        c= one_call(p)
        if c and c["start"] >= cutoff:
            c["day"] = datetime.fromtimestamp(c["start"], tz).strftime("%Y-%m-%d")
            calls.append(c)
    return calls

def _table(headers, rows):
    out= ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    return out + ["| " + " | ".join(str(x) for x in r) + " |" for r in rows]

def _m(secs):
    return f"{secs / 60:.1f}"

def report(tenant_id, days=None):
    cfg = tc.load_tenant(tenant_id)
    calls = load(tenant_id, days)
    title = f"# {cfg['business_name']}: call statistics" + (f" (last {days} days)" if days else "")
    if not calls:
        return title + "\n\nNo calls found."
    n, total = len(calls), sum(c["secs"] for c in calls)
    total_of = lambda key: sum(c[key] for c in calls)
    price = float(os.environ.get("AUDIO_COST_PER_MIN") or 0)
    early = [c for c in calls if c["end"] in EARLY]
    capped = [c for c in calls if c["end"] == "time_limit"]

    lines = [title, "",
             f"- Calls: {n}, of which {sum(1 for c in calls if not c['spoke'])} had no caller speech",
             f"- Logged minutes: {_m(total)} (average {_m(total / n)}, longest {_m(max(c['secs'] for c in calls))})",
             f"- Bookings made: {total_of('booked')}, moved: {total_of('moved')}, cancelled: {total_of('cancelled')}, "
             f"leads: {total_of('leads')}, notes: {total_of('notes')}, transfers: {total_of('transfers')}",
             f"- Ended early by the server (silence or time-wasting): {len(early)} calls, "
             f"{_m(sum(c['secs'] for c in early))} minutes in total",
             f"- Ran into the call-length limit: {len(capped)} calls"]
    if price:
        lines.append(f"- Estimated audio cost: {total / 60 * price:.2f} in total, {total / 60 * price / n:.2f} per call "
                     f"(minutes x AUDIO_COST_PER_MIN={price:g}; an estimate, not a bill)")

    days_seen = collections.defaultdict(lambda: [0, 0.0, 0, 0])
    for c in calls:
        d = days_seen[c["day"]]
        d[0] += 1
        d[1] += c["secs"]
        d[2] += c["booked"]
        d[3] += c["leads"]
    lines += ["", "## Calls per day", ""]
    lines += _table(["Day", "Calls", "Minutes", "Bookings", "Leads"],
                    [(day, v[0], _m(v[1]), v[2], v[3]) for day, v in sorted(days_seen.items())])

    ends = collections.defaultdict(lambda: [0, 0.0])
    for c in calls:
        ends[c["end"]][0] += 1
        ends[c["end"]][1] += c["secs"]
    lines += ["", "## How calls ended", ""]
    lines += _table(["Reason", "Calls", "Average minutes", "Total minutes"],
                    [(k, v[0], _m(v[1] / v[0]), _m(v[1])) for k, v in sorted(ends.items(), key=lambda kv: -kv[1][0])])

    lines += ["", "## Outcomes (from the call summaries)", ""]
    lines += _table(["Outcome", "Calls"], collections.Counter(c["outcome"] for c in calls).most_common())

    latency = [ms for c in calls for ms in c["latency"]]
    guards = collections.Counter(g for c in calls for g in c["guards"])
    lines += ["", "## Quality", ""]
    lines.append(f"- First audio: median {statistics.median(latency):.0f} ms, average {sum(latency) / len(latency):.0f} ms, "
                 f"slowest {max(latency)} ms ({len(latency)} replies)" if latency else "- First audio: no timings logged")
    lines.append("- Guards fired: " + (", ".join(f"{k} {v}" for k, v in guards.most_common()) if guards else "none"))

    missed = collections.Counter(q for c in calls for q in c["unanswered"] if q)
    lines += ["", "## Questions the documents could not answer (add these to the knowledge base)", ""]
    lines += [f"- {q} ({k}x)" for q, k in missed.most_common(10)] or ["- none"]
    return "\n".join(lines)

if __name__ == "__main__":
    args = sys.argv[1:]
    days=None
    if "--days" in args:
        i = args.index("--days")
        try:
            days= int(args[i+1])
        except (IndexError, ValueError):
            sys.exit(__doc__)
        del args[i:i + 2]
    if len(args) != 1:
        sys.exit(__doc__)
    tenant_id= tc.resolve_tenant(args[0])
    if not tenant_id:
        sys.exit(f"no tenant matches {args[0]!r}")
    print(report(tenant_id, days))