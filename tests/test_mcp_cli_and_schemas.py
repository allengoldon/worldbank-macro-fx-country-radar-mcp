"""Unit tests for MCP stdio/HTTP server, CLI, and Apify schema contracts."""

from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from src.engine import MacroFxRadarEngine
from src.main import run_cli
from src.mcp_server import MacroFxRadarMcpServer, make_mcp_http_server
from tests.test_engine_and_scoring import _StubFetcher, _build_default_routes, _fixed_now

PACKAGE_ROOT = Path(__file__).resolve().parent.parent


class McpCliAndSchemaTests(unittest.TestCase):
    def _stub_engine(self) -> MacroFxRadarEngine:
        return MacroFxRadarEngine(
            fetcher=_StubFetcher(_build_default_routes()),  # type: ignore[arg-type]
            now_fn=_fixed_now,
        )

    def test_mcp_stdio_protocol_and_all_tools(self) -> None:
        server = MacroFxRadarMcpServer(engine=self._stub_engine())
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "resources/list", "params": {}},
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "resources/read",
                "params": {"uri": "macro-radar://pricing"},
            },
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "analyze_country_macro_markets",
                    "arguments": {"countries": ["US", "DE", "JP", "SG"]},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "get_ecb_fx_rates_and_volatility",
                    "arguments": {
                        "base_currency": "USD",
                        "currencies": ["EUR", "JPY", "SGD"],
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "name": "get_macro_market_brief",
                    "arguments": {"countries": ["US", "DE", "JP", "SG"]},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {"name": "list_macro_radar_sources", "arguments": {}},
            },
        ]
        stdin = io.StringIO("\n".join(json.dumps(r) for r in requests) + "\n")
        stdout = io.StringIO()
        server.serve_stdio(stdin=stdin, stdout=stdout)

        responses = [json.loads(line) for line in stdout.getvalue().strip().splitlines()]
        self.assertEqual(len(responses), 8)
        self.assertEqual(
            responses[0]["result"]["serverInfo"]["name"],
            "worldbank-macro-fx-country-radar-mcp",
        )
        tool_names = [t["name"] for t in responses[1]["result"]["tools"]]
        self.assertEqual(
            tool_names,
            [
                "analyze_country_macro_markets",
                "get_country_macro_profile",
                "get_ecb_fx_rates_and_volatility",
                "get_macro_market_brief",
                "list_macro_radar_sources",
            ],
        )

        pricing = json.loads(responses[3]["result"]["contents"][0]["text"])
        self.assertEqual(pricing["pricingModel"], "PAY_PER_EVENT")

        analyzed = responses[4]["result"]["structuredContent"]
        self.assertEqual(analyzed["total_returned"], 4)

        fx_snap = responses[5]["result"]["structuredContent"]
        self.assertAlmostEqual(
            fx_snap["fx_rates"]["EUR"]["fx_rate_vs_base"], 0.91912, places=4
        )

        brief_text = responses[6]["result"]["content"][0]["text"]
        self.assertIn("MACRO_MARKET_BRIEF.md", brief_text)

        catalog = responses[7]["result"]["structuredContent"]
        self.assertEqual(len(catalog["official_apis"]), 3)

    def test_mcp_http_server_health_and_rpc(self) -> None:
        httpd = make_mcp_http_server(host="127.0.0.1", port=0, engine=self._stub_engine())
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as resp:
                health = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(health["status"], "ok")
                self.assertEqual(
                    health["server"], "worldbank-macro-fx-country-radar-mcp"
                )

            payload = json.dumps(
                {"jsonrpc": "2.0", "id": 11, "method": "tools/list", "params": {}}
            ).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/mcp",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                rpc = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(len(rpc["result"]["tools"]), 5)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_cli_exports_json_and_markdown(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_json = Path(tmpdir) / "macro_fx.json"
            out_md = Path(tmpdir) / "MACRO_MARKET_BRIEF.md"
            rc = run_cli(
                [
                    "--countries",
                    "US,DE,JP,SG",
                    "--output-json",
                    str(out_json),
                    "--output-md",
                    str(out_md),
                    "--format",
                    "markdown",
                ],
                engine=self._stub_engine(),
            )
            self.assertEqual(rc, 0)
            self.assertTrue(out_json.is_file())
            self.assertTrue(out_md.is_file())
            parsed = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(parsed["total_returned"], 4)
            self.assertIn(
                "MACRO_MARKET_BRIEF.md", out_md.read_text(encoding="utf-8")
            )

    def test_apify_schemas_and_packaging_contracts(self) -> None:
        actor_json = json.loads(
            (PACKAGE_ROOT / ".actor" / "actor.json").read_text(encoding="utf-8")
        )
        self.assertEqual(actor_json["name"], "worldbank-macro-fx-country-radar-mcp")
        self.assertEqual(actor_json["actorSpecification"], 1)

        # CRITICAL: dataset_schema.json must set "fields": {} so Apify Cloud Build passes
        dataset_schema = json.loads(
            (PACKAGE_ROOT / ".actor" / "dataset_schema.json").read_text(encoding="utf-8")
        )
        self.assertEqual(dataset_schema["fields"], {})

        output_schema = json.loads(
            (PACKAGE_ROOT / ".actor" / "output_schema.json").read_text(encoding="utf-8")
        )
        self.assertIn(
            "MACRO_MARKET_BRIEF.md",
            output_schema["properties"]["brief"]["template"],
        )

        pyproject = (PACKAGE_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn("[project.scripts]", pyproject)
        self.assertIn("worldbank-macro-fx-country-radar-mcp", pyproject)

        glama = json.loads((PACKAGE_ROOT / "glama.json").read_text(encoding="utf-8"))
        self.assertIn("allengoldon", glama["maintainers"])


if __name__ == "__main__":
    unittest.main()
