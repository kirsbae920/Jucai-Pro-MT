"""Regression tests against the same table and API used by Qt."""

import csv, json, sqlite3, tempfile, unittest, threading, subprocess, sys, time
from pathlib import Path
from contextlib import closing
from unittest.mock import patch
from core.contact_store import connect, meta, ensure_contacts, SECONDARY
from core.scale_engine import ScaleImportEngine, skip_preview
from core.result_view import filter_job, result_page, export_rows


class Streams(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root / "phoenix_v2.db"
        self.p = self.root / "records.csv"

    def write(self, n=10255):
        with self.p.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(
                [
                    "name",
                    "record_id",
                    "consent",
                    "age",
                    "state",
                    "notes",
                    "cash",
                    "source_url",
                ]
            )
            for i in range(n):
                w.writerow(
                    [
                        "Smith, Jane",
                        i,
                        "no" if i % 10 == 0 else "yes",
                        20 + i % 20,
                        "CA",
                        "a\nb",
                        i,
                        "https://data.gov/",
                    ]
                )

    def test_crash_and_resume(self):
        self.write()
        # Real process death during batch two. No finally blocks run in the child.
        code = """import os,sys
import core.scale_engine as s
original=s.normalize
def fail(raw,*args):
    if raw.get('record_id')=='7100':os._exit(29)
    return original(raw,*args)
s.normalize=fail
s.ScaleImportEngine(sys.argv[1],defer_bytes=1).import_file(sys.argv[2],'abc')
"""
        r = subprocess.run(
            [sys.executable, "-c", code, str(self.db), str(self.p)], timeout=60
        )
        self.assertEqual(r.returncode, 29)
        with closing(connect(self.db)) as c:
            self.assertEqual(meta(c)["total"], 4500)
            off = c.execute("SELECT position FROM mt_jobs").fetchone()[0]
            with self.p.open("rb") as f:
                f.seek(off)
                self.assertIn(b"5000,no", f.readline())
            self.assertEqual(meta(c)["deferred"], 1)
        engine = ScaleImportEngine(self.db, defer_bytes=1)
        st = engine.import_file(self.p, "abc")
        self.assertEqual(
            (st.read, st.inserted, st.duplicate, st.skipped), (10255, 9229, 0, 1026)
        )
        self.assertEqual(len(skip_preview(st.skip_file)), 200)
        with open(st.skip_file, encoding="utf-8-sig", newline="") as f:
            self.assertEqual(sum(1 for _ in csv.reader(f)), 1027)
        with closing(connect(self.db)) as c:
            self.assertEqual(meta(c)["deferred"], 0)
            self.assertEqual(meta(c)["approved"], 9229)
            self.assertTrue(
                set(SECONDARY)
                <= {r[1] for r in c.execute("PRAGMA index_list(contacts)")}
            )
            self.assertEqual(c.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(
                c.execute("SELECT notes FROM contacts LIMIT 1").fetchone()[0], "a\nb"
            )
        self.assertEqual(engine.import_file(self.p, "pass2").duplicate, 9229)

    def test_pause_cancel_signature(self):
        self.write(5001)
        engine = ScaleImportEngine(self.db, defer_bytes=1)
        engine.pause()
        paused = threading.Event()
        out = []
        thread = threading.Thread(
            target=lambda: out.append(
                engine.import_file(
                    self.p,
                    "pause",
                    progress=lambda s: paused.set() if s.phase == "已暂停" else None,
                )
            )
        )
        thread.start()
        self.assertTrue(paused.wait(10))
        engine.cancel()
        thread.join(10)
        self.assertEqual(out[0].phase, "已取消")
        self.assertEqual(engine.count(), 0)
        self.write(6000)
        with self.assertRaises(ValueError):
            ScaleImportEngine(self.db).import_file(self.p, "pause")

    def test_structured(self):
        from openpyxl import Workbook

        db = ScaleImportEngine(self.db)
        for i, ext in enumerate(("json", "jsonl", "xlsx", "tsv", "txt", "xml", "vcf")):
            p = self.root / ("f." + ext)
            r = {"name": "A" + str(i), "age": 18, "authorization_status": "confirmed"}
            if ext == "json":
                p.write_text(json.dumps(dict(records=[r])), encoding="utf-8")
            if ext == "jsonl":
                p.write_text(json.dumps(r) + "\n", encoding="utf-8")
            if ext == "xlsx":
                b = Workbook()
                b.active.append(list(r))
                b.active.append(list(r.values()))
                b.save(p)
                b.close()
            if ext == "tsv":
                p.write_text("name\tage\nA3\t20\n", encoding="utf-8")
            if ext == "txt":
                p.write_text("4155550100\n", encoding="utf-8")
            if ext == "xml":
                p.write_text("<rows><record><name>A5</name></record></rows>")
            if ext == "vcf":
                p.write_text("BEGIN:VCARD\nFN:A6\nEND:VCARD\n")
            self.assertEqual(db.import_file(p).inserted, 1, ext)
        self.assertEqual(db.count(), 7)

    def test_filter_page_export(self):
        self.write(888)
        db = ScaleImportEngine(self.db)
        db.import_file(self.p)
        stop = threading.Event()
        result = filter_job(
            self.db,
            dict(custom_asset_filters=[dict(name="现金", min=20, max=800)]),
            stop,
            lambda _: None,
        )
        self.assertEqual(result, (799, 702, 0, 702))
        with closing(connect(self.db)) as c:
            a = result_page(c)
            b = result_page(c, a[-1][0])
            self.assertEqual(a, result_page(c, b[0][0], True))
            self.assertEqual(meta(c)["checked"], 799)
        for ext in ("csv", "xlsx"):
            self.assertEqual(
                export_rows(self.db, self.root / ("out." + ext), stop), 702
            )

    def test_legacy(self):
        with closing(connect(self.db)) as c:
            c.executescript(
                "CREATE TABLE contacts(id INTEGER PRIMARY KEY,name TEXT,consent INTEGER);INSERT INTO contacts VALUES(7,'Kept',1)"
            )
            ensure_contacts(c)
            calls = []
            c.set_trace_callback(calls.append)
            ensure_contacts(c)
            self.assertFalse(any("select count(" in x.lower() for x in calls))
            self.assertEqual(
                c.execute("select id,name,consent_status from contacts").fetchone(),
                (7, "Kept", "confirmed"),
            )
            self.assertEqual(meta(c)["approved"], 1)
