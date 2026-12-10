"""DNS-pinned, SSRF-hardened, 32 MiB bounded HTTPS JSON client for World Bank, Frankfurter & REST Countries."""

from __future__ import annotations

import gzip
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Mapping, Optional, Tuple, Union

from src.models import (
    ALLOWED_MACRO_PATH_PREFIXES,
    DEFAULT_USER_AGENT,
    sanitize_user_agent,
)

_FAKE_IP_PROXY_NET = ipaddress.ip_network("198.18.0.0/15")
MAX_RESPONSE_BYTES: int = 32 * 1024 * 1024  # 32 MiB bounded ceiling
MAX_REQUESTS_PER_SECOND: float = 5.0
MAX_REDIRECT_HOPS: int = 3
RETRYABLE_HTTP_STATUSES: FrozenSet[int] = frozenset({429, 500, 502, 503, 504})

_HOSTNAME_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_FRANKFURTER_DATE_PATH_RE = re.compile(
    r"^/\d{4}-\d{2}-\d{2}(?:\.\.(?:\d{4}-\d{2}-\d{2})?)?$"
)

BLOCKED_HOSTNAMES: FrozenSet[str] = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "metadata",
        "metadata.google.internal",
        "metadata.goog",
        "instance-data",
        "instance-data.ec2.internal",
    }
)

BLOCKED_HOSTNAME_SUFFIXES: Tuple[str, ...] = (
    ".localhost",
    ".local",
    ".localdomain",
    ".internal",
    ".home.arpa",
    ".lan",
    ".corp",
)

_BLOCKED_V4_NETWORKS = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
)
_BLOCKED_V6_NETWORKS = (
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("64:ff9b::/96"),
    ipaddress.ip_network("100::/64"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("ff00::/8"),
    ipaddress.ip_network("2001:db8::/32"),
    ipaddress.ip_network("fd00:ec2::254/128"),
)
_METADATA_IPS: FrozenSet[str] = frozenset(
    {
        "169.254.169.254",
        "169.254.170.2",
        "100.100.100.200",
        "fd00:ec2::254",
    }
)


class FetchError(RuntimeError):
    """Raised when an upstream macro/FX API call fails."""


class HttpNotFoundError(FetchError):
    """Raised when an upstream endpoint returns HTTP 404."""


class EndpointBlockedError(FetchError):
    """Raised when an upstream endpoint returns HTTP 401/403/410 (handled gracefully without bypass)."""


class RateLimitError(FetchError):
    """Raised when an upstream API enforces rate limiting (HTTP 429)."""

    def __init__(
        self,
        message: str,
        retry_after_seconds: Optional[float] = None,
    ) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class SSRFBlockedError(FetchError):
    """Raised when a URL, hostname, IP, path, or redirect violates the exact SSRF allowlist."""


@dataclass
class JsonFetchResult:
    """Result envelope including HTTP status, final URL, and response byte size."""

    status: int
    data: Union[Dict[str, Any], List[Any], Any]
    final_url: str = ""
    raw_bytes_len: int = 0
    headers: Dict[str, str] = field(default_factory=dict)


def _is_non_public_ip(ip_text: str) -> bool:
    """Return True if IP is loopback, private, CGNAT, link-local, multicast, or metadata."""
    cleaned = ip_text.split("%", 1)[0].strip()
    if not cleaned or cleaned in _METADATA_IPS:
        return True
    try:
        addr = ipaddress.ip_address(cleaned)
    except ValueError:
        return True

    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped

    if isinstance(addr, ipaddress.IPv4Address):
        if any(addr in net for net in _BLOCKED_V4_NETWORKS):
            return True
    else:
        if any(addr in net for net in _BLOCKED_V6_NETWORKS):
            return True

    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
        or not addr.is_global
    )


def _is_obfuscated_ip_host(hostname: str) -> bool:
    """Reject direct IP literals and decimal/octal/hex IPv4 obfuscations."""
    stripped = hostname.strip("[]")
    try:
        ipaddress.ip_address(stripped)
        return True
    except ValueError:
        pass

    parts = stripped.split(".")
    if 1 <= len(parts) <= 4 and all(p != "" for p in parts):
        numeric_like = True
        has_non_decimal = False
        for part in parts:
            if part.startswith(("0x", "0X")):
                try:
                    int(part, 16)
                    has_non_decimal = True
                    continue
                except ValueError:
                    numeric_like = False
                    break
            if part.isdigit():
                if len(part) > 1 and part.startswith("0"):
                    has_non_decimal = True
                continue
            numeric_like = False
            break
        if numeric_like and (has_non_decimal or len(parts) < 4):
            return True
    return False


def _is_valid_public_hostname(hostname: str) -> bool:
    """Verify RFC 1123 multi-label hostname with non-numeric TLD >= 2 chars."""
    if not hostname or len(hostname) > 253:
        return False
    labels = hostname.split(".")
    if len(labels) < 2:
        return False
    for label in labels:
        if not _HOSTNAME_LABEL_RE.match(label):
            return False
    tld = labels[-1]
    if len(tld) < 2 or tld.isdigit():
        return False
    return True


def _is_fake_ip_proxy_address(ip_text: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip_text.split("%", 1)[0].strip())
    except ValueError:
        return False
    return isinstance(addr, ipaddress.IPv4Address) and addr in _FAKE_IP_PROXY_NET


def _has_local_system_proxy() -> bool:
    if os.environ.get("APIFY_IS_AT_HOME"):
        return False
    proxies = urllib.request.getproxies()
    return bool(
        proxies.get("https")
        or proxies.get("HTTPS")
        or proxies.get("http")
        or proxies.get("HTTP")
    )


def _default_dns_resolver(hostname: str, port: int) -> Iterable[str]:
    infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    return [info[4][0] for info in infos if info and info[4]]


def _is_allowed_macro_path(
    hostname: str, path: str, allowed_prefixes: Tuple[str, ...]
) -> bool:
    """Verify request path matches allowed World Bank, Frankfurter, or REST Countries paths."""
    if not path or not path.startswith("/"):
        return False
    decoded_lower = urllib.parse.unquote(path).lower()
    if "\\" in path or ".." in decoded_lower.split("/") or "//" in path:
        return False
    for prefix in allowed_prefixes:
        if prefix.endswith("/"):
            if path == prefix.rstrip("/") or path.startswith(prefix):
                return True
        elif path == prefix or path.startswith(prefix + "/"):
            return True
    if hostname == "api.frankfurter.app" and _FRANKFURTER_DATE_PATH_RE.match(path):
        return True
    return False


def validate_and_resolve_macro_url(
    url: str,
    allowed_path_prefixes: Mapping[str, Tuple[str, ...]] = ALLOWED_MACRO_PATH_PREFIXES,
    resolve_dns: bool = True,
    dns_resolver: Callable[[str, int], Iterable[str]] = _default_dns_resolver,
    allow_fake_ip_for_proxy: bool = False,
) -> Tuple[str, str, List[str]]:
    """Validate an HTTPS URL against the exact official macro/FX allowlist and pin DNS IPs."""
    if not isinstance(url, str) or not url.strip():
        raise SSRFBlockedError("Empty URL is not allowed.")

    cleaned = url.strip()
    if any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise SSRFBlockedError("URL must not contain control or whitespace characters.")

    parsed = urllib.parse.urlparse(cleaned)
    scheme = (parsed.scheme or "").lower()
    if scheme != "https":
        raise SSRFBlockedError(
            f"Unsupported URL scheme '{scheme or 'none'}'; only HTTPS is permitted."
        )

    if parsed.username is not None or parsed.password is not None:
        raise SSRFBlockedError("Embedded URL credentials are not permitted.")

    if parsed.fragment:
        raise SSRFBlockedError("URL fragments are not permitted.")

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise SSRFBlockedError("URL must contain a valid hostname.")

    if hostname in BLOCKED_HOSTNAMES or any(
        hostname.endswith(suffix) for suffix in BLOCKED_HOSTNAME_SUFFIXES
    ):
        raise SSRFBlockedError(f"Blocked internal or reserved hostname: '{hostname}'.")

    if _is_obfuscated_ip_host(hostname):
        raise SSRFBlockedError(
            f"Direct or obfuscated IP literal access is blocked: '{hostname}'."
        )

    if not _is_valid_public_hostname(hostname):
        raise SSRFBlockedError(
            f"Invalid or single-label internal hostname blocked: '{hostname}'."
        )

    try:
        port = parsed.port if parsed.port is not None else 443
    except ValueError as exc:
        raise SSRFBlockedError(f"Invalid port in URL: {cleaned}") from exc

    if port != 443:
        raise SSRFBlockedError(
            f"Non-standard port {port} is blocked for HTTPS (expected 443)."
        )

    allowed_prefixes = allowed_path_prefixes.get(hostname)
    if allowed_prefixes is None:
        raise SSRFBlockedError(
            f"Host '{hostname}' is not in the official macro/FX allowlist "
            f"({', '.join(sorted(allowed_path_prefixes.keys()))})."
        )

    if not _is_allowed_macro_path(hostname, parsed.path, allowed_prefixes):
        raise SSRFBlockedError(
            f"Path '{parsed.path}' on '{hostname}' is blocked; allowed prefixes: "
            f"{', '.join(allowed_prefixes)}."
        )

    pinned_ips: List[str] = []
    if resolve_dns:
        try:
            resolved_ips = list(dns_resolver(hostname, port))
        except OSError as exc:
            raise FetchError(f"DNS resolution failed for {hostname}: {exc}") from exc
        if not resolved_ips:
            raise SSRFBlockedError(f"DNS returned no addresses for '{hostname}'.")
        for ip_text in resolved_ips:
            cleaned_ip = str(ip_text).split("%", 1)[0].strip()
            if _is_non_public_ip(cleaned_ip):
                if allow_fake_ip_for_proxy and _is_fake_ip_proxy_address(cleaned_ip):
                    pinned_ips.append(cleaned_ip)
                    continue
                raise SSRFBlockedError(
                    f"Resolved non-public/SSRF IP address '{ip_text}' for host '{hostname}'."
                )
            if cleaned_ip not in pinned_ips:
                pinned_ips.append(cleaned_ip)

    return cleaned, hostname, pinned_ips


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection connecting directly to a DNS-pinned public IP with TLS SNI."""

    def __init__(
        self,
        host: str,
        pinned_ips_by_host: Dict[str, List[str]],
        port: Optional[int] = None,
        timeout: float = 25.0,
        context: Optional[ssl.SSLContext] = None,
    ) -> None:
        super().__init__(host, port=port, timeout=timeout, context=context)
        self._pinned_ips_by_host = pinned_ips_by_host

    def connect(self) -> None:
        hostname = (self.host or "").split(":", 1)[0].strip().lower().rstrip(".")
        candidates = self._pinned_ips_by_host.get(hostname)
        if not candidates:
            raise SSRFBlockedError(
                f"No DNS-pinned IP available for host '{hostname}'."
            )
        target_port = self.port or 443
        last_exc: Optional[OSError] = None
        sock: Optional[socket.socket] = None
        for ip_addr in candidates:
            try:
                sock = socket.create_connection(
                    (ip_addr, target_port), self.timeout, self.source_address
                )
                break
            except OSError as exc:
                last_exc = exc
                sock = None
        if sock is None:
            raise OSError(
                f"Failed connecting to pinned IP(s) {candidates} for {hostname}: {last_exc}"
            )
        if self._tunnel_host:
            self.sock = sock
            self._tunnel()
            server_hostname = self._tunnel_host
        else:
            server_hostname = hostname
        self.sock = self._context.wrap_socket(sock, server_hostname=server_hostname)


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    """urllib HTTPSHandler enforcing DNS-pinned connections."""

    def __init__(self, pinned_ips_by_host: Dict[str, List[str]]) -> None:
        super().__init__(context=ssl.create_default_context())
        self._pinned_ips_by_host = pinned_ips_by_host

    def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        def _factory(host: str, **kwargs: Any) -> _PinnedHTTPSConnection:
            return _PinnedHTTPSConnection(
                host,
                pinned_ips_by_host=self._pinned_ips_by_host,
                context=self._context,
                **kwargs,
            )

        return self.do_open(_factory, req)


class _SsrfRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Validate and DNS-pin every redirect hop against the exact macro/FX allowlist."""

    def __init__(
        self,
        allowed_path_prefixes: Mapping[str, Tuple[str, ...]],
        dns_resolver: Callable[[str, int], Iterable[str]],
        pinned_ips_by_host: Dict[str, List[str]],
        allow_fake_ip_for_proxy: bool = False,
        max_redirects: int = MAX_REDIRECT_HOPS,
    ) -> None:
        super().__init__()
        self._allowed_path_prefixes = allowed_path_prefixes
        self._dns_resolver = dns_resolver
        self._pinned_ips_by_host = pinned_ips_by_host
        self._allow_fake_ip_for_proxy = allow_fake_ip_for_proxy
        self._max_redirects = max_redirects
        self._hops = 0

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> Optional[urllib.request.Request]:
        self._hops += 1
        if self._hops > self._max_redirects:
            raise SSRFBlockedError(
                f"Exceeded maximum redirect hops ({self._max_redirects})."
            )
        target = urllib.parse.urljoin(req.full_url, newurl)
        _, hostname, pinned_ips = validate_and_resolve_macro_url(
            target,
            allowed_path_prefixes=self._allowed_path_prefixes,
            resolve_dns=True,
            dns_resolver=self._dns_resolver,
            allow_fake_ip_for_proxy=self._allow_fake_ip_for_proxy,
        )
        if pinned_ips:
            self._pinned_ips_by_host[hostname] = pinned_ips
        return super().redirect_request(req, fp, code, msg, headers, target)


def _decode_bounded_response(
    raw_bytes: bytes, content_encoding: str, max_bytes: int
) -> bytes:
    """Safely decompress gzip/deflate payloads while enforcing a strict 32 MiB ceiling."""
    encoding = (content_encoding or "").strip().lower()
    if not raw_bytes or encoding in ("", "identity"):
        return raw_bytes

    if encoding == "gzip":
        try:
            decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
            data = decomp.decompress(raw_bytes, max_bytes + 1)
            if len(data) > max_bytes or decomp.unconsumed_tail:
                raise FetchError(f"Decompressed gzip payload exceeded {max_bytes} bytes.")
            tail = decomp.flush(max_bytes - len(data) + 1)
            combined = data + tail
            if len(combined) > max_bytes:
                raise FetchError(f"Decompressed gzip payload exceeded {max_bytes} bytes.")
            return combined
        except zlib.error:
            try:
                data = gzip.decompress(raw_bytes)
                if len(data) > max_bytes:
                    raise FetchError(
                        f"Decompressed gzip payload exceeded {max_bytes} bytes."
                    )
                return data
            except OSError as exc:
                raise FetchError(f"Invalid gzip response stream: {exc}") from exc

    if encoding == "deflate":
        for wbits in (zlib.MAX_WBITS, -zlib.MAX_WBITS):
            try:
                decomp = zlib.decompressobj(wbits)
                data = decomp.decompress(raw_bytes, max_bytes + 1)
                if len(data) > max_bytes or decomp.unconsumed_tail:
                    raise FetchError(
                        f"Decompressed deflate payload exceeded {max_bytes} bytes."
                    )
                combined = data + decomp.flush(max_bytes - len(data) + 1)
                if len(combined) > max_bytes:
                    raise FetchError(
                        f"Decompressed deflate payload exceeded {max_bytes} bytes."
                    )
                return combined
            except zlib.error:
                continue

    return raw_bytes


class SafeMacroFxFetcher:
    """DNS-pinned, rate-limited, SSRF-protected HTTPS JSON client for World Bank, Frankfurter & REST Countries."""

    def __init__(
        self,
        timeout_seconds: float = 25.0,
        max_retries: int = 2,
        backoff_seconds: float = 0.6,
        max_requests_per_second: float = MAX_REQUESTS_PER_SECOND,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
        allowed_path_prefixes: Mapping[str, Tuple[str, ...]] = ALLOWED_MACRO_PATH_PREFIXES,
        user_agent: str = DEFAULT_USER_AGENT,
        dns_resolver: Callable[[str, int], Iterable[str]] = _default_dns_resolver,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
        opener_factory: Optional[Callable[[], urllib.request.OpenerDirector]] = None,
    ) -> None:
        self.timeout_seconds = max(1.0, float(timeout_seconds))
        self.max_retries = max(0, int(max_retries))
        self.backoff_seconds = max(0.0, float(backoff_seconds))
        self.max_requests_per_second = max(0.5, min(10.0, float(max_requests_per_second)))
        self._min_interval_seconds = 1.0 / self.max_requests_per_second
        self.max_response_bytes = max(1024, int(max_response_bytes))
        self.allowed_path_prefixes = dict(allowed_path_prefixes)
        self.user_agent = sanitize_user_agent(user_agent)
        self._dns_resolver = dns_resolver
        self._sleep = sleep_fn
        self._clock = clock_fn
        self._opener_factory = opener_factory
        self._rate_lock = threading.Lock()
        self._last_request_ts: Optional[float] = None
        self._allow_fake_ip_for_proxy = (
            dns_resolver is _default_dns_resolver
            and opener_factory is None
            and _has_local_system_proxy()
        )

    def _throttle(self) -> None:
        with self._rate_lock:
            now = self._clock()
            if self._last_request_ts is not None:
                elapsed = now - self._last_request_ts
                if elapsed < self._min_interval_seconds:
                    self._sleep(self._min_interval_seconds - elapsed)
                    now = self._clock()
            self._last_request_ts = now

    def _build_opener(
        self,
        pinned_ips_by_host: Dict[str, List[str]],
    ) -> urllib.request.OpenerDirector:
        if self._opener_factory is not None:
            return self._opener_factory()
        redirect_handler = _SsrfRedirectHandler(
            allowed_path_prefixes=self.allowed_path_prefixes,
            dns_resolver=self._dns_resolver,
            pinned_ips_by_host=pinned_ips_by_host,
            allow_fake_ip_for_proxy=self._allow_fake_ip_for_proxy,
        )
        if self._allow_fake_ip_for_proxy:
            return urllib.request.build_opener(redirect_handler)
        return urllib.request.build_opener(
            _PinnedHTTPSHandler(pinned_ips_by_host),
            redirect_handler,
        )

    @staticmethod
    def _parse_retry_after(headers: Any) -> Optional[float]:
        if not headers:
            return None
        raw = headers.get("Retry-After")
        if raw is None:
            return None
        text = str(raw).strip()
        try:
            value = float(text)
            return value if value >= 0 else None
        except ValueError:
            try:
                dt = parsedate_to_datetime(text)
                delta = dt.timestamp() - time.time()
                return max(0.0, delta)
            except (TypeError, ValueError):
                return None

    def get_json_with_meta(self, url: str) -> JsonFetchResult:
        """Issue a DNS-pinned, rate-limited, SSRF-validated HTTPS GET and decode JSON."""
        safe_url, hostname, pinned_ips = validate_and_resolve_macro_url(
            url,
            allowed_path_prefixes=self.allowed_path_prefixes,
            resolve_dns=True,
            dns_resolver=self._dns_resolver,
            allow_fake_ip_for_proxy=self._allow_fake_ip_for_proxy,
        )
        pinned_ips_by_host: Dict[str, List[str]] = {hostname: pinned_ips}
        opener = self._build_opener(pinned_ips_by_host)
        headers: Dict[str, str] = {
            "Accept": "application/json",
            "Accept-Encoding": "gzip, deflate",
            "User-Agent": self.user_agent,
        }

        last_error: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            self._throttle()
            req = urllib.request.Request(safe_url, headers=headers, method="GET")
            try:
                with opener.open(req, timeout=self.timeout_seconds) as resp:
                    status = int(getattr(resp, "status", 200) or 200)
                    final_url = resp.geturl() or safe_url
                    validate_and_resolve_macro_url(
                        final_url,
                        allowed_path_prefixes=self.allowed_path_prefixes,
                        resolve_dns=True,
                        dns_resolver=self._dns_resolver,
                        allow_fake_ip_for_proxy=self._allow_fake_ip_for_proxy,
                    )
                    resp_headers = getattr(resp, "headers", None)
                    raw_body = resp.read(self.max_response_bytes + 1)
                    if len(raw_body) > self.max_response_bytes:
                        raise FetchError(
                            f"Response from {safe_url} exceeded {self.max_response_bytes} bytes."
                        )
                    content_encoding = (
                        resp_headers.get("Content-Encoding", "") if resp_headers else ""
                    )
                    decoded = _decode_bounded_response(
                        raw_body, content_encoding, self.max_response_bytes
                    )
                    text = decoded.decode("utf-8", errors="replace")
                    if not text.strip():
                        raise FetchError(f"Empty response body from {final_url}.")
                    try:
                        parsed = json.loads(text)
                    except json.JSONDecodeError as exc:
                        raise FetchError(
                            f"Invalid JSON payload from {final_url}: {exc}"
                        ) from exc
                    if not isinstance(parsed, (dict, list)):
                        raise FetchError(
                            f"Expected JSON object or array from macro/FX endpoint {final_url}."
                        )
                    return JsonFetchResult(
                        status=status,
                        data=parsed,
                        final_url=final_url,
                        raw_bytes_len=len(decoded),
                    )
            except (SSRFBlockedError, FetchError):
                raise
            except urllib.error.HTTPError as exc:
                status = int(getattr(exc, "code", 0) or 0)
                exc_headers = getattr(exc, "headers", None)
                retry_after = self._parse_retry_after(exc_headers)

                if status == 404:
                    raise HttpNotFoundError(
                        f"HTTP 404 Not Found from {safe_url}"
                    ) from exc

                if status in (401, 403, 410):
                    raise EndpointBlockedError(
                        f"HTTP {status} from {safe_url} (endpoint blocked, deprecated, or auth-protected; no bypass attempted)"
                    ) from exc

                if status == 429:
                    if attempt < self.max_retries and (
                        retry_after is None or retry_after <= 5.0
                    ):
                        delay = (
                            retry_after
                            if retry_after is not None
                            else self.backoff_seconds * (2**attempt)
                        )
                        self._sleep(min(delay, 5.0))
                        last_error = exc
                        continue
                    raise RateLimitError(
                        f"Rate limit exceeded (HTTP 429) on {safe_url}",
                        retry_after_seconds=retry_after,
                    ) from exc

                if status in RETRYABLE_HTTP_STATUSES and attempt < self.max_retries:
                    delay = (
                        retry_after
                        if retry_after is not None
                        else self.backoff_seconds * (2**attempt)
                    )
                    self._sleep(min(delay, 5.0))
                    last_error = exc
                    continue

                raise FetchError(
                    f"HTTP {status} from {safe_url}: {exc.reason}"
                ) from exc
            except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
                if attempt < self.max_retries:
                    self._sleep(min(self.backoff_seconds * (2**attempt), 5.0))
                    last_error = exc
                    continue
                raise FetchError(f"Network error calling {safe_url}: {exc}") from exc

        raise FetchError(f"Failed calling {safe_url}: {last_error}")

    def get_json(self, url: str) -> Union[Dict[str, Any], List[Any]]:
        """Convenience wrapper returning decoded JSON object or array directly."""
        result = self.get_json_with_meta(url)
        if not isinstance(result.data, (dict, list)):
            raise FetchError(f"Expected JSON object or array from {url}.")
        return result.data
