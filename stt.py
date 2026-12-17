import os, sys, time
from google import genai
from dotenv import load_dotenv
from google.genai import types

load_dotenv()

client = genai.Client(api_key=os.environ["GEMINI_API_KEY"],
                      http_options=types.HttpOptions(api_version="v1beta"))

STT_MODEL = "gemini-3.1-flash-lite"
STT_MODELS = [STT_MODEL] + [m.strip() for m in os.environ.get("FALLBACK_MODELS", "").split(",") if m.strip() and m.strip() != STT_MODEL]


def _retryable(e):
    """Overload, rate limit or a model your key can't use: wait and try the next model. Anything else
    (a bad key, a bad request, audio the model rejects) fails at once instead of waiting 3 times."""
    code = getattr(e, "code", None) or getattr(e, "status_code", None)
    text = str(e).lower()
    return code in (404, 429, 500, 502, 503, 504) or any(
        s in text for s in ("resource_exhausted", "unavailable", "overloaded", "rate limit", "timed out", "timeout"))


def stt_llm(path, retries=3):
    """Transcribe a .wav file. Returns "" when the model heard no speech."""
    with open(path, "rb") as f:
        audio = f.read()

    for attempt in range(retries):
        model = STT_MODELS[attempt % len(STT_MODELS)]
        try:
            response = client.models.generate_content(
                model=model,
                contents=["Transcribe the speech only. Do not add any commentary.",
                          types.Part.from_bytes(data=audio, mime_type="audio/wav")])
            return (response.text or "").strip()
        except Exception as e:
            print(f"Error ({model}): {e}")
            if not _retryable(e):
                raise RuntimeError(f"Transcription failed: {e}") from e
            if attempt < retries - 1:
                time.sleep(2 * (attempt + 1))
    raise RuntimeError("Transcription failed.")


if __name__ == "__main__":
    print(stt_llm(sys.argv[1] if len(sys.argv) > 1 else "speech.wav"))