import csv, tempfile, unittest
from pathlib import Path
from core.stream_importer import StreamImporter, ImportLimitError
from core.query_cache import QueryCache, stable_query_key, normalize_phone
from core.filter_engine import FilterSpec, NumericRange, FilterEngine

class EngineTests(unittest.TestCase):
    def test_stream_csv_and_dedup(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'data.csv'
            with p.open('w',newline='',encoding='utf-8') as f:
                w=csv.DictWriter(f,fieldnames=['name','email','authorization_status']);w.writeheader()
                w.writerow({'name':'Ada Lovelace','email':'ada@example.org','authorization_status':'confirmed'})
                w.writerow({'name':'Ada Lovelace','email':'ada@example.org','authorization_status':'confirmed'})
            importer=StreamImporter(Path(d)/'JuCaiV2.db',250)
            s=importer.import_file(p)
            self.assertEqual(s.inserted,1);self.assertEqual(s.duplicate,1)
    def test_cache_normalization(self):
        self.assertEqual(normalize_phone('+1 (415) 555-0100'),'+14155550100')
        self.assertEqual(stable_query_key('x',phone='+1 (415) 555-0100'),stable_query_key('x',phone='+14155550100'))
    def test_blank_bounds_and_missing_values(self):
        spec=FilterSpec(age=NumericRange(18,None))
        rows=[{'age':22},{'age':None},{'age':17}]
        out=FilterEngine().run(rows,spec)
        self.assertEqual(len(out),2)
    def test_file_limit_constant(self):
        from core.stream_importer import MAX_FILE_BYTES, MAX_RECORDS
        self.assertIsNone(MAX_FILE_BYTES);self.assertIsNone(MAX_RECORDS)

if __name__=='__main__': unittest.main()
