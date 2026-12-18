"""Manual, authorized requests only. No paid service is part of public synchronization."""

from dataclasses import dataclass, asdict
from urllib.parse import urlsplit
import re, json
from .ports import Transport, PortError, safe_url
from .stream_importer import phone_key
from .query_cache import normalize_text


@dataclass
class ProviderConfig:
    name: str
    base_url: str
    api_key: str = ""
    enabled: bool = False
    timeout_seconds: int = 15
    requests_per_minute: int = 30
    max_queries: int = 10
    cache_ttl_hours: float = 24
    retries: int = 0


class ThirdPartyProvider:
    def __init__(self, config, transport=None):
        self.config = config
        self.count = 0
        self.transport = transport or Transport(asdict(config))

    def get_json(self, path, params=None):
        cfg = self.config
        if cfg.enabled is not True or not cfg.api_key:
            raise PortError("请显式开启服务并配置密钥")
        if not re.fullmatch(r"/[a-zA-Z0-9_./-]+", path) or ".." in path or "//" in path:
            raise PortError("插件路径不合法")
        if self.count >= cfg.max_queries:
            raise PortError("达到本批上限")
        self.count += 1
        url = safe_url(cfg.base_url.rstrip("/") + path)
        data = self.transport.request(
            "GET",
            url,
            params=params or {},
            headers={"X-Api-Key": cfg.api_key, "Accept": "application/json"},
        )
        return json.loads(data)


class WhitepagesPro(ThirdPartyProvider):
    PATHS = {"person": "/v2/person", "phone": "/v2/phone", "property": "/v2/property"}

    @classmethod
    def prepare(cls, query):
        kind = query.get("kind")
        if kind not in cls.PATHS:
            raise PortError("请选择 person、phone 或 property")
        fields = dict(query.get("params", {})) or {
            k: v for k, v in query.items() if k != "kind"
        }
        fields = {
            k: " ".join(str(v).split())
            for k, v in fields.items()
            if v is not None and str(v).strip()
        }
        if "phone" in fields:
            fields["phone"] = phone_key(fields["phone"])
            if not 8 <= len(fields["phone"]) <= 16:
                raise PortError("电话号码格式不正确")
        if "state" in fields:
            fields["state"] = fields["state"].upper()
        if "zipcode" in fields:
            fields["zipcode"] = fields["zipcode"].zfill(5)
        if not fields:
            raise PortError("缺少查询参数")
        return cls.PATHS[kind], fields

    def lookup(self, query):
        return self.get_json(*self.prepare(query))

    def person(self, **fields):
        return self.lookup(dict(kind="person", params=fields))

    def phone(self, phone, **fields):
        return self.lookup(dict(kind="phone", phone=phone, **fields))

    def property(self, **fields):
        return self.lookup(dict(kind="property", params=fields))


def map_fields(item):
    explicit = {}
    for key, aliases in {
        "name": ["name", "full_name", "display_name", "business_name"],
        "phone": ["phone", "phone_number", "number"],
        "address": ["address", "street_address", "location"],
        "city": ["city"],
        "state": ["state", "state_code"],
        "zipcode": ["zipcode", "postal_code", "zip"],
        "reference": ["id", "entity_id", "property_id"],
        "property_type": ["property_type"],
        "source_url": ["source_url", "url"],
    }.items():
        explicit[key] = next(
            (item[a] for a in aliases if item.get(a) not in (None, "")), None
        )
    if explicit["phone"] is not None and isinstance(explicit["phone"], str):
        explicit["phone"] = phone_key(explicit["phone"])
    return explicit
