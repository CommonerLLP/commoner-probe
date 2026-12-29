# SPDX-License-Identifier: MIT
"""HTTP client for probe — state mandatory-disclosure portals.

Design (after the origin project's scraper/fetch.py)
---------------------------------------------
Everything in the first three bullets holds on BOTH sessions — the requests-
backed RetrySession and the zero-dependency StdlibSession. That is deliberate:
`dependencies = []` makes the stdlib path the DEFAULT install, so a guarantee
that held only with an extra installed would be false for most users. It was
false until 2026-08-01, when the fallback had none of these and this docstring
claimed all of them.

- SSRF guard: every URL is checked against url_safety.is_safe_url() before
  the first request. Rejects non-http(s), unresolvable hosts, and any URL
  resolving to private/loopback/link-local/reserved IP space.
- robots.txt: checked per domain before the first request to that domain.
  Fail-open — if robots.txt cannot be fetched, the request proceeds. A URL
  explicitly disallowed raises PermissionError. Cached per (domain,
  User-Agent) for the lifetime of the session — two request identities
  against one host get independent parsers, so the first UA's result
  (e.g. a WAF 403 read as disallow-all) never leaks into another UA's
  session (Codex review, PR #41).
- Per-domain rate limiting: 1 req/s default, enforced globally across all
  sessions via a module-level last-request dict.
- Exponential backoff with equal jitter on 5xx, 429 and network errors: up to
  MAX_RETRIES attempts, sleep capped at 30s. `Retry-After` is honoured when the
  server sends one; a value above RETRY_AFTER_MAX_SEC raises rather than
  blocking the process. Government portals 429/503 without warning, and a 429
  returned to the caller unretried is how a polite crawler gets blocked.
- requests_cache (optional, 6h TTL, stale_if_error=True): if the upstream
  returns 5xx or raises a network error AND a stale cached copy exists, the
  stale copy is served — corpora must survive portal downtime.
  Install via: pip install commoner-probe[cache]
  Without it, a plain requests.Session is used (no caching).
- User-Agent identifies the library so portal operators can reach us.
- Stdlib fallback: if requests is not installed at all, a minimal urllib-based
  implementation is used. It carries the SSRF guard, the robots check and the
  rate limit, but has no retry, no backoff and no cache — which also means no
  429 or `Retry-After` handling. It is safe to point at a government portal;
  it is not equipped to crawl one at volume. Use commoner-probe[http] for that.

Call-site contract
------------------
All existing callers use `session.get(url, ...)`. RetrySession preserves this
interface exactly — no call-site changes required.

Cache location
--------------
Defaults to $TMPDIR/commoner_probe_http_cache/. Override via COMMONER_CACHE_DIR (deprecated: SANSAD_CACHE_DIR).
"""

from __future__ import annotations

import http.cookiejar
import json
import os
import random
import re
import ssl
import time
import types
import urllib.error
import urllib.request
import urllib.robotparser
import warnings
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlencode, urlparse

from .url_safety import is_safe_url

try:
    from importlib.metadata import version as _importlib_version
    TOOL_VERSION = _importlib_version("commoner-probe")
except Exception:
    TOOL_VERSION = "0.0.0"
USER_AGENT = (
    f"commoner-probe/{TOOL_VERSION} "
    "(+https://github.com/CommonerLLP/commoner-probe; "
    "public-interest research; rate-limited)"
)

DEFAULT_RATE_LIMIT_SEC = 1.0
CACHE_TTL_SEC = 6 * 3600
MAX_RETRIES = 3
# Statuses worth retrying beyond 5xx. A 429 is the portal asking for a slower
# rate; returning it to the caller unretried, and then continuing at the normal
# cadence, is how a polite crawler becomes a blocked one.
RETRYABLE_STATUSES = frozenset({429})
# Longest `Retry-After` this client will wait out. A portal asking for more than
# this is telling us to stop, not to sleep through it holding the process.
RETRY_AFTER_MAX_SEC = 30.0
# Bound on the robots.txt fetch. urllib.robotparser.RobotFileParser.read()
# calls urlopen() with no timeout and will hang indefinitely against a host
# that accepts the connection but never responds (observed against some
# government portals). We fetch robots.txt ourselves with this timeout instead.
ROBOTS_TIMEOUT_SEC = 10.0
# The Wayback Machine is a free public library that is often overloaded. It gets one
# request in this many seconds. After one HTTP 429, this process sends it nothing more.
WAYBACK_HOST = "web.archive.org"
WAYBACK_INTERVAL_SEC = 5.0

_last_request_by_domain: dict[str, float] = {}
_refused_by: set[str] = set()
# Keyed by (domain, user_agent): the robots.txt fetch is made with a specific
# identity and the parsed rules are UA-specific, so keying by domain alone
# let the first session's result stick for every later session with a
# different UA against the same host (Codex review, PR #41).
_robot_parsers: dict[tuple[str, str], urllib.robotparser.RobotFileParser] = {}


def _uncached(session: Any):
    """Bypass an optional HTTP cache for a request that needs current bytes."""
    disabled = getattr(session, "cache_disabled", None)
    return disabled() if callable(disabled) else nullcontext()


def _get_robot_parser(url: str, *, user_agent: str = USER_AGENT) -> urllib.robotparser.RobotFileParser:
    """Return a cached RobotFileParser for the domain of *url*.

    Only a rule that the site publishes can refuse a path. If robots.txt cannot
    be read (an HTTP error, a timeout, a network error), every path is allowed.
    RFC 9309 section 2.3.1.3 says that a crawler may access any resource when
    the file answers 4xx, and that includes 401 and 403. Two government hosts
    answer 403 for the file and 200 for the documents. For a 5xx the RFC says
    to assume a ban. This client allows it, because government servers often
    fail on a path they do not have.

    ``RobotFileParser.read()`` calls ``urlopen`` with no timeout and can hang on
    a host that never responds. This fetch stops after ``ROBOTS_TIMEOUT_SEC``.

    *user_agent* is used for the robots.txt fetch and is part of the cache key.
    The identity that asks must be the identity that requests the pages.
    """
    parsed = urlparse(url)
    key = (parsed.netloc, user_agent)
    if key not in _robot_parsers:
        rp = urllib.robotparser.RobotFileParser()
        robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
        rp.set_url(robots_url)
        try:
            req = urllib.request.Request(robots_url, headers={"User-Agent": user_agent})
            # Without the intermediates, a site with an incomplete chain would
            # fail here, and failing open would ignore its rules.
            with urllib.request.urlopen(
                req, timeout=ROBOTS_TIMEOUT_SEC, context=verifying_context()
            ) as resp:
                raw = resp.read()
            rp.parse(raw.decode("utf-8", errors="replace").splitlines())
        except Exception:
            rp.allow_all = True
        _robot_parsers[key] = rp
    return _robot_parsers[key]


def _cache_dir() -> Path:
    override = os.environ.get("COMMONER_CACHE_DIR") or os.environ.get("SANSAD_CACHE_DIR")
    p = Path(override) if override else Path(os.environ.get("TMPDIR", "/tmp")) / "commoner_probe_http_cache"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _retry_delay(attempt: int, resp: Any) -> float:
    """Seconds to wait before retry *attempt*.

    Honours ``Retry-After`` when the server sends one, capped at
    ``RETRY_AFTER_MAX_SEC`` — above that this raises rather than blocking the
    process for however long the portal named.

    Otherwise exponential backoff with *equal* jitter: half the window fixed,
    half random, so concurrent clients do not retry in lockstep. Full jitter
    (``uniform(0, base)``) is deliberately not used — a delay that can round to
    zero is not a backoff.
    """
    after = None
    if resp is not None:
        headers = getattr(resp, "headers", None) or {}
        after = headers.get("Retry-After") or headers.get("retry-after")
    if after is not None:
        try:
            seconds = float(str(after).strip())
        except ValueError:
            seconds = None  # HTTP-date form; fall through to plain backoff
        if seconds is not None:
            if seconds > RETRY_AFTER_MAX_SEC:
                raise RuntimeError(
                    f"server asked for Retry-After: {seconds:g}s, above the "
                    f"{RETRY_AFTER_MAX_SEC:g}s cap — stopping rather than blocking"
                )
            return max(0.0, seconds)
    base = min(30.0, 2.0 ** attempt)
    return base / 2 + random.uniform(0, base / 2)


class ArchiveRefused(RuntimeError):
    """The Wayback Machine answered HTTP 429, so this process asks it nothing more."""

    def __init__(self) -> None:
        super().__init__(
            f"HTTP 429 {WAYBACK_HOST}: the Internet Archive asked for fewer requests. "
            "This run sends it no more. Wait some hours, then run the command again")


def _heed_refusal(domain: str, status: int) -> None:
    """Stop for good when the Wayback Machine asks for fewer requests."""
    if domain == WAYBACK_HOST and status == 429:
        _refused_by.add(domain)
        raise ArchiveRefused


def _rate_limit(domain: str, min_interval_sec: float) -> None:
    if domain in _refused_by:
        raise ArchiveRefused
    if domain == WAYBACK_HOST:
        min_interval_sec = max(min_interval_sec, WAYBACK_INTERVAL_SEC)
    last = _last_request_by_domain.get(domain, 0.0)
    wait = min_interval_sec - (time.monotonic() - last)
    if wait > 0:
        time.sleep(wait)
    _last_request_by_domain[domain] = time.monotonic()


try:
    import requests  # type: ignore[import]
except ModuleNotFoundError:
    requests = None  # type: ignore[assignment]

try:
    import certifi
except ImportError:
    certifi = None  # type: ignore[assignment]


class _CaseInsensitiveHeaders(dict):
    """A header map that reads by any casing, as ``requests`` does.

    HTTP header names are case-insensitive and servers differ, so a caller
    that reads ``Content-Type`` must not depend on the server having sent that
    exact spelling.
    """

    def __init__(self, source: Mapping[str, str]) -> None:
        super().__init__(source)
        self._lower = {k.lower(): v for k, v in source.items()}

    def get(self, key, default=None):  # type: ignore[override]
        return self._lower.get(key.lower(), default)

    def __getitem__(self, key):
        return self._lower[key.lower()]

    def __contains__(self, key) -> bool:
        return isinstance(key, str) and key.lower() in self._lower


class StdlibResponse:
    """Zero-dependency stand-in for ``requests.Response``.

    Used when ``requests`` is not installed at all. Defined unconditionally
    (not inside the fallback branch) so the fallback contract is importable
    and testable in every environment. ``content`` is part of that contract:
    PDF adapters (ddg, doe, dspace, debates) read ``r.content`` for binary
    downloads — without it the stdlib fallback crashed with AttributeError
    on every document fetch (Codex review, PR #41).

    ``headers`` is part of it for the same reason. A portal announces what it
    is actually serving in ``Content-Type``, and one endpoint answers a
    request for a PDF with JSON. A caller reading that header worked with the
    extra installed and raised ``AttributeError`` without it, which is the
    difference the fallback exists to remove. The map is case-insensitive,
    because ``requests`` reads ``Content-Type`` and a server may send
    ``content-type``.
    """

    def __init__(self, url: str, status_code: int, body: bytes,
                 headers: Mapping[str, str] | None = None) -> None:
        self.url = url
        self.status_code = status_code
        self._body = body
        self.text = body.decode("utf-8", errors="replace")
        self.headers = _CaseInsensitiveHeaders(headers or {})

    @property
    def content(self) -> bytes:
        return self._body

    def json(self) -> dict | list:
        return json.loads(self.text)

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code} for {self.url}")

    def iter_content(self, chunk_size: int = 16384):
        for i in range(0, len(self._body), chunk_size):
            yield self._body[i : i + chunk_size]


#: Ceiling for a response body read into memory or written to disk. Government
#: portals mis-serve: a redirect to a video, a directory listing generated
#: forever, a 20 GB dump behind a link that looks like a PDF. Large enough for
#: the biggest artefact this package legitimately fetches (a ~200 MB census
#: ZIP), small enough that the failure is an exception rather than the machine.
MAX_RESPONSE_BYTES = 512 * 1024 * 1024


class ChallengeDetected(RuntimeError):
    """A WAF answered instead of the source, and it answered with a 2xx.

    Worse than a block, because it passes every check a caller makes.
    ``raise_for_status()`` succeeds on a 202, and ``json.loads(b"")`` then throws
    ``JSONDecodeError: Expecting value: line 1 column 1`` — so the natural next
    move is to doubt the URL. Measured against a Harvard Dataverse API on
    2026-08-14: every scripted request answered ``202``, ``server: awselb/2.0``,
    ``x-amzn-waf-action: challenge``, ``content-length: 0``. The DOI was correct
    the whole time.
    """


#: The header an AWS WAF sets when it serves a challenge rather than the source.
WAF_ACTION_HEADER = "x-amzn-waf-action"


def challenge_reason(resp: Any, *, expect_body: bool = False) -> str | None:
    """Why this response is a challenge rather than an answer, or None.

    Two signatures. The WAF header is unambiguous wherever it appears. An empty
    body on a 2xx is a challenge only where the caller expected content, so
    ``expect_body`` is the caller's statement rather than a guess: a 204 and a
    HEAD are legitimately empty.
    """
    headers = getattr(resp, "headers", None) or {}
    action = ""
    if hasattr(headers, "get"):
        action = str(headers.get(WAF_ACTION_HEADER) or headers.get(WAF_ACTION_HEADER.title()) or "")
    if action:
        return (f"{WAF_ACTION_HEADER}: {action} — a WAF answered, not the source. This "
                "host needs a browser session or a mirror that is not challenged. Look "
                "for the mirror first.")
    status = getattr(resp, "status_code", None)
    if expect_body and status is not None and 200 <= int(status) < 300:
        body = getattr(resp, "text", None)
        if body is not None and not str(body).strip():
            return (f"HTTP {status} with an empty body where content was expected — the "
                    "AWS WAF challenge grammar. It is not an empty result, and it is not "
                    "an API error.")
    return None


def refuse_challenge(resp: Any, url: str, *, expect_body: bool = False) -> None:
    """Raise :class:`ChallengeDetected` when *resp* is a challenge."""
    reason = challenge_reason(resp, expect_body=expect_body)
    if reason:
        raise ChallengeDetected(f"{url}: {reason}")


# Paths that only the bot filters of F5 and Cloudflare use.
_BOT_FILTER_PAGE = re.compile(rb"/TSPD/|/cdn-cgi/challenge-platform/")


_PAGE_START = 4096


def is_web_page(body: bytes) -> bool:
    """True when *body* starts as an HTML document."""
    start = body[:_PAGE_START].removeprefix(b"\xef\xbb\xbf").lstrip().lower()
    # An XHTML page starts with an XML declaration, and some pages start with a comment.
    while start.startswith((b"<?xml", b"<!--")):
        start = start.partition(b"?>" if start.startswith(b"<?") else b"-->")[2].lstrip()
    return bool(re.match(rb"<!doctype\s+html|<html", start))


def is_saved_web_page(path: Path) -> bool:
    """True when the file at *path* is a web page. False when there is no file.

    A resume check uses this to fetch again what an earlier version saved.
    """
    if not path.is_file():
        return False
    with path.open("rb") as f:
        return is_web_page(f.read(_PAGE_START))


def refuse_web_page(body: bytes, url: str) -> None:
    """Raise when a web page arrived where the caller expected a file.

    A server can answer 200 with an error page or a bot check. Saved under the
    file's name, that page reads as a downloaded document.
    """
    if not is_web_page(body):
        return
    if _BOT_FILTER_PAGE.search(body[:4096]):
        raise ChallengeDetected(f"{url}: a bot filter answered, not the source")
    raise ValueError(f"{url}: a web page arrived, not the file")


class TLSVerificationDisabled(UserWarning):
    """Raised as a warning whenever a session is built with ``verify=False``.

    A lapsed government certificate is a real reason to fetch without checking
    it, but the decision must show up in a run log, not hide in a monkeypatch.
    Filter it to an error in a test or CI run that must never skip verification.
    """


_INTERMEDIATES = Path(__file__).with_name("certs") / "intermediates.pem"


def _add_intermediates(ctx: ssl.SSLContext) -> ssl.SSLContext:
    """Let *ctx* complete the chain for servers that omit an intermediate.

    Python 3.13 sets VERIFY_X509_PARTIAL_CHAIN, which would turn each of these
    into a trust anchor. Clearing it keeps the rule that a chain must end at a
    trusted root.
    """
    ctx.load_verify_locations(cafile=str(_INTERMEDIATES))
    ctx.verify_flags &= ~ssl.VERIFY_X509_PARTIAL_CHAIN
    return ctx


def verifying_context() -> ssl.SSLContext:
    """A verifying context that also knows the intermediates in ``certs/``.

    Several government servers send a certificate without its intermediate.
    Browsers fetch the missing one, and Python doesn't, so verification fails
    on a genuine site.

    The system's own roots can be years old, so certifi's are added when it's
    installed. SSL_CERT_FILE and SSL_CERT_DIR name the user's choice of roots,
    and nothing is added to that choice.
    """
    ctx = ssl.create_default_context()
    if certifi is not None and not ({"SSL_CERT_FILE", "SSL_CERT_DIR"} & os.environ.keys()):
        ctx.load_verify_locations(cafile=certifi.where())
    return _add_intermediates(ctx)


def _tls_context(
    verify: bool, ca_bundle: str | None, *, legacy_tls: bool = False
) -> ssl.SSLContext:
    """The stdlib context for a verify/ca_bundle/legacy_tls combination."""
    if not verify:
        warnings.warn(
            "TLS certificate verification is OFF for this session. Record the "
            "reason with the run's provenance.",
            TLSVerificationDisabled, stacklevel=3,
        )
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    elif ca_bundle:
        ctx = ssl.create_default_context()
        ctx.load_verify_locations(cafile=ca_bundle)
    else:
        ctx = verifying_context()
    if legacy_tls:
        ctx.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
    return ctx


class ResponseTooLarge(RuntimeError):
    """A response body outran its ceiling. Raised, never truncated.

    Truncating would hand the caller a short file that looks complete — the
    same silent success the atomic-PDF-write fix exists to prevent.
    """


def iter_capped(resp: Any, *, max_bytes: int | None = None, chunk_size: int = 16384):
    """Yield a response's chunks, refusing once *max_bytes* have arrived.

    Counts the bytes that actually arrive rather than trusting Content-Length,
    which is a number the server supplies about itself.

    The ceiling defaults to ``MAX_RESPONSE_BYTES`` read at CALL time. A default
    argument would freeze the value at import, so raising or lowering the
    constant would change nothing — a knob that cannot turn.
    """
    if max_bytes is None:
        max_bytes = MAX_RESPONSE_BYTES
    seen = 0
    for chunk in resp.iter_content(chunk_size=chunk_size):
        if not chunk:
            continue
        seen += len(chunk)
        if seen > max_bytes:
            raise ResponseTooLarge(
                f"response exceeds the {max_bytes} byte ceiling (stopped at {seen})"
            )
        yield chunk


def read_capped_response(resp: Any, *, max_bytes: int | None = None, chunk_size: int = 16384) -> bytes:
    """The whole body, or ``ResponseTooLarge`` before it is all in memory.

    ``b"".join(resp.iter_content(...))`` passes ``stream=True`` and then
    buffers everything anyway, so streaming bought nothing.
    """
    return b"".join(iter_capped(resp, max_bytes=max_bytes, chunk_size=chunk_size))


def get_capped_response(
    session: Any,
    url: str,
    *,
    max_bytes: int | None = None,
    refuse_challenges: bool = False,
    **kwargs: Any,
) -> tuple[Any, bytes]:
    """GET *url* and return ``(response, body)``, the body bounded by *max_bytes*.

    For a caller that needs the response's headers or status as well as the
    bytes, for example to pass it to :func:`refuse_challenge`. The streamed
    body is already read, so use the returned bytes, not ``response.content``.
    With ``commoner-probe[http]`` a connection reset during the body read is
    retried, as in :func:`get_capped`. Without the extra it is not.

    With ``refuse_challenges=True`` the response is checked by
    :func:`refuse_challenge` with ``expect_body=True`` once the body is read,
    and ``ChallengeDetected`` is raised for a WAF header or an empty 2xx body.
    The check sees the bytes already read, which a streamed ``response.text``
    can no longer give.
    """
    kwargs.setdefault("stream", True)
    # With commoner-probe[http], a server can reset the connection after the
    # headers, while the body is being read. The session's own retry loop has
    # returned by then, so the whole GET is retried here, up to MAX_RETRIES
    # attempts with the same backoff. ResponseTooLarge is not a connection
    # error and is never retried. StdlibSession reads the whole body inside
    # session.get, outside this try, so on a default install a truncated body
    # raises http.client.IncompleteRead and is not retried.
    reset_errors: tuple[type[BaseException], ...] = (ConnectionError,)
    # Without the [http] extra `requests` is a SimpleNamespace with only
    # `Session`, so test for `exceptions`, not for None.
    req_exc = getattr(requests, "exceptions", None)
    if req_exc is not None:
        reset_errors += (req_exc.ChunkedEncodingError, req_exc.ConnectionError)
    for attempt in range(MAX_RETRIES):
        resp = session.get(url, **kwargs)
        resp.raise_for_status()
        try:
            body = read_capped_response(resp, max_bytes=max_bytes)
        except reset_errors:
            if attempt == MAX_RETRIES - 1:
                raise
            time.sleep(_retry_delay(attempt, None))
            continue
        if refuse_challenges:
            seen = types.SimpleNamespace(
                headers=getattr(resp, "headers", None),
                status_code=getattr(resp, "status_code", None),
                text=body.decode("utf-8", errors="replace"),
            )
            refuse_challenge(seen, url, expect_body=True)
        return resp, body
    raise AssertionError("unreachable")  # pragma: no cover


def get_capped(session: Any, url: str, *, max_bytes: int | None = None, **kwargs: Any) -> bytes:
    """GET *url* and return the body, bounded by *max_bytes*.

    For the ``body = session.get(...).content`` shape, which buffers whatever
    the server sends. Requests streams; :class:`StdlibSession` cannot, so it
    applies the same ceiling to its own read.

    With ``commoner-probe[http]`` a connection reset during the body read is
    retried, up to ``MAX_RETRIES`` attempts. Without the extra it is not:
    :class:`StdlibSession` reads the body inside ``session.get`` and a truncated
    body raises ``http.client.IncompleteRead``.
    """
    return get_capped_response(session, url, max_bytes=max_bytes, **kwargs)[1]


class StdlibSession:
    """The session a default ``pip install commoner-probe`` gets.

    ``dependencies = []`` means this is not an edge case — with no extras
    installed there is no ``requests``, so every probe in the package runs
    through this class. It therefore applies the same SSRF, robots and
    rate-limit policy as :class:`RetrySession`; the module docstring's
    guarantees hold on both paths or they are not guarantees.

    None of that costs a dependency. ``is_safe_url`` is stdlib-only, and
    ``_get_robot_parser`` / ``_rate_limit`` are defined above the ``import
    requests`` in this module so both sessions can reach them.

    What this still does NOT do, and callers should know: no retry, no
    backoff, no response cache. Those need ``commoner-probe[http]``.
    """

    def __init__(
        self,
        *,
        user_agent: str | None = None,
        rate_limit_sec: float = DEFAULT_RATE_LIMIT_SEC,
        verify: bool = True,
        ca_bundle: str | None = None,
        legacy_tls: bool = False,
    ) -> None:
        self.headers: dict[str, str] = {"User-Agent": user_agent or USER_AGENT}
        self._user_agent = user_agent or USER_AGENT
        self.rate_limit_sec = rate_limit_sec
        self._cookie_jar = http.cookiejar.CookieJar()
        self.cookies = self._cookie_jar
        # verify=False is a caller decision, and it warns so the run log carries it.
        self._ssl_context = _tls_context(verify, ca_bundle, legacy_tls=legacy_tls)

    def get(self, url: str, *, respect_robots: bool = True, **kwargs: Any) -> StdlibResponse:
        return self._request("GET", url, respect_robots=respect_robots, **kwargs)

    def post(self, url: str, *, respect_robots: bool = True, **kwargs: Any) -> StdlibResponse:
        return self._request("POST", url, respect_robots=respect_robots, **kwargs)

    def _request(
        self, method: str, url: str, *, respect_robots: bool = True, **kwargs: Any
    ) -> StdlibResponse:
        # Same order as RetrySession._request: reject, then ask permission,
        # then wait our turn. Checked BEFORE the params are appended, because
        # the scheme and host are what the guard judges and neither changes.
        headers = {**self.headers, **(kwargs.get("headers") or {})}
        # Ask permission as the identity we will actually send. A per-request
        # or mutated User-Agent made the robots check answer for a crawler that
        # never made the request.
        user_agent = headers.get("User-Agent") or self._user_agent
        if not is_safe_url(url):
            raise ValueError(f"URL rejected by SSRF guard: {url}")
        if respect_robots:
            rp = _get_robot_parser(url, user_agent=user_agent)
            if not rp.can_fetch(user_agent, url):
                raise PermissionError(f"Disallowed by robots.txt: {url}")
        _rate_limit(urlparse(url).netloc, self.rate_limit_sec)

        params = kwargs.get("params")
        if params:
            sep = "&" if "?" in url else "?"
            url = url + sep + urlencode(params)
        timeout = kwargs.get("timeout") or 60
        body = kwargs.get("data")
        if body is None and kwargs.get("json") is not None:
            # The requests path reads `json=`; this one read only `data=` and
            # dropped it in silence, so a default install posted an EMPTY body
            # and the server answered as if the caller had sent nothing. Encode
            # it here rather than in each caller: every adapter shares this
            # client, and the next one would repeat the bug.
            body = json.dumps(kwargs["json"]).encode("utf-8")
            # HTTP header names are case-insensitive. `setdefault` is not, so a
            # caller who sent `content-type` in another case got a SECOND,
            # conflicting header instead of keeping their own.
            if not any(k.lower() == "content-type" for k in headers):
                headers["Content-Type"] = "application/json"
        if isinstance(body, Mapping):
            # A dict reached urllib unencoded and failed inside http.client
            # with "can't concat str to bytes", which reads as a transport
            # fault. The requests path form-encodes a dict; this one must too.
            body = urlencode(body)
            if not any(k.lower() == "content-type" for k in headers):
                headers["Content-Type"] = "application/x-www-form-urlencoded"
        if isinstance(body, str):
            body = body.encode("utf-8")
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        handlers: list[Any] = [
            urllib.request.HTTPCookieProcessor(self._cookie_jar),
            self._redirect_handler(),
        ]
        handlers.append(urllib.request.HTTPSHandler(context=self._ssl_context))
        opener = urllib.request.build_opener(*handlers)
        try:
            with opener.open(req, timeout=timeout) as resp:
                # Bounded read: urllib buffers, so `stream=True` cannot help
                # here. One byte past the ceiling is enough to tell.
                body = resp.read(MAX_RESPONSE_BYTES + 1)
                if len(body) > MAX_RESPONSE_BYTES:
                    raise ResponseTooLarge(
                        f"{url} exceeds the {MAX_RESPONSE_BYTES} byte ceiling"
                    )
                # `getattr`, because the header map is the one part of the
                # urlopen contract a stand-in commonly omits, and a missing
                # header map must not turn a good response into a crash.
                return StdlibResponse(getattr(resp, "url", None) or url, resp.status, body,
                                      dict(getattr(resp, "headers", None) or {}))
        except urllib.error.HTTPError as exc:
            _heed_refusal(urlparse(url).netloc, exc.code)
            return StdlibResponse(url, exc.code, exc.read(),
                                  dict(getattr(exc, "headers", None) or {}))

    @staticmethod
    def _redirect_handler() -> urllib.request.HTTPRedirectHandler:
        """Re-run the SSRF guard on every redirect target.

        urllib follows redirects inside ``urlopen``, so the guard saw only the
        first URL. A public host answering 302 to ``http://169.254.169.254/``
        reached the cloud metadata service with the guard none the wiser.
        """

        class _GuardedRedirects(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                if not is_safe_url(newurl):
                    raise ValueError(f"Redirect target rejected by SSRF guard: {newurl}")
                return super().redirect_request(req, fp, code, msg, headers, newurl)

        return _GuardedRedirects()


if requests is not None:
    from requests.adapters import HTTPAdapter
    from urllib3.connection import HTTPSConnection
    from urllib3.connectionpool import HTTPSConnectionPool
    from urllib3.util.ssl_ import create_urllib3_context, resolve_cert_reqs

    def _guard_every_hop(session: Any) -> Any:
        """Check each address that *session* sends to, and so each redirect.

        requests follows a redirect inside ``Session.send``. A check of the first
        address alone let a public host redirect to a private one.
        """
        send = session.send

        def guarded_send(request: Any, **kwargs: Any) -> Any:
            if not is_safe_url(request.url):
                raise ValueError(f"URL rejected by SSRF guard: {request.url}")
            return send(request, **kwargs)

        session.send = guarded_send
        return session

    try:
        from requests_cache import CachedSession  # type: ignore[import]

        def _make_base_session() -> Any:
            s = CachedSession(
                cache_name=str(_cache_dir() / "http_cache"),
                expire_after=CACHE_TTL_SEC,
                allowable_methods=("GET", "HEAD"),
                stale_if_error=True,
            )
            s.headers.update({"User-Agent": USER_AGENT})
            return _guard_every_hop(s)

    except ImportError:

        def _make_base_session() -> Any:  # type: ignore[misc]
            s = requests.Session()
            s.headers.update({"User-Agent": USER_AGENT})
            return _guard_every_hop(s)

    class _TlsContextAdapter(HTTPAdapter):
        """An adapter that connects with one prepared SSL context."""

        def __init__(self, ssl_context: ssl.SSLContext) -> None:
            self._ssl_context = ssl_context
            super().__init__()

        def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
            pool_kwargs["ssl_context"] = self._ssl_context
            return super().init_poolmanager(connections, maxsize, block=block, **pool_kwargs)

        def proxy_manager_for(self, proxy, **proxy_kwargs):
            proxy_kwargs["ssl_context"] = self._ssl_context
            return super().proxy_manager_for(proxy, **proxy_kwargs)

    class _ChainCompletingConnection(HTTPSConnection):
        """Verifies with the intermediates in a context of its own.

        urllib3 loads the roots and the client certificate INTO the context it
        is given. A context shared between connections therefore carries one
        call's roots and identity into the next, so each connection builds one.
        An unverified connection is left to urllib3.
        """

        def connect(self):
            if resolve_cert_reqs(self.cert_reqs) != ssl.CERT_NONE:
                context = _add_intermediates(create_urllib3_context())
                if not (self.ca_certs or self.ca_cert_dir):
                    # Some versions of requests put the default roots in the
                    # context that this one replaces, and name no bundle.
                    context.load_verify_locations(requests.adapters.DEFAULT_CA_BUNDLE_PATH)
                self.ssl_context = context
            return super().connect()

    class _ChainCompletingPool(HTTPSConnectionPool):
        ConnectionCls = _ChainCompletingConnection

    class _DefaultTlsAdapter(HTTPAdapter):
        """Adds the intermediates to every verified connection.

        They work with any set of roots, including one that REQUESTS_CA_BUNDLE
        names, because they never become roots themselves. A SOCKS proxy has a
        pool class of its own and keeps it.
        """

        def init_poolmanager(self, *args, **kwargs):
            super().init_poolmanager(*args, **kwargs)
            _complete_chains(self.poolmanager)

        def proxy_manager_for(self, *args, **kwargs):
            return _complete_chains(super().proxy_manager_for(*args, **kwargs))

    def _complete_chains(manager):
        classes = manager.pool_classes_by_scheme
        if classes["https"] is HTTPSConnectionPool:
            manager.pool_classes_by_scheme = {**classes, "https": _ChainCompletingPool}
        return manager

    class RetrySession:
        """requests.Session wrapper with SSRF guard, per-domain rate-limit,
        and 5xx backoff. Preserves the .get() / .headers interface.
        """

        def __init__(self, rate_limit_sec: float = DEFAULT_RATE_LIMIT_SEC, *, user_agent: str | None = None,
                     verify: bool = True, ca_bundle: str | None = None, legacy_tls: bool = False) -> None:
            self._session = _make_base_session()
            # requests lets REQUESTS_CA_BUNDLE / CURL_CA_BUNDLE override
            # Session.verify, but not a per-request verify. So _request passes
            # an explicit choice on every call.
            self._verify: bool | str | None = None
            if legacy_tls:
                self._session.mount(
                    "https://", _TlsContextAdapter(_tls_context(verify, ca_bundle, legacy_tls=True)))
                if not verify:
                    self._verify = False
                elif ca_bundle:
                    self._verify = ca_bundle
            elif not verify:
                _tls_context(False, None)  # the warning; requests needs only the flag
                self._verify = False
            elif ca_bundle:
                self._verify = ca_bundle
            else:
                self._session.mount("https://", _DefaultTlsAdapter())
            if self._verify is not None:
                self._session.verify = self._verify
            self.rate_limit_sec = rate_limit_sec
            self._user_agent = user_agent or USER_AGENT
            if user_agent:
                self._session.headers["User-Agent"] = user_agent
            self.headers = self._session.headers

        def get(self, url: str, *, respect_robots: bool = True, **kwargs: Any) -> Any:
            return self._request("GET", url, respect_robots=respect_robots, **kwargs)

        def post(self, url: str, *, respect_robots: bool = True, **kwargs: Any) -> Any:
            # Explicit, so it shadows __getattr__'s passthrough to the bare
            # requests.Session — which would silently skip the SSRF guard,
            # rate limit, and 5xx backoff that every other request gets.
            # Needed by API sources that take POST (api.indiankanoon.org).
            return self._request("POST", url, respect_robots=respect_robots, **kwargs)

        def _request(self, method: str, url: str, *, respect_robots: bool = True,
                     max_attempts: int = MAX_RETRIES, **kwargs: Any) -> Any:
            """``max_attempts=1`` suits a request that is slow or heavy to answer,
            where the caller decides whether to ask again."""
            if not is_safe_url(url):
                raise ValueError(f"URL rejected by SSRF guard: {url}")
            # ``respect_robots=False`` is an explicit, per-call opt-out for
            # public-interest official sources (e.g. a recruitment portal that
            # blanket-disallows crawlers); callers gate it on registry config.
            if respect_robots:
                # Ask permission as the identity we will actually send, as
                # StdlibSession does. A per-request User-Agent made the robots
                # check answer for the session default, and a WAF that answers
                # the default with 403 turned that into "disallow all". Merge
                # case-insensitively so a lowercase ``user-agent`` key counts.
                merged = requests.structures.CaseInsensitiveDict(self._session.headers)
                merged.update(kwargs.get("headers") or {})
                user_agent = merged.get("User-Agent") or self._user_agent
                rp = _get_robot_parser(url, user_agent=user_agent)
                if not rp.can_fetch(user_agent, url):
                    raise PermissionError(f"Disallowed by robots.txt: {url}")
            domain = urlparse(url).netloc
            _rate_limit(domain, self.rate_limit_sec)
            if domain == WAYBACK_HOST:
                max_attempts = 1  # its callers hold the retries, and the two would multiply
            if self._verify is not None:
                kwargs.setdefault("verify", self._verify)
            last_exc: Exception | None = None
            for attempt in range(max_attempts):
                try:
                    resp = self._session.request(method, url, **kwargs)
                    _heed_refusal(domain, resp.status_code)
                    if (
                        500 <= resp.status_code < 600
                        or resp.status_code in RETRYABLE_STATUSES
                    ):
                        last_exc = RuntimeError(f"HTTP {resp.status_code} {url}")
                        # Only wait when another attempt remains. Sleeping after
                        # the last one costs the caller the full delay with no
                        # request left to make — a persistent 429 with
                        # Retry-After: 30 burned 30s after the budget was spent
                        # (Codex, PR #97).
                        if attempt < max_attempts - 1:
                            time.sleep(_retry_delay(attempt, resp))
                        continue
                    return resp
                except requests.RequestException as exc:
                    last_exc = exc
                    if attempt < max_attempts - 1:
                        time.sleep(_retry_delay(attempt, None))
            raise last_exc or RuntimeError(f"max retries exceeded for {url}")

        # Every verb that makes a request must go through _request. Only get
        # and post were wrapped, so `session.head(url)` — the natural way to
        # check a document's size or type before downloading it — fell through
        # __getattr__ to the bare requests.Session and skipped the SSRF guard,
        # the robots check, the rate limit and the backoff. The comment above
        # post records that this trap was already hit once; wrapping the rest
        # closes the general case rather than the next instance of it.
        def head(self, url: str, *, respect_robots: bool = True, **kwargs: Any) -> Any:
            # requests.Session.head defaults allow_redirects to False and
            # Session.request defaults it to True. Routing HEAD through request
            # silently flipped it, so a size check on a redirecting URL started
            # fetching the target instead of reporting the 302.
            kwargs.setdefault("allow_redirects", False)
            return self._request("HEAD", url, respect_robots=respect_robots, **kwargs)

        def put(self, url: str, *, respect_robots: bool = True, **kwargs: Any) -> Any:
            return self._request("PUT", url, respect_robots=respect_robots, **kwargs)

        def patch(self, url: str, *, respect_robots: bool = True, **kwargs: Any) -> Any:
            return self._request("PATCH", url, respect_robots=respect_robots, **kwargs)

        def delete(self, url: str, *, respect_robots: bool = True, **kwargs: Any) -> Any:
            return self._request("DELETE", url, respect_robots=respect_robots, **kwargs)

        def request(self, method: str, url: str, *, respect_robots: bool = True, **kwargs: Any) -> Any:
            return self._request(method, url, respect_robots=respect_robots, **kwargs)

        def __getattr__(self, name: str) -> Any:
            # A future requests verb would still slip past the guards here, so
            # refuse rather than forward it silently. Non-request attributes
            # (headers, cookies, mount, close, ...) pass through as before.
            if name in {"options", "connect", "trace"}:
                raise AttributeError(
                    f"{name!r} is not wrapped by RetrySession, so it would bypass the "
                    "SSRF guard, robots check and rate limit. Use .request(method, url) "
                    "or add an explicit wrapper."
                )
            return getattr(self._session, name)

    def make_session(rate_limit_sec: float = DEFAULT_RATE_LIMIT_SEC, *, user_agent: str | None = None,
                     verify: bool = True, ca_bundle: str | None = None, legacy_tls: bool = False) -> RetrySession:
        return RetrySession(rate_limit_sec=rate_limit_sec, user_agent=user_agent,
                            verify=verify, ca_bundle=ca_bundle, legacy_tls=legacy_tls)

else:
    # Stdlib fallback. Same SSRF guard, robots check and rate limit as
    # RetrySession — see StdlibSession's docstring for why that is not
    # optional. Still no retry, no backoff and no cache: those need
    # `commoner-probe[http]`.
    # StdlibResponse/StdlibSession are defined at module level above.
    requests = types.SimpleNamespace(Session=StdlibSession)  # type: ignore[assignment]

    def make_session(rate_limit_sec: float = DEFAULT_RATE_LIMIT_SEC, *, user_agent: str | None = None,  # type: ignore[misc]
                     verify: bool = True, ca_bundle: str | None = None, legacy_tls: bool = False) -> StdlibSession:
        return StdlibSession(user_agent=user_agent, rate_limit_sec=rate_limit_sec,
                             verify=verify, ca_bundle=ca_bundle, legacy_tls=legacy_tls)
