import logging, hashlib
from datetime import datetime
from zoneinfo import ZoneInfo

from .outbox import add

log= logging.getLogger(__name__)

def enqueue_booking(tenant_id, call_id, start_local, timezone, caller_name, phone, service, code):
    try:
        start_utc= (datetime.fromisoformat(start_local).replace(tzinfo=ZoneInfo(timezone)).astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%MZ"))
        idem_key= f"booking:{tenant_id}:{start_utc}:{code}"
        payload= {"call_id": call_id, "caller_name": caller_name, "phone": phone, "start_utc": start_utc, "service": service, "code": code}
        return add(tenant_id, "booking", idem_key, payload)
    except Exception:
        log.exception("crm enqueue failed")
        return None

def enqueue_cancel(tenant_id, call_id, code, start_utc):
    try:
        booking_key = f"booking:{tenant_id}:{start_utc}:{code}"     # the key the original booking used
        idem_key = f"cancel:{tenant_id}:{start_utc}:{code}"                                              # cancel + tenant + code
        payload = {"call_id": call_id, "code": code, "start_utc": start_utc, "booking_idem_key": booking_key}
        return add(tenant_id, "cancel", idem_key, payload)
    except Exception:
        log.exception("crm enqueue failed")
        return None


def _h(text):
    return hashlib.sha1((text or "").strip().lower().encode()).hexdigest()[:10]


def _enqueue(tenant_id, kind, key, payload):
    try:
        return add(tenant_id, kind, key, payload)
    except Exception:
        log.exception("crm enqueue failed")
        return None


def enqueue_lead(tenant_id, call_id, caller_name, need, address, callback_time, phone):
    # one record per distinct need in a call: the same need said twice is ignored
    return _enqueue(tenant_id, "lead", f"lead:{tenant_id}:{call_id}:{_h(need)}",
                    {"call_id": call_id, "caller_name": caller_name, "need": need, "address": address,
                     "callback_time": callback_time, "phone": phone})


def enqueue_note(tenant_id, call_id, note, phone):
    return _enqueue(tenant_id, "note", f"note:{tenant_id}:{call_id}:{_h(note)}",
                    {"call_id": call_id, "text": note, "phone": phone})


def enqueue_summary(tenant_id, call_id, text, phone):
    return _enqueue(tenant_id, "summary", f"summary:{tenant_id}:{call_id}",
                    {"call_id": call_id, "text": (text or "")[:2000], "phone": phone})