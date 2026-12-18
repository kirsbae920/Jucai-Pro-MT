import csv
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from openpyxl import load_workbook
from core.contact_store import ensure_contacts
from core.result_view import export_rows_pair


class AutomaticExportTests(unittest.TestCase):
    def test_writes_matching_xlsx_and_csv_without_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "test.sqlite"
            conn = sqlite3.connect(db)
            ensure_contacts(conn)
            conn.execute(
                "INSERT INTO contacts(name,phone,country,age,gender,consent,consent_status,created_at) "
                "VALUES(?,?,?,?,?,?,?,datetime('now'))",
                ("Test record", "+14155550123", "US", 40, "未提供", 1, "confirmed"),
            )
            conn.execute(
                "INSERT INTO mt_runs(task,mode,checked,matched,pending,keep) VALUES(0,'极速',1,1,0,0)"
            )
            conn.execute("INSERT INTO mt_matches(run,id,status) VALUES(1,1,1)")
            conn.commit()
            conn.close()

            result = export_rows_pair(
                db, root / "exports", threading.Event(), run=1, stem="自动验收"
            )
            self.assertEqual(result["count"], 1)
            xlsx, csv_path = Path(result["xlsx"]), Path(result["csv"])
            self.assertTrue(xlsx.is_file())
            self.assertTrue(csv_path.is_file())
            book = load_workbook(xlsx, read_only=True)
            try:
                rows = list(book.active.values)
                self.assertEqual(len(rows), 2)
                self.assertEqual(rows[1][0], "符合")
            finally:
                book.close()
            with csv_path.open(encoding="utf-8-sig", newline="") as fh:
                rows = list(csv.reader(fh))
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[1][0], "符合")


if __name__ == "__main__":
    unittest.main()
