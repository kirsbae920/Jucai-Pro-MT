"""Official organization/aggregate adapters and legacy repository interface."""

from __future__ import annotations
import io, csv, json, re
from typing import Any
from dataclasses import dataclass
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
    LEGACY,
    SOURCES,
    PortError,
    Transport,
)

PublicDataError = PortError
DEFAULT_TIMEOUT = (5, 20)
PUBLIC_SOURCE_CATALOG = {
    k: dict(
        name=v[0],
        url=v[1],
        category="公开目录与汇总资料",
        scope=v[0],
        requires_key=k in (ACS, BEA),
    )
    for k, v in SOURCES.items()
    if k not in ("whitepages", "third_party", "confirmed_web")
}


@dataclass(frozen=True)
class SourceResult:
    source_key: str
    fetched_at: str
    data: Any


class PublicDataClient:
    def __init__(
        self, user_agent, timeout=DEFAULT_TIMEOUT, transport=None, endpoint=None, key=""
    ):
        if not user_agent.strip() or ".invalid" in user_agent:
            raise ValueError("请配置有效联系信息")
        self.headers = {"User-Agent": user_agent, "Accept": "application/json"}
        self.transport = transport or Transport(
            {"timeout_seconds": timeout[-1], "retries": 2, "requests_per_minute": 30}
        )
        self.endpoint = endpoint
        self.key = key

    def _url(self, k):
        return self.endpoint or SOURCES[k][1]

    def _get_json(self, url, params=None, headers=None):
        return json.loads(
            self.transport.request(
                "GET", url, params=params, headers={**self.headers, **(headers or {})}
            )
        )

    def _post_json(self, url, payload):
        return json.loads(
            self.transport.request("POST", url, payload=payload, headers=self.headers)
        )

    def _sec(self, k, cik):
        if not re.fullmatch(r"\d{1,10}", str(cik)):
            raise PortError("CIK 必须为 1 至 10 位数字")
        url = self._url(k).rstrip("/") + "/CIK" + str(cik).zfill(10) + ".json"
        return SourceResult(k, _now(), self._get_json(url))

    def sec_company_submissions(self, cik):
        return self._sec(SEC, cik)

    def sec_company_facts(self, cik):
        return self._sec(FACTS, cik)

    def census_acs(self, year=2024, state="*"):

        if not 2009 <= int(year) <= datetime.now().year or not re.fullmatch(
            r"\*|\d{1,2}", str(state)
        ):
            raise PortError("请填写年份和州 FIPS 代码")
        if not self.key and self._url(ACS) == SOURCES[ACS][1]:
            if int(year) < 2021:
                raise PortError("早期 ACS 查询请配置 API Key")
            # Official table-based summary files. Traverse the lines rather than
            # constructing a nationwide in-memory array of block group records.
            states = {}
            for table in ("B01003", "B25001", "B19013"):
                url = f"https://www2.census.gov/programs-surveys/acs/summary_file/{int(year)}/table-based-SF/data/5YRData/acsdt5y{int(year)}-{table.lower()}.dat"
                raw = self.transport.request("GET", url)
                for line in io.BytesIO(raw):
                    if not line.startswith(b"0400000US"):
                        continue
                    region, val, *_ = line.decode().split("|")
                    code = region[-2:]
                    if state != "*" and code != str(state).zfill(2):
                        continue
                    states.setdefault(code, {})[table] = val
            if not states:
                raise PortError("未找到 ACS 州汇总，请检查年份或配置 Census Key")
            rows = [["NAME", "B01003_001E", "B25001_001E", "B19013_001E", "state"]]
            for code, v in sorted(states.items()):
                rows.append(
                    [
                        "FIPS " + code,
                        v.get("B01003"),
                        v.get("B25001"),
                        v.get("B19013"),
                        code,
                    ]
                )
            return SourceResult(ACS, _now(), {"rows": rows})
        if not self.key:
            raise PortError("自定义 Census 地址需要 Key")
        params = {
            "get": "NAME,B01003_001E,B25001_001E,B19013_001E,B23025_003E",
            "for": "state:" + ("*" if state == "*" else str(state).zfill(2)),
            "key": self.key,
        }
        rows = self._get_json(self._url(ACS).replace("{year}", str(year)), params)
        if not isinstance(rows, list) or not rows or "state" not in rows[0]:
            raise PortError("Census 返回格式不符")
        return SourceResult(ACS, _now(), {"rows": rows})

    def data_gov_search(self, query, rows=20):
        n = min(100, max(1, int(rows)))
        url = self._url(GOV)
        if not self.key and url == SOURCES[GOV][1]:
            url = LEGACY[GOV]
        if "package_search" in url:
            try:
                data = self._get_json(url, {"q": query, "rows": n})
            except PortError as exc:
                if "404" in str(exc):
                    raise PortError(
                        "旧目录已不可用，请为 Data.gov v4 配置免费 Key"
                    ) from None
                raise
        else:
            if not self.key:
                raise PortError("新版 Data.gov 目录需要免费密钥")
            data = self._get_json(
                url, {"q": query, "per_page": n}, {"X-Api-Key": self.key}
            )
        if "results" not in data.get("result", data):
            raise PortError("目录响应异常，请检查 Data.gov 密钥")
        return SourceResult(GOV, _now(), data)

    def bls_public_statistics(
        self, series_ids, start_year, end_year, registration_key=""
    ):
        key = registration_key or self.key
        if (
            not isinstance(series_ids, list)
            or not 1 <= len(series_ids) <= (50 if key else 25)
            or not 0 <= int(end_year) - int(start_year) < (20 if key else 10)
        ):
            raise PortError("BLS 序列或年份超限")
        body = {
            "seriesid": series_ids,
            "startyear": str(start_year),
            "endyear": str(end_year),
        }
        if key:
            body["registrationkey"] = key
        url = self._url(BLS)
        if not key and url == SOURCES[BLS][1]:
            url = url.replace("/v2/", "/v1/")
        data = self._post_json(url, body)
        if data.get("status") != "REQUEST_SUCCEEDED":
            raise PortError("BLS 请求未成功，请检查序列、年份或配额")
        return SourceResult(BLS, _now(), data)

    def fred_public_series(self, series_id, observation_start="", observation_end=""):
        sid = str(series_id).strip().upper()
        if not re.fullmatch(r"[A-Z0-9_.]+", sid):
            raise PortError("FRED 系列无效")
        url = self._url(FRED)
        if (self.key and url == SOURCES[FRED][1]) or "observations" in url:
            if not self.key:
                raise PortError("FRED JSON 需要密钥")
            args = dict(series_id=sid, api_key=self.key, file_type="json")
            if observation_start:
                args["observation_start"] = observation_start
            if observation_end:
                args["observation_end"] = observation_end
            rows = self._get_json(
                LEGACY[FRED] if url == SOURCES[FRED][1] else url, args
            )["observations"]
        else:
            args = {"id": sid}
            if observation_start:
                args["cosd"] = observation_start
            if observation_end:
                args["coed"] = observation_end
            data = self.transport.request(
                "GET", url, params=args, headers={**self.headers, "Accept": "text/csv"}
            )
            reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig")))
            if sid not in (reader.fieldnames or []):
                raise PortError("FRED 未返回预期序列")
            rows = list(reader)
        return SourceResult(FRED, _now(), {"series_id": sid, "observations": rows})

    def bea_regional_statistics(
        self,
        api_key="",
        dataset="Regional",
        table_name="SAINC1",
        year="LAST5",
        geo_fips="STATE",
        line_code="3",
    ):
        key = api_key or self.key
        if not key:
            raise PortError("请配置 BEA API Key")
        data = self._get_json(
            self._url(BEA),
            dict(
                UserID=key,
                method="GetData",
                datasetname=dataset,
                TableName=table_name,
                LineCode=str(line_code),
                Year=year,
                GeoFIPS=geo_fips,
                ResultFormat="JSON",
            ),
        )
        if "Data" not in data.get("BEAAPI", {}).get("Results", {}):
            raise PortError("BEA 参数或密钥无效")
        return SourceResult(BEA, _now(), data)

    def business_registry(self, q, rows=50, exact=True):
        if not str(q).strip():
            raise PortError("请输入企业名称")
        params = {
            "$select": "dos_id,current_entity_name,county,jurisdiction,entity_type,initial_dos_filing_date",
            "current_entity_name" if exact else "$q": q.upper(),
            "$limit": min(1000, max(1, int(rows))),
        }
        h = {"X-App-Token": self.key} if self.key else {}
        items = self._get_json(self._url(BIZ), params, h)
        if not isinstance(items, list):
            raise PortError("企业目录返回异常")
        return SourceResult(BIZ, _now(), items)

    def close(self):
        pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class PublicDataRepository:
    """Persist connector payloads in the existing JuCai SQLite database."""

    def __init__(self, sqlite_connection):
        self.conn = sqlite_connection

    def save(self, result: SourceResult, cache_key: str, ttl_hours: int = 24) -> None:
        from datetime import timedelta

        now = datetime.now(timezone.utc)
        expires = now + timedelta(hours=max(1, min(int(ttl_hours), 24 * 365)))
        payload = json.dumps(result.data, ensure_ascii=False, separators=(",", ":"))
        self.conn.execute(
            """INSERT INTO public_data_cache(source_key,cache_key,payload_json,fetched_at,expires_at)
               VALUES(?,?,?,?,?)
               ON CONFLICT(source_key,cache_key) DO UPDATE SET
                 payload_json=excluded.payload_json,
                 fetched_at=excluded.fetched_at,
                 expires_at=excluded.expires_at""",
            (
                result.source_key,
                str(cache_key),
                payload,
                result.fetched_at,
                expires.isoformat(timespec="seconds"),
            ),
        )
        self.conn.execute(
            """UPDATE public_data_sources SET last_checked=?,last_status='成功',last_error=''
               WHERE source_key=?""",
            (result.fetched_at, result.source_key),
        )
        self.conn.commit()

    def record_failure(self, source_key: str, message: str) -> None:
        stamp = _now()
        self.conn.execute(
            """UPDATE public_data_sources SET last_checked=?,last_status='失败',last_error=?
               WHERE source_key=?""",
            (stamp, str(message)[:1000], source_key),
        )
        self.conn.commit()

    def get_cached(self, source_key: str, cache_key: str) -> dict | None:
        row = self.conn.execute(
            """SELECT payload_json,expires_at FROM public_data_cache
               WHERE source_key=? AND cache_key=?""",
            (source_key, str(cache_key)),
        ).fetchone()
        if not row:
            return None
        try:
            if row["expires_at"] and datetime.fromisoformat(
                row["expires_at"]
            ) < datetime.now(timezone.utc):
                return None
            return json.loads(row["payload_json"])
        except (TypeError, ValueError, json.JSONDecodeError, KeyError):
            return None
