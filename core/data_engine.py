"""One local catalog. Cache keys partition query, adapter, endpoint and credential."""

from __future__ import annotations
from contextlib import closing
from dataclasses import fields
import os, re, threading, hashlib, json, time, sqlite3
from datetime import datetime, timezone
from .ports import (
    SEC,
    FACTS,
    ACS,
    BLS,
    GOV,
    BEA,
    BIZ,
    FRED,
    GEO,
    WP,
    WEB,
    PLUGIN,
    PAID,
    SOURCES,
    LEGACY,
    Transport,
    api_key,
    PortError,
    public_link,
)
from .public_data_sources import PublicDataClient
from .third_party_provider import (
    ProviderConfig,
    WhitepagesPro,
    ThirdPartyProvider,
    map_fields,
)
from .contact_store import connect
from .query_cache import normalize_text


def digest(data):
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, ensure_ascii=False, default=str).encode()
    ).hexdigest()


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def initialize(c, config):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS public_data_sources(id INTEGER PRIMARY KEY,source_key TEXT UNIQUE,display_name TEXT,category TEXT,
    endpoint TEXT,enabled INTEGER,last_checked TEXT DEFAULT '',last_status TEXT DEFAULT '',last_error TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS mt_sources(source TEXT PRIMARY KEY,records INTEGER DEFAULT 0,synced TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS mt_records(id INTEGER PRIMARY KEY,source_name TEXT NOT NULL,source_url TEXT,entity_key TEXT,
        raw_payload TEXT,updated_at TEXT,ttl_days REAL,confidence TEXT,label TEXT,search TEXT,UNIQUE(source_name,entity_key));
    CREATE INDEX IF NOT EXISTS mt_source_record ON mt_records(source_name,id);
    CREATE INDEX IF NOT EXISTS mt_source_label ON mt_records(source_name,search COLLATE NOCASE,id);
    CREATE TRIGGER IF NOT EXISTS mt_records_add AFTER INSERT ON mt_records BEGIN
      UPDATE mt_sources SET records=records+1 WHERE source=NEW.source_name; END;
    CREATE TRIGGER IF NOT EXISTS mt_records_remove AFTER DELETE ON mt_records BEGIN
      UPDATE mt_sources SET records=records-1 WHERE source=OLD.source_name; END;
    CREATE TABLE IF NOT EXISTS mt_hits(request TEXT PRIMARY KEY,source TEXT,ts REAL,amount INTEGER);
    CREATE TABLE IF NOT EXISTS mt_members(request TEXT,record INTEGER,PRIMARY KEY(request,record)) WITHOUT ROWID;
    CREATE TABLE IF NOT EXISTS mt_errors(id INTEGER PRIMARY KEY,source TEXT,ts TEXT,error TEXT);
    CREATE INDEX IF NOT EXISTS mt_error_key ON mt_errors(source,id);
    CREATE TABLE IF NOT EXISTS mt_geo(zip TEXT,city TEXT,state TEXT,area TEXT,record INTEGER,PRIMARY KEY(zip,city,state,area)) WITHOUT ROWID;
    CREATE INDEX IF NOT EXISTS mt_npa ON mt_geo(area,zip);
    CREATE INDEX IF NOT EXISTS mt_city ON mt_geo(city,state,zip);
    CREATE TABLE IF NOT EXISTS mt_quota(k TEXT PRIMARY KEY,n INTEGER);
    """)
    for k, (name, url, _) in SOURCES.items():
        opt = config["public_data"]["sources"][k]
        r = c.execute(
            "SELECT endpoint,enabled FROM public_data_sources WHERE source_key=?", (k,)
        ).fetchone()
        if r and r[0] and r[0] not in (url, LEGACY.get(k)) and opt["base_url"] == url:
            opt["base_url"] = r[0]
        c.execute("INSERT OR IGNORE INTO mt_sources(source) VALUES(?)", (k,))
        c.execute(
            "INSERT OR IGNORE INTO public_data_sources(source_key,display_name,category,endpoint,enabled) VALUES(?,?,?,?,?)",
            (
                k,
                name,
                "手动授权" if k in PAID else "公开资料",
                url,
                int(opt["enabled"]),
            ),
        )
        c.execute(
            "UPDATE public_data_sources SET enabled=? WHERE source_key=?",
            (int(opt["enabled"]), k),
        )
    c.commit()


def put(c, k, identity, label, url, raw, ttl, status="来源记录", ts=None):
    entity = digest([k, identity])
    data = json.dumps(raw, ensure_ascii=False, separators=(",", ":"), default=str)
    c.execute(
        """INSERT INTO mt_records(source_name,source_url,entity_key,raw_payload,updated_at,ttl_days,confidence,label,search)
    VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(source_name,entity_key) DO UPDATE SET source_url=excluded.source_url,
    raw_payload=excluded.raw_payload,updated_at=excluded.updated_at,ttl_days=excluded.ttl_days,confidence=excluded.confidence,
    label=excluded.label,search=excluded.search""",
        (
            k,
            public_link(url),
            entity,
            data,
            ts or stamp(),
            ttl,
            status,
            str(label)[:500],
            normalize_text(label)[:500],
        ),
    )
    return c.execute(
        "SELECT id FROM mt_records WHERE source_name=? AND entity_key=?", (k, entity)
    ).fetchone()[0]


def entries(k, q, d):
    if k in (SEC, FACTS):
        cik = str(q["cik"]).zfill(10)
        if not isinstance(d, dict) or not (d.get("name") or d.get("entityName")):
            raise PortError("缺少 SEC 公司名称")
        yield (
            cik,
            d.get("name") or d.get("entityName"),
            f"https://www.sec.gov/edgar/browse/?CIK={cik}",
            d,
        )
    elif k == ACS:
        head, *rows = d["rows"]
        for row in rows:
            item = dict(zip(head, row))
            item["year"] = q["year"]
            yield (
                [q["year"], item["state"]],
                str(item["NAME"]) + " " + str(q["year"]),
                "https://data.census.gov/",
                item,
            )
    elif k == GOV:
        for item in d.get("result", d)["results"]:
            slug = item.get("slug") or item.get("name") or ""
            yield (
                item.get("id") or slug or item["title"],
                item["title"],
                "https://catalog.data.gov/dataset/" + slug,
                item,
            )
    elif k == BLS:
        for s in d["Results"]["series"]:
            sid = s["seriesID"]
            for item in s["data"]:
                yield (
                    [sid, item["year"], item["period"]],
                    f"{sid} {item['year']} {item['period']}",
                    "https://data.bls.gov/timeseries/" + sid,
                    dict(item, seriesID=sid),
                )
    elif k == BEA and "series_id" in d:
        for identity, label, url, item in entries(FRED, q, d):
            yield (
                identity,
                "BEA · " + label,
                url,
                dict(item, via="FRED", publisher="BEA"),
            )
    elif k == BEA:
        for item in d["BEAAPI"]["Results"]["Data"]:
            yield (
                [
                    q.get("dataset", "Regional"),
                    q["table_name"],
                    q["line_code"],
                    item["GeoFips"],
                    item["TimePeriod"],
                ],
                f"{item['GeoName']} {item['TimePeriod']}",
                "https://apps.bea.gov/itable/",
                dict(item, table=q["table_name"], line=q["line_code"]),
            )
    elif k == FRED:
        sid = d["series_id"]
        for item in d["observations"]:
            date = item.get("observation_date") or item.get("DATE") or item.get("date")
            if not date:
                raise PortError("FRED 缺少日期")
            yield (
                [sid, date],
                sid + " " + date,
                "https://fred.stlouisfed.org/series/" + sid,
                dict(item, series=sid),
            )
    elif k == BIZ:
        for item in d:
            yield (
                ["NY", item["dos_id"]],
                item["current_entity_name"],
                "https://data.ny.gov/d/n9v6-gdp6",
                item,
            )
    elif k == GEO:
        import zipcodes

        code = str(q["zipcode"]).strip()
        if code != "*" and not re.fullmatch(r"\d{5}", code):
            raise PortError("请填写五位邮编或 *")
        for item in zipcodes.list_all() if code == "*" else zipcodes.matching(code):
            if not item["active"]:
                continue
            z = item["zip_code"]
            yield (
                z,
                f"{z} {item['city']} {item['state']}",
                "https://www.unitedstateszipcodes.org/" + z + "/",
                {
                    key: item[key]
                    for key in (
                        "zip_code",
                        "city",
                        "acceptable_cities",
                        "state",
                        "county",
                        "area_codes",
                    )
                },
            )
    else:
        raise PortError("未知公开来源")


def redact(value, key):
    if isinstance(value, dict):
        return {
            k: redact(v, key)
            for k, v in value.items()
            if not re.search(
                r"api.?key|authorization|password|token|secret|user.?id|registrationkey|cookie",
                k,
                re.I,
            )
        }
    if isinstance(value, list):
        return [redact(v, key) for v in value]
    return value.replace(key, "[redacted]") if key and isinstance(value, str) else value


def paid_entries(k, query, data, scope, key):
    items = data
    if isinstance(data, dict):
        for name in (
            "results",
            "data",
            "people",
            "persons",
            "phones",
            "properties",
            "records",
            "result",
        ):
            if isinstance(data.get(name), (list, dict)):
                items = data[name]
                break
    if isinstance(items, dict):
        items = [items]
    if not isinstance(items, list):
        raise PortError("增强接口响应结构不符")
    for index, row in enumerate(items):
        if not isinstance(row, dict):
            raise PortError("预期对象数组")
        item = redact(row, key)
        mapped = map_fields(item)
        label = (
            mapped["name"]
            or mapped["phone"]
            or mapped["address"]
            or mapped["reference"]
            or "查询结果"
        )
        yield (
            [scope, mapped["reference"] or digest(item)],
            label,
            mapped["source_url"] or "",
            {"fields": mapped, "original": item, "kind": query.get("kind", "plugin")},
        )


def geo_lookup(c, zipcode="", city="", state="", area=""):
    sql = "SELECT zip,city,state,area FROM mt_geo WHERE 1"
    args = []
    for col, value in [
        ("zip", zipcode.split("-")[0].strip().zfill(5) if zipcode.strip() else ""),
        ("city", normalize_text(city)),
        ("state", state.upper().strip()),
        ("area", area.strip()),
    ]:
        if value:
            sql += f" AND {col}=?"
            args.append(value)
    return c.execute(sql + " LIMIT 200", args).fetchall()


class PublicDataEngine:
    """Called only by bounded workers. Identical pending requests share a cache entry."""

    def __init__(self, path, config, stop=None):
        self.path = path
        self.config = config
        self.stop = stop or threading.Event()
        self.locks = {k: threading.Lock() for k in SOURCES}

    def sync(self, k, query=None, *, explicit=False, test=False):
        opt = self.config["public_data"]["sources"][k]
        with self.locks[k], closing(connect(self.path, 16)) as c:
            try:
                if opt["enabled"] is not True:
                    raise PortError("该来源未启用")
                if k in PAID and (not explicit or test):
                    raise PortError("增强服务仅支持显式授权查询")
                if k == WEB:
                    raise PortError("请在网页查看页确认提取后写入")
                queries = query if isinstance(query, list) else [query or {}]
                if not queries or len(queries) > int(opt["max_queries"]):
                    raise PortError("本批查询数超出范围")
                calls = hits = count = 0
                seen = set()
                last = ""
                key = api_key(self.config, k)
                if k == GOV and test and not key and opt["base_url"] == SOURCES[GOV][1]:
                    key = "DEMO_KEY"

                def reserve():
                    nonlocal calls
                    if calls >= int(opt["max_queries"]):
                        raise PortError("本批请求预算耗尽，含重试")
                    calls += 1
                    if k == BLS:
                        token = "bls:" + stamp()[:10] + digest(key)
                        with c:
                            c.execute(
                                "INSERT OR IGNORE INTO mt_quota VALUES(?,0)", (token,)
                            )
                            if not c.execute(
                                "UPDATE mt_quota SET n=n+1 WHERE k=? AND n<?",
                                (token, 500 if key else 25),
                            ).rowcount:
                                raise PortError("已达 BLS 当日额度")

                transport = Transport(opt, self.stop, reserve)
                for args in queries:
                    if not isinstance(args, dict):
                        raise PortError("参数需要 JSON 对象")
                    if self.stop.is_set():
                        raise PortError("已停止")
                    q = {**SOURCES[k][2], **args} if k not in PAID else args.copy()
                    endpoint = opt["base_url"]
                    if k == WP:
                        path, params = WhitepagesPro.prepare(q)
                        normalized = (
                            path,
                            {
                                n: " ".join(v.casefold().split())
                                for n, v in params.items()
                            },
                        )
                    elif k == PLUGIN:
                        path = q["path"]
                        params = q.get("params", {})
                        normalized = (path, params)
                    else:
                        if k in (SEC, FACTS):
                            q["cik"] = str(q["cik"]).zfill(10)
                        if k == FRED:
                            q["series_id"] = q["series_id"].strip().upper()
                        if k == GEO:
                            q["zipcode"] = (
                                str(q["zipcode"]).strip().zfill(5)
                                if str(q["zipcode"]) != "*"
                                else "*"
                            )
                        if k in (GOV, BIZ):
                            q["q"] = " ".join(q["q"].split())
                        normalized = q
                    request = digest([k, endpoint, key, normalized])
                    last = request
                    if request in seen:
                        continue
                    seen.add(request)
                    ttl = max(0, min(3650, float(opt["ttl_days"])))
                    hit = c.execute(
                        "SELECT amount FROM mt_hits WHERE request=? AND ts>?",
                        (request, time.time() - ttl * 86400),
                    ).fetchone()
                    if hit and not test:
                        count += hit[0]
                        hits += 1
                        continue
                    if k in PAID:
                        if not key:
                            raise PortError("未配置 API Key")
                        cfg = ProviderConfig(
                            name=k,
                            **{
                                a.name: opt[a.name]
                                for a in fields(ProviderConfig)
                                if a.name in opt and a.name not in ("name", "api_key")
                            },
                            api_key=key,
                        )
                        adapter = (WhitepagesPro if k == WP else ThirdPartyProvider)(
                            cfg, transport
                        )
                        data = adapter.get_json(path, params)
                        rows = paid_entries(k, q, data, request, key)
                        endpoint = endpoint.rstrip("/") + path
                    elif k == BEA and not key and endpoint == SOURCES[BEA][1]:
                        if q != SOURCES[BEA][2] and not q.get("fred_reference"):
                            raise PortError("自定义 BEA 表需要 API Key")
                        if not self.config["public_data"]["sources"][FRED]["enabled"]:
                            raise PortError("免 Key 参考需启用 FRED")
                        sid = q.get("fred_reference", "CAPCPI")
                        if sid not in ("CAPCPI", "CAOTOT"):
                            raise PortError("仅支持 CAPCPI 和 CAOTOT 参考序列")
                        data = (
                            PublicDataClient("JuCaiMAX-MT/1.0", transport=transport)
                            .fred_public_series(sid)
                            .data
                        )
                        rows = entries(k, q, data)
                    elif k == GEO:
                        rows = entries(k, q, None)
                    else:
                        user = os.getenv("PUBLIC_DATA_USER_AGENT") or self.config[
                            "public_data"
                        ].get("user_agent", "")
                        if k in (SEC, FACTS) and (
                            "@" not in user or "example." in user
                        ):
                            raise PortError("请先填写 SEC 联系邮箱")
                        client = PublicDataClient(
                            user if k in (SEC, FACTS) else "JuCaiMAX-MT/1.0",
                            transport=transport,
                            endpoint=endpoint,
                            key=key,
                        )
                        if k == GOV:
                            q = dict(query=q["q"], rows=q["rows"])
                        methods = {
                            SEC: client.sec_company_submissions,
                            FACTS: client.sec_company_facts,
                            ACS: client.census_acs,
                            GOV: client.data_gov_search,
                            BLS: client.bls_public_statistics,
                            BEA: client.bea_regional_statistics,
                            FRED: client.fred_public_series,
                            BIZ: client.business_registry,
                        }
                        if any(n in q for n in ("api_key", "registration_key")):
                            raise PortError("密钥请使用专用配置栏")
                        data = methods[k](**q).data
                        rows = entries(k, q, data)
                    ts = stamp()
                    with c:
                        c.execute("DELETE FROM mt_members WHERE request=?", (request,))
                        amount = 0
                        for ident, label, url, raw in rows:
                            if self.stop.is_set():
                                raise PortError("任务已停止")
                            rec = put(
                                c,
                                k,
                                ident,
                                label,
                                url or endpoint,
                                raw,
                                ttl,
                                "待复核"
                                if k in PAID
                                else "地理参考"
                                if k == GEO
                                else "公开来源",
                                ts,
                            )
                            if k == GEO:
                                c.execute("DELETE FROM mt_geo WHERE zip=?", (ident,))
                                c.executemany(
                                    "INSERT OR IGNORE INTO mt_geo VALUES(?,?,?,?,?)",
                                    (
                                        (
                                            ident,
                                            normalize_text(city),
                                            raw["state"],
                                            str(area),
                                            rec,
                                        )
                                        for city in [
                                            raw["city"],
                                            *raw["acceptable_cities"],
                                        ]
                                        for area in (raw["area_codes"] or [""])
                                    ),
                                )
                            amount += c.execute(
                                "INSERT OR IGNORE INTO mt_members VALUES(?,?)",
                                (request, rec),
                            ).rowcount
                        c.execute(
                            "INSERT OR REPLACE INTO mt_hits VALUES(?,?,?,?)",
                            (request, k, time.time(), amount),
                        )
                        c.execute(
                            "UPDATE mt_sources SET synced=? WHERE source=?", (ts, k)
                        )
                    count += amount
                with c:
                    c.execute(
                        "UPDATE public_data_sources SET last_checked=?,last_status=?,last_error='' WHERE source_key=?",
                        (stamp(), "缓存" if not calls and hits else "成功", k),
                    )
                return dict(
                    source=k,
                    records=count,
                    calls=calls,
                    hits=hits,
                    request=last if len(seen) == 1 else "",
                )
            except Exception as exc:
                msg = (
                    str(exc)
                    if isinstance(exc, PortError)
                    else f"{type(exc).__name__}，检查参数、凭证或返回格式"
                )
                with c:
                    c.execute(
                        "INSERT INTO mt_errors(source,ts,error) VALUES(?,?,?)",
                        (k, stamp(), msg),
                    )
                    c.execute(
                        "UPDATE public_data_sources SET last_checked=?,last_status='失败',last_error=? WHERE source_key=?",
                        (stamp(), msg, k),
                    )
                raise PortError(msg) from None


def catalog_page(c, k, prefix="", cursor=0, request=""):
    sql = "SELECT r.id,r.label,r.source_url,r.updated_at,r.confidence,r.ttl_days FROM mt_records r "
    if prefix:
        sql += "INDEXED BY mt_source_label "
    if request:
        sql += "JOIN mt_members m ON m.record=r.id AND m.request=? "
    sql += "WHERE r.source_name=? AND r.id>? "
    args = ([request] if request else []) + [k, cursor]
    if prefix:
        sql += "AND r.search LIKE ? ESCAPE '\\' "
        args.append(normalize_text(prefix).replace("_", "\\_") + "%")
    return c.execute(sql + "ORDER BY r.id LIMIT 200", args).fetchall()
