"""Unit tests for DNS-pinned SSRF allowlist, 32 MiB ceiling, and rate-limit backoff."""

from __future__ import annotations

import gzip
import io
import json
import unittest
import urllib.error
from email.message import Message
from typing import Any, Dict, List, Optional

from src.fetcher import (
    EndpointBlockedError,
    FetchError,
    HttpNotFoundError,
    MAX_RESPONSE_BYTES,
    RateLimitError,
    SSRFBlockedError,
    SafeMacroFxFetcher,
    _decode_bounded_response,
    validate_and_resolve_macro_url,
)


def _public_dns(_host: str, _port: int) -> List[str]:
    return ["104.18.25.120"]


class _FakeResponse:
    def __init__(
        self,
        body: bytes,
        url: str,
        status: int = 200,
        headers: Optional[Dict[str, str]] = None,
    ) -> None:
        self._stream = io.BytesIO(body)
        self._url = url
        self.status = status
        msg = Message()
        for k, v in (headers or {}).items():
            msg[k] = v
        self.headers = msg

    def read(self, n: int = -1) -> bytes:
        return self._stream.read(n)

    def geturl(self) -> str:
        return self._url

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *_args: Any) -> None:
        return None


class FetcherSecurityTests(unittest.TestCase):
    def test_allows_only_official_macro_fx_hosts_and_paths(self) -> None:
        for url in (
            "https://api.worldbank.org/v2/country/US;DE?format=json",
            "https://api.worldbank.org/v2/country/US/indicator/NY.GDP.MKTP.CD?format=json",
            "https://api.frankfurter.dev/v1/latest?base=USD&symbols=EUR,JPY",
            "https://api.frankfurter.dev/v1/2026-11-10..2026-12-10?base=USD",
            "https://api.frankfurter.app/latest?from=USD&to=EUR",
            "https://api.frankfurter.app/2026-11-10..2026-12-10?from=USD",
            "https://restcountries.com/v3.1/alpha?codes=US,DE",
        ):
            cleaned, host, ips = validate_and_resolve_macro_url(
                url, dns_resolver=_public_dns
            )
            self.assertEqual(cleaned, url)
            self.assertIn(
                host,
                (
                    "api.worldbank.org",
                    "api.frankfurter.dev",
                    "api.frankfurter.app",
                    "restcountries.com",
                ),
            )
            self.assertEqual(ips, ["104.18.25.120"])

    def test_blocks_ssrf_hosts_paths_ports_and_private_ips(self) -> None:
        blocked_urls = [
            "http://api.worldbank.org/v2/country/US",
            "https://api.worldbank.org:8443/v2/country/US",
            "https://user:pass@api.frankfurter.dev/v1/latest",
            "https://api.frankfurter.dev/v1/latest#frag",
            "https://api.worldbank.org/v1/admin",
            "https://api.frankfurter.dev/v2/internal",
            "https://api.frankfurter.app/admin",
            "https://restcountries.com/v5/admin",
            "https://api.worldbank.org/v2/../secret",
            "https://evil.example.com/v2/country/US",
            "https://localhost/v2/country/US",
            "https://127.0.0.1/v2/country/US",
            "https://169.254.169.254/latest/meta-data/",
            "https://0x7f000001/v1/latest",
            "https://2130706433/v1/latest",
        ]
        for bad in blocked_urls:
            with self.assertRaises(SSRFBlockedError, msg=f"Expected block for {bad}"):
                validate_and_resolve_macro_url(bad, dns_resolver=_public_dns)

        for private_ip in (
            "127.0.0.1",
            "10.0.0.5",
            "172.16.0.10",
            "192.168.1.1",
            "100.64.0.1",
            "169.254.169.254",
            "198.18.0.1",
            "::1",
            "fd00:ec2::254",
        ):
            with self.assertRaises(SSRFBlockedError):
                validate_and_resolve_macro_url(
                    "https://api.frankfurter.dev/v1/latest",
                    dns_resolver=lambda _h, _p, ip=private_ip: [ip],
                )

    def test_bounded_32mib_decompression_and_read(self) -> None:
        self.assertEqual(MAX_RESPONSE_BYTES, 32 * 1024 * 1024)
        payload = gzip.compress(b"A" * 2048)
        with self.assertRaises(FetchError):
            _decode_bounded_response(payload, "gzip", max_bytes=1024)

        oversized_raw = b"[" + (b" " * 2048) + b"]"

        class _Opener:
            def open(self, _req: Any, timeout: float = 25.0) -> _FakeResponse:
                return _FakeResponse(
                    oversized_raw, "https://api.worldbank.org/v2/country/US"
                )

        fetcher = SafeMacroFxFetcher(
            max_response_bytes=1024,
            dns_resolver=_public_dns,
            opener_factory=lambda: _Opener(),  # type: ignore[return-value]
        )
        with self.assertRaises(FetchError):
            fetcher.get_json_with_meta("https://api.worldbank.org/v2/country/US")

    def test_graceful_429_backoff_list_json_and_non_bypass_403_404(self) -> None:
        sleeps: List[float] = []
        calls = {"count": 0}

        class _RetryOpener:
            def open(self, _req: Any, timeout: float = 25.0) -> _FakeResponse:
                calls["count"] += 1
                if calls["count"] == 1:
                    hdrs = Message()
                    hdrs["Retry-After"] = "0.2"
                    raise urllib.error.HTTPError(
                        "https://api.worldbank.org/v2/country/US",
                        429,
                        "Too Many Requests",
                        hdrs,
                        None,
                    )
                return _FakeResponse(
                    json.dumps([{"page": 1}, [{"id": "USA"}]]).encode("utf-8"),
                    "https://api.worldbank.org/v2/country/US",
                )

        fetcher = SafeMacroFxFetcher(
            max_retries=1,
            dns_resolver=_public_dns,
            sleep_fn=lambda s: sleeps.append(s),
            opener_factory=lambda: _RetryOpener(),  # type: ignore[return-value]
        )
        res = fetcher.get_json_with_meta("https://api.worldbank.org/v2/country/US")
        self.assertEqual(res.data, [{"page": 1}, [{"id": "USA"}]])
        self.assertIn(0.2, sleeps)

        class _ErrorOpener:
            def __init__(self, code: int) -> None:
                self.code = code

            def open(self, _req: Any, timeout: float = 25.0) -> _FakeResponse:
                raise urllib.error.HTTPError(
                    "https://restcountries.com/v3.1/alpha",
                    self.code,
                    "Err",
                    Message(),
                    None,
                )

        for code, exc_cls in (
            (403, EndpointBlockedError),
            (410, EndpointBlockedError),
            (404, HttpNotFoundError),
            (429, RateLimitError),
        ):
            f = SafeMacroFxFetcher(
                max_retries=0,
                dns_resolver=_public_dns,
                opener_factory=lambda c=code: _ErrorOpener(c),  # type: ignore[return-value]
            )
            with self.assertRaises(exc_cls):
                f.get_json_with_meta("https://restcountries.com/v3.1/alpha")


if __name__ == "__main__":
    unittest.main()
