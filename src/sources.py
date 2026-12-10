"""Official World Bank v2, Frankfurter ECB FX, and REST Countries v3.1 URL builders & normalizers."""

from __future__ import annotations

import math
import statistics
import urllib.parse
from datetime import date, timedelta
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from src.models import (
    ALLOWED_MACRO_PATH_PREFIXES,
    FRANKFURTER_FALLBACK_BASE,
    FRANKFURTER_PRIMARY_BASE,
    ISO_COUNTRY_CATALOG,
    RESTCOUNTRIES_API_BASE,
    WORLDBANK_API_BASE,
    WORLDBANK_INDICATORS,
    CountryMacroFxProfile,
    normalize_country_code,
    normalize_currency_code,
    scrub_pii_text,
)


def build_worldbank_countries_url(countries: Sequence[str]) -> str:
    """Build official World Bank /v2/country/{iso2;...}?format=json URL."""
    codes = ";".join(c.upper() for c in countries if c)
    encoded_codes = urllib.parse.quote(codes, safe=";")
    params = urllib.parse.urlencode({"format": "json", "per_page": "100"})
    return f"{WORLDBANK_API_BASE}/country/{encoded_codes}?{params}"


def build_worldbank_indicators_url(country_code: str, mrv: int = 5) -> str:
    """Build single-call multi-indicator World Bank /v2/country/{iso}/indicator/... URL."""
    code = urllib.parse.quote(country_code.upper(), safe="")
    indicators = ";".join(WORLDBANK_INDICATORS.values())
    params = urllib.parse.urlencode(
        {
            "format": "json",
            "source": "2",
            "mrv": str(max(1, min(10, mrv))),
            "per_page": "100",
        }
    )
    return f"{WORLDBANK_API_BASE}/country/{code}/indicator/{indicators}?{params}"


def build_frankfurter_latest_url(
    base_currency: str,
    symbols: Sequence[str],
    use_fallback: bool = False,
) -> str:
    """Build official Frankfurter ECB latest FX rates URL (v1 primary or .app fallback)."""
    base = normalize_currency_code(base_currency, "USD")
    clean_symbols = sorted(
        {
            normalize_currency_code(s, "")
            for s in symbols
            if normalize_currency_code(s, "") and normalize_currency_code(s, "") != base
        }
    )
    if use_fallback:
        params: List[Tuple[str, str]] = [("from", base)]
        if clean_symbols:
            params.append(("to", ",".join(clean_symbols)))
        return f"{FRANKFURTER_FALLBACK_BASE}/latest?{urllib.parse.urlencode(params)}"

    params = [("base", base)]
    if clean_symbols:
        params.append(("symbols", ",".join(clean_symbols)))
    return f"{FRANKFURTER_PRIMARY_BASE}/latest?{urllib.parse.urlencode(params)}"


def build_frankfurter_timeseries_url(
    base_currency: str,
    symbols: Sequence[str],
    end_dt: date,
    lookback_days: int = 30,
    use_fallback: bool = False,
) -> str:
    """Build official Frankfurter ECB historical FX time-series URL for volatility calculation."""
    base = normalize_currency_code(base_currency, "USD")
    days = max(7, min(90, int(lookback_days)))
    start_dt = end_dt - timedelta(days=days)
    date_range = f"{start_dt.isoformat()}..{end_dt.isoformat()}"
    clean_symbols = sorted(
        {
            normalize_currency_code(s, "")
            for s in symbols
            if normalize_currency_code(s, "") and normalize_currency_code(s, "") != base
        }
    )
    if use_fallback:
        params: List[Tuple[str, str]] = [("from", base)]
        if clean_symbols:
            params.append(("to", ",".join(clean_symbols)))
        return f"{FRANKFURTER_FALLBACK_BASE}/{date_range}?{urllib.parse.urlencode(params)}"

    params = [("base", base)]
    if clean_symbols:
        params.append(("symbols", ",".join(clean_symbols)))
    return f"{FRANKFURTER_PRIMARY_BASE}/{date_range}?{urllib.parse.urlencode(params)}"


def build_restcountries_alpha_url(countries: Sequence[str]) -> str:
    """Build official REST Countries /v3.1/alpha URL."""
    codes = ",".join(c.upper() for c in countries if c)
    params = urllib.parse.urlencode(
        {
            "codes": codes,
            "fields": "cca2,cca3,name,region,subregion,capital,currencies,languages,population",
        }
    )
    return f"{RESTCOUNTRIES_API_BASE}/alpha?{params}"


def _safe_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
        return num if math.isfinite(num) else None
    except (TypeError, ValueError):
        return None


def _safe_int(value: Any) -> Optional[int]:
    num = _safe_float(value)
    return int(round(num)) if num is not None else None


def parse_worldbank_country_metadata(payload: Any) -> Dict[str, Dict[str, Any]]:
    """Parse World Bank /v2/country response into iso2 -> metadata dictionary."""
    rows: List[Any] = []
    if isinstance(payload, list) and len(payload) >= 2 and isinstance(payload[1], list):
        rows = payload[1]
    elif isinstance(payload, list):
        rows = payload

    out: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        iso2 = normalize_country_code(str(row.get("iso2Code") or ""))
        iso3 = str(row.get("id") or "").strip().upper()
        if not iso2 and iso3:
            iso2 = normalize_country_code(iso3)
        if not iso2:
            continue
        region_obj = row.get("region") if isinstance(row.get("region"), Mapping) else {}
        income_obj = (
            row.get("incomeLevel") if isinstance(row.get("incomeLevel"), Mapping) else {}
        )
        out[iso2] = {
            "iso2": iso2,
            "iso3": iso3 or ISO_COUNTRY_CATALOG.get(iso2, (iso2, "", "", ""))[0],
            "country_name": scrub_pii_text(str(row.get("name") or "").strip()),
            "region": scrub_pii_text(str(region_obj.get("value") or "Unknown").strip()),
            "income_level": scrub_pii_text(
                str(income_obj.get("value") or "Unknown").strip()
            ),
            "capital_city": scrub_pii_text(
                str(row.get("capitalCity") or "").strip()
            ),
        }
    return out


def parse_worldbank_indicators(
    payload: Any,
) -> Tuple[Dict[str, Optional[float]], Dict[str, str]]:
    """Extract latest non-null values and observation years per World Bank indicator."""
    values: Dict[str, Optional[float]] = {k: None for k in WORLDBANK_INDICATORS}
    years: Dict[str, str] = {}

    if not isinstance(payload, list) or len(payload) < 2 or not isinstance(payload[1], list):
        return values, years

    code_to_field = {wb_code: field_name for field_name, wb_code in WORLDBANK_INDICATORS.items()}
    best_year_by_field: Dict[str, int] = {}

    for row in payload[1]:
        if not isinstance(row, Mapping):
            continue
        ind_obj = row.get("indicator")
        if not isinstance(ind_obj, Mapping):
            continue
        wb_code = str(ind_obj.get("id") or "").strip()
        field_name = code_to_field.get(wb_code)
        if not field_name:
            continue
        val = _safe_float(row.get("value"))
        if val is None:
            continue
        date_str = str(row.get("date") or "").strip()
        try:
            year_int = int(date_str[:4])
        except ValueError:
            year_int = 0
        if field_name not in best_year_by_field or year_int >= best_year_by_field[field_name]:
            best_year_by_field[field_name] = year_int
            values[field_name] = val
            years[field_name] = date_str

    return values, years


def parse_restcountries_metadata(
    payload: Any,
) -> Tuple[Dict[str, Dict[str, Any]], Optional[str]]:
    """Parse REST Countries /v3.1/ response, handling deprecation/errors gracefully."""
    if isinstance(payload, Mapping):
        if payload.get("success") is False or payload.get("errors"):
            errors = payload.get("errors") or []
            msg = "REST Countries endpoint returned an error."
            if isinstance(errors, list) and errors and isinstance(errors[0], Mapping):
                code = str(errors[0].get("code") or "").strip()
                detail = scrub_pii_text(str(errors[0].get("message") or "").strip())
                msg = f"{code}: {detail}" if code else detail
            return {}, msg
        if "cca2" in payload:
            payload = [payload]
        else:
            return {}, None

    if not isinstance(payload, list):
        return {}, None

    out: Dict[str, Dict[str, Any]] = {}
    for row in payload:
        if not isinstance(row, Mapping):
            continue
        iso2 = normalize_country_code(str(row.get("cca2") or ""))
        if not iso2:
            continue
        name_obj = row.get("name") if isinstance(row.get("name"), Mapping) else {}
        common_name = scrub_pii_text(str(name_obj.get("common") or "").strip())

        currency_code = ""
        currency_name = ""
        currencies = row.get("currencies")
        if isinstance(currencies, Mapping):
            for c_code, c_meta in currencies.items():
                currency_code = normalize_currency_code(c_code, "")
                if isinstance(c_meta, Mapping):
                    currency_name = scrub_pii_text(str(c_meta.get("name") or "").strip())
                if currency_code:
                    break

        languages: List[str] = []
        raw_langs = row.get("languages")
        if isinstance(raw_langs, Mapping):
            for lang_val in raw_langs.values():
                cleaned = scrub_pii_text(str(lang_val or "").strip())
                if cleaned and cleaned not in languages:
                    languages.append(cleaned)

        capitals = row.get("capital")
        capital_city = ""
        if isinstance(capitals, list) and capitals:
            capital_city = scrub_pii_text(str(capitals[0] or "").strip())

        out[iso2] = {
            "iso2": iso2,
            "iso3": str(row.get("cca3") or "").strip().upper(),
            "country_name": common_name,
            "region": scrub_pii_text(str(row.get("region") or "").strip()),
            "capital_city": capital_city,
            "currency_code": currency_code,
            "currency_name": currency_name,
            "languages": languages[:6],
            "population": _safe_int(row.get("population")),
        }
    return out, None


def compute_fx_metrics(
    latest_payload: Optional[Mapping[str, Any]],
    timeseries_payload: Optional[Mapping[str, Any]],
    base_currency: str,
    target_currencies: Sequence[str],
) -> Dict[str, Dict[str, Any]]:
    """Compute ECB reference FX rates, 30d percentage changes, and annualized volatility."""
    base = normalize_currency_code(base_currency, "USD")
    latest_rates: Dict[str, float] = {}
    latest_date = ""
    if isinstance(latest_payload, Mapping):
        latest_date = str(latest_payload.get("date") or "").strip()
        raw_rates = latest_payload.get("rates")
        if isinstance(raw_rates, Mapping):
            for cur, val in raw_rates.items():
                num = _safe_float(val)
                if num is not None and num > 0:
                    latest_rates[normalize_currency_code(cur, "")] = num

    sorted_dates: List[str] = []
    series_rates: Dict[str, Mapping[str, Any]] = {}
    if isinstance(timeseries_payload, Mapping):
        raw_series = timeseries_payload.get("rates")
        if isinstance(raw_series, Mapping):
            sorted_dates = sorted(str(d) for d in raw_series.keys())
            series_rates = {str(d): v for d, v in raw_series.items() if isinstance(v, Mapping)}

    metrics: Dict[str, Dict[str, Any]] = {}
    unique_targets = sorted(
        {normalize_currency_code(c, "") for c in target_currencies if normalize_currency_code(c, "")}
    )
    for cur in unique_targets:
        if cur == base:
            metrics[cur] = {
                "currency_code": cur,
                "fx_rate_vs_base": 1.0,
                "fx_latest_date": latest_date,
                "fx_30d_change_pct": 0.0,
                "fx_30d_annualized_vol_pct": 0.0,
                "fx_stability_grade": "ANCHOR_BASE",
            }
            continue

        rate = latest_rates.get(cur)
        history: List[float] = []
        for dt_key in sorted_dates:
            val = _safe_float(series_rates[dt_key].get(cur))
            if val is not None and val > 0:
                history.append(val)

        if rate is None and history:
            rate = history[-1]
            if not latest_date and sorted_dates:
                latest_date = sorted_dates[-1]

        change_pct: Optional[float] = None
        ann_vol_pct: Optional[float] = None
        if len(history) >= 2:
            first_val = history[0]
            last_val = rate if rate is not None else history[-1]
            if first_val > 0:
                change_pct = round(((last_val - first_val) / first_val) * 100.0, 3)

            log_returns: List[float] = []
            for prev_v, curr_v in zip(history[:-1], history[1:]):
                if prev_v > 0 and curr_v > 0:
                    log_returns.append(math.log(curr_v / prev_v))
            if len(log_returns) >= 2:
                daily_std = statistics.stdev(log_returns)
                ann_vol_pct = round(daily_std * math.sqrt(252.0) * 100.0, 2)
            elif len(log_returns) == 1:
                ann_vol_pct = round(abs(log_returns[0]) * math.sqrt(252.0) * 100.0, 2)

        if ann_vol_pct is None:
            grade = "UNTRACKED"
        elif ann_vol_pct <= 6.0:
            grade = "LOW_VOL"
        elif ann_vol_pct <= 12.0:
            grade = "MODERATE_VOL"
        else:
            grade = "HIGH_VOL"

        metrics[cur] = {
            "currency_code": cur,
            "fx_rate_vs_base": round(rate, 6) if rate is not None else None,
            "fx_latest_date": latest_date,
            "fx_30d_change_pct": change_pct,
            "fx_30d_annualized_vol_pct": ann_vol_pct,
            "fx_stability_grade": grade,
        }

    return metrics


def build_country_profile(
    iso2: str,
    wb_meta: Optional[Mapping[str, Any]],
    wb_indicators: Mapping[str, Optional[float]],
    wb_years: Mapping[str, str],
    rc_meta: Optional[Mapping[str, Any]],
    fx_metrics: Mapping[str, Mapping[str, Any]],
    base_currency: str,
    source_feeds: Sequence[str],
) -> CountryMacroFxProfile:
    """Assemble a unified Zero-PII CountryMacroFxProfile from official feeds + ISO catalog."""
    cat = ISO_COUNTRY_CATALOG.get(iso2)
    iso3 = (
        (rc_meta or {}).get("iso3")
        or (wb_meta or {}).get("iso3")
        or (cat[0] if cat else iso2)
    )
    country_name = (
        (rc_meta or {}).get("country_name")
        or (wb_meta or {}).get("country_name")
        or (cat[1] if cat else iso2)
    )
    region = (
        (wb_meta or {}).get("region")
        or (rc_meta or {}).get("region")
        or "Unknown"
    )
    income_level = (wb_meta or {}).get("income_level") or "Unknown"
    capital_city = (
        (rc_meta or {}).get("capital_city")
        or (wb_meta or {}).get("capital_city")
        or ""
    )
    currency_code = normalize_currency_code(
        (rc_meta or {}).get("currency_code") or (cat[2] if cat else ""),
        default="",
    )
    currency_name = (
        (rc_meta or {}).get("currency_name")
        or (cat[3] if cat else "")
    )
    languages = list((rc_meta or {}).get("languages") or [])

    pop = _safe_int(wb_indicators.get("population"))
    if pop is None and rc_meta:
        pop = _safe_int(rc_meta.get("population"))

    fx_info = fx_metrics.get(currency_code, {})

    return CountryMacroFxProfile(
        iso2=iso2,
        iso3=str(iso3),
        country_name=scrub_pii_text(str(country_name)),
        region=scrub_pii_text(str(region)),
        income_level=scrub_pii_text(str(income_level)),
        capital_city=scrub_pii_text(str(capital_city)),
        currency_code=currency_code,
        currency_name=scrub_pii_text(str(currency_name)),
        languages=languages,
        gdp_usd=wb_indicators.get("gdp_usd"),
        gdp_per_capita_usd=wb_indicators.get("gdp_per_capita_usd"),
        gdp_per_capita_ppp_intl=wb_indicators.get("gdp_per_capita_ppp_intl"),
        cpi_inflation_pct=wb_indicators.get("cpi_inflation_pct"),
        population=pop,
        internet_penetration_pct=wb_indicators.get("internet_penetration_pct"),
        rnd_spend_pct_gdp=wb_indicators.get("rnd_spend_pct_gdp"),
        trade_openness_pct_gdp=wb_indicators.get("trade_openness_pct_gdp"),
        indicator_years=dict(wb_years),
        base_currency=base_currency,
        fx_rate_vs_base=fx_info.get("fx_rate_vs_base"),
        fx_latest_date=str(fx_info.get("fx_latest_date") or ""),
        fx_30d_change_pct=fx_info.get("fx_30d_change_pct"),
        fx_30d_annualized_vol_pct=fx_info.get("fx_30d_annualized_vol_pct"),
        fx_stability_grade=str(fx_info.get("fx_stability_grade") or "UNTRACKED"),
        source_feeds=list(source_feeds),
    )


def get_supported_sources_catalog() -> Dict[str, Any]:
    """Return structured metadata about official macro/FX endpoints, SSRF allowlist, and scoring."""
    return {
        "official_apis": [
            {
                "id": "worldbank",
                "name": "World Bank Indicators & Countries API v2",
                "base_url": WORLDBANK_API_BASE,
                "auth_required": False,
                "indicators": dict(WORLDBANK_INDICATORS),
            },
            {
                "id": "frankfurter_ecb",
                "name": "Frankfurter ECB Official Reference FX API",
                "primary_base_url": FRANKFURTER_PRIMARY_BASE,
                "fallback_base_url": FRANKFURTER_FALLBACK_BASE,
                "auth_required": False,
                "capabilities": ["latest_reference_rates", "historical_timeseries_volatility"],
            },
            {
                "id": "restcountries",
                "name": "REST Countries Metadata API v3.1 (Optional Enrichment)",
                "base_url": RESTCOUNTRIES_API_BASE,
                "auth_required": False,
                "graceful_fallback": "Falls back cleanly to World Bank /v2/country + ISO 3166/4217 catalog if deprecated or blocked.",
            },
        ],
        "ssrf_allowlist": {
            host: list(prefixes) for host, prefixes in ALLOWED_MACRO_PATH_PREFIXES.items()
        },
        "security_controls": {
            "dns_pinned_https": True,
            "max_response_bytes": 32 * 1024 * 1024,
            "zero_pii_scrubbing": True,
            "graceful_non_bypass_on_401_403_410_429": True,
        },
        "scoring_pillars": {
            "market_scale_digital_tam": "0-35 pts (Log GDP USD, Population, Internet Penetration %)",
            "purchasing_power_arpu": "0-25 pts (Nominal GDP/capita USD + PPP GDP/capita)",
            "macro_fx_stability": "0-25 pts (CPI Inflation stability + ECB 30d FX annualized volatility)",
            "innovation_trade_openness": "0-15 pts (R&D Spend % GDP + Trade Openness % GDP)",
        },
    }
