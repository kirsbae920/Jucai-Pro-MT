# -*- coding: utf-8 -*-
"""聚财MAX-MT cloud task API.

Only fetches a single user-specified URL per task. No crawling, login bypass,
CAPTCHA bypass, private-network access, or collection of personal profile lists.
Configure JUCAI_API_TOKEN before starting the service.
"""
from __future__ import annotations
import os, re, json, sqlite3, socket, ipaddress, threading, uuid
from datetime import datetime, timezone
from urllib.parse import urlparse
from urllib.request import Request, urlopen, HTTPRedirectHandler, build_opener
from urllib.error import URLError, HTTPError
from html.parser import HTMLParser
from pathlib import Path
from secrets import compare_digest
from fastapi import FastAPI, HTTPException, Header, BackgroundTasks
from pydantic import BaseModel, HttpUrl, Field

APP_DIR = Path(os.environ.get("JUCAI_CLOUD_DATA", str(Path.home() / ".jucai_cloud")))
APP_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = APP_DIR / "tasks.sqlite3"
API_TOKEN = os.environ.get("JUCAI_API_TOKEN", "").strip()
MAX_BYTES = int(os.environ.get("JUCAI_MAX_BYTES", "2000000"))
TIMEOUT = int(os.environ.get("JUCAI_FETCH_TIMEOUT", "15"))
ALLOWED_HOSTS = [x.strip().lower() for x in os.environ.get("JUCAI_ALLOWED_HOSTS", "").split(",") if x.strip()]
LOCK = threading.Lock()

app = FastAPI(title="聚财MAX-MT Cloud Collection API", version="3.1.0")

def now():
    return datetime.now(timezone.utc).isoformat()

def db():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE IF NOT EXISTS tasks(
        task_id TEXT PRIMARY KEY, name TEXT NOT NULL, source_url TEXT NOT NULL,
        source_type TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL,
        finished_at TEXT, result_json TEXT, error TEXT)""")
    conn.commit()
    return conn

def require_auth(authorization: str | None):
    if not API_TOKEN:
        raise HTTPException(503, "云端尚未配置 JUCAI_API_TOKEN。")
    supplied = (authorization or "")
    if not supplied.startswith("Bearer ") or not compare_digest(supplied[7:].strip(), API_TOKEN):
        raise HTTPException(401, "API 密钥无效。")

def validate_target(url: str):
    parsed = urlparse(url)
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        raise ValueError("仅允许 http 或 https 网页地址。")
    host = parsed.hostname.encode("idna").decode("ascii").lower()
    blocked_people_search = {"fastpeoplesearch.com", "whitepages.com", "truepeoplesearch.com"}
    if any(host == domain or host.endswith("." + domain) for domain in blocked_people_search):
        raise ValueError("人员搜索网站仅可人工访问；云端自动采集已禁用。请使用本人确认或明确授权的数据集及官方 API。")
    if parsed.username or parsed.password:
        raise ValueError("网址不能包含用户名或密码。")
    if host in ("localhost",) or host.endswith(".localhost") or host.endswith(".local"):
        raise ValueError("不允许访问本机或本地域名。")
    try:
        addresses = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
    except socket.gaierror:
        raise ValueError("域名解析失败。")
    for item in addresses:
        ip = ipaddress.ip_address(item[4][0])
        if not ip.is_global:
            raise ValueError("出于安全原因，不允许访问内网、回环或保留 IP 地址。")
    if ALLOWED_HOSTS and not any(host == h or host.endswith("." + h) for h in ALLOWED_HOSTS):
        raise ValueError("该域名不在 JUCAI_ALLOWED_HOSTS 允许列表中。")
    return parsed

class VisibleTextParser(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "canvas"}
    def __init__(self):
        super().__init__()
        self.skip = 0
        self.parts = []
        self.title = []
        self.in_title = False
    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in self.SKIP: self.skip += 1
        if tag == "title": self.in_title = True
        if tag in {"p","div","br","li","tr","h1","h2","h3","section"}: self.parts.append("\n")
    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in self.SKIP and self.skip: self.skip -= 1
        if tag == "title": self.in_title = False
        if tag in {"p","div","br","li","tr","h1","h2","h3","section"}: self.parts.append("\n")
    def handle_data(self, data):
        if self.skip: return
        clean = re.sub(r"\s+", " ", data).strip()
        if clean:
            self.parts.append(clean)
            if self.in_title: self.title.append(clean)
    def text(self):
        return re.sub(r"\n{3,}", "\n\n", "\n".join(self.parts)).strip()

class SafeRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_target(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)

def fetch_one(url: str):
    validate_target(url)
    req = Request(url, headers={"User-Agent": "JuCai-MAX-AuthorizedCollector", "Accept": "text/html,application/json,text/plain;q=0.9,*/*;q=0.5"})
    opener = build_opener(SafeRedirectHandler())
    with opener.open(req, timeout=TIMEOUT) as response:
        final_url = response.geturl()
        validate_target(final_url)
        content_type = response.headers.get("Content-Type", "").split(";")[0].lower()
        if not any(x in content_type for x in ("text/html","application/json","text/plain","text/csv","application/xml","text/xml")):
            raise ValueError(f"不支持的内容类型：{content_type or 'unknown'}")
        chunks, total = [], 0
        while True:
            chunk = response.read(min(65536, MAX_BYTES + 1 - total))
            if not chunk: break
            total += len(chunk)
            if total > MAX_BYTES: raise ValueError(f"网页超过大小限制 {MAX_BYTES} bytes。")
            chunks.append(chunk)
        raw = b"".join(chunks)
        charset = response.headers.get_content_charset() or "utf-8"
    decoded = raw.decode(charset, errors="replace")
    title = ""
    if "html" in content_type:
        parser = VisibleTextParser()
        parser.feed(decoded)
        title = " ".join(parser.title)
        visible = parser.text()
    elif "json" in content_type or "xml" in content_type:
        try: visible = json.dumps(json.loads(decoded), ensure_ascii=False, indent=2)
        except Exception: visible = decoded
    else:
        visible = decoded
    return {
        "source_url": final_url, "content_type": content_type,
        "title": title, "text": visible[:500000],
        "bytes_read": len(raw), "collected_at": now()
    }

def process_task(task_id: str):
    conn = db()
    try:
        row = conn.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
        if not row: return
        try:
            result = fetch_one(row["source_url"])
            conn.execute("UPDATE tasks SET status='completed',finished_at=?,result_json=?,error=NULL WHERE task_id=?",
                         (now(), json.dumps(result, ensure_ascii=False), task_id))
        except Exception as exc:
            conn.execute("UPDATE tasks SET status='failed',finished_at=?,error=? WHERE task_id=?",
                         (now(), str(exc)[:1000], task_id))
        conn.commit()
    finally:
        conn.close()

class TaskIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    source_url: HttpUrl
    source_type: str = "authorized_site"
    authorization_confirmed: bool = False

@app.get("/health")
def health():
    return {"status":"ok","service":"聚财MAX-MT","version":"3.1.0","time":now()}

@app.get("/auth/check")
def auth_check(authorization: str | None = Header(default=None)):
    require_auth(authorization)
    return {"authenticated": True}

@app.post("/tasks")
def create_task(task: TaskIn, background_tasks: BackgroundTasks,
                authorization: str | None = Header(default=None)):
    require_auth(authorization)
    if not task.authorization_confirmed:
        raise HTTPException(400, "请先确认拥有访问和处理该来源数据的适当权限。")
    if task.source_type not in {"authorized_site","official_api","owned_data"}:
        raise HTTPException(400, "不支持的数据来源类型。")
    try:
        validate_target(str(task.source_url))
    except Exception as exc:
        raise HTTPException(400, str(exc))
    task_id = str(uuid.uuid4())
    conn = db()
    try:
        conn.execute("INSERT INTO tasks(task_id,name,source_url,source_type,status,created_at) VALUES(?,?,?,?,?,?)",
                     (task_id, task.name, str(task.source_url), task.source_type, "queued", now()))
        conn.commit()
    finally:
        conn.close()
    background_tasks.add_task(process_task, task_id)
    return {"task_id":task_id,"status":"queued"}

@app.get("/tasks")
def list_tasks(authorization: str | None = Header(default=None)):
    require_auth(authorization)
    conn = db()
    try:
        rows = conn.execute("SELECT task_id,name,source_url,source_type,status,created_at,finished_at,error FROM tasks ORDER BY created_at DESC LIMIT 100").fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()

@app.get("/tasks/{task_id}")
def get_task(task_id: str, authorization: str | None = Header(default=None)):
    require_auth(authorization)
    conn = db()
    try:
        row = conn.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
        if not row: raise HTTPException(404, "任务不存在。")
        result = dict(row)
        result["result"] = json.loads(result.pop("result_json")) if result.get("result_json") else None
        return result
    finally:
        conn.close()


class ScreeningCriteria(BaseModel):
    gender: str = ""
    age_min: int | None = None
    age_max: int | None = None
    country: str = ""
    state: str = ""
    city: str = ""
    asset_min: float | None = None
    asset_max: float | None = None
    property_min: float | None = None
    property_max: float | None = None

class ScreeningIn(BaseModel):
    source_url: HttpUrl
    criteria: ScreeningCriteria
    authorization_confirmed: bool = False

def _truthy_consent(value):
    return value is True or str(value).strip().lower() in {"1","true","yes","consented","已授权"}

def _num(value):
    try:
        if value is None or str(value).strip() == "": return None
        return float(str(value).replace(",","").replace("$","").strip())
    except (TypeError, ValueError):
        return None

def _matches_record(row, c):
    if not _truthy_consent(row.get("consent")): return False
    gender = str(row.get("gender") or "").strip()
    if c.gender == "未提供":
        if gender: return False
    elif c.gender and c.gender != gender:
        return False
    age = _num(row.get("age"))
    if c.age_min is not None and (age is None or age < c.age_min): return False
    if c.age_max is not None and (age is None or age > c.age_max): return False
    for key in ("country","state","city"):
        wanted = getattr(c,key)
        if wanted and wanted.casefold() not in str(row.get(key) or "").casefold(): return False
    for key, minimum, maximum in (
        ("asset_value",c.asset_min,c.asset_max),
        ("property_value",c.property_min,c.property_max)
    ):
        if minimum is not None or maximum is not None:
            value = _num(row.get(key))
            if value is None: return False
            if minimum is not None and value < minimum: return False
            if maximum is not None and value > maximum: return False
    return True

@app.post("/screening")
def screen_authorized_dataset(request: ScreeningIn,
                              authorization: str | None = Header(default=None)):
    require_auth(authorization)
    if not request.authorization_confirmed:
        raise HTTPException(400, "请确认拥有访问和处理该数据集的适当权限。")
    try:
        fetched = fetch_one(str(request.source_url))
        ctype = fetched.get("content_type","")
        text_data = fetched.get("text","")
        if "json" in ctype:
            payload = json.loads(text_data)
            if isinstance(payload, list): records = payload
            elif isinstance(payload, dict) and isinstance(payload.get("records"), list): records = payload["records"]
            elif isinstance(payload, dict) and isinstance(payload.get("data"), list): records = payload["data"]
            else: raise ValueError("JSON 必须是记录数组，或包含 records/data 数组。")
        elif "csv" in ctype or "text/plain" in ctype:
            import csv, io
            records = list(csv.DictReader(io.StringIO(text_data)))
        else:
            raise ValueError("联网筛选只接受结构化 JSON 或 CSV 数据集，不筛选普通网页个人资料。")
        if len(records) > 50000: raise ValueError("单次筛选最多处理 50,000 条记录。")
        clean = [r for r in records if isinstance(r, dict)]
        matches = []
        for row in clean:
            if _matches_record(row, request.criteria):
                matches.append({
                    "id": str(row.get("id") or ""),
                    "name": str(row.get("name") or row.get("display_name") or ""),
                    "country": str(row.get("country") or ""),
                    "state": str(row.get("state") or ""),
                    "city": str(row.get("city") or ""),
                    "age": row.get("age"), "gender": str(row.get("gender") or ""),
                    "asset_value": row.get("asset_value"), "property_value": row.get("property_value")
                })
        return {"source_url": fetched.get("source_url"), "records_checked": len(clean),
                "consented_records": sum(1 for r in clean if _truthy_consent(r.get("consent"))),
                "matches": matches[:5000], "truncated": len(matches) > 5000}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(400, f"联网筛选失败：{str(exc)[:500]}")
