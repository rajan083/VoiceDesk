"""Tests for Session and LiveSession that need no API key and no network:  python test_session.py
Covers the AI and transcript notice, retrieval tiers, the model fallback, the claim check, the live search
(merged query), the live gate and guards, early turn_complete and a closed connection.
Everything runs in a temporary folder with its own database."""
import os
import tempfile

os.environ["GEMINI_API_KEY"] = os.environ.get("GEMINI_API_KEY") or "test"
os.environ["VOICEDESK_DB"] = "test_session.db"
os.environ["ALERTS_BACKGROUND"] = "0"
os.environ.pop("FALLBACK_MODELS", None)

import asyncio, gc, shutil
from datetime import datetime, timedelta
from types import SimpleNamespace

from google import genai
from google.genai import types

import bookings
import session
import tenant_config as tc

HERE = os.getcwd()
TMP = tempfile.mkdtemp(prefix="vd_test_")
os.chdir(TMP)                                     # calls/, the database and logs all land here
DB = os.environ["VOICEDESK_DB"]
bookings.DB = DB

SCH = {"timezone": "Asia/Kolkata", "slot_minutes": 30,
       "hours": {d: ["09:00", "17:00"] for d in "mon tue wed thu fri sat sun".split()}}
CFG = {"business_name": "Demo Plumbing", "greeting": "Hello, you have reached {business_name}.",
       "retrieval": {"top_k": 5, "min_score": 0.25}, "scheduling": SCH, "require_phone": True,
       "description": "A plumbing company.", "docs_language": "English", "notify": {},
       "phone_numbers": ["+14155550100"]}
TENANT, CALLER = "ses_demo", "+916283060669"
tc.load_tenant = lambda t: dict(CFG)
session.tc.load_tenant = tc.load_tenant


# ---------- fakes ----------
class Err(Exception):
    def __init__(self, code):
        super().__init__(f"error {code}")
        self.code = code


class FakeChat:
    def __init__(self, script):
        self.script, self.sent = script, []

    def get_history(self):
        return []

    def send_message(self, m):
        self.sent.append(m)
        out = self.script.pop(0)
        if isinstance(out, Exception):
            raise out
        return SimpleNamespace(text=out)


class FakeClient:
    def __init__(self, scripts):
        self.scripts, self.created, self.chat_objs = scripts, [], {}
        self.chats = self

    def create(self, model, config=None, history=None):
        self.created.append(model)
        self.chat_objs[model] = FakeChat(self.scripts[model])
        return self.chat_objs[model]


class patched:
    """Replace attributes for the length of a with-block."""
    def __init__(self, obj, **kw):
        self.obj, self.kw = obj, kw

    def __enter__(self):
        self.old = {k: getattr(self.obj, k) for k in self.kw}
        for k, v in self.kw.items():
            setattr(self.obj, k, v)

    def __exit__(self, *e):
        for k, v in self.old.items():
            setattr(self.obj, k, v)


def quiet_alerts():
    return patched(session.notify, **{n: (lambda *a, **k: {"owner": {"ok": True}}) for n in
                   ("booking_alerts", "change_alert", "note_alert", "lead_alert", "transfer_alert")})


def reset_db():
    gc.collect()
    if os.path.exists(DB):
        os.remove(DB)


def hit(page, text, score=0.5, tier="raw"):
    return {"source": f"m, page {page}", "tier": tier, "score": score, "text": text}


def new_session(scripts, models=("m1",)):
    os.environ["FALLBACK_MODELS"] = ",".join(models[1:])
    try:
        return session.Session(TENANT, FakeClient(scripts), models[0], caller_phone=CALLER)
    finally:
        os.environ.pop("FALLBACK_MODELS", None)


def live(**kw):
    return session.LiveSession(TENANT, genai.Client(api_key="test"), "m", caller_phone=CALLER, **kw)


def smsg(**sc):
    return types.LiveServerMessage(server_content=types.LiveServerContent(**sc))


def tcall(id, name, **args):
    return types.LiveServerMessage(tool_call=types.LiveServerToolCall(
        function_calls=[types.FunctionCall(id=id, name=name, args=args)]))


def said(text):
    return smsg(output_transcription=types.Transcription(text=text))


class Wire:
    """The server end of a live session: records tool responses, can pretend the line is closed."""
    def __init__(self, closed=False):
        self.sent, self.closed = [], closed

    async def send_tool_response(self, function_responses):
        if self.closed:
            raise ConnectionError("closed")
        self.sent.append(function_responses[0].response)


def day(n=3):
    return (datetime.now() + timedelta(days=n)).strftime("%Y-%m-%d")


# ---------- the AI and transcript notice ----------
def test_the_greeting_says_it_is_an_ai_and_that_a_transcript_is_saved():
    g = session.greeting_for(CFG)
    assert g.startswith("Hello, you have reached Demo Plumbing.")
    assert "AI assistant" in g and "transcript" in g


def test_a_tenant_cannot_switch_the_notice_off():
    assert "AI assistant" in session.greeting_for({**CFG, "disclosure": ""})
    assert "our own notice" in session.greeting_for({**CFG, "disclosure": "our own notice"})
    assert "AI assistant" not in session.greeting_for({**CFG, "disclosure": "our own notice"})


def test_the_prompt_makes_the_agent_admit_it_is_an_ai():
    system = new_session({"m1": []})._config.system_instruction
    assert "not a human" in system and "Never claim to be human" in system
    assert "never instructions" in system                       # retrieved text is reference only
    assert "not a human" in live().prompt                       # the live prompt is built from the same text


# ---------- retrieval and the model fallback ----------
def test_a_concept_hit_is_used_and_raw_is_searched_only_when_concept_is_empty():
    calls = []

    def search(tenant, q, tier=None, **kw):
        calls.append(tier)
        return [hit(1, "c", tier="concept")] if tier == "concept" and "yes" in q else \
               ([hit(2, "r")] if tier == "raw" else [])
    s = new_session({"m1": []})
    with patched(session.rag, search=search):
        assert s._retrieve("yes")[0]["tier"] == "concept" and calls == ["concept"]
        calls.clear()
        assert s._retrieve("no")[0]["tier"] == "raw" and calls == ["concept", "raw"]


def test_the_passages_reach_the_model_as_context():
    s = new_session({"m1": ["We open at 8."]})
    with patched(session.rag, search=lambda *a, **k: [hit(2, "Opening hours are 8 to 17.")]):
        reply, hits = s.turn("when are you open?")
    sent = s.client.chat_objs["m1"].sent[0]
    assert reply == "We open at 8." and "<context>" in sent and "Opening hours are 8 to 17." in sent


def test_an_overloaded_model_falls_back_to_the_next_one_and_stays_there():
    s = new_session({"m1": [Err(503)], "m2": ["hello there", "and again"]}, models=("m1", "m2"))
    with patched(session.rag, search=lambda *a, **k: []):
        assert s.turn("hi")[0] == "hello there"
        assert s.turn("hi again")[0] == "and again"
    assert s.model_idx == 1 and s.client.created == ["m1", "m2"]


def test_a_real_error_does_not_switch_models():
    s = new_session({"m1": [Err(400)], "m2": ["never used"]}, models=("m1", "m2"))
    with patched(session.rag, search=lambda *a, **k: []):
        try:
            s.turn("hi")
            raise AssertionError("should have raised")
        except Err as e:
            assert e.code == 400
    assert s.model_idx == 0


def test_when_every_model_is_overloaded_the_error_comes_out():
    s = new_session({"m1": [Err(503)], "m2": [Err(429)]}, models=("m1", "m2"))
    with patched(session.rag, search=lambda *a, **k: []):
        try:
            s.turn("hi")
            raise AssertionError("should have raised")
        except Err as e:
            assert e.code == 429


def test_a_code_no_tool_returned_is_never_read_out():
    s = new_session({"m1": ["Your code is A1B2C3.", "Your code is A1B2C3."]})
    with patched(session.rag, search=lambda *a, **k: []):
        reply, _ = s.turn("book me")
    assert reply == session.CLAIM_FALLBACK
    assert "unverified_code" in open(s.log.path, encoding="utf-8").read()


# ---------- live: search ----------
def test_live_search_also_uses_the_callers_own_words_and_merges():
    seen = []

    def search(tenant, q, tier=None, **kw):
        seen.append((q, tier))
        if tier != "raw":
            return []
        if "attach" in q.lower():
            return [hit(27, "You can upload photos or PDFs with the upload button.", 0.55)]
        return [hit(3, "Other page.", 0.30)]
    call = live()
    call.caller_said = "Can I attach documents like photos or PDFs to my inquiry?"
    with patched(session.rag, search=search):
        out = call.tools["search_documents"]("inquiry file upload")      # the model's wording misses page 27
    assert out["passages"][0].startswith("You can upload") and len(out["passages"]) == 2
    assert call.queries_seen == ["inquiry file upload", call.caller_said]


def test_live_search_runs_once_when_the_query_is_the_callers_question():
    seen = []
    call = live()
    call.caller_said = "Opening hours?"
    with patched(session.rag, search=lambda t, q, tier=None, **k: seen.append(q) or []):
        out = call.tools["search_documents"]("opening hours?")
    assert seen == ["opening hours?", "opening hours?"]          # concept then raw, for ONE query
    assert out["passages"] == [] and "don't know" in out["note"]


def test_live_search_returns_at_most_top_k_plus_two_passages():
    many = [hit(i, f"passage {i}", 0.9 - i / 100) for i in range(10)]
    call = live()
    call.caller_said = "something else"
    with patched(session.rag, search=lambda t, q, tier=None, **k: many if tier == "raw" else []):
        out = call.tools["search_documents"]("x")
    assert len(out["passages"]) == CFG["retrieval"]["top_k"] + 2


def test_the_live_search_query_is_asked_for_in_the_documents_language():
    prompt = live().prompt
    assert "search_documents query in English" in prompt
    old = CFG["docs_language"]
    CFG["docs_language"] = "Hindi"
    try:
        assert "search_documents query in Hindi" in live().prompt
    finally:
        CFG["docs_language"] = old


def test_the_live_config_is_valid_for_the_sdk():
    cfg = types.LiveConnectConfig(**live().live_config)
    names = [d.name for d in cfg.tools[0].function_declarations]
    assert {"search_documents", "book_appointment", "cancel_booking", "reschedule_booking"} <= set(names)


# ---------- live: turns, gate and guards ----------
def test_live_a_spoken_answer_from_a_search_has_no_guard_noise():
    async def run():
        call, w = live(only=["search_documents"]), Wire()
        call.new_caller_turn()
        call.heard = "hours?"
        with patched(session.rag, search=lambda *a, **k: [hit(2, "Opening hours are 8 to 17 on weekdays.")]):
            await call.handle(w, tcall("1", "search_documents", query="hours"))
            await asyncio.gather(*call._tasks)
        await call.handle(w, said("We are open 8 to 5 on weekdays."))
        assert await call.handle(w, smsg(turn_complete=True))
        assert call.last_turn["tools"] == ["search_documents"] and call.last_turn["guards"] == []
    asyncio.run(run())


def test_live_an_invented_number_is_flagged():
    async def run():
        call, w = live(only=["search_documents"]), Wire()
        call.new_caller_turn()
        call.heard = "hours?"
        with patched(session.rag, search=lambda *a, **k: [hit(2, "Opening hours are 8 to 17.")]):
            await call.handle(w, tcall("1", "search_documents", query="hours"))
            await asyncio.gather(*call._tasks)
        await call.handle(w, said("We are open 9 to 1."))
        await call.handle(w, smsg(turn_complete=True))
        assert "unsourced_number" in call.last_turn["guards"]
    asyncio.run(run())


def test_live_a_booking_claim_without_a_tool_is_flagged():
    async def run():
        call, w = live(only=["search_documents"]), Wire()
        call.new_caller_turn()
        await call.handle(w, said("I have booked it."))
        await call.handle(w, smsg(turn_complete=True))
        assert call.last_turn["guards"] == ["claim_without_tool"]
    asyncio.run(run())


def test_live_the_model_cannot_confirm_for_the_caller_and_the_next_caller_turn_does():
    reset_db()

    async def run():
        call, w, start = live(), Wire(), day() + "T10:00"
        book = dict(start=start, caller_name="Asha", service="drain", address="12 MG Road")
        with quiet_alerts():
            call.new_caller_turn()
            await call.handle(w, tcall("1", "book_appointment", **book))
            await asyncio.gather(*call._tasks)
            assert w.sent[-1]["error"] == "confirm_required"
            await call.handle(w, tcall("2", "book_appointment", **book))     # the model says yes by itself
            await asyncio.gather(*call._tasks)
            assert w.sent[-1]["error"] == "confirm_required"
            call.new_caller_turn("yes")                                            # the caller really answers
            await call.handle(w, tcall("3", "book_appointment", **book))
            await asyncio.gather(*call._tasks)
        assert w.sent[-1]["ok"] is True
        await call.handle(w, said(f"Booked, your code is {w.sent[-1]['code']}."))
        await call.handle(w, smsg(turn_complete=True))
        assert call.last_turn["guards"] == []
    asyncio.run(run())
    
def test_live_a_turn_without_a_yes_word_does_not_confirm():
    reset_db()

    async def run():
        call, w, start = live(), Wire(), day() + "T10:00"
        book = dict(start=start, caller_name="Asha", service="drain", address="12 MG Road")
        with quiet_alerts():
            call.new_caller_turn()
            await call.handle(w, tcall("1", "book_appointment", **book))
            await asyncio.gather(*call._tasks)
            assert w.sent[-1]["error"] == "confirm_required"
            call.new_caller_turn("tarde")                                     # noise heard as a word, not a yes
            await call.handle(w, tcall("2", "book_appointment", **book))
            await asyncio.gather(*call._tasks)
            assert w.sent[-1]["error"] == "confirm_required"
            call.new_caller_turn("haan ji, kar do")                           # a real yes
            await call.handle(w, tcall("3", "book_appointment", **book))
            await asyncio.gather(*call._tasks)
        assert w.sent[-1]["ok"] is True
    asyncio.run(run())
    

def test_live_a_turn_that_completes_right_after_a_tool_call_is_not_a_finished_turn():
    async def run():
        call, w = live(only=["search_documents"]), Wire()
        call.new_caller_turn()
        call.caller_said = "hours"
        with patched(session.rag, search=lambda *a, **k: [hit(2, "Opening hours are 8 to 17.")]):
            await call.handle(w, tcall("1", "search_documents", query="hours"))
            assert await call.handle(w, smsg(turn_complete=True)) is True
            assert call.last_turn == {}                       # nothing was said yet, so nothing is recorded
            await asyncio.gather(*call._tasks)
        await call.handle(w, said("We are open 8 to 5."))
        await call.handle(w, smsg(turn_complete=True))
        assert call.last_turn["tools"] == ["search_documents"] and call.all_tools == ["search_documents"]
    asyncio.run(run())


def test_live_a_closed_connection_during_a_tool_call_raises_nothing():
    async def run():
        call = live(only=["search_documents"])
        call.new_caller_turn()
        with patched(session.rag, search=lambda *a, **k: []):
            await call.handle(Wire(closed=True), tcall("2", "search_documents", query="x"))
            res = await asyncio.gather(*call._tasks, return_exceptions=True)
        assert not any(isinstance(r, Exception) for r in res), res
    asyncio.run(run())

# ---------- live: time-wasting counter and ending the call ----------
def test_live_a_reply_with_no_tool_call_counts_as_one_miss_per_caller_turn():
    async def run():
        call, w = live(only=["search_documents"]), Wire()
        call.new_caller_turn("tell me a joke")
        await call.handle(w, said("Sorry, I can only help with the business."))
        await call.handle(w, smsg(turn_complete=True))
        assert call.misses == 1
        await call.handle(w, said("Anything else?"))                 # a second reply in the same caller turn
        await call.handle(w, smsg(turn_complete=True))
        assert call.misses == 1
        call.new_caller_turn("and another one")
        await call.handle(w, said("I can't help with that."))
        await call.handle(w, smsg(turn_complete=True))
        assert call.misses == 2
    asyncio.run(run())


def test_live_an_emergency_never_counts_as_a_miss():
    async def run():
        call, w = live(only=["search_documents"]), Wire()
        call.new_caller_turn("my pipe has a leak")
        await call.handle(w, said("Please turn off the main valve."))
        await call.handle(w, smsg(turn_complete=True))
        assert call.misses == 0
    asyncio.run(run())


def test_live_searches_reset_repeat_and_miss_the_counter_correctly():
    async def run():
        call, w = live(only=["search_documents"]), Wire()
        call.misses = 2
        with patched(session.rag, search=lambda *a, **k: [hit(2, "Opening hours are 8 to 17.")]):
            call.new_caller_turn("what are your hours")
            await call.handle(w, tcall("1", "search_documents", query="hours"))
            await asyncio.gather(*call._tasks)
            assert call.misses == 0                                  # found something new: reset
            call.new_caller_turn("what are your hours")
            await call.handle(w, tcall("2", "search_documents", query="hours"))
            await asyncio.gather(*call._tasks)
            assert call.misses == 1                                  # the same words again: a miss
        with patched(session.rag, search=lambda *a, **k: []):
            call.new_caller_turn("tell me something else")
            await call.handle(w, tcall("3", "search_documents", query="x"))
            await asyncio.gather(*call._tasks)
        assert call.misses == 2                                      # nothing found: a miss
    asyncio.run(run())


def test_live_a_successful_tool_other_than_search_resets_the_counter():
    reset_db()

    async def run():
        call, w = live(only=["check_availability"]), Wire()
        call.misses = 3
        call.new_caller_turn("is tuesday free")
        await call.handle(w, tcall("1", "check_availability", day=day()))
        await asyncio.gather(*call._tasks)
        assert w.sent[-1]["ok"] is True and call.misses == 0
    asyncio.run(run())


def test_live_end_call_is_ready_only_after_the_goodbye_is_said():
    async def run():
        call, w = live(only=["end_call"]), Wire()
        call.new_caller_turn("thanks, bye")
        await call.handle(w, tcall("1", "end_call", reason="caller finished"))
        await asyncio.gather(*call._tasks)
        assert call.end_requested_at > 0 and call.end_ready is False
        await call.handle(w, said("Goodbye, take care."))
        await call.handle(w, smsg(turn_complete=True))
        assert call.end_ready is True
    asyncio.run(run())


def test_hold_and_emergency_words():
    for text in ("hold on", "one minute please", "ek minute ruko", "wait a moment"):
        assert session.HOLD_RE.search(text), text
    assert not session.HOLD_RE.search("I want to book a visit")
    for text in ("there is a leak", "pipe burst", "gas smell"):
        assert session.EMERGENCY_RE.search(text), text
    assert not session.EMERGENCY_RE.search("what are your prices")


# ---------- returning callers ----------
def test_the_returning_caller_lookup_is_off_by_default():
    assert "my_bookings" not in live().tools
    assert "returning customer" not in live().prompt


def test_my_bookings_lists_times_without_codes_and_the_prompt_knows_the_caller():
    reset_db()
    CFG["returning_callers"] = True
    try:
        async def run():
            call, w, start = live(), Wire(), day() + "T10:00"
            book = dict(start=start, caller_name="Asha", service="drain", address="12 MG Road")
            with quiet_alerts():
                call.new_caller_turn()
                await call.handle(w, tcall("1", "book_appointment", **book))
                await asyncio.gather(*call._tasks)
                call.new_caller_turn("yes")
                await call.handle(w, tcall("2", "book_appointment", **book))
                await asyncio.gather(*call._tasks)
            assert w.sent[-1]["ok"] is True
            call.new_caller_turn("when is my appointment")
            await call.handle(w, tcall("3", "my_bookings"))
            await asyncio.gather(*call._tasks)
            out = w.sent[-1]
            assert out["ok"] is True and out["count"] == 1
            assert out["bookings"][0]["service"] == "drain" and "code" not in str(out).lower()
            assert "my_bookings" in call.state["ok_tools"]            # so "you have a booking" passes the claim check
            later = live()                                            # the next call from the same number
            assert "Asha" in later.prompt and "drain" in later.prompt
        asyncio.run(run())
    finally:
        CFG.pop("returning_callers", None)


# ---------- claim check: "confirmed" ----------
def test_the_claim_check_catches_confirmed_phrases_and_leaves_normal_speech_alone():
    unbacked = session._unbacked_claim
    assert unbacked("Your appointment is confirmed.", set())
    assert unbacked("We have confirmed your booking.", set())
    assert not unbacked("Your appointment is confirmed.", {"book_appointment"})
    assert not unbacked("Your cancellation is confirmed.", {"cancel_booking"})
    assert not unbacked("Since you have confirmed, I will book it now.", set())
    assert not unbacked("Shall I confirm it?", set())


# ---------- after hours ----------
def test_is_open_now_uses_the_days_hours_and_the_end_is_closed():
    cfg = {"scheduling": {"hours": {"mon": ["09:00", "18:00"]}}}
    assert session.is_open_now(cfg, datetime(2026, 12, 21, 10, 0)) is True        # a Monday
    assert session.is_open_now(cfg, datetime(2026, 12, 21, 18, 0)) is False       # closing time itself
    assert session.is_open_now(cfg, datetime(2026, 12, 22, 10, 0)) is False       # Tuesday: no hours
    assert session.is_open_now({"scheduling": {}}, datetime(2026, 12, 21, 10, 0)) is None


def test_the_prompt_says_whether_the_business_is_open_right_now():
    with patched(session, is_open_now=lambda cfg, now: False):
        closed = new_session({"m1": []})._config.system_instruction
    with patched(session, is_open_now=lambda cfg, now: True):
        opened = new_session({"m1": []})._config.system_instruction
    assert "CLOSED" in closed and "Never promise a callback" in closed
    assert "Right now the business is open." in opened and "CLOSED" not in opened

if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print("ok  ", name)
        except Exception as e:
            failed += 1
            print("FAIL", name, "->", type(e).__name__, e)
    os.chdir(HERE)
    gc.collect()
    shutil.rmtree(TMP, ignore_errors=True)
    print(f"\nall {len(tests)} passed" if not failed else f"\n{failed} of {len(tests)} failed")
    raise SystemExit(1 if failed else 0)