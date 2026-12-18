# -*- coding: utf-8 -*-
"""聚财MAX-MT 双库与安全识别基础模块。"""
import re, sqlite3
from pathlib import Path
from datetime import datetime

DATA_DIR = Path.home() / "JuCaiV2"
DATA_DIR.mkdir(parents=True, exist_ok=True)

SCHEMAS = {
"company": """
CREATE TABLE IF NOT EXISTS companies(
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, country TEXT DEFAULT '',
 region TEXT DEFAULT '', city TEXT DEFAULT '', industry TEXT DEFAULT '',
 website TEXT DEFAULT '', public_phone TEXT DEFAULT '', public_email TEXT DEFAULT '',
 office_address TEXT DEFAULT '', assets_value TEXT DEFAULT '', assets_currency TEXT DEFAULT '',
 report_year TEXT DEFAULT '', source_url TEXT DEFAULT '', collected_at TEXT NOT NULL,
 review_status TEXT DEFAULT '待审核');
CREATE TABLE IF NOT EXISTS company_sources(
 id INTEGER PRIMARY KEY, company_id INTEGER, source_url TEXT, collected_at TEXT,
 FOREIGN KEY(company_id) REFERENCES companies(id));""",
"person": """
CREATE TABLE IF NOT EXISTS people(
 id INTEGER PRIMARY KEY, full_name TEXT NOT NULL, country TEXT DEFAULT '',
 region TEXT DEFAULT '', city TEXT DEFAULT '', occupation TEXT DEFAULT '',
 employer_company_id INTEGER, phone TEXT DEFAULT '', email TEXT DEFAULT '',
 gender TEXT DEFAULT '', gender_evidence TEXT DEFAULT '', consent_basis TEXT DEFAULT '',
 source_url TEXT DEFAULT '', collected_at TEXT NOT NULL, review_status TEXT DEFAULT '待审核');
CREATE TABLE IF NOT EXISTS person_sources(
 id INTEGER PRIMARY KEY, person_id INTEGER, source_url TEXT, collected_at TEXT,
 FOREIGN KEY(person_id) REFERENCES people(id));"""
}
class DualDatabase:
    def __init__(self):
        self.company = sqlite3.connect(DATA_DIR/"company.db")
        self.person = sqlite3.connect(DATA_DIR/"person.db")
        self.company.row_factory = sqlite3.Row
        self.person.row_factory = sqlite3.Row
        self.company.execute("PRAGMA foreign_keys=ON")
        self.person.execute("PRAGMA foreign_keys=ON")
        self.company.executescript(SCHEMAS["company"])
        self.person.executescript(SCHEMAS["person"])
        self.company.commit(); self.person.commit()
    def close(self):
        self.company.close(); self.person.close()

PHONE = re.compile(r'(?<!\w)(?:\+\d{1,3}[\s.-]?)?(?:\(?\d{2,4}\)?[\s.-]?)?\d{3,4}[\s.-]?\d{4}(?!\w)')
EMAIL = re.compile(r'(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b')
# 只识别明确字段，不通过姓名、照片或外貌推断性别。
GENDER_LABEL = re.compile(r'(?im)^\s*(?:性别|gender|sex)\s*[:：]\s*(男|女|其他|male|female|other)\s*$')
NAME_LABEL = re.compile(r'(?im)^\s*(?:姓名|name|full name)\s*[:：]\s*([^\r\n]{1,80})')
ASSET_LABEL = re.compile(r'(?im)^\s*(?:总资产|资产总额|total assets)\s*[:：]\s*([^\r\n]{1,100})')
def extract_fields(text):
    """从用户有权处理的页面可见文本中提取候选字段；输出均需审核。"""
    text = text or ""
    names = NAME_LABEL.findall(text)
    genders = GENDER_LABEL.findall(text)
    assets = ASSET_LABEL.findall(text)
    return {
      "candidate_phones": sorted(set(PHONE.findall(text))),
      "candidate_emails": sorted(set(EMAIL.findall(text))),
      "explicit_names": [x.strip() for x in names],
      "explicit_genders": genders,
      "public_enterprise_asset_mentions": [x.strip() for x in assets],
      "requires_human_review": True
    }
