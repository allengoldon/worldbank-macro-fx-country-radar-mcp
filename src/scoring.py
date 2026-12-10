"""B2B SaaS Market-Sizing & Macro Stability scoring, FX purchasing power, and brief renderer."""

from __future__ import annotations

import math
from typing import Any, Dict, List, Mapping, Optional

from src.models import CountryMacroFxProfile, RadarConfig


def _assign_market_tier(score: float) -> str:
    if score >= 80.0:
        return "TIER_1_PRIME"
    if score >= 60.0:
        return "TIER_2_GROWTH"
    if score >= 40.0:
        return "TIER_3_EMERGING"
    return "TIER_4_WATCH"


def _score_inflation_stability(cpi: Optional[float]) -> float:
    if cpi is None:
        return 6.0
    if 0.5 <= cpi <= 3.5:
        return 13.0
    if 0.0 <= cpi < 0.5:
        return 10.5
    if cpi < 0.0:
        return max(4.0, 10.0 + cpi * 2.0)
    if cpi <= 8.0:
        return max(6.5, 13.0 - (cpi - 3.5) * 1.4)
    return max(0.0, 6.7 - (cpi - 8.0) * 0.6)


def _score_fx_stability(grade: str, ann_vol_pct: Optional[float]) -> float:
    if grade == "ANCHOR_BASE":
        return 12.0
    if ann_vol_pct is None:
        return 5.0
    return max(0.0, min(12.0, 12.0 - (ann_vol_pct * 0.55)))


def score_country_profile(
    profile: CountryMacroFxProfile,
    reference_saas_price_usd: float = 49.0,
    usd_to_base_rate: float = 1.0,
) -> CountryMacroFxProfile:
    """Compute 0-100 B2B SaaS International Market-Sizing & FX Purchasing Power summary."""
    # 1. Online TAM
    if profile.population is not None and profile.internet_penetration_pct is not None:
        pct_clamped = max(0.0, min(100.0, profile.internet_penetration_pct))
        profile.estimated_online_population = int(
            round(profile.population * (pct_clamped / 100.0))
        )

    # 2. FX-adjusted purchasing power & localized SaaS pricing parity
    usd_to_local: Optional[float] = None
    if profile.currency_code == "USD":
        usd_to_local = 1.0
    elif profile.fx_rate_vs_base is not None and usd_to_base_rate > 0:
        # base_to_local = fx_rate_vs_base, usd_to_base = usd_to_base_rate
        usd_to_local = profile.fx_rate_vs_base / usd_to_base_rate

    if profile.gdp_per_capita_usd is not None and usd_to_local is not None:
        profile.gdp_per_capita_local_currency = round(
            profile.gdp_per_capita_usd * usd_to_local, 2
        )

    if (
        profile.gdp_per_capita_usd is not None
        and profile.gdp_per_capita_ppp_intl is not None
        and profile.gdp_per_capita_ppp_intl > 0
    ):
        profile.ppp_price_level_ratio = round(
            profile.gdp_per_capita_usd / profile.gdp_per_capita_ppp_intl, 3
        )

    pp_basis = (
        profile.gdp_per_capita_ppp_intl
        if profile.gdp_per_capita_ppp_intl is not None
        else profile.gdp_per_capita_usd
    )
    if pp_basis is not None and pp_basis > 0:
        pp_index = max(5.0, min(150.0, (pp_basis / 85_000.0) * 100.0))
        profile.saas_purchasing_power_index = round(pp_index, 1)
        parity_factor = max(0.25, min(1.25, 0.35 + 0.65 * min(1.15, pp_index / 100.0)))
        localized_usd = max(9.0, round(reference_saas_price_usd * parity_factor, 2))
        profile.suggested_localized_monthly_price_usd = localized_usd
        if usd_to_local is not None:
            profile.suggested_localized_monthly_price_local = round(
                localized_usd * usd_to_local, 2
            )

    # 3. 4-Pillar Score (0-100)
    gdp_pts = (
        min(15.0, max(0.0, ((math.log10(max(1.0, profile.gdp_usd)) - 9.0) / 4.5) * 15.0))
        if profile.gdp_usd and profile.gdp_usd > 0
        else 0.0
    )
    pop_pts = (
        min(8.0, max(0.0, ((math.log10(max(1.0, profile.population)) - 5.5) / 3.5) * 8.0))
        if profile.population and profile.population > 0
        else 0.0
    )
    net_pts = (
        min(12.0, max(0.0, (profile.internet_penetration_pct / 100.0) * 12.0))
        if profile.internet_penetration_pct is not None
        else 0.0
    )
    pillar_tam = round(gdp_pts + pop_pts + net_pts, 2)

    nom_pc_pts = (
        min(
            18.0,
            max(0.0, ((math.log10(max(1.0, profile.gdp_per_capita_usd)) - 3.0) / 2.0) * 18.0),
        )
        if profile.gdp_per_capita_usd and profile.gdp_per_capita_usd > 0
        else 0.0
    )
    ppp_basis = profile.gdp_per_capita_ppp_intl or profile.gdp_per_capita_usd
    ppp_pc_pts = (
        min(7.0, max(0.0, ((math.log10(max(1.0, ppp_basis)) - 3.0) / 2.0) * 7.0))
        if ppp_basis and ppp_basis > 0
        else 0.0
    )
    pillar_arpu = round(nom_pc_pts + ppp_pc_pts, 2)

    cpi_pts = _score_inflation_stability(profile.cpi_inflation_pct)
    fx_pts = _score_fx_stability(
        profile.fx_stability_grade, profile.fx_30d_annualized_vol_pct
    )
    pillar_stability = round(cpi_pts + fx_pts, 2)

    rnd_pts = (
        min(8.0, max(0.0, (profile.rnd_spend_pct_gdp / 4.0) * 8.0))
        if profile.rnd_spend_pct_gdp is not None
        else 0.0
    )
    trade_pts = (
        min(
            7.0,
            max(
                0.0,
                (math.log10(1.0 + max(0.0, profile.trade_openness_pct_gdp)) / math.log10(301.0))
                * 7.0,
            ),
        )
        if profile.trade_openness_pct_gdp is not None
        else 0.0
    )
    pillar_innovation = round(rnd_pts + trade_pts, 2)

    total_score = round(
        min(100.0, pillar_tam + pillar_arpu + pillar_stability + pillar_innovation),
        2,
    )
    profile.market_sizing_score = total_score
    profile.market_tier = _assign_market_tier(total_score)
    profile.score_breakdown = {
        "market_scale_digital_tam": pillar_tam,
        "purchasing_power_arpu": pillar_arpu,
        "macro_fx_stability": pillar_stability,
        "innovation_trade_openness": pillar_innovation,
    }
    return profile


def filter_and_sort_profiles(
    profiles: List[CountryMacroFxProfile], config: RadarConfig
) -> List[CountryMacroFxProfile]:
    """Filter scored country profiles and apply requested ranking sort order."""
    filtered: List[CountryMacroFxProfile] = []
    for prof in profiles:
        if config.min_score > 0 and prof.market_sizing_score < config.min_score:
            continue
        if config.min_internet_pct > 0 and (
            prof.internet_penetration_pct is None
            or prof.internet_penetration_pct < config.min_internet_pct
        ):
            continue
        if config.max_inflation_pct > 0 and (
            prof.cpi_inflation_pct is None
            or prof.cpi_inflation_pct > config.max_inflation_pct
        ):
            continue
        filtered.append(prof)

    if config.sort_by == "gdp_desc":
        filtered.sort(
            key=lambda p: (-(p.gdp_usd or -1.0), -p.market_sizing_score, p.iso2)
        )
    elif config.sort_by == "gdp_per_capita_desc":
        filtered.sort(
            key=lambda p: (
                -(p.gdp_per_capita_usd or -1.0),
                -p.market_sizing_score,
                p.iso2,
            )
        )
    elif config.sort_by == "online_tam_desc":
        filtered.sort(
            key=lambda p: (
                -(p.estimated_online_population or -1),
                -p.market_sizing_score,
                p.iso2,
            )
        )
    elif config.sort_by == "fx_stability_asc":
        filtered.sort(
            key=lambda p: (
                p.fx_30d_annualized_vol_pct
                if p.fx_30d_annualized_vol_pct is not None
                else 999.0,
                -p.market_sizing_score,
                p.iso2,
            )
        )
    else:
        filtered.sort(
            key=lambda p: (-p.market_sizing_score, -(p.gdp_usd or 0.0), p.iso2)
        )

    return filtered[: config.max_results]


def _fmt_gdp(val: Optional[float]) -> str:
    if val is None:
        return "N/A"
    if val >= 1e12:
        return f"${val / 1e12:.2f}T"
    if val >= 1e9:
        return f"${val / 1e9:.1f}B"
    return f"${val / 1e6:.1f}M"


def _fmt_pop(val: Optional[int]) -> str:
    if val is None:
        return "N/A"
    if val >= 1e6:
        return f"{val / 1e6:.1f}M"
    if val >= 1e3:
        return f"{val / 1e3:.1f}K"
    return str(val)


def _fmt_pct(val: Optional[float], decimals: int = 1) -> str:
    return f"{val:.{decimals}f}%" if val is not None else "N/A"


def render_macro_market_brief_markdown(
    meta: Mapping[str, Any],
    profiles: List[CountryMacroFxProfile],
) -> str:
    """Render executive MACRO_MARKET_BRIEF.md Markdown report."""
    base_cur = str(meta.get("base_currency") or "USD")
    ref_price = meta.get("reference_saas_price_usd", 49.0)
    run_ts = str(meta.get("run_timestamp") or "")
    tier_counts = meta.get("tier_counts") or {}
    warnings = meta.get("warnings") or []

    lines: List[str] = [
        "# MACRO_MARKET_BRIEF.md — World Bank Macro + ECB FX Market-Sizing Brief",
        "",
        f"- **Generated (UTC):** `{run_ts}`",
        f"- **Base Currency:** `{base_cur}` | **Reference SaaS Monthly Price:** `${ref_price}` | **FX Lookback:** `{meta.get('fx_lookback_days', 30)} days`",
        f"- **Countries Evaluated:** `{meta.get('total_raw_scanned', len(profiles))}` | **Returned:** `{len(profiles)}` | **Average Score:** `{meta.get('average_score', 0.0)}/100`",
        f"- **Tier Breakdown:** `TIER_1_PRIME={tier_counts.get('TIER_1_PRIME', 0)}`, `TIER_2_GROWTH={tier_counts.get('TIER_2_GROWTH', 0)}`, `TIER_3_EMERGING={tier_counts.get('TIER_3_EMERGING', 0)}`, `TIER_4_WATCH={tier_counts.get('TIER_4_WATCH', 0)}`",
        "",
        "## 1. B2B SaaS International Market-Sizing & Macro Stability Ranking (0–100)",
        "",
        "| Rank | ISO2 | Country | Score | Tier | GDP (USD) | GDP/Capita | CPI % | Internet % | Online TAM | R&D % GDP | Trade % GDP |",
        "| ---: | --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]

    for idx, p in enumerate(profiles, start=1):
        gdp_pc_str = (
            f"${p.gdp_per_capita_usd:,.0f}" if p.gdp_per_capita_usd is not None else "N/A"
        )
        lines.append(
            f"| {idx} | {p.iso2} | {p.country_name} | {p.market_sizing_score:.2f} | {p.market_tier} | "
            f"{_fmt_gdp(p.gdp_usd)} | {gdp_pc_str} | {_fmt_pct(p.cpi_inflation_pct, 2)} | "
            f"{_fmt_pct(p.internet_penetration_pct, 1)} | {_fmt_pop(p.estimated_online_population)} | "
            f"{_fmt_pct(p.rnd_spend_pct_gdp, 2)} | {_fmt_pct(p.trade_openness_pct_gdp, 1)} |"
        )

    lines.extend(
        [
            "",
            f"## 2. FX-Adjusted Purchasing Power & Localized SaaS Pricing Parity (Base: `{base_cur}`)",
            "",
            "| ISO2 | Currency | FX vs Base | 30d FX % | 30d Ann Vol % | FX Grade | PPP GDP/Cap | Price Level Ratio | SaaS PP Index | Suggested USD/mo | Suggested Local/mo |",
            "| --- | --- | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: |",
        ]
    )

    for p in profiles:
        fx_str = f"{p.fx_rate_vs_base:.4f}" if p.fx_rate_vs_base is not None else "N/A"
        chg_str = f"{p.fx_30d_change_pct:+.2f}%" if p.fx_30d_change_pct is not None else "N/A"
        vol_str = (
            f"{p.fx_30d_annualized_vol_pct:.2f}%"
            if p.fx_30d_annualized_vol_pct is not None
            else "N/A"
        )
        ppp_str = (
            f"${p.gdp_per_capita_ppp_intl:,.0f}"
            if p.gdp_per_capita_ppp_intl is not None
            else "N/A"
        )
        ratio_str = (
            f"{p.ppp_price_level_ratio:.3f}"
            if p.ppp_price_level_ratio is not None
            else "N/A"
        )
        pp_idx_str = (
            f"{p.saas_purchasing_power_index:.1f}"
            if p.saas_purchasing_power_index is not None
            else "N/A"
        )
        usd_mo = (
            f"${p.suggested_localized_monthly_price_usd:.2f}"
            if p.suggested_localized_monthly_price_usd is not None
            else "N/A"
        )
        loc_mo = (
            f"{p.suggested_localized_monthly_price_local:,.2f} {p.currency_code}"
            if p.suggested_localized_monthly_price_local is not None
            else "N/A"
        )
        lines.append(
            f"| {p.iso2} | {p.currency_code or 'N/A'} | {fx_str} | {chg_str} | {vol_str} | "
            f"{p.fx_stability_grade} | {ppp_str} | {ratio_str} | {pp_idx_str} | {usd_mo} | {loc_mo} |"
        )

    if warnings:
        lines.extend(["", "## 3. Upstream Feed Notes & Graceful Fallback Log", ""])
        for w in warnings:
            lines.append(f"- {w}")

    lines.extend(
        [
            "",
            "---",
            "*Sources: World Bank Open Data API v2 (`api.worldbank.org`), European Central Bank via Frankfurter (`api.frankfurter.dev` / `api.frankfurter.app`), and REST Countries (`restcountries.com`). Strictly DNS-pinned HTTPS SSRF-allowlisted, 32 MiB bounded, Zero-PII scrubbed.*",
            "",
        ]
    )
    return "\n".join(lines)
