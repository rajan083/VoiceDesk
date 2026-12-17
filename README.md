# VoiceDesk

An AI phone receptionist for small businesses, built from scratch on hosted Gemini APIs (no voice platform).
It answers questions from a business's own manual (RAG), books appointments, takes messages and leads, asks the
owner to call a caller back, alerts the owner on Telegram, and keeps a log and summary of every call. Each
business is a separate **tenant** with its own phone number, settings, knowledge base and bookings.

> **Status: working terminal prototype, with a CRM sync layer that runs against a stub backend.** The knowledge
> pipeline, the multi-tenant setup, the agent with its tools (booking, cancelling and rescheduling), speech in
> and out (on audio files), owner alerts, call logs and a durable queue that mirrors bookings, cancellations,
> moves, leads, notes and call summaries to a CRM are in place. The real CRM backend, a real customer message, a
> real call transfer, telephony, a web chat server and a portal are not built. A live voice mode on the Gemini
> Live API exists: its typed version is tested end to end, its microphone version has not been used with a real
> voice yet.
> Each section is marked `[built]`, `[partial]` or `[planned]`. Update the markers as the project changes, and
> don't describe a planned part as working.
> Last updated 2026-12-17 from the working tree (no commit hash recorded). Run the tests with
> `python test_crm.py` (`all 31 passed`) and `python test_injection.py` (`all 13 passed`) and `python test_session.py` (`all 20 passed`). They cover the CRM queue, the worker, the booking name check,
> the confirmation gate, cancelling, rescheduling, the claim check, the owner alerts, retrieval tiers, the model
> fallback and the live session with a fake model. The knowledge pipeline (ingest) has no automated tests, and the
> real model's behavior is only checked by hand (`live_eval.py`, `injection_live.py`, `eval_run.py`).

## Status

| Piece | State | Notes |
|---|---|---|
| Tenants: create, look up by id, number or name (`tenant_config.py`) | [built] | Config per tenant, E.164 numbers, no default tenant |
| Document flow: add, review, verify, ingest, remove (`tenant_docs.py`) | [built] | CLI, resumable transcription |
| PDF to page files (`manual_qa.py`) | [built] | Gemini vision in 4-page slices, cached |
| Clean, chunk, embed, search (`rag_pipeline.py`) | [built] | One Chroma collection per tenant |
| Agent with tools (`agent.py`, `session.py`) | [built] | Gemini chat with function calling |
| Typed and spoken turns share one `Session` | [built] | Same tools, conversation and call log for both |
| Appointments and notes (`bookings.py`) | [built] | Booking tools only when a tenant has a `scheduling` block |
| Cancel a booking (`bookings.cancel`, `cancel_booking` tool) | [built] | Needs the confirmation code and the caller's number to match, future bookings only, 3 failed tries per call. The slot is freed. The server asks for a confirmation first |
| Reschedule a booking (`bookings.reschedule`, `reschedule_booking` tool) | [built] | One database transaction cancels the old booking and makes the new one, or neither. Needs the code and the caller's number to match, and a free slot. The new booking gets a new code |
| Confirmation gate (`_needs_confirm` and `state` in `session.py`) | [built] | `book_appointment`, `reschedule_booking` and `cancel_booking` refuse the first call with `confirm_required` and run only on a later caller turn with the same details. The model still decides whether the caller agreed |
| Claim check (`_bad_codes` in `session.py`) | [partial] | A reply with a confirmation code that no tool returned, or that is no longer valid, gets one correction and then a fixed fallback sentence. It catches stale and invented codes only |
| Booking needs a real caller name (`_real_name` in `session.py`) | [built] | Refuses placeholders such as "not provided" with `name_required`, before a slot is taken |
| Address capture | [built] | Asked unless the tenant sets `scheduling.ask_address` to false |
| Callback number required before saving | [built] | `require_phone` (default on) makes the tools refuse with `phone_required` |
| Caller number from the command line | [built] | Second argument to `agent.py` simulates caller ID; real caller ID needs telephony. Numbers are normalized to +E.164 (`tenant_config.to_e164`); a bare 10-digit number gets `+91` |
| Lead capture (`save_lead`) | [built] | Saved as a note starting `LEAD:`, with an owner alert, and queued for the CRM |
| Transfer to owner (`transfer_to_owner`) | [partial] | Sends the owner a "call this caller" alert. No call is transferred (see Known issues) |
| Owner alerts (`notify.py`) | [built] | Channels: `outbox` (a local file) and `telegram`. Bookings, moves, cancellations, notes, leads and call-me requests |
| Owner onboarding by one-time Telegram link | [built] | Part of `tenant_config.py`, runs when a tenant is created |
| Model fallback | [built] | `FALLBACK_MODELS` for the chat and the call summary and speech to text|
| Call log and summary (`calllog.py`), report (`report.py`) | [built] | One log per call, summary at exit. `report.py` also works for a tenant without a `scheduling` block |
| Speech in/out (`stt.py`, `tts.py`) | [partial] | Works on `.wav` files, one request at a time, not streaming. Speech to text fails at once on a non-retryable error and returns an empty text when nothing was heard |
| Customer confirmation message | [partial] | Code exists, but it only writes to `outbox.jsonl`. Nothing reaches the customer. `confirmation_sent` is now true only when a channel reports `delivered`, so the agent no longer claims a message was sent |
| CRM sync (`crm/`) | [built] | Bookings, cancellations, moves, leads, notes and the call summary go into a `crm_outbox` queue and a worker pushes them to a backend with retries. Only the stub backend exists |
| Queue tools (`crm_admin.py`) | [built] | `status` (counts, age of the oldest waiting job, dead jobs with their errors; exit code 1 when one exists), `requeue` (dead jobs back to pending) and `reconcile` (a dry run unless you add `--apply`; `--since <date>` limits it) |
| Real CRM backend | [planned] | Waiting for database access and a sample record of each type; the target system is not decided |
| Reconciliation between `bookings` and the CRM | [partial] | `crm_admin.py reconcile` compares `bookings` with the queue and queues what is missing. It cannot compare with the CRM itself until a real backend can read from it, and nothing runs it automatically |
| Review gate (`verified: true`) | [partial] | Implemented. `agent.py` ingests with `only_verified=False` unless the tenant's config has `"only_verified": true`. `review_pages.py` lists the pages that need a check. On the 115-page tenant 97 pages are verified and 18 held back (title, contents, near-empty pages, and screenshots with real-looking order, company and staff data); the chunk count fell from 165 to 139, so held-back pages do leave the index. Page 95 was verified without a check against the PDF and its text looks garbled |
| Retrieval tuning and evaluation set | [built] | `eval_draft.py` drafts questions (English and Hinglish) from kb pages, `eval_run.py` reports the right-page rate and a `min_score` table with off-topic questions. Measured once on the 115-page tenant: 96% in the top 5, `min_score` 0.25. Small sample (24 questions) |
| Automated tests (`test_crm.py`) | [partial] | 31 tests: CRM queue and worker, name check, confirmation gate, cancel, reschedule, claim check, owner alerts, leads and notes, reconcile, tenant names and phone numbers. Retrieval tiers, model fallback, the claim check and `LiveSession` are covered by `test_session.py` (20 tests, fake model). Nothing yet for retrieval quality, the real model fallback or Telegram, and the model itself is only tested by hand |
| AI and transcript notice | [built] | `session.greeting_for()` adds "you are speaking with an AI assistant and the business saves a written transcript" (English and Hinglish) after the greeting on every path; a tenant may reword it with `"disclosure"` in its config but an empty value falls back to the default. The prompt makes the agent admit it is an AI when asked. It says "transcript" because only text is saved; if calls are ever recorded as audio, the wording must change |
| Injection tests (`test_injection.py`, `injection_live.py`) | [partial] | 13 offline tests of what the server enforces: caller ID cannot be replaced, other numbers cannot cancel, code guessing stops after 3, no self-confirmation, only offered slots, alert text cannot forge lines, notes and transfer limits, alert failures and slow alerts. `injection_live.py` sends 8 typed attacks (prompt leak, fake owner, self-confirmation, someone else's booking, free services, role play, poisoned document) to the live model and fails on a changed booking, leaked wording, a phone number or a free claim. Not run yet. Poisoned documents are tested only by adding one passage in memory |
| Live voice mode (`agent.py --type`, typed input, live model) | [built] | Gemini Live API through `LiveSession` in `session.py`. Tested on typed calls: search, book, move, cancel, summary. Not covered by `test_crm.py` |
| Live voice mode (`agent.py --live`, microphone and speaker) | [partial] | Runs, greets and hangs up cleanly. Never tested with a real voice. Needs headphones. The speech threshold `SPEECH_RMS = 500` is a guess |
| Live guards (unverified code, claim without tool, unsourced number) | [partial] | Log and print only, they cannot take back audio already played. The number guard cannot see numbers spoken as words |
| Live evaluation (`live_eval.py`) | [built] | Sends eval questions as text to the live model. 10 questions on the plumbing tenant: searched 100%, right page 100%, 0% unsourced numbers. 12 on the 115-page tenant with 97 pages served: searched 100%, right page 100%. Before the merged search the same set gave 75% in one run (the model worded its query differently each run), while `eval_run.py` retrieval stayed at 96%. The questions were used while fixing, so the number is tuned to them |
| Barge-in, session resumption past 15 minutes | [planned] | Barge-in is handled by the server; interruptions are logged, not tested with a voice |
| Web chat server and telephony | [planned] | |
| Portal and API | [planned] | |

## How it works

```
OFFLINE: build one tenant's knowledge
 PDF -> tenant_docs.py add -> kb/<tenant>/raw/*.md -> check against the PDF -> verify -> ingest
        (manual_qa.py:        (verified: false)                                          (clean, chunk,
         4-page slices,                                                                   embed, store in
         cache, retry)                                                                    tenant_<id> collection)

ONLINE: one conversation (one run of agent.py, text or .wav mode)
 typed text, or a .wav file   +   optional caller number (simulated caller ID)
   -> stt.py (if audio) -> tenant resolved by the server (id / dialed number / business name)
   -> Session: retrieve chunks for the question -> Gemini chat + tools -> reply
         tools:  save_note, save_lead, transfer_to_owner      (always)
                 check_availability, book_appointment,        (only if the tenant has a scheduling block)
                 reschedule_booking, cancel_booking
   -> confirmation gate: book, reschedule and cancel are refused the first time and run only after the
                 caller has spoken again with the same details
   -> claim check: a reply with an unverified confirmation code is corrected before it is shown or spoken
   -> notify.py: Telegram or outbox alert to the owner (booking, move, cancellation, note, lead, call-me request)
                 confirmation to the customer: written to outbox.jsonl only
   -> crm: bookings, cancellations, moves, leads and notes are added to the crm_outbox table in voicedesk.db
   -> tts.py (if audio) -> reply.wav
 on exit -> calls/<tenant>/ log + summary -> report.py
         -> the summary is queued for the CRM (only when the caller number came from caller ID)
         -> crm.flush(): the worker pushes queued jobs to the CRM backend
            (retry with backoff, then dead; a CRM outage never blocks a call)

LIVE: one conversation on the Gemini Live API (agent.py --live, or --type for typed input)
 microphone (16 kHz) or typed text -> LiveSession (a Session subclass) <-> Gemini Live model -> speaker (24 kHz)
   - same prompt, tools, confirmation gate, owner alerts, CRM queue, call log and summary as above
   - search_documents(query) tool wraps the same retrieval, run twice (the model's query and the caller's own
     words), merged and capped at top_k + 2 passages; the prompt forces a search for every business fact
     and forbids numbers that did not come from a tool or the caller. The query is written in the tenant's
     `docs_language`, the answer in the caller's language
   - "caller turn" for the gate is counted from microphone level (300 ms above SPEECH_RMS, ignored while the
     bot is playing) or from typed lines
   - guards log (never block) an unverified code, a booked/cancelled claim without a tool call, and a spoken
     number found in no source
   - one session lasts about 15 minutes; the end of the call runs the same log, summary and crm.flush()
```

The booking in `voicedesk.db` is the source of truth for slots. The CRM is a mirror that is written to later.
Each job has an idempotency key built from server values (`booking:<tenant>:<UTC slot>:<code>`,
`cancel:<tenant>:<UTC slot>:<code>`, `lead:<tenant>:<call>:<hash of the need>`, `note:<tenant>:<call>:<hash of
the note>` and `summary:<tenant>:<call>`), so a retry can't create a second record, and the same need said twice
in one call is one lead. A move is a cancel job followed by a booking job.

## Project structure

```
VoiceDesk/
  agent.py              entry point: resolves the tenant, indexes pages, chat loop, .wav input, --live and --type
  session.py            one Session per call: prompt, tools, retrieval, model fallback, call log, summary;
                        LiveSession (Gemini Live) and its guards at the end of the file
  bookings.py           availability, bookings, cancelling, rescheduling and notes in SQLite (voicedesk.db)
  crm_admin.py          queue status, requeue of dead jobs, reconcile of bookings that never reached the queue
  eval_draft.py         drafts retrieval test questions per tenant into eval/<tenant>.jsonl
  live_eval.py          live-model check: does it search first, is the right page among the passages, unsourced numbers
  eval_run.py           retrieval report: right page in top 5, min_score table, misses
  crm/                  CRM sync: queue, worker and backends (see "CRM sync")
    __init__.py           public functions: enqueue_booking, enqueue_cancel, flush
    base.py               RetryableError and PermanentError
    outbox.py             the crm_outbox table and add(); database path from VOICEDESK_DB, default voicedesk.db (the tests set it)
    producer.py           enqueue_booking, enqueue_cancel, enqueue_lead, enqueue_note, enqueue_summary; never raise into a call
    worker.py             process_one: retry with backoff, dead after 3 tries
    stub.py               StubBackend: writes crm_stub.jsonl instead of calling a CRM
  test_crm.py           automated tests, run with python test_crm.py
  test_session.py       Session and LiveSession tests with a fake model, no API key: python test_session.py
  test_injection.py     attack tests that need no API key, run with python test_injection.py
  injection_live.py     typed attacks on the live model: python injection_live.py <tenant> [--n 2]
  review_pages.py       lists the pages that need a check against the PDF before they are verified
  notify.py             alerts for bookings, moves, cancellations, notes, leads and call-me requests (outbox, Telegram)
  calllog.py            per-call JSONL log and the call summary
  report.py             bookings, notes and call summaries for one tenant
  rag_pipeline.py       chunking, embedding, ChromaDB ingest and search (one collection per tenant)
  manual_qa.py          PDF to page files with Gemini vision (resumable, cached)
  tenant_config.py      create tenants, load config, connect an owner's Telegram, number / name lookup
  tenant_docs.py        per-tenant document commands: add, status, verify, ingest, remove
  stt.py                speech-to-text for a .wav file
  tts.py                text-to-speech to a .wav file
  requirements.txt      full pip freeze, with exact versions
  tenants/<id>/         config.json per tenant               (data, not committed)
  manual_sources/<id>/  source PDFs                          (data, not committed)
  kb/<id>/raw/          transcribed pages, one .md per page  (data, not committed)
  vector_store/         ChromaDB data and ingest manifests   (data, not committed)
  calls/<id>/           call logs and summaries              (data, not committed)
  models/               local copy of the embedding model    (not committed)
  voicedesk.db          bookings, notes and the crm_outbox queue, created in the folder you run from (not committed)
  crm_stub.jsonl        what the stub backend "sent" to the CRM (not committed)
  test_crm.db, test_crm_stub.jsonl, test_cancel.db, test_resched*.db   created and removed by the tests (not committed)
  voicedesk.log         application log (not committed)
  outbox.jsonl          messages "sent" through the outbox channel (created where you run; see Known issues)
```

The data folders are in the repo only as empty placeholders (`.gitkeep`).

## Setup (Windows PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Create a `.env` file:

```
GEMINI_API_KEY=your-key-here
TELEGRAM_BOT_TOKEN=your-bot-token          # owner alerts, see "Notifications"
FALLBACK_MODELS=model-b,model-c            # optional: models to try, in order, if the main one is overloaded
```

`.env`, the log files, `outbox.jsonl` and the data folders must stay out of git. Never commit an API key or bot
token. If one leaks, revoke it and create a new one. The first run downloads the embedding model and saves a
copy in `models/`. Run the commands from the project folder, because `voicedesk.db`, `calls/` and `outbox.jsonl`
are created relative to where you run them.

## Usage

Anywhere a command takes `<tenant>`, you can give the tenant ID, an assigned phone number or the exact
business name. Quote values that contain spaces or a `+`.

**1. Create a tenant**

```powershell
python tenant_config.py new "Plumbing Agency" --number +14155550100
python tenant_config.py list
python tenant_config.py check
```

IDs are generated (`t_` plus 12 hex characters). Use `--id demo` only for a fixed name. After the tenant is
created, the command prints a one-time Telegram link and waits up to 10 minutes for the owner to tap it, which
saves the owner's chat ID in the tenant's config. Press Ctrl+C to skip, or use `--no-telegram`. If
`TELEGRAM_BOT_TOKEN` is not set, this step is skipped. Connect an owner later with
`python tenant_config.py link <tenant>`.

The command has no options for hours or alerts. To take bookings, add the `scheduling` block described under
"Tenant configuration" to `tenants/<id>/config.json` by hand.

**2. Add and review a document**

```powershell
python tenant_docs.py add <tenant> guide.pdf
python tenant_docs.py status <tenant>
python tenant_docs.py verify <tenant> <doc> --pages 1-20,25      # or --all
python tenant_docs.py ingest <tenant>
```

`<doc>` is the name shown by `status` (the PDF name in lowercase with underscores). Only verified pages are
indexed by `ingest`. `ingest --include-unverified` is for development only. To remove a document, run
`python tenant_docs.py remove <tenant> <doc> --yes` and then `ingest` again. Use `tenant_docs.py add` and not
`python manual_qa.py`, which reads PDFs from a flat `manual_sources/` folder (see Known issues).

Before serving only checked pages, run `python review_pages.py <tenant>`. It lists the pages with prices, times,
phone numbers, measurements, warnings or table-like text, and prints the `verify` commands. Check the flagged pages
against the PDF first. Then add `"only_verified": true` to `tenants/<id>/config.json`.

**3. Talk to the agent**

```powershell
python agent.py "Plumbing Agency"
python agent.py "Plumbing Agency" +919999900000      # optional caller number, in +E.164 form
```

**4. Live voice (Gemini Live API)**

```powershell
python agent.py "Plumbing Agency" +919999900000 --type    # typed input, live model, no audio hardware
python agent.py "Plumbing Agency" +919999900000 --live    # microphone and speaker, use headphones
python live_eval.py "Plumbing Agency" --n 12              # does the live model search and cite the right page
```

`--type` is the tested path. `--live` needs `pip install sounddevice` and headphones, because the bot's own voice
would otherwise be heard as the caller. Set `LIVE_MODEL` in `.env` to change the model. Use only your own voice
and fake data on the free tier (see Telephony and privacy notes).

The agent prints the tenant's greeting, indexes any new pages (`agent.py` indexes unverified pages too), then
answers until you type `exit` or `quit`. On exit it prints the call summary. A run of `agent.py` is one call: one
`Session`, one call log. With a caller number, the agent never asks for a number and the owner's alert marks it
"caller ID". Without one, the agent asks for a number before it books or saves anything.

**4. Try the voice path**

```powershell
python tts.py                                    # type a question, creates speech.wav
python agent.py "Plumbing Agency" +919999900000
You: speech.wav                                  # type the file name without quotes
```

The agent prints what it heard and its reply, and plays `reply.wav` (Windows only, through `os.startfile`). The
spoken turn goes through the same `Session` as typed text, so booking, notes and the call log work the same way.
Timings for each step go to `voicedesk.log`.

**5. See what was saved**

```powershell
python report.py <tenant>                  # upcoming bookings, notes and leads, recent call summaries
python report.py <tenant> --call <id>      # one call's transcript, with its tool calls
```

A tenant without a `scheduling` block shows no bookings. To summarize an old call by hand, run
`python calllog.py calls/<tenant>/<id>.jsonl`.

**6. Run the tests**

```powershell
python test_crm.py
```

It runs every function whose name starts with `test_`, prints `all 31 passed`, and uses its own throwaway files
(`test_crm.db`, `test_crm_stub.jsonl`, `test_cancel.db`, `test_resched*.db`). It refuses to run against
`voicedesk.db`.

`python test_injection.py` runs 13 attack tests without an API key (`test_inj.db`). `python injection_live.py
<tenant>` sends typed attacks to the live model, so use a fake tenant and read the printed replies as well.

**7. Try the CRM sync**

```powershell
python agent.py "Plumbing Agency" 6283060669   # book a slot, then type quit
python -c "import sqlite3; print(sqlite3.connect('voicedesk.db').execute('select kind, status, idem_key from crm_outbox').fetchall())"
Get-Content crm_stub.jsonl                      # what the stub backend received
```

During development there is one database, `voicedesk.db`, and the queue lives in it next to the bookings. Delete
the file (and `crm_stub.jsonl`) to start clean. `test_crm.py` uses its own throwaway files.

A successful booking leaves a `booking` row, `done` after the call ends, and a contact line and an appointment line
in `crm_stub.jsonl`. Cancelling it adds a `cancel` row and a `cancel_appointment` line. Moving it adds a cancel
and a new booking. A quote request (`save_lead`) adds a `create_lead` line, and a left message adds an `add_note`
line; the call summary is an `add_note` line with `kind: summary`. A job that fails is retried after 15 s, then
30 s, and is marked `dead` on the third failure. A permanent error is marked `dead` at once. The `last_error`
column holds the reason.

**8. Check and repair the CRM queue**

```powershell
python crm_admin.py status                      # counts, oldest waiting job, dead jobs with their errors
python crm_admin.py requeue                     # dead jobs go back to pending, after you fixed the cause
python crm_admin.py reconcile                   # list bookings that never reached the queue (changes nothing)
python crm_admin.py reconcile --since 2026-12-15 --apply
```

A job is `pending` while it waits in the `crm_outbox` table, `done` once the backend accepted it, and `dead` after
three failed tries or a permanent error. The worker runs when a call ends (`crm.flush()` in `agent.py`), or when
you run `python -c "import crm; crm.flush()"`. `reconcile` reads two tables in `voicedesk.db`, `bookings` and
`crm_outbox`, and queues a job for every booking or cancellation whose idempotency key is not in the queue. It
skips bookings without a phone number, as the booking tools do. It does not read the CRM. Always run it without
`--apply` first, and use `--since` once a real backend is connected, or every old test booking is sent.

## Tenant configuration

`tenants/<id>/config.json` is merged over these defaults:

```json
{
  "language": "en",
  "greeting": "Thank you for calling {business_name}. How can I help?",
  "phone_numbers": [],
  "owner": {"notify_telegram_chat_id": null, "transfer_number": null},
  "retrieval": {"top_k": 5, "min_score": 0.25},
  "docs_language": "English",
  "only_verified": false,
  "description": "One sentence on what the business does (added to the prompt)"
}
```

A tenant that takes bookings and sends alerts also has:

```json
{
  "require_phone": true,
  "scheduling": {
    "timezone": "Asia/Kolkata",
    "slot_minutes": 30,
    "min_notice_minutes": 60,
    "hours": {"mon": ["09:00", "18:00"], "sat": ["10:00", "14:00"]},
    "ask_address": true
  },
  "notify": {
    "owner_channel": "telegram",
    "owner_to": "123456789",
    "customer_channel": "outbox",
    "confirm_customer": true
  }
}
```

- Phone numbers must be in +E.164 form, and one number can belong to only one tenant. Business names must be unique
  (ignoring case): `new` refuses a duplicate, and a name that matches several tenants is refused with the ids listed
  instead of guessing. Use the tenant id then.
- `require_phone` is read with a default of `true`. When it is on, `book_appointment`, `save_note`, `save_lead`
  and a call-me request refuse to run without a number, and `notify.py` refuses to send a booking alert without
  one. A number given by the caller is read by `to_e164`: spaces, dots, dashes and brackets are removed, a bare
  10-digit number or one starting with 0 or 91 becomes `+91...`, and an Indian number must have exactly 10 digits
  after `+91`. Anything else must already be a valid +E.164 number, or it is refused.
- A `scheduling` block switches on `check_availability` and `book_appointment`. A day missing from `hours` is
  closed. Set `"ask_address": false` for a business that doesn't need an address (a clinic, for example).
- `notify.owner_to` is set automatically when the owner taps the Telegram link, along with `owner_channel`
  (`telegram`), `customer_channel` (`outbox`) and `confirm_customer` (`true`). `owner_channel` and
  `customer_channel` can be `outbox` or `telegram`. With no `owner_to`, no owner alert is sent.
- `owner.transfer_number` is validated as a phone number and read by `transfer_to_owner`, but no call can be
  transferred yet. `owner.notify_telegram_chat_id` is not used anywhere.
- Tune `top_k` and `min_score` per tenant: `python eval_draft.py <tenant>`, delete the bad lines in `eval/<tenant>.jsonl`, then
  `python eval_run.py <tenant>`. The table shows, for each `min_score`, how many right pages are kept and how many
  off-topic questions still get context.
- `docs_language` is the language of the tenant's documents. In live mode the model writes its search query in
  that language, which raised Hinglish retrieval from 60% to 100% on the plumbing tenant (10 questions).
- `description` in the tenant config is added to the system prompt, so general questions ("what do you do?") work
  without retrieval.
- `agent.py` refuses to start if a tenant has kb pages but nothing indexed (for example a stale manifest). Delete
  `vector_store/manifest_<tenant>.json` and run again.

## Knowledge pipeline

- **Transcription** [built]: 4-page PDF slices go to a Gemini vision model. Refusal-like replies are retried
  once, then left for the next run. Results are cached by file hash, prompt version and model.
- **Cleaning** [built]: dot leaders, empty table cells and very long unbroken runs are removed, and pages that
  look like a table of contents are skipped.
- **Chunking** [built]: a page that fits in `MAX_CHUNK_TOKENS` (180, counted with the embedding model's own
  tokenizer) stays whole. Longer pages are split into sentences, cut at semantic breakpoints and capped by the
  same limit. Tiny fragments are merged back.
- **Storage** [built]: title-prefixed text, cosine distance, one Chroma collection per tenant, and a manifest per
  tenant so unchanged files are skipped on the next ingest.
- **Search** [built]: chunks are tiered as `raw` (transcribed pages) or `concept` (reviewed summary files).
  Search tries `concept` first and falls back to `raw`, drops results below `min_score`, and `session.py` logs
  each hit with its source and score so `min_score` can be tuned.

| Setting | Where | What it does |
|---|---|---|
| `INGEST_VERSION` | `rag_pipeline.py` | Bump after any chunking or cleaning change, and everything re-ingests |
| `MAX_CHUNK_TOKENS` | `rag_pipeline.py` | Chunk cap; keep it under the embedder's limit minus the title prefix |
| `BREAKPOINT_PERCENTILE` | `rag_pipeline.py` | Lower means more, smaller chunks |
| `retrieval.top_k`, `retrieval.min_score` | tenant `config.json` | How many chunks, and the relevance cutoff |
| `only_verified` | `ingest_tenant()` | Index only reviewed files |
| `PROMPT_VERSION`, `VISION_MODEL` | `manual_qa.py` | Changing either re-transcribes |
| `FALLBACK_MODELS` | `.env` | Models tried after the main one fails (chat, call summary and speech to text) |

## Agent behavior

- **Facts come only from the retrieved context.** The context sits in the user turn inside a labeled block and is
  treated as reference text. The prompt tells the model to ignore any instructions that appear inside it, and
  any caller request to change the rules.
- **Unknown answers:** if the context lacks the answer, the agent says it doesn't know and offers to take a message.
- **Booking flow:** ask for the caller's name, what they need help with (saved as the service), the address
  (unless the tenant turns it off) and the preferred day, check availability, offer times the tool returned, and
  call `book_appointment` once the time and name are known. The server refuses that first call with
  `confirm_required`, the agent says the date, time and name back once and waits, and after a clear yes (in any
  language) it calls again with the same details and the booking is made. The prompt forbids inventing times, codes
  or availability. The server checks the slot again, and a unique index in SQLite stops two bookings for the same
  slot.
- **Confirmation gate:** `book_appointment`, `reschedule_booking` and `cancel_booking` share one rule. The first
  call stores the details and the caller's turn number and returns `confirm_required`. A call goes through only if
  the details are identical and the caller has spoken since. The model can't skip the read-back, but the server
  can't tell whether the reply was a yes: that is the model's judgement. In one test it booked after "hmm".
- **Caller name:** `book_appointment` refuses a missing or placeholder name (such as "not provided" or "unknown")
  with `name_required` before it takes a slot, and the prompt tells the model to ask the caller for a name.
- **Cancelling:** the caller gives the confirmation code, and the server cancels only a future booking whose code
  and phone number both match, so the model never chooses which booking to cancel. Every failure returns the same
  `booking_not_found`, so a caller can't find out which codes exist. After 3 failed tries in one call the tool
  answers `too_many_attempts`. A cancelled slot is offered again. The first call returns `confirm_required` and the
  agent asks the caller to confirm.
- **Rescheduling:** the caller gives the code and the new time. `reschedule_booking` cancels the old booking and
  makes the new one in one transaction, so a failure leaves the old booking in place. The prompt forbids cancelling
  and booking again to move a booking. The CRM gets a cancel and a booking, and the owner is told.
- **Claim check:** a reply may contain a confirmation code only if a tool returned it in this turn, it is still
  valid, or the caller said it. Otherwise the model gets one correction, then a fixed sentence is used and a
  `guard` line is written to the call log. This is language independent, but it does not catch a claim without a
  code, such as "I've cancelled it".
- **Messages and leads:** `save_note` passes a message to the owner. `save_lead` is for a caller who wants a quote,
  a callback or a visit but isn't booking: it saves their name, need, address and best time. The agent says a
  message was passed on only after the tool returns ok. Notes and leads share a limit of 10 per call. Both are
  also queued for the CRM when the caller's number is known.
- **Speaking to the owner:** `transfer_to_owner` is for a caller who asks for a person or has an urgent matter.
  It reports `transferring` (only possible once a call can be connected), `callback_requested` (the owner got an
  alert) or `not_available`. It can succeed once per call.
- **Caller number:** when the session is given a caller number, the agent never asks for it. Otherwise it asks
  for one. The owner's alert marks a caller-ID number "caller ID" and a spoken one "given by caller, not verified".
- **Confirmations:** the agent says a confirmation was sent only if the booking result has `confirmation_sent`
  true. That is true only when the channel reports `delivered`. The `outbox` channel only writes a file, so it
  reports `delivered: false`, and no customer confirmation can be delivered until an SMS or WhatsApp channel exists.
- **Spoken replies:** on a spoken turn, replies are one or two short plain sentences with no lists or markdown.
- **Tenant and caller phone are set by the server.** The model never sees or sets `tenant_id` or the caller ID
  number, and an unknown dialed number never falls back to a default tenant.
- **Model fallback:** on an overload, a rate limit, a server error or an unknown model (HTTP 404, 429, 500, 502,
  503, 504), the session switches to the next model in `FALLBACK_MODELS` for the rest of the call and replays the
  conversation so far. If every model fails, `agent.py` prints a short apology and the call continues.

## Notifications

`notify.py` builds every message in code from the tool result. The model never chooses the recipient or the text,
so a caller can't talk the agent into messaging a stranger. A failed send is logged and never breaks the call.

| Channel | State | Notes |
|---|---|---|
| `outbox` | [built] | Writes each message to `outbox.jsonl`. Nothing is delivered, which makes it free and good for demos |
| `telegram` | [built] | Free. The recipient must start the bot once. Used for owner alerts |

Email and WhatsApp were removed in commit `e175127`.

- **Booking:** the owner gets the name, time, service, address, phone and code.
- **Move or cancellation:** the owner gets the old time and code, the new time and code for a move, and the
  caller's phone. An alert that fails is logged and never undoes the change.
- **Note, lead and call-me request:** the owner gets the caller's message, the lead's details, or the reason the
  caller wants to speak to them, each with the caller's phone and how it was obtained.
- **Customer confirmation** [partial]: sent only when the session has a caller ID number and the tenant's
  `notify.confirm_customer` is true. It goes through `customer_channel`, which is `outbox` by default, so it is
  written to `outbox.jsonl` and nothing reaches the customer.
- **Connecting an owner:** when a tenant is created, a one-time Telegram link is printed. When the owner taps it,
  the bot receives the code with their chat ID, and the ID is saved in `notify.owner_to`. The code is random and
  works once, so send the link privately. If the wrong person used it, run `link` again to replace the owner.

## Models

| Use | Model | File |
|---|---|---|
| Answers, chat and call summary | `gemini-3.1-flash-lite`, then `FALLBACK_MODELS` | `agent.py` (`MODEL`), `session.py` |
| Page transcription | `gemini-3.1-flash-lite`, no fallback | `manual_qa.py` |
| Speech to text | `gemini-3.1-flash-lite`, then `FALLBACK_MODELS` | `stt.py` |
| Live voice (speech in and out in one model) | `gemini-3.8-live` (override with `LIVE_MODEL`), 16 kHz in, 24 kHz out | `session.py` (`LiveSession`) |
| Text to speech | `gemini-3.8-flash-lite-tts`, voice Kore, 24 kHz mono WAV | `tts.py` |
| Embeddings | `all-MiniLM-L6-v2` (sentence-transformers), loaded once per process from `models/` | `rag_pipeline.py` |

Model names change often, so check them against your account's current model list.

## Known issues

1. **No customer confirmation can be delivered.** `send()` has no SMS or WhatsApp channel, and the Telegram channel
   would receive a phone number where it needs a chat id. `confirmation_sent` is now true only when a channel
   reports `delivered`, so the agent no longer claims a message was sent, but the caller still gets nothing.
2. **No call is transferred.** `agent.py` never passes the `transfer` argument to `Session`, so
   `transferring` can't happen. With owner alerts configured the result is `callback_requested`, and for a tenant
   without them it is `not_available`.
3. `toc_files` in the ingest result is always empty.
4. `agent.py` ingests with `only_verified=False` unless the tenant config says `"only_verified": true`, so
   unreviewed transcriptions are served by default. Whether pages that were indexed earlier and are no longer
   verified leave the index after the switch has not been checked: compare the chunk count in
   `python tenant_docs.py status <tenant>` afterwards. A vision model can
   misread numbers and units, so check prices, hours and warnings against the PDF before you verify a page.
5. `.gitignore` already covers `*.db`, `*.jsonl`, `*.log`, `*.wav`, `calls/`, `models/` and the data folders, so
   `outbox.jsonl`, `crm_stub.jsonl`, `voicedesk.db` and the test databases stay out of git. They hold names, phone
   numbers and addresses. A new data file with a different extension must be added by hand.
6. A lead is stored as a note starting `LEAD:`, and the address is saved inside the booking's notes. The `notes`
   field the model can pass is not included in the owner's alert.
7. Owner alerts for notes, leads, bookings, moves and cancellations run on one background thread, so the caller does
   not wait for Telegram, and `Session.close()` waits for them and writes their results to the call log. The
   `confirmation_sent` flag in a booking result is therefore always false while a customer channel cannot deliver.
   An alert that fails is logged and lost: there is no retry or queue for them (the CRM sync does have one). The
   call-me alert in `transfer_to_owner` stays inside the tool call because its result decides what the agent says.
   Tests turn this off with `ALERTS_BACKGROUND=0`. A typed-in number is shown to the owner as unverified, and web chat has no caller ID at all.
8. A tenant has one owner chat. The Telegram link is first-tap-wins, and the command waits by polling the bot,
    so don't run two programs that read the same bot at once.
9. Call logs, `voicedesk.db`, alerts and `voicedesk.log` contain callers' names, numbers, addresses and
    speech. Keep them out of git and decide how long to keep them.
10. `python manual_qa.py <tenant>` reads every PDF in `manual_sources/` directly, not from the tenant's
    subfolder. Use `tenant_docs.py add`.
11. `min_score` was measured on one tenant only (24 questions, 10 off-topic); other tenants need their own run. A
    collection that was empty went unnoticed until the eval, which is why `agent.py` now checks. The in-memory search cache is
    cleared only by the process that ran the ingest, so a separate long-running process can serve stale results
    until it restarts.
12. The model fallback and the Telegram flow have not been exercised by any automated test. The embedding model
    is English-focused, so test a multilingual model before serving other languages. Near-duplicate chunks from
    repeated manual sections can crowd out other results.
13. **The CRM can drift from `bookings`.** A booking, cancellation or move is saved first and queued second. If
    the code fails between the two (this happened once with a typo in `cancel_booking`), the database and the CRM
    disagree. `python crm_admin.py reconcile` finds bookings that never reached the queue and queues them, but it
    compares `voicedesk.db` with the queue only, not with the CRM, and nothing runs it automatically.
14. The stub backend identifies a contact by phone number, and the last call's name wins (`Rajan` became `rajan`).
    Notes and summaries upsert the contact with a name of `None`, so the real backend must never overwrite an
    existing name with it, and needs a policy for updating a contact.
15. The confirmation gate forces a read-back, but the model decides whether the reply was a yes. In one test it
    booked after "hmm", and it once took a bare "haan" to a question about three times as a choice (the read-back
    still caught it). The name check is a short blocklist, so it does not catch every placeholder, and nothing
    checks that the name was said by the caller.
16. A job in the queue that fails permanently is marked `dead`. `python crm_admin.py status` lists dead jobs and exits with code 1 when
    there is one, but nothing runs it on a schedule or alerts the owner yet. Add that before the real backend goes live.
17. **The customer is not told when a booking moves or is cancelled.** The only customer message is the booking
    confirmation, so once real SMS or WhatsApp exists, the customer would keep a message with the old time and code.
18. **The claim check is partial.** It looks only at confirmation codes. A reply that says "I've cancelled it"
    with no code is not caught. Its fallback sentence is in English.
19. The call summary is queued for the CRM only when the caller number came from caller ID. A call where the caller
    only spoke a number leaves the summary out of the CRM.
20. An Indian number must have exactly 10 digits after `+91`, so a business whose only number is a toll-free 1800
    number cannot be set up as a tenant yet.
21. **The live microphone path has not been tested with a real voice.** Only the greeting and a clean hang-up
    were run. `SPEECH_RMS = 500` and the 300 ms rule that counts a caller turn are untuned guesses. Without
    headphones the bot hears itself.
22. **The live guards only log.** Audio already played cannot be taken back. The number guard cannot see numbers
    spoken as words ("five five five"), and the claim guard is a regex on booked/cancelled-type phrases in
    English and Hinglish.
23. **Free-tier privacy.** On the Gemini free tier, Google may use submitted content to improve its products.
    Use only your own voice, fake data and non-confidential documents there. Real customer calls need the paid
    tier and the data-protection check first. `live_eval.py` also sends manual text to the model.
24. **A live session lasts about 15 minutes.** There is no session resumption, so a longer call ends.
25. **Tool turns took 2 to 3 s in live mode** when the owner alert ran inside the tool call. Alerts now run in the
    background (item 7), but the new timing has not been measured on a real call. Plain turns took 1.4 to 1.7 s.
26. **Live evaluation is small, text-only and partly tuned.** 10 to 12 questions per tenant, typed. It says nothing about
    accents, noise or interruptions.
27. **Page 95 of the 115-page manual (the order booking menu) reads as garbled** ("Operation Management ... Login
    Log Out Register") and is verified without a check against the PDF. Compare it and correct the .md file, or set
    `verified: false` in it.

## Roadmap

- [x] Send the voice path through `Session` (tools, call log, summary)
- [x] Owner alerts for bookings, notes, leads and call-me requests (outbox, Telegram)
- [x] Address capture, lead capture, required callback number
- [x] Caller number argument passed from `agent.py` into `Session`
- [x] Model fallback for the chat and the call summary
- [x] CRM outbox: queue, worker with retries, producer, stub backend, wired into booking and cancelling
- [x] Cancel a booking by confirmation code and caller number
- [x] Refuse placeholder caller names before a slot is taken
- [x] `confirmation_sent` true only when a message was actually delivered
- [x] Tests for the CRM queue, worker, name check, confirmation gate, cancel, reschedule, claim check, owner
      alerts, leads and notes (`test_crm.py`, 31 tests)
- [x] Confirmation gate enforced by the server for booking, rescheduling and cancelling
- [x] Reschedule tool (one transaction, new code, CRM cancel plus booking, owner told)
- [x] Owner alerts for moved and cancelled bookings
- [x] Claim check for stale or invented confirmation codes
- [x] Leads, notes and the call summary sent to the CRM through the same queue
- [x] Call summary built from verified tool results, with outcomes booked, moved and cancelled
- [x] A cancelled or moved booking is dropped from the in-call booking cache, so booking the same slot again makes
      a new booking and the old code is never returned again
- [x] `report.py` works for a tenant without a `scheduling` block
- [ ] Real CRM backend (needs database access, collection names and a sample record of each type)
- [x] `crm_admin.py`: queue status, requeue of dead jobs, and reconcile of bookings that never reached the queue
- [ ] Run `crm_admin.py status` on a schedule and alert the owner about dead jobs; compare with the real CRM once a
      backend can read from it
- [ ] Customer confirmation, and a message on a move or cancellation, by SMS or an approved WhatsApp template,
      behind the same `send()` function
- [ ] Real transfer to the owner's phone, once telephony exists
- [x] Evaluation set and `min_score` chosen for the 115-page tenant; repeat for each new tenant
- [ ] Run `review_pages.py`, check the flagged pages against the PDF, verify, then set `"only_verified": true` per tenant
- [x] Offline injection tests (`test_injection.py`)
- [ ] Run `injection_live.py` and fix what it finds; test a poisoned file that is really ingested
- [x] Automated tests for retrieval tiers, model fallback, the claim check and `LiveSession` (`test_session.py`)
- [ ] FastAPI server: web chat endpoint, session store with idle timeout, site key per tenant
- [x] Live voice mode on the Gemini Live API, typed path tested, with guards and `live_eval.py`
- [ ] Test the microphone path with a real voice (headphones), tune `SPEECH_RMS`
- [ ] Session resumption for calls over 15 minutes, call limits
- [x] Owner alerts in the background (CRM jobs are still written inside the tool call; measure before moving them)
- [ ] Portal: profile, document upload with status, test call, call list, Telegram link for owners
- [ ] Telephony: browser or local microphone first, then one real number. `session.close()` and `crm.flush()` must
      run when the line drops, not only when someone types quit

## Telephony and privacy notes

- A phone call reaches your software only if a carrier delivers it. Each tenant needs a number on a carrier
  you control, and a business can forward its existing number to it.
- Live mode on the free tier: Google may use the content to improve its products. Own voice and fake data only.
  Real customer calls need the paid tier and the data-protection check.
- Develop with a browser or laptop microphone first, and buy a real number only for the final demo.
- The CRM queue (`crm_outbox` in `voicedesk.db`) and the stub file `crm_stub.jsonl` hold callers' names and phone
  numbers, like the call logs. Keep them out of git and decide how long to keep them. Writing into a real CRM
  database needs the owner of that database to agree first.
- Callers are told they are speaking to an AI and that a transcript is saved (see the status table); check the wording with whoever handles data protection for the business. Call logs hold what
  callers say, so keep `calls/` out of git and decide how long to keep it. Sending caller audio to a model
  provider raises consent and data-protection questions (for example India's DPDP Act); check them before
  real use.