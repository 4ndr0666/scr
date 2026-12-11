#!/usr/bin/env python3
# url_scraper.py (canonical; formerly scraper.py)
# Ψ-4ndr0666 High-Performance Omni-Enumerator & Site-Index Crawler (v6.0.0-CERTIFIED)
#
# COHESION & SUPERSET REPORT (v6.0.0):
# - Consolidated: Single canonical file superseding scraper.py (v5.3.0-CERTIFIED),
#   scraper-beta.py (v5.4.0-CERTIFIED), and scraper-beta2.py (v6.0.0-CERTIFIED);
#   verified function-level superset — no logic dropped (see AUDIT_REPORT.docx).
# - Added: Optional ATSCAN subsystem integration (`AkashaIntegrator.delegate_atscan_dork`,
#   `--atscan-dork`, `--atscan-engine`, `--atscan-level`, `--atscan-getlinks`) for
#   search-engine dork slug harvesting (including `auto` dork derivation and local
#   `./ATSCAN/atscan.pl` fallback), plus `AkashaIntegrator.delegate_atscan_brute` /
#   `--atscan-brute FILE` for external wordlist brute-force delegation — both
#   automatically feeding discovered URLs into `SiteIndex` / `--discover-from` / `--store`.
# - Added: Optional `aria2c` download backend (`AkashaIntegrator.delegate_aria2c`,
#   `--downloader auto|gallery-dl|aria2c`) alongside `gallery-dl`.
# - Added: Optional Scrapy subsystem integration (`AkashaIntegrator.delegate_scrapy_crawl`,
#   `--scrapy-crawl`, `--scrapy-depth`) generating an ephemeral self-contained Scrapy spider
#   (with AutoThrottle, proxy/UA/header forwarding, and JSONL output) when `scrapy` is
#   installed, ingesting discovered album/image URLs back into the unified pipeline.
# - Enhanced: Stateful directional auto-expand cursor (`--direction both|asc|desc`) so
#   ascending (`R -> S -> T -> U`) and descending runs persist `lo`/`hi` in `SiteIndex`
#   and resume seamlessly across invocations; dynamic interactive menu (`interactive_menu`)
#   with live Base-N ascending preview, high-entropy guard override prompt
#   (`--force-sequential`), circuit-breaker prompting (`--max-empty-streak`), discovery
#   source prompting (`--discover-from`), and downloader backend selection.
# - Maintained: 100% v5.5.0-CERTIFIED superset (multi-proxy rotation pool `--proxy` /
#   `--proxy-list`, per-request User-Agent rotation `--random-agent`, custom soft-404
#   markers `--no-string`, standalone wordlist emitter `--emit-wordlist`, URL tokenizers,
#   brute-force matrix, recursive DOM extraction, Goonbox API crawler, Pixhost
#   normalization, 48-bit high-entropy guard, TreeWalker frontier, auto-expanding
#   cursor, atomic `SiteIndex` JSON/Markdown/URL persistence, `AkashaIntegrator`
#   browser/store/gallery-dl/aria2c/ATSCAN/Scrapy helpers, interactive console menu, and
#   benchmark workload).
# - v6.0.0 wiring & hardening: `AkashaEnumerator._resolve_goonbox_image` now reachable
#   from `run_recursive` (`/img/<id>` pages resolve via `/api/images/<id>` before DOM
#   fallback); `_log_event` journals runs to the XDG cache `enum.log`; `--menu` honors
#   CLI-only flags; `sanitize_input_url` repairs markdown-damaged `[url](url)` pastes;
#   hex-hash token detection routes through `_is_hex_hash_token`.

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import itertools
import json
import math
import os
import random
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import textwrap
import webbrowser
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlsplit, urlunsplit

try:
    import httpx  # type: ignore[import-not-found]
except ImportError:
    httpx = None  # type: ignore[assignment]

BeautifulSoup = None
FeatureNotFound = Exception


def _load_bs4():
    global BeautifulSoup, FeatureNotFound
    if BeautifulSoup is None:
        try:
            from bs4 import BeautifulSoup as _BS, FeatureNotFound as _FNF
            BeautifulSoup = _BS
            FeatureNotFound = _FNF
        except ImportError:
            BeautifulSoup = False
    return BeautifulSoup if BeautifulSoup is not False else None


# --- Pre-compiled Hot-Path Patterns & Static Header Templates (PF-006 / PF-010) ---
_RAW_ASSET_URL_RE = re.compile(
    r'(?:http[s]?://|/)[^\s"\'<>(),;\[\]{}]+?\.(?:jpg|png|gif|webp|jpeg|bmp|svg|avif)',
    re.IGNORECASE,
)
_DIRECT_ASSET_EXT_RE = re.compile(
    r"\.(?:jpg|jpeg|png|gif|webp|bmp|svg|avif|tiff|ico)(?:$|[?#])",
    re.IGNORECASE,
)
_HTML_IMG_SRC_RE = re.compile(
    r'<img\b[^>]*?\b(?:src|data-src|data-original|data-lazy-src)=["\']([^"\']+)["\']',
    re.IGNORECASE,
)
_HTML_A_HREF_RE = re.compile(r'<a\b[^>]*?\bhref=["\']([^"\']+)["\']', re.IGNORECASE)
_HTML_TITLE_RE = re.compile(r"<title\b[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_HTML_NEXT_LINK_RE = re.compile(
    r'<a\b[^>]*?(?:\brel=["\'][^"\']*next[^"\']*["\'][^>]*?\bhref=["\']([^"\']+)["\']'
    r'|\bhref=["\']([^"\']+)["\'][^>]*?\brel=["\'][^"\']*next[^"\']*["\'])',
    re.IGNORECASE,
)
_PIXHOST_THUMB_RE = re.compile(
    r"^(https?://)t(\d+)\.(pixhost\.to)/thumbs/(.+)$",
    re.IGNORECASE,
)
_PIXHOST_GALLERY_PATH_RE = re.compile(r"/gallery/([A-Za-z0-9_-]+)(?:/)?$", re.IGNORECASE)
_ALBUM_PATH_RE = re.compile(
    r"/(?:gallery|galleries|album|albums|a|g|set|sets|folder|folders|f)/[^/?#]+",
    re.IGNORECASE,
)
_GOONBOX_HOST_RE = re.compile(r"(?:^|\.)goonbox\.cr$", re.IGNORECASE)
_GOONBOX_ALBUM_PATH_RE = re.compile(r"^/a/([A-Za-z0-9_-]+)(?:/)?$", re.IGNORECASE)
_GOONBOX_IMG_PATH_RE = re.compile(r"^/img/([A-Za-z0-9_-]+)(?:/)?$", re.IGNORECASE)
TARGET_TYPE_CHOICES = ("all", "albums", "galleries", "images")
DIRECTION_CHOICES = ("both", "asc", "desc")
_PATTERN_BRACKET_RE = re.compile(r"\[([^\]]+)\]")
_STEM_TOKEN_RE = re.compile(r"[A-Za-z0-9]+")
_MIXED_PREFIX_NUM_RE = re.compile(r"^(?P<alpha>[A-Za-z]+)(?P<digits>\d{1,8})$")
_HEX_HASH_RE = re.compile(r"^(?=.*[0-9])(?=.*[a-fA-F])[0-9a-fA-F]{6,}$")
_QUERY_SEQ_KEYS = frozenset(("page", "p", "pg", "offset", "index", "num", "id"))
_COMMON_IMAGE_WIDTHS = frozenset({
    100, 120, 150, 160, 200, 240, 300, 320, 360, 400, 480, 500, 600, 640,
    720, 750, 800, 900, 960, 1000, 1024, 1080, 1200, 1280, 1440, 1500,
    1600, 1800, 1920, 2000, 2048, 2400, 2500, 2560, 3000, 3200, 3840, 4096,
})
_SOFT_404_MARKERS = (
    "gallery not found",
    "gallery does not exist",
    "album not found",
    "page not found",
    "404 not found",
    "image not found",
    "doesn't exist",
    "has been removed",
    "no longer available",
)

ALPHABETS: dict[str, str] = {
    "base62": "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz",
    "base62-lower": "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "base64url": "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_",
    "base64-url": "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_",
    "base36": "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "base36-lower": "0123456789abcdefghijklmnopqrstuvwxyz",
    "base58": "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz",
    "hex": "0123456789abcdef",
    "digits": "0123456789",
}
_RAW_HTTP_URL_RE = re.compile(r"https?://[^\s\"'<>()\[\]{},;]+", re.IGNORECASE)
HIGH_ENTROPY_BITS_THRESHOLD = 48.0

_USER_AGENT_POOL = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64; rv:132.0) Gecko/20100101 Firefox/132.0",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:132.0) Gecko/20100101 Firefox/132.0",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36",
)

_STATIC_PROBE_HEADERS = {
    "Range": "bytes=0-8192",
    "Sec-Fetch-Dest": "image",
    "Sec-Fetch-Mode": "no-cors",
    "Sec-Fetch-Site": "same-origin",
    "Sec-Ch-Ua": '"Google Chrome";v="119", "Chromium";v="119", "Not?A_Brand";v="24"',
    "Sec-Ch-Ua-Mobile": "?0",
    "Sec-Ch-Ua-Platform": '"Windows"',
}


# --- Atomic File I/O Helper ---
def _atomic_write_text(path: Path, content: str) -> None:
    """Write UTF-8 text atomically via temp file + fsync + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _get_header_ci(headers: dict, name: str, default: str = "") -> str:
    """Case-insensitive header lookup compatible with dict and httpx.Headers."""
    if not headers:
        return default
    val = headers.get(name)
    if val is not None:
        return str(val)
    target = name.lower()
    for k, v in headers.items():
        if str(k).lower() == target:
            return str(v)
    return default


def _normalize_proxy_entry(raw: str) -> str:
    """Normalize a proxy line (`http://...`, `socks5://...`, or bare `host:port`) into a valid proxy URI."""
    cleaned = (raw or "").strip()
    if not cleaned or cleaned.startswith("#"):
        return ""
    if "://" not in cleaned:
        cleaned = f"http://{cleaned}"
    return cleaned


def _load_proxies(proxy_url: str | None = None, proxy_list_file: str | None = None) -> list[str]:
    """Load and deduplicate single proxy URI and/or newline-delimited proxy list file."""
    proxies: list[str] = []
    if proxy_url:
        norm = _normalize_proxy_entry(proxy_url)
        if norm:
            proxies.append(norm)
    if proxy_list_file:
        p = Path(proxy_list_file)
        if not p.is_file():
            raise FileNotFoundError(f"--proxy-list file not found: {proxy_list_file}")
        for line in p.read_text(encoding="utf-8").splitlines():
            norm = _normalize_proxy_entry(line)
            if norm:
                proxies.append(norm)
    return list(dict.fromkeys(proxies))


# --- Stdlib Async HTTP Client Fallback (Preserves CookieJar, Proxy & Streamed Range GET) ---
class _RequestError(Exception):
    """Transport error compatible with httpx.RequestError."""


class _StdlibResponse:
    __slots__ = ("status_code", "text", "url", "headers")

    def __init__(self, status_code: int, text: str, url: str, headers: dict):
        self.status_code = status_code
        self.text = text
        self.url = url
        self.headers = headers

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise _RequestError(f"HTTP {self.status_code} for {self.url}")


class _StdlibStreamContext:
    __slots__ = ("_client", "_method", "_url", "_headers")

    def __init__(self, client: "_StdlibAsyncClient", method: str, url: str, headers: dict):
        self._client = client
        self._method = method
        self._url = url
        self._headers = headers

    async def __aenter__(self) -> _StdlibResponse:
        return await asyncio.to_thread(
            self._client._sync_request,
            self._method,
            self._url,
            self._headers,
            True,
        )

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        return None


class _StdlibAsyncClient:
    """Stateful CookieJar-backed async HTTP client with optional proxy support when httpx is not installed."""

    def __init__(self, headers: dict, timeout: float = 15.0, proxy: str | None = None):
        import urllib.request
        from http.cookiejar import CookieJar
        self.headers = dict(headers)
        self.timeout = timeout
        self.proxy = proxy
        self.cookie_jar = CookieJar()
        handlers: list = [urllib.request.HTTPCookieProcessor(self.cookie_jar)]
        if proxy:
            handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        self._opener = urllib.request.build_opener(*handlers)

    def _sync_request(
        self, method: str, url: str, extra_headers: dict | None = None, stream_only: bool = False
    ) -> _StdlibResponse:
        import urllib.error
        import urllib.request
        merged = dict(self.headers)
        if extra_headers:
            merged.update(extra_headers)
        req = urllib.request.Request(url, headers=merged, method=method.upper())
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                status = getattr(resp, "status", resp.getcode())
                final_url = resp.geturl() if hasattr(resp, "geturl") else url
                raw = resp.read(8192) if stream_only else resp.read()
                text = "" if stream_only else raw.decode("utf-8", errors="replace")
                return _StdlibResponse(status, text, final_url, dict(resp.headers))
        except urllib.error.HTTPError as e:
            body = ""
            if not stream_only:
                try:
                    body = e.read(65536).decode("utf-8", errors="replace")
                except Exception:
                    body = ""
            final_url = e.geturl() if hasattr(e, "geturl") else url
            return _StdlibResponse(e.code, body, final_url, dict(e.headers) if e.headers else {})
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise _RequestError(str(e)) from e

    async def get(self, url: str, headers: dict | None = None) -> _StdlibResponse:
        return await asyncio.to_thread(self._sync_request, "GET", url, headers, False)

    def stream(self, method: str, url: str, headers: dict | None = None) -> _StdlibStreamContext:
        return _StdlibStreamContext(self, method, url, headers or {})

    async def aclose(self) -> None:
        return None


_HTTP_REQUEST_ERRORS = (
    (httpx.RequestError, _RequestError) if httpx is not None else (_RequestError,)
)


# --- XDG & Environment Setup ---
def get_xdg_dir(kind: str, fallback: str) -> Path:
    """Resolve an XDG base directory, always namespaced under `akasha-enum/`.

    When the `XDG_*_HOME` variable is set the app directory is appended to it
    (standard XDG convention), matching the `~/.<fallback>` layout used otherwise.
    """
    var = f"XDG_{kind.upper()}_HOME"
    env_val = os.environ.get(var)
    if env_val:
        return Path(env_val) / "akasha-enum"
    return Path.home() / fallback


XDG_DATA = get_xdg_dir("data", ".local/share/akasha-enum")
XDG_CACHE = get_xdg_dir("cache", ".cache/akasha-enum")
DOWNLOADS_DIR = XDG_DATA / "downloads"
LOG_FILE = XDG_CACHE / "enum.log"


def _log_event(event: str) -> None:
    """Append a timestamped line to the XDG cache `enum.log` run journal (best-effort).

    Never raises: logging failures (read-only cache, permissions) are silently ignored
    so they can never break an enumeration run.
    """
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(f"{_utc_now_iso()} {event}\n")
    except OSError:
        pass


# --- Formatting Constants ---
RESET = "\033[0m"
BOLD = "\033[1m"
GREEN = "\033[1;32m"
RED = "\033[1;31m"
CYAN = "\033[0;36m"
YELLOW = "\033[0;33m"
MAGENTA = "\033[1;35m"


# --- Alphanumeric / Base62 / Pattern Identifier Engine ---
def resolve_alphabet(spec: str) -> str:
    """Resolve a named preset (`base62`, `base64url`, `base36`, `hex`, etc.) or validate a custom alphabet."""
    key = (spec or "base62").strip()
    if key.lower() in ALPHABETS:
        return ALPHABETS[key.lower()]
    deduped = "".join(dict.fromkeys(key))
    if len(deduped) < 2:
        raise ValueError(f"Alphabet must contain at least 2 unique characters (got {spec!r})")
    return deduped


def auto_resolve_alphabet_for_seed(seed_id: str, alphabet_spec: str) -> str:
    """Auto-upgrade default `base62` to `base64url` if `seed_id` contains URL-safe `-` or `_`."""
    if seed_id and (alphabet_spec or "").strip().lower() == "base62" and ("-" in seed_id or "_" in seed_id):
        return "base64url"
    return alphabet_spec


def classify_identifier_keyspace(seed_id: str, alphabet_spec: str = "base62") -> dict:
    """Estimate keyspace entropy in bits and classify whether sequential stepping is viable vs. CSPRNG/random."""
    eff_spec = auto_resolve_alphabet_for_seed(seed_id, alphabet_spec)
    alphabet = resolve_alphabet(eff_spec)
    base = len(alphabet)
    length = len(seed_id)
    bits = round(length * math.log2(base), 2) if length > 0 else 0.0
    is_high_entropy = bits >= HIGH_ENTROPY_BITS_THRESHOLD
    return {
        "seed_id": seed_id,
        "alphabet": eff_spec,
        "base": base,
        "length": length,
        "bits": bits,
        "is_high_entropy": is_high_entropy,
        "recommended_strategy": "discover_and_walk" if is_high_entropy else "sequential_or_auto_expand",
    }


def generate_random_identifiers(
    count: int,
    length: int,
    alphabet_spec: str = "base62",
    *,
    skip_ids: set[str] | None = None,
) -> list[str]:
    """Generate `count` unique cryptographically random (CSPRNG) identifiers of `length` over `alphabet_spec`."""
    if count < 1 or length < 1:
        return []
    alphabet = resolve_alphabet(alphabet_spec)
    seen = set(skip_ids) if skip_ids else set()
    out: list[str] = []
    max_attempts = max(count * 25, 1000)
    attempts = 0
    while len(out) < count and attempts < max_attempts:
        attempts += 1
        cand = "".join(secrets.choice(alphabet) for _ in range(length))
        if cand not in seen:
            seen.add(cand)
            out.append(cand)
    return out


def extract_album_urls_from_text(
    text: str,
    *,
    base_url: str | None = None,
    host_filter: str | None = None,
) -> list[tuple[str, str]]:
    """Harvest `(album_id, absolute_url)` pairs from HTML, JSON, Markdown, or raw text."""
    if not text:
        return []
    norm_host = (host_filter or "").strip().lower()
    raw_candidates: list[str] = []
    for m in _HTML_A_HREF_RE.finditer(text):
        raw_candidates.append(m.group(1).strip())
    for m in _RAW_HTTP_URL_RE.finditer(text):
        raw_candidates.append(m.group(0).rstrip(".,;:!?)'\""))

    seen_ids: set[str] = set()
    results: list[tuple[str, str]] = []
    for cand in raw_candidates:
        if not cand or cand.startswith(("#", "javascript:", "mailto:", "data:")):
            continue
        abs_url = urljoin(base_url, cand) if base_url else cand
        if not abs_url.lower().startswith(("http://", "https://")):
            continue
        parsed = urlsplit(abs_url)
        host = (parsed.netloc or "").lower()
        if norm_host and host != norm_host:
            continue
        if classify_url_kind(abs_url) != "album":
            continue
        aid = extract_album_id_from_url(abs_url)
        if aid and aid not in seen_ids:
            seen_ids.add(aid)
            clean = urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", ""))
            results.append((aid, clean))
    return results


def decode_id(token: str, alphabet: str) -> int:
    """Decode an alphanumeric identifier `token` under `alphabet` into a non-negative integer."""
    if not token:
        raise ValueError("Identifier token cannot be empty")
    base = len(alphabet)
    index_map = {ch: idx for idx, ch in enumerate(alphabet)}
    val = 0
    for ch in token:
        if ch not in index_map:
            raise ValueError(f"Character {ch!r} in token {token!r} is not in alphabet {alphabet!r}")
        val = val * base + index_map[ch]
    return val


def encode_id(value: int, alphabet: str, width: int = 0) -> str:
    """Encode a non-negative integer into `alphabet`, left-padding with `alphabet[0]` to `width`."""
    if value < 0:
        raise ValueError("Cannot encode negative identifier value")
    base = len(alphabet)
    if value == 0:
        encoded = alphabet[0]
    else:
        chars: list[str] = []
        n = value
        while n > 0:
            n, rem = divmod(n, base)
            chars.append(alphabet[rem])
        encoded = "".join(reversed(chars))
    if width > len(encoded):
        encoded = (alphabet[0] * (width - len(encoded))) + encoded
    return encoded


def extract_gallery_template(raw_url: str) -> tuple[str, str]:
    """Split a gallery URL like `https://pixhost.to/gallery/LpsJ7` into `(template, seed_id)`.

    If `{}` is already present in the URL, returns `(clean_url, "")`.
    """
    clean_url = sanitize_input_url(raw_url)
    if "{}" in clean_url:
        return (clean_url, "")
    parts = urlsplit(clean_url)
    stripped_path = parts.path.rstrip("/")
    if not stripped_path or "/" not in stripped_path:
        return (f"{clean_url.rstrip('/')}/{{}}", "")
    parent_path, _, leaf = stripped_path.rpartition("/")
    if not leaf:
        return (f"{clean_url.rstrip('/')}/{{}}", "")
    tpl_path = f"{parent_path}/{{}}"
    tpl = urlunsplit((parts.scheme, parts.netloc, tpl_path, parts.query, parts.fragment))
    return (tpl, leaf)


def _expand_bracket_group(spec: str) -> list[str]:
    """Expand a single bracket expression like `J-K`, `0-9`, `7,8,9`, or `A-C,0-2`."""
    out: list[str] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if len(part) == 3 and part[1] == "-":
            lo, hi = ord(part[0]), ord(part[2])
            if lo > hi:
                lo, hi = hi, lo
            out.extend(chr(c) for c in range(lo, hi + 1))
        else:
            out.append(part)
    return list(dict.fromkeys(out))


def expand_id_pattern(pattern: str, max_ids: int = 10000) -> list[str]:
    """Expand bracketed ID patterns such as `Lps[J-K][0-9]` into an ordered list of IDs."""
    if not pattern or not pattern.strip():
        return []
    pat = pattern.strip()
    if re.search(r"\[\s*\]", pat):
        raise ValueError(f"Empty bracket group in pattern {pattern!r}")
    segments: list[list[str]] = []
    pos = 0
    for m in _PATTERN_BRACKET_RE.finditer(pat):
        if m.start() > pos:
            segments.append([pat[pos : m.start()]])
        expanded = _expand_bracket_group(m.group(1))
        if not expanded:
            raise ValueError(f"Empty bracket group in pattern {pattern!r}")
        segments.append(expanded)
        pos = m.end()
    if pos < len(pat):
        segments.append([pat[pos:]])

    total = 1
    for seg in segments:
        total *= len(seg)
        if total > max_ids:
            raise ValueError(
                f"Pattern {pattern!r} expands to >{max_ids} identifiers; raise --max-ids or narrow the pattern"
            )
    return ["".join(combo) for combo in itertools.product(*segments)]


def generate_identifier_sequence(
    seed_id: str = "",
    *,
    alphabet_spec: str = "base62",
    steps: int = 0,
    radius: int = 0,
    end_id: str | None = None,
    explicit_ids: list[str] | None = None,
    pattern: str | None = None,
    max_ids: int = 10000,
) -> list[str]:
    """Generate a deterministic, deduplicated list of gallery identifiers.

    Combines any combination of:
      1. `explicit_ids` (e.g. `["LpsJ7", "LpsJ8", "LpsK1"]`)
      2. `pattern` (e.g. `"Lps[J-K][0-9]"`)
      3. `seed_id` + `end_id` range, or `seed_id` + `radius` (+/- around seed),
         or `seed_id` + `steps` (forward steps from seed) under `alphabet_spec`.
    """
    if max_ids < 1:
        raise ValueError("max_ids must be >= 1")

    seen: set[str] = set()
    ordered: list[str] = []

    def add_id(tok: str) -> None:
        cleaned = tok.strip()
        if cleaned and cleaned not in seen:
            if len(ordered) >= max_ids:
                raise ValueError(
                    f"Identifier count exceeds max_ids={max_ids}; narrow range or pass --max-ids"
                )
            seen.add(cleaned)
            ordered.append(cleaned)

    if explicit_ids:
        for item in explicit_ids:
            add_id(item)

    if pattern:
        for item in expand_id_pattern(pattern, max_ids=max_ids):
            add_id(item)

    if seed_id and (end_id is not None or radius > 0 or steps > 0 or not ordered):
        alphabet = resolve_alphabet(alphabet_spec)
        width = len(seed_id)
        if end_id is not None:
            start_num = decode_id(seed_id, alphabet)
            end_num = decode_id(end_id.strip(), alphabet)
            lo, hi = (start_num, end_num) if start_num <= end_num else (end_num, start_num)
            if (hi - lo + 1) > max_ids:
                raise ValueError(
                    f"Range {seed_id}..{end_id} spans {hi - lo + 1} IDs (exceeds max_ids={max_ids})"
                )
            rng = range(start_num, end_num + 1) if start_num <= end_num else range(start_num, end_num - 1, -1)
            for n in rng:
                add_id(encode_id(n, alphabet, width=width))
        elif radius > 0:
            center = decode_id(seed_id, alphabet)
            lo = max(0, center - radius)
            hi = center + radius
            for n in range(lo, hi + 1):
                add_id(encode_id(n, alphabet, width=width))
        elif steps > 0:
            start_num = decode_id(seed_id, alphabet)
            for n in range(start_num, start_num + steps + 1):
                add_id(encode_id(n, alphabet, width=width))
        else:
            add_id(seed_id)

    return ordered


def build_candidate_wordlist(
    *,
    seed_id: str = "",
    alphabet_spec: str = "base62",
    steps: int = 0,
    radius: int = 0,
    end_id: str | None = None,
    explicit_ids: list[str] | None = None,
    pattern: str | None = None,
    sample_random: int = 0,
    random_length: int | None = None,
    max_ids: int = 10000,
) -> list[str]:
    """Build a deduplicated list of candidate slugs from deterministic sequences and/or CSPRNG sampling."""
    has_deterministic = any((
        end_id is not None,
        radius > 0,
        steps > 0,
        bool(explicit_ids),
        bool(pattern),
    ))
    ordered: list[str] = []
    seen: set[str] = set()

    if has_deterministic or (seed_id and sample_random <= 0):
        for tok in generate_identifier_sequence(
            seed_id,
            alphabet_spec=alphabet_spec,
            steps=steps,
            radius=radius,
            end_id=end_id,
            explicit_ids=explicit_ids,
            pattern=pattern,
            max_ids=max_ids,
        ):
            if tok not in seen:
                seen.add(tok)
                ordered.append(tok)

    if sample_random > 0 and len(ordered) < max_ids:
        remaining = max_ids - len(ordered)
        eff_len = random_length if (random_length and random_length > 0) else (len(seed_id) if seed_id else 11)
        for tok in generate_random_identifiers(
            min(int(sample_random), remaining),
            eff_len,
            alphabet_spec,
            skip_ids=seen,
        ):
            if tok not in seen:
                seen.add(tok)
                ordered.append(tok)

    return ordered


# --- Pixhost & Generic Gallery Parsing + Soft-404 Classification ---
def normalize_target_type(value: str | None) -> str:
    """Normalize `--target-type` into `'all'`, `'albums'`, or `'images'`."""
    raw = (value or "all").strip().lower()
    if raw == "galleries":
        return "albums"
    if raw not in ("all", "albums", "images"):
        raise ValueError(f"Invalid target_type {value!r}; expected one of all, albums, galleries, images")
    return raw


def normalize_direction(value: str | None) -> str:
    """Normalize `--direction` into `'both'`, `'asc'`, or `'desc'`."""
    raw = (value or "both").strip().lower()
    if raw not in DIRECTION_CHOICES:
        raise ValueError(f"Invalid direction {value!r}; expected one of {', '.join(DIRECTION_CHOICES)}")
    return raw


def is_goonbox_url(url: str) -> bool:
    """Return True if `url` targets goonbox.cr (or any subdomain)."""
    try:
        return bool(_GOONBOX_HOST_RE.search(urlparse(url).hostname or ""))
    except Exception:
        return False


def extract_goonbox_album_slug(url: str) -> str | None:
    """Extract album slug from `https://goonbox.cr/a/<slug>` (or `/a/<slug>` on local mock hosts)."""
    try:
        m = _GOONBOX_ALBUM_PATH_RE.match(urlparse(url).path or "")
        return m.group(1) if m else None
    except Exception:
        return None


def extract_goonbox_image_id(url: str) -> str | None:
    """Extract image ID from `https://goonbox.cr/img/<id>`."""
    try:
        m = _GOONBOX_IMG_PATH_RE.match(urlparse(url).path or "")
        return m.group(1) if m else None
    except Exception:
        return None


def extract_album_id_from_url(url: str) -> str | None:
    """Extract the gallery/album identifier from Pixhost, Goonbox, or generic album URLs."""
    path = (urlparse(url).path or "").rstrip("/")
    m = _PIXHOST_GALLERY_PATH_RE.search(path) or _GOONBOX_ALBUM_PATH_RE.match(path)
    if m:
        return m.group(1)
    if _ALBUM_PATH_RE.search(path):
        leaf = path.rsplit("/", 1)[-1]
        return leaf or None
    return None


def classify_url_kind(url: str) -> str:
    """Classify a URL as `'image'`, `'album'`, or `'other'`."""
    cleaned = (url or "").strip()
    if not cleaned:
        return "other"
    parsed = urlparse(cleaned)
    path = parsed.path or ""
    if (
        _PIXHOST_THUMB_RE.match(cleaned)
        or _DIRECT_ASSET_EXT_RE.search(cleaned)
        or "/show/" in path.lower()
        or _GOONBOX_IMG_PATH_RE.match(path)
    ):
        return "image"
    if _PIXHOST_GALLERY_PATH_RE.search(path) or _GOONBOX_ALBUM_PATH_RE.match(path) or _ALBUM_PATH_RE.search(path):
        return "album"
    return "other"


def filter_urls_by_target_type(urls, target_type: str = "all") -> set[str]:
    """Filter an iterable of URLs by `'all'`, `'albums'`/`'galleries'`, or `'images'`."""
    norm = normalize_target_type(target_type)
    url_set = set(urls)
    if norm == "all":
        return url_set
    if norm == "albums":
        return {u for u in url_set if classify_url_kind(u) == "album"}
    return {u for u in url_set if classify_url_kind(u) == "image"}


def normalize_pixhost_image_url(url: str) -> str:
    """Convert a Pixhost thumbnail URL (`tN.pixhost.to/thumbs/...`) to its full image URL."""
    m = _PIXHOST_THUMB_RE.match(url.strip())
    if not m:
        return url
    return f"{m.group(1)}img{m.group(2)}.{m.group(3)}/images/{m.group(4)}"


def _is_next_link_text(text: str) -> bool:
    """Return True for strict pagination link texts: 'next', 'next page', 'next »', '>', '»'.

    Guards against hijacking unrelated anchors whose text merely *contains* 'next'
    (e.g. 'next album', 'next post about cats'). Only `rel="next"` attributes and
    these strict texts qualify as pagination links.
    """
    tokens = [t for t in re.split(r"\s+", (text or "").strip().lower()) if t]
    if not tokens:
        return False
    if set(tokens) <= {">", "»", "→", "›", ">>"}:
        return True
    if tokens[0] != "next":
        return False
    return all(t in {"page", "»", ">", "→", "›", ">>"} for t in tokens[1:])


def parse_gallery_page(base_url: str, html_text: str) -> dict:
    """Parse a gallery HTML page into structured metadata, media assets, pagination, and child galleries."""
    title = ""
    raw_imgs: list[str] = []
    raw_links: list[str] = []
    next_page_url: str | None = None

    bs_cls = _load_bs4()
    if bs_cls is not None:
        try:
            soup = bs_cls(html_text, "lxml")
        except FeatureNotFound:
            soup = bs_cls(html_text, "html.parser")
        if soup.title and soup.title.string:
            title = " ".join(str(soup.title.string).split())
        else:
            h1 = soup.find("h1") or soup.find("h2")
            if h1:
                title = " ".join(h1.get_text(" ", strip=True).split())
        for img in soup.find_all("img"):
            for attr in ("src", "data-src", "data-original", "data-lazy-src"):
                val = img.get(attr)
                if val:
                    raw_imgs.append(str(val))
        for meta in soup.find_all("meta"):
            if str(meta.get("property", "")).lower() in ("og:image", "twitter:image"):
                content = meta.get("content")
                if content:
                    raw_imgs.append(str(content))
        rel_next_href: str | None = None
        text_next_href: str | None = None
        for a_tag in soup.find_all("a", href=True):
            href = str(a_tag["href"])
            raw_links.append(href)
            rel_val = a_tag.get("rel") or []
            rel_tokens = {r.lower() for r in rel_val} if isinstance(rel_val, list) else {str(rel_val).lower()}
            if "next" in rel_tokens:
                if rel_next_href is None:
                    rel_next_href = href
            elif text_next_href is None and _is_next_link_text(a_tag.get_text(" ", strip=True)):
                text_next_href = href
        chosen_next = rel_next_href or text_next_href
        if chosen_next:
            cand = urljoin(base_url, chosen_next).split("#", 1)[0]
            if cand != base_url and cand.startswith("http"):
                next_page_url = cand
    else:
        tm = _HTML_TITLE_RE.search(html_text)
        if tm:
            title = " ".join(re.sub(r"<[^>]+>", " ", tm.group(1)).split())
        raw_imgs.extend(_HTML_IMG_SRC_RE.findall(html_text))
        raw_links.extend(_HTML_A_HREF_RE.findall(html_text))
        nm = _HTML_NEXT_LINK_RE.search(html_text)
        if nm:
            href = nm.group(1) or nm.group(2)
            cand = urljoin(base_url, href).split("#", 1)[0]
            if cand != base_url and cand.startswith("http"):
                next_page_url = cand

    raw_imgs.extend(_RAW_ASSET_URL_RE.findall(html_text))

    thumbnails: set[str] = set()
    images: set[str] = set()
    show_links: set[str] = set()
    child_galleries: set[str] = set()
    base_host = urlparse(base_url).netloc.lower()

    for img_ref in raw_imgs:
        abs_img = urljoin(base_url, img_ref).split("#", 1)[0]
        if not abs_img.startswith(("http://", "https://")):
            continue
        if "/show/" in urlparse(abs_img).path:
            show_links.add(abs_img)
            continue
        if _PIXHOST_THUMB_RE.match(abs_img):
            thumbnails.add(abs_img)
            images.add(normalize_pixhost_image_url(abs_img))
        elif _DIRECT_ASSET_EXT_RE.search(abs_img):
            images.add(abs_img)

    for link_ref in raw_links:
        abs_link = urljoin(base_url, link_ref).split("#", 1)[0]
        if not abs_link.startswith(("http://", "https://")):
            continue
        parsed_link = urlparse(abs_link)
        if "/show/" in parsed_link.path or _GOONBOX_IMG_PATH_RE.match(parsed_link.path or ""):
            show_links.add(abs_link)
        elif _DIRECT_ASSET_EXT_RE.search(abs_link):
            images.add(normalize_pixhost_image_url(abs_link))
        elif parsed_link.netloc.lower() == base_host and (
            _PIXHOST_GALLERY_PATH_RE.search(parsed_link.path)
            or _GOONBOX_ALBUM_PATH_RE.match(parsed_link.path or "")
            or _ALBUM_PATH_RE.search(parsed_link.path or "")
        ):
            if parsed_link.path.rstrip("/") != urlparse(base_url).path.rstrip("/"):
                child_galleries.add(f"{parsed_link.scheme}://{parsed_link.netloc}{parsed_link.path.rstrip('/')}")

    return {
        "title": title,
        "images": sorted(images),
        "thumbnails": sorted(thumbnails),
        "show_links": sorted(show_links),
        "child_galleries": sorted(child_galleries),
        "next_page_url": next_page_url,
    }


def classify_gallery_response(
    url: str,
    status_code: int | None,
    html_text: str,
    parsed: dict,
    extra_markers: tuple[str, ...] | list[str] = (),
) -> tuple[str, str]:
    """Classify a crawled gallery response as valid, not_found, soft_404, empty, rate_limited, or error."""
    if status_code is None:
        return ("error", "transport_error")
    if status_code == 404 or status_code == 410:
        return ("not_found", f"http_{status_code}")
    if status_code == 429:
        return ("rate_limited", "http_429")
    if status_code >= 400:
        return ("error", f"http_{status_code}")

    title_lower = (parsed.get("title") or "").lower()
    snippet_lower = html_text[:8192].lower()
    item_count = len(parsed.get("images", [])) + len(parsed.get("show_links", []))
    norm_extra = tuple(m.strip().lower() for m in extra_markers if m and m.strip())

    if item_count == 0:
        for marker in (*_SOFT_404_MARKERS, *norm_extra):
            if marker in title_lower or marker in snippet_lower:
                return ("soft_404", marker)
        return ("empty", "zero_media_items")

    return ("valid", "ok")


# --- Persistent, Resumable, Idempotent Site Index / Map ---
class SiteIndex:
    """Structured site map for crawled galleries with atomic JSON/Markdown/URL persistence."""

    def __init__(
        self,
        seed_url: str = "",
        template: str = "",
        alphabet: str = "base62",
    ):
        now = _utc_now_iso()
        self.meta: dict = {
            "schema_version": "1.0",
            "seed_url": seed_url,
            "template": template,
            "alphabet": alphabet,
            "created_at": now,
            "updated_at": now,
        }
        self.galleries: dict[str, dict] = {}
        self.probed_ids: set[str] = set()
        self.frontier_queue: list[dict] = []
        self.cursor: dict | None = None

    @classmethod
    def load(cls, path: Path) -> "SiteIndex":
        raw = json.loads(path.read_text(encoding="utf-8"))
        meta = raw.get("meta", {})
        idx = cls(
            seed_url=meta.get("seed_url", ""),
            template=meta.get("template", ""),
            alphabet=meta.get("alphabet", "base62"),
        )
        idx.meta.update(meta)
        for gid, rec in (raw.get("galleries") or {}).items():
            idx.galleries[gid] = dict(rec)
            idx.probed_ids.add(gid)
        for gid in raw.get("probed_ids") or []:
            idx.probed_ids.add(str(gid))
        if isinstance(raw.get("frontier_queue"), list):
            idx.frontier_queue = [dict(item) for item in raw["frontier_queue"] if isinstance(item, dict) and item.get("url")]
        if isinstance(raw.get("cursor"), dict):
            idx.cursor = dict(raw["cursor"])
        return idx

    def advance_auto_cursor(
        self,
        seed_id: str,
        alphabet_spec: str,
        batch_size: int,
        *,
        direction: str = "both",
        skip_ids: set[str] | None = None,
        max_scan: int = 500000,
    ) -> list[str]:
        """Advance persistent Base-N cursor (`both`, `asc`, or `desc`) by `batch_size` UNSEEN IDs."""
        if not seed_id or batch_size < 1:
            return []
        norm_dir = normalize_direction(direction)
        alphabet = resolve_alphabet(alphabet_spec)
        width = len(seed_id)
        seen = set(self.probed_ids)
        if skip_ids:
            seen.update(skip_ids)

        wave_ids: list[str] = []
        scanned = 0
        scan_limit = max(int(max_scan), len(seen) * 4 + batch_size * 20)

        if not self.cursor or self.cursor.get("seed_id") != seed_id or self.cursor.get("alphabet") != alphabet_spec:
            center = decode_id(seed_id, alphabet)
            lo = center
            hi = center
            self.cursor = {
                "seed_id": seed_id,
                "seed_num": center,
                "lo": lo,
                "hi": hi,
                "alphabet": alphabet_spec,
                "direction": norm_dir,
                "width": width,
                "waves_completed": 0,
            }
            center_id = encode_id(center, alphabet, width=width)
            if center_id not in seen:
                wave_ids.append(center_id)
                seen.add(center_id)
        else:
            lo = int(self.cursor["lo"])
            hi = int(self.cursor["hi"])
            self.cursor["direction"] = norm_dir

        while len(wave_ids) < batch_size and scanned < scan_limit:
            progressed = False
            if norm_dir in ("both", "asc"):
                hi += 1
                scanned += 1
                progressed = True
                hi_id = encode_id(hi, alphabet, width=width)
                if hi_id not in seen:
                    wave_ids.append(hi_id)
                    seen.add(hi_id)
                    if len(wave_ids) >= batch_size:
                        break
            if norm_dir in ("both", "desc") and lo > 0:
                lo -= 1
                scanned += 1
                progressed = True
                lo_id = encode_id(lo, alphabet, width=width)
                if lo_id not in seen:
                    wave_ids.append(lo_id)
                    seen.add(lo_id)
            if not progressed:
                break

        self.cursor["lo"] = lo
        self.cursor["hi"] = hi
        self.cursor["waves_completed"] = int(self.cursor.get("waves_completed", 0)) + 1
        self.meta["updated_at"] = _utc_now_iso()
        return wave_ids

    def merge_record(self, record: dict) -> None:
        gid = str(record["id"])
        self.probed_ids.add(gid)
        prev = self.galleries.get(gid)
        merged = dict(record)
        if prev:
            for list_key in ("images", "thumbnails", "show_links", "child_galleries"):
                combined = sorted(set(prev.get(list_key) or []) | set(merged.get(list_key) or []))
                merged[list_key] = combined
            if not merged.get("title") and prev.get("title"):
                merged["title"] = prev["title"]
            merged["pages_crawled"] = max(int(prev.get("pages_crawled") or 0), int(merged.get("pages_crawled") or 0))
            if prev.get("classification") == "valid" and merged.get("classification") in ("error", "rate_limited"):
                merged["classification"] = "valid"
            merged["item_count"] = len(merged["images"]) if merged["images"] else len(merged["show_links"])
        self.galleries[gid] = merged
        self.meta["updated_at"] = _utc_now_iso()

    def valid_galleries(self) -> list[dict]:
        return [
            self.galleries[gid]
            for gid in sorted(self.galleries)
            if self.galleries[gid].get("classification") == "valid"
        ]

    def all_asset_urls(self, target_type: str = "all") -> set[str]:
        norm = normalize_target_type(target_type)
        urls: set[str] = set()
        for rec in self.valid_galleries():
            if norm == "albums":
                if rec.get("url"):
                    urls.add(rec["url"])
                urls.update(rec.get("child_galleries") or [])
            else:
                urls.update(rec.get("images") or [])
                if not rec.get("images"):
                    urls.update(rec.get("show_links") or [])
        return urls

    def summary_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {
            "probed": len(self.probed_ids),
            "valid": 0,
            "not_found": 0,
            "soft_404": 0,
            "empty": 0,
            "rate_limited": 0,
            "error": 0,
            "total_assets": len(self.all_asset_urls()),
        }
        for rec in self.galleries.values():
            cls_name = rec.get("classification", "error")
            if cls_name in counts:
                counts[cls_name] += 1
            else:
                counts["error"] += 1
        return counts

    def to_dict(self) -> dict:
        return {
            "meta": {**self.meta, "counts": self.summary_counts()},
            "cursor": self.cursor,
            "frontier_queue": list(self.frontier_queue),
            "probed_ids": sorted(self.probed_ids),
            "galleries": {k: self.galleries[k] for k in sorted(self.galleries)},
        }

    def save_json(self, path: Path) -> None:
        payload = json.dumps(self.to_dict(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        _atomic_write_text(path, payload)

    def render_markdown(self, target_type: str = "all") -> str:
        norm = normalize_target_type(target_type)
        counts = self.summary_counts()
        lines = [
            "# Site Index / Gallery Map",
            "",
            f"- **Seed URL:** `{self.meta.get('seed_url', '')}`",
            f"- **Template:** `{self.meta.get('template', '')}`",
            f"- **Alphabet:** `{self.meta.get('alphabet', 'base62')}`",
            f"- **Target Filter:** `{norm}`",
            f"- **Updated:** `{self.meta.get('updated_at', '')}`",
            (
                f"- **Counts:** {counts['probed']} probed · {counts['valid']} valid · "
                f"{counts['not_found']} not found · {counts['soft_404']} soft-404 · "
                f"{counts['empty']} empty · {counts['error'] + counts['rate_limited']} errors · "
                f"{counts['total_assets']} unique assets"
            ),
            "",
            "## Valid Galleries",
            "",
        ]
        valid = self.valid_galleries()
        if not valid:
            lines.append("_No valid galleries discovered yet._")
        else:
            lines.append("| ID | Title | Items | Pages | URL |")
            lines.append("| --- | --- | ---: | ---: | --- |")
            for rec in valid:
                safe_title = (rec.get("title") or "(untitled)").replace("|", "\\|")
                lines.append(
                    f"| `{rec['id']}` | {safe_title} | {rec.get('item_count', 0)} | "
                    f"{rec.get('pages_crawled', 1)} | {rec.get('url', '')} |"
                )
            lines.append("")
            lines.append("## Gallery Tree")
            lines.append("")
            for rec in valid:
                lines.append(f"- **{rec['id']}** — {rec.get('title') or '(untitled)'} ({rec.get('url', '')})")
                if norm != "albums":
                    for img in (rec.get("images") or [])[:10]:
                        lines.append(f"  - `{img}`")
                    extra = len(rec.get("images") or []) - 10
                    if extra > 0:
                        lines.append(f"  - _... and {extra} more asset(s)_")
        return "\n".join(lines) + "\n"

    def save_markdown(self, path: Path, target_type: str = "all") -> None:
        _atomic_write_text(path, self.render_markdown(target_type=target_type))


# --- Intelligent Multi-Token URL Sanitization, Analysis & Formatting ---
def sanitize_input_url(raw_url: str) -> str:
    """Clean a user-supplied URL string (stripping quotes, brackets, and adding https://).

    Also repairs markdown-damaged pastes: a full ``[label](url)`` link resolves to the
    href target, and any trailing ``](...)`` fragment from a truncated paste is dropped.
    """
    cleaned = (raw_url or "").strip()

    # 1. Strip symmetric wrapping pairs: quotes, <>, (), []
    while len(cleaned) >= 2 and (
        (cleaned[0] == cleaned[-1] and cleaned[0] in ('"', "'", "`"))
        or (cleaned[0] == "<" and cleaned[-1] == ">")
        or (cleaned[0] == "(" and cleaned[-1] == ")")
        or (cleaned[0] == "[" and cleaned[-1] == "]")
    ):
        cleaned = cleaned[1:-1].strip()
    if cleaned and cleaned[-1] in ",;":
        cleaned = cleaned.rstrip(",;")

    # 2. Repair a full markdown link paste: [label](https://example.com/a/xyz)
    md_link = re.match(r"^\[[^\]]*\]\((\S+?)\)$", cleaned)
    if md_link:
        cleaned = md_link.group(1).strip()

    # 3. Repair a truncated/partial paste: "https://example.com/a/xyz](https://example.com/a/xyz)"
    if "](" in cleaned:
        cleaned = cleaned.split("](", 1)[0].strip()
        if cleaned.startswith("["):
            cleaned = cleaned[1:].strip()
        cleaned = cleaned.rstrip("]")
        if cleaned and cleaned[-1] in ",;":
            cleaned = cleaned.rstrip(",;")

    if not cleaned:
        return "https://www.example.com"
    if not cleaned.startswith(("http://", "https://")):
        cleaned = "https://" + cleaned.lstrip("/")
    return cleaned


def _is_hex_hash_token(token: str) -> bool:
    """Return True if `token` is a hexadecimal content/cache hash (e.g. `d369bc98`, `b8d3c251`)."""
    return len(token) >= 6 and bool(_HEX_HASH_RE.match(token))


def analyze_url_tokens(raw_url: str) -> list[dict]:
    """Extract and classify all candidate sequence tokens in `raw_url`."""
    url = sanitize_input_url(raw_url)
    if "{}" in url:
        return [{
            "template": url,
            "token": "{}",
            "value": 1,
            "pad": 0,
            "width": 0,
            "is_zero_padded": False,
            "kind": "explicit",
        }]

    candidates: list[dict] = []
    q_pos = url.find("?")
    f_pos = url.find("#")
    if q_pos != -1:
        parts = urlsplit(url)
        if parts.query:
            q_pairs = parse_qsl(parts.query, keep_blank_values=True)
            for idx, (k, v) in enumerate(q_pairs):
                if k.lower() in _QUERY_SEQ_KEYS and v.isdigit():
                    is_zp = len(v) > 1 and v[0] == "0"
                    q_copy = list(q_pairs)
                    q_copy[idx] = (k, "__BRUTE_SLOT__")
                    new_query = urlencode(q_copy).replace("__BRUTE_SLOT__", "{}")
                    tpl = urlunsplit((parts.scheme, parts.netloc, parts.path, new_query, parts.fragment))
                    candidates.append({
                        "template": tpl,
                        "token": v,
                        "value": int(v),
                        "pad": len(v) if is_zp else 0,
                        "width": len(v),
                        "is_zero_padded": is_zp,
                        "kind": "query",
                    })
        cut = q_pos if (f_pos == -1 or q_pos < f_pos) else f_pos
        base_part = url[:cut]
        tail_part = url[cut:]
    elif f_pos != -1:
        base_part = url[:f_pos]
        tail_part = url[f_pos:]
    else:
        base_part = url
        tail_part = ""

    dir_prefix, sep, basename = base_part.rpartition("/")
    if not basename:
        return candidates

    stem, dot, ext = basename.rpartition(".")
    if not dot:
        stem, ext = basename, ""
    else:
        ext = f".{ext}"

    raw_tokens = []
    for m in _STEM_TOKEN_RE.finditer(stem):
        tok_text = m.group(0)
        start, end = m.span()
        if tok_text.isdigit():
            raw_tokens.append((tok_text, start, end, True, False))
        elif _is_hex_hash_token(tok_text):
            raw_tokens.append((tok_text, start, end, False, True))
        else:
            mixed = _MIXED_PREFIX_NUM_RE.match(tok_text)
            if mixed:
                alpha_len = len(mixed.group("alpha"))
                digits_str = mixed.group("digits")
                raw_tokens.append((digits_str, start + alpha_len, end, True, False))
            else:
                raw_tokens.append((tok_text, start, end, False, False))

    digit_indices = [i for i, t in enumerate(raw_tokens) if t[3]]
    num_tokens_total = len(raw_tokens)
    num_digit_tokens = len(digit_indices)
    prefix_head = f"{dir_prefix}{sep}" if sep else ""
    suffix_tail = f"{ext}{tail_part}"

    for tok_idx in digit_indices:
        num_str, start, end, _, _ = raw_tokens[tok_idx]
        num_val = int(num_str)

        if tok_idx == num_tokens_total - 1 and num_digit_tokens > 1 and (
            (tok_idx > 0 and raw_tokens[tok_idx - 1][4]) or num_val in _COMMON_IMAGE_WIDTHS
        ):
            continue

        is_zp = len(num_str) > 1 and num_str[0] == "0"
        tpl = f"{prefix_head}{stem[:start]}{{}}{stem[end:]}{suffix_tail}"
        candidates.append({
            "template": tpl,
            "token": num_str,
            "value": num_val,
            "pad": len(num_str) if is_zp else 0,
            "width": len(num_str),
            "is_zero_padded": is_zp,
            "kind": "path",
        })

    return candidates


def infer_brute_template(
    url: str,
    min_val: int | None = None,
    max_val: int | None = None,
    pad: int | None = None,
) -> tuple[str, int, int]:
    """Format a concrete single URL into `(brute_template_url, detected_num, pad_width)`."""
    clean_url = sanitize_input_url(url)
    if "{}" in clean_url:
        return (clean_url, 1, pad or 0)

    candidates = analyze_url_tokens(clean_url)
    if not candidates:
        return (f"{clean_url}{{}}", 1, pad or 0)

    if len(candidates) == 1:
        c = candidates[0]
        resolved_pad = pad if (pad is not None and pad > 0) else (c["pad"] or c["width"] if c["is_zero_padded"] else 0)
        return (c["template"], c["value"], resolved_pad)

    pool = candidates
    if min_val is not None and max_val is not None:
        lo, hi = (min_val, max_val) if min_val <= max_val else (max_val, min_val)
        in_range = [c for c in pool if lo <= c["value"] <= hi]
        if in_range:
            pool = in_range

    if pad is not None and pad > 0:
        pad_matches = [c for c in pool if c["width"] == pad]
        if pad_matches:
            chosen = pad_matches[0]
            return (chosen["template"], chosen["value"], pad)

    zp_matches = [c for c in pool if c["is_zero_padded"]]
    chosen = zp_matches[0] if zp_matches else pool[0]
    resolved_pad = pad if (pad is not None and pad > 0) else chosen["pad"]
    return (chosen["template"], chosen["value"], resolved_pad)


def format_url_for_scraping(
    raw_url: str,
    mode: str = "auto",
    min_val: int | None = None,
    max_val: int | None = None,
    pad: int | None = None,
) -> dict:
    """Inspect and format any user-supplied URL for `--brute`, `--scrape`, or `--index` execution."""
    clean_url = sanitize_input_url(raw_url)
    concrete_url = clean_url.replace("{}", "1") if "{}" in clean_url else clean_url
    is_asset = bool(_DIRECT_ASSET_EXT_RE.search(concrete_url))
    candidates = analyze_url_tokens(clean_url)
    tpl, det_val, det_pad = infer_brute_template(
        clean_url, min_val=min_val, max_val=max_val, pad=pad
    )
    gallery_tpl, gallery_seed = extract_gallery_template(clean_url)

    slash_idx = concrete_url.rfind("/")
    parent_url = concrete_url[: slash_idx + 1] if slash_idx > 8 else concrete_url

    if mode in ("brute", "scrape", "index"):
        rec_mode = mode
    elif "{}" in clean_url or (is_asset and bool(candidates)):
        rec_mode = "brute"
    elif _PIXHOST_GALLERY_PATH_RE.search(urlparse(concrete_url).path) or _GOONBOX_ALBUM_PATH_RE.match(urlparse(concrete_url).path or ""):
        rec_mode = "index"
    else:
        rec_mode = "scrape"

    return {
        "clean_url": concrete_url,
        "brute_template": tpl,
        "gallery_template": gallery_tpl,
        "gallery_seed_id": gallery_seed,
        "detected_value": det_val,
        "detected_pad": det_pad,
        "all_candidates": candidates,
        "parent_gallery_url": parent_url,
        "is_direct_asset": is_asset,
        "recommended_mode": rec_mode,
    }


# --- Core Engine ---
class AkashaEnumerator:
    def __init__(
        self,
        headers,
        timeout: float = 15.0,
        proxies: list[str] | None = None,
        random_agent: bool = False,
        extra_soft_404_markers: list[str] | tuple[str, ...] | None = None,
    ):
        self.headers_dict = {
            "User-Agent": _USER_AGENT_POOL[0],
            "Accept": (
                "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,"
                "image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7"
            ),
            "Accept-Language": "en-US,en;q=0.9",
            "Upgrade-Insecure-Requests": "1",
        }

        for h in headers or []:
            if ":" in h:
                k, v = h.split(":", 1)
                self.headers_dict[k.strip()] = v.strip()

        self._has_custom_referer = any(k.lower() == "referer" for k in self.headers_dict)
        self._has_custom_ua = any(k.lower() == "user-agent" for k in (headers or []))
        self.random_agent = bool(random_agent) and not self._has_custom_ua
        self.proxies = list(dict.fromkeys(_normalize_proxy_entry(p) for p in (proxies or []) if _normalize_proxy_entry(p)))
        self.extra_soft_404_markers = tuple(
            m.strip().lower() for m in (extra_soft_404_markers or []) if m and m.strip()
        )
        self.timeout = float(timeout)
        self.client = None
        self._proxy_clients: list = []
        self._proxy_idx = 0
        self.found_urls: set[str] = set()
        self.site_index: SiteIndex | None = None

    def _build_httpx_client(self, proxy: str | None = None):
        assert httpx is not None
        limits = httpx.Limits(max_keepalive_connections=50, max_connections=100)
        kwargs: dict = {
            "headers": self.headers_dict,
            "limits": limits,
            "timeout": self.timeout,
            "follow_redirects": True,
        }
        if proxy:
            kwargs["proxy"] = proxy
        try:
            return httpx.AsyncClient(http2=True, **kwargs)
        except ImportError:
            return httpx.AsyncClient(http2=False, **kwargs)

    async def __aenter__(self):
        if httpx is not None:
            if self.proxies:
                self._proxy_clients = [self._build_httpx_client(px) for px in self.proxies]
                self.client = self._proxy_clients[0]
            else:
                self.client = self._build_httpx_client(None)
        else:
            if self.proxies:
                self._proxy_clients = [
                    _StdlibAsyncClient(headers=self.headers_dict, timeout=self.timeout, proxy=px)
                    for px in self.proxies
                ]
                self.client = self._proxy_clients[0]
            else:
                self.client = _StdlibAsyncClient(headers=self.headers_dict, timeout=self.timeout)
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        seen_clients: set[int] = set()
        for c in (*self._proxy_clients, self.client):
            if c is not None and id(c) not in seen_clients:
                seen_clients.add(id(c))
                await c.aclose()
        self._proxy_clients.clear()
        self.client = None

    def _next_client(self):
        if self._proxy_clients:
            c = self._proxy_clients[self._proxy_idx % len(self._proxy_clients)]
            self._proxy_idx += 1
            return c
        return self.client

    def _inject_dynamic_headers(self, base_headers: dict | None = None) -> dict:
        merged = dict(base_headers or {})
        if self.random_agent and "User-Agent" not in merged:
            merged["User-Agent"] = random.choice(_USER_AGENT_POOL)
        return merged

    async def _pre_flight(self, target_url: str):
        client = self._next_client()
        if not client:
            return
        clean_target = sanitize_input_url(target_url).replace("{}", "1")
        parsed = urlparse(clean_target)
        base_target = f"{parsed.scheme}://{parsed.netloc}/"
        try:
            print(
                f"{CYAN}[Ψ] Executing pre-flight request to establish session state...{RESET}"
            )
            hdrs = self._inject_dynamic_headers()
            await client.get(base_target, headers=hdrs or None)
        except _HTTP_REQUEST_ERRORS as e:
            print(f"{YELLOW}[-] Pre-flight warning: {e}{RESET}")

    def _build_probe_headers(self, url: str) -> dict:
        request_headers = dict(_STATIC_PROBE_HEADERS)
        if not self._has_custom_referer:
            slash_idx = url.rfind("/")
            request_headers["Referer"] = url[: slash_idx + 1] if slash_idx != -1 else url
        if self.random_agent:
            request_headers["User-Agent"] = random.choice(_USER_AGENT_POOL)
        return request_headers

    async def _check_status(self, url: str):
        client = self._next_client()
        if not client:
            return None
        try:
            request_headers = self._build_probe_headers(url)
            async with client.stream("GET", url, headers=request_headers) as resp:
                if resp.status_code in (200, 206):
                    return 200
                return resp.status_code
        except _HTTP_REQUEST_ERRORS:
            return None

    async def _fetch_with_retry(
        self,
        url: str,
        *,
        max_retries: int = 3,
        base_delay: float = 0.5,
        referer: str | None = None,
    ):
        """Fetch a full page with Retry-After, proxy rotation, and exponential backoff on 429/503/transport faults."""
        if not self.client and not self._proxy_clients:
            return None

        last_resp = None
        for attempt in range(max_retries + 1):
            client = self._next_client()
            if not client:
                return None
            extra_headers = self._inject_dynamic_headers()
            if referer and not self._has_custom_referer:
                extra_headers["Referer"] = referer
            try:
                resp = await client.get(url, headers=extra_headers or None)
                last_resp = resp
                if resp.status_code in (429, 502, 503, 504) and attempt < max_retries:
                    retry_after_raw = _get_header_ci(resp.headers, "Retry-After", "")
                    wait_s = base_delay * (2 ** attempt)
                    if retry_after_raw.isdigit():
                        wait_s = min(float(retry_after_raw), 30.0)
                    wait_s += random.uniform(0.0, min(0.25, base_delay))
                    await asyncio.sleep(wait_s)
                    continue
                return resp
            except _HTTP_REQUEST_ERRORS:
                if attempt < max_retries:
                    wait_s = base_delay * (2 ** attempt) + random.uniform(0.0, min(0.25, base_delay))
                    await asyncio.sleep(wait_s)
                    continue
                return None
        return last_resp

    async def _brute_worker(
        self, url_pattern: str, unpadded_url: str, sem: asyncio.Semaphore
    ):
        async with sem:
            status = await self._check_status(url_pattern)
            if status == 200:
                print(f"{GREEN}[+] VALID:{RESET} {url_pattern}")
                self.found_urls.add(url_pattern)
                return

            if status in (404, 403) and url_pattern != unpadded_url:
                alt_status = await self._check_status(unpadded_url)
                if alt_status == 200:
                    print(f"{GREEN}[+] VALID (Unpadded):{RESET} {unpadded_url}")
                    self.found_urls.add(unpadded_url)
                    return
                print(f"{YELLOW}[-] INVALID (HTTP {alt_status}):{RESET} {unpadded_url}")
            elif status:
                print(f"{YELLOW}[-] INVALID (HTTP {status}):{RESET} {url_pattern}")
            else:
                print(f"{RED}[!] TIMEOUT:{RESET} {url_pattern}")

    async def run_brute(self, base_url: str, min_val: int, max_val: int, pad: int, target_type: str = "all"):
        base_url = sanitize_input_url(base_url)
        if min_val > max_val:
            min_val, max_val = max_val, min_val

        if "{}" not in base_url:
            base_url, _, inferred_pad = infer_brute_template(
                base_url, min_val=min_val, max_val=max_val, pad=pad
            )
            if pad == 0 and inferred_pad > 0:
                pad = inferred_pad

        print(
            f"\n{CYAN}[Ψ] Initiating Brute-Force Matrix (Range: {min_val}-{max_val}, Padding: {pad}){RESET}"
        )
        print(f"{CYAN}[Ψ] Formatted Target Template: {base_url}{RESET}")

        await self._pre_flight(base_url)

        sem = asyncio.Semaphore(50)
        tasks = [
            asyncio.create_task(
                self._brute_worker(
                    base_url.replace("{}", str(i).zfill(pad) if pad > 0 else str(i)),
                    base_url.replace("{}", str(i)),
                    sem,
                )
            )
            for i in range(min_val, max_val + 1)
        ]

        await asyncio.gather(*tasks)
        if normalize_target_type(target_type) != "all":
            self.found_urls = filter_urls_by_target_type(self.found_urls, target_type)

    def _extract_links_from_html(self, base_url: str, html_text: str) -> set[str]:
        extracted: set[str] = set()
        raw_links: list[str] = []
        bs_cls = _load_bs4()
        if bs_cls is not None:
            try:
                soup = bs_cls(html_text, "lxml")
            except FeatureNotFound:
                soup = bs_cls(html_text, "html.parser")
            for img in soup.find_all("img"):
                for attr in ("src", "data-src", "data-original", "data-lazy-src"):
                    val = img.get(attr)
                    if val:
                        raw_links.append(str(val))
            for source in soup.find_all("source", srcset=True):
                srcset = str(source["srcset"]).split(",")[0].strip().split(" ")[0]
                if srcset:
                    raw_links.append(srcset)
            for meta in soup.find_all("meta"):
                if str(meta.get("property", "")).lower() in ("og:image", "twitter:image"):
                    content = meta.get("content")
                    if content:
                        raw_links.append(str(content))
            for a_tag in soup.find_all("a", href=True):
                raw_links.append(str(a_tag["href"]))
        else:
            raw_links.extend(_HTML_IMG_SRC_RE.findall(html_text))
            raw_links.extend(_HTML_A_HREF_RE.findall(html_text))

        raw_links.extend(_RAW_ASSET_URL_RE.findall(html_text))
        for link in set(raw_links):
            absolute_url = urljoin(base_url, link).split("#", 1)[0]
            if absolute_url.startswith("http"):
                extracted.add(absolute_url)
        return extracted

    async def run_recursive(self, target_url: str, target_type: str = "all"):
        norm_target = normalize_target_type(target_type)
        formatted = format_url_for_scraping(target_url, mode="scrape")
        clean_url = formatted["clean_url"]
        print(
            f"\n{CYAN}[Ψ] Initiating Recursive DOM Extraction on: {clean_url} (Filter: {norm_target}){RESET}"
        )
        if not self.client and not self._proxy_clients:
            return

        await self._pre_flight(clean_url)

        if formatted["is_direct_asset"]:
            status = await self._check_status(clean_url)
            if status == 200 and norm_target in ("all", "images"):
                self.found_urls.add(clean_url)
                print(f"{GREEN}[+] EXTRACTED (Direct Asset):{RESET} {clean_url}")
            parent_url = formatted["parent_gallery_url"]
            if parent_url and parent_url != clean_url:
                try:
                    resp = await self._fetch_with_retry(parent_url)
                    if resp and resp.status_code == 200 and "<html" in resp.text[:1024].lower():
                        extracted = filter_urls_by_target_type(
                            self._extract_links_from_html(parent_url, resp.text),
                            norm_target,
                        )
                        for abs_url in sorted(extracted):
                            self.found_urls.add(abs_url)
                            print(f"{GREEN}[+] EXTRACTED:{RESET} {abs_url}")
                except Exception:
                    pass
            return

        # Goonbox-style single-image page (`/img/<id>`): resolve the original image URL
        # via `/api/images/<id>` first, falling back to DOM extraction below on failure.
        if extract_goonbox_image_id(clean_url) and norm_target in ("all", "images"):
            resolved = await self._resolve_goonbox_image(clean_url)
            if resolved:
                self.found_urls.add(resolved)
                print(f"{GREEN}[+] EXTRACTED (Goonbox API):{RESET} {resolved}")
                return
            print(
                f"{YELLOW}[-] /api/images/<id> resolution unavailable for {clean_url}; "
                f"falling back to DOM extraction.{RESET}"
            )

        try:
            resp = await self._fetch_with_retry(clean_url)
            if resp is None:
                raise _RequestError(f"Transport failure fetching {clean_url}")
            resp.raise_for_status()

            content_type = _get_header_ci(resp.headers, "Content-Type").lower()
            if content_type.startswith("image/"):
                if norm_target in ("all", "images"):
                    self.found_urls.add(clean_url)
                    print(f"{GREEN}[+] EXTRACTED (Direct Image):{RESET} {clean_url}")
                return

            extracted = filter_urls_by_target_type(
                self._extract_links_from_html(clean_url, resp.text),
                norm_target,
            )
            for absolute_url in sorted(extracted):
                self.found_urls.add(absolute_url)
                print(f"{GREEN}[+] EXTRACTED:{RESET} {absolute_url}")

        except Exception as e:
            print(f"{RED}[!] Extraction Failed: {e}{RESET}")

    async def _resolve_goonbox_image(self, img_url: str, *, max_retries: int = 3, retry_delay: float = 0.5) -> str | None:
        """Resolve a single goonbox.cr `/img/<id>` page via `/api/images/<id>`."""
        img_id = extract_goonbox_image_id(img_url)
        if not img_id or (not self.client and not self._proxy_clients):
            return None
        parsed_u = urlparse(img_url)
        api_url = f"{parsed_u.scheme}://{parsed_u.netloc}/api/images/{img_id}"
        resp = await self._fetch_with_retry(api_url, max_retries=max_retries, base_delay=retry_delay, referer=img_url)
        if not resp or resp.status_code != 200:
            return None
        try:
            data = json.loads(resp.text or "{}")
        except (ValueError, TypeError):
            return None
        return data.get("original_url") or data.get("thumb_url") or data.get("thumbnail") or data.get("thumb")

    async def _crawl_goonbox_album(
        self,
        gid: str,
        gallery_url: str,
        *,
        max_pages: int = 5,
        max_retries: int = 3,
        retry_delay: float = 0.5,
        delay: float = 0.0,
    ) -> dict | None:
        """Crawl a goonbox.cr `/a/<slug>` album via `/api/albums/<slug>/images?page=N`.

        Returns a normalized gallery record on API hit (200/404/410), or `None` to
        trigger HTML DOM fallback when the API is unavailable or non-JSON.
        """
        slug = extract_goonbox_album_slug(gallery_url)
        if not slug:
            return None
        parsed_u = urlparse(gallery_url)
        origin = f"{parsed_u.scheme}://{parsed_u.netloc}"

        async def fetch_api_page(page_num: int):
            if delay > 0:
                await asyncio.sleep(delay)
            api_url = f"{origin}/api/albums/{slug}/images?page={page_num}"
            return await self._fetch_with_retry(
                api_url,
                max_retries=max_retries,
                base_delay=retry_delay,
                referer=gallery_url,
            )

        first_resp = await fetch_api_page(1)
        if first_resp is None:
            return None
        if first_resp.status_code in (404, 410):
            return {
                "id": gid,
                "url": gallery_url,
                "final_url": gallery_url,
                "status_code": first_resp.status_code,
                "classification": "not_found",
                "reason": f"goonbox_api_http_{first_resp.status_code}",
                "title": "",
                "pages_crawled": 0,
                "item_count": 0,
                "images": [],
                "thumbnails": [],
                "show_links": [],
                "child_galleries": [],
                "content_sha256": "",
                "probed_at": _utc_now_iso(),
            }
        if first_resp.status_code != 200:
            return None
        try:
            first_data = json.loads(first_resp.text or "{}")
        except (ValueError, TypeError):
            return None
        if not isinstance(first_data, dict) or not isinstance(first_data.get("images"), list):
            return None

        images: set[str] = set()
        thumbnails: set[str] = set()
        show_links: set[str] = set()
        pages_crawled = 1

        def ingest_items(items: list) -> None:
            for item in items:
                if not isinstance(item, dict):
                    continue
                orig = item.get("original_url") or item.get("url")
                thumb = item.get("thumb_url") or item.get("thumbnail") or item.get("thumb")
                img_id = item.get("id") or item.get("image_id")
                if isinstance(orig, str) and orig.startswith(("http://", "https://")):
                    images.add(orig)
                elif isinstance(thumb, str) and thumb.startswith(("http://", "https://")):
                    images.add(thumb)
                if isinstance(thumb, str) and thumb.startswith(("http://", "https://")):
                    thumbnails.add(thumb)
                if img_id:
                    show_links.add(f"{origin}/img/{str(img_id).split('?')[0]}")

        ingest_items(first_data["images"])
        pagination = first_data.get("pagination") if isinstance(first_data.get("pagination"), dict) else {}
        last_page = min(max(1, int(pagination.get("last_page") or 1)), max(1, int(max_pages)))
        for page_num in range(2, last_page + 1):
            p_resp = await fetch_api_page(page_num)
            if not p_resp or p_resp.status_code != 200:
                break
            try:
                p_data = json.loads(p_resp.text or "{}")
            except (ValueError, TypeError):
                break
            if not isinstance(p_data, dict) or not isinstance(p_data.get("images"), list):
                break
            ingest_items(p_data["images"])
            pages_crawled += 1

        album_meta = first_data.get("album") if isinstance(first_data.get("album"), dict) else {}
        title = str(album_meta.get("title") or album_meta.get("name") or first_data.get("title") or f"goonbox_{slug}").strip()
        item_count = len(images) if images else len(show_links)
        classification = "valid" if item_count > 0 else "empty"
        return {
            "id": gid,
            "url": gallery_url,
            "final_url": gallery_url,
            "status_code": 200,
            "classification": classification,
            "reason": "goonbox_api_ok" if classification == "valid" else "zero_media_items",
            "title": title,
            "pages_crawled": pages_crawled,
            "item_count": item_count,
            "images": sorted(images),
            "thumbnails": sorted(thumbnails),
            "show_links": sorted(show_links),
            "child_galleries": [],
            "content_sha256": hashlib.sha256((first_resp.text or "").encode("utf-8", errors="replace")).hexdigest(),
            "probed_at": _utc_now_iso(),
        }

    async def _crawl_single_gallery(
        self,
        gid: str,
        gallery_url: str,
        *,
        max_pages: int = 5,
        max_retries: int = 3,
        retry_delay: float = 0.5,
        delay: float = 0.0,
    ) -> dict:
        """Crawl one gallery (Goonbox API or HTML DOM + bounded pagination) and return a normalized record."""
        if extract_goonbox_album_slug(gallery_url) and (is_goonbox_url(gallery_url) or "/a/" in urlparse(gallery_url).path):
            gbx_record = await self._crawl_goonbox_album(
                gid,
                gallery_url,
                max_pages=max_pages,
                max_retries=max_retries,
                retry_delay=retry_delay,
                delay=delay,
            )
            if gbx_record is not None:
                return gbx_record

        parsed_origin = urlparse(gallery_url)
        origin_ref = f"{parsed_origin.scheme}://{parsed_origin.netloc}/"
        if delay > 0:
            await asyncio.sleep(delay)

        resp = await self._fetch_with_retry(
            gallery_url,
            max_retries=max_retries,
            base_delay=retry_delay,
            referer=origin_ref,
        )
        if resp is None:
            return {
                "id": gid,
                "url": gallery_url,
                "final_url": gallery_url,
                "status_code": None,
                "classification": "error",
                "reason": "transport_error",
                "title": "",
                "pages_crawled": 0,
                "item_count": 0,
                "images": [],
                "thumbnails": [],
                "show_links": [],
                "child_galleries": [],
                "content_sha256": "",
                "probed_at": _utc_now_iso(),
            }

        final_url = str(resp.url)
        html_text = resp.text or ""
        parsed = parse_gallery_page(final_url, html_text)
        classification, reason = classify_gallery_response(
            final_url,
            resp.status_code,
            html_text,
            parsed,
            extra_markers=self.extra_soft_404_markers,
        )

        images = set(parsed["images"])
        thumbnails = set(parsed["thumbnails"])
        show_links = set(parsed["show_links"])
        child_galleries = set(parsed["child_galleries"])
        pages_crawled = 1
        visited_pages = {final_url.rstrip("/")}
        next_url = parsed.get("next_page_url")

        while classification == "valid" and next_url and pages_crawled < max_pages:
            norm_next = next_url.rstrip("/")
            if norm_next in visited_pages:
                break
            visited_pages.add(norm_next)
            if delay > 0:
                await asyncio.sleep(delay)
            page_resp = await self._fetch_with_retry(
                next_url,
                max_retries=max_retries,
                base_delay=retry_delay,
                referer=final_url,
            )
            if page_resp is None or page_resp.status_code >= 400:
                break
            page_parsed = parse_gallery_page(str(page_resp.url), page_resp.text or "")
            images.update(page_parsed["images"])
            thumbnails.update(page_parsed["thumbnails"])
            show_links.update(page_parsed["show_links"])
            child_galleries.update(page_parsed["child_galleries"])
            pages_crawled += 1
            next_url = page_parsed.get("next_page_url")

        item_count = len(images) if images else len(show_links)
        return {
            "id": gid,
            "url": gallery_url,
            "final_url": final_url,
            "status_code": resp.status_code,
            "classification": classification,
            "reason": reason,
            "title": parsed.get("title", ""),
            "pages_crawled": pages_crawled,
            "item_count": item_count,
            "images": sorted(images),
            "thumbnails": sorted(thumbnails),
            "show_links": sorted(show_links),
            "child_galleries": sorted(child_galleries),
            "content_sha256": hashlib.sha256(html_text.encode("utf-8", errors="replace")).hexdigest(),
            "probed_at": _utc_now_iso(),
        }

    async def _harvest_discovery_sources(
        self,
        sources: list[str],
        *,
        host_filter: str | None = None,
        max_retries: int = 3,
        retry_delay: float = 0.5,
        delay: float = 0.0,
    ) -> list[tuple[str, str]]:
        """Harvest album/gallery `(id, url)` seeds from live hub URLs or local text/HTML/JSON files."""
        harvested: list[tuple[str, str]] = []
        seen_ids: set[str] = set()
        for src_item in sources:
            item = (src_item or "").strip()
            if not item:
                continue
            text = ""
            base_url = None
            if item.lower().startswith(("http://", "https://")):
                if delay > 0:
                    await asyncio.sleep(delay)
                try:
                    resp = await self._fetch_with_retry(
                        item, max_retries=max_retries, base_delay=retry_delay
                    )
                except Exception as exc:
                    print(f"{YELLOW}[!] Discovery source fetch failed ({exc}): {item}{RESET}")
                    continue
                if resp is not None and resp.status_code == 200:
                    text = resp.text or ""
                    base_url = str(resp.url)
                else:
                    print(f"{YELLOW}[!] Discovery source fetch failed (HTTP {getattr(resp, 'status_code', 'err')}): {item}{RESET}")
                    continue
            else:
                local_path = Path(item)
                if not local_path.is_file():
                    print(f"{YELLOW}[!] Discovery file not found: {item}{RESET}")
                    continue
                text = local_path.read_text(encoding="utf-8", errors="replace")

            found = extract_album_urls_from_text(text, base_url=base_url, host_filter=host_filter)
            print(f"{CYAN}[Ψ] Discovery harvested {len(found)} album/gallery seeds from:{RESET} {item}")
            for aid, aurl in found:
                if aid not in seen_ids:
                    seen_ids.add(aid)
                    harvested.append((aid, aurl))
        return harvested

    async def run_index(
        self,
        target_url: str,
        *,
        alphabet: str = "base62",
        steps: int = 0,
        radius: int = 0,
        end_id: str | None = None,
        explicit_ids: list[str] | None = None,
        pattern: str | None = None,
        discover_from: list[str] | None = None,
        sample_random: int = 0,
        force_sequential: bool = False,
        concurrency: int = 10,
        delay: float = 0.0,
        max_pages: int = 5,
        max_ids: int = 10000,
        max_retries: int = 3,
        retry_delay: float = 0.5,
        follow_galleries: bool = False,
        walk: bool = False,
        auto_expand: bool = False,
        direction: str = "both",
        batch_size: int = 25,
        max_waves: int = 1,
        max_depth: int = 3,
        max_empty_streak: int = 0,
        index_out: str | None = None,
        map_out: str | None = None,
        resume: bool = False,
        overwrite: bool = False,
        target_type: str = "all",
        checkpoint_every: int = 25,
    ) -> SiteIndex:
        """Crawl galleries with persistent TreeWalker frontier and/or auto-expanding cursor."""
        norm_target = normalize_target_type(target_type)
        norm_dir = normalize_direction(direction)
        template, seed_id = extract_gallery_template(target_url)
        eff_alphabet = auto_resolve_alphabet_for_seed(seed_id, alphabet)
        if eff_alphabet != alphabet:
            print(f"{CYAN}[Ψ] Auto-upgraded alphabet '{alphabet}' -> '{eff_alphabet}' for URL-safe seed '{seed_id}'.{RESET}")
        alphabet = eff_alphabet
        enable_graph_walk = bool(follow_galleries or walk)
        target_host = (urlsplit(template).netloc or "").lower()

        keyspace_info = classify_identifier_keyspace(seed_id, alphabet) if seed_id else None
        effective_auto_expand = bool(auto_expand)
        effective_steps = int(steps)
        effective_radius = int(radius)
        if keyspace_info and keyspace_info["is_high_entropy"] and not force_sequential:
            if effective_auto_expand or effective_steps > 0 or effective_radius > 0:
                print(
                    f"{YELLOW}[!] HIGH-ENTROPY / CSPRNG SLUG DETECTED: '{seed_id}' "
                    f"(~{keyspace_info['bits']} bits, {keyspace_info['alphabet']} len={keyspace_info['length']}). "
                    f"Sequential stepping/--auto-expand paused to avoid 100% 404s; use --discover-from / --walk "
                    f"or pass --force-sequential to override.{RESET}"
                )
                effective_auto_expand = False
                effective_steps = 0
                effective_radius = 0

        index_path = Path(index_out) if index_out else None
        if not overwrite and index_path and index_path.is_file():
            site_index = SiteIndex.load(index_path)
            site_index.meta["template"] = template
            site_index.meta["alphabet"] = alphabet
        else:
            site_index = SiteIndex(seed_url=sanitize_input_url(target_url), template=template, alphabet=alphabet)
        site_index.meta["target_type"] = norm_target
        if keyspace_info:
            site_index.meta["keyspace"] = keyspace_info

        # Build initial wave from persisted frontier + discovery sources + explicit/range/pattern/random/auto-expand
        initial_items: list[tuple[str, str, int]] = []
        queued_ids: set[str] = set(site_index.probed_ids) if resume else set()

        if resume and site_index.frontier_queue:
            restored = list(site_index.frontier_queue)
            site_index.frontier_queue.clear()
            for node in restored:
                nid = str(node.get("id") or extract_album_id_from_url(node["url"]) or "")
                ndepth = int(node.get("depth") or 0)
                if nid and nid not in queued_ids and ndepth <= max_depth:
                    queued_ids.add(nid)
                    initial_items.append((nid, str(node["url"]), ndepth))

        if discover_from:
            harvested = await self._harvest_discovery_sources(
                list(discover_from),
                host_filter=target_host or None,
                max_retries=max_retries,
                retry_delay=retry_delay,
                delay=delay,
            )
            for gid, gurl in harvested:
                if gid not in queued_ids and len(queued_ids) < max_ids:
                    queued_ids.add(gid)
                    initial_items.append((gid, gurl, 0))

        if sample_random > 0:
            rand_len = len(seed_id) if seed_id else 5
            rand_ids = generate_random_identifiers(
                min(int(sample_random), max_ids),
                rand_len,
                alphabet,
                skip_ids=queued_ids,
            )
            for gid in rand_ids:
                if gid not in queued_ids and len(queued_ids) < max_ids:
                    queued_ids.add(gid)
                    initial_items.append((gid, template.replace("{}", gid), 0))

        has_explicit_seq = any((
            effective_steps > 0,
            effective_radius > 0,
            end_id is not None,
            bool(explicit_ids),
            bool(pattern),
        ))
        # Probe the seed gallery itself even when --discover-from already queued
        # other seeds (auto-expand covers the seed implicitly via its cursor).
        if has_explicit_seq or (seed_id and not effective_auto_expand):
            ids_to_probe = generate_identifier_sequence(
                seed_id,
                alphabet_spec=alphabet,
                steps=effective_steps,
                radius=effective_radius,
                end_id=end_id,
                explicit_ids=explicit_ids,
                pattern=pattern,
                max_ids=max_ids,
            )
            for gid in ids_to_probe:
                if gid not in queued_ids and len(queued_ids) < max_ids:
                    queued_ids.add(gid)
                    initial_items.append((gid, template.replace("{}", gid), 0))

        if enable_graph_walk and resume and not initial_items and site_index.galleries:
            for rec in site_index.galleries.values():
                for child_url in rec.get("child_galleries") or []:
                    cid = extract_album_id_from_url(child_url)
                    if cid and cid not in queued_ids and len(queued_ids) < max_ids:
                        queued_ids.add(cid)
                        initial_items.append((cid, child_url, 1))

        waves_run = 0
        if effective_auto_expand and not initial_items:
            if not seed_id:
                raise ValueError(
                    f"Cannot auto-expand from seedless URL '{target_url}' (template '{template}'). "
                    "Provide a concrete gallery/album seed URL such as https://pixhost.to/gallery/LpsJ7."
                )
            wave_ids = site_index.advance_auto_cursor(
                seed_id, alphabet, max(1, int(batch_size)), direction=norm_dir, skip_ids=queued_ids
            )
            waves_run += 1
            for gid in wave_ids:
                if gid not in queued_ids and len(queued_ids) < max_ids:
                    queued_ids.add(gid)
                    initial_items.append((gid, template.replace("{}", gid), 0))

        if not initial_items and not site_index.probed_ids:
            raise ValueError(
                "No gallery identifiers resolved. Provide a seed URL with an ID, --ids, --ids-file, --pattern, or --auto-expand."
            )

        proxy_summary = f", Proxies: {len(self.proxies)}" if self.proxies else ""
        ua_summary = ", RandomUA: True" if self.random_agent else ""
        dir_summary = f"({norm_dir})" if effective_auto_expand else ""
        print(
            f"\n{CYAN}[Ψ] Initiating Gallery Site-Index Crawl "
            f"(Initial Wave: {len(initial_items)}, Already Probed: {len(site_index.probed_ids)}, "
            f"Alphabet: {alphabet}, Concurrency: {concurrency}, Walk: {enable_graph_walk}, "
            f"AutoExpand: {effective_auto_expand}{dir_summary}{proxy_summary}{ua_summary}){RESET}"
        )
        print(f"{CYAN}[Ψ] Template: {template}{RESET}")

        if initial_items:
            await self._pre_flight(initial_items[0][1])

        sem = asyncio.Semaphore(max(1, int(concurrency)))
        lock = asyncio.Lock()
        completed_since_checkpoint = 0
        empty_streak = 0
        stop_early = False
        discovered_queue: list[tuple[str, str, int]] = []

        async def worker(gid: str, gurl: str, depth: int) -> None:
            nonlocal completed_since_checkpoint, empty_streak, stop_early
            if stop_early:
                async with lock:
                    site_index.frontier_queue.append({"id": gid, "url": gurl, "depth": depth})
                return
            async with sem:
                record = await self._crawl_single_gallery(
                    gid,
                    gurl,
                    max_pages=max_pages,
                    max_retries=max_retries,
                    retry_delay=retry_delay,
                    delay=delay,
                )
            async with lock:
                site_index.merge_record(record)
                cls_name = record["classification"]
                if cls_name == "valid":
                    empty_streak = 0
                    print(
                        f"{GREEN}[+] GALLERY:{RESET} {gid} ({record['item_count']} items, "
                        f"{record['pages_crawled']}p, d={depth}) — {record['title'] or record['url']}"
                    )
                    if norm_target == "albums":
                        self.found_urls.add(record["url"])
                    elif norm_target == "images":
                        self.found_urls.update(record["images"] or record["show_links"])
                    else:
                        self.found_urls.add(record["url"])
                        self.found_urls.update(record["images"])
                    if enable_graph_walk and depth < max_depth:
                        for child_url in record["child_galleries"]:
                            cid = extract_album_id_from_url(child_url)
                            if cid and cid not in queued_ids and len(queued_ids) < max_ids:
                                queued_ids.add(cid)
                                discovered_queue.append((cid, child_url, depth + 1))
                elif cls_name in ("not_found", "soft_404", "empty"):
                    empty_streak += 1
                    print(f"{YELLOW}[-] MISS ({cls_name}:{record['reason']}):{RESET} {gurl}")
                    if max_empty_streak > 0 and empty_streak >= max_empty_streak:
                        stop_early = True
                        print(f"{YELLOW}[*] Empty streak limit ({max_empty_streak}) reached; pausing frontier cleanly.{RESET}")
                else:
                    print(f"{RED}[!] ERR ({cls_name}:{record['reason']}):{RESET} {gurl}")

                completed_since_checkpoint += 1
                if index_path and checkpoint_every > 0 and completed_since_checkpoint >= checkpoint_every:
                    site_index.save_json(index_path)
                    completed_since_checkpoint = 0

        wave = initial_items
        while wave and not stop_early:
            tasks = [asyncio.create_task(worker(gid, gurl, depth)) for gid, gurl, depth in wave]
            await asyncio.gather(*tasks)
            if discovered_queue:
                wave = list(discovered_queue)
                discovered_queue.clear()
            elif effective_auto_expand and seed_id and not stop_early and (max_waves <= 0 or waves_run < max_waves) and len(queued_ids) < max_ids:
                next_ids = site_index.advance_auto_cursor(
                    seed_id, alphabet, max(1, int(batch_size)), direction=norm_dir, skip_ids=queued_ids
                )
                waves_run += 1
                wave = []
                for gid in next_ids:
                    if gid not in queued_ids and len(queued_ids) < max_ids:
                        queued_ids.add(gid)
                        wave.append((gid, template.replace("{}", gid), 0))
            else:
                wave = []

        if index_path:
            site_index.save_json(index_path)
            print(f"{GREEN}[+] Site Index JSON saved:{RESET} {index_path}")
        if map_out:
            map_path = Path(map_out)
            site_index.save_markdown(map_path, target_type=norm_target)
            print(f"{GREEN}[+] Site Map Markdown saved:{RESET} {map_path}")

        self.site_index = site_index
        counts = site_index.summary_counts()
        print(
            f"{CYAN}[Ψ] Crawl Complete: {counts['valid']}/{counts['probed']} valid galleries, "
            f"{counts['total_assets']} unique assets.{RESET}"
        )
        return site_index


# --- Subsystem Integrations (Browser, Idempotent Storage, gallery-dl, aria2c, ATSCAN, Scrapy) ---
class AkashaIntegrator:
    @staticmethod
    def open_browser(urls):
        if not urls:
            return
        print(f"{CYAN}[Ψ] Injecting {len(urls)} targets into default browser...{RESET}")
        for u in urls:
            webbrowser.open_new_tab(u)

    @staticmethod
    def store_idempotent(urls, filename: str):
        if not urls:
            return
        target_path = Path(filename)
        existing_ordered: list[str] = []
        existing_set: set[str] = set()
        if target_path.is_file():
            with target_path.open("r", encoding="utf-8") as f:
                for line in f:
                    cleaned = line.strip()
                    if cleaned and cleaned not in existing_set:
                        existing_set.add(cleaned)
                        existing_ordered.append(cleaned)

        new_urls = sorted(set(urls) - existing_set)
        if not new_urls:
            print(f"{YELLOW}[*] Storage: Zero new URLs to append.{RESET}")
            return

        merged = existing_ordered + new_urls
        _atomic_write_text(target_path, "\n".join(merged) + "\n")
        print(
            f"{GREEN}[+] Storage Complete: Appended {len(new_urls)} assets to {filename}{RESET}"
        )

    @staticmethod
    def delegate_gallerydl(urls, out_dir: Path):
        if not urls:
            return
        if not shutil.which("gallery-dl"):
            print(
                f"{RED}[!] CRITICAL: gallery-dl binary not found in PATH. Download skipped.{RESET}"
            )
            return

        out_dir.mkdir(parents=True, exist_ok=True)
        print(
            f"{CYAN}[Ψ] Delegating bulk transfer to gallery-dl (Target: {out_dir}){RESET}"
        )

        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False) as tmp:
            for u in sorted(urls):
                tmp.write(f"{u}\n")
            tmp_path = tmp.name

        try:
            cmd = ["gallery-dl", "-i", tmp_path, "-d", str(out_dir)]
            print(f"{MAGENTA}[*] Launching gallery-dl transfer matrix...{RESET}")
            subprocess.run(cmd, check=True, timeout=300)
            print(f"{GREEN}[+] Matrix Download Complete.{RESET}")
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
            print(f"{RED}[!] gallery-dl Subsystem Failure: {e}{RESET}")
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)

    @staticmethod
    def delegate_aria2c(urls, out_dir: Path):
        if not urls:
            return
        if not shutil.which("aria2c"):
            print(
                f"{RED}[!] CRITICAL: aria2c binary not found in PATH. Download skipped.{RESET}"
            )
            return

        out_dir.mkdir(parents=True, exist_ok=True)
        print(
            f"{CYAN}[Ψ] Delegating bulk transfer to aria2c (Target: {out_dir}){RESET}"
        )

        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False) as tmp:
            for u in sorted(urls):
                tmp.write(f"{u}\n")
            tmp_path = tmp.name

        try:
            cmd = [
                "aria2c",
                "-i",
                tmp_path,
                "-d",
                str(out_dir),
                "-c",
                "-x",
                "8",
                "-s",
                "8",
                "-j",
                "8",
                "--auto-file-renaming=false",
            ]
            print(f"{MAGENTA}[*] Launching aria2c transfer matrix...{RESET}")
            subprocess.run(cmd, check=True, timeout=300)
            print(f"{GREEN}[+] aria2c Download Complete.{RESET}")
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
            print(f"{RED}[!] aria2c Subsystem Failure: {e}{RESET}")
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)

    @staticmethod
    def _resolve_atscan_cmd() -> list[str] | None:
        """Resolve `atscan` from PATH or fall back to local `perl ./ATSCAN/atscan.pl`."""
        if shutil.which("atscan"):
            return ["atscan"]
        local_pl = Path("./ATSCAN/atscan.pl")
        if local_pl.is_file() and shutil.which("perl"):
            return ["perl", str(local_pl)]
        return None

    @staticmethod
    def build_auto_dork(target_url: str) -> str:
        """Derive a targeted `site:` dork from the seed URL's host and path prefix."""
        clean = sanitize_input_url(target_url).replace("{}", "1")
        parsed = urlsplit(clean)
        host = (parsed.netloc or "").lower()
        path = parsed.path or ""
        if not host:
            return ""
        if "/a/" in path or is_goonbox_url(clean):
            return f"site:{host}/a/"
        if "/gallery/" in path:
            return f"site:{host}/gallery/"
        return f"site:{host}"

    @staticmethod
    def build_atscan_dork_command(
        dork_query: str,
        out_path: str,
        *,
        engines: str = "1,2",
        level: int = 10,
        random_agent: bool = True,
        proxy_list_file: str | None = None,
        getlinks: bool = False,
        atscan_cmd: list[str] | None = None,
    ) -> list[str]:
        """Construct a deterministic ATSCAN search-engine dork command."""
        base_cmd = list(atscan_cmd) if atscan_cmd else ["atscan"]
        cmd = [
            *base_cmd,
            "-d",
            dork_query,
            "-m",
            engines,
            "--level",
            str(max(1, int(level))),
            "-s",
            out_path,
        ]
        if getlinks:
            cmd.append("--getlinks")
        if random_agent:
            cmd.append("--random-agent")
        if proxy_list_file:
            cmd.extend(["--proxy-list", proxy_list_file])
        return cmd

    @staticmethod
    def build_atscan_brute_command(
        url_template: str,
        wordlist_path: str,
        out_path: str,
        *,
        status_codes: str = "200",
        no_strings: list[str] | None = None,
        level: int = 10,
        random_agent: bool = True,
        proxy_list_file: str | None = None,
        atscan_cmd: list[str] | None = None,
    ) -> list[str]:
        """Construct a deterministic ATSCAN wordlist brute-force command."""
        base_cmd = list(atscan_cmd) if atscan_cmd else ["atscan"]
        target = url_template.replace("{}", "[target]")
        cmd = [
            *base_cmd,
            "-t",
            target,
            "--brute",
            wordlist_path,
            "--status",
            status_codes,
            "--level",
            str(max(1, int(level))),
            "-s",
            out_path,
        ]
        for marker in no_strings or []:
            if marker and marker.strip():
                cmd.extend(["--no-string", marker.strip()])
        if random_agent:
            cmd.append("--random-agent")
        if proxy_list_file:
            cmd.extend(["--proxy-list", proxy_list_file])
        return cmd

    @staticmethod
    def delegate_atscan_dork(
        dork_query: str,
        *,
        engines: str = "1,2",
        level: int = 10,
        random_agent: bool = True,
        proxy_list_file: str | None = None,
        getlinks: bool = False,
        host_filter: str | None = None,
        timeout: int = 180,
    ) -> list[tuple[str, str]]:
        """Run ATSCAN search-engine dorking and return harvested `(album_id, url)` seeds."""
        if not dork_query or not dork_query.strip():
            return []
        atscan_cmd = AkashaIntegrator._resolve_atscan_cmd()
        if not atscan_cmd:
            print(
                f"{YELLOW}[!] ATSCAN binary not found in PATH or ./ATSCAN/atscan.pl; skipping external dork harvest.{RESET}"
            )
            return []

        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".txt", delete=False) as tmp:
            tmp_out = tmp.name

        try:
            cmd = AkashaIntegrator.build_atscan_dork_command(
                dork_query.strip(),
                tmp_out,
                engines=engines,
                level=level,
                random_agent=random_agent,
                proxy_list_file=proxy_list_file,
                getlinks=getlinks,
                atscan_cmd=atscan_cmd,
            )
            print(f"{CYAN}[Ψ] Delegating dork harvest to ATSCAN:{RESET} {' '.join(cmd)}")
            subprocess.run(cmd, check=False, timeout=timeout)
            if not os.path.isfile(tmp_out):
                return []
            raw_text = Path(tmp_out).read_text(encoding="utf-8", errors="replace")
            harvested = extract_album_urls_from_text(raw_text, host_filter=host_filter)
            print(f"{GREEN}[+] ATSCAN Harvested {len(harvested)} album/gallery seeds.{RESET}")
            return harvested
        except (subprocess.TimeoutExpired, OSError) as e:
            print(f"{RED}[!] ATSCAN Subsystem Failure: {e}{RESET}")
            return []
        finally:
            if os.path.exists(tmp_out):
                os.remove(tmp_out)

    @staticmethod
    def delegate_atscan_brute(
        url_template: str,
        wordlist_path: str,
        *,
        status_codes: str = "200",
        no_strings: list[str] | None = None,
        level: int = 10,
        random_agent: bool = True,
        proxy_list_file: str | None = None,
        timeout: int = 180,
    ) -> "set[str] | None":
        """Delegate wordlist brute-force to the external `atscan` binary.

        Returns the set of discovered HTTP(S) URLs on success, or ``None`` when
        delegation is unavailable (missing binary/wordlist) so callers can fall
        back to the internal engine.
        """
        if not url_template or not wordlist_path or not Path(wordlist_path).is_file():
            print(f"{YELLOW}[!] --atscan-brute wordlist not found: {wordlist_path!r}{RESET}")
            return None
        atscan_cmd = AkashaIntegrator._resolve_atscan_cmd()
        if not atscan_cmd:
            print(
                f"{YELLOW}[!] ATSCAN binary not found in PATH or ./ATSCAN/atscan.pl; skipping external brute delegation "
                f"(internal engine will handle the range).{RESET}"
            )
            return None

        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".txt", delete=False) as tmp:
            tmp_out = tmp.name

        try:
            cmd = AkashaIntegrator.build_atscan_brute_command(
                url_template,
                wordlist_path,
                tmp_out,
                status_codes=status_codes,
                no_strings=no_strings,
                level=level,
                random_agent=random_agent,
                proxy_list_file=proxy_list_file,
                atscan_cmd=atscan_cmd,
            )
            print(f"{CYAN}[Ψ] Delegating wordlist brute-force to ATSCAN:{RESET} {' '.join(cmd)}")
            subprocess.run(cmd, check=False, timeout=timeout)
            discovered: set[str] = set()
            if os.path.isfile(tmp_out):
                for line in Path(tmp_out).read_text(encoding="utf-8", errors="replace").splitlines():
                    u = line.strip()
                    if u.lower().startswith(("http://", "https://")):
                        discovered.add(u)
            print(f"{GREEN}[+] ATSCAN Brute discovered {len(discovered)} valid URL(s).{RESET}")
            return discovered
        except (subprocess.TimeoutExpired, OSError) as e:
            print(f"{RED}[!] ATSCAN Subsystem Failure: {e}{RESET}")
            return None
        finally:
            if os.path.exists(tmp_out):
                os.remove(tmp_out)

    @staticmethod
    def build_ephemeral_scrapy_spider(
        start_urls: list[str],
        out_jsonl: str,
        *,
        allowed_domains: list[str] | None = None,
        max_depth: int = 2,
        delay: float = 0.25,
        concurrency: int = 8,
        user_agent: str | None = None,
        proxies: list[str] | None = None,
    ) -> str:
        """Render a self-contained Scrapy spider script for `scrapy runspider`."""
        cfg = {
            "start_urls": list(start_urls),
            "allowed_domains": list(allowed_domains or []),
            "out_jsonl": str(out_jsonl),
            "max_depth": max(0, int(max_depth)),
            "delay": max(0.0, float(delay)),
            "concurrency": max(1, int(concurrency)),
            "user_agent": user_agent or _USER_AGENT_POOL[0],
            "proxies": list(proxies or []),
        }
        cfg_json = json.dumps(cfg)
        return textwrap.dedent(
            f"""\
            import json
            import random
            from urllib.parse import urljoin
            import scrapy

            CFG = json.loads({cfg_json!r})


            class AkashaSpider(scrapy.Spider):
                name = "akasha_ephemeral_spider"
                start_urls = CFG["start_urls"]
                allowed_domains = CFG["allowed_domains"]
                custom_settings = {{
                    "LOG_LEVEL": "ERROR",
                    "ROBOTSTXT_OBEY": False,
                    "DEPTH_LIMIT": CFG["max_depth"],
                    "DOWNLOAD_DELAY": CFG["delay"],
                    "CONCURRENT_REQUESTS": CFG["concurrency"],
                    "AUTOTHROTTLE_ENABLED": True,
                    "USER_AGENT": CFG["user_agent"],
                    "FEEDS": {{
                        CFG["out_jsonl"]: {{"format": "jsonlines", "overwrite": True}}
                    }},
                }}

                def start_requests(self):
                    for u in self.start_urls:
                        meta = {{}}
                        if CFG["proxies"]:
                            meta["proxy"] = random.choice(CFG["proxies"])
                        yield scrapy.Request(u, callback=self.parse, meta=meta)

                def parse(self, response):
                    urls = set()
                    for href in response.css("a::attr(href)").getall():
                        urls.add(urljoin(response.url, href).split("#", 1)[0])
                    for src in response.css("img::attr(src), img::attr(data-src), img::attr(data-original)").getall():
                        urls.add(urljoin(response.url, src).split("#", 1)[0])
                    for u in sorted(urls):
                        if u.startswith(("http://", "https://")):
                            yield {{"url": u, "source": response.url}}
                    for href in response.css("a::attr(href)").getall():
                        nxt = urljoin(response.url, href).split("#", 1)[0]
                        if nxt.startswith(("http://", "https://")):
                            meta = {{}}
                            if CFG["proxies"]:
                                meta["proxy"] = random.choice(CFG["proxies"])
                            yield scrapy.Request(nxt, callback=self.parse, meta=meta)
            """
        )

    @staticmethod
    def delegate_scrapy_crawl(
        seed_urls: list[str],
        *,
        max_depth: int = 2,
        delay: float = 0.25,
        concurrency: int = 8,
        user_agent: str | None = None,
        proxies: list[str] | None = None,
        timeout: int = 240,
    ) -> set[str]:
        """Run an ephemeral Scrapy spider (`scrapy runspider`) and return discovered HTTP(S) URLs."""
        if not seed_urls:
            return set()
        if not shutil.which("scrapy"):
            print(
                f"{YELLOW}[!] Scrapy binary not found in PATH; skipping external spider crawl.{RESET}"
            )
            return set()

        domains = sorted({
            (urlparse(u).hostname or "").lower()
            for u in seed_urls
            if urlparse(u).hostname
        })
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".py", delete=False) as sp_tmp:
            spider_path = sp_tmp.name
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".jsonl", delete=False) as out_tmp:
            out_path = out_tmp.name

        try:
            code = AkashaIntegrator.build_ephemeral_scrapy_spider(
                seed_urls,
                out_path,
                allowed_domains=domains,
                max_depth=max_depth,
                delay=delay,
                concurrency=concurrency,
                user_agent=user_agent,
                proxies=proxies,
            )
            _atomic_write_text(Path(spider_path), code)
            cmd = ["scrapy", "runspider", spider_path]
            print(f"{CYAN}[Ψ] Delegating multi-hop DOM spidering to Scrapy (depth={max_depth})...{RESET}")
            subprocess.run(cmd, check=False, timeout=timeout)
            discovered: set[str] = set()
            if os.path.isfile(out_path):
                for line in Path(out_path).read_text(encoding="utf-8", errors="replace").splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                        u = obj.get("url")
                        if isinstance(u, str) and u.startswith(("http://", "https://")):
                            discovered.add(u)
                    except (ValueError, TypeError):
                        continue
            print(f"{GREEN}[+] Scrapy Discovered {len(discovered)} candidate URLs.{RESET}")
            return discovered
        except (subprocess.TimeoutExpired, OSError) as e:
            print(f"{RED}[!] Scrapy Subsystem Failure: {e}{RESET}")
            return set()
        finally:
            for p in (spider_path, out_path):
                if os.path.exists(p):
                    os.remove(p)


# --- Async Orchestrator ---
async def execute_sequence(engine_kwargs, args_obj):
    merged_kwargs = dict(engine_kwargs)
    if args_obj.get("proxies") and "proxies" not in merged_kwargs:
        merged_kwargs["proxies"] = args_obj["proxies"]
    if args_obj.get("random_agent") and "random_agent" not in merged_kwargs:
        merged_kwargs["random_agent"] = args_obj["random_agent"]
    if args_obj.get("no_string") and "extra_soft_404_markers" not in merged_kwargs:
        merged_kwargs["extra_soft_404_markers"] = args_obj["no_string"]

    target_url = args_obj["url"]
    target_host = (urlsplit(sanitize_input_url(target_url)).netloc or "").lower()
    discover_sources = list(args_obj.get("discover_from") or [])
    ephemeral_files: list[str] = []

    try:
        # Optional ATSCAN search-engine dork seed harvesting (supports 'auto')
        dork_query = args_obj.get("atscan_dork")
        if dork_query and str(dork_query).strip().lower() == "auto":
            dork_query = AkashaIntegrator.build_auto_dork(target_url)
        if dork_query:
            dork_seeds = await asyncio.to_thread(
                AkashaIntegrator.delegate_atscan_dork,
                dork_query,
                engines=args_obj.get("atscan_engine", "1,2"),
                level=args_obj.get("atscan_level", 10),
                random_agent=bool(merged_kwargs.get("random_agent", True)),
                proxy_list_file=args_obj.get("proxy_list"),
                getlinks=bool(args_obj.get("atscan_getlinks", False)),
                host_filter=target_host or None,
            )
            if dork_seeds:
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".txt", delete=False) as tmp:
                    tmp.write("\n".join(u for _, u in dork_seeds) + "\n")
                    ephemeral_files.append(tmp.name)
                    discover_sources.append(tmp.name)

        # Optional Scrapy multi-hop spider seed harvesting
        if args_obj.get("scrapy_crawl"):
            scrapy_urls = await asyncio.to_thread(
                AkashaIntegrator.delegate_scrapy_crawl,
                [sanitize_input_url(target_url).replace("{}", "1")],
                max_depth=args_obj.get("scrapy_depth", 2),
                delay=args_obj.get("delay", 0.25),
                concurrency=args_obj.get("concurrency", 8),
                proxies=merged_kwargs.get("proxies"),
            )
            if scrapy_urls:
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".txt", delete=False) as tmp:
                    tmp.write("\n".join(sorted(scrapy_urls)) + "\n")
                    ephemeral_files.append(tmp.name)
                    discover_sources.append(tmp.name)

        # Optional ATSCAN wordlist brute-force delegation (falls back to internal engine)
        atscan_brute_urls: set[str] | None = None
        if args_obj.get("atscan_brute"):
            if args_obj.get("index"):
                brute_tpl, _ = extract_gallery_template(target_url)
            else:
                brute_tpl = target_url
            atscan_brute_urls = await asyncio.to_thread(
                AkashaIntegrator.delegate_atscan_brute,
                brute_tpl,
                args_obj["atscan_brute"],
                status_codes="200",
                no_strings=list(args_obj.get("no_string") or []) or None,
                level=int(args_obj.get("atscan_level", 10)),
                random_agent=bool(merged_kwargs.get("random_agent", True)),
                proxy_list_file=args_obj.get("proxy_list"),
            )

        async with AkashaEnumerator(**merged_kwargs) as engine:
            if args_obj.get("index"):
                await engine.run_index(
                    target_url,
                    alphabet=args_obj.get("alphabet", "base62"),
                    steps=args_obj.get("steps", 0),
                    radius=args_obj.get("radius", 0),
                    end_id=args_obj.get("end_id"),
                    explicit_ids=args_obj.get("explicit_ids"),
                    pattern=args_obj.get("pattern"),
                    discover_from=discover_sources or None,
                    sample_random=args_obj.get("sample_random", 0),
                    force_sequential=args_obj.get("force_sequential", False),
                    concurrency=args_obj.get("concurrency", 10),
                    delay=args_obj.get("delay", 0.0),
                    max_pages=args_obj.get("max_pages", 5),
                    max_ids=args_obj.get("max_ids", 10000),
                    max_retries=args_obj.get("max_retries", 3),
                    retry_delay=args_obj.get("retry_delay", 0.5),
                    follow_galleries=args_obj.get("follow_galleries", False),
                    walk=args_obj.get("walk", False),
                    auto_expand=args_obj.get("auto_expand", False),
                    direction=args_obj.get("direction", "both"),
                    batch_size=args_obj.get("batch_size", 25),
                    max_waves=args_obj.get("max_waves", 1),
                    max_depth=args_obj.get("max_depth", 3),
                    max_empty_streak=args_obj.get("max_empty_streak", 0),
                    index_out=args_obj.get("index_out"),
                    map_out=args_obj.get("map_out"),
                    resume=args_obj.get("resume", False),
                    overwrite=args_obj.get("overwrite", False),
                    target_type=args_obj.get("target_type", "all"),
                    checkpoint_every=args_obj.get("checkpoint_every", 25),
                )
            elif args_obj.get("brute"):
                if atscan_brute_urls is not None:
                    print(
                        f"{CYAN}[Ψ] Brute-force matrix delegated to ATSCAN "
                        f"({len(atscan_brute_urls)} hit(s)); internal sequential matrix skipped.{RESET}"
                    )
                else:
                    await engine.run_brute(
                        target_url,
                        args_obj["min_val"],
                        args_obj["max_val"],
                        args_obj["pad"],
                        target_type=args_obj.get("target_type", "all"),
                    )
            else:
                await engine.run_recursive(
                    target_url,
                    target_type=args_obj.get("target_type", "all"),
                )
                if ephemeral_files:
                    norm_target = normalize_target_type(args_obj.get("target_type", "all"))
                    for ef in ephemeral_files:
                        raw_lines = Path(ef).read_text(encoding="utf-8").splitlines()
                        engine.found_urls.update(filter_urls_by_target_type(raw_lines, norm_target))

            if atscan_brute_urls:
                engine.found_urls.update(atscan_brute_urls)

            run_mode = (
                "index" if args_obj.get("index")
                else ("brute" if args_obj.get("brute") else "scrape")
            )
            _log_event(
                f"mode={run_mode} target={urlsplit(sanitize_input_url(target_url)).netloc or '-'} "
                f"discovered={len(engine.found_urls)}"
            )
            return engine.found_urls
    finally:
        for ef in ephemeral_files:
            if os.path.exists(ef):
                os.remove(ef)


# --- Interactive Menu System ---
def interactive_menu(initial_url: str | None = None):
    print(f"\n{MAGENTA}{BOLD}==== Ψ-4NDR0666 OMNI-ENUMERATOR CONSOLE ===={RESET}")
    print(f"{CYAN}Welcome to the interactive reconnaissance matrix.{RESET}\n")

    eof_state = {"reached": False}

    def ask(prompt_str: str, default: str = "") -> str:
        if eof_state["reached"]:
            return default
        try:
            val = input(prompt_str).strip()
            return val if val else default
        except (EOFError, StopIteration):
            eof_state["reached"] = True
            return default

    if initial_url:
        raw_target = initial_url
    else:
        raw_target = ask(
            f"{BOLD}Enter Target URL [default: https://pixhost.to/gallery/LpsJ7]: {RESET}",
            "https://pixhost.to/gallery/LpsJ7",
        )

    info = format_url_for_scraping(raw_target)
    target = info["clean_url"] if "{}" not in raw_target else sanitize_input_url(raw_target)
    candidates = info["all_candidates"]
    mode_map = {"scrape": "1", "brute": "2", "index": "3"}
    default_choice = mode_map.get(info["recommended_mode"], "1")

    if candidates:
        print(f"{CYAN}[Ψ] Detected URL sequence pattern:{RESET} {info['brute_template']}")
        if len(candidates) > 1:
            for idx, cand in enumerate(candidates, start=1):
                print(
                    f"    Slot {idx}: token='{cand['token']}' (val={cand['value']}, pad={cand['pad']}) -> {cand['template']}"
                )

    seed_id = info["gallery_seed_id"]
    seed_keyspace = None
    if seed_id:
        print(f"{CYAN}[Ψ] Detected Gallery Seed ID:{RESET} {seed_id} -> {info['gallery_template']}")
        seed_keyspace = classify_identifier_keyspace(seed_id, "base62")
        entropy_label = "high-entropy" if seed_keyspace["is_high_entropy"] else "sequential-friendly"
        print(
            f"{CYAN}[Ψ] Keyspace:{RESET} {seed_keyspace['alphabet']} | len={seed_keyspace['length']} | "
            f"~{seed_keyspace['bits']} bits ({entropy_label})"
        )
        try:
            preview = generate_identifier_sequence(seed_id, alphabet_spec=seed_keyspace["alphabet"], steps=3)
            if len(preview) > 1:
                print(f"{CYAN}[Ψ] Ascending sequence preview:{RESET} {' -> '.join(preview)}")
        except ValueError:
            pass

    print(f"\n{BOLD}Select Operational Mode:{RESET}")
    print(f"  {GREEN}1){RESET} Recursive DOM Extraction (Scrape)")
    print(f"  {GREEN}2){RESET} Sequence Brute-Force (Zero-padded numeric enumeration)")
    print(f"  {GREEN}3){RESET} Gallery Site-Index Crawl (Alphanumeric / Base62 / Pattern map)")

    mode_choice = ask(f"Choice [1/2/3, default: {default_choice}]: ", default_choice)
    target_type = normalize_target_type(
        ask("Target filter [all/albums/images, default: all]: ", "all")
    )

    ua_ans = ask("Rotate User-Agent per request? [Y/n, default: Y]: ", "y").lower()
    random_agent = ua_ans not in ("n", "no", "0", "false")
    proxy_list_path = ask("Optional proxy list file path (blank to skip): ", "") or None
    proxies = _load_proxies(None, proxy_list_path) if proxy_list_path else []
    atscan_dork = ask("Optional ATSCAN search dork (e.g., site:goonbox.cr/a/ or 'auto', blank to skip): ", "") or None
    atscan_getlinks = False
    if atscan_dork:
        gl_ans = ask("Pass --getlinks to ATSCAN to extract outbound links? [y/N, default: N]: ", "n").lower()
        atscan_getlinks = gl_ans in ("y", "yes", "1", "true")
    scrapy_ans = ask("Enable Scrapy multi-hop link pre-crawl if installed? [y/N, default: N]: ", "n").lower()
    scrapy_crawl = scrapy_ans in ("y", "yes", "1", "true")

    is_brute = mode_choice == "2"
    is_index = mode_choice == "3"
    default_min = 1 if info["detected_pad"] > 0 else (info["detected_value"] or 1)
    default_max = (default_min + 99) if default_min > 1 else 100
    default_pad = info["detected_pad"]

    min_val, max_val, pad = default_min, default_max, default_pad
    alphabet = seed_keyspace["alphabet"] if seed_keyspace else "base62"
    steps = 0
    end_id = None
    pattern = None
    discover_from: list[str] | None = None
    force_sequential = False
    no_string_markers: list[str] = []
    index_out = None
    map_out = None
    store_out = None
    downloader = "auto"
    concurrency = 4
    delay = 0.25
    auto_expand = False
    direction = "both"
    batch_size = 25
    max_waves = 1
    max_empty_streak = 0

    if is_brute:
        try:
            min_val = int(ask(f"Minimum Sequence Value [default: {default_min}]: ", str(default_min)))
            max_val = int(ask(f"Maximum Sequence Value [default: {default_max}]: ", str(default_max)))
            pad = int(ask(f"Zero-padding width (e.g. 3 for 001) [default: {default_pad}]: ", str(default_pad)))
        except ValueError:
            print(f"{RED}[!] Invalid integer input. Aborting.{RESET}")
            sys.exit(1)

        target, _, resolved_pad = infer_brute_template(
            target, min_val=min_val, max_val=max_val, pad=pad
        )
        if pad == 0 and resolved_pad > 0:
            pad = resolved_pad
    elif is_index:
        alphabet = ask(
            f"Alphabet [base62/base64url/base36/hex/custom, default: {alphabet}]: ",
            alphabet,
        )
        if seed_id:
            seed_keyspace = classify_identifier_keyspace(seed_id, alphabet)
            alphabet = seed_keyspace["alphabet"]

        print(f"\n{BOLD}Select Slug Enumeration / Discovery Strategy:{RESET}")
        print(f"  {GREEN}1){RESET} Ascending Auto-Expand (R -> S -> T -> U, stateful & resumable)")
        print(f"  {GREEN}2){RESET} Bidirectional Auto-Expand (+/- outward, stateful & resumable)")
        print(f"  {GREEN}3){RESET} Fixed Forward Steps, Pattern, or Range (--steps / --pattern / --end-id)")
        print(f"  {GREEN}4){RESET} Discovery Only (--discover-from / --atscan-dork / --walk)")
        default_strat = "1" if (seed_keyspace and seed_keyspace["is_high_entropy"]) else "2"
        strat = ask(f"Strategy [1/2/3/4, default: {default_strat}]: ", default_strat)

        if strat == "1":
            auto_expand = True
            direction = "asc"
            try:
                batch_size = int(ask("Batch size per wave [default: 25]: ", "25"))
                max_waves = int(ask("Max waves per run (0=until limit) [default: 1]: ", "1"))
            except ValueError:
                print(f"{RED}[!] Invalid integer input. Aborting.{RESET}")
                sys.exit(1)
        elif strat == "2":
            auto_expand = True
            direction = "both"
            try:
                batch_size = int(ask("Batch size per wave [default: 25]: ", "25"))
                max_waves = int(ask("Max waves per run (0=until limit) [default: 1]: ", "1"))
            except ValueError:
                print(f"{RED}[!] Invalid integer input. Aborting.{RESET}")
                sys.exit(1)
        elif strat == "3":
            auto_expand = False
            pattern = ask("Bracket pattern (e.g., Lps[J-K][0-9], blank for --end-id/--steps): ", "") or None
            if not pattern:
                end_id = ask("Inclusive end ID (e.g., LpsK2, blank for --steps): ", "") or None
                if not end_id:
                    try:
                        steps = int(ask("Forward steps from seed [default: 25]: ", "25"))
                    except ValueError:
                        print(f"{RED}[!] Invalid integer input. Aborting.{RESET}")
                        sys.exit(1)
        else:
            auto_expand = False
            steps = 0

        if seed_keyspace and seed_keyspace["is_high_entropy"] and strat in ("1", "2", "3"):
            override_ans = ask(
                f"{YELLOW}High-entropy seed (~{seed_keyspace['bits']} bits). Force sequential stepping? [Y/n, default: Y]: {RESET}",
                "y",
            ).lower()
            force_sequential = override_ans not in ("n", "no", "0", "false")
            if force_sequential:
                try:
                    max_empty_streak = int(
                        ask("Circuit breaker: stop after N consecutive 404s (0=off) [default: 25]: ", "25")
                    )
                except ValueError:
                    print(f"{RED}[!] Invalid integer input. Aborting.{RESET}")
                    sys.exit(1)

        disc_src = ask("Optional hub URL or local file to harvest slugs from (--discover-from, blank to skip): ", "")
        if disc_src:
            discover_from = [disc_src]

        custom_soft_404 = ask("Optional custom soft-404 text marker (blank to skip): ", "")
        if custom_soft_404:
            no_string_markers = [custom_soft_404]
        try:
            concurrency = int(ask("Concurrency [default: 4]: ", "4"))
            delay = float(ask("Polite delay in seconds [default: 0.25]: ", "0.25"))
        except ValueError:
            print(f"{RED}[!] Invalid numeric input. Aborting.{RESET}")
            sys.exit(1)
        index_out = ask("JSON index output path [default: site-index.json]: ", "site-index.json")
        map_out = ask("Markdown map output path [default: site-map.md]: ", "site-map.md")
        store_out = ask("Optional flat URL store path (e.g., albums.txt, blank to skip): ", "") or None
        dl_choice = ask("Downloader backend if downloading [auto/gallery-dl/aria2c, default: auto]: ", "auto").lower()
        downloader = dl_choice if dl_choice in ("auto", "gallery-dl", "aria2c") else "auto"

    print(f"\n{MAGENTA}[*] Launching Engine...{RESET}")

    return {
        "url": target,
        "brute": is_brute,
        "scrape": not is_brute and not is_index,
        "index": is_index,
        "min_val": min_val,
        "max_val": max_val,
        "pad": pad,
        "alphabet": alphabet,
        "steps": steps,
        "radius": 0,
        "end_id": end_id,
        "explicit_ids": None,
        "pattern": pattern,
        "discover_from": discover_from,
        "sample_random": 0,
        "force_sequential": force_sequential,
        "proxies": proxies,
        "proxy_list": proxy_list_path,
        "random_agent": random_agent,
        "no_string": no_string_markers,
        "atscan_dork": atscan_dork,
        "atscan_engine": "1,2",
        "atscan_level": 10,
        "atscan_getlinks": atscan_getlinks,
        "atscan_brute": None,
        "scrapy_crawl": scrapy_crawl,
        "scrapy_depth": 2,
        "concurrency": concurrency,
        "delay": delay,
        "max_pages": 5,
        "max_ids": 10000,
        "max_retries": 3,
        "retry_delay": 0.5,
        "follow_galleries": True,
        "walk": True,
        "auto_expand": auto_expand,
        "direction": direction,
        "batch_size": batch_size,
        "max_waves": max_waves,
        "max_depth": 3,
        "max_empty_streak": max_empty_streak,
        "index_out": index_out,
        "map_out": map_out,
        "resume": True,
        "overwrite": False,
        "target_type": target_type,
        "checkpoint_every": 25,
        "store": store_out,
        "download": False,
        "downloader": downloader,
        "browser": False,
    }


def _run_benchmark_workload(iterations: int) -> None:
    """Deterministic hot-path benchmark exercising multi-token URL formatting, probe header generation, and regex extraction."""
    enum = AkashaEnumerator(headers=["X-Custom: 1"])
    sample_urls = (
        "https://images-pw.pixieset.com/site/B8vK3b/PVny4z/SOF_3381-021-d369bc98-2500.jpg",
        "https://images-pw.pixieset.com/site/B8vK3b/RnMmeP/SOF_1587-b8d3c251-1500.jpg",
        "https://cdn.example.org/gallery/2026/photo_0042.webp?width=1200",
        "https://media.example.com/assets/banner-hero_12-a1b2c3d4.png",
    )
    sample_html = (
        '<div class="gallery"><img src="/a/pic_01.jpg"><a href="https://cdn.example.com/b/pic_02.webp"></a>'
        '{"hero":"https://images-pw.pixieset.com/site/B8vK3b/PVny4z/SOF_3381-021-d369bc98-2500.jpg"}</div>'
    )
    total = 0
    last_tpl = ""
    for i in range(iterations):
        u = sample_urls[i & 3]
        hdrs = enum._build_probe_headers(u)
        tpl, num, pad = infer_brute_template(u, min_val=1, max_val=100)
        matches = _RAW_ASSET_URL_RE.findall(sample_html)
        total += num + pad + len(hdrs) + len(matches)
        last_tpl = tpl
    print(f"SCRAPER_BENCH_OK iterations={iterations} total={total} template={last_tpl}")


def _load_ids_from_args(ids_csv: str | None, ids_file: str | None) -> list[str]:
    result: list[str] = []
    if ids_csv:
        result.extend(tok.strip() for tok in ids_csv.split(",") if tok.strip())
    if ids_file:
        p = Path(ids_file)
        if not p.is_file():
            raise FileNotFoundError(f"--ids-file not found: {ids_file}")
        for line in p.read_text(encoding="utf-8").splitlines():
            cleaned = line.strip()
            if cleaned and not cleaned.startswith("#"):
                result.append(cleaned)
    return result


# --- Primary CLI Invocation ---
def main(argv=None):
    effective_argv = sys.argv[1:] if argv is None else argv
    if len(effective_argv) == 2 and effective_argv[0] == "--benchmark-workload":
        _run_benchmark_workload(int(effective_argv[1]))
        return 0

    epilog_text = f"""
{BOLD}EXAMPLES:{RESET}
  {CYAN}1. Pixhost Gallery Site-Index Crawl (Range LpsJ7..LpsK2 in Base36/Base62):{RESET}
     python3 url_scraper.py --index -u "https://pixhost.to/gallery/LpsJ7" --end-id LpsK2 --alphabet base36 --index-out site-index.json --map-out site-map.md

  {CYAN}2. Stateful Ascending Slug Walk (R -> S -> T -> U, resumable across runs):{RESET}
     python3 url_scraper.py --index -u "https://goonbox.cr/a/d3DNEwfG68R" --auto-expand --direction asc --force-sequential --batch-size 25 --index-out goonbox.json --resume

  {CYAN}3. Zero-Padded Sequence Brute Force (001 to 050):{RESET}
     python3 url_scraper.py --brute -u "https://target.com/img_{{}}.jpg" --min 1 --max 50 --pad 3 --store valid.txt

  {CYAN}4. High-Entropy Goonbox ATSCAN Dork Harvest + Walk with Proxy/UA Rotation:{RESET}
     python3 url_scraper.py --index -u "https://goonbox.cr/a/d3DNEwfG68R" --atscan-dork "site:goonbox.cr/a/" --walk --random-agent --proxy-list proxies.txt --index-out goonbox.json

  {CYAN}5. Scrapy Multi-Hop Spider + Unified SiteIndex Ingestion:{RESET}
     python3 url_scraper.py --index -u "https://target.com/hub" --scrapy-crawl --scrapy-depth 2 --walk --index-out site-index.json

  {CYAN}6. Emit Targeted Candidate Wordlist Without Network Probes:{RESET}
     python3 url_scraper.py -u "https://goonbox.cr/a/d3DNEwfG68R" --sample-random 5000 --emit-wordlist slugs.txt

  {CYAN}7. Enumerate Unlisted /a/ Slugs on a Self-Hosted Site (wordlist + external delegate):{RESET}
     python3 url_scraper.py --index -u "https://selfhost.example/a/Ab3x9" --ids-file slugs.txt --atscan-brute slugs.txt --walk --resume --index-out selfhost.json

  {CYAN}8. Launch Interactive Console Menu:{RESET}
     python3 url_scraper.py --menu
"""

    parser = argparse.ArgumentParser(
        description=f"{MAGENTA}{BOLD}Ψ-4ndr0666 High-Performance Omni-Enumerator & Site-Index Crawler (v6.0.0-CERTIFIED){RESET}",
        formatter_class=argparse.RawTextHelpFormatter,
        epilog=epilog_text,
    )

    parser.add_argument(
        "positional_url",
        nargs="?",
        help="Optional positional Target URL (auto-formatted for indexing, scraping, or brute-force)",
    )
    parser.add_argument(
        "-m",
        "--menu",
        action="store_true",
        help="Launch the interactive console menu (Overrides other flags)",
    )
    parser.add_argument(
        "-u",
        "--url",
        type=str,
        help="Target Base URL (supports {} template, gallery seed URL, or concrete asset URL)",
    )

    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--brute",
        action="store_true",
        help="Enable sequential zero-padding numeric brute force",
    )
    mode_group.add_argument(
        "--scrape", action="store_true", help="Enable recursive DOM extraction"
    )
    mode_group.add_argument(
        "--index",
        action="store_true",
        help="Enable alphanumeric / Base62 gallery crawler & site-index/map builder",
    )

    parser.add_argument("--min", type=int, default=None, help="Minimum sequence value (Brute mode)")
    parser.add_argument("--max", type=int, default=None, help="Maximum sequence value (Brute mode)")
    parser.add_argument("--pad", type=int, default=None, help="Zero-padding width (e.g., 3 for 001)")

    # Gallery / Site-Index options
    parser.add_argument(
        "--alphabet",
        type=str,
        default="base62",
        help="Identifier alphabet preset (base62, base62-lower, base64url, base36, base36-lower, base58, hex, digits) or custom charset",
    )
    parser.add_argument("--steps", type=int, default=0, help="Forward identifier steps from seed ID (--index)")
    parser.add_argument("--radius", type=int, default=0, help="Symmetric +/- steps around seed ID (--index)")
    parser.add_argument("--end-id", type=str, default=None, help="Inclusive end identifier for range crawl (--index)")
    parser.add_argument("--ids", type=str, default=None, help="Comma-separated explicit gallery IDs (--index)")
    parser.add_argument("--ids-file", type=str, default=None, help="Path to newline-delimited gallery IDs file (--index)")
    parser.add_argument("--pattern", type=str, default=None, help="Bracketed ID pattern, e.g. 'Lps[J-K][0-9]' (--index)")
    parser.add_argument("--discover-from", action="append", default=[], help="Repeatable hub URL or local HTML/JSON/text file to harvest high-entropy/random album slugs from (--index)")
    parser.add_argument("--sample-random", type=int, default=0, help="Generate N CSPRNG random IDs via secrets.choice (--index)")
    parser.add_argument("--force-sequential", action="store_true", help="Override the >=48-bit high-entropy guard and allow sequential stepping/--auto-expand")
    parser.add_argument("--emit-wordlist", type=str, metavar="FILE", help="Write candidate IDs (from --pattern/--sample-random/--radius/etc.) to FILE and exit without probing")
    parser.add_argument("--concurrency", type=int, default=10, help="Concurrent gallery requests (--index, default: 10)")
    parser.add_argument("--delay", type=float, default=0.0, help="Per-request polite delay in seconds (--index)")
    parser.add_argument("--max-pages", type=int, default=5, help="Max pagination pages per gallery (--index, default: 5)")
    parser.add_argument("--max-ids", type=int, default=10000, help="Hard cap on generated IDs (--index, default: 10000)")
    parser.add_argument("--max-retries", type=int, default=3, help="Retries on 429/503/transport faults (default: 3)")
    parser.add_argument("--retry-delay", type=float, default=0.5, help="Base backoff delay in seconds (default: 0.5)")
    parser.add_argument("--timeout", type=float, default=15.0, help="HTTP request timeout in seconds (default: 15.0)")
    parser.add_argument("--follow-galleries", action="store_true", help="Also crawl same-host gallery/album links discovered inside valid galleries")
    parser.add_argument("--walk", action="store_true", help="Enable persistent BFS TreeWalker across discovered same-host galleries/albums (up to --max-depth)")
    parser.add_argument("--auto-expand", action="store_true", help="Automatically advance persistent ID frontier by --batch-size per wave/run (use --direction asc|desc|both)")
    parser.add_argument(
        "--direction",
        type=str,
        choices=DIRECTION_CHOICES,
        default="both",
        help="Cursor direction for --auto-expand: 'both' (+/- outward, default), 'asc' (strictly ascending), or 'desc' (strictly descending)",
    )
    parser.add_argument("--batch-size", type=int, default=25, help="IDs probed per --auto-expand wave (default: 25)")
    parser.add_argument("--max-waves", type=int, default=1, help="Max --auto-expand waves per invocation (0 = unlimited up to --max-ids/--max-empty-streak, default: 1)")
    parser.add_argument("--max-depth", type=int, default=3, help="Max BFS link depth for --walk / --follow-galleries (default: 3)")
    parser.add_argument("--max-empty-streak", type=int, default=0, help="Stop wave expansion after N consecutive misses (0 = disabled)")
    parser.add_argument("--index-out", type=str, metavar="FILE", help="Write resumable JSON site index to FILE")
    parser.add_argument("--map-out", type=str, metavar="FILE", help="Write Markdown site map to FILE")
    parser.add_argument("--resume", action="store_true", help="Skip already-probed IDs found in existing --index-out file")
    parser.add_argument("--overwrite", action="store_true", help="Overwrite existing --index-out instead of idempotently merging/appending")
    parser.add_argument(
        "--target-type",
        type=str,
        choices=TARGET_TYPE_CHOICES,
        default="all",
        help="Filter parsed/saved targets: 'all' (default), 'albums'/'galleries' (only album/gallery URLs), or 'images' (only individual image URLs)",
    )
    parser.add_argument("--checkpoint-every", type=int, default=25, help="Checkpoint JSON index every N probed IDs (default: 25)")

    parser.add_argument(
        "-H",
        "--header",
        action="append",
        default=[],
        help="Custom headers (Format: 'Key: Value')",
    )
    parser.add_argument("-A", "--user-agent", help="Override default User-Agent")
    parser.add_argument(
        "--random-agent",
        action="store_true",
        help="Rotate User-Agent headers per request across modern browser profiles",
    )
    parser.add_argument(
        "--proxy",
        type=str,
        default=None,
        help="Single upstream proxy URL (e.g. http://127.0.0.1:8080 or socks5://127.0.0.1:9050)",
    )
    parser.add_argument(
        "--proxy-list",
        type=str,
        default=None,
        help="Path to newline-delimited proxy list for round-robin rotation",
    )
    parser.add_argument(
        "--no-string",
        action="append",
        default=[],
        help="Repeatable substring marking a soft-404 response body or title",
    )

    # External ATSCAN & Scrapy Subsystem Delegates (optional; degrade gracefully if absent)
    parser.add_argument(
        "--atscan-dork",
        type=str,
        default=None,
        help="Delegate search-engine dork seed harvesting to external `atscan` binary (e.g. 'site:goonbox.cr/a/', or 'auto' to derive from -u)",
    )
    parser.add_argument(
        "--atscan-engine",
        type=str,
        default="1,2",
        help="Search engine IDs passed to ATSCAN -m flag (default: '1,2')",
    )
    parser.add_argument(
        "--atscan-level",
        type=int,
        default=10,
        help="Concurrency thread level passed to ATSCAN --level (default: 10)",
    )
    parser.add_argument(
        "--atscan-getlinks",
        action="store_true",
        help="Pass --getlinks to ATSCAN to extract outbound links inside dorked pages",
    )
    parser.add_argument(
        "--atscan-brute",
        type=str,
        metavar="FILE",
        default=None,
        help="Delegate wordlist brute-force to external `atscan` binary using FILE as candidate wordlist "
        "(internal brute matrix is skipped in --brute mode when ATSCAN is available; discovered URLs merge into results)",
    )
    parser.add_argument(
        "--scrapy-crawl",
        action="store_true",
        help="Delegate multi-hop link discovery to an ephemeral Scrapy spider (`scrapy runspider`) before indexing/scraping",
    )
    parser.add_argument(
        "--scrapy-depth",
        type=int,
        default=2,
        help="DEPTH_LIMIT for ephemeral Scrapy spider (default: 2)",
    )

    parser.add_argument("--browser", action="store_true", help="Open discovered assets in browser")
    parser.add_argument("--store", type=str, metavar="FILE", help="Save discovered assets to file (Idempotent)")
    parser.add_argument("--download", action="store_true", help="Download assets via gallery-dl or aria2c subsystem")
    parser.add_argument(
        "--downloader",
        type=str,
        choices=("auto", "gallery-dl", "aria2c"),
        default="auto",
        help="Downloader backend for --download (default: auto = gallery-dl then aria2c fallback)",
    )
    parser.add_argument("--benchmark-workload", type=int, default=0, help=argparse.SUPPRESS)

    if len(effective_argv) == 0:
        if sys.stdin.isatty():
            exec_args = interactive_menu()
            custom_headers = []
            timeout = 15.0
            proxies = exec_args.get("proxies") or []
            random_agent = bool(exec_args.get("random_agent", False))
            no_string_markers = exec_args.get("no_string") or []
        else:
            parser.print_help()
            sys.exit(1)
    else:
        args = parser.parse_args(effective_argv)

        if args.benchmark_workload > 0:
            _run_benchmark_workload(args.benchmark_workload)
            return 0

        raw_url = args.url or args.positional_url

        if args.emit_wordlist:
            _, seed_id = extract_gallery_template(raw_url) if raw_url else ("", "")
            eff_alphabet = auto_resolve_alphabet_for_seed(seed_id, args.alphabet)
            explicit_ids = _load_ids_from_args(args.ids, args.ids_file)
            wordlist = build_candidate_wordlist(
                seed_id=seed_id,
                alphabet_spec=eff_alphabet,
                steps=args.steps,
                radius=args.radius,
                end_id=args.end_id,
                explicit_ids=explicit_ids or None,
                pattern=args.pattern,
                sample_random=args.sample_random,
                random_length=len(seed_id) if seed_id else 11,
                max_ids=args.max_ids,
            )
            if not wordlist:
                print(
                    f"{RED}[!] Error: --emit-wordlist produced zero IDs. Provide a seed URL, --pattern, --ids, or --sample-random.{RESET}"
                )
                sys.exit(1)
            out_path = Path(args.emit_wordlist)
            _atomic_write_text(out_path, "\n".join(wordlist) + "\n")
            print(f"{GREEN}[+] Wordlist Emitted: {len(wordlist)} candidate slugs -> {out_path}{RESET}")
            _log_event(f"mode=emit-wordlist target=- emitted={len(wordlist)} -> {out_path}")
            return 0

        custom_headers = list(args.header)
        if args.user_agent:
            custom_headers.append(f"User-Agent: {args.user_agent}")
        timeout = float(args.timeout)
        proxies = _load_proxies(args.proxy, args.proxy_list)
        random_agent = bool(args.random_agent)
        no_string_markers = list(args.no_string)

        if args.menu:
            exec_args = interactive_menu(initial_url=raw_url)
            if proxies:
                exec_args["proxies"] = list(dict.fromkeys([*(exec_args.get("proxies") or []), *proxies]))
            if args.proxy_list:
                exec_args["proxy_list"] = args.proxy_list
            if random_agent:
                exec_args["random_agent"] = True
            if no_string_markers:
                exec_args["no_string"] = list(dict.fromkeys([*(exec_args.get("no_string") or []), *no_string_markers]))
            if args.atscan_dork:
                exec_args["atscan_dork"] = args.atscan_dork
            if args.atscan_getlinks:
                exec_args["atscan_getlinks"] = True
            if args.atscan_brute:
                exec_args["atscan_brute"] = args.atscan_brute
            if args.scrapy_crawl:
                exec_args["scrapy_crawl"] = True
            # Honor CLI-only flags the interactive menu never prompts for
            # (explicit CLI values override menu defaults for these fields).
            if args.store:
                exec_args["store"] = args.store
            if args.download:
                exec_args["download"] = True
            if args.downloader != "auto":
                exec_args["downloader"] = args.downloader
            if args.direction != "both":
                exec_args["direction"] = args.direction
            if args.browser:
                exec_args["browser"] = True
            if args.max_ids != 10000:
                exec_args["max_ids"] = args.max_ids
            if args.max_waves != 1:
                exec_args["max_waves"] = args.max_waves
            if args.checkpoint_every != 25:
                exec_args["checkpoint_every"] = args.checkpoint_every
            if args.radius > 0:
                exec_args["radius"] = args.radius
            if args.force_sequential:
                exec_args["force_sequential"] = True
            if args.sample_random > 0:
                exec_args["sample_random"] = args.sample_random
            if args.discover_from:
                exec_args["discover_from"] = list(args.discover_from)
            if args.overwrite:
                exec_args["overwrite"] = True
            proxies = exec_args.get("proxies") or []
            random_agent = bool(exec_args.get("random_agent", False))
            no_string_markers = exec_args.get("no_string") or []
        else:
            if not raw_url:
                print(
                    f"{RED}[!] Error: CLI execution requires --url (or positional URL) or --menu.{RESET}"
                )
                sys.exit(1)

            index_flags_used = any((
                args.index,
                args.walk,
                args.auto_expand,
                args.steps > 0,
                args.radius > 0,
                args.end_id is not None,
                args.ids is not None,
                args.ids_file is not None,
                args.pattern is not None,
                bool(args.discover_from),
                bool(args.atscan_dork),
                args.atscan_brute is not None,
                args.sample_random > 0,
                args.index_out is not None,
                args.map_out is not None,
            ))
            requested_mode = (
                "brute"
                if args.brute
                else ("scrape" if args.scrape else ("index" if index_flags_used else "auto"))
            )
            url_meta = format_url_for_scraping(
                raw_url,
                mode=requested_mode,
                min_val=args.min,
                max_val=args.max,
                pad=args.pad,
            )
            is_index = url_meta["recommended_mode"] == "index"
            is_brute = url_meta["recommended_mode"] == "brute"
            resolved_pad = args.pad if args.pad is not None else int(url_meta["detected_pad"])
            if args.min is not None:
                resolved_min = args.min
            elif resolved_pad > 0:
                resolved_min = 1
            else:
                resolved_min = int(url_meta["detected_value"] or 1)
            resolved_max = (
                args.max
                if args.max is not None
                else ((resolved_min + 99) if resolved_min > 1 else 100)
            )
            target_url = (
                url_meta["brute_template"]
                if is_brute
                else url_meta["clean_url"]
            )
            explicit_ids = _load_ids_from_args(args.ids, args.ids_file) if is_index else None

            exec_args = {
                "url": target_url,
                "brute": is_brute,
                "scrape": not is_brute and not is_index,
                "index": is_index,
                "min_val": resolved_min,
                "max_val": resolved_max,
                "pad": resolved_pad,
                "alphabet": args.alphabet,
                "steps": args.steps,
                "radius": args.radius,
                "end_id": args.end_id,
                "explicit_ids": explicit_ids or None,
                "pattern": args.pattern,
                "discover_from": list(args.discover_from) or None,
                "sample_random": args.sample_random,
                "force_sequential": args.force_sequential,
                "proxies": proxies,
                "proxy_list": args.proxy_list,
                "random_agent": random_agent,
                "no_string": no_string_markers,
                "atscan_dork": args.atscan_dork,
                "atscan_engine": args.atscan_engine,
                "atscan_level": args.atscan_level,
                "atscan_getlinks": args.atscan_getlinks,
                "atscan_brute": args.atscan_brute,
                "scrapy_crawl": args.scrapy_crawl,
                "scrapy_depth": args.scrapy_depth,
                "concurrency": args.concurrency,
                "delay": args.delay,
                "max_pages": args.max_pages,
                "max_ids": args.max_ids,
                "max_retries": args.max_retries,
                "retry_delay": args.retry_delay,
                "follow_galleries": args.follow_galleries,
                "walk": args.walk,
                "auto_expand": args.auto_expand,
                "direction": normalize_direction(args.direction),
                "batch_size": args.batch_size,
                "max_waves": args.max_waves,
                "max_depth": args.max_depth,
                "max_empty_streak": args.max_empty_streak,
                "index_out": args.index_out,
                "map_out": args.map_out,
                "resume": args.resume,
                "overwrite": args.overwrite,
                "target_type": normalize_target_type(args.target_type),
                "checkpoint_every": args.checkpoint_every,
                "store": args.store,
                "download": args.download,
                "downloader": args.downloader,
                "browser": args.browser,
            }

    try:
        engine_kwargs = {
            "headers": custom_headers,
            "timeout": timeout,
            "proxies": proxies,
            "random_agent": random_agent,
            "extra_soft_404_markers": no_string_markers,
        }
        found_urls = asyncio.run(execute_sequence(engine_kwargs, exec_args))

        if found_urls:
            print(f"\n{CYAN}--- Post-Exploitation Integrations ---{RESET}")
            asset_count = len(found_urls)

            if exec_args.get("store"):
                AkashaIntegrator.store_idempotent(found_urls, exec_args["store"])
            elif sys.stdin.isatty():
                ans = (
                    input(f"{BOLD}Store {asset_count} results to file? [y/N]: {RESET}")
                    .strip()
                    .lower()
                )
                if ans == "y":
                    store_file = (
                        input(
                            f"{BOLD}Enter filename [default: found_urls.txt]: {RESET}"
                        ).strip()
                        or "found_urls.txt"
                    )
                    AkashaIntegrator.store_idempotent(found_urls, store_file)

            dl_backend = exec_args.get("downloader", "auto")
            use_aria2c = dl_backend == "aria2c" or (
                dl_backend == "auto"
                and not shutil.which("gallery-dl")
                and bool(shutil.which("aria2c"))
            )
            dl_label = "aria2c" if use_aria2c else "gallery-dl"

            if exec_args.get("download"):
                if use_aria2c:
                    AkashaIntegrator.delegate_aria2c(found_urls, DOWNLOADS_DIR)
                else:
                    AkashaIntegrator.delegate_gallerydl(found_urls, DOWNLOADS_DIR)
            elif sys.stdin.isatty():
                ans = (
                    input(
                        f"{BOLD}Download {asset_count} assets via {dl_label}? [y/N]: {RESET}"
                    )
                    .strip()
                    .lower()
                )
                if ans == "y":
                    if use_aria2c:
                        AkashaIntegrator.delegate_aria2c(found_urls, DOWNLOADS_DIR)
                    else:
                        AkashaIntegrator.delegate_gallerydl(found_urls, DOWNLOADS_DIR)

            if exec_args.get("browser"):
                AkashaIntegrator.open_browser(found_urls)
            elif sys.stdin.isatty():
                ans = (
                    input(f"{BOLD}Open {asset_count} assets in browser? [y/N]: {RESET}")
                    .strip()
                    .lower()
                )
                if ans == "y":
                    AkashaIntegrator.open_browser(found_urls)
        else:
            print(f"{YELLOW}[-] Sequence terminated. Zero assets acquired.{RESET}")

    except KeyboardInterrupt:
        print(f"\n{YELLOW}[!] User aborted sequence. Halting event loop.{RESET}")
        sys.exit(130)
    return 0


if __name__ == "__main__":
    main()