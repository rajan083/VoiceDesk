import asyncio, logging, os, queue, sys, threading, time, wave

from dotenv import load_dotenv
load_dotenv()                      # first, so every module below sees the .env values

import numpy as np
from google import genai
from google.genai import types
import rag_pipeline as rag
import tenant_config as tc
from tts import tts_llm
from stt import stt_llm
from session import Session, LiveSession, greeting_for, HOLD_RE
import crm

client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
MODEL = "gemini-3.1-flash-lite"   # verify
log = logging.getLogger("voicedesk.agent")

USAGE = ('usage: python agent.py <tenant id | phone number | business name> [caller number] [--live | --type]\n'
         '  (no flag)  type or give a .wav file\n'
         '  --live     live voice on your microphone and speaker (use headphones)\n'
         '  --type     live model, but you type instead of speaking')


def voice_answer(session, audio_path, out_path="reply.wav"):
    t0 = time.time(); question = stt_llm(audio_path)
    t1 = time.time()
    if not question:                                 # nothing was heard: don't send an empty turn to the model
        reply, hits = "Sorry, I didn't catch that. Could you say it again?", []
        tts_llm(reply, filename=out_path)
        return question, reply, hits
    reply, hits = session.turn(question, voice=True)
    t2 = time.time(); tts_llm(reply, filename=out_path)
    t3 = time.time()
    log.info("tenant=%s stt_ms=%d turn_ms=%d tts_ms=%d heard=%r",
             session.tenant_id, (t1-t0)*1000, (t2-t1)*1000, (t3-t2)*1000, question)
    return question, reply, hits


def prepare(tenant_arg, caller_arg=None):
    """Resolve the tenant, read the caller number, ingest the documents and refuse an empty index.
    Returns (tenant_id, caller). live_eval.py uses it too."""
    try:
        tenant_id = tc.resolve_tenant(tenant_arg)
    except ValueError as e:
        sys.exit(str(e))
    if not tenant_id:
        sys.exit(f"no tenant matches {tenant_arg!r}")
    try:
        caller = tc.to_e164(caller_arg) if caller_arg else None
    except ValueError as e:
        sys.exit(str(e))
    log.info("resolved %r -> %s", tenant_arg, tenant_id)

    # "only_verified": true in the tenant's config.json serves only pages that were checked against the PDF
    only_verified = bool(tc.load_tenant(tenant_id).get("only_verified", False))
    result = rag.ingest_tenant(tenant_id, only_verified=only_verified)  # skips unchanged files
    print(result)
    log.info("ingest tenant=%s %s", tenant_id, result)
    kb_files = [f for _, _, fs in os.walk(os.path.join(rag.KB_DIR, tenant_id))
                for f in fs if f.endswith(".md")]
    chunks = rag._col(tenant_id).count()
    if kb_files and chunks == 0:
        log.error("tenant %s has %d kb files but nothing indexed", tenant_id, len(kb_files))
        raise SystemExit(f"Nothing indexed for {tenant_id}. Delete vector_store\\manifest_{tenant_id}.json and run again.")
    if chunks == 0:
        log.warning("tenant %s has no documents, answers will have no context", tenant_id)
    if "error" in result:
        sys.exit(1)
    return tenant_id, caller


def hang_up(session):
    """At the end of every call: the summary for the owner, then the CRM sync."""
    try:
        print(session.close() or "")
    except Exception:
        log.exception("summary failed")
    try:
        crm.flush()
    except Exception:
        log.exception("crm flush failed")


# ---------------------------------------------------------------------------------------------------------
# Live voice. LiveSession (session.py) holds the prompt, tools, confirmation gate, guards and call log.
# These functions only move audio: microphone and speaker, or typed text.

IN_RATE, OUT_RATE = 16000, 24000
BLOCK = IN_RATE // 10                       # 100 ms of microphone audio per chunk
MIME = f"audio/pcm;rate={IN_RATE}"
SPEECH_RMS = int(os.environ.get("SPEECH_RMS", "500"))     # raise it in a noisy room, set in .env
MAX_CALL_SECONDS= int(os.environ.get("MAX_CALL_MINUTES", "20"))*60
END_NOTICE= ("System notice: this call must end in one minute. Politely tell the caller, offer to take a message if they need one, and say goodbye.")
SILENCE_WARN = int(os.environ.get("SILENCE_WARN_SECONDS", "60"))
SILENCE_END = int(os.environ.get("SILENCE_END_SECONDS", "120"))
GOODBYE_GAP= int(os.environ.get("GOODBYE_GAP_SECONDS" , "4"))           # quiet seconds after the goodbye, then hang up
WASTE_WARN_AT = int(os.environ.get("WASTE_WARN_AT", "5"))
WASTE_END_AT = int(os.environ.get("WASTE_END_AT", "7"))
SILENCE_NOTICE = ("System notice: the caller has been silent for a while. Ask once, briefly, whether they are still there. Say nothing else.")
WASTE_NOTICE = ("System notice: the caller's last several questions were not about this business. Tell them politely, once, that you can only help with this business's services, bookings and messages, and ask what they need.")
WASTE_END_NOTICE = ("System notice: end the call now. Politely say you cannot help further, say the owner can call back if they leave a message, and say goodbye in one sentence.")

class _Reconnect(Exception): ...
class _CallLimit(Exception): ...
class _CallEnd(Exception): ...

async def _notice(session, text):
    try:
        await session.send_realtime_input(text=text)
    except Exception:
        pass

async def _let_it_finish(speaker, wait=12):
    await asyncio.sleep(2)
    t= time.time()
    while speaker.playing() and time.time() -t < wait:
        await asyncio.sleep(0.3)


class Speaker:
    """Plays the model's 24 kHz audio from a queue, and can drop what has not played yet (barge-in)."""

    def __init__(self):
        import sounddevice as sd
        self.q, self.play_end = queue.Queue(), 0.0
        self.stream = sd.RawOutputStream(samplerate=OUT_RATE, channels=1, dtype="int16")
        self.stream.start()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            self.stream.write(self.q.get())

    def add(self, data):
        self.play_end = max(time.time(), self.play_end) + len(data) / (2 * OUT_RATE)
        self.q.put(data)

    def flush(self):
        try:
            while True:
                self.q.get_nowait()
        except queue.Empty:
            pass
        self.play_end = time.time()

    def playing(self):
        return time.time() < self.play_end + 0.3


class Talk:
    """Watches the microphone level to count caller utterances for the confirmation gate. It ignores sound
    while the bot is playing, so the bot's own voice can never count as the caller saying yes."""

    def __init__(self, call, playing):
        self.call, self.playing = call, playing
        self.loud = self.quiet = 0
        self.counted, self.awaiting, self.last_loud = False, False, 0.0

    def feed(self, pcm, now):
        x = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
        rms = float(np.sqrt(np.mean(x * x))) if len(x) else 0.0
        if rms >= SPEECH_RMS:
            self.loud, self.quiet, self.last_loud = self.loud + 1, 0, now
            if self.loud >= 3 and not self.counted and not self.playing():      # 300 ms of speech
                self.counted, self.awaiting = True, True
        else:
            self.quiet += 1
            if self.counted and self.quiet >= 7:                                 # 700 ms of quiet
                self.counted = False
                self.loud = 0
            elif not self.counted and self.quiet >= 3:
                self.loud = 0


def _greeting_text(call):
    greeting = greeting_for(call.cfg)
    return f"The caller has just connected. Say this greeting, word for word, and nothing else: {greeting}"

async def run_live(call):
    import sounddevice as sd
    loop = asyncio.get_running_loop()
    mic_q = asyncio.Queue()
    speaker = Speaker()
    talk = Talk(call, speaker.playing)
    call.is_playing= speaker.playing

    def on_mic(indata, frames, t, status):
        loop.call_soon_threadsafe(mic_q.put_nowait, bytes(indata))

    def on_audio(data):
        if talk.awaiting:                                                       # first sound of the answer
            ms = (time.time() - talk.last_loud) * 1000
            talk.awaiting = False
            call.log.add("metric", "first_audio_ms", ms=round(ms))
            print(f"  [first audio {ms:.0f} ms after you stopped talking]")
        speaker.add(data)

    mic = sd.RawInputStream(samplerate=IN_RATE, channels=1, dtype="int16", blocksize=BLOCK, callback=on_mic)
    mic.start()
    try:
        started, warned, dropped, reconnects = time.time(), [], [], 0
        silence_warned, waste_warned = [None], [False]
        max_s = int(call.cfg.get("limits", {}).get("max_call_minutes", MAX_CALL_SECONDS//60))*60
        
        while True:
            cfg = dict(call.live_config)
            if call.resume_handle:                                      # carry the same conversation over
                cfg["session_resumption"] = {"handle": call.resume_handle}
            call.go_away = False
            try:
                async with client.aio.live.connect(model=call.live_model, config=cfg) as session:
                    async def send_mic():
                        while True:
                            data = await mic_q.get()
                            talk.feed(data, time.time())
                            if time.time() - talk.last_loud > 1.0:
                                data= bytes(len(data))
                            await session.send_realtime_input(audio=types.Blob(data=data, mime_type=MIME))

                    async def receive():
                        while True:
                            async for msg in session.receive():
                                await call.handle(session, msg, on_audio=on_audio, on_interrupt=speaker.flush)
                                if call.go_away and call.resume_handle:
                                    raise _Reconnect()

                    async def watch_clock():
                        drop = int(os.environ.get("TEST_DROP_SECONDS", "0"))   # testing only: cut the connection once
                        while True:
                            await asyncio.sleep(1)
                            elapsed = time.time() - started
                            if drop and elapsed >= drop and not dropped:
                                dropped.append(1)
                                raise ConnectionError("test drop")
                            now= time.time()
                            if call.end_requested_at and (call.end_ready or now - call.end_requested_at > 10):
                                await _let_it_finish(speaker)
                                await asyncio.sleep(GOODBYE_GAP)
                                raise _CallEnd("caller_done")
                            hold= bool(HOLD_RE.search(call.state.get("last_said", "")))
                            if silence_warned[0] is None:
                                last= max(call.last_caller_at, started, speaker.play_end)
                                if now-last >= SILENCE_WARN+(180 if hold else 0):
                                    silence_warned[0]=now
                                    await _notice(session, SILENCE_NOTICE)
                            elif call.last_caller_at > silence_warned[0]:
                                silence_warned[0]= None
                            elif now-silence_warned[0] >= SILENCE_END- SILENCE_WARN:
                                raise _CallEnd("silence")
                            
                            if call.misses >= WASTE_END_AT and waste_warned[0]:
                                await _notice(session, WASTE_END_NOTICE)
                                await _let_it_finish(speaker)
                                raise _CallEnd("time_wasting")
                            elif call.misses >= WASTE_WARN_AT and not waste_warned[0]:
                                waste_warned[0] = True
                                await _notice(session, WASTE_NOTICE)
                            elif call.misses == 0:
                                waste_warned[0]= False
                            
                            left = max_s - elapsed
                            if left <= 60 and not warned:
                                warned.append(1)
                                try:
                                    await session.send_realtime_input(text=END_NOTICE)
                                except Exception:
                                    pass
                            if left <= 0:
                                raise _CallLimit()
                            
                    if reconnects == 0:
                        try:
                            await session.send_realtime_input(text=_greeting_text(call))
                        except Exception as e:
                            print(f"(greeting not sent: {e}; speak first)")
                        print("Listening. Speak now. Ctrl+C to hang up.\n")
                    tasks = [asyncio.create_task(f()) for f in (send_mic, receive, watch_clock)]
                    try:
                        await asyncio.gather(*tasks)
                    finally:
                        for t in tasks:
                            t.cancel()
            except _Reconnect:
                pass
            except _CallLimit:
                call.log.add("end", "time_limit")
                print("  [call length limit reached]")
                break
            except _CallEnd as e:
                call.log.add("end", str(e))
                print(f"    [call ended: {e}]")
                break
            except Exception as e:
                if not call.resume_handle:
                    raise                                               # nothing to resume from: end the call
                print(f"  [connection lost: {type(e).__name__}]")
            reconnects += 1
            if reconnects > 5:
                print("  [too many reconnects, ending the call]")
                break
            call.end_turn(interrupted=True)                             # log whatever was said so far
            print("  [reconnecting]")
    finally:
        mic.stop()
        mic.close()

async def run_typed(call):
    """No microphone or speaker: you type the caller's words. Tools, search, the confirmation gate and the
    guards all run for real; the answer shows as text. For testing in a noisy place."""
    loop = asyncio.get_running_loop()
    sent = {"t": None}

    def on_audio(data):                                         # the audio is not played in this mode
        if sent["t"]:
            ms = (time.time() - sent["t"]) * 1000
            sent["t"]=None
            call.log.add("metric", "first_audio_ms", ms=round(ms))
            print(f"  [first audio {ms:.0f} ms after you pressed Enter]")

    async with client.aio.live.connect(model=call.live_model, config=call.live_config) as session:
        async def receive():
            while True:
                async for msg in session.receive():
                    await call.handle(session, msg, on_audio=on_audio)

        rx = asyncio.create_task(receive())
        rx.add_done_callback(lambda t: t.cancelled() or print(f"  [connection ended: {t.exception()!r}]"))
        await session.send_realtime_input(text=_greeting_text(call))
        print("Type what the caller says. exit to hang up.\n")
        waste_warned = False
        silence_warned = None                                   # when the "still there?" notice was sent
        last_input = time.time()
        pending = None                                          # the input() call waiting for a line
        try:
            while not rx.done():
                if call.end_requested_at and (call.end_ready or time.time() - call.end_requested_at > 10):
                    await asyncio.sleep(GOODBYE_GAP)
                    call.log.add("end", "caller_done")
                    print(" [call ended: caller_done. Press Enter to finish]")
                    break
                if pending is None:
                    pending = loop.run_in_executor(None, input, "You: ")
                done, _ = await asyncio.wait({pending}, timeout=1)
                if not done:                                    # nothing typed this second: check the silence timer
                    now = time.time()
                    hold = bool(HOLD_RE.search(call.state.get("last_said", "")))
                    if silence_warned is None:
                        if now - last_input >= SILENCE_WARN + (180 if hold else 0):
                            silence_warned = now
                            sent["t"] = None
                            await session.send_realtime_input(text=SILENCE_NOTICE)
                    elif now - silence_warned >= SILENCE_END - SILENCE_WARN:
                        call.log.add("end", "silence")
                        print("  [call ended: silence. Press Enter to finish]")
                        break
                    continue
                line = pending.result().strip()
                pending = None
                if line.lower() in ("exit", "quit"):
                    break
                if not line:
                    continue
                last_input, silence_warned = time.time(), None
                if call.misses >= WASTE_END_AT and waste_warned:
                    sent["t"]=None
                    await session.send_realtime_input(text=WASTE_END_NOTICE)
                    await asyncio.sleep(6)                      # let the goodbye text arrive
                    call.log.add("end", "time_wasting")
                    print("  [call ended: time_wasting]")
                    break
                elif call.misses >= WASTE_WARN_AT and not waste_warned:
                    waste_warned = True
                    sent["t"]=None
                    await session.send_realtime_input(text=WASTE_NOTICE)
                elif call.misses == 0:
                    waste_warned = False
                call.heard = line
                call.flush_heard()                              # logs it as the caller's words
                call.new_caller_turn(line)                      # the confirmation gate counts this as a turn
                sent["t"] = time.time()
                await session.send_realtime_input(text=line)
        finally:
            rx.cancel()


def live_call(tenant_id, caller=None, typed=False):
    """One live call, until hang-up (Ctrl+C, or exit when typing)."""
    call = LiveSession(tenant_id, client, MODEL, caller_phone=caller)
    print(f"model={call.live_model}  tenant={tenant_id}  tools={', '.join(call.tools)}")
    try:
        asyncio.run(run_typed(call) if typed else run_live(call))
    except (KeyboardInterrupt, EOFError):
        pass
    except Exception as e:
        print(f"call ended: {type(e).__name__}: {e}")
        log.exception("live call failed")
    finally:
        print("\nHanging up...")
        hang_up(call)

def play_wav(path):
    """Play a 16-bit WAV and wait for it to finish. Never raises: no speaker must not break a call."""
    try:
        import numpy as np, sounddevice as sd
        with wave.open(path, "rb") as w:
            if w.getsampwidth() != 2:
                raise ValueError("only 16-bit WAV is supported")
            rate, channels = w.getframerate(), w.getnchannels()
            data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).reshape(-1, channels)
        sd.play(data, rate)
        sd.wait()
    except Exception:
        log.exception("could not play %s", path)


if __name__ == "__main__":
    logging.basicConfig(filename="voicedesk.log", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    typed = "--type" in sys.argv
    live = "--live" in sys.argv or typed
    args = [a for a in sys.argv[1:] if a not in ("--live", "--type")]
    if len(args) not in (1, 2):
        sys.exit(USAGE)
    TENANT_ID, caller = prepare(args[0], args[1] if len(args) == 2 else None)

    if live:
        live_call(TENANT_ID, caller, typed=typed)
        sys.exit(0)

    cfg = tc.load_tenant(TENANT_ID)
    print(greeting_for(cfg))
    print("\nType exit/quit to exit.\n")

    session = Session(TENANT_ID, client, MODEL, caller_phone=caller)
    try:
        while True:
            q = input("You: ").strip()
            if q.lower() in ("exit", "quit"):
                break
            if not q:
                continue
            if q.lower().endswith(".wav"):
                try:
                    heard, reply, hits = voice_answer(session, q)
                except Exception:
                    log.exception("voice turn failed")
                    print("Response: Sorry, I'm having trouble right now. Please try again in a moment.\n")
                    continue
                print(f"Heard: {heard}\nResponse: {reply}")
                play_wav("reply.wav")
                continue
            try:
                reply, hits = session.turn(q)
            except Exception:
                log.exception("turn failed on every model")
                print("Response: Sorry, I'm having trouble right now. Please try again in a moment.\n")
                continue
            print(f"Response: {reply}")
            log.info("Sources: %s", ", ".join(sorted({h["source"] for h in hits})) or "none")
    finally:
        hang_up(session)