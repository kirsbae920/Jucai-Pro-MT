"""Bounded disk-backed result index and keyset paging."""

import csv, json, sqlite3, time, os, re
from contextlib import closing
from pathlib import Path
from .contact_store import connect, meta

COLUMNS = "name phone country state city age gender occupation asset_value property_value custom_assets zipcode source_name source notes source_url".split()
TITLES = "姓名/标识 电话 国家 州/省 城市 年龄 性别 职业 总资产 房产 自定义资产 来源网址".split()


def fits(r, q):
    missing = False
    for field in ("gender", "country", "state", "city", "age"):
        v = r[field]
        if field == "age":
            low, high = q.get("age_min"), q.get("age_max")
            if low is None and high is None:
                continue
            if v is None:
                missing = True
                continue
            if (low is not None and v < low) or (high is not None and v > high):
                return 0
        elif q.get(field):
            if field == "gender" and q[field] == "未提供":
                if v:
                    return 0
            elif not v:
                missing = True
            elif field == "gender":
                if v != q[field]:
                    return 0
            elif not v.casefold().startswith(q[field].casefold()):
                return 0
    custom = None
    for spec in q.get("custom_asset_filters", []):
        key = spec["name"].casefold()
        if key in ("房产价值", "房产", "property", "property_value", "房产估值"):
            v = r["property_value"]
        elif key in (
            "资产价值",
            "总资产",
            "资产",
            "asset",
            "asset_value",
            "总资产价值",
            "净值",
        ):
            v = r["asset_value"]
        else:
            if custom is None:
                try:
                    custom = {
                        k.casefold(): v
                        for k, v in json.loads(r["custom_assets"] or "{}").items()
                    }
                except (ValueError, AttributeError):
                    custom = {}
            v = custom.get(
                {"cash": "现金", "stocks": "股票", "stock": "股票"}.get(key, key)
            )
        try:
            v = float(v)
        except (TypeError, ValueError):
            missing = True
            continue
        if (spec.get("min") is not None and v < spec["min"]) or (
            spec.get("max") is not None and v > spec["max"]
        ):
            return 0
    return 2 if missing else 1


def filter_job(path, q, stop, progress):
    task = q.get("task", 0)
    mode = q.get("mode", "极速")
    with closing(connect(path)) as c:
        c.row_factory = sqlite3.Row
        total = (
            c.execute("SELECT approved FROM mt_tasks WHERE id=?", (task,)).fetchone()[0]
            if task
            else meta(c)["approved"]
        )
        n = matched = unsure = cursor = 0
        keep = int(q.get("keep_unknown", False))
        c.executescript(
            "DROP TABLE IF EXISTS mt_next; CREATE TABLE mt_next(id INTEGER PRIMARY KEY,status INTEGER)"
        )
        t = last = time.monotonic()
        geo = (
            mode == "深度"
            and c.execute("SELECT 1 FROM sqlite_master WHERE name='mt_geo'").fetchone()
            and c.execute("SELECT 1 FROM mt_geo LIMIT 1").fetchone()
        )
        if geo:
            from .data_engine import geo_lookup
        try:
            while not stop.is_set():
                cols = "c.id,c.gender,c.country,c.state,c.city,c.age,c.asset_value,c.property_value,c.custom_assets,c.zipcode"
                if task:
                    sql = f"""SELECT {cols} FROM mt_membership m CROSS JOIN contacts c ON c.id=m.record
                        WHERE m.task=? AND m.record>? AND c.consent=1 ORDER BY m.record LIMIT 5000"""
                    batch = c.execute(sql, (task, cursor)).fetchall()
                else:
                    batch = c.execute(
                        f"SELECT {cols} FROM contacts c WHERE consent=1 AND id>? ORDER BY id LIMIT 5000",
                        (cursor,),
                    ).fetchall()
                if not batch:
                    break
                cursor = batch[-1]["id"]
                n += len(batch)
                ids = []
                for row in batch:
                    status = fits(row, q)
                    if (
                        geo
                        and status == 1
                        and row["zipcode"]
                        and (row["city"] or row["state"])
                    ):
                        if not geo_lookup(
                            c, row["zipcode"], row["city"] or "", row["state"] or ""
                        ):
                            status = 2
                    if status == 1:
                        matched += 1
                    if status == 2:
                        unsure += 1
                    ids.append((row["id"], status))
                with c:
                    c.executemany("INSERT INTO mt_next VALUES(?,?)", ids)
                if time.monotonic() - last >= 0.5:
                    last = time.monotonic()
                    progress((n, total, matched, unsure, n / max(0.001, last - t)))
            if stop.is_set():
                raise RuntimeError("筛选已停止，保留上轮结果")
            c.set_progress_handler(lambda: int(stop.is_set()), 50000)
            with c:
                c.execute("BEGIN IMMEDIATE")
                # Only the last successful run of each mode and task needs a disk index.
                prev = c.execute(
                    "SELECT id FROM mt_runs WHERE task=? AND mode=? ORDER BY id DESC LIMIT 1",
                    (task, mode),
                ).fetchone()
                run = c.execute(
                    "INSERT INTO mt_runs(task,mode,checked,matched,pending,keep) VALUES(?,?,?,?,?,?)",
                    (task, mode, n, matched, unsure, keep),
                ).lastrowid
                c.execute(
                    "INSERT INTO mt_matches SELECT ?,id,status FROM mt_next", (run,)
                )
                if prev:
                    c.execute("DELETE FROM mt_matches WHERE run=?", (prev[0],))
                c.execute(
                    "UPDATE contacts_meta SET value=value+? WHERE key='checked'", (n,)
                )
            return n, matched, unsure, matched + (unsure if keep else 0)
        finally:
            c.set_progress_handler(None, 0)
            c.execute("DROP TABLE IF EXISTS mt_next")


def run_info(c, task=0, mode=""):
    args = [task]
    sql = "SELECT id,checked,matched,pending,keep,mode FROM mt_runs WHERE task=?"
    if mode:
        sql += " AND mode=?"
        args.append(mode)
    return c.execute(sql + " ORDER BY id DESC LIMIT 1", args).fetchone()


def result_page(c, anchor=0, reverse=False, limit=200, run=None, status=None):
    if run is None:
        info = run_info(c)
        if not info:
            return []
        run = info[0]
        status = 1 if status is None else status
    order = "DESC" if reverse else "ASC"
    op = "<" if reverse else ">"
    args = [run, anchor]
    sql = (
        "SELECT m.id,m.status,"
        + ",".join("c." + k for k in COLUMNS)
        + f""" FROM mt_matches m CROSS JOIN contacts c
        ON c.id=m.id WHERE m.run=? AND m.id {op} ? AND c.consent=1 """
    )
    if status is not None:
        sql += " AND m.status=?"
        args.append(status)
    return c.execute(sql + f"ORDER BY m.id {order} LIMIT ?", (*args, limit)).fetchall()[
        :: (-1 if reverse else 1)
    ]


LABELS = ("不符合", "符合", "待确认")
SHORT = [
    "结果",
    "号码",
    "姓名",
    "地区",
    "年龄",
    "性别",
    "职业",
    "房产估值 USD",
    "总资产 USD",
]
DETAIL = ["股票 USD", "现金 USD", "其他资产", "邮编", "来源", "来源网址", "备注"]


def readable(row, detail=False):
    d = dict(zip(COLUMNS, row[2:]))
    region = " · ".join(str(x) for x in (d["country"], d["state"], d["city"]) if x)
    if d["zipcode"]:
        region += " " + str(d["zipcode"])
    values = [
        LABELS[row[1]],
        d["phone"],
        d["name"],
        region.strip(),
        d["age"],
        d["gender"],
        d["occupation"],
        d["property_value"],
        d["asset_value"],
    ]
    if detail:
        try:
            assets = json.loads(d["custom_assets"] or "{}")
        except (ValueError, TypeError):
            assets = {}
        if not isinstance(assets, dict):
            assets = {}
        stocks, cash = assets.pop("股票", None), assets.pop("现金", None)
        values.extend(
            [
                stocks,
                cash,
                " · ".join(f"{k} {v}" for k, v in assets.items()),
                d["zipcode"],
                d["source_name"] or d["source"],
                d["source_url"],
                d["notes"],
            ]
        )
    return values


def export_rows(
    path, filename, stop, run=None, status=None, detail=False, current=None
):
    """Stream a whole view or one page. The original target survives cancellation."""
    import tempfile

    target = Path(filename)
    if target.suffix.lower() not in (".csv", ".xlsx"):
        raise ValueError("请选择 CSV 或 XLSX 扩展名")
    with tempfile.NamedTemporaryFile(
        dir=target.parent, delete=False, suffix=".partial"
    ) as fh:
        tmp = Path(fh.name)

    def values():
        if current is not None:
            for row in current:
                yield readable(row, detail)
            return
        with closing(connect(path, 16)) as c:
            cursor = 0
            while True:
                batch = result_page(c, cursor, limit=1000, run=run, status=status)
                if not batch:
                    break
                if stop.is_set():
                    raise RuntimeError("导出中止")
                for row in batch:
                    yield readable(row, detail)
                cursor = batch[-1][0]

    head = SHORT + (DETAIL if detail else [])
    n = 0
    clean = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

    def safe(v):
        return clean.sub("", v) if isinstance(v, str) else v

    def csv_value(v):
        val = safe(v)
        if isinstance(val, str) and val.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + val
        return val

    try:
        if target.suffix.lower() == ".xlsx":
            from openpyxl import Workbook
            from openpyxl.cell import WriteOnlyCell
            from openpyxl.styles import Font, PatternFill, Alignment
            from openpyxl.utils import get_column_letter

            book = Workbook(write_only=True)

            def cell(sh, v, index, header=False):
                x = WriteOnlyCell(sh, value=safe(v))
                if isinstance(v, str):
                    x.data_type = "s"
                if header:
                    x.fill = PatternFill("solid", fgColor="18344F")
                    x.font = Font(
                        name="Microsoft YaHei", bold=True, color="FFFFFF", size=11
                    )
                    x.alignment = Alignment(vertical="center", horizontal="center")
                elif index == 0:
                    x.font = Font(
                        bold=True,
                        color={
                            "符合": "007C62",
                            "待确认": "A96300",
                            "不符合": "A13838",
                        }[v],
                    )
                elif index in (1, 12):
                    x.number_format = "@"
                elif index in (7, 8, 9, 10):
                    x.number_format = "#,##0.00"
                return x

            def finish():
                sh.auto_filter.ref = f"A1:{get_column_letter(len(head))}{n % 1000000 + 1 if n % 1000000 else 1000001}"
                sh.close()

            try:
                for row in values():
                    if n % 1000000 == 0:
                        if n:
                            finish()
                        sh = book.create_sheet(f"筛选结果 {n // 1000000 + 1}")
                        sh.freeze_panes = "D2"
                        sh.sheet_view.showGridLines = False
                        sh.row_dimensions[1].height = 27
                        for i, width in enumerate(
                            [
                                13,
                                21,
                                25,
                                34,
                                9,
                                10,
                                24,
                                20,
                                20,
                                18,
                                18,
                                30,
                                12,
                                26,
                                44,
                                42,
                            ][: len(head)],
                            1,
                        ):
                            sh.column_dimensions[get_column_letter(i)].width = width
                        sh.append([cell(sh, v, i, True) for i, v in enumerate(head)])
                    sh.append([cell(sh, v, i) for i, v in enumerate(row)])
                    n += 1
                if not n:
                    raise ValueError("所选范围没有结果")
                finish()
                book.save(tmp)
            finally:
                for sheet in book.worksheets:
                    if not sheet.closed:
                        sheet.close()
                book.close()
        else:
            with tmp.open("w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(head)
                for row in values():
                    w.writerow([csv_value(v) for v in row])
                    n += 1
        if not n:
            raise ValueError("所选范围没有结果")
        os.replace(tmp, target)
        return n
    finally:
        tmp.unlink(missing_ok=True)


def export_rows_pair(
    path, directory, stop, run=None, status=None, detail=False, current=None,
    stem="筛选结果",
):
    """Write matching XLSX and CSV exports into one local folder."""
    from datetime import datetime

    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)
    safe_stem = re.sub(r"[\\/:*?\"<>|]+", "_", str(stem)).strip(" ._") or "筛选结果"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = folder / f"{safe_stem}_{stamp}"
    xlsx = base.with_suffix(".xlsx")
    csv_path = base.with_suffix(".csv")
    count = export_rows(path, xlsx, stop, run, status, detail, current)
    try:
        csv_count = export_rows(path, csv_path, stop, run, status, detail, current)
        if csv_count != count:
            raise RuntimeError(f"导出记录数不一致：Excel {count}，CSV {csv_count}")
    except Exception:
        # Keep the already completed workbook; remove only an incomplete CSV.
        csv_path.unlink(missing_ok=True)
        raise
    return {"count": count, "xlsx": str(xlsx), "csv": str(csv_path)}
