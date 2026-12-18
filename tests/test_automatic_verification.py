import json, sqlite3, unittest
from core.automatic_verification import ensure_schema, verify_imported, classify

class AutomaticVerificationTests(unittest.TestCase):
    def setUp(self):
        self.c=sqlite3.connect(':memory:')
        self.c.execute('CREATE TABLE contacts(id INTEGER PRIMARY KEY,name TEXT,phone TEXT,city TEXT,state TEXT,zipcode TEXT,raw_payload TEXT,entity_key BLOB)')
        self.c.execute('CREATE TABLE mt_geo(zip TEXT,city TEXT,state TEXT,area TEXT,record INTEGER)')
        self.c.execute('CREATE TABLE mt_records(source_name TEXT,search TEXT,raw_payload TEXT,source_url TEXT)')
        ensure_schema(self.c)
    def test_person_zip_match(self):
        self.c.execute('INSERT INTO mt_geo VALUES(?,?,?,?,?)',('94105','San Francisco','CA','415',1))
        self.c.execute('INSERT INTO contacts VALUES(1,?,?,?,?,?,?,?)',('Ada','+14155550100','San Francisco','CA','94105',json.dumps({'name':'Ada'}),b'a'))
        verify_imported(self.c,[b'a'])
        row=self.c.execute('SELECT entity_type,status,checks_json FROM mt_auto_verification').fetchone()
        self.assertEqual(row[0],'person'); self.assertEqual(row[1],'参考核对通过')
        self.assertIn('地区字段一致',row[2])
    def test_business_classification(self):
        self.assertEqual(classify({'company_name':'Acme Inc','phone':'4155550100'}),'business')
    def test_zip_conflict(self):
        self.c.execute('INSERT INTO mt_geo VALUES(?,?,?,?,?)',('10001','New York','NY','212',1))
        self.c.execute('INSERT INTO contacts VALUES(1,?,?,?,?,?,?,?)',('Acme','+12125550100','Boston','MA','10001',json.dumps({'company_name':'Acme'}),b'b'))
        verify_imported(self.c,[b'b'])
        self.assertEqual(self.c.execute('SELECT status FROM mt_auto_verification').fetchone()[0],'存在冲突')

if __name__=='__main__': unittest.main()
