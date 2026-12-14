import os, json, sqlite3, time

SCHEMA = """
CREATE TABLE IF NOT EXISTS crm_outbox(
  id INTEGER PRIMARY KEY,
  tenant_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  idem_key TEXT NOT NULL UNIQUE,
  payload TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  attempts INTEGER NOT NULL DEFAULT 0,
  next_attempt_at REAL NOT NULL DEFAULT 0,
  last_error TEXT,
  external_id TEXT,
  created_at REAL NOT NULL);
"""

def db_path():
    return os.environ.get("VOICEDESK_DB", "voicedesk.db")

def connect():
    c = sqlite3.connect(db_path())
    c.execute(SCHEMA)
    return c

def add(tenant_id, kind, idem_key, payload):
    c = connect()
    cur = c.execute(
        "INSERT OR IGNORE INTO crm_outbox(tenant_id, kind, idem_key, payload, created_at)"
        " VALUES (?,?,?,?,?)",
        (tenant_id, kind, idem_key, json.dumps(payload), time.time()))
    c.commit()
    c.close()
    return cur.lastrowid if cur.rowcount else None