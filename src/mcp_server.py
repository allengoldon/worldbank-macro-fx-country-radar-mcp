"""Hosted HTTP and JSON-RPC 2.0 stdio MCP Server for World Bank Macro + ECB FX Radar."""

from __future__ import annotations

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, IO, List, Mapping, Optional

from src import __version__
from src.billing import get_pricing_plan_dict
from src.engine import MacroFxRadarEngine
from src.models import (
    RadarConfig,
    normalize_countries,
    normalize_currency_code,
    parse_optional_budget_usd,
)
from src.sources import get_supported_sources_catalog

MCP_PROTOCOL_VERSION: str = "2024-11-05"
PACKAGE_ROOT: Path = Path(__file__).resolve().parent.parent


def _load_pricing_plan() -> Dict[str, Any]:
    plan_path = PACKAGE_ROOT / ".actor" / "pay_per_event_plan.json"
    if plan_path.is_file():
        return json.loads(plan_path.read_text(encoding="utf-8"))
    return get_pricing_plan_dict()


TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "name": "analyze_country_macro_markets",
        "description": (
            "Query official unauthenticated World Bank (/v2/), ECB Frankfurter FX (/v1/latest & "
            "volatility with api.frankfurter.app fallback), and REST Countries (/v3.1/) APIs with "
            "DNS-pinned HTTPS SSRF protection and Zero-PII scrubbing. Computes B2B SaaS International "
            "Market-Sizing & Macro Stability Scores (0-100) and FX-adjusted purchasing power parity."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "countries": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "ISO2/ISO3 country codes (e.g., ['US', 'DE', 'JP', 'SG']).",
                },
                "base_currency": {
                    "type": "string",
                    "default": "USD",
                    "description": "3-letter ECB FX anchor currency (e.g., 'USD', 'EUR').",
                },
                "fx_lookback_days": {"type": "integer", "default": 30},
                "reference_saas_price_usd": {"type": "number", "default": 49.0},
                "include_rest_countries": {"type": "boolean", "default": True},
                "min_score": {"type": "number", "default": 0.0},
                "min_internet_pct": {"type": "number", "default": 0.0},
                "max_inflation_pct": {"type": "number", "default": 0.0},
                "sort_by": {
                    "type": "string",
                    "default": "market_sizing_score_desc",
                    "description": "market_sizing_score_desc, gdp_desc, gdp_per_capita_desc, online_tam_desc, or fx_stability_asc.",
                },
                "max_results": {"type": "integer", "default": 20},
                "max_budget_usd": {"type": "number"},
            },
        },
    },
    {
        "name": "get_country_macro_profile",
        "description": (
            "Fetch a single country's official World Bank macro profile (GDP, GDP/capita, PPP GDP/capita, "
            "CPI inflation, population, internet penetration, R&D % GDP, trade openness % GDP), ECB FX "
            "rate & 30d annualized volatility, 0-100 B2B SaaS score, and localized pricing suggestion."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "country": {
                    "type": "string",
                    "description": "ISO2 or ISO3 country code (e.g., 'SG', 'DE', 'US', 'JP').",
                },
                "base_currency": {"type": "string", "default": "USD"},
                "reference_saas_price_usd": {"type": "number", "default": 49.0},
                "include_rest_countries": {"type": "boolean", "default": True},
                "max_budget_usd": {"type": "number"},
            },
            "required": ["country"],
        },
    },
    {
        "name": "get_ecb_fx_rates_and_volatility",
        "description": (
            "Fetch latest ECB reference FX rates, 30-day % change, and annualized FX volatility via "
            "Frankfurter (api.frankfurter.dev with api.frankfurter.app fallback)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "base_currency": {"type": "string", "default": "USD"},
                "currencies": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Target ISO 4217 currency codes (e.g., ['EUR', 'JPY', 'SGD', 'GBP']).",
                },
                "lookback_days": {"type": "integer", "default": 30},
                "max_budget_usd": {"type": "number"},
            },
        },
    },
    {
        "name": "get_macro_market_brief",
        "description": (
            "Generate MACRO_MARKET_BRIEF.md executive Markdown report ranking international SaaS "
            "expansion markets by 0-100 score alongside FX-adjusted purchasing power & localized pricing."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "countries": {"type": "array", "items": {"type": "string"}},
                "base_currency": {"type": "string", "default": "USD"},
                "fx_lookback_days": {"type": "integer", "default": 30},
                "reference_saas_price_usd": {"type": "number", "default": 49.0},
                "include_rest_countries": {"type": "boolean", "default": True},
                "sort_by": {"type": "string", "default": "market_sizing_score_desc"},
                "max_results": {"type": "integer", "default": 15},
            },
        },
    },
    {
        "name": "list_macro_radar_sources",
        "description": (
            "List official World Bank, Frankfurter ECB FX, and REST Countries endpoints, "
            "DNS-pinned HTTPS SSRF allowlist rules, 0-100 scoring pillars, and Apify PPE rates."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
]


RESOURCE_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "uri": "macro-radar://sources",
        "name": "Official World Bank, ECB Frankfurter & REST Countries Endpoints",
        "description": "Allowlisted endpoints, DNS-pinned SSRF controls, Zero-PII controls, and scoring pillars.",
        "mimeType": "application/json",
    },
    {
        "uri": "macro-radar://pricing",
        "name": "Pay-Per-Event Pricing Plan",
        "description": "Apify Pay-Per-Event (PPE) event definitions and USD rates.",
        "mimeType": "application/json",
    },
]


class MacroFxRadarMcpServer:
    """Stateless JSON-RPC 2.0 MCP Server wrapping MacroFxRadarEngine (stdio + HTTP)."""

    def __init__(self, engine: Optional[MacroFxRadarEngine] = None) -> None:
        self._engine = engine or MacroFxRadarEngine()

    def handle_request(self, request: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
        if not isinstance(request, Mapping):
            return self._error(None, -32600, "Invalid Request: expected JSON object.")

        req_id = request.get("id")
        method = request.get("method")
        params = request.get("params") if isinstance(request.get("params"), Mapping) else {}

        if not isinstance(method, str) or not method:
            return self._error(req_id, -32600, "Invalid Request: missing method.")

        if method.startswith("notifications/"):
            return None

        if method == "initialize":
            return self._result(
                req_id,
                {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                    },
                    "serverInfo": {
                        "name": "worldbank-macro-fx-country-radar-mcp",
                        "version": __version__,
                    },
                },
            )

        if method == "ping":
            return self._result(req_id, {})

        if method == "tools/list":
            return self._result(req_id, {"tools": TOOL_DEFINITIONS})

        if method == "tools/call":
            return self._handle_tool_call(req_id, params)

        if method == "resources/list":
            return self._result(req_id, {"resources": RESOURCE_DEFINITIONS})

        if method == "resources/read":
            return self._handle_resource_read(req_id, params)

        return self._error(req_id, -32601, f"Method not found: {method}")

    def _handle_tool_call(
        self, req_id: Any, params: Mapping[str, Any]
    ) -> Dict[str, Any]:
        tool_name = str(params.get("name") or "").strip()
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, Mapping):
            return self._error(req_id, -32602, "Tool arguments must be a JSON object.")

        env_ua = os.environ.get("MACRO_FX_RADAR_USER_AGENT")

        if tool_name == "list_macro_radar_sources":
            return self._tool_ok(req_id, get_supported_sources_catalog())

        if tool_name == "analyze_country_macro_markets":
            config = RadarConfig.from_input(arguments, env_user_agent=env_ua)
            result = self._engine.run(config)
            return self._tool_ok(req_id, result.to_summary_dict())

        if tool_name == "get_country_macro_profile":
            country_raw = str(arguments.get("country") or "").strip()
            if not country_raw:
                return self._error(req_id, -32602, "Missing required argument: country.")
            normalized = normalize_countries([country_raw])
            merged = dict(arguments)
            merged["countries"] = [normalized[0]]
            merged["max_results"] = 1
            config = RadarConfig.from_input(merged, env_user_agent=env_ua)
            result = self._engine.run(config)
            return self._tool_ok(req_id, result.to_summary_dict())

        if tool_name == "get_ecb_fx_rates_and_volatility":
            base_cur = normalize_currency_code(
                arguments.get("base_currency", arguments.get("baseCurrency", "USD")),
                "USD",
            )
            currencies = arguments.get("currencies") or ["EUR", "JPY", "SGD", "GBP", "CAD", "AUD"]
            if isinstance(currencies, str):
                currencies = [c.strip() for c in currencies.split(",") if c.strip()]
            lookback = int(arguments.get("lookback_days", arguments.get("fxLookbackDays", 30)) or 30)
            budget_usd = parse_optional_budget_usd(
                arguments.get("max_budget_usd", arguments.get("maxBudgetUsd"))
            )
            payload = self._engine.get_fx_snapshot(
                base_currency=base_cur,
                currencies=list(currencies),
                lookback_days=lookback,
                max_budget_usd=budget_usd,
                user_agent=env_ua or "",
            )
            return self._tool_ok(req_id, payload)

        if tool_name == "get_macro_market_brief":
            config = RadarConfig.from_input(arguments, env_user_agent=env_ua)
            result = self._engine.run(config)
            return self._result(
                req_id,
                {
                    "content": [{"type": "text", "text": result.markdown_brief}],
                    "structuredContent": {
                        "run_timestamp": result.run_timestamp,
                        "total_returned": result.total_returned,
                        "billing": result.billing,
                        "markdown_brief": result.markdown_brief,
                    },
                    "isError": False,
                },
            )

        return self._error(req_id, -32602, f"Unknown tool: {tool_name}")

    def _tool_ok(self, req_id: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
        return self._result(
            req_id,
            {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(payload, indent=2, ensure_ascii=True),
                    }
                ],
                "structuredContent": payload,
                "isError": False,
            },
        )

    def _handle_resource_read(
        self, req_id: Any, params: Mapping[str, Any]
    ) -> Dict[str, Any]:
        uri = str(params.get("uri") or "").strip()
        if uri == "macro-radar://sources":
            text = json.dumps(
                get_supported_sources_catalog(), indent=2, ensure_ascii=True
            )
            return self._result(
                req_id,
                {"contents": [{"uri": uri, "mimeType": "application/json", "text": text}]},
            )
        if uri == "macro-radar://pricing":
            text = json.dumps(_load_pricing_plan(), indent=2, ensure_ascii=True)
            return self._result(
                req_id,
                {"contents": [{"uri": uri, "mimeType": "application/json", "text": text}]},
            )
        return self._error(req_id, -32602, f"Unknown resource URI: {uri}")

    def serve_stdio(
        self,
        stdin: Optional[IO[str]] = None,
        stdout: Optional[IO[str]] = None,
    ) -> None:
        in_stream = stdin or sys.stdin
        out_stream = stdout or sys.stdout

        for raw_line in in_stream:
            line = raw_line.strip()
            if not line:
                continue
            try:
                request = json.loads(line)
            except json.JSONDecodeError as exc:
                resp = self._error(None, -32700, f"Parse error: {exc}")
                out_stream.write(json.dumps(resp, ensure_ascii=True) + "\n")
                out_stream.flush()
                continue

            response = self.handle_request(request)
            if response is not None:
                out_stream.write(json.dumps(response, ensure_ascii=True) + "\n")
                out_stream.flush()

    @staticmethod
    def _result(req_id: Any, result: Dict[str, Any]) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    @staticmethod
    def _error(req_id: Any, code: int, message: str) -> Dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": code, "message": message},
        }


def make_mcp_http_server(
    host: str = "127.0.0.1",
    port: int = 8080,
    engine: Optional[MacroFxRadarEngine] = None,
) -> ThreadingHTTPServer:
    """Create a Hosted/Streamable JSON-RPC 2.0 HTTP server wrapping MacroFxRadarMcpServer."""
    mcp = MacroFxRadarMcpServer(engine=engine)

    class _McpHttpHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, status: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=True).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            if self.path in ("/", "/health", "/healthz"):
                self._send_json(
                    200,
                    {
                        "status": "ok",
                        "server": "worldbank-macro-fx-country-radar-mcp",
                        "version": __version__,
                        "mcp_endpoint": "/mcp",
                    },
                )
                return
            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path not in ("/mcp", "/"):
                self._send_json(404, {"error": "Not found"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json(400, {"error": "Invalid Content-Length"})
                return
            if length <= 0 or length > 1_048_576:
                self._send_json(400, {"error": "Invalid request body size"})
                return
            raw = self.rfile.read(length)
            try:
                req_obj = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send_json(
                    400,
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32700, "message": f"Parse error: {exc}"},
                    },
                )
                return
            resp = mcp.handle_request(req_obj)
            if resp is None:
                self.send_response(204)
                self.end_headers()
                return
            self._send_json(200, resp)

    return ThreadingHTTPServer((host, port), _McpHttpHandler)


def run_mcp_stdio(engine: Optional[MacroFxRadarEngine] = None) -> int:
    server = MacroFxRadarMcpServer(engine=engine)
    server.serve_stdio()
    return 0


def run_mcp_http(
    host: str = "127.0.0.1",
    port: int = 8080,
    engine: Optional[MacroFxRadarEngine] = None,
) -> int:
    httpd = make_mcp_http_server(host=host, port=port, engine=engine)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0
