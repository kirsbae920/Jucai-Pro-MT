import json
import sqlite3
import unittest
from unittest.mock import Mock

from core.public_data_sources import PublicDataClient, PublicDataRepository, SourceResult


class PublicDataSourceTests(unittest.TestCase):
    def test_requires_real_user_agent(self):
        with self.assertRaises(ValueError):
            PublicDataClient("placeholder@example.invalid")

    def test_sec_cik_normalization_and_payload(self):
        client = PublicDataClient("JuCai-MAX test contact: maintainer@example.com")
        client._get_json = Mock(return_value={"name": "Example Corp"})
        result = client.sec_company_submissions("1234")
        self.assertEqual(result.data["name"], "Example Corp")
        self.assertEqual(client._get_json.call_args.args[0],
                         "https://data.sec.gov/submissions/CIK0000001234.json")
        client.close()

    def test_repository_cache_and_expiry(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript("""
        CREATE TABLE public_data_cache(
          id INTEGER PRIMARY KEY, source_key TEXT, cache_key TEXT,
          payload_json TEXT, fetched_at TEXT, expires_at TEXT,
          UNIQUE(source_key,cache_key));
        CREATE TABLE public_data_sources(
          source_key TEXT PRIMARY KEY, last_checked TEXT,
          last_status TEXT, last_error TEXT);
        INSERT INTO public_data_sources(source_key) VALUES('census_acs');
        """)
        repo = PublicDataRepository(conn)
        result = SourceResult("census_acs", "2026-12-18T00:00:00+00:00",
                              {"rows": [["NAME", "population"], ["Example", "100"]]})
        repo.save(result, "2023:state:*", ttl_hours=24)
        cached = repo.get_cached("census_acs", "2023:state:*")
        self.assertEqual(cached["rows"][1][1], "100")
        status = conn.execute(
            "SELECT last_status FROM public_data_sources WHERE source_key='census_acs'"
        ).fetchone()[0]
        self.assertEqual(status, "成功")
        conn.close()


if __name__ == "__main__":
    unittest.main()
