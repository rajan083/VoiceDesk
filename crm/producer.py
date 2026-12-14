import logging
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