"""Unit tests for World Bank + Frankfurter + REST Countries normalization, scoring, fallback, and Zero-PII."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from typing import Any, Dict, List

from src.engine import MacroFxRadarEngine
from src.fetcher import EndpointBlockedError, JsonFetchResult
from src.models import RadarConfig, scrub_pii_text


def _fixed_now() -> datetime:
    return datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)


SAMPLE_WB_COUNTRIES: List[Any] = [
    {"page": 1, "pages": 1, "per_page": "100", "total": 4},
    [
        {
            "id": "USA",
            "iso2Code": "US",
            "name": "United States (contact analyst@example.org)",
            "region": {"id": "NAC", "value": "North America"},
            "incomeLevel": {"id": "HIC", "value": "High income"},
            "capitalCity": "Washington D.C.",
        },
        {
            "id": "DEU",
            "iso2Code": "DE",
            "name": "Germany",
            "region": {"id": "ECS", "value": "Europe & Central Asia"},
            "incomeLevel": {"id": "HIC", "value": "High income"},
            "capitalCity": "Berlin",
        },
        {
            "id": "JPN",
            "iso2Code": "JP",
            "name": "Japan",
            "region": {"id": "EAS", "value": "East Asia & Pacific"},
            "incomeLevel": {"id": "HIC", "value": "High income"},
            "capitalCity": "Tokyo",
        },
        {
            "id": "SGP",
            "iso2Code": "SG",
            "name": "Singapore",
            "region": {"id": "EAS", "value": "East Asia & Pacific"},
            "incomeLevel": {"id": "HIC", "value": "High income"},
            "capitalCity": "Singapore",
        },
    ],
]


def _wb_ind_payload(
    iso2: str,
    iso3: str,
    name: str,
    gdp: float,
    gdp_pc: float,
    ppp_pc: float,
    cpi: float,
    pop: float,
    net: float,
    rnd: float,
    trade: float,
) -> List[Any]:
    rows = [
        ("NY.GDP.MKTP.CD", "2025", gdp),
        ("NY.GDP.PCAP.CD", "2025", gdp_pc),
        ("NY.GDP.PCAP.PP.CD", "2025", ppp_pc),
        ("FP.CPI.TOTL.ZG", "2025", cpi),
        ("SP.POP.TOTL", "2025", pop),
        ("IT.NET.USER.ZS", "2024", net),
        ("GB.XPD.RSDV.GD.ZS", "2023", rnd),
        ("NE.TRD.GNFS.ZS", "2024", trade),
    ]
    return [
        {"page": 1, "pages": 1, "total": len(rows)},
        [
            {
                "indicator": {"id": code, "value": code},
                "country": {"id": iso2, "value": name},
                "countryiso3code": iso3,
                "date": yr,
                "value": val,
            }
            for code, yr, val in rows
        ],
    ]


SAMPLE_WB_INDICATORS: Dict[str, Any] = {
    "US": _wb_ind_payload("US", "USA", "United States", 30.77e12, 90026.5, 90026.5, 2.95, 341784857, 94.7, 3.45, 25.0),
    "DE": _wb_ind_payload("DE", "DEU", "Germany", 5.05e12, 60496.4, 72500.0, 2.17, 83491249, 93.5, 3.15, 78.5),
    "JP": _wb_ind_payload("JP", "JPN", "Japan", 4.44e12, 35951.0, 54000.0, 3.17, 123366734, 85.5, 3.44, 44.9),
    "SG": _wb_ind_payload("SG", "SGP", "Singapore", 0.60e12, 98814.0, 148000.0, 0.90, 6111175, 94.4, 1.81, 320.3),
}

SAMPLE_FX_LATEST: Dict[str, Any] = {
    "amount": 1.0,
    "base": "USD",
    "date": "2026-12-09",
    "rates": {"EUR": 0.91912, "JPY": 161.19, "SGD": 1.2926},
}

SAMPLE_FX_SERIES: Dict[str, Any] = {
    "amount": 1.0,
    "base": "USD",
    "start_date": "2026-11-10",
    "end_date": "2026-12-09",
    "rates": {
        "2026-11-10": {"EUR": 0.8950, "JPY": 158.10, "SGD": 1.2810},
        "2026-11-20": {"EUR": 0.9040, "JPY": 159.40, "SGD": 1.2860},
        "2026-12-01": {"EUR": 0.9120, "JPY": 160.50, "SGD": 1.2900},
        "2026-12-09": {"EUR": 0.91912, "JPY": 161.19, "SGD": 1.2926},
    },
}

SAMPLE_RESTCOUNTRIES_DEPRECATED: Dict[str, Any] = {
    "success": False,
    "data": None,
    "errors": [
        {
            "message": "This API version has been deprecated. Call +1-555-234-5678.",
            "code": "countries.version_deprecated",
        }
    ],
}


class _StubFetcher:
    def __init__(self, route_map: Dict[str, Any], fail_primary_fx: bool = False) -> None:
        self._route_map = route_map
        self._fail_primary_fx = fail_primary_fx

    def get_json_with_meta(self, url: str) -> JsonFetchResult:
        if self._fail_primary_fx and "api.frankfurter.dev" in url:
            raise EndpointBlockedError("Simulated primary Frankfurter outage (HTTP 403)")
        for prefix, payload in self._route_map.items():
            if url.startswith(prefix):
                return JsonFetchResult(status=200, data=payload, final_url=url, raw_bytes_len=512)
        raise AssertionError(f"Unexpected URL in stub fetcher: {url}")


def _build_default_routes() -> Dict[str, Any]:
    return {
        "https://restcountries.com/v3.1/alpha": SAMPLE_RESTCOUNTRIES_DEPRECATED,
        "https://api.worldbank.org/v2/country/US;DE;JP;SG": SAMPLE_WB_COUNTRIES,
        "https://api.worldbank.org/v2/country/US/indicator/": SAMPLE_WB_INDICATORS["US"],
        "https://api.worldbank.org/v2/country/DE/indicator/": SAMPLE_WB_INDICATORS["DE"],
        "https://api.worldbank.org/v2/country/JP/indicator/": SAMPLE_WB_INDICATORS["JP"],
        "https://api.worldbank.org/v2/country/SG/indicator/": SAMPLE_WB_INDICATORS["SG"],
        "https://api.frankfurter.dev/v1/latest": SAMPLE_FX_LATEST,
        "https://api.frankfurter.dev/v1/2026-": SAMPLE_FX_SERIES,
        "https://api.frankfurter.app/latest": SAMPLE_FX_LATEST,
        "https://api.frankfurter.app/2026-": SAMPLE_FX_SERIES,
    }


class EngineAndScoringTests(unittest.TestCase):
    def test_zero_pii_and_market_sizing_scoring_and_brief(self) -> None:
        engine = MacroFxRadarEngine(
            fetcher=_StubFetcher(_build_default_routes()),  # type: ignore[arg-type]
            now_fn=_fixed_now,
        )
        cfg = RadarConfig.from_input(
            {
                "countries": ["US", "DE", "JP", "SG"],
                "baseCurrency": "USD",
                "referenceSaasPriceUsd": 49.0,
                "includeRestCountries": True,
            }
        )
        res = engine.run(cfg)
        self.assertEqual(res.total_raw_scanned, 4)
        self.assertEqual(res.total_returned, 4)
        self.assertEqual(res.top_country_iso2, "US")
        self.assertGreater(res.top_score or 0.0, 80.0)
        self.assertEqual(
            res.feeds_status["restcountries_v3_1"]["status"],
            "deprecated_or_unavailable",
        )

        # Verify Zero-PII scrubbing across JSON & Markdown brief
        summary_text = str(res.to_summary_dict())
        self.assertNotIn("analyst@example.org", summary_text)
        self.assertNotIn("555-234-5678", summary_text)
        self.assertIn("[REDACTED_EMAIL]", summary_text)
        self.assertIn("MACRO_MARKET_BRIEF.md", res.markdown_brief)
        self.assertIn("FX-Adjusted Purchasing Power", res.markdown_brief)

        # Check FX-adjusted purchasing power calculations
        by_iso = {p.iso2: p for p in res.profiles}
        self.assertEqual(by_iso["US"].fx_stability_grade, "ANCHOR_BASE")
        self.assertEqual(by_iso["DE"].currency_code, "EUR")
        self.assertAlmostEqual(by_iso["DE"].fx_rate_vs_base or 0.0, 0.91912, places=4)
        self.assertIsNotNone(by_iso["DE"].fx_30d_annualized_vol_pct)
        self.assertIsNotNone(by_iso["SG"].suggested_localized_monthly_price_local)
        self.assertGreater(by_iso["US"].estimated_online_population or 0, 300_000_000)

    def test_frankfurter_app_fallback_and_filters(self) -> None:
        engine = MacroFxRadarEngine(
            fetcher=_StubFetcher(_build_default_routes(), fail_primary_fx=True),  # type: ignore[arg-type]
            now_fn=_fixed_now,
        )
        cfg = RadarConfig.from_input(
            {
                "countries": ["US", "DE", "JP", "SG"],
                "minScore": 70.0,
                "maxInflationPct": 3.0,
                "sortBy": "gdp_per_capita_desc",
            }
        )
        res = engine.run(cfg)
        self.assertEqual(
            res.feeds_status["frankfurter_fx_latest_fallback"]["status"], "ok"
        )
        # JP has CPI 3.17% > 3.0% so filtered out; SG has highest GDP/capita ($98.8k)
        returned_iso = [p.iso2 for p in res.profiles]
        self.assertNotIn("JP", returned_iso)
        self.assertEqual(returned_iso[0], "SG")

    def test_pii_text_scrubber_strips_tokens_and_contacts(self) -> None:
        synthetic_token = "sk-" + "proj-" + "1234567890" + "abcdefghijklmnop"
        raw = f"Reach bob.smith@corp.io or +1-415-555-0199 with {synthetic_token}"
        cleaned = scrub_pii_text(raw)
        self.assertNotIn("bob.smith@corp.io", cleaned)
        self.assertNotIn("415-555-0199", cleaned)
        self.assertNotIn("sk-proj-", cleaned)


if __name__ == "__main__":
    unittest.main()
