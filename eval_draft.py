"""Draft eval questions for one tenant.
Usage: python eval_draft.py <tenant_id> [--pages 12] [--force]
Writes eval/<tenant_id>.jsonl, one line per question. Delete the lines you don't want to keep."""
import argparse, json, os, random, re, sys, time
from dotenv import load_dotenv
load_dotenv()
from google import genai

BASE = os.path.dirname(os.path.abspath(__file__))
MODEL = os.getenv("DRAFT_MODEL", "gemini-3.1-flash-lite")
SKIP = {"index.md", "log.md", "changelog.md"}
FM = re.compile(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", re.S)

PROMPT = """Below is one page from a business's manual. Write two questions a customer might ask on a phone call that this page answers.
1. "english": natural spoken English.
2. "hinglish": Hindi written in Roman letters mixed with English, the way people really speak.
Rules: the answer must be on this page alone; do not copy sentences from it; do not say "page" or "manual"; keep each question under 20 words.
Return only JSON: {{"english": "...", "hinglish": "..."}}

PAGE:
{page}
"""

def pages(tenant):
    root = os.path.join(BASE, "kb", tenant)
    out = []
    for d, _, files in os.walk(root):
        for f in files:
            if not f.endswith(".md") or f.lower() in SKIP:
                continue
            text = open(os.path.join(d, f), encoding="utf-8").read()
            m = FM.match(text)
            if not m:
                continue
            meta = dict(l.split(":", 1) for l in m.group(1).splitlines() if ":" in l)
            meta = {k.strip(): v.strip() for k, v in meta.items()}
            body = m.group(2).strip()
            if len(body) < 400 or "title" not in meta:
                continue
            out.append({"title": meta["title"], "source_pdf": meta.get("source_pdf", ""),
                        "page": meta.get("page", ""), "body": body})
    return out

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("tenant")
    ap.add_argument("--pages", type=int, default=12)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    os.makedirs(os.path.join(BASE, "eval"), exist_ok=True)
    path = os.path.join(BASE, "eval", f"{a.tenant}.jsonl")
    if os.path.exists(path) and not a.force:
        sys.exit(f"{path} exists. Use --force to overwrite (this loses your edits).")
    ps = pages(a.tenant)
    if not ps:
        sys.exit("no usable pages found")
    random.seed(7)
    ps = random.sample(ps, min(a.pages, len(ps)))
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    n = 0
    with open(path, "w", encoding="utf-8") as fh:
        for p in ps:
            q = None
            for attempt in range(2):
                try:
                    r = client.models.generate_content(
                        model=MODEL, contents=PROMPT.format(page=p["body"][:3500]),
                        config={"response_mime_type": "application/json"})
                    q = json.loads(r.text)
                    break
                except Exception as e:
                    print("retry:", p["title"], str(e)[:100])
                    time.sleep(8)
            if not q:
                continue
            for lang in ("english", "hinglish"):
                if q.get(lang):
                    fh.write(json.dumps({"q": q[lang], "lang": lang, "title": p["title"],
                                         "source_pdf": p["source_pdf"], "page": p["page"]},
                                        ensure_ascii=False) + "\n")
                    n += 1
            print("ok:", p["title"])
            time.sleep(4)
    print(f"\n{n} questions written to {path}")
    print("Open it, delete the bad lines (unclear, not answerable, unnatural Hinglish), save.")

if __name__ == "__main__":
    main()