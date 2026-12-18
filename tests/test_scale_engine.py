# -*- coding: utf-8 -*-
import csv, tempfile, unittest
from pathlib import Path
from core.scale_engine import ScaleImportEngine

class ScaleEngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp=Path(tempfile.mkdtemp())
        self.csv=self.tmp/"data.csv"
        with self.csv.open("w",newline="",encoding="utf-8") as f:
            w=csv.writer(f); w.writerow(["record_id","name","state","zipcode","phone"])
            for i in range(1200): w.writerow([i,f"Person {i}","CA","94102",f"555{i:07d}"])
        self.engine=ScaleImportEngine(self.tmp/"db.sqlite",batch_size=500)

    def test_stream_import_and_metadata_count(self):
        stats=self.engine.import_csv(self.csv)
        self.assertEqual(stats.inserted,1200)
        self.assertEqual(self.engine.count(),1200)

    def test_deduplication(self):
        self.engine.import_csv(self.csv)
        stats=self.engine.import_csv(self.csv,job_id="second-pass",resume=False)
        self.assertEqual(stats.inserted,0)
        self.assertEqual(stats.duplicate,1200)
        self.assertEqual(self.engine.count(),1200)

    def test_keyset_pagination(self):
        self.engine.import_csv(self.csv)
        first=self.engine.page_after(0,200)
        second=self.engine.page_after(first[-1][0],200)
        self.assertEqual(len(first),200)
        self.assertGreater(second[0][0],first[-1][0])

if __name__=="__main__": unittest.main()
