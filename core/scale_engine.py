"""Single writer. The database checkpoint commits only after the reject log is durable."""

from __future__ import annotations
import csv, io, os, hashlib, json, threading, time, uuid, re
from contextlib import closing
from dataclasses import dataclass, asdict, replace
from datetime import datetime
from pathlib import Path
from .contact_store import connect, ensure_contacts, meta, defer, rebuild
from .automatic_verification import ensure_schema as ensure_auto_verification, verify_imported
from .stream_importer import (
    INSERT,
    REASONS,
    FIELDS,
    normalize,
    records,
    ImportCancelled,
)

DEFAULT_BATCH = 5000
KEY_COL = FIELDS.index("entity_key")


@dataclass
class ScaleStats:
    read: int = 0
    inserted: int = 0
    duplicate: int = 0
    skipped: int = 0
    failed: int = 0
    confirmed_authorized: int = 0
    skipped_no_name: int = 0
    skipped_no_identifier: int = 0
    skipped_unauthorized: int = 0
    skipped_incomplete: int = 0
    job: str = ""
    phase: str = "准备"
    skip_file: str = ""
    copy_file: str = ""
    offset: int = 0
    total: int = 0
    rows_per_second: float = 0
    eta: float | None = None
    elapsed: float = 0

    @property
    def unconfirmed_authorized(self):
        return self.inserted - self.confirmed_authorized


def signature(path):
    stat = path.stat()
    with path.open("rb") as f:
        head = f.read(65536)
        f.seek(max(stat.st_size - 65536, 0))
        return (
            f"{stat.st_size}:{stat.st_mtime_ns}:"
            + hashlib.sha256(head + f.read()).hexdigest()
        )


def skip_preview(file):
    from itertools import islice

    with open(file, encoding="utf-8-sig", newline="") as f:
        rows = csv.reader(f)
        next(rows, None)
        return list(islice(rows, 200))


class ScaleImportEngine:
    def __init__(
        self,
        db_path,
        batch_size=DEFAULT_BATCH,
        cache_mb=96,
        progress_callback=None,
        cancel_event=None,
        pause_event=None,
        defer_bytes=64 << 20,
    ):
        self.db_path = Path(db_path)
        self.batch_size = max(5000, min(int(batch_size), 10000))
        self.cache_mb = cache_mb
        self.progress_callback = progress_callback
        self.cancel_event = cancel_event or threading.Event()
        self.pause_event = pause_event or threading.Event()
        if pause_event is None:
            self.pause_event.set()
        self.defer_bytes = defer_bytes
        with closing(self.connect()) as c:
            ensure_contacts(c, repair=False)
            ensure_auto_verification(c)

    def connect(self, importing=False):
        return connect(self.db_path, self.cache_mb)

    def pause(self):
        self.pause_event.clear()

    def resume(self):
        self.pause_event.set()

    def cancel(self):
        self.cancel_event.set()
        self.resume()

    def import_file(
        self,
        file_path,
        job_id=None,
        progress=None,
        max_records=None,
        resume=True,
        keep_original=False,
        mapping=None,
        task=0,
    ):
        path = Path(file_path).resolve()
        sig = signature(path)
        now = lambda: datetime.now().isoformat(timespec="seconds")
        with closing(self.connect()) as c:
            if job_id and not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", job_id):
                raise ValueError("无效任务编号")
            if not job_id and resume:
                pending = c.execute(
                    "SELECT job FROM mt_jobs WHERE path=? AND signature=? AND state!='done' ORDER BY updated DESC LIMIT 1",
                    (str(path), sig),
                ).fetchone()
                if pending:
                    job_id = pending[0]
            job = job_id or uuid.uuid4().hex
            old = c.execute(
                "SELECT path,signature,state,stats,position,skip_bytes,settings FROM mt_jobs WHERE job=?",
                (job,),
            ).fetchone()
            root = self.db_path.parent
            out = root / "exports" / f"skipped_{job}.csv"
            out.parent.mkdir(exist_ok=True)
            st = ScaleStats(job=job, skip_file=str(out), total=path.stat().st_size)
            skip_bytes = 0
            if old:
                if not resume or old[:2] != (str(path), sig):
                    raise ValueError("任务编号冲突或文件已改变，请新建导入")
                st = ScaleStats(**json.loads(old[3]))
                if old[2] == "done":
                    return st
                skip_bytes = old[5]
                options = json.loads(old[6])
                mapping = options["mapping"]
                keep_original = options["copy"]
                if skip_bytes and (
                    not out.is_file() or out.stat().st_size < skip_bytes
                ):
                    raise ValueError("跳过明细缺失，无法安全续传")
            if old:
                task = options.get("task", 0)
            if (
                task
                and not c.execute(
                    "SELECT id FROM mt_tasks WHERE id=? AND archived=0", (task,)
                ).fetchone()
            ):
                raise ValueError("请先恢复原任务")
            if task:
                c.execute(
                    "CREATE TEMP TABLE import_keys(k BLOB PRIMARY KEY) WITHOUT ROWID"
                )
            opts = json.dumps(dict(mapping=mapping, copy=keep_original, task=task))
            start = last = time.monotonic()
            base = st.offset
            initial = prev = st.read
            previous_time = st.elapsed
            st.rows_per_second = 0
            st.eta = None

            def tick(force=False):
                nonlocal last, prev
                t = time.monotonic()
                if not force and t - last < 0.5:
                    return
                dt = max(t - start, 0.001)
                st.elapsed = previous_time + dt
                if t - last >= 0.5:
                    st.rows_per_second = (st.read - prev) / (t - last)
                    prev, last = st.read, t
                elif force:
                    st.rows_per_second = (st.read - initial) / dt
                if st.phase != "写入":
                    st.rows_per_second = 0
                    st.eta = None
                elif st.offset > base:
                    st.eta = (st.total - st.offset) * dt / (st.offset - base)
                if self.progress_callback:
                    self.progress_callback(replace(st), st.offset, st.total)
                if progress:
                    progress(replace(st))

            def check():
                nonlocal start, last
                if not self.pause_event.is_set():
                    phase = st.phase
                    st.phase = "已暂停"
                    t = time.monotonic()
                    tick(True)
                    while not self.pause_event.wait(0.1):
                        if self.cancel_event.is_set():
                            break
                    start += time.monotonic() - t
                    last = time.monotonic()
                    st.phase = phase
                if self.cancel_event.is_set():
                    raise ImportCancelled()
                tick()

            def save(state):
                c.execute(
                    """INSERT INTO mt_jobs VALUES(?,?,?,?,?,?,?,?,CURRENT_TIMESTAMP)
                    ON CONFLICT(job) DO UPDATE SET state=excluded.state,stats=excluded.stats,
                    position=excluded.position,skip_bytes=excluded.skip_bytes,updated=CURRENT_TIMESTAMP""",
                    (
                        job,
                        str(path),
                        sig,
                        state,
                        json.dumps(asdict(st)),
                        st.offset,
                        skip_bytes,
                        opts,
                    ),
                )

            with c:
                save("running")
            try:
                if keep_original:
                    target = root / "original_files" / f"{job}{path.suffix}"
                    target.parent.mkdir(exist_ok=True)
                    if not target.exists():
                        st.phase = "复制原件"
                        tick(True)
                        part = target.with_suffix(".part")
                        with path.open("rb") as src, part.open("wb") as dest:
                            while chunk := src.read(1024 * 1024):
                                check()
                                dest.write(chunk)
                        os.replace(part, target)
                    st.copy_file = str(target)
                if st.total >= self.defer_bytes and not meta(c)["deferred"]:
                    st.phase = "延迟索引"
                    tick(True)
                    defer(c)
                st.phase = "写入"
                start = last = time.monotonic()
                with out.open("r+b" if skip_bytes else "w+b") as binary:
                    binary.truncate(skip_bytes)
                    binary.seek(skip_bytes)
                    with io.TextIOWrapper(binary, encoding="utf-8", newline="") as log:
                        writer = csv.writer(log)
                        if not skip_bytes:
                            writer.writerow(
                                ["\ufeff记录序号", "跳过原因", "原始字段摘要"]
                            )
                        batch = []
                        cost = 0
                        stamp = now()

                        def commit():
                            nonlocal skip_bytes, cost
                            log.flush()
                            end = binary.tell()
                            if end != skip_bytes:
                                os.fsync(binary.fileno())
                            skip_bytes = end
                            with c:
                                c.execute("BEGIN IMMEDIATE")
                                before = meta(c)["approved"]
                                n = (
                                    c.executemany(INSERT, batch).rowcount
                                    if batch
                                    else 0
                                )
                                st.confirmed_authorized += meta(c)["approved"] - before
                                st.inserted += n
                                if batch:
                                    verify_imported(c, (r[KEY_COL] for r in batch), online=True)
                                st.duplicate += len(batch) - n
                                if task and batch:
                                    c.execute("DELETE FROM import_keys")
                                    c.executemany(
                                        "INSERT OR IGNORE INTO import_keys VALUES(?)",
                                        ((r[KEY_COL],) for r in batch),
                                    )
                                    for flag in (0, 1):
                                        added = c.execute(
                                            """INSERT OR IGNORE INTO mt_membership
                                            SELECT ?,v.id FROM import_keys k CROSS JOIN contacts v INDEXED BY mt_identity
                                            ON v.entity_key=k.k WHERE v.consent=?""",
                                            (task, flag),
                                        ).rowcount
                                        c.execute(
                                            "UPDATE mt_tasks SET size=size+?,approved=approved+? WHERE id=?",
                                            (added, flag * added, task),
                                        )
                                save("running")
                            batch.clear()
                            cost = 0
                            tick()

                        with closing(
                            records(path, st.offset, st.read, mapping, check)
                        ) as stream:
                            for position, raw in stream:
                                if st.read % 128 == 0:
                                    check()
                                row, reason = normalize(raw, path.name, stamp)
                                st.offset = position
                                st.read += 1
                                if reason:
                                    st.skipped += 1
                                    setattr(st, reason, getattr(st, reason) + 1)
                                    writer.writerow(
                                        (
                                            st.read,
                                            REASONS[reason],
                                            json.dumps(
                                                raw, ensure_ascii=False, default=str
                                            )[:512],
                                        )
                                    )
                                else:
                                    batch.append(row)
                                    cost += len(row[-2])
                                if st.read % self.batch_size == 0 or cost >= 8 << 20:
                                    commit()
                        commit()
                if signature(path) != sig:
                    raise ValueError("导入期间源文件改变，请检查已提交批次")
                check()
            except ImportCancelled:
                st = ScaleStats(
                    **json.loads(
                        c.execute(
                            "SELECT stats FROM mt_jobs WHERE job=?", (job,)
                        ).fetchone()[0]
                    )
                )
                skip_bytes = c.execute(
                    "SELECT skip_bytes FROM mt_jobs WHERE job=?", (job,)
                ).fetchone()[0]
                if out.exists():
                    with out.open("r+b") as fh:
                        fh.truncate(skip_bytes)
                st.phase = "已取消"
                with c:
                    save("cancelled")
            except Exception:
                c.rollback()
                checkpoint = c.execute(
                    "SELECT skip_bytes FROM mt_jobs WHERE job=?", (job,)
                ).fetchone()[0]
                if out.exists() and out.stat().st_size > checkpoint:
                    with out.open("r+b") as fp:
                        fp.truncate(checkpoint)
                with c:
                    c.execute("UPDATE mt_jobs SET state='failed' WHERE job=?", (job,))
                raise
            else:
                st.phase = "完成"
            finally:
                if meta(c)["deferred"]:
                    phase = st.phase
                    st.phase = "重建索引"
                    tick(True)
                    rebuild(c)
                    st.phase = phase
            tick(True)
            if st.phase == "完成":
                with c:
                    save("done")
            return st

    def import_csv(self, file_path, job_id=None, resume=True):
        return self.import_file(file_path, job_id, resume=resume)

    def count(self):
        with closing(self.connect()) as c:
            return meta(c)["total"]

    def page_after(self, last_id=0, limit=200, state=None, zipcode=None):
        sql = "SELECT id,name,state,zipcode,phone,source_name FROM contacts WHERE id>?"
        args = [last_id]
        for col, val in (("state", state), ("zipcode", zipcode)):
            if val:
                sql += f" AND {col}=?"
                args.append(val)
        with closing(self.connect()) as c:
            return c.execute(
                sql + " ORDER BY id LIMIT ?", [*args, min(500, max(1, limit))]
            ).fetchall()

    def database_size(self):
        return sum(
            p.stat().st_size
            for p in (self.db_path, Path(str(self.db_path) + "-wal"))
            if p.exists()
        )
