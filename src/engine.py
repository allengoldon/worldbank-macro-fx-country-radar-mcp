"""Core execution engine for World Bank Macro + ECB FX Country Radar."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from src.billing import (
    EVENT_ACTOR_START,
    EVENT_COUNTRY_PROFILE_EMITTED,
    EVENT_MACRO_API_QUERY,
    BillingLedger,
)
from src.fetcher import (
    EndpointBlockedError,
    FetchError,
    HttpNotFoundError,
    RateLimitError,
    SSRFBlockedError,
    SafeMacroFxFetcher,
)
from src.models import (
    ISO_COUNTRY_CATALOG,
    CountryMacroFxProfile,
    RadarConfig,
    normalize_countries,
    normalize_currency_code,
    scrub_pii_dict,
    scrub_pii_text,
)
from src.scoring import (
    filter_and_sort_profiles,
    render_macro_market_brief_markdown,
    score_country_profile,
)
from src.sources import (
    build_country_profile,
    build_frankfurter_latest_url,
    build_frankfurter_timeseries_url,
    build_restcountries_alpha_url,
    build_worldbank_countries_url,
    build_worldbank_indicators_url,
    compute_fx_metrics,
    parse_restcountries_metadata,
    parse_worldbank_country_metadata,
    parse_worldbank_indicators,
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class MacroFxRadarResult:
    """Complete structured output from a MacroFxRadarEngine run."""

    run_timestamp: str
    countries_requested: List[str]
    base_currency: str
    fx_lookback_days: int
    reference_saas_price_usd: float
    feeds_status: Dict[str, Any]
    total_raw_scanned: int
    total_returned: int
    tier_counts: Dict[str, int]
    average_score: float
    top_country_iso2: Optional[str]
    top_score: Optional[float]
    fx_rates_summary: Dict[str, Any]
    profiles: List[CountryMacroFxProfile]
    billing: Dict[str, Any]
    markdown_brief: str
    warnings: List[str] = field(default_factory=list)

    def dataset_items(self) -> List[Dict[str, Any]]:
        return [item.to_dict() for item in self.profiles]

    def to_summary_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "run_timestamp": self.run_timestamp,
            "countries_requested": self.countries_requested,
            "base_currency": self.base_currency,
            "fx_lookback_days": self.fx_lookback_days,
            "reference_saas_price_usd": self.reference_saas_price_usd,
            "feeds_status": self.feeds_status,
            "total_raw_scanned": self.total_raw_scanned,
            "total_returned": self.total_returned,
            "tier_counts": self.tier_counts,
            "average_score": self.average_score,
            "top_country_iso2": self.top_country_iso2,
            "top_score": self.top_score,
            "fx_rates_summary": self.fx_rates_summary,
            "warnings": self.warnings,
            "billing": self.billing,
            "profiles": self.dataset_items(),
        }
        return scrub_pii_dict(payload)


class MacroFxRadarEngine:
    """Orchestrates SSRF-safe World Bank + ECB Frankfurter + REST Countries querying & scoring."""

    def __init__(
        self,
        fetcher: Optional[SafeMacroFxFetcher] = None,
        now_fn: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._fetcher = fetcher
        self._now_fn = now_fn

    def _get_fetcher(self, config: RadarConfig) -> SafeMacroFxFetcher:
        if self._fetcher is not None:
            return self._fetcher
        return SafeMacroFxFetcher(user_agent=config.user_agent)

    def _query_json_safe(
        self,
        fetcher: SafeMacroFxFetcher,
        url: str,
        feed_key: str,
        feeds_status: Dict[str, Any],
        warnings: List[str],
    ) -> Optional[Any]:
        try:
            res = fetcher.get_json_with_meta(url)
            feeds_status[feed_key] = {
                "status": "ok",
                "http_status": res.status,
                "url": res.final_url or url,
                "bytes": res.raw_bytes_len,
            }
            return res.data
        except SSRFBlockedError as exc:
            msg = scrub_pii_text(f"{feed_key} blocked by SSRF allowlist: {exc}")
            feeds_status[feed_key] = {"status": "ssrf_blocked", "error": msg}
            warnings.append(msg)
        except EndpointBlockedError as exc:
            msg = scrub_pii_text(f"{feed_key} unavailable without bypass: {exc}")
            feeds_status[feed_key] = {"status": "blocked_no_bypass", "error": msg}
            warnings.append(msg)
        except RateLimitError as exc:
            msg = scrub_pii_text(f"{feed_key} rate limited (HTTP 429): {exc}")
            feeds_status[feed_key] = {"status": "rate_limited", "error": msg}
            warnings.append(msg)
        except HttpNotFoundError as exc:
            msg = scrub_pii_text(f"{feed_key} not found (HTTP 404): {exc}")
            feeds_status[feed_key] = {"status": "not_found", "error": msg}
            warnings.append(msg)
        except FetchError as exc:
            msg = scrub_pii_text(f"{feed_key} fetch error: {exc}")
            feeds_status[feed_key] = {"status": "error", "error": msg}
            warnings.append(msg)
        return None

    def _fetch_frankfurter_with_fallback(
        self,
        fetcher: SafeMacroFxFetcher,
        ledger: BillingLedger,
        primary_url: str,
        fallback_url: str,
        feed_key: str,
        feeds_status: Dict[str, Any],
        warnings: List[str],
    ) -> Optional[Dict[str, Any]]:
        if not ledger.charge(EVENT_MACRO_API_QUERY, 1):
            warnings.append(f"Soft budget cap reached prior to {feed_key}.")
            return None
        data = self._query_json_safe(fetcher, primary_url, feed_key, feeds_status, warnings)
        if isinstance(data, dict) and "rates" in data:
            return data

        if not ledger.charge(EVENT_MACRO_API_QUERY, 1):
            warnings.append(f"Soft budget cap reached prior to {feed_key}_fallback.")
            return None
        fb_data = self._query_json_safe(
            fetcher, fallback_url, f"{feed_key}_fallback", feeds_status, warnings
        )
        if isinstance(fb_data, dict) and "rates" in fb_data:
            return fb_data
        return None

    def run(self, config: RadarConfig) -> MacroFxRadarResult:
        now = self._now_fn()
        run_ts = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        ledger = BillingLedger(max_budget_usd=config.max_budget_usd)
        fetcher = self._get_fetcher(config)
        feeds_status: Dict[str, Any] = {}
        warnings: List[str] = []

        if not ledger.charge(EVENT_ACTOR_START, 1):
            warnings.append("Soft budget cap reached prior to actor-start.")
            return self._empty_result(run_ts, config, feeds_status, ledger, warnings)

        # 1. Optional REST Countries enrichment (graceful deprecation / error handling)
        rc_meta_by_iso2: Dict[str, Dict[str, Any]] = {}
        if config.include_rest_countries:
            if ledger.charge(EVENT_MACRO_API_QUERY, 1):
                rc_url = build_restcountries_alpha_url(config.countries)
                rc_raw = self._query_json_safe(
                    fetcher, rc_url, "restcountries_v3_1", feeds_status, warnings
                )
                if rc_raw is not None:
                    rc_meta_by_iso2, rc_err = parse_restcountries_metadata(rc_raw)
                    if rc_err:
                        feeds_status["restcountries_v3_1"] = {
                            "status": "deprecated_or_unavailable",
                            "detail": rc_err,
                        }
                        warnings.append(
                            f"REST Countries v3.1 graceful fallback activated: {rc_err}"
                        )
            else:
                warnings.append("Soft budget cap reached prior to restcountries_v3_1.")

        # 2. World Bank country directory metadata
        wb_meta_by_iso2: Dict[str, Dict[str, Any]] = {}
        if ledger.charge(EVENT_MACRO_API_QUERY, 1):
            wb_countries_url = build_worldbank_countries_url(config.countries)
            wb_countries_raw = self._query_json_safe(
                fetcher, wb_countries_url, "worldbank_countries", feeds_status, warnings
            )
            if wb_countries_raw is not None:
                wb_meta_by_iso2 = parse_worldbank_country_metadata(wb_countries_raw)
        else:
            warnings.append("Soft budget cap reached prior to worldbank_countries.")

        # Collect target currency symbols across requested countries (+ USD if base != USD)
        target_currencies: List[str] = []
        for iso2 in config.countries:
            cur = ""
            if iso2 in rc_meta_by_iso2:
                cur = str(rc_meta_by_iso2[iso2].get("currency_code") or "")
            if not cur and iso2 in ISO_COUNTRY_CATALOG:
                cur = ISO_COUNTRY_CATALOG[iso2][2]
            if cur and cur not in target_currencies:
                target_currencies.append(cur)
        if config.base_currency != "USD" and "USD" not in target_currencies:
            target_currencies.append("USD")

        # 3. ECB FX Latest + Historical Volatility via Frankfurter (.dev -> .app fallback)
        latest_fx = self._fetch_frankfurter_with_fallback(
            fetcher,
            ledger,
            build_frankfurter_latest_url(config.base_currency, target_currencies, False),
            build_frankfurter_latest_url(config.base_currency, target_currencies, True),
            "frankfurter_fx_latest",
            feeds_status,
            warnings,
        )
        series_fx = self._fetch_frankfurter_with_fallback(
            fetcher,
            ledger,
            build_frankfurter_timeseries_url(
                config.base_currency,
                target_currencies,
                now.date(),
                config.fx_lookback_days,
                False,
            ),
            build_frankfurter_timeseries_url(
                config.base_currency,
                target_currencies,
                now.date(),
                config.fx_lookback_days,
                True,
            ),
            "frankfurter_fx_timeseries",
            feeds_status,
            warnings,
        )
        fx_metrics_by_cur = compute_fx_metrics(
            latest_fx, series_fx, config.base_currency, target_currencies
        )

        usd_to_base_rate = 1.0
        if config.base_currency != "USD":
            usd_rate_info = fx_metrics_by_cur.get("USD", {})
            base_per_usd = usd_rate_info.get("fx_rate_vs_base")
            if isinstance(base_per_usd, (int, float)) and base_per_usd > 0:
                # latest FX gives 1 base_currency = base_per_usd USD -> 1 USD = 1/base_per_usd base_currency
                usd_to_base_rate = 1.0 / float(base_per_usd)

        # 4. World Bank batch indicator queries per country
        raw_profiles: List[CountryMacroFxProfile] = []
        for iso2 in config.countries:
            if not ledger.charge(EVENT_MACRO_API_QUERY, 1):
                warnings.append(
                    f"Soft budget cap reached during World Bank indicator batch for {iso2}."
                )
                break
            ind_url = build_worldbank_indicators_url(iso2, mrv=5)
            ind_raw = self._query_json_safe(
                fetcher,
                ind_url,
                f"worldbank_indicators_{iso2}",
                feeds_status,
                warnings,
            )
            wb_vals, wb_years = parse_worldbank_indicators(ind_raw)

            sources_used: List[str] = []
            if ind_raw is not None or iso2 in wb_meta_by_iso2:
                sources_used.append("worldbank_v2")
            if iso2 in rc_meta_by_iso2:
                sources_used.append("restcountries_v3.1")
            cur_code = (
                rc_meta_by_iso2.get(iso2, {}).get("currency_code")
                or (ISO_COUNTRY_CATALOG[iso2][2] if iso2 in ISO_COUNTRY_CATALOG else "")
            )
            if cur_code and fx_metrics_by_cur.get(cur_code, {}).get("fx_rate_vs_base") is not None:
                sources_used.append("frankfurter_ecb_fx")

            profile = build_country_profile(
                iso2=iso2,
                wb_meta=wb_meta_by_iso2.get(iso2),
                wb_indicators=wb_vals,
                wb_years=wb_years,
                rc_meta=rc_meta_by_iso2.get(iso2),
                fx_metrics=fx_metrics_by_cur,
                base_currency=config.base_currency,
                source_feeds=sources_used,
            )
            score_country_profile(
                profile,
                reference_saas_price_usd=config.reference_saas_price_usd,
                usd_to_base_rate=usd_to_base_rate,
            )
            raw_profiles.append(profile)

        ranked = filter_and_sort_profiles(raw_profiles, config)
        emitted: List[CountryMacroFxProfile] = []
        for prof in ranked:
            if not ledger.charge(EVENT_COUNTRY_PROFILE_EMITTED, 1):
                warnings.append("Soft budget cap reached while emitting country profiles.")
                break
            emitted.append(prof)

        tier_counts: Dict[str, int] = {
            "TIER_1_PRIME": 0,
            "TIER_2_GROWTH": 0,
            "TIER_3_EMERGING": 0,
            "TIER_4_WATCH": 0,
        }
        for prof in emitted:
            tier_counts[prof.market_tier] = tier_counts.get(prof.market_tier, 0) + 1

        avg_score = (
            round(
                sum(p.market_sizing_score for p in emitted) / float(len(emitted)), 2
            )
            if emitted
            else 0.0
        )
        top_iso2 = emitted[0].iso2 if emitted else None
        top_score = emitted[0].market_sizing_score if emitted else None

        brief_meta = {
            "run_timestamp": run_ts,
            "base_currency": config.base_currency,
            "fx_lookback_days": config.fx_lookback_days,
            "reference_saas_price_usd": config.reference_saas_price_usd,
            "total_raw_scanned": len(raw_profiles),
            "average_score": avg_score,
            "tier_counts": tier_counts,
            "warnings": warnings,
        }
        markdown_brief = render_macro_market_brief_markdown(brief_meta, emitted)

        return MacroFxRadarResult(
            run_timestamp=run_ts,
            countries_requested=list(config.countries),
            base_currency=config.base_currency,
            fx_lookback_days=config.fx_lookback_days,
            reference_saas_price_usd=config.reference_saas_price_usd,
            feeds_status=feeds_status,
            total_raw_scanned=len(raw_profiles),
            total_returned=len(emitted),
            tier_counts=tier_counts,
            average_score=avg_score,
            top_country_iso2=top_iso2,
            top_score=top_score,
            fx_rates_summary=fx_metrics_by_cur,
            profiles=emitted,
            billing=ledger.to_dict(),
            markdown_brief=markdown_brief,
            warnings=warnings,
        )

    def _empty_result(
        self,
        run_ts: str,
        config: RadarConfig,
        feeds_status: Dict[str, Any],
        ledger: BillingLedger,
        warnings: List[str],
    ) -> MacroFxRadarResult:
        brief = render_macro_market_brief_markdown(
            {
                "run_timestamp": run_ts,
                "base_currency": config.base_currency,
                "fx_lookback_days": config.fx_lookback_days,
                "reference_saas_price_usd": config.reference_saas_price_usd,
                "total_raw_scanned": 0,
                "average_score": 0.0,
                "tier_counts": {},
                "warnings": warnings,
            },
            [],
        )
        return MacroFxRadarResult(
            run_timestamp=run_ts,
            countries_requested=list(config.countries),
            base_currency=config.base_currency,
            fx_lookback_days=config.fx_lookback_days,
            reference_saas_price_usd=config.reference_saas_price_usd,
            feeds_status=feeds_status,
            total_raw_scanned=0,
            total_returned=0,
            tier_counts={
                "TIER_1_PRIME": 0,
                "TIER_2_GROWTH": 0,
                "TIER_3_EMERGING": 0,
                "TIER_4_WATCH": 0,
            },
            average_score=0.0,
            top_country_iso2=None,
            top_score=None,
            fx_rates_summary={},
            profiles=[],
            billing=ledger.to_dict(),
            markdown_brief=brief,
            warnings=warnings,
        )

    def get_fx_snapshot(
        self,
        base_currency: str = "USD",
        currencies: Sequence[str] = ("EUR", "JPY", "SGD", "GBP", "CAD", "AUD"),
        lookback_days: int = 30,
        max_budget_usd: Optional[float] = None,
        user_agent: str = "",
    ) -> Dict[str, Any]:
        """Dedicated helper for ECB FX reference rates & volatility MCP tool."""
        now = self._now_fn()
        run_ts = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        base = normalize_currency_code(base_currency, "USD")
        clean_curs = [
            normalize_currency_code(c, "")
            for c in currencies
            if normalize_currency_code(c, "")
        ]
        if base not in clean_curs:
            clean_curs.insert(0, base)

        config = RadarConfig(
            base_currency=base,
            fx_lookback_days=max(7, min(90, int(lookback_days))),
            user_agent=user_agent or RadarConfig().user_agent,
            max_budget_usd=max_budget_usd,
        )
        ledger = BillingLedger(max_budget_usd=config.max_budget_usd)
        fetcher = self._get_fetcher(config)
        feeds_status: Dict[str, Any] = {}
        warnings: List[str] = []

        if not ledger.charge(EVENT_ACTOR_START, 1):
            return {
                "run_timestamp": run_ts,
                "base_currency": base,
                "fx_rates": {},
                "billing": ledger.to_dict(),
                "warnings": ["Soft budget cap reached prior to actor-start."],
            }

        latest_fx = self._fetch_frankfurter_with_fallback(
            fetcher,
            ledger,
            build_frankfurter_latest_url(base, clean_curs, False),
            build_frankfurter_latest_url(base, clean_curs, True),
            "frankfurter_fx_latest",
            feeds_status,
            warnings,
        )
        series_fx = self._fetch_frankfurter_with_fallback(
            fetcher,
            ledger,
            build_frankfurter_timeseries_url(
                base, clean_curs, now.date(), config.fx_lookback_days, False
            ),
            build_frankfurter_timeseries_url(
                base, clean_curs, now.date(), config.fx_lookback_days, True
            ),
            "frankfurter_fx_timeseries",
            feeds_status,
            warnings,
        )
        metrics = compute_fx_metrics(latest_fx, series_fx, base, clean_curs)
        return scrub_pii_dict(
            {
                "run_timestamp": run_ts,
                "base_currency": base,
                "lookback_days": config.fx_lookback_days,
                "feeds_status": feeds_status,
                "fx_rates": metrics,
                "warnings": warnings,
                "billing": ledger.to_dict(),
            }
        )
