"""Bounded source readers. Byte checkpoints always follow a complete record."""

from __future__ import annotations
import csv, json, re, math, hashlib, unicodedata
from pathlib import Path
from .name_field_normalizer import parse_name

MAX_FILE_BYTES = MAX_RECORDS = None
MAX_LINE = 2 * 1024 * 1024
DEFAULT_BATCH_SIZE = 5000


class ImportLimitError(ValueError):
    pass


class ImportCancelled(RuntimeError):
    pass


ALIASES = {
    "name": "姓名|姓名/显示名称|显示名称|联系人|full name|full_name|fn|english name|英文姓名",
    "first": "first name|first_name|given_name",
    "last": "last name|last_name|family_name",
    "source": "来源|来源网站|数据来源|source_name",
    "source_url": "来源网址|source url",
    "country": "国家|国家/地区|地区",
    "state": "州|省|州/省/地区|province",
    "city": "城市",
    "zipcode": "zip|postal code|postal_code|邮编",
    "phone": "电话号码|手机号|电话|tel|phone_number|number|phone number|mobile|号码",
    "occupation": "职业|职位|工作|job",
    "industry": "行业",
    "keywords": "keyword|关键词|标签",
    "age": "年龄",
    "gender": "sex|性别",
    "asset_value": "资产价值|申报资产值|总资产|net_worth|净值",
    "property_value": "房产价值|房产估值|申报房产值",
    "email": "邮箱|电子邮件|电子邮箱|e-mail",
    "website": "url|网址|网站",
    "consent": "authorized|authorization|authorization_status|consent_status|授权|授权状态|授权确认|已授权|同意",
    "notes": "note|备注|说明",
    "record_id": "id|编号|标识|external_id",
    "股票": "stock|stocks|stock_value|股票资产|股票价值",
    "现金": "cash|cash_value|cash_assets|现金资产|现金价值",
}
KEYS = {alias: k for k, names in ALIASES.items() for alias in [k, *names.split("|")]}
POS = {
    "1",
    "true",
    "yes",
    "y",
    "是",
    "已授权",
    "已确认",
    "同意",
    "consented",
    "confirmed",
    "authorized",
}
NEG = {
    "0",
    "false",
    "no",
    "n",
    "否",
    "未授权",
    "不同意",
    "明确拒绝",
    "not consented",
    "denied",
    "unauthorized",
    "rejected",
    "refused",
}
FIELDS = "name source country state city occupation industry keywords age gender asset_value property_value email website consent consent_status notes created_at custom_assets entity_key phone zipcode source_name source_url raw_payload name_status".split()
INSERT = (
    "INSERT INTO contacts("
    + ",".join(FIELDS)
    + ") VALUES("
    + ",".join("?" * len(FIELDS))
    + ") ON CONFLICT(entity_key) DO NOTHING"
)
REASONS = {
    "skipped_no_name": "无姓名或标识",
    "skipped_no_identifier": "缺标识",
    "skipped_unauthorized": "明确未授权",
    "skipped_incomplete": "格式不完整",
}


def clean(x):
    return "" if x is None else str(x).strip()


def number(x):
    if not x:
        return None
    try:
        n = float(x.replace(",", "").lstrip("$€£¥"))
        return n if math.isfinite(n) else None
    except ValueError:
        return None


def phone_key(x):
    digits = re.sub(r"\D", "", str(x))
    if not digits:
        return ""
    if len(digits) == 10 and not str(x).startswith("+"):
        digits = "1" + digits
    return "+" + digits


def normalize(raw, source, stamp):
    if not isinstance(raw, dict) or not raw:
        return None, "skipped_incomplete"
    r = {}
    custom = {}
    consent = set()
    for label, v in raw.items():
        label = str(label).strip()
        k = KEYS.get(label.casefold())
        val = clean(v)
        if not val:
            continue
        if k == "consent":
            consent.add(val.casefold())
        if k:
            r[k] = val
        if k in ("股票", "现金") or not k:
            match = re.fullmatch(
                r"(?:assets?|property|properties|资产|房产)\s*[:：]\s*(.+)", label, re.I
            )
            if k or match:
                field = k or match[1].strip()
                n = number(val)
                if n is not None:
                    custom[KEYS.get(field.casefold(), field)] = n
            elif label == "custom_assets" and isinstance(v, dict):
                custom.update(
                    {k: n for k, x in v.items() if (n := number(clean(x))) is not None}
                )
    if consent & NEG:
        return None, "skipped_unauthorized"
    confirmed = int(bool(consent & POS))
    name = r.get("name") or " ".join(x for x in (r.get("first"), r.get("last")) if x)
    parsed = parse_name(name)
    phone = phone_key(r.get("phone", ""))
    email = r.get("email", "").casefold()
    ident = r.get("record_id", "")
    if not parsed.normalized and not (phone or ident or email):
        return None, "skipped_no_identifier" if name else "skipped_no_name"
    if phone and not (7 <= len(phone) - 1 <= 15):
        return None, "skipped_incomplete"
    age = number(r.get("age"))
    if age is None and r.get("age", "").casefold() not in (
        "",
        "unknown",
        "n/a",
        "null",
        "未知",
        "-",
    ):
        return None, "skipped_incomplete"
    if age is not None and (not age.is_integer() or age < 0 or age > 1000):
        return None, "skipped_incomplete"
    gender = r.get("gender", "")
    gender = {
        "m": "男",
        "male": "男",
        "man": "男",
        "f": "女",
        "female": "女",
        "woman": "女",
        "other": "其他",
        "nonbinary": "其他",
    }.get(gender.casefold(), gender)
    src = r.get("source", source)
    # Keep distinct IDs and consent revisions. Do not merge on a name alone.
    payload = json.dumps(raw, ensure_ascii=False, default=str, separators=(",", ":"))
    normalized_name = unicodedata.normalize("NFKC", parsed.normalized).casefold()
    identity = (
        (normalized_name, phone, email, ident, confirmed, parsed.suffix)
        if phone or email or ident
        else (payload,)
    )
    digest = hashlib.sha256(repr(identity).encode()).digest()
    return (
        name or ident or phone or email,
        src,
        r.get("country", ""),
        r.get("state", "").upper(),
        r.get("city", ""),
        r.get("occupation", ""),
        r.get("industry", ""),
        r.get("keywords", ""),
        age,
        gender,
        number(r.get("asset_value")),
        number(r.get("property_value")),
        email,
        r.get("website", ""),
        confirmed,
        "confirmed" if confirmed else "unknown",
        r.get("notes", ""),
        stamp,
        json.dumps(custom, ensure_ascii=False),
        digest,
        phone,
        r.get("zipcode", ""),
        src,
        r.get("source_url", r.get("website", "")),
        payload,
        parsed.status,
    ), None


class Lines:
    """csv.reader pulls physical lines, including quoted newlines, without read-ahead."""

    def __init__(self, fp, encoding):
        self.fp, self.encoding = fp, encoding
        self.size = 0

    def __iter__(self):
        return self

    def __next__(self):
        data = self.fp.readline(MAX_LINE + 1)
        if not data:
            raise StopIteration
        self.size += len(data)
        if self.size > MAX_LINE:
            while data and not data.endswith(b"\n"):
                data = self.fp.readline(MAX_LINE + 1)
            raise ImportLimitError("单行过长")
        return data.decode(self.encoding)


def read_delimited(path, pos, mapping=None):
    csv.field_size_limit(MAX_LINE)
    with path.open("rb") as fp:
        sample = fp.read(65536)
        fp.seek(0)
        try:
            import codecs

            text = codecs.getincrementaldecoder("utf-8-sig")().decode(sample)
            enc = "utf-8-sig"
        except UnicodeError:
            enc = "gb18030"
            text = sample.decode(enc, errors="replace")
        first = text.split("\n", 1)[0]
        delim = "\t" if path.suffix.lower() == ".tsv" else max(",\t;|", key=first.count)
        lines = Lines(fp, enc)
        reader = csv.reader(lines, delimiter=delim, strict=True)
        try:
            head = next(reader, None)
        except (UnicodeError, csv.Error, ImportLimitError) as exc:
            raise ValueError("表头损坏或超过单条长度限制") from exc
        if head is None:
            return
        if mapping:
            if len(set(mapping.values())) != len(mapping) or max(
                map(int, mapping), default=0
            ) > len(head):
                raise ValueError("列映射重复或超过实际列数")
            names = [
                mapping.get(str(i + 1), f"column_{i + 1}") for i in range(len(head))
            ]
            fp.seek(0)
        elif any(s.strip().lower() in KEYS for s in head):
            names = [s.strip() or f"column_{i + 1}" for i, s in enumerate(head)]
            if len(set(names)) != len(names):
                raise ValueError("存在重复列名")
        else:
            names = [
                "phone"
                if i == 0 and re.fullmatch(r"[\d()+ .-]{7,}", s)
                else "name"
                if i == 0
                else f"column_{i + 1}"
                for i, s in enumerate(head)
            ]
            fp.seek(0)
        if pos:
            fp.seek(pos)
        while True:
            lines.size = 0
            try:
                cells = next(reader)
            except StopIteration:
                return
            except (UnicodeError, csv.Error, ImportLimitError):
                yield fp.tell(), None
                reader = csv.reader(lines, delimiter=delim, strict=True)
                continue
            yield (
                fp.tell(),
                dict(zip(names, cells))
                if len(cells) == len(names) and any(cells)
                else None,
            )


def objects(path):
    ext = path.suffix.lower()
    if ext == ".json":
        import ijson

        with path.open("rb") as f:
            start = 3 if f.read(3) == b"\xef\xbb\xbf" else 0
            f.seek(start)
            prefix = None
            for key, ev, val in ijson.parse(f):
                if ev == "start_array" and key in (
                    "",
                    "contacts",
                    "records",
                    "data",
                    "items",
                    "rows",
                ):
                    prefix = key + ".item" if key else "item"
                    break
            f.seek(start)
            yield from ijson.items(f, prefix or "", use_float=True)
    elif ext in (".xlsx", ".xlsm", ".xls"):
        if ext == ".xls":
            import xlrd

            book = xlrd.open_workbook(str(path), on_demand=True)
            sheets = (book.sheet_by_index(i) for i in range(book.nsheets))
        else:
            from openpyxl import load_workbook

            book = load_workbook(path, read_only=True, data_only=True)
            sheets = book.worksheets
        try:
            for sh in sheets:
                rows = (
                    (sh.row_values(i) for i in range(sh.nrows))
                    if ext == ".xls"
                    else sh.iter_rows(values_only=True)
                )
                header = [clean(k) for k in next(rows, ())]
                for row in rows:
                    yield dict(zip(header, row))
                if ext == ".xls":
                    book.unload_sheet(sh.name)
        finally:
            if ext == ".xls":
                book.release_resources()
            else:
                book.close()
    elif ext == ".xml":
        from xml.etree.ElementTree import iterparse

        stack = []
        for event, node in iterparse(path, events=("start", "end")):
            if event == "start":
                stack.append(node)
                continue
            if node.tag.split("}")[-1].lower() in (
                "record",
                "person",
                "row",
                "contact",
                "item",
            ):
                yield {x.tag.split("}")[-1]: x.text for x in node}
                if len(stack) > 1:
                    stack[-2].remove(node)
                node.clear()
            stack.pop()
    elif ext == ".vcf":
        record = {}
        with path.open(encoding="utf-8-sig") as f:
            for line in f:
                label, _, value = line.strip().partition(":")
                if line.strip().upper() == "END:VCARD":
                    yield record
                    record = {}
                else:
                    record[label.split(";")[0]] = value
    else:
        raise ValueError("文件类型无法识别")


def records(path, pos, n, mapping=None, check=lambda: None):
    if path.suffix.lower() in (".csv", ".tsv", ".txt"):
        yield from read_delimited(path, pos, mapping)
    elif path.suffix.lower() in (".jsonl", ".ndjson"):
        with path.open("rb") as f:
            f.seek(pos)
            lines = Lines(f, "utf-8-sig")
            while True:
                lines.size = 0
                try:
                    item = json.loads(next(lines))
                except StopIteration:
                    return
                except (ValueError, UnicodeError):
                    item = None
                yield f.tell(), item
    else:
        for i, row in enumerate(objects(path)):
            if i % 256 == 0:
                check()
            if i >= n:
                yield 0, row


# Lazy compatibility exports avoid a second importer and a circular import.
def __getattr__(name):
    if name in ("StreamImporter", "ImportStats"):
        from .scale_engine import ScaleImportEngine, ScaleStats

        return ScaleImportEngine if name == "StreamImporter" else ScaleStats
    raise AttributeError(name)
