"""No network, real credentials or personal records needed."""

import json, sqlite3, tempfile, unittest, time, threading
from contextlib import closing
from pathlib import Path
from unittest.mock import patch, Mock
from core.ports import (
    load_config,
    atomic_json,
    SOURCES,
    SEC,
    FACTS,
    ACS,
    GOV,
    BEA,
    BLS,
    FRED,
    GEO,
    WP,
    WEB,
    PLUGIN,
    PAID,
    BIZ,
    Transport,
    PortError,
    safe_url,
)
from core.data_engine import initialize, PublicDataEngine, geo_lookup, catalog_page
from core.contact_store import connect


class Adapters(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "db"
        self.cfg = load_config(self.root)
        self.opts = self.cfg["public_data"]["sources"]
        self.cfg["public_data"]["user_agent"] = "JuCaiMAX-MT unit@localhost.test"
        with closing(connect(self.db)) as c:
            initialize(c, self.cfg)
        self.hub = PublicDataEngine(self.db, self.cfg)

    def test_migrate_ports(self):
        atomic_json(
            self.root / "config.json",
            dict(
                bitbrowser=dict(port=55332, timeout=11),
                whitepages_pro={"key": "testing", "timeout": 8},
                api_keys={"bea": "sample"},
                public_data=dict(
                    sources={
                        "sec_edgar": True,
                        "fred": {"base_url": "https://example.org/series"},
                    }
                ),
            ),
        )
        config = load_config(self.root)
        opts = config["public_data"]["sources"]
        self.assertEqual(config["bitbrowser"]["base_url"], "http://127.0.0.1:55332")
        self.assertEqual(opts[WP]["api_key"], "testing")
        self.assertEqual(opts[WP]["timeout_seconds"], 8)
        self.assertEqual(opts[BEA]["api_key"], "sample")
        self.assertEqual(opts[FRED]["base_url"], "https://example.org/series")
        self.assertTrue(all(opts[k]["enabled"] == (k not in PAID) for k in SOURCES))
        for url in (
            "https://localhost@other.org",
            "http://127.0.0.1.evil.test",
            "https://other.org",
        ):
            with self.assertRaises(PortError):
                safe_url(url, local=True)

    @patch("core.ports.Transport.request", autospec=True)
    def test_defaults_block_and_explicit_paid(self, get):
        marker = "unit-value-1"
        q = {"kind": "phone", "phone": "(415) 555 0111"}
        with self.assertRaises(PortError):
            self.hub.sync(WP, q, explicit=True)
        self.opts[WP].update(enabled=True, api_key=marker, max_queries=3)
        with self.assertRaises(PortError):
            self.hub.sync(WP, q)
        with self.assertRaises(PortError):
            self.hub.sync(WP, [q] * 4, explicit=True)
        get.assert_not_called()
        payload = json.dumps(
            {
                "results": [
                    {
                        "id": "f",
                        "phone_number": "4155550111",
                        "token": marker,
                        "source_url": "https://example.org/?key=" + marker,
                    }
                ]
            }
        ).encode()

        def simulated_request(client, *a, **kw):
            client.reserve()
            return payload

        get.side_effect = simulated_request
        result = self.hub.sync(
            WP,
            [
                q,
                dict(kind="phone", phone="+14155550111"),
                dict(kind="person", name="Example"),
                dict(kind="property", address="sample"),
            ][:3],
            explicit=True,
        )
        self.assertEqual(result["calls"], 2)
        self.hub.sync(WP, dict(kind="property", address="sample"), explicit=True)
        self.assertEqual(
            [x.args[2] for x in get.call_args_list],
            [
                "https://api.whitepages.com/v2/" + p
                for p in ("phone", "person", "property")
            ],
        )
        self.assertEqual(get.call_args.kwargs["headers"]["X-Api-Key"], marker)
        self.assertEqual(self.hub.sync(WP, q, explicit=True)["hits"], 1)
        with closing(connect(self.db)) as c:
            raw = c.execute("SELECT raw_payload FROM mt_records LIMIT 1").fetchone()[0]
            self.assertEqual(json.loads(raw)["fields"]["phone"], "+14155550111")
            self.assertNotIn(marker, " ".join(c.iterdump()))
        self.opts[PLUGIN].update(
            enabled=True, base_url="https://example.org", api_key=marker
        )
        self.assertEqual(
            self.hub.sync(
                PLUGIN, dict(path="/search", params={"q": "sample"}), explicit=True
            )["records"],
            1,
        )
        with self.assertRaises(PortError):
            self.hub.sync(PLUGIN, dict(path="//example.org"), explicit=True)

    @patch("core.ports.Transport.request")
    def test_public_cache(self, get):
        samples = {
            SEC: {"name": "Sample Corp"},
            FACTS: {"entityName": "Issuer"},
            ACS: [["NAME", "state"], ["CA", "06"]],
            GOV: {"results": [{"slug": "data", "title": "Sample"}]},
            BEA: {
                "BEAAPI": {
                    "Results": {
                        "Data": [dict(GeoFips="06000", GeoName="CA", TimePeriod="2023")]
                    }
                }
            },
            BLS: dict(
                status="REQUEST_SUCCEEDED",
                Results={
                    "series": [
                        dict(seriesID="series", data=[dict(year="2023", period="M02")])
                    ]
                },
            ),
            BIZ: [dict(dos_id="1", current_entity_name="Test")],
        }
        for k, v in samples.items():
            if k in (ACS, BEA, GOV):
                self.opts[k]["api_key"] = "sample-key"
            get.return_value = json.dumps(v).encode()
            self.assertEqual(self.hub.sync(k)["records"], 1, k)
            self.assertEqual(self.hub.sync(k)["hits"], 1, k)
        get.return_value = b"observation_date,GDP\n2026-01-01,12.50\n"
        self.hub.sync(FRED)
        self.opts[FRED]["ttl_days"] = 0
        get.return_value = b"observation_date,GDP\n2026-01-01,45.25\n"
        self.hub.sync(FRED)
        with closing(connect(self.db)) as c:
            rows = catalog_page(c, FRED, "GDP")
            self.assertEqual(len(rows), 1)
            self.assertIn(
                "45.25",
                c.execute(
                    "SELECT raw_payload FROM mt_records WHERE source_name=?", (FRED,)
                ).fetchone()[0],
            )
            self.assertNotIn("sample-key", "".join(c.iterdump()))

    def test_geo(self):
        self.hub.sync(GEO, dict(zipcode="94109"))
        with closing(connect(self.db)) as c:
            self.assertTrue(geo_lookup(c, "94109-1234", "San Francisco", "ca", "415"))
            self.assertFalse(geo_lookup(c, "94109", "", "NY"))

    @patch("core.ports.requests.request")
    def test_backoff(self, request):
        stop = Mock()
        stop.wait.return_value = False
        stop.is_set.return_value = False
        t = Transport(dict(requests_per_minute=10, timeout_seconds=4, retries=1), stop)
        a, b = Mock(), Mock()
        a.status_code = 429
        a.headers = {"Retry-After": "9"}
        b.status_code = 200
        b.iter_content.return_value = [b"{}"]
        from contextlib import nullcontext

        request.side_effect = [nullcontext(a), nullcontext(b)]
        self.assertEqual(t.request("GET", "https://a.example.org/api"), b"{}")
        self.assertGreater(stop.wait.call_args.args[0], 8)
        self.assertFalse(request.call_args.kwargs["allow_redirects"])
