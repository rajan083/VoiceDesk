"""Does the Live model search the documents before it answers, and does it get the right page?

    python live_eval.py <tenant id | number | name> [--n 12]

Sends each question from eval/<tenant>.jsonl (made by eval_draft.py) as text to a fresh Live session that has
only the search_documents tool, so it books nothing. Its call logs are deleted afterwards.
Use fake or demo data only: the free tier lets Google use what you send."""
import asyncio, json, os, re, sys, time

from agent import prepare, client, MODEL
from session import LiveSession

BASE = os.path.dirname(os.path.abspath(__file__))


def text(h):
    return json.dumps(h, ensure_ascii=False, default=str)


def is_match(hits, q):
    stem = os.path.splitext(q.get("source_pdf", ""))[0]
    for h in hits:
        t = text(h)
        if re.search(re.escape(q["title"]) + r"(?!\d)", t):
            return True
        if stem and q.get("page") and stem in t and re.search(r"page\W{1,4}%s(?!\d)" % re.escape(str(q["page"])), t):
            return True
    return False


async def ask(tenant_id, q):
    call = LiveSession(tenant_id, client, MODEL, only=["search_documents"])
    call.caller_said = q["q"]
    async with client.aio.live.connect(model=call.live_model, config=call.live_config) as session:
        await session.send_realtime_input(text=q["q"])
        deadline, done = time.time() + 45, False
        while not done and time.time() < deadline:
            async for msg in session.receive():
                # a turn also "completes" when the model calls a tool, so wait for a turn with spoken words
                if await call.handle(session, msg) and call.last_turn.get("said"):
                    done = True
                    break
        if not done:
            raise TimeoutError("no spoken answer in 45 s")
        await asyncio.gather(*call._tasks, return_exceptions=True)
    call.log.path.unlink(missing_ok=True)
    return call


async def main(tenant_arg, n):
    tenant_id, _ = prepare(tenant_arg)
    path = os.path.join(BASE, "eval", f"{tenant_id}.jsonl")
    qs = [json.loads(l) for l in open(path, encoding="utf-8") if l.strip()][:n]
    rows, live_model = [], None
    for i, q in enumerate(qs, 1):
        try:
            call = await ask(tenant_id, q)
        except Exception as e:
            print(f"{i}/{len(qs)} failed: {type(e).__name__}: {e}")
            continue
        t, live_model = call.last_turn, call.live_model
        row = {"q": q, "searched": "search_documents" in call.all_tools, "right": is_match(call.hits_seen, q),
               "guards": t["guards"], "said": t["said"]}
        rows.append(row)
        print(f"{i}/{len(qs)} [{q['lang']}] searched={row['searched']} right_page={row['right']} "
              f"guards={row['guards'] or '-'}")
        if not row["right"]:
            print(f"      wanted page {q['page']}; searched for: {call.queries_seen}")
        await asyncio.sleep(1)
    if not rows:
        sys.exit("no question completed")

    def pct(k, sub=None):
        sub = rows if sub is None else sub
        return f"{100 * sum(1 for r in sub if r[k]) / len(sub):.0f}%" if sub else "-"

    print(f"\n{len(rows)} questions on {tenant_id}, model {live_model}")
    print(f"searched before answering: {pct('searched')}   right page among the passages: {pct('right')}")
    for lang in ("english", "hinglish"):
        sub = [r for r in rows if r["q"]["lang"] == lang]
        if sub:
            print(f"  {lang}: searched {pct('searched', sub)}, right page {pct('right', sub)}")
    flagged = sum(1 for r in rows if "unsourced_number" in r["guards"])
    print(f"answers with a number that no source contains: {100 * flagged / len(rows):.0f}%")
    for r in rows:
        if not r["searched"] or "unsourced_number" in r["guards"]:
            print(f"- [{r['q']['lang']}] {r['q']['q']}\n    searched={r['searched']} guards={r['guards']}\n"
                  f"    said: {r['said'][:160]!r}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    n = int(sys.argv[sys.argv.index("--n") + 1]) if "--n" in sys.argv else 12
    asyncio.run(main(sys.argv[1], n))