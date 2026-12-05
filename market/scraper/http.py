"""Stealth fetching layer: Scrapling + Camoufox only.

Every HTTP(S) fetch in this project goes through this module — no direct
``requests`` / ``urllib`` / ``BeautifulSoup`` usage anywhere else.

Strategy per URL (fast -> stealthy):
  1. ``Fetcher`` (Scrapling static engine: TLS-impersonated HTTP, stealthy
     headers). Handles all JSON APIs + plain HTML, fast and polite.
  2. ``StealthyFetcher`` (Scrapling stealth browser engine, Cloudflare-aware)
     when the fast path looks bot-blocked (403/429/503, captcha / "Just a
     moment" / robot-check markers, empty body).
  3. ``Camoufox`` (anti-detect Firefox fork, headless) as the last resort for
     the hardest walls (interactive Cloudflare, Kasada, DataDome, Noon/Geekay
     style WAFs). The rendered HTML is wrapped back into a Scrapling
     ``Selector`` so downstream parsing is identical.

The public surface intentionally mirrors the old ``requests``-based client
(``get`` / ``get_json`` / ``request``) so the store scrapers did not need
rewrites beyond dropping BeautifulSoup.
"""

from __future__ import annotations

import logging
import random
import threading
import time
from typing import Any
from urllib.parse import urlparse

log = logging.getLogger("http")

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36 CatalogArchiver/1.0"
)

# Substrings that (in an HTML body) mean "a bot-wall answered, not the page".
BLOCK_MARKERS = (
    "just a moment",
    "checking your browser",
    "verify you are human",
    "attention required",
    "robot check",
    "captcha",
    "cloudflare",
    "datadome",
    "kasada",
    "access denied",
    "request blocked",
    "are you a robot",
    "cf-challenge",
    "cf_clearance",
    "__cf_bm",
    "perimeterx",
    "incapsula",
)

RETRY_STATUS = {429, 500, 502, 503, 504}


class CompatResponse:
    """Minimal ``requests.Response``-compatible facade over a Scrapling page.

    Exposes ``.text`` / ``.content`` / ``.json()`` / ``.status_code`` /
    ``.headers`` plus the raw Scrapling object as ``.page`` (a ``Response``
    or ``Selector`` with ``.css()`` / ``.xpath()`` / ``.find_all()``).
    """

    def __init__(self, page: Any, url: str, method: str = "GET"):
        self.page = page
        self.url = url
        self.method = method
        self.status_code: int = int(getattr(page, "status", 200) or 200)
        try:
            body = getattr(page, "body", b"")
            self.content: bytes = body if isinstance(body, (bytes, bytearray)) else str(body).encode("utf-8", "ignore")
        except Exception:  # noqa: BLE001
            self.content = b""
        try:
            headers = getattr(page, "headers", {}) or {}
            self.headers: dict = dict(headers)
        except Exception:  # noqa: BLE001
            self.headers = {}

    @property
    def text(self) -> str:
        try:
            html = getattr(self.page, "html_content", None)
            if html:
                return str(html)
        except Exception:  # noqa: BLE001
            pass
        try:
            return bytes(self.content).decode("utf-8", "ignore")
        except Exception:  # noqa: BLE001
            return ""

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 400

    def json(self) -> Any:
        parse = getattr(self.page, "json", None)
        if callable(parse):
            try:
                return parse()
            except Exception:  # noqa: BLE001
                pass
        import json as _json

        return _json.loads(self.text)

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise IOError(f"HTTP {self.status_code} for {self.url}")


def looks_blocked(status: int, text: str) -> bool:
    if status in (403, 429, 503):
        return True
    if not text or len(text.strip()) < 800:
        lowered = text.lower()
        if any(marker in lowered for marker in BLOCK_MARKERS):
            return True
        # Tiny non-JSON answers on HTML endpoints are usually walls/captchas.
        if status != 200 and len(text.strip()) < 3000:
            return True
    else:
        lowered = text.lower()[:20000]
        if ("just a moment" in lowered and "cloudflare" in lowered) or "robot check" in lowered:
            return True
        # Soft block: HTTP 200 with a stub HTML shell and no title/closing tag.
        # Amazon.ae answers this way once it starts throttling an IP, and the
        # JSON APIs never match because they carry no markup.
        if status == 200 and len(text) < 4000 and "<html" in lowered:
            if "<title" not in lowered and "</html>" not in lowered:
                return True
    return False


def parse_html(html: str, url: str = "") -> Any:
    """Parse raw HTML into a Scrapling ``Selector`` (BeautifulSoup replacement)."""
    from scrapling.parser import Selector

    return Selector(html, url=url)


def _chromium_installed() -> bool:
    """True when Scrapling's Patchright Chromium binary is present (cached).

    Must be probed through *patchright's* driver registry, not the plain
    ``playwright`` package: the two ship different Chromium revisions (1243 vs
    1234) and each only sees its own cache directory, so probing the wrong one
    reports "not installed" while a perfectly good binary sits on disk.
    """
    global _CHROMIUM_OK
    if _CHROMIUM_OK is not None:
        return _CHROMIUM_OK
    _CHROMIUM_OK = False
    try:
        from pathlib import Path

        from patchright.sync_api import sync_playwright

        with sync_playwright() as pw:
            path = pw.chromium.executable_path
        _CHROMIUM_OK = bool(path) and Path(path).exists()
    except Exception:  # noqa: BLE001 - not installed / driver mismatch
        _CHROMIUM_OK = False
    return _CHROMIUM_OK


_CHROMIUM_OK: bool | None = None


class CamoufoxSession:
    """Shared headless Camoufox browser for JS-walled pages.

    One anti-detect Firefox instance is kept warm per process and every render
    reuses it (fresh page per URL). Playwright's sync API is not thread-safe,
    so renders are serialised with a lock — callers fan out with threads and
    simply queue here. A dead browser is discarded and relaunched on next use.

    Returns the fully-rendered HTML (post-JS, post-Challenge) so the usual
    Scrapling ``parse_html`` + CSS/XPath extraction applies unchanged.
    """

    _lock = threading.Lock()
    _browser_cm: Any = None
    _browser: Any = None
    _binary_ok: bool | None = None

    @classmethod
    def available(cls) -> bool:
        """True when the Camoufox browser binary is installed (cached check)."""
        if cls._browser is not None:
            return True
        if cls._binary_ok is False:
            return False
        try:
            from camoufox.pkgman import camoufox_path

            camoufox_path(download_if_missing=False)
            cls._binary_ok = True
        except Exception:  # noqa: BLE001 - missing / outdated binary
            cls._binary_ok = False
        return cls._binary_ok

    @classmethod
    def _ensure(cls) -> Any:
        if cls._browser is not None:
            return cls._browser
        # Fast-fail when the browser binary was never fetched (noisy launch
        # attempts + addon downloads otherwise); caller falls back gracefully.
        from camoufox.pkgman import CamoufoxNotInstalled, camoufox_path

        try:
            camoufox_path(download_if_missing=False)
        except CamoufoxNotInstalled as exc:
            raise IOError(f"camoufox browser not installed ({exc})") from exc
        from camoufox.sync_api import Camoufox

        cls._browser_cm = Camoufox(headless=True, humanize=True)
        cls._browser = cls._browser_cm.__enter__()
        log.info("camoufox browser started (shared session)")
        return cls._browser

    @classmethod
    def _reset(cls) -> None:
        try:
            if cls._browser_cm is not None:
                cls._browser_cm.__exit__(None, None, None)
        except Exception:  # noqa: BLE001
            pass
        cls._browser_cm = None
        cls._browser = None

    @classmethod
    def _await_challenge_clear(cls, page: Any, budget_ms: int) -> None:
        """Poll until the bot-wall interstitial hands over to the real page.

        Cloudflare solves the challenge in-page and only then navigates, so
        the title flips away from the interstitial a few seconds after load.
        Gives up on ``budget_ms`` and lets the caller's wall check decide.
        """
        deadline = time.time() + max(budget_ms, 0) / 1000.0
        while time.time() < deadline:
            try:
                title = (page.title() or "").strip().lower()
            except Exception:  # noqa: BLE001 - navigation in flight; retry
                title = ""
            if not any(
                marker in title
                for marker in ("just a moment", "attention required", "checking your browser")
            ):
                return
            time.sleep(2.0)

    @classmethod
    def render(
        cls,
        url: str,
        wait_selector: str | None = None,
        wait_ms: int = 10000,
        settle_ms: int = 2500,
        timeout_ms: int = 35000,
        challenge_wait_ms: int = 12000,
    ) -> str:
        """Render ``url`` in the shared browser; return final HTML.

        Raises on any failure (callers fall back to snapshots/deeplinks).
        """
        with cls._lock:
            try:
                browser = cls._ensure()
                page = browser.new_page()
            except Exception:
                cls._reset()
                browser = cls._ensure()
                page = browser.new_page()
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                # An interstitial solves itself and then navigates on a delay
                # ("Verification successful. Waiting for <host> to respond").
                # Snapshotting straight after `goto` catches that page instead
                # of the real one, so wait the challenge out first.
                cls._await_challenge_clear(page, challenge_wait_ms)
                if wait_selector:
                    try:
                        page.wait_for_selector(wait_selector, timeout=wait_ms)
                    except Exception:  # noqa: BLE001 - selector may never appear; keep going
                        pass
                try:
                    page.wait_for_timeout(settle_ms)
                except Exception:  # noqa: BLE001
                    pass
                # Let lazy-loaded grids settle: one scroll pass to trigger them.
                try:
                    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    page.wait_for_timeout(1200)
                    page.evaluate("window.scrollTo(0, 0)")
                except Exception:  # noqa: BLE001
                    pass
                html = page.content()
            finally:
                try:
                    page.close()
                except Exception:  # noqa: BLE001
                    pass
            if not html or len(html) < 2000:
                raise IOError(f"camoufox render empty for {url}")
            return html

    @classmethod
    def close(cls) -> None:
        with cls._lock:
            cls._reset()


class HttpClient:
    """Polite, retrying, thread-safe fetch client on Scrapling + Camoufox."""

    def __init__(
        self,
        min_interval: float = 0.4,
        timeout: int = 30,
        retries: int = 4,
        stealth: str = "auto",
        camoufox_timeout_ms: int = 35000,
    ):
        """
        stealth: "auto" (fast -> stealthy browser -> camoufox),
                 "fast" (Fetcher only, for pure JSON APIs),
                 "browser" (skip straight to stealth browser, for known walls).
        """
        self.min_interval = min_interval
        self.timeout = timeout
        self.retries = retries
        self.stealth = stealth
        self.camoufox_timeout_ms = camoufox_timeout_ms
        self._locks: dict[str, threading.Lock] = {}
        self._last: dict[str, float] = {}
        self._guard = threading.Lock()

    # -- politeness ------------------------------------------------------
    def _host_lock(self, host: str) -> threading.Lock:
        with self._guard:
            if host not in self._locks:
                self._locks[host] = threading.Lock()
            return self._locks[host]

    def _throttle(self, host: str) -> None:
        with self._host_lock(host):
            previous = self._last.get(host, 0.0)
            wait = self.min_interval - (time.time() - previous)
            if wait > 0:
                time.sleep(wait)
            self._last[host] = time.time()

    def session(self) -> "HttpClient":
        """Compat shim: the old code reached into ``client.session().headers``.

        There is no persistent ``requests.Session`` anymore (Scrapling manages
        TLS sessions per fetch); returns ``self`` so ``.headers.update`` style
        calls keep working if anyone still makes them.
        """
        return self

    @property
    def headers(self) -> dict:
        return {"User-Agent": USER_AGENT}

    # -- engines ---------------------------------------------------------
    def _fetch_fast(self, method: str, url: str, **kwargs: Any) -> CompatResponse:
        from scrapling.fetchers import Fetcher

        timeout_s = kwargs.pop("timeout", self.timeout)
        # Per-request extras the static engine understands (PC Garage's XHR
        # JSON endpoint needs `X-Requested-With`, etc.). Only the kwargs
        # callers actually pass reach this point — the rest stay dropped.
        extra = {key: kwargs[key] for key in ("headers", "params", "cookies") if key in kwargs}
        # Scrapling static engine: Chrome TLS fingerprint + stealthy headers,
        # Google referer (helps Shopify/WooCommerce WAFs).
        page = Fetcher.get(
            url,
            impersonate="chrome",
            stealthy_headers=True,
            timeout=timeout_s,  # seconds — the static engine is curl_cffi, not Playwright (ms)
            **extra,
        )
        return CompatResponse(page, url, method)

    def _fetch_stealthy_browser(self, url: str) -> CompatResponse:
        """Patchright-Chromium stealth render (Cloudflare solver built in)."""
        from scrapling.fetchers import StealthyFetcher

        page = StealthyFetcher.fetch(
            url,
            headless=True,
            solve_cloudflare=True,
            block_webrtc=True,
            network_idle=True,
            timeout=self.camoufox_timeout_ms,
        )
        return CompatResponse(page, url, "GET")

    def _fetch_camoufox(self, url: str) -> CompatResponse:
        """Last-resort render with the Camoufox anti-detect browser (shared)."""
        html = CamoufoxSession.render(url, timeout_ms=self.camoufox_timeout_ms)
        selector = parse_html(html, url)
        # Give the Selector a Response-like shape for CompatResponse.
        selector.status = 200  # type: ignore[attr-defined]
        selector.headers = {}  # type: ignore[attr-defined]
        selector.body = html.encode("utf-8")  # type: ignore[attr-defined]
        return CompatResponse(selector, url, "GET")

    def _needs_browser(self, response: CompatResponse) -> bool:
        if self.stealth == "browser":
            return True
        if self.stealth == "fast":
            return False
        if response.status_code in RETRY_STATUS or response.status_code in (403, 401):
            return True
        return looks_blocked(response.status_code, response.text)

    def _escalate(self, url: str, blocked: CompatResponse) -> CompatResponse:
        """Bot-wall escalation: Chromium stealth → Camoufox → give up.

        Each engine is tried at most once, and only when its browser binary is
        actually installed, so an uninstalled browser costs nothing instead of
        stalling every fetch behind a failed launch + retry loop.
        """
        engines = []
        if _chromium_installed():
            engines.append(("StealthyFetcher", self._fetch_stealthy_browser))
        if CamoufoxSession.available():
            engines.append(("Camoufox", self._fetch_camoufox))

        for name, engine in engines:
            try:
                response = engine(url)
            except Exception as exc:  # noqa: BLE001
                log.warning("%s failed on %s (%s)", name, url, exc)
                continue
            if not self._needs_browser(response):
                log.info("%s cleared the wall: %s", name, url)
                return response
            log.info("%s still blocked on %s", name, url)

        if not engines:
            log.info(
                "no stealth browser installed (run `scrapling install` + "
                "`camoufox fetch`) — keeping blocked response for %s", url
            )
        return blocked

    # -- public API ------------------------------------------------------
    def request(self, method: str, url: str, **kwargs: Any) -> CompatResponse:
        method = (method or "GET").upper()
        host = urlparse(url).netloc
        last_error: Exception | None = None
        for attempt in range(1, self.retries + 1):
            self._throttle(host)
            try:
                if method != "GET":
                    response = self._fetch_fast(method, url, **kwargs)
                else:
                    response = self._fetch_fast(method, url, **kwargs)
                    if self._needs_browser(response):
                        log.info(
                            "bot-wall suspected (HTTP %s) — escalating: %s",
                            response.status_code, url,
                        )
                        response = self._escalate(url, response)
                if response.status_code in RETRY_STATUS:
                    raise IOError(f"HTTP {response.status_code}")
                return response
            except Exception as exc:  # noqa: BLE001 - retry on anything transport-ish
                last_error = exc
                if attempt == self.retries:
                    break
                delay = min(2**attempt, 12) + random.uniform(0, 0.6)
                log.warning("retry %s/%s %s (%s)", attempt, self.retries, url, exc)
                time.sleep(delay)
        raise IOError(f"failed to fetch {url}: {last_error}")

    def get(self, url: str, **kwargs: Any) -> CompatResponse:
        return self.request("GET", url, **kwargs)

    def get_json(self, url: str, **kwargs: Any) -> Any:
        # JSON APIs go through the fast Scrapling Fetcher; a browser render
        # would return HTML, so never escalate JSON endpoints to a browser
        # unless the fast path outright failed (handled by retries above).
        response = self.get(url, **kwargs)
        response.raise_for_status()
        return response.json()

    def fetch_selector(self, url: str, *, force_browser: bool = False, **kwargs: Any) -> Any:
        """Return the raw Scrapling page/Selector for CSS/XPath parsing."""
        if force_browser or self.stealth == "browser":
            try:
                return self._fetch_stealthy_browser(url).page
            except Exception as exc:  # noqa: BLE001
                log.warning("stealthy browser failed (%s), trying Camoufox", exc)
                return self._fetch_camoufox(url).page
        return self.get(url, **kwargs).page
