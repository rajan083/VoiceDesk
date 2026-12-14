# VoiceDesk

An AI phone receptionist for small businesses, built from scratch on hosted Gemini APIs (no voice platform).
It answers questions from a business's own manual (RAG), books appointments, takes messages and leads, asks the
owner to call a caller back, alerts the owner on Telegram, and keeps a log and summary of every call. Each
business is a separate **tenant** with its own phone number, settings, knowledge base and bookings.

> **Status: working terminal prototype, with a CRM sync layer that runs against a stub backend.** The knowledge
> pipeline, the multi-tenant setup, the agent with its tools (including booking and cancelling), speech in and
> out (on audio files), owner alerts, call logs and a durable queue that mirrors bookings and cancellations to a
> CRM are in place. The real CRM backend, a real customer message, a real call transfer, live microphone
> streaming, telephony, a web chat server and a portal are not built.
> Each section is marked `[built]`, `[partial]` or `[planned]`. Update the markers as the project changes, and
> don't describe a planned part as working.
> Last updated 2026-12-14 from the working tree (no commit hash recorded). Run the tests with
> `python test_crm.py`; it prints `all passed`. They cover the CRM queue, the worker, the booking name check and
> cancelling. The knowledge pipeline, retrieval and model fallback still have no automated tests.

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
| Cancel a booking (`bookings.cancel`, `cancel_booking` tool) | [built] | Needs the confirmation code and the caller's number to match, future bookings only, 3 failed tries per call. The slot is freed |
| Booking needs a real caller name (`_real_name` in `session.py`) | [built] | Refuses placeholders such as "not provided" with `name_required`, before a slot is taken |
| Address capture | [built] | Asked unless the tenant sets `scheduling.ask_address` to false |
| Callback number required before saving | [built] | `require_phone` (default on) makes the tools refuse with `phone_required` |
| Caller number from the command line | [built] | Second argument to `agent.py` simulates caller ID; real caller ID needs telephony. Numbers are normalized to +E.164 (`tenant_config.to_e164`); a bare 10-digit number gets `+91` |
| Lead capture (`save_lead`) | [built] | Saved as a note starting `LEAD:`, with an owner alert |
| Transfer to owner (`transfer_to_owner`) | [partial] | Sends the owner a "call this caller" alert. No call is transferred (see Known issues) |
| Owner alerts (`notify.py`) | [built] | Channels: `outbox` (a local file) and `telegram` |
| Owner onboarding by one-time Telegram link | [built] | Part of `tenant_config.py`, runs when a tenant is created |
| Model fallback | [built] | `FALLBACK_MODELS` for the chat and the call summary and speech to text|
| Call log and summary (`calllog.py`), report (`report.py`) | [built] | One log per call, summary at exit. `report.py` needs a `scheduling` block |
| Speech in/out (`stt.py`, `tts.py`) | [partial] | Works on `.wav` files, one request at a time, not streaming |
| Customer confirmation message | [partial] | Code exists, but it only writes to `outbox.jsonl`. Nothing reaches the customer. `confirmation_sent` is now true only when a channel reports `delivered`, so the agent no longer claims a message was sent |
| CRM sync (`crm/`) | [built] | Bookings and cancellations go into a `crm_outbox` queue and a worker pushes them to a backend with retries. Only the stub backend exists |
| Real CRM backend | [planned] | Waiting for database access and a sample record of each type; the target system is not decided |
| Reconciliation between `bookings` and the CRM | [planned] | Needed because a failure between the two writes leaves them out of step |
| Read-back before booking enforced by the server | [planned] | Today the prompt asks for it, and the model sometimes skips it |
| Review gate (`verified: true`) | [partial] | Implemented, but `agent.py` ingests with `only_verified=False` |
| Retrieval tuning and evaluation set | [planned] | `min_score` is a per-tenant setting, not yet measured |
| Automated tests (`test_crm.py`) | [partial] | Cover the CRM queue, worker, name check and cancelling. Nothing yet for retrieval, model fallback or Telegram |
| Injection test suite | [planned] | |
| Live microphone, streaming, barge-in | [planned] | |
| Web chat server and telephony | [planned] | |
| Portal and API | [planned] | |

## How it works

```
OFFLINE: build one tenant's knowledge
 PDF -> tenant_docs.py add -> kb/<tenant>/raw/*.md -> check against the PDF -> verify -> ingest
        (manual_qa.py:        (verified: false)                                          (clean, chunk,
         4-page slices,                                                                   embed, store in
         cache, retry)                                                                    tenant_<id> collection)

ONLINE: one conversation (one run of agent.py)
 typed text, or a .wav file   +   optional caller number (simulated caller ID)
   -> stt.py (if audio) -> tenant resolved by the server (id / dialed number / business name)
   -> Session: retrieve chunks for the question -> Gemini chat + tools -> reply
         tools:  save_note, save_lead, transfer_to_owner      (always)
                 check_availability, book_appointment,        (only if the tenant has a scheduling block)
                 cancel_booking
   -> notify.py: Telegram or outbox alert to the owner (booking, note, lead, call-me request)
                 confirmation to the customer: written to outbox.jsonl only
   -> crm: a booking or a cancellation is added to the crm_outbox table in voicedesk.db
   -> tts.py (if audio) -> reply.wav
 on exit -> calls/<tenant>/ log + summary -> report.py
         -> crm.flush(): the worker pushes queued jobs to the CRM backend
            (retry with backoff, then dead; a CRM outage never blocks a call)
```

The booking in `voicedesk.db` is the source of truth for slots. The CRM is a mirror that is written to later.
Each job has an idempotency key built from server values (`booking:<tenant>:<UTC slot>:<code>` and
`cancel:<tenant>:<UTC slot>:<code>`), so a retry can't create a second record.

## Project structure

```
VoiceDesk/
  agent.py              entry point: resolves the tenant, indexes pages, chat loop, .wav input
  session.py            one Session per call: prompt, tools, retrieval, model fallback, call log, summary
  bookings.py           availability, bookings, cancelling and notes in SQLite (voicedesk.db)
  crm/                  CRM sync: queue, worker and backends (see "CRM sync")
    __init__.py           public functions: enqueue_booking, enqueue_cancel, flush
    base.py               RetryableError and PermanentError
    outbox.py             the crm_outbox table and add(); database path from VOICEDESK_DB
    producer.py           enqueue_booking and enqueue_cancel; never raise into a call
    worker.py             process_one: retry with backoff, dead after 3 tries
    stub.py               StubBackend: writes crm_stub.jsonl instead of calling a CRM
  test_crm.py           automated tests, run with python test_crm.py
  notify.py             alerts for bookings, notes, leads and call-me requests (outbox, Telegram)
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
  test_crm.db, test_crm_stub.jsonl, test_cancel.db   created and removed by the tests (not committed)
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

**3. Talk to the agent**

```powershell
python agent.py "Plumbing Agency"
python agent.py "Plumbing Agency" +919999900000      # optional caller number, in +E.164 form
```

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

`report.py` only works for a tenant that has a `scheduling` block. To summarize an old call by hand, run
`python calllog.py calls/<tenant>/<id>.jsonl`.

**6. Run the tests**

```powershell
python test_crm.py
```

It prints `all passed` and uses its own throwaway files (`test_crm.db`, `test_crm_stub.jsonl`, `test_cancel.db`),
never `voicedesk.db`.

**7. Try the CRM sync**

```powershell
$env:VOICEDESK_DB = "test.db"                  # keep the queue out of the real database (see Known issues, item 17)
python agent.py "Plumbing Agency" 6283060669   # book a slot, then type quit
python -c "import sqlite3; print(sqlite3.connect('test.db').execute('select kind, status, idem_key from crm_outbox').fetchall())"
Get-Content crm_stub.jsonl                      # what the stub backend received
Remove-Item Env:VOICEDESK_DB
```

A successful booking leaves a `booking` row, `done` after the call ends, and a contact line and an appointment line
in `crm_stub.jsonl`. Cancelling it in a later call adds a `cancel` row and a `cancel_appointment` line. A job that
fails is retried after 15 s, then 30 s, and is marked `dead` on the third failure. A permanent error is marked `dead`
at once. The `last_error` column holds the reason.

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
- Tune `top_k` and `min_score` per tenant against its own test questions.

## Knowledge pipeline

- **Transcription** [built]: 4-page PDF slices go to a Gemini vision model. Refusal-like replies are retried
  once, then left for the next run. Results are cached by file hash, prompt version and model.
- **Cleaning** [built]: dot leaders, empty table cells and very long unbroken runs are removed, and pages that
  look like a table of contents are skipped.
- **Chunking** [built]: a page of up to 180 words stays whole (the check counts words, see Known issues). Longer
  pages are split into sentences, cut at semantic breakpoints and capped by the embedding model's own tokenizer.
  Tiny fragments are merged back.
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
  (unless the tenant turns it off) and the preferred day, check availability, offer two or three times, read back
  the date, time and name, wait for a yes, then book and read out the confirmation code. The prompt forbids
  inventing times, codes or availability. The server checks the slot again, and a unique index in SQLite stops two
  bookings for the same slot.
- **Caller name:** `book_appointment` refuses a missing or placeholder name (such as "not provided" or "unknown")
  with `name_required` before it takes a slot, and the prompt tells the model to ask the caller for a name.
- **Cancelling:** the caller gives the confirmation code, and the server cancels only a future booking whose code
  and phone number both match, so the model never chooses which booking to cancel. Every failure returns the same
  `booking_not_found`, so a caller can't find out which codes exist. After 3 failed tries in one call the tool
  answers `too_many_attempts`. A cancelled slot is offered again.
- **Messages and leads:** `save_note` passes a message to the owner. `save_lead` is for a caller who wants a quote,
  a callback or a visit but isn't booking: it saves their name, need, address and best time. The agent says a
  message was passed on only after the tool returns ok. Notes and leads share a limit of 10 per call.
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
| Speech to text | `gemini-3.1-flash-lite` built from `FALLBACK_MODELS`; the first entry is wrong (Known issues, item 1) | `stt.py` |
| Text to speech | `gemini-3.8-flash-lite-tts`, voice Kore, 24 kHz mono WAV | `tts.py` |
| Embeddings | `all-MiniLM-L6-v2` (sentence-transformers), loaded once per process from `models/` | `rag_pipeline.py` |

Model names change often, so check them against your account's current model list.

## Known issues

1. **No customer confirmation can be delivered.** `send()` has no SMS or WhatsApp channel, and the Telegram channel
   would receive a phone number where it needs a chat id. `confirmation_sent` is now true only when a channel
   reports `delivered`, so the agent no longer claims a message was sent, but the caller still gets nothing.
2. **`report.py` fails with a `KeyError` for a tenant without a `scheduling` block.**
3. **No call is transferred.** `agent.py` never passes the `transfer` argument to `Session`, so
   `transferring` can't happen. With owner alerts configured the result is `callback_requested`, and for a tenant
   without them it is `not_available`.
4. **`chunk_body` is defined twice in `rag_pipeline.py`.** The second definition wins and compares the number of
   words, not tokens, against `MAX_CHUNK_TOKENS`, so a page of up to 180 words stays whole even if it is longer
   than the embedding model's limit. `toc_files` in the ingest result is always empty.
5. `agent.py` ingests with `only_verified=False`, so unreviewed transcriptions are served. A vision model can
   misread numbers and units, so check prices, hours and warnings against the PDF before you verify a page.
6. `.gitignore` already covers `*.db`, `*.jsonl`, `*.log`, `*.wav`, `calls/`, `models/` and the data folders, so
   `outbox.jsonl`, `crm_stub.jsonl`, `voicedesk.db` and the test databases stay out of git. They hold names, phone
   numbers and addresses. A new data file with a different extension must be added by hand.
7. A lead is stored as a note starting `LEAD:`, and the address is saved inside the booking's notes. The `notes`
   field the model can pass is not included in the owner's alert.
8. Owner alerts are sent inside the tool call, which adds a fraction of a second to that turn, and there is no
   retry or queue for them (the CRM sync does have one). A typed-in number is shown to the owner as unverified, and web chat has no caller ID at all.
9. A tenant has one owner chat. The Telegram link is first-tap-wins, and the command waits by polling the bot,
    so don't run two programs that read the same bot at once.
10. Call logs, `voicedesk.db`, alerts and `voicedesk.log` contain callers' names, numbers, addresses and
    speech. Keep them out of git and decide how long to keep them.
11. `python manual_qa.py <tenant>` reads every PDF in `manual_sources/` directly, not from the tenant's
    subfolder. Use `tenant_docs.py add`.
12. `agent.py` still contains `answer()` and `llm()`, which nothing calls. `notify.py` still imports `smtplib`
    and `EmailMessage`. Playback uses `os.startfile`, so it works on Windows only.
13. `tts.py` raises a `NameError` if the response has no usage data, because `usage` is only set inside an `if`.
14. `retrieval.min_score` is a per-tenant setting that has not been measured. The in-memory search cache is
    cleared only by the process that ran the ingest, so a separate long-running process can serve stale results
    until it restarts.
15. The model fallback and the Telegram flow have not been exercised by any automated test. The embedding model
    is English-focused, so test a multilingual model before serving other languages. Near-duplicate chunks from
    repeated manual sections can crowd out other results.
16. **The CRM can drift from `bookings`.** A booking or cancellation is saved first and queued second. If the code
    fails between the two (this happened once with a typo in `cancel_booking`), the database and the CRM disagree
    and nothing repairs it. A reconciliation job that compares the two is not built.
17. `bookings.py` has `DB = "voicedesk.db"` hard-coded and ignores `VOICEDESK_DB`. The variable moves only the CRM
    queue, so a test call that books a slot still writes to the real `voicedesk.db`.
18. The stub backend identifies a contact by phone number, and the last call's name wins (`Rajan` became `rajan`).
    The real backend needs a policy for updating an existing contact.
19. The prompt asks for a read-back before booking, and the model sometimes skips it. The name check is a short
    blocklist, so it does not catch every placeholder, and nothing checks that the name was said by the caller.
20. There is no reschedule tool. A caller who asks to change a booking gets a call-me request, and the model may
    book a new slot while the old one stays booked.
21. A job in the queue that fails permanently is marked `dead` and nothing alerts anyone. Add monitoring before the
    real backend goes live.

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
- [x] Tests for the CRM queue, worker, name check and cancelling (`test_crm.py`)
- [ ] Real CRM backend (needs database access, collection names and a sample record of each type)
- [ ] Reconciliation between `bookings` and the CRM, and an alert for `dead` jobs
- [ ] Read-back before booking enforced by the server
- [ ] Reschedule tool
- [ ] Make `bookings.py` read the database path from `VOICEDESK_DB`
- [ ] Customer confirmation by SMS or an approved WhatsApp template, behind the same `send()` function
- [ ] Real transfer to the owner's phone, once telephony exists
- [ ] Evaluation set per tenant, then choose `min_score` from the results
- [ ] Review pages with numbers and warnings, then switch to `only_verified=True`
- [ ] Automated tests, and an injection test suite: caller attacks and poisoned documents
- [ ] FastAPI server: web chat endpoint, session store with idle timeout, site key per tenant
- [ ] Live microphone and streaming speech, then barge-in and call limits
- [ ] Portal: profile, document upload with status, test call, call list, Telegram link for owners
- [ ] Streaming speech in and out, measured against a latency budget of about 1.5 s per turn
- [ ] Telephony: browser or local microphone first, then one real number. `session.close()` and `crm.flush()` must
      run when the line drops, not only when someone types quit

## Telephony and privacy notes

- A phone call reaches your software only if a carrier delivers it. Each tenant needs a number on a carrier
  you control, and a business can forward its existing number to it.
- Develop with a browser or laptop microphone first, and buy a real number only for the final demo.
- The CRM queue (`crm_outbox` in `voicedesk.db`) and the stub file `crm_stub.jsonl` hold callers' names and phone
  numbers, like the call logs. Keep them out of git and decide how long to keep them. Writing into a real CRM
  database needs the owner of that database to agree first.
- Tell callers they are speaking to an AI, and tell them if the call is recorded or logged. Call logs hold what
  callers say, so keep `calls/` out of git and decide how long to keep it. Sending caller audio to a model
  provider raises consent and data-protection questions (for example India's DPDP Act); check them before
  real use.