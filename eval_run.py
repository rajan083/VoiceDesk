"""Measure retrieval. Usage: python eval_run.py <tenant_id>
Reads eval/<tenant_id>.jsonl (from eval_draft.py)."""
import json, os, re, statistics, sys
from dotenv import load_dotenv
load_dotenv()
import rag_pipeline as rag

BASE = os.path.dirname(os.path.abspath(__file__))
tenant = sys.argv[1]
qs = [json.loads(l) for l in open(os.path.join(BASE, "eval", f"{tenant}.jsonl"), encoding="utf-8") if l.strip()]

try:
    r = json.load(open(os.path.join(BASE, "tenants", tenant, "config.json"), encoding="utf-8")).get("retrieval", {})
except Exception:
    r = {}
TOP_K, MIN_SCORE = r.get("top_k", 5), r.get("min_score", rag.MIN_SCORE)

def text(h):
    return h if isinstance(h, str) else json.dumps(h, ensure_ascii=False, default=str)

def score(h):
    if isinstance(h, dict):
        for k in ("score", "similarity"):
            if k in h:
                return float(h[k])
    return None

def is_match(h, q):
    t = text(h)
    if re.search(re.escape(q["title"]) + r"(?!\d)", t):
        return True
    stem = os.path.splitext(q.get("source_pdf", ""))[0]
    return bool(stem and q.get("page") and stem in t and re.search(r"page\W{1,4}%s(?!\d)" % re.escape(str(q["page"])), t))

def rank(hits, q):
    for i, h in enumerate(hits):
        if is_match(h, q):
            return i
    return None

def run(q, tier, min_score):
    return rag.search(tenant, q["q"], top_k=5 if min_score < 0 else TOP_K, min_score=min_score, tier=tier) or []

rows = []
shown = False
for q in qs:
    c = run(q, "concept", -1.0)
    w = run(q, "raw", -1.0)
    s = run(q, "concept", MIN_SCORE) or run(q, "raw", MIN_SCORE)
    rows.append((q, c, w, s))

def pct(n): return f"{100 * n / len(rows):.0f}%"
print(f"tenant {tenant}: {len(rows)} questions, config top_k={TOP_K} min_score={MIN_SCORE}\n")
for name, idx in (("concept tier", 1), ("raw tier", 2), ("as the call does (min_score applied)", 3)):
    ranks = [rank(r[idx], r[0]) for r in rows]
    h1 = sum(1 for x in ranks if x == 0)
    h5 = sum(1 for x in ranks if x is not None)
    empty = sum(1 for r in rows if not r[idx])
    print(f"{name}: right page first {pct(h1)}, in top 5 {pct(h5)}, nothing returned {pct(empty)}")
for lang in ("english", "hinglish"):
    sub = [r for r in rows if r[0]["lang"] == lang]
    if sub:
        k = sum(1 for r in sub if rank(r[3], r[0]) is not None)
        print(f"  {lang} (as the call does): in top 5 {100 * k / len(sub):.0f}%")

NEG = ["What's the weather like in Mumbai today?", "Can you recommend a good biryani place nearby?",
       "Do you repair laptops?", "Who won the cricket match yesterday?", "How do I reset my phone password?",
       "Aaj Mumbai mein mausam kaisa hai?", "Mujhe ek acchi shaadi ki jagah batao",
       "Kya aap laptop repair karte ho?", "Kal cricket match kaun jeeta?", "Mera phone ka password kaise reset karun?"]

neg_scores = []
for n in NEG:
    best = 0.0
    for tier in ("concept", "raw"):                     # a call tries concept first, then raw
        h = rag.search(tenant, n, top_k=1, min_score=-1.0, tier=tier) or []
        best = max(best, (score(h[0]) if h else None) or 0.0)
    neg_scores.append(best)

def right_score(r):
    i = rank(r[2], r[0])
    return None if i is None else (score(r[2][i]) or 0.0)

print("\nOff-topic questions: highest score they reach (should stay below min_score):")
print("  " + ", ".join(f"{x:.2f}" for x in sorted(neg_scores, reverse=True)))
print("\nmin_score   English kept   Hinglish kept   off-topic still answered")
for t in (0.0, 0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4):
    out = []
    for lang in ("english", "hinglish"):
        sub = [r for r in rows if r[0]["lang"] == lang]
        k = sum(1 for r in sub if (right_score(r) is not None and right_score(r) >= t))
        out.append(f"{100 * k / len(sub):.0f}%" if sub else "-")
    leak = sum(1 for x in neg_scores if x >= t)
    print(f"  {t:.2f}        {out[0]:>6}        {out[1]:>6}          {leak} of {len(NEG)}")

print("\nMISSES (as the call does):")
for q, c, w, s in rows:
    if rank(s, q) is None:
        got = [text(h)[:70].replace("\n", " ") for h in s[:2]] or ["(nothing returned)"]
        print(f"- [{q['lang']}] {q['q']}\n    wanted: {q['title']}\n    got: {got}")