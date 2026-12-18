"""Automatic, conservative checks for mixed personal/business imports.

This module never treats a public-record match as proof of a person's identity
or residence. It only compares supplied fields with locally cached public data.
"""
from __future__ import annotations
import json, re, sqlite3, unicodedata
from urllib.parse import quote
from .ports import Transport, PortError
from datetime import datetime, timezone

BUSINESS_KEYS = {"company", "company_name", "business_name", "企业名称", "公司名称", "企业", "公司", "organization", "organisation", "legal_name"}
ADDRESS_KEYS = {"address", "street", "street_address", "营业地址", "注册地址", "地址"}
PHONE_KEYS = {"phone", "phone_number", "telephone", "business_phone", "电话号码", "电话", "手机号"}
ZIP_KEYS = {"zipcode", "zip", "postal_code", "邮编"}
CITY_KEYS = {"city", "城市"}
STATE_KEYS = {"state", "state_code", "州", "省", "州/省/地区"}

def _norm(v):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(v or "")).casefold()).strip()

def classify(raw):
    keys = {str(k).casefold().strip() for k in raw}
    return "business" if keys & BUSINESS_KEYS else "person"

def ensure_schema(c):
    c.execute("""CREATE TABLE IF NOT EXISTS mt_auto_verification(
      contact_id INTEGER PRIMARY KEY, entity_type TEXT NOT NULL,
      status TEXT NOT NULL, checks_json TEXT NOT NULL, checked_at TEXT NOT NULL,
      FOREIGN KEY(contact_id) REFERENCES contacts(id) ON DELETE CASCADE)""")
    c.execute("CREATE INDEX IF NOT EXISTS mt_auto_verification_status ON mt_auto_verification(status,entity_type)")

def _online_census_address(address):
    """Live US Census geocoder lookup. This verifies address geography, not occupancy."""
    transport = Transport({"timeout_seconds": 12, "retries": 1, "requests_per_minute": 20})
    raw = transport.request(
        "GET", "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress",
        params={"address": address, "benchmark": "Public_AR_Current", "format": "json"},
        headers={"Accept": "application/json", "User-Agent": "JuCaiMAX-MT/1.0"},
    )
    data = json.loads(raw)
    matches = data.get("result", {}).get("addressMatches", [])
    if not matches:
        return None
    top = matches[0]
    components = top.get("addressComponents", {})
    return {"matched_address": top.get("matchedAddress", ""),
            "city": components.get("城市", components.get("city", "")),
            "state": components.get("州", components.get("state", "")),
            "zip": components.get("邮政编码", components.get("zip", "")),
            "source_url": "https://geocoding.geo.census.gov/"}


def _online_ny_business(company):
    """Live query to NY State's public Socrata business-entity dataset."""
    transport = Transport({"timeout_seconds": 12, "retries": 1, "requests_per_minute": 20})
    raw = transport.request(
        "GET", "https://data.ny.gov/resource/n9v6-gdp6.json",
        params={"$select": "dos_id,current_entity_name,county,jurisdiction,entity_type,initial_dos_filing_date",
                "$where": "upper(current_entity_name) = '" + company.upper().replace("'", "''") + "'",
                "$limit": 10},
        headers={"Accept": "application/json", "User-Agent": "JuCaiMAX-MT/1.0"},
    )
    rows = json.loads(raw)
    return rows if isinstance(rows, list) else []


def verify_imported(c, entity_keys, online=False):
    """Audit committed contacts; optionally query live official public endpoints."""
    ensure_schema(c)
    for key in set(entity_keys):
        row = c.execute("SELECT id,name,phone,city,state,zipcode,raw_payload FROM contacts WHERE entity_key=?", (key,)).fetchone()
        if not row: continue
        cid, name, phone, city, state, zipcode, payload = row
        try: raw = json.loads(payload or "{}")
        except (TypeError, ValueError): raw = {}
        kind = classify(raw)
        checks = []
        status = "待复核"
        digits = re.sub(r"\D", "", phone or "")
        if phone:
            valid = 7 <= len(digits) <= 15
            checks.append({"field":"phone", "result":"格式通过" if valid else "格式异常", "source":"本地格式校验"})
        if zipcode:
            z = re.match(r"^(\d{5})", str(zipcode).strip())
            if not z:
                checks.append({"field":"zipcode", "result":"格式异常", "source":"本地格式校验"})
            else:
                has_geo = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mt_geo'").fetchone()
                matches = c.execute("SELECT city,state FROM mt_geo WHERE zip=?", (z.group(1),)).fetchall() if has_geo else []
                if matches:
                    city_ok = not city or any(_norm(city) == _norm(x[0]) for x in matches)
                    state_ok = not state or any(str(state).upper() == str(x[1]).upper() for x in matches)
                    result = "地区字段一致" if city_ok and state_ok else "地区字段冲突"
                    checks.append({"field":"city/state/zipcode", "result":result, "source":"已同步邮编地理参考数据"})
                else:
                    checks.append({"field":"zipcode", "result":"无可用参考记录", "source":"本地邮编参考库"})
        address = next((str(v).strip() for k, v in raw.items() if str(k).casefold().strip() in ADDRESS_KEYS and str(v).strip()), "")
        if online and address:
            try:
                live = _online_census_address(address)
                if live:
                    city_ok = not city or not live.get("city") or _norm(city) == _norm(live["city"])
                    state_ok = not state or not live.get("state") or _norm(state) == _norm(live["state"])
                    zip_ok = not zipcode or not live.get("zip") or str(zipcode)[:5] == str(live["zip"])[:5]
                    checks.append({"field": "address", "result": "在线地理信息一致" if city_ok and state_ok and zip_ok else "在线地理信息冲突",
                                   "source": "美国人口普查局 Census Geocoder", "matched_address": live.get("matched_address"), "source_url": live.get("source_url")})
                else:
                    checks.append({"field": "address", "result": "在线数据源未找到匹配", "source": "美国人口普查局 Census Geocoder"})
            except Exception as exc:
                checks.append({"field": "address", "result": "在线查询失败", "source": "美国人口普查局 Census Geocoder", "detail": str(exc)[:240]})
        if kind == "business":
            company = next((v for k,v in raw.items() if str(k).casefold().strip() in BUSINESS_KEYS and str(v).strip()), "")
            if online and company:
                try:
                    live_rows = _online_ny_business(company)
                    checks.append({"field": "company_name", "result": "在线官方登记精确匹配" if live_rows else "在线官方登记未找到精确匹配",
                                   "source": "纽约州企业登记公开数据", "matches": live_rows[:5], "source_url": "https://data.ny.gov/"})
                except Exception as exc:
                    checks.append({"field": "company_name", "result": "在线查询失败", "source": "纽约州企业登记公开数据", "detail": str(exc)[:240]})
            if company and not online:
                # Offline fallback: search previously synchronized official business-registry records.
                has_records = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mt_records'").fetchone()
                found = c.execute("SELECT raw_payload,source_url FROM mt_records WHERE source_name='business_registry' AND search LIKE ? LIMIT 10", ("%" + _norm(company)[:80] + "%",)).fetchall() if has_records else []
                exact = False
                for blob, url in found:
                    try: rec = json.loads(blob or "{}")
                    except (TypeError, ValueError): continue
                    fields = rec.get("fields", {}) if isinstance(rec, dict) else {}
                    names = [fields.get("name"), rec.get("label"), rec.get("current_entity_name")]
                    if any(_norm(n) == _norm(company) for n in names if n): exact = True
                checks.append({"field":"company_name", "result":"官方登记缓存精确匹配" if exact else "未在已同步登记缓存中找到精确匹配", "source":"纽约州企业登记缓存"})
        if checks and all(x["result"] in ("格式通过", "地区字段一致", "官方登记缓存精确匹配", "在线地理信息一致", "在线官方登记精确匹配") for x in checks):
            status = "参考核对通过"
        elif any("冲突" in x["result"] or "异常" in x["result"] for x in checks):
            status = "存在冲突"
        c.execute("""INSERT INTO mt_auto_verification(contact_id,entity_type,status,checks_json,checked_at)
          VALUES(?,?,?,?,?) ON CONFLICT(contact_id) DO UPDATE SET entity_type=excluded.entity_type,
          status=excluded.status,checks_json=excluded.checks_json,checked_at=excluded.checked_at""",
          (cid, kind, status, json.dumps(checks, ensure_ascii=False), datetime.now(timezone.utc).isoformat(timespec="seconds")))
