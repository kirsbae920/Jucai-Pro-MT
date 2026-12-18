"""One schema shared by Qt, CLI and recovery workers."""

import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS contacts (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 name TEXT NOT NULL,
 source TEXT DEFAULT '',
 country TEXT DEFAULT '',
 state TEXT DEFAULT '',
 city TEXT DEFAULT '',
 occupation TEXT DEFAULT '',
 industry TEXT DEFAULT '',
 keywords TEXT DEFAULT '',
 age INTEGER,
 gender TEXT DEFAULT '',
 asset_value REAL,
 property_value REAL,
 email TEXT DEFAULT '',
 website TEXT DEFAULT '',
 consent INTEGER NOT NULL DEFAULT 0,
 consent_status TEXT NOT NULL DEFAULT 'unknown',
 notes TEXT DEFAULT '',
 created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS contacts_meta(key TEXT PRIMARY KEY, value INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS mt_tasks(id INTEGER PRIMARY KEY,name TEXT NOT NULL,archived INTEGER DEFAULT 0,
 created TEXT DEFAULT CURRENT_TIMESTAMP,size INTEGER DEFAULT 0,approved INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS mt_membership(task INTEGER,record INTEGER,PRIMARY KEY(task,record)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS mt_task_record ON mt_membership(record,task);
CREATE TABLE IF NOT EXISTS mt_runs(id INTEGER PRIMARY KEY,task INTEGER,mode TEXT,checked INTEGER,matched INTEGER,
 pending INTEGER,created TEXT DEFAULT CURRENT_TIMESTAMP,keep INTEGER);
CREATE INDEX IF NOT EXISTS mt_run_scope ON mt_runs(task,mode,id);
CREATE TABLE IF NOT EXISTS mt_matches(run INTEGER,id INTEGER,status INTEGER,PRIMARY KEY(run,id)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS mt_matches_view ON mt_matches(run,status,id);
CREATE TABLE IF NOT EXISTS mt_jobs(
 job TEXT PRIMARY KEY, path TEXT, signature TEXT, state TEXT, stats TEXT, position INTEGER,
 skip_bytes INTEGER, settings TEXT, updated TEXT DEFAULT CURRENT_TIMESTAMP);
"""
TRIGGERS = """
        CREATE TRIGGER IF NOT EXISTS trg_contacts_ai AFTER INSERT ON contacts BEGIN
          UPDATE contacts_meta SET value=value+1 WHERE key='total';
          UPDATE contacts_meta SET value=value+NEW.consent WHERE key='approved';
          UPDATE contacts_meta SET value=value+(NEW.consent_status='unknown') WHERE key='pending';
          UPDATE contacts_meta SET value=value+(NEW.consent_status='denied') WHERE key='denied';
        END;
        CREATE TRIGGER IF NOT EXISTS trg_contacts_ad AFTER DELETE ON contacts BEGIN
          UPDATE contacts_meta SET value=value-1 WHERE key='total';
          UPDATE contacts_meta SET value=value-OLD.consent WHERE key='approved';
          UPDATE contacts_meta SET value=value-(OLD.consent_status='unknown') WHERE key='pending';
          UPDATE contacts_meta SET value=value-(OLD.consent_status='denied') WHERE key='denied';
        END;
        CREATE TRIGGER IF NOT EXISTS trg_contacts_au AFTER UPDATE OF consent,consent_status ON contacts BEGIN
          UPDATE contacts_meta SET value=value+NEW.consent-OLD.consent WHERE key='approved';
          UPDATE contacts_meta SET value=value+(NEW.consent_status='unknown')-(OLD.consent_status='unknown') WHERE key='pending';
          UPDATE contacts_meta SET value=value+(NEW.consent_status='denied')-(OLD.consent_status='denied') WHERE key='denied';
        END;
"""

SECONDARY = {
    "idx_contacts_consent_created": "consent,id",
    "idx_contacts_region": "country,state,city",
    "idx_contacts_age_gender": "age,gender",
    "idx_contacts_name": "name COLLATE NOCASE,id",
    "mt_phone": "phone,id",
    "mt_state_zip": "state,zipcode,id",
    "mt_zip": "zipcode,id",
    "mt_source": "source_name,id",
}


def connect(path, cache_mb=64):
    c = sqlite3.connect(str(path), timeout=12)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA synchronous=NORMAL")
    c.execute("PRAGMA temp_store=FILE")
    c.execute(f"PRAGMA cache_size={-1024 * max(8, min(int(cache_mb), 512))}")
    return c


def rebuild(c):
    for name, cols in SECONDARY.items():
        c.execute(f"CREATE INDEX IF NOT EXISTS {name} ON contacts({cols})")
    c.execute("UPDATE contacts_meta SET value=0 WHERE key='deferred'")
    c.commit()


def defer(c):
    with c:
        c.execute("UPDATE contacts_meta SET value=1 WHERE key='deferred'")
        for name in SECONDARY:
            c.execute("DROP INDEX IF EXISTS " + name)


def meta(c):
    return dict(c.execute("SELECT key,value FROM contacts_meta"))


def ensure_contacts(c, repair=True):
    c.executescript(SCHEMA)
    cols = {r[1] for r in c.execute("pragma table_info(contacts)")}
    if "id" not in cols or "name" not in cols:
        raise ValueError("旧联系人表缺少必要列，已停止升级")
    if "mt_schema" not in meta(c):
        with c:
            c.execute("BEGIN IMMEDIATE")
            for k in "source country state city occupation industry keywords age gender asset_value property_value email website consent consent_status notes created_at custom_assets entity_key phone zipcode source_name source_url raw_payload name_status".split():
                if k not in cols:
                    typ = {
                        "age": "INTEGER",
                        "asset_value": "REAL",
                        "property_value": "REAL",
                        "consent": "INTEGER NOT NULL DEFAULT 0",
                        "consent_status": "TEXT DEFAULT 'unknown'",
                        "custom_assets": "TEXT DEFAULT '{}'",
                        "entity_key": "TEXT",
                    }.get(k, "TEXT DEFAULT ''")
                    c.execute(f"ALTER TABLE contacts ADD COLUMN {k} {typ}")
            c.execute(
                "UPDATE contacts SET consent=0 WHERE consent_status='denied' AND consent=1"
            )
            c.execute(
                "UPDATE contacts SET consent_status=CASE WHEN consent=1 THEN 'confirmed' ELSE 'unknown' END WHERE coalesce(consent_status,'') IN ('','unknown')"
            )
            counts = c.execute(
                "SELECT count(*),sum(consent=1),sum(consent_status='unknown'),sum(consent_status='denied') FROM contacts"
            ).fetchone()
            c.executemany(
                "INSERT OR REPLACE INTO contacts_meta VALUES(?,?)",
                zip(
                    (
                        "total",
                        "approved",
                        "pending",
                        "denied",
                        "checked",
                        "deferred",
                        "mt_schema",
                    ),
                    [*(x or 0 for x in counts), 0, 0, 1],
                ),
            )
            for idx in SECONDARY:
                c.execute("DROP INDEX IF EXISTS " + idx)
    c.executescript(TRIGGERS)
    c.execute("CREATE UNIQUE INDEX IF NOT EXISTS mt_identity ON contacts(entity_key)")
    if repair or not meta(c).get("deferred"):
        rebuild(c)
