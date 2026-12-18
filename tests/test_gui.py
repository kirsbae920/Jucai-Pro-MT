import os, tempfile, time, unittest, threading, json
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu")
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMessageBox
from phoenix_v2 import main
from phoenix_v2.browser import Local, store_page
from core.ports import GEO, WP, WEB
from core.data_engine import catalog_page
from core.result_view import SHORT
from core import web_verification as web_verification_module


class GUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def spin(self, predicate, timeout=20):
        end = time.monotonic() + timeout
        while not predicate() and time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.012)
        self.assertTrue(predicate(), str(self.w.callbacks))

    def drain(self):
        self.spin(lambda: not self.w.callbacks)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(main, "APP_DIR", self.root))
        self.enterContext(patch.object(main, "DB_PATH", self.root / "phoenix_v2.db"))
        self.enterContext(
            patch.object(
                Local,
                "pages",
                return_value=[dict(id="unit", name="Window", status="open")],
            )
        )
        self.enterContext(patch.object(Local, "call", return_value=["unit"]))
        self.w = main.MainWindow()
        self.drain()

    def tearDown(self):
        self.w.close()
        self.drain()
        self.app.processEvents()

    def test_close_stops_initial_reminder(self):
        self.w.close()
        self.drain()
        self.assertFalse(self.w.initial_reminder.isActive())
        self.w.check_due_tasks()

    def test_full_route(self):
        w = self.w
        self.assertEqual(w.monitor_timer.interval(), 500)
        self.assertIn("1个窗口", w.bit_header_status.text())
        with patch.object(QInputDialog, "getText", return_value=("unit", True)):
            w.new_task()
        self.drain()
        self.assertGreater(w.task_id(), 0)
        p = self.root / "in.csv"
        with p.open("w", encoding="utf-8-sig") as f:
            f.write("name,phone,age,consent,city,state,source_url,notes,cash\n")
            for i in range(10410):
                f.write(
                    f"Test {i},415555{i:04d},42,yes,San Francisco,CA,https://data.gov/,=1+2,27\n"
                )
            f.write("Skipped,4155550123,18,no,,,,,\n")
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(p), "")):
            w.upload_btn.click()
        w.pause_btn.click()
        self.spin(lambda: w.monitor_status.text().startswith("已暂停"))
        w.filter_run_btn.click()
        self.assertFalse(w._filter_running)
        w.pause_btn.click()
        self.drain()
        self.assertEqual(w.latest.inserted, 10410)
        self.assertEqual(w.latest.skipped, 1)
        # GUI integration tests must be deterministic and must never depend on
        # live search-engine availability or spend time waiting for public sites.
        # Dedicated test_web_verification.py covers the search/fetch behavior.
        with patch.object(web_verification_module, "search_public_web", return_value=[]):
            w.filter_run_btn.click()
            self.drain()
        self.assertEqual(w.matched, 10410)
        auto_exports = list((self.root / "exports").glob("聚财MAX-MT_*_筛选结果_*.xlsx"))
        auto_csv = list((self.root / "exports").glob("聚财MAX-MT_*_筛选结果_*.csv"))
        self.assertEqual(len(auto_exports), 1)
        self.assertEqual(len(auto_csv), 1)
        self.assertEqual(w.sf_results.rowCount(), 200)
        w.page(1)
        self.drain()
        self.assertEqual(w.view[0][0], 201)
        w.sf_results.selectRow(0)
        with patch.object(Local, "browser", return_value="https://data.gov/") as opened:
            w.open_result()
            self.drain()
            self.assertEqual(opened.call_args.args[-1], "https://data.gov/")
        from openpyxl import load_workbook

        out = self.root / "out.xlsx"
        w.export_scope.setCurrentIndex(4)
        with patch.object(
            QFileDialog, "getSaveFileName", return_value=(str(out), "Excel (*.xlsx)")
        ):
            w.export_file()
        self.drain()
        book = load_workbook(out)
        sh = book.active
        self.assertEqual([x.value for x in sh[1]], SHORT)
        self.assertEqual(sh.max_row, 201)
        self.assertEqual(sh["B2"].data_type, "s")
        self.assertEqual(sh.freeze_panes, "D2")
        self.assertEqual(sh.auto_filter.ref, "A1:I201")
        book.close()
        out = self.root / "out.csv"
        w.export_detail.setChecked(True)
        with patch.object(
            QFileDialog, "getSaveFileName", return_value=(str(out), "CSV (*.csv)")
        ):
            w.export_file()
        self.drain()
        text = out.read_text(encoding="utf-8-sig")
        self.assertIn("'=1+2", text)
        self.assertNotIn("raw_payload", text)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            w.recycle()
        self.drain()
        self.assertEqual(w.task_id(), 0)
        with patch.object(
            QInputDialog, "getItem", side_effect=lambda a, b, c, d, *_: (d[0], True)
        ):
            w.recycle(True)
        self.drain()
        self.assertEqual(w.task_id(), 1)
        self.assertEqual(w.matched, 10410)

    def test_public_and_web(self):
        w = self.w
        w.nav_buttons[1].click()
        from core.ports import SOURCES

        w.sources_table.selectRow(list(SOURCES).index(GEO))
        w.query.setText('{"zipcode":"94109"}')
        w.execute_source.click()
        self.drain()
        self.assertEqual(len(w.records), 1)
        w.sources_table.selectRow(list(SOURCES).index(WP))
        self.drain()
        self.assertFalse(w.options(WP)["enabled"])
        w.wp_combo.setCurrentIndex(2)
        self.assertIn("property", w.query.text())
        data = dict(
            title="Report",
            url="https://example.org/report?token=x",
            text="Company: ACME",
        )
        for _ in range(2):
            store_page(w.path, data, w._suggest_capture_fields(data), 3)
        rows = catalog_page(w.db.conn, WEB)
        self.assertEqual(len(rows), 1)
        self.assertNotIn("token", rows[0][2])
        w.bit_diagnostics()
        self.drain()
        self.assertTrue((self.root / "logs/bitbrowser_api_diag.log").exists())
