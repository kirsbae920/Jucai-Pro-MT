import json, sqlite3, tempfile, unittest
from pathlib import Path
from core.contact_store import ensure_contacts
from core.web_verification import verify_run, verify_phone_run, ensure_schema, _company, export_web_audit_pair

class WebVerificationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.db=Path(self.tmp.name)/'t.sqlite'
        c=sqlite3.connect(self.db); ensure_contacts(c)
        c.execute("INSERT INTO contacts(name,consent,consent_status,created_at,raw_payload) VALUES(?,?,?,?,?)",
                  ('Acme Inc',1,'confirmed','now',json.dumps({'company_name':'Acme Inc'})))
        c.execute("INSERT INTO contacts(name,consent,consent_status,created_at,raw_payload) VALUES(?,?,?,?,?)",
                  ('Ada Example',1,'confirmed','now',json.dumps({'name':'Ada Example'})))
        c.execute("UPDATE contacts SET phone='+14155550123',raw_payload=? WHERE name='Acme Inc'",
                  (json.dumps({'company_name':'Acme Inc','phone':'+14155550123'}),))
        c.execute("UPDATE contacts SET phone='+442071838750',raw_payload=? WHERE name='Ada Example'",
                  (json.dumps({'name':'Ada Example','phone':'+442071838750'}),))
        c.execute("INSERT INTO contacts(name,phone,consent,consent_status,created_at,raw_payload) VALUES(?,?,?,?,?,?)",
                  ('Not a match','+61293744000',1,'confirmed','now',json.dumps({'name':'Not a match','phone':'+61293744000'})))
        c.execute("INSERT INTO mt_runs(task,mode,checked,matched,pending,keep) VALUES(0,'极速',2,2,0,0)")
        c.execute('INSERT INTO mt_matches(run,id,status) VALUES(1,1,1)')
        c.execute('INSERT INTO mt_matches(run,id,status) VALUES(1,2,1)'); c.commit(); c.close()
        c=sqlite3.connect(self.db); c.execute('INSERT INTO mt_matches(run,id,status) VALUES(1,3,0)'); c.commit(); c.close()
    def tearDown(self): self.tmp.cleanup()
    def test_only_explicit_business_entities_are_searched_and_saved(self):
        calls=[]
        def searcher(q,**kw): calls.append(q); return [{'title':'Acme official','url':'https://example.com','snippet':'Acme Inc official'}]
        def fetcher(url,**kw): return {'final_url':url,'http_status':200,'title':'Acme Inc','description':'About Acme'}
        out=verify_run(self.db,1,searcher=searcher,fetcher=fetcher)
        self.assertEqual(out['checked'],1); self.assertEqual(len(calls),1)
        c=sqlite3.connect(self.db); row=c.execute('SELECT entity_name,status,results_json FROM mt_web_verification').fetchone(); c.close()
        self.assertEqual(row[0],'Acme Inc'); self.assertIn('网页内容包含企业名称',row[1]); self.assertIn('https://example.com',row[2])
        files=export_web_audit_pair(self.db,Path(self.tmp.name)/'exports',1,'run')
        self.assertTrue(Path(files['xlsx']).is_file()); self.assertTrue(Path(files['csv']).is_file())

    def test_each_matched_phone_gets_independent_public_web_check(self):
        queries=[]
        def searcher(q,**kw):
            queries.append(q)
            return [{'provider':'test','title':'Public listing','url':'https://example.com','snippet':'number listing'}]
        def fetcher(url,**kw):
            return {'final_url':url,'http_status':200,'title':'Public number','description':'Public page'}
        out=verify_phone_run(self.db,1,searcher=searcher,fetcher=fetcher)
        self.assertEqual(out['checked'],2)
        self.assertEqual(set(queries),{'"14155550123"','"442071838750"'})
        c=sqlite3.connect(self.db)
        rows=c.execute('SELECT phone,status,results_json FROM mt_phone_web_verification ORDER BY phone').fetchall()
        c.close()
        self.assertEqual(len(rows),2)
        self.assertTrue(all('不代表号码持有人' in row[1] for row in rows))
        self.assertTrue(all('https://example.com' in row[2] for row in rows))

    def test_quota_and_progress(self):
        for limit in (0, 1):
            calls = []
            progress = []
            result = verify_phone_run(self.db, 1, max_records=limit,
                searcher=lambda q, **kw: calls.append(q) or [],
                progress=lambda n, total: progress.append((n, total)))
            self.assertEqual(result, {"checked": limit, "eligible": limit})
            self.assertEqual(calls, ['"14155550123"'][:limit])
            self.assertEqual(progress, [(1, 1)][:limit])

    def test_consent_and_pending_status(self):
        for status, consent, flag in [('denied', 0, 1), ('unknown', 0, 1), ('confirmed', 1, 2)]:
            c = sqlite3.connect(self.db)
            c.execute("UPDATE contacts SET consent_status=?,consent=?", (status, consent))
            c.execute("UPDATE mt_matches SET status=?", (flag,))
            c.commit()
            c.close()
            calls = []
            for verify in (verify_run, verify_phone_run):
                result = verify(self.db, 1, searcher=lambda q, **kw: calls.append(q) or [])
                self.assertEqual(result['checked'], 0)
            self.assertEqual(calls, [])

    def test_missing_phone_does_not_consume_quota(self):
        c = sqlite3.connect(self.db)
        c.execute("""UPDATE contacts SET phone='',raw_payload='{"phone":null}' WHERE id=1""")
        c.commit()
        c.close()
        calls = []
        verify_phone_run(self.db, 1, max_records=1, searcher=lambda q, **kw: calls.append(q) or [])
        self.assertEqual(calls, ['"442071838750"'])

    def test_company_requires_explicit_organization_field(self):
        self.assertEqual(_company('{"name":"Ada"}','Ada'),'')
        self.assertEqual(_company('{"business_name":"Acme"}'),'Acme')

if __name__=='__main__': unittest.main()
