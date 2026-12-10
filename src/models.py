"""Data models, official API allowlists, ISO/FX reference catalog, Zero-PII scrubbers, and config."""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, FrozenSet, Iterable, List, Mapping, Optional, Tuple

DEFAULT_USER_AGENT: str = (
    "DevPulseLabs worldbank-macro-fx-country-radar-mcp/0.1.0 "
    "(https://github.com/allengoldon/worldbank-macro-fx-country-radar-mcp)"
)

WORLDBANK_API_BASE: str = "https://api.worldbank.org/v2"
FRANKFURTER_PRIMARY_BASE: str = "https://api.frankfurter.dev/v1"
FRANKFURTER_FALLBACK_BASE: str = "https://api.frankfurter.app"
RESTCOUNTRIES_API_BASE: str = "https://restcountries.com/v3.1"

ALLOWED_MACRO_PATH_PREFIXES: Dict[str, Tuple[str, ...]] = {
    "api.worldbank.org": ("/v2/",),
    "api.frankfurter.dev": ("/v1/",),
    "api.frankfurter.app": ("/latest", "/currencies"),
    "restcountries.com": ("/v3.1/",),
}

DEFAULT_COUNTRIES: Tuple[str, ...] = ("US", "DE", "JP", "SG", "GB", "CA", "AU", "KR")
SUPPORTED_SORT_MODES: Tuple[str, ...] = (
    "market_sizing_score_desc",
    "gdp_desc",
    "gdp_per_capita_desc",
    "online_tam_desc",
    "fx_stability_asc",
)

WORLDBANK_INDICATORS: Dict[str, str] = {
    "gdp_usd": "NY.GDP.MKTP.CD",
    "gdp_per_capita_usd": "NY.GDP.PCAP.CD",
    "gdp_per_capita_ppp_intl": "NY.GDP.PCAP.PP.CD",
    "cpi_inflation_pct": "FP.CPI.TOTL.ZG",
    "population": "SP.POP.TOTL",
    "internet_penetration_pct": "IT.NET.USER.ZS",
    "rnd_spend_pct_gdp": "GB.XPD.RSDV.GD.ZS",
    "trade_openness_pct_gdp": "NE.TRD.GNFS.ZS",
}

# ISO2 -> (iso3, default_name, currency_code, currency_name)
ISO_COUNTRY_CATALOG: Dict[str, Tuple[str, str, str, str]] = {
    "US": ("USA", "United States", "USD", "US Dollar"),
    "DE": ("DEU", "Germany", "EUR", "Euro"),
    "JP": ("JPN", "Japan", "JPY", "Japanese Yen"),
    "SG": ("SGP", "Singapore", "SGD", "Singapore Dollar"),
    "GB": ("GBR", "United Kingdom", "GBP", "British Pound"),
    "UK": ("GBR", "United Kingdom", "GBP", "British Pound"),
    "CA": ("CAN", "Canada", "CAD", "Canadian Dollar"),
    "AU": ("AUS", "Australia", "AUD", "Australian Dollar"),
    "FR": ("FRA", "France", "EUR", "Euro"),
    "NL": ("NLD", "Netherlands", "EUR", "Euro"),
    "KR": ("KOR", "South Korea", "KRW", "South Korean Won"),
    "CH": ("CHE", "Switzerland", "CHF", "Swiss Franc"),
    "SE": ("SWE", "Sweden", "SEK", "Swedish Krona"),
    "NO": ("NOR", "Norway", "NOK", "Norwegian Krone"),
    "DK": ("DNK", "Denmark", "DKK", "Danish Krone"),
    "FI": ("FIN", "Finland", "EUR", "Euro"),
    "IE": ("IRL", "Ireland", "EUR", "Euro"),
    "ES": ("ESP", "Spain", "EUR", "Euro"),
    "IT": ("ITA", "Italy", "EUR", "Euro"),
    "PT": ("PRT", "Portugal", "EUR", "Euro"),
    "BE": ("BEL", "Belgium", "EUR", "Euro"),
    "AT": ("AUT", "Austria", "EUR", "Euro"),
    "PL": ("POL", "Poland", "PLN", "Polish Zloty"),
    "CZ": ("CZE", "Czechia", "CZK", "Czech Koruna"),
    "HU": ("HUN", "Hungary", "HUF", "Hungarian Forint"),
    "RO": ("ROU", "Romania", "RON", "Romanian Leu"),
    "IS": ("ISL", "Iceland", "ISK", "Icelandic Krona"),
    "TR": ("TUR", "Turkiye", "TRY", "Turkish Lira"),
    "IL": ("ISR", "Israel", "ILS", "Israeli New Shekel"),
    "IN": ("IND", "India", "INR", "Indian Rupee"),
    "CN": ("CHN", "China", "CNY", "Chinese Yuan"),
    "HK": ("HKG", "Hong Kong SAR, China", "HKD", "Hong Kong Dollar"),
    "BR": ("BRA", "Brazil", "BRL", "Brazilian Real"),
    "MX": ("MEX", "Mexico", "MXN", "Mexican Peso"),
    "ID": ("IDN", "Indonesia", "IDR", "Indonesian Rupiah"),
    "MY": ("MYS", "Malaysia", "MYR", "Malaysian Ringgit"),
    "TH": ("THA", "Thailand", "THB", "Thai Baht"),
    "PH": ("PHL", "Philippines", "PHP", "Philippine Peso"),
    "NZ": ("NZL", "New Zealand", "NZD", "New Zealand Dollar"),
    "ZA": ("ZAF", "South Africa", "ZAR", "South African Rand"),
    "AE": ("ARE", "United Arab Emirates", "AED", "UAE Dirham"),
    "SA": ("SAU", "Saudi Arabia", "SAR", "Saudi Riyal"),
    "CL": ("CHL", "Chile", "CLP", "Chilean Peso"),
    "CO": ("COL", "Colombia", "COP", "Colombian Peso"),
    "VN": ("VNM", "Viet Nam", "VND", "Vietnamese Dong"),
    "NG": ("NGA", "Nigeria", "NGN", "Nigerian Naira"),
    "EG": ("EGY", "Egypt", "EGP", "Egyptian Pound"),
    "AR": ("ARG", "Argentina", "ARS", "Argentine Peso"),
}

ISO3_TO_ISO2: Dict[str, str] = {
    meta[0]: ("GB" if code == "UK" else code)
    for code, meta in ISO_COUNTRY_CATALOG.items()
}

_SENSITIVE_KEY_NAMES: FrozenSet[str] = frozenset(
    {
        "email",
        "e_mail",
        "personal_email",
        "phone",
        "telephone",
        "mobile",
        "ssn",
        "address",
        "street_address",
        "home_address",
        "api_key",
        "apikey",
        "access_token",
        "authorization",
        "secret",
        "password",
    }
)

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(
    r"(?<!\w)(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}(?!\w)"
)
_INTL_PHONE_RE = re.compile(
    r"(?<!\w)\+\d{1,3}[-.\s]?\d{2,4}[-.\s]?\d{3,4}[-.\s]?\d{3,4}(?!\w)"
)
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_ZIP4_RE = re.compile(r"\b\d{5}-\d{4}\b")
_STREET_RE = re.compile(
    r"\b\d{1,5}\s+[A-Za-z0-9.\s]{2,32}\s+(?:Street|St|Avenue|Ave|Boulevard|Blvd|Road|Rd|Drive|Dr|Lane|Ln|Way|Court|Ct)\b",
    re.IGNORECASE,
)
_SECRET_TOKEN_RE = re.compile(
    r"\b(?:sk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|apify_api_[A-Za-z0-9]{16,}|AIza[0-9A-Za-z_-]{24,})\b"
)


def sanitize_user_agent(raw: Optional[str]) -> str:
    """Return a single-line safe descriptive User-Agent header."""
    if not raw or not isinstance(raw, str):
        return DEFAULT_USER_AGENT
    cleaned = re.sub(r"[\r\n\x00-\x1f\x7f]+", " ", raw).strip()
    return cleaned[:180] if len(cleaned) >= 4 else DEFAULT_USER_AGENT


def scrub_pii_text(text: Optional[str]) -> str:
    """Strip personal emails, phone numbers, SSNs, street addresses, and tokens."""
    if not text or not isinstance(text, str):
        return ""
    cleaned = _EMAIL_RE.sub("[REDACTED_EMAIL]", text)
    cleaned = _SSN_RE.sub("[REDACTED_SSN]", cleaned)
    cleaned = _INTL_PHONE_RE.sub("[REDACTED_PHONE]", cleaned)
    cleaned = _PHONE_RE.sub("[REDACTED_PHONE]", cleaned)
    cleaned = _ZIP4_RE.sub("[REDACTED_ZIP]", cleaned)
    cleaned = _STREET_RE.sub("[REDACTED_ADDRESS]", cleaned)
    cleaned = _SECRET_TOKEN_RE.sub("[REDACTED_TOKEN]", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def scrub_pii_dict(payload: Any) -> Any:
    """Recursively strip sensitive keys and scrub PII strings from a JSON-like object."""
    if isinstance(payload, dict):
        sanitized: Dict[str, Any] = {}
        for k, v in payload.items():
            key_str = str(k)
            if key_str.strip().lower() in _SENSITIVE_KEY_NAMES:
                continue
            sanitized[key_str] = scrub_pii_dict(v)
        return sanitized
    if isinstance(payload, list):
        return [scrub_pii_dict(item) for item in payload]
    if isinstance(payload, str):
        return scrub_pii_text(payload)
    return payload


def normalize_country_code(raw: str) -> str:
    """Normalize an ISO2 or ISO3 country code to canonical uppercase ISO2."""
    cleaned = re.sub(r"[^A-Za-z]", "", str(raw or "")).upper()
    if cleaned == "UK":
        return "GB"
    if len(cleaned) == 2:
        return cleaned
    if len(cleaned) == 3 and cleaned in ISO3_TO_ISO2:
        return ISO3_TO_ISO2[cleaned]
    if len(cleaned) == 3:
        return cleaned
    return ""


def normalize_countries(raw: Any) -> List[str]:
    """Parse country code lists or comma-separated strings into unique ISO codes."""
    items: List[str] = []
    if isinstance(raw, str):
        items = [part.strip() for part in re.split(r"[,;\s]+", raw) if part.strip()]
    elif isinstance(raw, Iterable) and not isinstance(raw, (bytes, Mapping)):
        items = [str(x).strip() for x in raw if str(x).strip()]

    deduped: List[str] = []
    for item in items:
        code = normalize_country_code(item)
        if code and code not in deduped:
            deduped.append(code)
    return deduped or list(DEFAULT_COUNTRIES)


def normalize_currency_code(raw: Any, default: str = "USD") -> str:
    """Normalize an ISO 4217 currency code to 3 uppercase ASCII letters."""
    cleaned = re.sub(r"[^A-Za-z]", "", str(raw or "")).upper()
    if len(cleaned) == 3:
        return cleaned
    return default


def parse_optional_budget_usd(raw: Any) -> Optional[float]:
    """Parse finite non-negative USD budget cap; treat inf/NaN/None/<=0 as unlimited."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        numeric = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(numeric) or numeric <= 0.0:
        return None
    return numeric


@dataclass
class RadarConfig:
    """Normalized configuration for World Bank Macro + ECB FX Country Radar."""

    countries: List[str] = field(default_factory=lambda: list(DEFAULT_COUNTRIES))
    base_currency: str = "USD"
    fx_lookback_days: int = 30
    reference_saas_price_usd: float = 49.0
    include_rest_countries: bool = True
    min_score: float = 0.0
    min_internet_pct: float = 0.0
    max_inflation_pct: float = 0.0
    sort_by: str = "market_sizing_score_desc"
    max_results: int = 20
    user_agent: str = DEFAULT_USER_AGENT
    max_budget_usd: Optional[float] = None

    @classmethod
    def from_input(
        cls,
        raw: Optional[Mapping[str, Any]],
        env_max_charge_usd: Optional[str] = None,
        env_user_agent: Optional[str] = None,
    ) -> "RadarConfig":
        data = dict(raw or {})
        countries = normalize_countries(data.get("countries"))
        base_currency = normalize_currency_code(
            data.get("baseCurrency", data.get("base_currency", "USD")),
            default="USD",
        )
        try:
            fx_lookback = int(
                data.get("fxLookbackDays", data.get("fx_lookback_days", 30)) or 30
            )
        except (TypeError, ValueError):
            fx_lookback = 30
        fx_lookback = max(7, min(90, fx_lookback))

        try:
            ref_price = float(
                data.get(
                    "referenceSaasPriceUsd",
                    data.get("reference_saas_price_usd", 49.0),
                )
                or 49.0
            )
        except (TypeError, ValueError):
            ref_price = 49.0
        if not math.isfinite(ref_price) or ref_price < 1.0:
            ref_price = 49.0

        include_rc = bool(
            data.get("includeRestCountries", data.get("include_rest_countries", True))
        )

        def _non_neg_float(val: Any, default: float = 0.0) -> float:
            try:
                num = float(val or 0.0)
                return max(0.0, num) if math.isfinite(num) else default
            except (TypeError, ValueError):
                return default

        min_score = min(
            100.0, _non_neg_float(data.get("minScore", data.get("min_score", 0.0)))
        )
        min_internet_pct = min(
            100.0,
            _non_neg_float(
                data.get("minInternetPct", data.get("min_internet_pct", 0.0))
            ),
        )
        max_inflation_pct = _non_neg_float(
            data.get("maxInflationPct", data.get("max_inflation_pct", 0.0))
        )

        sort_raw = str(
            data.get("sortBy", data.get("sort_by", "market_sizing_score_desc"))
            or "market_sizing_score_desc"
        ).strip()
        sort_by = (
            sort_raw
            if sort_raw in SUPPORTED_SORT_MODES
            else "market_sizing_score_desc"
        )

        try:
            max_results = int(
                data.get("maxResults", data.get("max_results", 20)) or 20
            )
        except (TypeError, ValueError):
            max_results = 20
        max_results = max(1, min(50, max_results))

        ua = sanitize_user_agent(
            data.get("userAgent") or data.get("user_agent") or env_user_agent
        )

        budget_usd = parse_optional_budget_usd(
            data.get("maxBudgetUsd", data.get("max_budget_usd"))
        )
        if budget_usd is None:
            cents_raw = data.get("maxBudgetCents", data.get("max_budget_cents"))
            if cents_raw is not None and not isinstance(cents_raw, bool):
                try:
                    cents_val = float(cents_raw)
                    if math.isfinite(cents_val) and cents_val > 0:
                        budget_usd = round(cents_val / 100.0, 6)
                except (TypeError, ValueError):
                    pass
        if budget_usd is None and env_max_charge_usd:
            budget_usd = parse_optional_budget_usd(env_max_charge_usd)

        return cls(
            countries=countries,
            base_currency=base_currency,
            fx_lookback_days=fx_lookback,
            reference_saas_price_usd=round(ref_price, 2),
            include_rest_countries=include_rc,
            min_score=min_score,
            min_internet_pct=min_internet_pct,
            max_inflation_pct=max_inflation_pct,
            sort_by=sort_by,
            max_results=max_results,
            user_agent=ua,
            max_budget_usd=budget_usd,
        )


@dataclass
class CountryMacroFxProfile:
    """Normalized Zero-PII country macroeconomic, ECB FX & market-sizing profile."""

    iso2: str
    iso3: str
    country_name: str
    region: str = "Unknown"
    income_level: str = "Unknown"
    capital_city: str = ""
    currency_code: str = ""
    currency_name: str = ""
    languages: List[str] = field(default_factory=list)
    gdp_usd: Optional[float] = None
    gdp_per_capita_usd: Optional[float] = None
    gdp_per_capita_ppp_intl: Optional[float] = None
    cpi_inflation_pct: Optional[float] = None
    population: Optional[int] = None
    internet_penetration_pct: Optional[float] = None
    estimated_online_population: Optional[int] = None
    rnd_spend_pct_gdp: Optional[float] = None
    trade_openness_pct_gdp: Optional[float] = None
    indicator_years: Dict[str, str] = field(default_factory=dict)
    base_currency: str = "USD"
    fx_rate_vs_base: Optional[float] = None
    fx_latest_date: str = ""
    fx_30d_change_pct: Optional[float] = None
    fx_30d_annualized_vol_pct: Optional[float] = None
    fx_stability_grade: str = "UNTRACKED"
    gdp_per_capita_local_currency: Optional[float] = None
    ppp_price_level_ratio: Optional[float] = None
    saas_purchasing_power_index: Optional[float] = None
    suggested_localized_monthly_price_usd: Optional[float] = None
    suggested_localized_monthly_price_local: Optional[float] = None
    market_sizing_score: float = 0.0
    market_tier: str = "TIER_4_WATCH"
    score_breakdown: Dict[str, float] = field(default_factory=dict)
    source_feeds: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        raw = asdict(self)
        raw["source_feeds_label"] = ", ".join(self.source_feeds)
        raw["languages_label"] = ", ".join(self.languages)
        return scrub_pii_dict(raw)
