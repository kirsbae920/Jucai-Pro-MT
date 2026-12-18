# -*- coding: utf-8 -*-
"""Normalized, TTL-aware cache for public organizational/aggregate queries."""
from __future__ import annotations
import hashlib, json, re, sqlite3, unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path


def normalize_text(value: str) -> str:
    value=unicodedata.normalize('NFKC',str(value or '')).casefold().strip()
    return re.sub(r'[^\w]+',' ',value,flags=re.UNICODE).strip()

def normalize_phone(value: str) -> str:
    raw=str(value or '').strip(); digits=re.sub(r'\D','',raw)
    return ('+' if raw.startswith('+') else '')+digits

def normalize_state(value: str) -> str:
    return str(value or '').strip().upper()[:2]

def stable_query_key(kind: str, **fields) -> str:
    normalized={k:(normalize_phone(v) if 'phone' in k else normalize_state(v) if k in {'state','state_code'} else normalize_text(v)) for k,v in sorted(fields.items())}
    raw=json.dumps({'kind':kind,'fields':normalized},sort_keys=True,ensure_ascii=False,separators=(',',':'))
    return hashlib.sha256(raw.encode()).hexdigest()

class QueryCache:
    def __init__(self, db_path: str|Path):
        self.path=Path(db_path); self.path.parent.mkdir(parents=True,exist_ok=True)
        with sqlite3.connect(self.path) as c:
            c.execute('PRAGMA journal_mode=WAL')
            c.execute('''CREATE TABLE IF NOT EXISTS public_query_cache(
                cache_key TEXT PRIMARY KEY, query_type TEXT NOT NULL, payload TEXT NOT NULL,
                source TEXT NOT NULL, fetched_at TEXT NOT NULL, expires_at TEXT NOT NULL)''')
            c.execute('CREATE INDEX IF NOT EXISTS idx_public_cache_expiry ON public_query_cache(expires_at)')
    def get(self,key: str):
        now=datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(self.path) as c:
            row=c.execute('SELECT payload,source,fetched_at FROM public_query_cache WHERE cache_key=? AND expires_at>?',(key,now)).fetchone()
        if not row:return None
        return {'data':json.loads(row[0]),'source':row[1],'updated_at':row[2],'cache_hit':True}
    def put(self,key: str,query_type: str,payload: dict,source: str,ttl_hours: int=24):
        now=datetime.now(timezone.utc); expires=now+timedelta(hours=max(1,min(int(ttl_hours),24*365)))
        with sqlite3.connect(self.path) as c:
            c.execute('INSERT OR REPLACE INTO public_query_cache VALUES(?,?,?,?,?,?)',(key,query_type,json.dumps(payload,ensure_ascii=False,default=str),source,now.isoformat(),expires.isoformat()))
    def purge_expired(self):
        with sqlite3.connect(self.path) as c:return c.execute('DELETE FROM public_query_cache WHERE expires_at<=?',(datetime.now(timezone.utc).isoformat(),)).rowcount
