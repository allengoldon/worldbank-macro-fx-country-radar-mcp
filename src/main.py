"""Apify Actor and local CLI / MCP entrypoint for World Bank Macro + ECB FX Radar."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

from src.engine import MacroFxRadarEngine
from src.mcp_server import run_mcp_http, run_mcp_stdio
from src.models import DEFAULT_COUNTRIES, SUPPORTED_SORT_MODES, RadarConfig


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="worldbank-macro-fx-country-radar-mcp",
        description=(
            "Query strictly official unauthenticated World Bank (/v2/), ECB Frankfurter FX "
            "(/v1/latest & historical volatility with api.frankfurter.app fallback), and "
            "REST Countries (/v3.1/) JSON APIs to compute B2B SaaS International Market-Sizing "
            "& Macro Stability Scores (0-100), FX-adjusted purchasing power, and MACRO_MARKET_BRIEF.md."
        ),
    )
    parser.add_argument(
        "--countries",
        type=str,
        default=",".join(DEFAULT_COUNTRIES),
        help="Comma-separated ISO2/ISO3 country codes (e.g. 'US,DE,JP,SG').",
    )
    parser.add_argument(
        "--base-currency",
        type=str,
        default="USD",
        help="3-letter ECB FX base currency (e.g. 'USD', 'EUR').",
    )
    parser.add_argument(
        "--fx-lookback-days",
        type=int,
        default=30,
        help="ECB historical FX volatility lookback window in days (7-90).",
    )
    parser.add_argument(
        "--reference-saas-price-usd",
        type=float,
        default=49.0,
        help="Reference B2B SaaS monthly price in base currency for localized PPP suggestions.",
    )
    parser.add_argument(
        "--skip-rest-countries",
        action="store_true",
        help="Skip querying restcountries.com/v3.1/ and rely on World Bank + ISO catalog.",
    )
    parser.add_argument(
        "--min-score",
        type=float,
        default=0.0,
        help="Minimum Market-Sizing Score filter (0-100).",
    )
    parser.add_argument(
        "--min-internet-pct",
        type=float,
        default=0.0,
        help="Minimum internet penetration percentage filter (0-100).",
    )
    parser.add_argument(
        "--max-inflation-pct",
        type=float,
        default=0.0,
        help="Maximum CPI inflation percentage ceiling (0 = disabled).",
    )
    parser.add_argument(
        "--sort-by",
        choices=SUPPORTED_SORT_MODES,
        default="market_sizing_score_desc",
        help="Ranking sort order.",
    )
    parser.add_argument(
        "--max-results",
        type=int,
        default=20,
        help="Maximum normalized country profiles emitted (1-50).",
    )
    parser.add_argument(
        "--user-agent",
        type=str,
        default="",
        help="Optional descriptive User-Agent header.",
    )
    parser.add_argument(
        "--max-budget-usd",
        type=float,
        default=None,
        help="Optional finite PPE budget cap in USD.",
    )
    parser.add_argument(
        "--format",
        choices=("json", "markdown"),
        default="json",
        help="Stdout format for local CLI execution.",
    )
    parser.add_argument(
        "--output-json",
        type=str,
        default=None,
        help="Optional file path to write the full JSON report.",
    )
    parser.add_argument(
        "--output-md",
        type=str,
        default=None,
        help="Optional file path to write MACRO_MARKET_BRIEF.md.",
    )
    parser.add_argument(
        "--mcp",
        action="store_true",
        help="Run as a JSON-RPC 2.0 stdio Model Context Protocol (MCP) server.",
    )
    parser.add_argument(
        "--mcp-http",
        action="store_true",
        help="Run as a Hosted JSON-RPC 2.0 HTTP MCP server (default 127.0.0.1:8080).",
    )
    parser.add_argument(
        "--http-host",
        type=str,
        default="127.0.0.1",
        help="Bind host for --mcp-http mode.",
    )
    parser.add_argument(
        "--http-port",
        type=int,
        default=8080,
        help="Bind port for --mcp-http mode.",
    )
    return parser


def _config_from_cli_args(args: argparse.Namespace) -> RadarConfig:
    raw: Dict[str, Any] = {
        "countries": args.countries,
        "base_currency": args.base_currency,
        "fx_lookback_days": args.fx_lookback_days,
        "reference_saas_price_usd": args.reference_saas_price_usd,
        "include_rest_countries": not args.skip_rest_countries,
        "min_score": args.min_score,
        "min_internet_pct": args.min_internet_pct,
        "max_inflation_pct": args.max_inflation_pct,
        "sort_by": args.sort_by,
        "max_results": args.max_results,
        "user_agent": args.user_agent,
    }
    if args.max_budget_usd is not None:
        raw["max_budget_usd"] = args.max_budget_usd

    return RadarConfig.from_input(
        raw,
        env_max_charge_usd=os.environ.get("ACTOR_MAX_TOTAL_CHARGE_USD"),
        env_user_agent=os.environ.get("MACRO_FX_RADAR_USER_AGENT"),
    )


def run_cli(
    argv: Optional[Sequence[str]] = None,
    engine: Optional[MacroFxRadarEngine] = None,
) -> int:
    """Execute the standalone CLI, stdio MCP server, or HTTP MCP server."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.mcp:
        return run_mcp_stdio(engine=engine)
    if args.mcp_http:
        return run_mcp_http(host=args.http_host, port=args.http_port, engine=engine)

    config = _config_from_cli_args(args)
    active_engine = engine or MacroFxRadarEngine()
    result = active_engine.run(config)
    summary = result.to_summary_dict()

    if args.output_json:
        out_json = Path(args.output_json)
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(
            json.dumps(summary, indent=2, ensure_ascii=True) + "\n",
            encoding="utf-8",
        )

    if args.output_md:
        out_md = Path(args.output_md)
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text(result.markdown_brief, encoding="utf-8")

    if args.format == "markdown":
        sys.stdout.write(result.markdown_brief)
    else:
        sys.stdout.write(json.dumps(summary, indent=2, ensure_ascii=True) + "\n")
    sys.stdout.flush()
    return 0


async def run_apify_actor() -> None:
    """Run inside the Apify platform runtime (Batch Actor or Standby Hosted MCP)."""
    from apify import Actor  # type: ignore[import-not-found]

    async with Actor:
        if os.environ.get("APIFY_META_ORIGIN", "").strip().upper() == "STANDBY":
            standby_port = int(os.environ.get("ACTOR_STANDBY_PORT", "8080"))
            Actor.log.info(
                f"Starting World Bank Macro + ECB FX Radar Hosted MCP HTTP server on 0.0.0.0:{standby_port}"
            )
            await asyncio.to_thread(
                run_mcp_http, "0.0.0.0", standby_port, MacroFxRadarEngine()
            )
            return

        raw_input = await Actor.get_input() or {}
        config = RadarConfig.from_input(
            raw_input,
            env_max_charge_usd=os.environ.get("ACTOR_MAX_TOTAL_CHARGE_USD"),
            env_user_agent=os.environ.get("MACRO_FX_RADAR_USER_AGENT"),
        )
        engine = MacroFxRadarEngine()
        result = await asyncio.to_thread(engine.run, config)

        charge_fn = getattr(Actor, "charge", None)
        if callable(charge_fn):
            for event_name, count in result.billing.get("events", {}).items():
                if count > 0:
                    try:
                        await charge_fn(event_name=event_name, count=int(count))
                    except Exception as exc:  # pragma: no cover - platform SDK fallback
                        Actor.log.warning(
                            f"PPE charge warning for {event_name} x{count}: {exc}"
                        )

        dataset_items = result.dataset_items()
        if dataset_items:
            await Actor.push_data(dataset_items)

        await Actor.set_value("OUTPUT", result.to_summary_dict())
        await Actor.set_value(
            "MACRO_MARKET_BRIEF.md",
            result.markdown_brief,
            content_type="text/markdown",
        )
        Actor.log.info(
            f"Completed World Bank Macro + ECB FX Radar run: scanned={result.total_raw_scanned}, "
            f"returned={result.total_returned}, total_usd={result.billing.get('total_usd')}"
        )


def _should_use_apify_runtime(argv: Sequence[str]) -> bool:
    if argv:
        return False
    if os.environ.get("APIFY_IS_AT_HOME", "").strip().lower() in ("1", "true", "yes"):
        return True
    try:
        import apify  # noqa: F401  # type: ignore[import-not-found]
    except ImportError:
        return False
    return bool(os.environ.get("APIFY_DEFAULT_KEY_VALUE_STORE_ID"))


def main(argv: Optional[Sequence[str]] = None) -> int:
    effective_argv = list(sys.argv[1:] if argv is None else argv)
    if _should_use_apify_runtime(effective_argv):
        asyncio.run(run_apify_actor())
        return 0
    return run_cli(effective_argv)


if __name__ == "__main__":
    raise SystemExit(main())
