# Official World Bank Macro + ECB FX Market-Sizing Radar MCP

Query strictly official unauthenticated public JSON APIs (**World Bank `/v2/`**, **Frankfurter ECB FX `/v1/latest` & time-series with `api.frankfurter.app` fallback**, and **REST Countries `/v3.1/`**) with **Zero scraping**, **Zero CAPTCHA**, **DNS-pinned HTTPS SSRF protection**, and **Zero-PII scrubbing** — packaged as an **Apify Store Actor (Pay-Per-Event)**, zero-dependency Python CLI, and **Hosted/Stdio Model Context Protocol (MCP) Server** (`uvx` zero-clone ready).

> **Run Zero-Clone via `uvx` or Upgrade Your B2B Workflow:**
> - **Explore All 23 Live Hosted MCPs & 5 Printable White-Label Report Previews:** [DevPulse Labs Hub](https://allengoldon.github.io/) · [Apify Store (`devpulse_labs`)](https://apify.com/devpulse_labs) · [GitHub Source](https://github.com/allengoldon/worldbank-macro-fx-country-radar-mcp)
> - **Need Cross-Border EU XRechnung / Japan E-Invoice or US Regulatory Packs?** → [**EU/JP E-Invoice Kit ($39/$79)**](https://havsoul.gumroad.com/l/eu-xrechnung-japan-einvoice-compliance-pack) ([Live Preview](https://allengoldon.github.io/previews/eu-xrechnung-jp-einvoice-audit.html)) · [**US Regulatory Pack ($49/$99)**](https://havsoul.gumroad.com/l/us-regulatory-sec-federal-register-pack) ([Live Preview](https://allengoldon.github.io/previews/us-regulatory-sec-federal-register-dossier.html))
> - **Get All 10+ Engineering, GEO, DevSecOps & MCP Kits (Save 60%+):** → [**DevPulse All-Access Bundle ($99 Solo / $149 Team)**](https://havsoul.gumroad.com/l/devpulse-all-access-bundle)

Built for **B2B SaaS growth teams, international pricing & GTM strategists, FP&A analysts, and autonomous market-intelligence agents** needing verified country macro fundamentals, ECB FX volatility metrics, 0–100 market-sizing scores, and PPP/FX-adjusted localized SaaS pricing parity.

---

## Official Public JSON Endpoints Queried (Zero Keys, Zero Scraping)

Every run queries strictly official unauthenticated public JSON APIs:

- `https://api.worldbank.org/v2/` (`/country/{codes}` & batch `/country/{iso2}/indicator/...` for GDP `NY.GDP.MKTP.CD`, GDP per capita `NY.GDP.PCAP.CD`, PPP GDP per capita `NY.GDP.PCAP.PP.CD`, CPI inflation `FP.CPI.TOTL.ZG`, population `SP.POP.TOTL`, internet penetration `IT.NET.USER.ZS`, R&D spend `% GDP` `GB.XPD.RSDV.GD.ZS`, and trade openness `% GDP` `NE.TRD.GNFS.ZS`)
- `https://api.frankfurter.dev/v1/latest` & `https://api.frankfurter.dev/v1/{start}..{end}` (ECB official FX reference rates & 30-day annualized volatility)
- `https://api.frankfurter.app/latest` & `https://api.frankfurter.app/{start}..{end}` (automatic fallback if primary Frankfurter host is unreachable)
- `https://restcountries.com/v3.1/` (optional country metadata enrichment with graceful non-bypass fallback to World Bank `/v2/country` + built-in ISO 3166/4217 catalog if deprecated or unavailable)

---

## 0–100 B2B SaaS Market-Sizing & Macro Stability Scoring Pillars

1. **Market Scale & Digital TAM (`0–35` pts):** Log-scaled GDP USD (`0–15`), total population (`0–8`), and internet penetration `%` (`0–12`), plus computed `estimated_online_population`.
2. **Purchasing Power & SaaS ARPU Capacity (`0–25` pts):** Log-scaled nominal GDP per capita USD (`0–18`) and PPP GDP per capita (`0–7`).
3. **Macro & FX Stability (`0–25` pts):** CPI inflation stability (`0–13`, rewarding 0.5–3.5% price stability) and ECB 30-day annualized FX volatility (`0–12`).
4. **Innovation & Trade Openness (`0–15` pts):** R&D expenditure `% of GDP` (`0–8`) and trade openness `% of GDP` (`0–7`).

Tier classifications: `TIER_1_PRIME` (`>= 80`), `TIER_2_GROWTH` (`>= 60`), `TIER_3_EMERGING` (`>= 40`), `TIER_4_WATCH` (`< 40`).

### FX-Adjusted Purchasing Power & Localized Pricing Summary

Each emitted country profile includes `currency_code`, `fx_rate_vs_base`, `fx_30d_change_pct`, `fx_30d_annualized_vol_pct`, `fx_stability_grade` (`ANCHOR_BASE`, `LOW_VOL`, `MODERATE_VOL`, `HIGH_VOL`, `UNTRACKED`), `gdp_per_capita_local_currency`, `ppp_price_level_ratio`, `saas_purchasing_power_index` (US-anchored `~100`), and `suggested_localized_monthly_price_usd` / `suggested_localized_monthly_price_local` for a configurable reference SaaS list price.

---

## Security & Compliance by Design

- **DNS-Pinned HTTPS SSRF Allowlist:** Strictly enforces `https://` on port `443` and restricts requests exclusively to `api.worldbank.org`, `api.frankfurter.dev`, `api.frankfurter.app`, and `restcountries.com`. Resolves DNS prior to connection, pins public IP addresses at the TLS/socket layer, and blocks loopback, RFC 1918 private networks, CGNAT (`100.64.0.0/10`), link-local, cloud IMDS (`169.254.169.254`, `fd00:ec2::254`), obfuscated IP literals, single-label internal hostnames, path traversal, and off-allowlist redirects.
- **32 MiB Bounded Reads:** Enforces a strict `32 MiB` ceiling on both raw HTTP streams and gzip/deflate decompression.
- **Graceful Non-Bypass Handling:** Honors `Retry-After` headers with exponential backoff on HTTP `429`/`5xx`, and cleanly records HTTP `401`/`403`/`404`/`410` or deprecation responses in `feeds_status` without attempting bypasses.
- **Zero-PII Scrubbing:** Strips personal emails, phone numbers, SSNs, street addresses, and sensitive keys from all normalized JSON and Markdown outputs.

---

## Pay-Per-Event (PPE) Pricing

| Event Name | Description | Unit Price (USD) |
| --- | --- | ---: |
| `actor-start` | Charged once per Actor run initialization | `$0.005` |
| `macro-api-query` | Charged per official World Bank / Frankfurter / REST Countries API request | `$0.006` |
| `country-profile-emitted` | Charged per Zero-PII market-sizing & FX-adjusted country profile emitted | `$0.002` |

---

## Output Artifacts

1. **Apify Dataset (`items`):** Normalized Zero-PII country macro, ECB FX & market-sizing JSON profiles.
2. **Key-Value Store `OUTPUT`:** Full JSON summary report with `feeds_status`, `tier_counts`, `fx_rates_summary`, PPE `billing`, and `profiles`.
3. **Key-Value Store `MACRO_MARKET_BRIEF.md`:** Executive Markdown brief with ranked market-sizing table and FX-adjusted purchasing power & localized SaaS pricing table.

---

## Local CLI & Zero-Clone `uvx` Usage

No third-party dependencies are required for CLI or MCP server mode (Python 3.9+ standard library only).

```bash
# Run zero-clone via uvx directly from GitHub
uvx --from git+https://github.com/allengoldon/worldbank-macro-fx-country-radar-mcp \
  worldbank-macro-fx-country-radar-mcp --countries US,DE,JP,SG --base-currency USD --format markdown

# Local CLI run exporting JSON + MACRO_MARKET_BRIEF.md
python3 -B -m src.main \
  --countries US,DE,JP,SG \
  --base-currency USD \
  --reference-saas-price-usd 49 \
  --output-json ./out/macro_fx.json \
  --output-md ./out/MACRO_MARKET_BRIEF.md
```

---

## MCP Server Integration (Stdio & Hosted HTTP)

Start over stdio:

```bash
python3 -B -m src.main --mcp
```

Or via zero-clone `uvx` in Claude Desktop / Cursor / Windsurf:

```json
{
  "mcpServers": {
    "worldbank-macro-fx-country-radar": {
      "command": "uvx",
      "args": [
        "--from",
        "git+https://github.com/allengoldon/worldbank-macro-fx-country-radar-mcp",
        "worldbank-macro-fx-country-radar-mcp",
        "--mcp"
      ]
    }
  }
}
```

Or start Hosted JSON-RPC 2.0 HTTP mode (`/mcp` and `/health`):

```bash
python3 -B -m src.main --mcp-http --http-host 127.0.0.1 --http-port 8080
```

### Exposed MCP Tools & Resources

- **Tools:** `analyze_country_macro_markets`, `get_country_macro_profile`, `get_ecb_fx_rates_and_volatility`, `get_macro_market_brief`, `list_macro_radar_sources`
- **Resources:** `macro-radar://sources`, `macro-radar://pricing`

---

## Testing

```bash
python3 -B -m unittest discover -s tests -v
```
