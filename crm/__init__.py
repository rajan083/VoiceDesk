from .producer import enqueue_booking, enqueue_cancel
from .stub import StubBackend
from .worker import process_one

_backend = StubBackend("crm_stub.jsonl")

def get_backend():
    """One backend per process. The stub for now; the real CRM replaces it in step 7."""
    global _backend
    if _backend is None:
        _backend = enqueue_booking("crm_stub.jsonl")
    return _backend

def flush(limit=50):
    """Process due jobs now. Call once when a call ends, so nothing waits for a timer."""
    for _ in range(limit):
        if process_one(get_backend()) is None:
            break

__all__ = ["enqueue_booking", "enqueue_cancel", "flush"]