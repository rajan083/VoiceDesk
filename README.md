# VoiceDesk

An AI phone receptionist for small businesses, built from scratch on hosted Gemini APIs (no voice platform).
It answers questions from a business's own manual (RAG), books appointments, takes messages and leads, asks the
owner to call a caller back, alerts the owner on Telegram, and keeps a log and summary of every call. Each
business is a separate **tenant** with its own phone number, settings, knowledge base and bookings.

> **Status: working terminal prototype, with a CRM sync layer that runs against a stub backend.** The knowledge
> pipeline, the multi-tenant setup, the agent with its tools (booking, cancelling and rescheduling), speech in
> and out (on audio files), a live voice session on the Gemini Live API (partly built), owner alerts, call logs
> and a durable queue that mirrors bookings, cancellations, moves, leads, notes and call summaries to a CRM are
> in place. The real CRM backend, a real customer message, a real call transfer, telephony, a web chat server
> and a portal are not built.
> Each section is marked `[built]`, `[partial]` or `[planned]`. Update the markers as the project changes, and
> don't describe a planned part as working.
> Last updated 2026-12-24 from the working tree. Run the tests with `python test_crm.py`; each test prints `ok`
> and the last line gives the total. They cover the CRM queue, the worker, tenant names and phone numbers, the
> booking name check, the confirmation gate, cancelling, rescheduling, the claim check, the owner alerts, leads
> and notes, and `crm_admin.py reconcile`. The knowledge pipeline, retrieval and model fallback have no
> automated tests (retrieval has measurement scripts, see "Evaluation"), and the model's own behavior is only
> checked by hand.

## Status

| Piece | State | Notes |
|---|---|---|
| Tenants: create, look up by id, number or name (`tenant_config.py`) | [built] | Config per tenant, E.164 numbers, no default tenant. A duplicate business name is refused and an ambiguous name is never guessed |
| Document flow: add, review, verify, unverify, ingest, remove (`tenant_docs.py`) | [built] | CLI, resumable transcription |
| PDF to page files (`manual_qa.py`) | [built] | Gemini vision in 4-page slices, cached |
| Clean, chunk, embed, search (`rag_pipeline.py`) | [built] | One Chroma collection per tenant |
| Agent with tools (`agent.py`, `session.py`) | [built] | Gemini chat with function calling |
| Typed and spoken turns share one `Session` | [built] | Same tools, conversation and call log for both |
| Appointments and notes (`bookings.py`) | [built] | Booking tools only when a tenant has a `scheduling` block |
| Cancel a booking (`bookings.cancel`, `cancel_booking` tool) | [built] | Needs the confirmation code and the caller's number to match, future bookings only, 3 failed tries per call. The slot is freed. The server asks for a confirmation first |
| Reschedule a booking (`bookings.reschedule`, `reschedule_booking` tool) | [built] | One database transaction cancels the old booking and makes the new one, or neither. Needs the code and the caller's number to match, and a free slot. The new booking gets a new code |
| Confirmation gate (`_needs_confirm` and `state` in `session.py`) | [built] | `book_appointment`, `reschedule_booking` and `cancel_booking` refuse the first call with `confirm_required` and run only on a later caller turn with the same key: time and name for a booking, code and new time for a move, code for a cancel. The model still decides whether the caller agreed. In a live call the server also needs a yes-word (yes, ok, haan, ji, theek hai, हाँ and so on) in the caller's latest words, and a turn counts only when speech-to-text returns words |
| Claim check (`_bad_codes`, `_unbacked_claim` in `session.py`) | [partial] | In a text call, a reply gets one correction and then a fixed fallback sentence when it holds a confirmation code that no tool returned, or says something was booked, moved or cancelled and no booking tool returned ok in that turn. A reply that only repeats an earlier booking can trigger it by mistake. In live voice it can only log, because the audio has already been spoken |
| Booking needs a real caller name (`_real_name` in `session.py`) | [built] | Refuses placeholders such as "not provided" with `name_required`, before a slot is taken |
| Address capture | [built] | Asked unless the tenant sets `scheduling.ask_address` to false |
| Callback number required before saving | [built] | `require_phone` (default on) makes the tools refuse with `phone_required` |
| Working hours in the prompt (`working_hours` in `session.py`) | [built] | The tenant's `scheduling.hours` are written into the prompt in plain words (for example "Monday to Friday 9 AM to 6 PM; Sunday closed"), so the agent can answer "what are your working hours?" and says them only when asked. They win over different hours in a document. A tenant without a `scheduling` block has none |
| Caller number from the command line | [built] | Second argument to `agent.py` simulates caller ID; real caller ID needs telephony. Numbers are normalized to +E.164 (`tenant_config.to_e164`); a bare 10-digit number gets `+91` |
| Lead capture (`save_lead`) | [built] | Saved as a note starting `LEAD:`, with an owner alert, and queued for the CRM |
| Transfer to owner (`transfer_to_owner`) | [partial] | Sends the owner a "call this caller" alert. No call is transferred (see Known issues) |
| Owner alerts (`notify.py`) | [built] | Channels: `outbox` (a local file) and `telegram`. Bookings, moves, cancellations, notes, leads and call-me requests. Sent on a background thread |
| Owner onboarding by one-time Telegram link | [built] | Part of `tenant_config.py`, runs when a tenant is created |
| AI and transcript notice (`greeting_for` in `session.py`) | [built] | A notice that the caller is speaking to an AI and that a written transcript is saved, added after the greeting. The prompt also makes the model say it is an AI when asked. A tenant can reword the notice (`disclosure`) but not switch it off |
| Model fallback | [built] | `FALLBACK_MODELS` for the chat, the call summary and speech to text |
| Call log and summary (`calllog.py`), report (`report.py`), statistics (`call_stats.py`) | [built] | One log per call, summary at exit. `report.py` also works for a tenant without a `scheduling` block. `call_stats.py` counts calls, minutes, bookings, how calls ended, outcomes and the questions the documents could not answer, with an optional cost estimate |
| Speech in/out (`stt.py`, `tts.py`) | [partial] | Works on `.wav` files, one request at a time, not streaming |
| Live voice (`LiveSession` in `session.py`) | [partial] | Gemini Live API: the model hears and speaks directly and answers from a `search_documents` tool. Shares the tools, confirmation gate and call log with the text agent. Checks on spoken replies can only log. Calls run past 15 minutes (compression, resumption) and end at `MAX_CALL_MINUTES`. See "Live voice" |
| Customer confirmation message | [partial] | Code exists, but it only writes to `outbox.jsonl`. Nothing reaches the customer. Because owner alerts run on a background thread, `confirmation_sent` is always false during a call, so the agent never claims a message was sent |
| CRM sync (`crm/`) | [built] | Bookings, cancellations, moves, leads, notes and the call summary go into a `crm_outbox` queue and a worker pushes them to a backend with retries. Only the stub backend exists |
| Queue tools (`crm_admin.py`) | [built] | `status` (counts, age of the oldest waiting job, dead jobs with their errors; exit code 1 when one exists), `requeue` (dead jobs back to pending) and `reconcile` (a dry run unless you add `--apply`; `--since <date>` limits it) |
| Real CRM backend | [planned] | Waiting for database access and a sample record of each type; the target system is not decided |
| Reconciliation between `bookings` and the CRM | [partial] | `crm_admin.py reconcile` compares `bookings` with the queue and queues what is missing. It cannot compare with the CRM itself until a real backend can read from it, and nothing runs it automatically |
| Review gate (`verified: true`) | [partial] | Implemented. `agent.py` ingests with `only_verified=False` unless the tenant's `config.json` has `"only_verified": true`, which indexes only verified pages. Partial until every tenant that serves real callers has it switched on |
| Retrieval evaluation (`eval_draft.py`, `eval_run.py`, `live_eval.py`) | [partial] | Scripts draft questions, measure retrieval and check the live model. `min_score` is 0.25 for the two test tenants, chosen from a 24-question run on the 115-page one |
| Automated tests (`test_crm.py`, `test_injection.py`, `test_session.py`) | [partial] | `test_crm.py`: CRM queue and worker, tenant names, phone numbers, name check, confirmation gate, cancel, reschedule, claim check, owner alerts, leads, notes, reconcile, alert retry queue, purge booking without a phone. `test_injection.py`: attacks on the server rules. `test_session.py`: model fallback and the live voice path with a fake model. Nothing yet for retrieval, and the real Telegram API is only checked by hand, and the model itself is only tested by hand |
| Injection tests (`test_injection.py`, `live_injection.py`) | [built] | `test_injection.py` needs no key and checks what the server enforces: who can cancel what, which slots can be booked, what an alert can contain. `live_injection.py <tenant>` types attacks at the live model |
| Data retention (`purge.py`) | [built] | Deletes call logs, summaries, finished CRM jobs and wrong-code records older than N days (a dry run unless `--apply`). Nothing runs it automatically |
| Web chat server and telephony | [planned] | |
| Portal and API | [planned] | |

## How it works

```
OFFLINE: build one tenant's knowledge
 PDF -> tenant_docs.py add -> kb/<tenant>/raw/*.md -> check against the PDF -> verify / unverify -> ingest
        (manual_qa.py:        (verified: false)                                                     (clean, chunk,
         4-page slices,                                                                              embed, store in
         cache, retry)                                                                               tenant_<id> collection)

ONLINE: one conversation (one run of agent.py)
 typed text, or a .wav file   +   optional caller number (simulated caller ID)
   -> stt.py (if audio) -> tenant resolved by the server (id / dialed number / business name)
   -> Session: retrieve chunks for the question -> Gemini chat + tools -> reply
         tools:  save_note, save_lead, transfer_to_owner      (always)
                 check_availability, book_appointment,        (only if the tenant has a scheduling block)
                 reschedule_booking, cancel_booking
   -> confirmation gate: book, reschedule and cancel are refused the first time and run only after the
                 caller has spoken again with the same details
   -> claim check: a reply with an unverified confirmation code is corrected before it is shown or spoken
   -> notify.py: Telegram or outbox alert to the owner (booking, move, cancellation, note, lead, call-me request),
                 sent on a background thread; confirmation to the customer: written to outbox.jsonl only
   -> crm: bookings, cancellations, moves, leads and notes are added to the crm_outbox table in voicedesk.db
   -> tts.py (if audio) -> reply.wav
 on exit -> waits for the owner alerts -> calls/<tenant>/ log + summary -> report.py
         -> the summary is queued for the CRM (only when the caller number came from caller ID)
         -> crm.flush(): the worker pushes queued jobs to the CRM backend
            (retry with backoff, then dead; a CRM outage never blocks a call)
```

The booking in `voicedesk.db` is the source of truth for slots. The CRM is a mirror that is written to later.
Each job has an idempotency key built from server values (`booking:<tenant>:<UTC slot>:<code>`,
`cancel:<tenant>:<UTC slot>:<code>`, `lead:<tenant>:<call>:<hash of the need>`, `note:<tenant>:<call>:<hash of
the note>` and `summary:<tenant>:<call>`), so a retry can't create a second record, and the same need said twice
in one call is one lead. A move is a cancel job followed by a booking job.

The live voice path uses the same tools, gate state, call log and summary, but the model hears and speaks
directly instead of reading a `<context>` block. See "Live voice".

## Project structure

```
VoiceDesk/
  agent.py              entry point: resolves the tenant, indexes pages, chat loop, .wav input, and the audio side of live voice
  session.py            one Session per call: prompt, tools, retrieval, model fallback, call log, summary; LiveSession for live voice
  bookings.py           availability, bookings, cancelling, rescheduling and notes in SQLite (voicedesk.db)
  crm_admin.py          queue status, requeue of dead jobs, reconcile of bookings that never reached the queue
  crm/                  CRM sync: queue, worker and backends (see "CRM sync")
    __init__.py           public functions: enqueue_booking, enqueue_cancel, flush
    base.py               RetryableError and PermanentError
    outbox.py             the crm_outbox table and add(); database path from VOICEDESK_DB, default voicedesk.db (the tests set it)
    producer.py           enqueue_booking, enqueue_cancel, enqueue_lead, enqueue_note, enqueue_summary; never raise into a call
    worker.py             process_one: retry with backoff, dead after 3 tries; also retries failed Telegram alerts and alerts the owner about a dead job
    stub.py               StubBackend: writes crm_stub.jsonl instead of calling a CRM
  test_crm.py           automated tests, run with python test_crm.py
  test_injection.py     attack tests that need no API key, run with python test_injection.py
  test_session.py       tests of the model fallback and the live voice path with a fake model
  live_injection.py     types attacks at the live model: python live_injection.py <tenant>
  purge.py              deletes old call logs and database rows (dry run unless --apply)
  eval_draft.py         drafts English and Hinglish test questions from a tenant's transcribed pages
  eval_run.py           measures retrieval on those questions and sweeps min_score
  live_eval.py          checks that the live voice model searches the documents and finds the right page
  notify.py             alerts for bookings, moves, cancellations, notes, leads and call-me requests (outbox, Telegram)
  calllog.py            per-call JSONL log and the call summary
  report.py             bookings, notes and call summaries for one tenant
  call_stats.py         call counts, minutes, how calls ended, outcomes and unanswered questions from the call logs
  rag_pipeline.py       chunking, embedding, ChromaDB ingest and search (one collection per tenant)
  manual_qa.py          PDF to page files with Gemini vision (resumable, cached)
  tenant_config.py      create tenants, load config, connect an owner's Telegram, number / name lookup
  tenant_docs.py        per-tenant document commands: add, status, verify, unverify, ingest, remove
  stt.py                speech-to-text for a .wav file
  tts.py                text-to-speech to a .wav file
  requirements.txt      full pip freeze, with exact versions
  tenants/<id>/         config.json per tenant               (data, not committed)
  manual_sources/<id>/  source PDFs                          (data, not committed)
  kb/<id>/raw/          transcribed pages, one .md per page  (data, not committed)
  vector_store/         ChromaDB data and ingest manifests   (data, not committed)
  calls/<id>/           call logs and summaries              (data, not committed)
  eval/<id>.jsonl       evaluation questions                 (data, not committed)
  models/               local copy of the embedding model    (not committed)
  voicedesk.db          bookings, notes and the crm_outbox queue, created in the folder you run from (not committed)
  crm_stub.jsonl        what the stub backend "sent" to the CRM (not committed)
  test_crm.db, test_crm_stub.jsonl, test_cancel*.db, test_resched*.db   created and removed by the tests (not committed)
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
LIVE_MODEL=gemini-3.8-live                 # optional: model for live voice (this is the default)
MAX_CALL_MINUTES=20                        # optional: a live call ends after this many minutes (default 20)
SPEECH_RMS=500                             # optional: microphone level that counts as speech; raise it in a noisy room (default 500)
DRAFT_MODEL=gemini-3.1-flash-lite          # optional: model that drafts evaluation questions (this is the default)
ALERTS_BACKGROUND=0                        # optional: send owner alerts inside the tool call (the tests set this)
DEAD_JOB_ALERTS=0                          # optional: do not alert the owner when a CRM job fails for good (the tests set this)
SILENCE_WARN_SECONDS=60                    # optional: seconds of caller silence before the model asks "are you still there?" (default 60)
SILENCE_END_SECONDS=120                    # optional: seconds of silence after which the call ends, counted from the start of the silence (default 120)
WASTE_WARN_AT=5                            # optional: off-topic or tool-less replies in a row before one warning (default 5)
WASTE_END_AT=7                             # optional: off-topic or tool-less replies in a row that end the call (default 7)
GOODBYE_GAP_SECONDS=4                      # optional: quiet seconds after the goodbye before the call hangs up (default 4)
AUDIO_COST_PER_MIN=0                       # optional: your price per minute of live audio, for the cost estimate in call_stats.py (0: no cost shown)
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

**2. Add and review a document and unverify pages**

```powershell
python tenant_docs.py add <tenant> guide.pdf
python tenant_docs.py status <tenant>
python tenant_docs.py verify <tenant> <doc> --pages 1-20,25      # or --all
python tenant_docs.py unverify <tenant> --pages 30,69,91
python tenant_docs.py ingest <tenant>
```

`<doc>` is the name shown by `status` (the PDF name in lowercase with underscores). Only verified pages are 
indexed by `ingest`. An unverified page leaves the search index only when the tenant's `config.json` has `"only_verified": true`; 
with it off, `agent.py` indexes unverified pages too. `ingest --include-unverified` is for development only. 
To remove a document, run`python tenant_docs.py remove <tenant> <doc> --yes` and then `ingest` again. Use `tenant_docs.py add` 
and not `python manual_qa.py`, which does the same without the review steps.

**3. Talk to the agent**

```powershell
python agent.py "Plumbing Agency"
python agent.py "Plumbing Agency" +919999900000      # optional caller number, in +E.164 form
```

The agent prints the tenant's greeting, indexes any new pages (unverified pages too, unless the tenant's config has `"only_verified": true`), then
answers until you type `exit` or `quit`. On exit it prints the call summary. A run of `agent.py` is one call: one
`Session`, one call log. With a caller number, the agent never asks for a number and the owner's alert marks it
"caller ID". Without one, the agent asks for a number before it books or saves anything.

**4. Try the voice path**

```powershell
python tts.py                                    # type a question, creates speech.wav
python agent.py "Plumbing Agency" +919999900000
You: speech.wav                                  # type the file name without quotes
```

The agent prints what it heard and its reply, and plays `reply.wav` on the speaker (`play_wav` in `agent.py`, needs `numpy` and `sounddevice`; with no speaker it logs the error and carries on). The
spoken turn goes through the same `Session` as typed text, so booking, notes and the call log work the same way.
Timings for each step go to `voicedesk.log`. For the live voice session, see "Live voice".

**5. See what was saved**

```powershell
python report.py <tenant>                  # upcoming bookings, notes and leads, recent call summaries
python report.py <tenant> --call <id>      # one call's transcript, with its tool calls
python call_stats.py <tenant> [--days N]    # calls, minutes, how calls ended, outcomes, questions the documents could not answer
```

A tenant without a `scheduling` block shows no bookings. To summarize an old call by hand, run
`python calllog.py calls/<tenant>/<id>.jsonl`.

**6. Run the tests**

```powershell
python test_crm.py
```

It runs every function whose name starts with `test_`, prints `ok` for each and the total at the end, sets
`ALERTS_BACKGROUND=0` so alerts are sent inside the tool call, and uses its own throwaway files (`test_crm.db`,
`test_crm_stub.jsonl`, `*test_cancel*.db`, `test_resched*.db`). It refuses to run against `voicedesk.db`.

**7. Try the CRM sync**

```powershell
python agent.py "Plumbing Agency" 9888555665   # book a slot, then type quit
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

**9. Measure retrieval and the live model**

```powershell
python eval_draft.py <tenant_id> --pages 40      # drafts questions into eval/<tenant_id>.jsonl
python eval_run.py <tenant_id>                   # retrieval hit rates and a min_score sweep
python live_eval.py <tenant> --n 12              # does the live model search, and find the right page
```

See "Evaluation" for what each one reports. These scripts send page text or question text to Gemini, and
`live_eval.py` needs a tenant with documents already ingested. Use demo data only: on the free tier, Google may
use what you send.

## Tenant configuration

`tenants/<id>/config.json` is merged over these defaults:

```json
{
  "language": "en",
  "greeting": "Thank you for calling {business_name}. How can I help?",
  "phone_numbers": [],
  "owner": {"notify_telegram_chat_id": null, "transfer_number": null},
  "retrieval": {"top_k": 5, "min_score": 0.20}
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

- Phone numbers must be in +E.164 form, and one number can belong to only one tenant.
- `require_phone` is read with a default of `true`. When it is on, `book_appointment`, `save_note`, `save_lead`
  and a call-me request refuse to run without a number, and `notify.py` refuses to send a booking alert without
  one. `cancel_booking` and `reschedule_booking` always need a number, whatever this setting says. A number given
  by the caller is read by `to_e164`: spaces, dots, dashes and brackets are removed, a bare 10-digit number or
  one starting with 0 or 91 becomes `+91...`, and an Indian number must have exactly 10 digits after `+91`.
  Anything else must already be a valid +E.164 number, or it is refused.
- A `scheduling` block switches on `check_availability`, `book_appointment`, `cancel_booking` and
  `reschedule_booking`. A day missing from `hours` is closed. Set `"ask_address": false` for a business that
  doesn't need an address (a clinic, for example). The same `hours` are written into the prompt as the working
  hours (see "Agent behavior").
- `notify.owner_to` is set automatically when the owner taps the Telegram link, along with `owner_channel`
  (`telegram`), `customer_channel` (`outbox`) and `confirm_customer` (`true`). `owner_channel` and
  `customer_channel` can be `outbox` or `telegram`, but `customer_channel` must stay `outbox`: a customer's phone
  number is not a Telegram chat id. With no `owner_to`, no owner alert is sent.
- `description` (optional) is a short text about the business that is added to the prompt, so the agent can
  answer general questions about what the business does.
- `disclosure` (optional) replaces the default AI and transcript notice that follows the greeting. An empty value
  falls back to the default, so the notice cannot be switched off.
- `docs_language` (optional, default `English`) is the language of the tenant's documents. The live voice model
  writes its document searches in it.
- `only_verified` (optional, default `false`) makes `agent.py` index only pages marked `verified: true`. Set it to
  `true` once a tenant's pages are checked against the PDF.
- `owner.transfer_number` is validated as a phone number and read by `transfer_to_owner`, but no call can be
  transferred yet. `owner.notify_telegram_chat_id` is not used anywhere.
- Tune `top_k` and `min_score` per tenant against its own test questions (see "Evaluation").

## Knowledge pipeline

- **Transcription** [built]: 4-page PDF slices go to a Gemini vision model. Refusal-like replies are retried
  once, then left for the next run. Results are cached by file hash, prompt version and model.
- **Cleaning** [built]: dot leaders, empty table cells and very long unbroken runs are removed, and pages that
  look like a table of contents are skipped.
- **Chunking** [built]: a page that fits in `MAX_CHUNK_TOKENS` (256, counted with the embedding model's own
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
| `only_verified` | tenant `config.json`, read by `agent.py` | Index only verified pages (default `false`) |
| `PROMPT_VERSION`, `VISION_MODEL` | `manual_qa.py` | Changing either re-transcribes |
| `FALLBACK_MODELS` | `.env` | Models tried after the main one fails (chat, call summary and speech to text) |

## Evaluation

Three scripts measure how well the agent finds the right page. They read and write `eval/<tenant_id>.jsonl`, one
question per line, which stays out of git.

- **`eval_draft.py <tenant_id> [--pages 12] [--force]`** picks random transcribed pages (a fixed seed, pages with
  at least 400 characters) and asks Gemini for two questions per page, one in English and one in Hinglish, that
  the page alone answers. It refuses to overwrite an existing file without `--force`, which loses your edits.
  Open the file and delete the unclear, unanswerable or unnatural questions before you use it.
- **`eval_run.py <tenant_id>`** runs every question against the `concept` tier, the `raw` tier, and the way a
  call searches (with `min_score` applied). It reports how often the right page comes first, how often it is in
  the top 5 and how often nothing comes back, with English and Hinglish shown separately. It also scores ten
  off-topic questions, sweeps `min_score` from 0.0 to 0.4 to show how many right answers are kept against how many
  off-topic questions are still answered, and lists the questions it missed.
- **`live_eval.py <tenant> [--n 12]`** sends each question as text to a fresh live voice session that has only
  `search_documents`, so it books nothing, and reports how often the model searched before answering, how often
  the right page was among the passages, and how many answers contained a number that no source contains. Its
  call logs are deleted afterwards.

## Live voice

[partial] `LiveSession` in `session.py` runs a call on the Gemini Live API. The model hears and speaks directly,
so a reply cannot be rewritten before the caller hears it. `agent.py` supplies the audio (a microphone and
speaker, or typed text).

```powershell
python agent.py <tenant id | number | business name> [caller number] --live    # microphone and speaker, use headphones
python agent.py <tenant id | number | business name> [caller number] --type    # you type, the live model answers
```

- **Shared with the text agent:** the prompt, the tools, the confirmation gate (a caller turn is counted when
  speech-to-text returns words, through `new_caller_turn()`), the call log and the summary.
- **Documents:** there is no `<context>` block. The model must call `search_documents` for any question about
  the business and answer only from the passages it returns. The search runs with the model's query and with the
  caller's own last words, and merges the results, because the model words its query differently from run to
  run. The query is written in the tenant's `docs_language`, and the answer is in the caller's language.
- **Model:** `LIVE_MODEL` in `.env`, default `gemini-3.8-live`. Both sides of the call are transcribed into the
  call log, and an interrupted reply is logged as interrupted.
- **Checks on spoken replies** can only log and print a warning, because audio cannot be taken back. They flag a
  confirmation code no tool returned (`unverified_code`), a reply that says something was booked, moved or
  cancelled when no booking tool returned ok in that turn (`claim_without_tool`), and a number that appears in
  none of the prompt, the caller's words, the passages or the tool results (`unsourced_number`). Dates with a
  month name and confirmation codes are skipped by the number check.
- **Long calls:** `live_config` turns on context window compression, which drops the oldest turns so the 15-minute
  limit no longer applies, and session resumption. The server sends a handle during the call, `LiveSession.handle()`
  keeps the newest, and `run_live` in `agent.py` reconnects with it when the server says goodbye or the connection
  drops (up to 5 times). The model keeps the conversation. Tested by hand: with `TEST_DROP_SECONDS=60` set in the
  terminal (a testing switch, never put it in `.env`), the connection was cut once and the model still knew the
  caller's name afterwards.
- **Call length limit:** `MAX_CALL_MINUTES` (default 20). One minute before it, a notice makes the model wrap up
  and say goodbye. At the limit the call ends and the summary is written.
- **Silence and time-wasting.** A caller silent for 60 seconds is asked once if they are still there; 60 seconds later the call 
  ends. Five replies in a row that are off-topic, repeated or made without any tool call get one warning, two more end the call
  (`WASTE_WARN_AT` and `WASTE_END_AT`; keep them at 5 and 7, because a caller who forgot a confirmation code hit the warning at 3). 
  Emergency words are never 
  counted, and each call's log records why it ended. `limits.max_call_minutes` in a tenant's `config.json` overrides `MAX_CALL_MINUTES`.
- **Ending the call.** The model has an `end_call` tool, used when the caller says goodbye or asks it to hang up. After the goodbye finishes, the call ends `GOODBYE_GAP_SECONDS` (default 4) later. A reply with no tool call at all also counts toward the time-wasting limit.
- **Languages:** the prompt tells the model to answer only in English, Hindi, Hinglish, Punjabi or Urdu (Hindi for
  other North Indian languages), and to ask the caller to repeat when speech is unclear or sounds like background
  noise. This is an instruction, not a switch, so the model can still slip.
- **Noise:** `agent.py` sends silence instead of microphone audio when nothing has been louder than `SPEECH_RMS`
  for a second, and the model's speech detection is set to low sensitivity (`realtime_input_config`). Background
  speech louder than the threshold still reaches the model.
- **Tests:** `test_session.py` covers model fallback and the live path with a fake model, and `live_eval.py` checks
  the search by hand. Compression, resumption and the length limit were checked by hand only.
- **Not done yet:** the microphone path has only been used in a few short tests, and the speech threshold is
  still a guess. Someone else clearly saying "yes" near the microphone can still confirm a booking, because the
  server can't tell voices apart. Headphones are still advised: words that arrive while the bot is speaking don't
  count as a turn, but the bot's echo is still sent to the model.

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
- **Offering times:** `check_availability` returns the free times and a `summary` that joins consecutive slots
  into ranges. With more than four free times the prompt tells the model to say the ranges ("every half hour from
  12:30 to 5:30") and ask what suits the caller; with four or fewer it reads each one. The full list is still in
  the result, so a time the caller names is checked against it.
- **Working hours:** `working_hours()` turns `scheduling.hours` into one sentence (for example "Monday to Friday
  9 AM to 6 PM; Saturday 10 AM to 2 PM; Sunday closed") that goes into the prompt. The agent says it only when
  asked, and it is correct even if a document says otherwise. Working hours are not the same as bookable times:
  a time must also be free and after `min_notice_minutes`, and only `check_availability` says which are.
- **Confirmation gate:** `book_appointment`, `reschedule_booking` and `cancel_booking` share one rule. The first
  call stores a key and the caller's turn number and returns `confirm_required`. The key is the start time, name,
  service and address for a booking, the code and new time for a move, and the code for a cancel. A call goes
  through only if the key is identical and the caller has spoken since. In a live call, a turn is counted when
  speech-to-text returns words (not when the microphone is loud, and not while the bot is speaking), and the
  caller's latest words must also contain a yes-word. The model can't skip the read-back and decides whether the
  reply was a yes, and the server now checks the word as well. In one test the model booked after "hmm". The
  phone number is not part of the key.
- **Caller name:** `book_appointment` refuses a missing or placeholder name (such as "not provided" or "unknown")
  with `name_required` before it takes a slot, and the prompt tells the model to ask the caller for a name.
- **Cancelling:** the caller gives the confirmation code, and the server cancels only a future booking whose code
  and phone number both match, so the model never chooses which booking to cancel. Every failure returns the same
  `booking_not_found`, so a caller can't find out which codes exist. After 3 failed tries in one call the tool
  answers `too_many_attempts`. A cancelled slot is offered again. The code is checked before the confirmation prompt, 
  so an unknown code gets `booking_not_found` straight away and counts as a failed try; only a code that matches 
  a booking gets `confirm_required` and a read-back.
- **Rescheduling:** the caller gives the code and the new time. `reschedule_booking` cancels the old booking and
  makes the new one in one transaction, so a failure leaves the old booking in place. The prompt forbids cancelling
  and booking again to move a booking. The CRM gets a cancel and a booking, and the owner is told.
  The code and the new time are checked before the confirmation prompt, so an unknown code or a taken slot is
  refused straight away. Wrong codes count toward the same three-try limit as cancelling.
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
- **AI and transcript notice:** `greeting_for()` appends a notice to the greeting, in English, that
  the caller is speaking to an AI assistant and that the business saves a written transcript of the call. The
  prompt also tells the model to say plainly that it is an AI if asked, never to claim to be human, and to say
  the business saves a written transcript, never that the call is private.
- **Caller number:** when the session is given a caller number, the agent never asks for it. Otherwise it asks
  for one. The owner's alert marks a caller-ID number "caller ID" and a spoken one "given by caller, not verified".
- **Confirmations:** the agent says a confirmation was sent only if the booking result has `confirmation_sent`
  true. That is true only when the channel reports `delivered` and the alert ran inside the tool call. The
  `outbox` channel only writes a file, and alerts normally run on a background thread, so in practice it is
  always false and no customer confirmation can be delivered until an SMS or WhatsApp channel exists.
- **Spoken replies:** on a spoken turn, replies are one or two short plain sentences with no lists or markdown.
- **Tenant and caller phone are set by the server.** The model never sees or sets `tenant_id` or the caller ID
  number, and an unknown dialed number never falls back to a default tenant.
- **Model fallback:** on an overload, a rate limit, a server error or an unknown model (HTTP 404, 429, 500, 502,
  503, 504), the session switches to the next model in `FALLBACK_MODELS` for the rest of the call and replays the
  conversation so far. If every model fails, `agent.py` prints a short apology and the call continues.
- **Returning callers** (off by default, `"returning_callers": true` in a tenant's `config.json`). If the number 
  from caller ID has booked before, the model may greet the caller by the name on record, and a `my_bookings` tool 
  answers "when is my appointment?" with days, times and services, never codes. Cancelling or moving still needs 
  the code. Caller ID can be spoofed, so this needs the owner's approval and belongs in the privacy notes.
  The prompt also gets the service of the caller's last booking (past or cancelled, never a list of history), 
  and the call summary shows the name as "from records, not confirmed".

## Notifications

`notify.py` builds every message in code from the tool result. The model never chooses the recipient or the text,
so a caller can't talk the agent into messaging a stranger. A failed send is logged and never breaks the call.

Owner alerts go to one background worker thread, so the caller does not wait for Telegram. `Session.close()`
waits up to 20 seconds for them and writes their results to the call log. Set `ALERTS_BACKGROUND=0` to send them
inside the tool call instead (the tests do this).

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
| Live voice | `gemini-3.8-live`, or `LIVE_MODEL` | `session.py` (`LiveSession`) |
| Page transcription | `gemini-3.1-flash-lite`, no fallback | `manual_qa.py` |
| Evaluation questions | `gemini-3.1-flash-lite`, or `DRAFT_MODEL` | `eval_draft.py` |
| Speech to text | `gemini-3.1-flash-lite`, then `FALLBACK_MODELS` | `stt.py` |
| Text to speech | `gemini-3.8-flash-lite-tts`, voice Kore, 24 kHz mono WAV | `tts.py` |
| Embeddings | `all-MiniLM-L6-v2` (sentence-transformers), loaded once per process from `models/` | `rag_pipeline.py` |

Model names change often, so check them against your account's current model list.

## Known issues

1. **No customer confirmation can be delivered.** `send()` has no SMS or WhatsApp channel, and the Telegram channel
   would receive a phone number where it needs a chat id. Because owner alerts run on a background thread,
   `confirmation_sent` is always false during a call, so the agent never claims a message was sent, but the caller
   still gets nothing.
2. **No call is transferred.** `agent.py` never passes the `transfer` argument to `Session`, so
   `transferring` can't happen. With owner alerts configured the result is `callback_requested`, and for a tenant
   without them it is `not_available`.
3. `.gitignore` already covers `*.db`, `*.jsonl`, `*.log`, `*.wav`, `calls/`, `models/` and the data folders, so 
    `outbox.jsonl`, `crm_stub.jsonl`, `voicedesk.db`, the evaluation files in `eval/`, and reports like `stats.md` and `report.md` 
    and the test databases stay out of git. They hold names, phone numbers and addresses, or text from a business's manual. 
    A new data file with a different extension must be added by hand.
4. A lead is stored as a note starting `LEAD:`, and the address is saved inside the booking's notes.
5. Owner alerts run on a background thread and the results are written to the call log when the call closes, so an alert still in flight when the process is killed can be lost. A failed Telegram send is queued and retried by the CRM worker (when the next call ends: after 15 s, then 30 s, then dead); a dead alert is written to `outbox.jsonl` as `[Telegram failed, not delivered]`, and a dead CRM job sends the owner one alert. A typed-in number is shown to the owner as unverified, and web chat has no caller ID at all.
6. A tenant has one owner chat. The Telegram link is first-tap-wins, and the command waits by polling the bot,
   so don't run two programs that read the same bot at once.
7. Call logs, `voicedesk.db`, alerts and `voicedesk.log` contain callers' names, numbers, addresses and speech. Keep them out of git. `python purge.py --days N --apply` deletes old ones, but nothing runs it on a schedule, and `voicedesk.log` and `outbox.jsonl` are not covered by it.
8. `retrieval.min_score` is a per-tenant setting. 0.25 was chosen from a 24-question run (10 off-topic) on one
    115-page tenant; the default in the config example is 0.20, and other tenants need their own run (see
    "Evaluation"). The in-memory search cache is cleared only by the process that ran the ingest, so a separate
    long-running process can serve stale results until it restarts.
9. The real Telegram send has no automated test (the retry queue does). The embedding model is English-focused, so test a multilingual 
model before serving other languages. Near-duplicate chunks from repeated manual sections can crowd out other results.
10. **The CRM can drift from `bookings`.** A booking, cancellation or move is saved first and queued second. If
    the code fails between the two (this happened once with a typo in `cancel_booking`), the database and the CRM
    disagree. `python crm_admin.py reconcile` finds bookings that never reached the queue and queues them, but it
    compares `voicedesk.db` with the queue only, not with the CRM, and nothing runs it automatically.
11. The stub backend identifies a contact by phone number, and the last call's name wins (`Rajan` became `rajan`).
    Notes and summaries upsert the contact with a name of `None`, so the real backend must never overwrite an
    existing name with it, and needs a policy for updating a contact.
12. The confirmation gate forces a read-back, and in a live call the server also needs a yes-word in the caller's latest words, but the model still decides whether the reply was a yes, and an unusual way of saying yes can be refused, so the model asks again. In one test it booked after "hmm", and it once took a bare "haan" to a question about three times as a choice (the read-back still caught it). The name check is a short blocklist, so it does not catch every placeholder, and nothing checks that the name was said by the caller. The yes list covers common Hindi, Hinglish and Punjabi spellings (hanji, krdo, theek and similar), but it will always miss some, so a real caller can be asked to confirm twice.
13. **The customer is not told when a booking moves or is cancelled.** The only customer message is the booking
    confirmation, so once real SMS or WhatsApp exists, the customer would keep a message with the old time and code.
14. **The claim check can misfire.** In a text call a reply is corrected when it says something was booked, moved or cancelled and no booking tool returned ok in that turn, or when it holds a code no tool returned. A reply that only repeats an earlier booking ("you're booked for 3 PM") also matches, and then the caller may hear the fallback sentence, which is in English only.
15. The call summary is queued for the CRM only when the caller number came from caller ID. A call where the caller
    only spoke a number leaves the summary out of the CRM.
16. **Live voice replies cannot be corrected.** The checks on spoken replies only log, so a wrong code, a false
    "booked" or an unsourced number has already been heard by the time it is flagged. The protection is in the
    tools and the confirmation gate.
17. The default `eval_draft.py` run uses 12 pages, which is too few to choose a `min_score`, and its questions are written from the page they test, so they are easier than real callers.
18. The limit of three wrong confirmation codes is kept per phone number for an hour, across calls (`code_failures` in `voicedesk.db`). A code also needs the caller's number to match, but a number the caller typed is not verified.
19. The time-wasting counter treats any reply without a tool call as a miss, so a long flow that needs many details (for example a caller who has to look up their confirmation code) can trigger the warning. The defaults are 5 and 7 (`WASTE_WARN_AT`, `WASTE_END_AT`); raise them if real callers get warned. Nothing yet tells "asking for the next detail" apart from "off-topic".

## Roadmap

- [x] Send the voice path through `Session` (tools, call log, summary)
- [x] Owner alerts for bookings, notes, leads and call-me requests (outbox, Telegram)
- [x] Address capture, lead capture, required callback number
- [x] Caller number argument passed from `agent.py` into `Session`
- [x] Model fallback for the chat, the call summary and speech to text
- [x] CRM outbox: queue, worker with retries, producer, stub backend, wired into booking and cancelling
- [x] Cancel a booking by confirmation code and caller number
- [x] Refuse placeholder caller names before a slot is taken
- [x] `confirmation_sent` true only when a message was actually delivered
- [x] Tests for the CRM queue, worker, tenant names, phone numbers, name check, confirmation gate, cancel,
      reschedule, claim check, owner alerts, leads, notes and reconcile (`test_crm.py`)
- [x] Confirmation gate enforced by the server for booking, rescheduling and cancelling
- [x] Reschedule tool (one transaction, new code, CRM cancel plus booking, owner told)
- [x] Owner alerts for moved and cancelled bookings
- [x] Claim check for stale or invented confirmation codes
- [x] Leads, notes and the call summary sent to the CRM through the same queue
- [x] Call summary built from verified tool results, with outcomes booked, moved and cancelled
- [x] A cancelled or moved booking is dropped from the in-call booking cache, so booking the same slot again makes
      a new booking and the old code is never returned again
- [x] `report.py` works for a tenant without a `scheduling` block
- [x] `crm_admin.py`: queue status, requeue of dead jobs, and reconcile of bookings that never reached the queue
- [x] AI and transcript notice after the greeting, and an honest answer when asked if the caller is talking to a human
- [x] Owner alerts off the call path (background thread, results written to the call log at close)
- [x] Live voice session on the Gemini Live API, with `search_documents` and checks on spoken replies
- [x] Scripts to draft an evaluation set, measure retrieval and check the live model
- [x] Working hours stated in the prompt from `scheduling.hours`
- [ ] Choose `min_score` per tenant from a larger evaluation run (40 or more pages)
- [ ] Try live voice with a real microphone and voice (headphones) in a normal setting, and tune `SPEECH_RMS`
- [x] Session resumption, compression and a call-length limit for calls over 15 minutes
- [ ] Real CRM backend (needs database access, collection names and a sample record of each type)
- [ ] Run `crm_admin.py status` on a schedule and alert the owner about dead jobs; compare with the real CRM once a
      backend can read from it
- [ ] Customer confirmation, and a message on a move or cancellation, by SMS or an approved WhatsApp template,
      behind the same `send()` function
- [ ] Real transfer to the owner's phone, once telephony exists
- [ ] Check each tenant's pages against the PDF, verify them, then set `"only_verified": true` in its config. E-labs is done 
      (115 pages checked, three held back because they show real names); the plumbing tenant is not yet
- [ ] Automated tests for retrieval and the real Telegram API, and a larger injection test suite: caller attacks and poisoned documents
- [ ] FastAPI server: web chat endpoint, session store with idle timeout, site key per tenant
- [ ] Portal: profile, document upload with status, test call, call list, Telegram link for owners
- [ ] Streaming speech measured against a latency budget of about 1.5 s per turn, and call limits
- [ ] Telephony: browser or local microphone first, then one real number. `session.close()` and `crm.flush()` must
      run when the line drops, not only when someone types quit
- [x] `call_stats.py` and the call-ending rules: silence, time-wasting and `end_call`, with the end reason in each call log
- [x] Returning-caller lookup (off by default)

## Telephony and privacy notes

- A phone call reaches your software only if a carrier delivers it. Each tenant needs a number on a carrier
  you control, and a business can forward its existing number to it.
- Live voice on the Gemini free tier: Google may use submitted content to improve its products. Use your own voice and
  fake data only. Real customer calls need the paid tier and the data-protection check first.
- Develop with a browser or laptop microphone first, and buy a real number only for the final demo.
- The CRM queue (`crm_outbox` in `voicedesk.db`) and the stub file `crm_stub.jsonl` hold callers' names and phone
  numbers, like the call logs. Keep them out of git and decide how long to keep them. Writing into a real CRM
  database needs the owner of that database to agree first.
- Callers must be told they are speaking to an AI and that the call is logged. `greeting_for()` builds the
  greeting with that notice, and the model says it is an AI when asked. Call logs hold what callers say, so keep
  `calls/` out of git and decide how long to keep it. Sending caller audio to a model provider raises consent and
  data-protection questions (for example India's DPDP Act); check them before real use.
- Returning-caller lookup (`returning_callers` in a tenant's `config.json`) reads stored names, services and upcoming booking times by caller ID. Caller ID can be spoofed, so enable it only with the owner's agreement, and cover it in the data-protection check.