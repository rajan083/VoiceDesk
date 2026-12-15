import json, time, hashlib

class StubBackend:
    def __init__(self, path= "test_stub.jsonl"):
        self.path=path
    
    def _write(self, op, **fields):
        row= {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "op": op, **fields}
        with open(self.path, "a" , encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    
    def upsert_contact(self, phone, name):
        contact_id= "c_" + hashlib.sha1(phone.encode()).hexdigest()[:10]
        self._write("upsert_contact", id=contact_id, phone=phone, name=name)
        return contact_id
    
    def create_appointment(self, contact_id, *, start_utc, service, code, idem_key):
        ext= "appt_" + hashlib.sha1(idem_key.encode()).hexdigest()[:10]
        self._write("create_appointment", id= ext, contact=contact_id, start_utc= start_utc, service=service, code=code)
        return ext
    
    def cancel_appointment(self, *, booking_idem_key, code, idem_key):
        ext = "appt_" + hashlib.sha1(booking_idem_key.encode()).hexdigest()[:10]
        self._write("cancel_appointment", id=ext, code=code)
        return ext
    
    def create_lead(self, contact_id, *, need, address, callback_time, idem_key):
        ext = "lead_" + hashlib.sha1(idem_key.encode()).hexdigest()[:10]
        self._write("create_lead", id=ext, contact=contact_id, need=need,
                    address=address, callback_time=callback_time)
        return ext

    def add_note(self, contact_id, *, kind, text, call_id, idem_key):
        ext = "note_" + hashlib.sha1(idem_key.encode()).hexdigest()[:10]
        self._write("add_note", id=ext, contact=contact_id, kind=kind, text=text, call_id=call_id)
        return ext