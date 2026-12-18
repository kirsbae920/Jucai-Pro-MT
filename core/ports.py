"""Source configuration. Preserve unknown local settings and never load keys from examples."""

import os, json, re, threading, time, requests
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone

SEC = "sec_company_submissions"
FACTS = "sec_company_facts"
ACS = "census_acs"
GOV = "data_gov_catalog"
BLS = "bls_public_statistics"
BEA = "bea_regional_statistics"
FRED = "fred_public_series"
GEO = "public_geo_reference"
BIZ = "business_registry"
WEB = "confirmed_web"
WP = "whitepages"
PLUGIN = "third_party"
PAID = (WP, PLUGIN)
# Display, endpoint, sample parameters. A public source being available never schedules a request.
SOURCES = {
    SEC: ("SEC · 企业申报", "https://data.sec.gov/submissions/", {"cik": "320193"}),
    FACTS: (
        "SEC · 财务事实",
        "https://data.sec.gov/api/xbrl/companyfacts/",
        {"cik": "320193"},
    ),
    ACS: (
        "Census ACS · 人口与住房",
        "https://api.census.gov/data/{year}/acs/acs5",
        {"year": 2024, "state": "*"},
    ),
    GOV: (
        "Data.gov · 目录",
        "https://api.gsa.gov/technology/datagov/v4/search",
        {"q": "business registration", "rows": 20},
    ),
    BLS: (
        "BLS · 就业与工资",
        "https://api.bls.gov/publicAPI/v2/timeseries/data/",
        {
            "series_ids": ["LNS14000000", "CES0500000003"],
            "start_year": 2023,
            "end_year": 2025,
        },
    ),
    BEA: (
        "BEA · 地区收入",
        "https://apps.bea.gov/api/data/",
        {
            "table_name": "SAINC1",
            "line_code": "3",
            "year": "LAST5",
            "geo_fips": "STATE",
        },
    ),
    FRED: (
        "FRED · 宏观经济",
        "https://fred.stlouisfed.org/graph/fredgraph.csv",
        {"series_id": "GDP"},
    ),
    GEO: (
        "美国邮编 · 城市 · 州 · 区号",
        "https://www.unitedstateszipcodes.org/",
        {"zipcode": "*"},
    ),
    BIZ: (
        "企业注册 · 纽约州",
        "https://data.ny.gov/resource/n9v6-gdp6.json",
        {"q": "INTERNATIONAL BUSINESS MACHINES CORPORATION", "rows": 50},
    ),
    WEB: ("已确认网页", "", {}),
    WP: (
        "Whitepages Pro",
        "https://api.whitepages.com",
        {"kind": "phone", "phone": ""},
    ),
    PLUGIN: ("第三方插件", "", {"path": "/search", "params": {}}),
}
ALIASES = {
    SEC: "sec_edgar",
    FACTS: "sec_edgar",
    ACS: "census",
    GOV: "data_gov",
    BLS: "bls",
    BEA: "bea",
    FRED: "fred",
    GEO: "geo_reference",
    WP: "whitepages_pro",
}
LEGACY = {
    ACS: "https://api.census.gov/data/2023/acs/acs5",
    GOV: "https://catalog.data.gov/api/3/action/package_search",
    FRED: "https://api.stlouisfed.org/fred/series/observations",
    GEO: "https://www.census.gov/geographies/reference-files/time-series/geo/relationship-files.html",
}


def json_read(p):
    if not p.exists():
        return {}
    data = json.loads(p.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("配置必须为 JSON 对象")
    return data


def atomic_json(p, d):
    tmp = p.with_suffix(".json.tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, p)


def merge(a, b):
    for k, v in b.items():
        if isinstance(v, dict) and isinstance(a.get(k), dict):
            merge(a[k], v)
        else:
            a[k] = v
    return a


def load_config(root, install=None):
    d = {}
    if install and Path(install) != Path(root):
        merge(d, json_read(Path(install) / "config.json"))
    merge(d, json_read(root / "config.json"))
    pub = d.setdefault("public_data", {})
    opts = pub.setdefault("sources", {})
    keys = d.get("api_keys", {})
    settings = json_read(root / "app_settings.json")
    bit = d.setdefault("bitbrowser", {})
    for profile in ("local_api", "bit_browser", "bitbrowser_api"):
        if isinstance(d.get(profile), dict):
            for k, v in d[profile].items():
                bit.setdefault(k, v)
    if bit.get("url"):
        bit.setdefault("base_url", bit["url"])
    port = bit.get("port", d.get("bitbrowser_port", d.get("local_api_port", 54345)))
    bit.setdefault(
        "base_url",
        settings.get("local_api_base_url")
        or d.get("local_api_base_url")
        or d.get("bitbrowser_url")
        or f"http://127.0.0.1:{port}",
    )
    bit.setdefault(
        "timeout_seconds", bit.get("timeout", d.get("local_api_timeout", 10))
    )
    bit.setdefault(
        "api_key",
        bit.get("key")
        or keys.get("bitbrowser")
        or d.get("bitbrowser_api_key")
        or d.get("local_api_key", ""),
    )
    bit.setdefault("enabled", True)
    for key, (_, base, _) in SOURCES.items():
        alias = ALIASES.get(key, key)
        src = {}
        for part in (
            d.get("providers", {}).get(alias),
            d.get("providers", {}).get(key),
            d.get(alias),
            d.get(key),
            opts.get(alias),
            opts.get(key),
        ):
            if isinstance(part, dict):
                merge(src, part.copy())
            elif isinstance(part, bool):
                src["enabled"] = part
        src.setdefault("enabled", key not in PAID)
        src.setdefault(
            "base_url",
            src.get("url") or src.get("endpoint") or d.get(alias + "_base_url") or base,
        )
        src.setdefault(
            "api_key",
            src.get("key")
            or keys.get(key)
            or keys.get(alias)
            or d.get(key + "_api_key")
            or d.get(alias + "_api_key")
            or "",
        )
        src.setdefault(
            "timeout_seconds",
            src.get(
                "timeout",
                pub.get(
                    "timeout_seconds",
                    d.get("timeout_seconds", 65 if key == ACS else 20),
                ),
            ),
        )
        src.setdefault("requests_per_minute", pub.get("requests_per_minute", 30))
        src.setdefault("retries", 0 if key in PAID else 2)
        src.setdefault("max_queries", 10 if key in PAID else 100)
        src.setdefault(
            "ttl_days",
            float(src.get("cache_ttl_hours", pub.get("cache_ttl_hours", 24))) / 24,
        )
        for n in ("timeout_seconds", "requests_per_minute", "max_queries", "retries"):
            src[n] = int(src[n])
        src["ttl_days"] = float(src["ttl_days"])
        opts[key] = src
    return d


def api_key(config, key):
    alias = ALIASES.get(key, key)
    return (
        os.getenv(key.upper() + "_API_KEY")
        or os.getenv(alias.upper() + "_API_KEY")
        or config["public_data"]["sources"][key].get("api_key", "")
    ).strip()


class PortError(RuntimeError):
    pass


def safe_url(url, local=False):
    u = urlsplit(str(url))
    if (
        u.username
        or u.password
        or not u.hostname
        or "\\" in str(url)
        or any(ord(ch) < 32 for ch in str(url))
    ):
        raise PortError("网址不合法")
    if local:
        if u.scheme not in ("http", "https") or u.hostname not in (
            "127.0.0.1",
            "localhost",
            "::1",
        ):
            raise PortError("仅允许本机 API")
    elif u.scheme != "https" or u.hostname in ("127.0.0.1", "localhost", "::1"):
        raise PortError("外部接口须为 HTTPS")
    if u.query or u.fragment:
        raise PortError("请将参数与接口地址分开配置")
    return urlunsplit(u)


def public_link(url):
    u = urlsplit(str(url))
    if (
        not u.hostname
        or u.scheme not in ("http", "https")
        or u.username
        or u.password
        or "\\" in str(url)
    ):
        return ""
    from urllib.parse import parse_qsl, urlencode

    params = [
        (k, v)
        for k, v in parse_qsl(u.query)
        if not re.search(
            "key|token|auth|passwd|password|secret|session|user.?id|signature|credential",
            k,
            re.I,
        )
    ]
    return urlunsplit((u.scheme, u.netloc, u.path, urlencode(params), ""))


class Transport:
    """A shared rate gate for each host, including retry attempts across simultaneous jobs."""

    lock = threading.Lock()
    dates = {}
    gates = {}

    def __init__(self, opts, stop=None, reserve=None):
        self.opts = opts
        self.stop = stop or threading.Event()
        self.reserve = reserve

    def request(self, method, url, *, params=None, payload=None, headers=None):
        host = urlsplit(safe_url(url)).hostname
        o = self.opts
        gap = max(
            60 / max(1, float(o["requests_per_minute"])),
            0.25 if host.endswith("sec.gov") else 0.1,
        )
        n = max(0, min(int(o["retries"]), 5))
        timeout = max(1, min(120, float(o["timeout_seconds"])))
        with self.lock:
            gate = self.gates.setdefault(host, threading.Lock())
        with gate:
            for i in range(n + 1):
                wait = self.dates.get(host, 0) - time.monotonic()
                if wait > 120:
                    raise PortError("服务端要求稍后重试，主机仍在冷却")
                if self.stop.wait(max(0, wait)):
                    raise PortError("任务已停止")
                if self.reserve:
                    self.reserve()
                self.dates[host] = time.monotonic() + gap
                delay = 2**i
                try:
                    with requests.request(
                        method,
                        url,
                        params=params,
                        json=payload,
                        headers=headers,
                        timeout=(min(8, timeout), timeout),
                        allow_redirects=False,
                        stream=True,
                    ) as r:
                        code = r.status_code
                        if 200 <= code < 300:
                            b = bytearray()
                            start = time.monotonic()
                            for chunk in r.iter_content(65536):
                                if self.stop.is_set():
                                    raise PortError("任务已停止")
                                if time.monotonic() - start > timeout * 3:
                                    raise PortError("响应读取超时")
                                b.extend(chunk)
                                if len(b) > 64 * 1024 * 1024:
                                    raise PortError("响应超过 64 MiB，请缩小范围")
                            return bytes(b)
                        if code not in (408, 429, 500, 502, 503, 504):
                            raise PortError(f"HTTP {code}，请核对接口和权限")
                        retry = r.headers.get("Retry-After", "")
                        if retry:
                            try:
                                delay = max(delay, float(retry))
                            except ValueError:
                                try:
                                    delay = max(
                                        delay,
                                        parsedate_to_datetime(retry).timestamp()
                                        - time.time(),
                                    )
                                except (TypeError, ValueError):
                                    pass
                        error = f"HTTP {code}"
                except requests.RequestException as exc:
                    error = type(exc).__name__
                self.dates[host] = max(self.dates[host], time.monotonic() + delay)
                if i == n:
                    raise PortError("连接失败 " + error)
