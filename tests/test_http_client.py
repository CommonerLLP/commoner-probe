"""Tests for the robots.txt fetch in http_client.

Focus: the bounded-timeout fix for _get_robot_parser. urllib.robotparser's
RobotFileParser.read() calls urlopen() with no timeout and hangs against a
non-responding host; we fetch robots.txt ourselves with ROBOTS_TIMEOUT_SEC.

All tests monkeypatch urlopen — no network, no real robots.txt fetch.
"""

from __future__ import annotations

import socket
import types
import urllib.error

import pytest

import commoner_probe.http_client as hc


class _FakeResp:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, size: int = -1) -> bytes:
        return self._body


def _clear_cache():
    hc._robot_parsers.clear()


def test_robots_fetch_passes_bounded_timeout_and_parses_rules(monkeypatch):
    _clear_cache()
    captured: dict = {}

    def fake_urlopen(req, timeout=None, context=None):
        captured["timeout"] = timeout
        captured["url"] = req.full_url
        return _FakeResp(b"User-agent: *\nDisallow: /private\n")

    monkeypatch.setattr(hc.urllib.request, "urlopen", fake_urlopen)
    rp = hc._get_robot_parser("https://robots-demo.example/page")

    # The fix: a bounded timeout is actually passed (was unbounded before).
    assert captured["timeout"] == hc.ROBOTS_TIMEOUT_SEC
    assert captured["url"].endswith("/robots.txt")
    # And the rules are honoured.
    assert rp.can_fetch(hc.USER_AGENT, "https://robots-demo.example/public") is True
    assert rp.can_fetch(hc.USER_AGENT, "https://robots-demo.example/private") is False


def test_robots_network_error_fails_open(monkeypatch):
    _clear_cache()

    def boom(req, timeout=None, context=None):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(hc.urllib.request, "urlopen", boom)
    rp = hc._get_robot_parser("https://neterr.example/x")
    assert rp.can_fetch(hc.USER_AGENT, "https://neterr.example/anything") is True


def test_robots_timeout_fails_open(monkeypatch):
    _clear_cache()

    def slow(req, timeout=None, context=None):
        # Simulate the timeout firing rather than hanging the test.
        raise socket.timeout("timed out")

    monkeypatch.setattr(hc.urllib.request, "urlopen", slow)
    rp = hc._get_robot_parser("https://slowhost.example/x")
    assert rp.can_fetch(hc.USER_AGENT, "https://slowhost.example/anything") is True


def test_robots_403_disallows_all(monkeypatch):
    _clear_cache()

    def forbidden(req, timeout=None, context=None):
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", hdrs=None, fp=None)

    monkeypatch.setattr(hc.urllib.request, "urlopen", forbidden)
    rp = hc._get_robot_parser("https://forbid.example/x")
    assert rp.can_fetch(hc.USER_AGENT, "https://forbid.example/anything") is False


def test_robots_404_fails_open(monkeypatch):
    _clear_cache()

    def notfound(req, timeout=None, context=None):
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", hdrs=None, fp=None)

    monkeypatch.setattr(hc.urllib.request, "urlopen", notfound)
    rp = hc._get_robot_parser("https://nofile.example/x")
    assert rp.can_fetch(hc.USER_AGENT, "https://nofile.example/anything") is True


def test_robot_parser_is_cached_per_domain(monkeypatch):
    _clear_cache()
    calls: list[str] = []

    def fake_urlopen(req, timeout=None, context=None):
        calls.append(req.full_url)
        return _FakeResp(b"User-agent: *\nDisallow:\n")

    monkeypatch.setattr(hc.urllib.request, "urlopen", fake_urlopen)
    hc._get_robot_parser("https://cache.example/a")
    hc._get_robot_parser("https://cache.example/b")  # same domain, second path
    assert len(calls) == 1  # robots.txt fetched once per domain


def test_robots_fetch_uses_given_user_agent(monkeypatch):
    """The robots.txt fetch identity must match the identity that will
    actually request pages (2026-07-09, added while wiring the
    ministry-DDG adapter — see test_user_agent_override_avoids_waf_false_positive)."""
    _clear_cache()
    captured: dict = {}

    def fake_urlopen(req, timeout=None, context=None):
        captured["user_agent"] = req.headers.get("User-agent")  # urllib title-cases header keys
        return _FakeResp(b"User-agent: *\nDisallow:\n")

    monkeypatch.setattr(hc.urllib.request, "urlopen", fake_urlopen)
    hc._get_robot_parser("https://ua-demo.example/page", user_agent="my-custom-agent/1.0")
    assert captured["user_agent"] == "my-custom-agent/1.0"


def test_user_agent_override_avoids_waf_false_positive(monkeypatch):
    """Reproduces the mha.gov.in bug: a WAF returns 403 (not 404) for
    commoner-probe's default URL-bearing User-Agent, which the fail-open
    design's 401/403 branch turns into a real 'disallow all' — even though
    the site has no robots.txt. A scheme-free override User-Agent clears the
    WAF and gets the true 404 fail-open response. Verified live against
    mha.gov.in 2026-07-09; this test pins the behaviour without network."""
    _clear_cache()

    def waf_sensitive_urlopen(req, timeout=None, context=None):
        ua = req.headers.get("User-agent")
        if ua == hc.USER_AGENT:  # default UA — WAF blocks it
            raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", hdrs=None, fp=None)
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", hdrs=None, fp=None)  # no robots.txt

    monkeypatch.setattr(hc.urllib.request, "urlopen", waf_sensitive_urlopen)

    rp_default = hc._get_robot_parser("https://waf.example/page")
    assert rp_default.can_fetch(hc.USER_AGENT, "https://waf.example/page") is False

    _clear_cache()
    rp_override = hc._get_robot_parser("https://waf.example/page", user_agent="scheme-free-agent/1.0")
    assert rp_override.can_fetch("scheme-free-agent/1.0", "https://waf.example/page") is True


def test_make_session_applies_user_agent_override():
    session = hc.make_session(user_agent="override-agent/2.0")
    assert session.headers["User-Agent"] == "override-agent/2.0"


def test_make_session_default_user_agent_unchanged():
    session = hc.make_session()
    assert session.headers["User-Agent"] == hc.USER_AGENT


def test_robot_parser_is_cached_per_domain_and_user_agent(monkeypatch):
    """Regression for the Codex PR#41 finding: the cache was keyed by domain
    only, so the first UA's robots result stuck for every later session with
    a different UA against the same host — e.g. a WAF 403 for the default UA
    (read as disallow-all) would also block a scheme-free UA that the WAF
    would have let through."""
    _clear_cache()
    calls: list[str] = []

    def waf_sensitive_urlopen(req, timeout=None, context=None):
        ua = req.headers.get("User-agent")
        calls.append(ua)
        if ua == hc.USER_AGENT:
            raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", hdrs=None, fp=None)
        return _FakeResp(b"User-agent: *\nDisallow:\n")

    monkeypatch.setattr(hc.urllib.request, "urlopen", waf_sensitive_urlopen)

    rp_default = hc._get_robot_parser("https://multi-ua.example/page")
    assert rp_default.can_fetch(hc.USER_AGENT, "https://multi-ua.example/page") is False

    # Pre-fix this returned the cached disallow-all parser for the domain.
    rp_override = hc._get_robot_parser("https://multi-ua.example/page", user_agent="scheme-free/1.0")
    assert rp_override.can_fetch("scheme-free/1.0", "https://multi-ua.example/page") is True
    assert len(calls) == 2  # robots.txt fetched per (domain, UA), not once per domain

    # The first UA's cached parser is untouched by the second's.
    rp_default_again = hc._get_robot_parser("https://multi-ua.example/page")
    assert rp_default_again.can_fetch(hc.USER_AGENT, "https://multi-ua.example/page") is False
    assert len(calls) == 2


def test_stdlib_response_exposes_requests_compatible_content():
    """Regression for the Codex PR#41 finding: ddg/doe/dspace/debates read
    ``r.content`` for PDF bytes, but StdlibResponse exposed only .text and
    .iter_content — the zero-dependency fallback crashed with AttributeError
    on every document download."""
    body = b"%PDF-1.7 binary \x00\x01\x02 bytes"
    resp = hc.StdlibResponse("https://x.example/f.pdf", 200, body)
    assert resp.content == body
    assert b"".join(resp.iter_content()) == body
    resp.raise_for_status()  # 200 — must not raise


def test_stdlib_response_raise_for_status_on_error():
    import pytest

    resp = hc.StdlibResponse("https://x.example/missing", 404, b"nope")
    with pytest.raises(RuntimeError):
        resp.raise_for_status()


def test_post_is_guarded_like_get():
    """POST used to fall through __getattr__ to the bare requests.Session.

    That path skips the SSRF guard, the per-domain rate limit and the 5xx
    backoff — every discipline this wrapper exists to apply. api.indiankanoon.org
    is POST-only, so the gap became reachable.
    """
    session = hc.make_session()
    if not hasattr(session, "_session"):
        pytest.skip("stdlib fallback session has no SSRF guard by contract")
    with pytest.raises(ValueError, match="SSRF"):
        session.post("http://169.254.169.254/latest/meta-data/")


# ---------------------------------------------------------------------------
# The zero-dependency fallback is the DEFAULT install, not an edge case.
#
# `dependencies = []` means a plain `pip install commoner-probe` has no
# requests, so `make_session()` returns StdlibSession and every probe in the
# package runs through it. It applied none of the guards the module docstring
# promises: no SSRF check, no robots check, no rate limit. `file:///etc/passwd`
# was honoured by urllib's file handler and 169.254.169.254 was reachable.
#
# None of this needed a dependency. url_safety is stdlib-only, and
# _get_robot_parser / _rate_limit / _retry_delay are defined ABOVE the
# `import requests` in this module precisely so both sessions can use them.
#
# These four cases use a literal IP or a non-http scheme, so none of them
# performs DNS and the suite stays offline.
# ---------------------------------------------------------------------------


def test_stdlib_session_refuses_a_non_http_scheme():
    """urllib.request honours file:// — the guard is what stops it."""
    with pytest.raises(ValueError, match="SSRF guard"):
        hc.StdlibSession().get("file:///etc/passwd")


def test_stdlib_session_refuses_cloud_metadata():
    with pytest.raises(ValueError, match="SSRF guard"):
        hc.StdlibSession().get("http://169.254.169.254/latest/meta-data/")


def test_stdlib_session_refuses_loopback():
    with pytest.raises(ValueError, match="SSRF guard"):
        hc.StdlibSession().post("http://127.0.0.1:8080/admin")


def test_stdlib_session_honours_robots_disallow(monkeypatch):
    monkeypatch.setattr(hc, "is_safe_url", lambda url: True)

    class _Disallowing:
        def can_fetch(self, ua, url):
            return False

    monkeypatch.setattr(hc, "_get_robot_parser", lambda url, user_agent: _Disallowing())
    with pytest.raises(PermissionError, match="robots.txt"):
        hc.StdlibSession().get("https://example.gov.in/secret")


def test_stdlib_session_rate_limits_per_domain(monkeypatch):
    """The politeness interval must apply on the default install too."""
    monkeypatch.setattr(hc, "is_safe_url", lambda url: True)
    monkeypatch.setattr(hc, "_get_robot_parser", lambda url, user_agent: _AllowAll())
    waits = []
    monkeypatch.setattr(hc, "_rate_limit", lambda domain, interval: waits.append((domain, interval)))
    _patch_transport(monkeypatch, _ok_urlopen)
    hc.StdlibSession(rate_limit_sec=2.5).get("https://example.gov.in/a")
    assert waits == [("example.gov.in", 2.5)]


def test_stdlib_session_can_opt_out_of_robots_like_retry_session(monkeypatch):
    """`respect_robots=False` exists for portals that blanket-disallow crawlers.

    The two sessions must agree on the opt-out, or a caller that works with
    requests installed breaks without it.
    """
    monkeypatch.setattr(hc, "is_safe_url", lambda url: True)

    def _explode(url, user_agent):
        raise AssertionError("robots must not be consulted when opted out")

    monkeypatch.setattr(hc, "_get_robot_parser", _explode)
    monkeypatch.setattr(hc, "_rate_limit", lambda domain, interval: None)
    _patch_transport(monkeypatch, _ok_urlopen)
    assert hc.StdlibSession().get("https://example.gov.in/a", respect_robots=False).status_code == 200


def _patch_transport(monkeypatch, fake):
    """Patch the opener, not `urlopen`.

    StdlibSession builds an opener so it can re-check redirect targets against
    the SSRF guard; `urlopen` is no longer on the path.
    """
    monkeypatch.setattr(
        hc.urllib.request.OpenerDirector, "open",
        lambda self, req, timeout=None: fake(req, timeout=timeout),
    )


class _AllowAll:
    def can_fetch(self, ua, url):
        return True


def _ok_urlopen(req, timeout=None, context=None):
    class _Resp:
        status = 200

        def read(self, size=-1):
            return b"{}"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    return _Resp()


def test_stdlib_session_supports_post(monkeypatch):
    """The zero-dependency fallback must not AttributeError on POST."""
    monkeypatch.setattr(hc, "is_safe_url", lambda url: True)
    monkeypatch.setattr(hc, "_get_robot_parser", lambda url, user_agent: _AllowAll())
    monkeypatch.setattr(hc, "_rate_limit", lambda domain, interval: None)
    session = hc.StdlibSession()
    assert callable(getattr(session, "post", None))
    captured = {}

    class FakeResp:
        status = 200

        def read(self, size=-1):
            return b"{}"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(req, timeout=None, context=None):
        captured["method"] = req.get_method()
        captured["url"] = req.full_url
        captured["auth"] = req.get_header("Authorization")
        return FakeResp()

    _patch_transport(monkeypatch, fake_urlopen)
    r = session.post("https://api.example.org/search/", headers={"Authorization": "Token x"})
    assert captured["method"] == "POST"
    assert captured["auth"] == "Token x"
    assert r.status_code == 200


# ---------------------------------------------------------------------------
# Retry policy: 429, Retry-After, and backoff jitter.
#
# The loop backed off on 5xx and network errors only, so a 429 returned to the
# caller like a success and the next request went out on the ordinary schedule.
# 429 is the portal asking for a slower rate; ignoring it is how a polite
# crawler becomes a blocked one.
# ---------------------------------------------------------------------------

# Base the marker on RetrySession itself, NOT on `hc.requests is None`: the
# stdlib-fallback branch rebinds `requests` to a types.SimpleNamespace, so that
# condition is False in exactly the environment where RetrySession was never
# defined (Codex, PR #97).
requires_requests = pytest.mark.skipif(
    not hasattr(hc, "RetrySession"),
    reason="RetrySession only exists when requests is installed",
)


class _StubHttpResp:
    def __init__(self, status_code: int, headers: dict) -> None:
        self.status_code = status_code
        self.headers = headers


class _StubTransport:
    """Returns a scripted sequence of responses and counts the calls."""

    def __init__(self, statuses, headers=None) -> None:
        self._statuses = list(statuses)
        self._headers = list(headers or [{}] * len(statuses))
        self.calls = 0
        self.headers: dict = {}

    def request(self, method, url, **kwargs):
        i = self.calls
        self.calls += 1
        return _StubHttpResp(self._statuses[i], self._headers[i])


def _scripted_session(monkeypatch, statuses, headers=None):
    """A RetrySession with a scripted transport and recorded sleeps.

    The SSRF guard resolves hostnames for real, so it is stubbed here — these
    tests are about the retry loop, and the guard has its own tests above.
    """
    slept: list[float] = []
    monkeypatch.setattr(hc.time, "sleep", lambda s: slept.append(s))
    monkeypatch.setattr(hc, "is_safe_url", lambda url: True)
    session = hc.RetrySession(rate_limit_sec=0)
    session._session = _StubTransport(statuses, headers)
    return session, slept


@requires_requests
def test_429_is_retried_not_returned_as_success(monkeypatch):
    session, slept = _scripted_session(monkeypatch, [429, 200])
    resp = session.get("https://api.example.org/x", respect_robots=False)
    assert resp.status_code == 200
    assert session._session.calls == 2
    assert slept, "a 429 must back off before retrying"


@requires_requests
def test_retry_after_seconds_is_honoured(monkeypatch):
    session, slept = _scripted_session(
        monkeypatch, [429, 200], headers=[{"Retry-After": "7"}, {}]
    )
    session.get("https://api.example.org/x", respect_robots=False)
    assert slept[0] == 7.0


@requires_requests
def test_retry_after_beyond_the_cap_raises_instead_of_blocking(monkeypatch):
    """A portal asking for ten minutes is telling us to stop, not to sleep
    through it holding the process."""
    session, slept = _scripted_session(
        monkeypatch, [429], headers=[{"Retry-After": "600"}]
    )
    with pytest.raises(RuntimeError, match="Retry-After"):
        session.get("https://api.example.org/x", respect_robots=False)
    assert not slept


@requires_requests
def test_retry_after_http_date_form_falls_back_to_backoff(monkeypatch):
    """Retry-After may be an HTTP-date. Unparseable as seconds must degrade to
    the ordinary backoff, not crash the request."""
    session, slept = _scripted_session(
        monkeypatch,
        [429, 200],
        headers=[{"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}, {}],
    )
    resp = session.get("https://api.example.org/x", respect_robots=False)
    assert resp.status_code == 200
    assert slept and 0.5 <= slept[0] <= 1.0


def test_backoff_is_jittered():
    """Deterministic 2**attempt makes every client retry in lockstep."""
    delays = {hc._retry_delay(2, None) for _ in range(50)}
    assert len(delays) > 1, "backoff must be jittered"
    assert all(2.0 <= d <= 4.0 for d in delays), delays


@requires_requests
def test_non_429_client_errors_are_not_retried(monkeypatch):
    """Regression guard: a 404 must still come straight back to the caller."""
    session, _ = _scripted_session(monkeypatch, [404, 200])
    resp = session.get("https://api.example.org/x", respect_robots=False)
    assert resp.status_code == 404
    assert session._session.calls == 1


@requires_requests
def test_persistent_429_raises_after_max_retries(monkeypatch):
    session, _ = _scripted_session(monkeypatch, [429] * hc.MAX_RETRIES)
    with pytest.raises(RuntimeError, match="429"):
        session.get("https://api.example.org/x", respect_robots=False)


@requires_requests
def test_no_sleep_after_the_final_attempt(monkeypatch):
    """A persistent 429 with Retry-After: 30 made the caller wait an extra 30s
    after the retry budget was already spent, with no request left to make
    (Codex, PR #97)."""
    session, slept = _scripted_session(
        monkeypatch,
        [429] * hc.MAX_RETRIES,
        headers=[{"Retry-After": "5"}] * hc.MAX_RETRIES,
    )
    with pytest.raises(RuntimeError):
        session.get("https://api.example.org/x", respect_robots=False)
    assert len(slept) == hc.MAX_RETRIES - 1, "the last attempt must not sleep"


@requires_requests
def test_no_sleep_after_the_final_network_error(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr(hc.time, "sleep", lambda s: slept.append(s))
    monkeypatch.setattr(hc, "is_safe_url", lambda url: True)
    session = hc.RetrySession(rate_limit_sec=0)

    class _AlwaysFails:
        headers: dict = {}

        def request(self, *a, **k):
            raise hc.requests.RequestException("boom")

    session._session = _AlwaysFails()
    with pytest.raises(hc.requests.RequestException):
        session.get("https://api.example.org/x", respect_robots=False)
    assert len(slept) == hc.MAX_RETRIES - 1


@requires_requests
def test_5xx_backoff_still_works(monkeypatch):
    """The behaviour that already existed must survive the change."""
    session, slept = _scripted_session(monkeypatch, [503, 200])
    resp = session.get("https://api.example.org/x", respect_robots=False)
    assert resp.status_code == 200
    assert session._session.calls == 2
    assert slept


# ---------------------------------------------------------------------------
# Verb coverage: anything that makes a request must go through the guards.
#
# Only get and post were wrapped. `session.head(url)` — the natural way to
# check a document's size or type before downloading — fell through
# __getattr__ to the bare requests.Session, skipping the SSRF guard, the
# robots check, the rate limit and the backoff.
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not hasattr(hc, "RetrySession"), reason="requests not installed")
@pytest.mark.parametrize("verb", ["get", "post", "head", "put", "patch", "delete"])
def test_every_request_verb_is_guarded(verb, monkeypatch):
    session = hc.make_session()
    monkeypatch.setattr(hc, "is_safe_url", lambda url: False)
    with pytest.raises(ValueError, match="SSRF guard"):
        getattr(session, verb)("http://169.254.169.254/latest/meta-data/")


@pytest.mark.skipif(not hasattr(hc, "RetrySession"), reason="requests not installed")
def test_generic_request_is_guarded(monkeypatch):
    session = hc.make_session()
    monkeypatch.setattr(hc, "is_safe_url", lambda url: False)
    with pytest.raises(ValueError, match="SSRF guard"):
        session.request("GET", "http://127.0.0.1/")


@pytest.mark.skipif(not hasattr(hc, "RetrySession"), reason="requests not installed")
def test_head_does_not_start_following_redirects(monkeypatch):
    """`requests.Session.head` defaults to allow_redirects=False; routing it
    through `request()` flipped that, so a HEAD size check began fetching the
    redirect target instead of reporting the 302."""
    session = hc.make_session()
    monkeypatch.setattr(hc, "is_safe_url", lambda url: True)
    monkeypatch.setattr(hc, "_get_robot_parser", lambda url, user_agent: _AllowAll())
    monkeypatch.setattr(hc, "_rate_limit", lambda domain, interval: None)
    seen = {}

    def _capture(self, method, url, **kwargs):
        seen.update(method=method, **kwargs)

        class _R:
            status_code = 302
        return _R()

    monkeypatch.setattr(hc.requests.Session, "request", _capture)
    session.head("https://example.gov.in/big.pdf")
    assert seen["allow_redirects"] is False
    session.head("https://example.gov.in/big.pdf", allow_redirects=True)
    assert seen["allow_redirects"] is True
    session.get("https://example.gov.in/page")
    assert "allow_redirects" not in seen or seen["allow_redirects"] is True


def test_stdlib_session_checks_robots_under_the_ua_it_will_send(monkeypatch):
    """A per-request User-Agent override made the probe ask permission as one
    identity and fetch as another."""
    monkeypatch.setattr(hc, "is_safe_url", lambda url: True)
    monkeypatch.setattr(hc, "_rate_limit", lambda domain, interval: None)
    _patch_transport(monkeypatch, _ok_urlopen)
    asked = []

    class _Recording:
        def can_fetch(self, ua, url):
            asked.append(ua)
            return True

    monkeypatch.setattr(hc, "_get_robot_parser", lambda url, user_agent: _Recording())
    hc.StdlibSession().get("https://example.gov.in/a", headers={"User-Agent": "other-ua/1.0"})
    assert asked == ["other-ua/1.0"]


def test_stdlib_session_rechecks_the_redirect_target(monkeypatch):
    """urllib follows redirects itself, so the SSRF guard saw only the first
    URL. A public URL redirecting to link-local reached the metadata service."""
    monkeypatch.setattr(hc, "is_safe_url", lambda url: "169.254." not in url)
    session = hc.StdlibSession()
    handler = session._redirect_handler()
    req = hc.urllib.request.Request("https://example.gov.in/a")
    with pytest.raises(ValueError, match="SSRF guard"):
        handler.redirect_request(req, None, 302, "Found", {}, "http://169.254.169.254/latest/meta-data/")
    assert handler.redirect_request(req, None, 302, "Found", {}, "https://example.gov.in/b") is not None


@pytest.mark.skipif(not hasattr(hc, "RetrySession"), reason="requests not installed")
def test_an_unwrapped_verb_is_refused_rather_than_forwarded():
    """The next requests verb must not silently inherit the old behaviour."""
    session = hc.make_session()
    with pytest.raises(AttributeError, match="bypass"):
        session.options


# ---------------------------------------------------------------------------
# Response-size cap. `b"".join(resp.iter_content(...))` passes stream=True and
# then buffers the whole body anyway, so a mis-served 20 GB file is a 20 GB
# allocation. The zip reader already learned this: a declared size is a number
# the server supplies about itself. Count the bytes that actually arrive.
# ---------------------------------------------------------------------------


class _Streaming:
    def __init__(self, chunks):
        self._chunks = chunks
        self.consumed = 0

    def raise_for_status(self):
        return None

    def iter_content(self, chunk_size=16384):
        for chunk in self._chunks:
            self.consumed += len(chunk)
            yield chunk


def test_read_capped_returns_a_body_under_the_ceiling():
    resp = _Streaming([b"abc", b"def"])
    assert hc.read_capped_response(resp, max_bytes=100) == b"abcdef"


def test_read_capped_stops_at_the_ceiling_rather_than_truncating():
    """Truncating would hand the caller a short file that looks complete —
    the same silent success the atomic-write fix exists to prevent."""
    resp = _Streaming([b"x" * 1000] * 50)
    with pytest.raises(hc.ResponseTooLarge, match="exceeds"):
        hc.read_capped_response(resp, max_bytes=2048)
    assert resp.consumed <= 2048 + 1000, "the whole body was read before refusing"


def test_iter_capped_refuses_mid_stream_without_buffering():
    resp = _Streaming([b"y" * 500] * 20)
    written = 0
    with pytest.raises(hc.ResponseTooLarge):
        for chunk in hc.iter_capped(resp, max_bytes=1200):
            written += len(chunk)
    assert written <= 1200


def test_get_capped_streams_and_returns_bytes():
    class _S:
        def __init__(self):
            self.kwargs = None

        def get(self, url, **kwargs):
            self.kwargs = kwargs
            return _Streaming([b"ab", b"cd"])

    session = _S()
    assert hc.get_capped(session, "https://example.gov.in/f.pdf", timeout=5) == b"abcd"
    assert session.kwargs["stream"] is True
    assert session.kwargs["timeout"] == 5


def test_stdlib_session_body_read_is_bounded(monkeypatch):
    """The zero-dep path buffers in urlopen, so the ceiling has to apply to
    the read itself — `stream=True` means nothing there."""
    monkeypatch.setattr(hc, "is_safe_url", lambda url: True)
    monkeypatch.setattr(hc, "_get_robot_parser", lambda url, user_agent: _AllowAll())
    monkeypatch.setattr(hc, "_rate_limit", lambda domain, interval: None)

    class _Huge:
        status = 200

        def read(self, size=-1):
            return b"x" * (size if size and size > 0 else 10)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    _patch_transport(monkeypatch, lambda req, timeout=None: _Huge())
    monkeypatch.setattr(hc, "MAX_RESPONSE_BYTES", 1024)
    with pytest.raises(hc.ResponseTooLarge):
        hc.StdlibSession().get("https://example.gov.in/huge")


def _waf_session(monkeypatch):
    """A RetrySession whose robots.txt answers 403 to the default User-Agent
    and 404 (no robots.txt, fail open) to any other, like indiabudget.gov.in."""
    monkeypatch.setattr(hc, "is_safe_url", lambda url: True)

    def waf_urlopen(req, timeout=None, context=None):
        status = 403 if req.headers.get("User-agent") == hc.USER_AGENT else 404
        raise urllib.error.HTTPError(req.full_url, status, "x", hdrs=None, fp=None)

    monkeypatch.setattr(hc.urllib.request, "urlopen", waf_urlopen)
    session = hc.RetrySession(rate_limit_sec=0)
    session._session = _StubTransport([200])
    session._session.headers = hc.requests.structures.CaseInsensitiveDict(
        {"User-Agent": hc.USER_AGENT}
    )
    return session


@requires_requests
@pytest.mark.parametrize("header_key", ["User-Agent", "user-agent"])
def test_retry_session_robots_check_uses_the_request_user_agent(monkeypatch, header_key):
    """The requests-backed session checked robots.txt as the session default
    and ignored a per-request User-Agent, so a WAF that 403s the default
    (budget-union) turned into "disallow all" for a request that sends its own
    identity. A lowercase key must count too."""
    _clear_cache()
    session = _waf_session(monkeypatch)
    resp = session.get(
        "https://waf.example/doc.xlsx", headers={header_key: "scheme-free-agent/1.0"}
    )
    assert resp.status_code == 200


@requires_requests
def test_retry_session_robots_check_still_blocks_the_default_user_agent(monkeypatch):
    _clear_cache()
    session = _waf_session(monkeypatch)
    with pytest.raises(PermissionError, match="robots.txt"):
        session.get("https://waf.example/doc.xlsx")


class _ResetOnce:
    """First body read dies with a connection reset; later reads succeed."""

    def __init__(self):
        self.gets = 0

    def get(self, url, **kwargs):
        self.gets += 1
        resp = _Streaming([b"ab", b"cd"])
        if self.gets == 1:
            def broken(chunk_size=16384):
                yield b"a"
                raise ConnectionResetError("reset by peer")
            resp.iter_content = broken
        return resp


def test_get_capped_retries_a_connection_reset_mid_body(monkeypatch):
    slept = []
    monkeypatch.setattr(hc.time, "sleep", lambda s: slept.append(s))
    session = _ResetOnce()
    assert hc.get_capped(session, "https://example.gov.in/f.zip") == b"abcd"
    assert session.gets == 2
    assert len(slept) == 1


def test_get_capped_gives_up_after_max_retries_on_resets(monkeypatch):
    monkeypatch.setattr(hc.time, "sleep", lambda s: None)

    class _AlwaysReset:
        gets = 0

        def get(self, url, **kwargs):
            self.gets += 1
            resp = _Streaming([])

            def broken(chunk_size=16384):
                raise ConnectionResetError("reset by peer")
                yield b""
            resp.iter_content = broken
            return resp

    session = _AlwaysReset()
    with pytest.raises(ConnectionResetError):
        hc.get_capped(session, "https://example.gov.in/f.zip")
    assert session.gets == hc.MAX_RETRIES


class _Resp:
    def __init__(self, chunks, headers=None, status=200):
        self._chunks, self.headers, self.status_code = chunks, headers or {}, status

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size=16384):
        yield from self._chunks


class _OneResp:
    def __init__(self, resp):
        self.resp, self.gets = resp, 0

    def get(self, url, **kwargs):
        self.gets += 1
        return self.resp


def test_get_capped_response_returns_response_and_body():
    resp = _Resp([b"ab", b"cd"], {"Content-Type": "text/html"})
    got, body = hc.get_capped_response(_OneResp(resp), "https://example.gov.in/p")
    assert got is resp and body == b"abcd"


def test_get_capped_response_retries_a_reset_mid_body(monkeypatch):
    monkeypatch.setattr(hc.time, "sleep", lambda s: None)
    session = _ResetOnce()
    _, body = hc.get_capped_response(session, "https://example.gov.in/f.zip")
    assert body == b"abcd" and session.gets == 2


def test_get_capped_response_refuses_a_waf_header():
    resp = _Resp([b"{}"], {"x-amzn-waf-action": "challenge"})
    with pytest.raises(hc.ChallengeDetected):
        hc.get_capped_response(_OneResp(resp), "https://example.gov.in/p", refuse_challenges=True)


def test_get_capped_response_refuses_an_empty_body_only_when_asked():
    session = _OneResp(_Resp([]))
    with pytest.raises(hc.ChallengeDetected):
        hc.get_capped_response(session, "https://example.gov.in/p", refuse_challenges=True)
    _, body = hc.get_capped_response(session, "https://example.gov.in/p")
    assert body == b""


def test_get_capped_works_when_requests_is_the_stdlib_stub(monkeypatch):
    # The stdlib-fallback branch rebinds `requests` to a SimpleNamespace with
    # only `Session`, so `requests is not None` is true yet `requests.exceptions`
    # does not exist. A default install (no `[http]` extra) hit AttributeError
    # on every get_capped call (same trap as the marker above, Codex, PR #97).
    monkeypatch.setattr(hc, "requests", types.SimpleNamespace(Session=hc.StdlibSession))
    resp = _Resp([b"ab", b"cd"], {"Content-Type": "text/html"})
    assert hc.get_capped(_OneResp(resp), "https://example.gov.in/p") == b"abcd"
    got, body = hc.get_capped_response(_OneResp(resp), "https://example.gov.in/p")
    assert got is resp and body == b"abcd"


# ---------------------------------------------------------------------------
# A dict form body and a named TLS-verification switch.
#
# The Bihar ICDS cascade posts a dict. StdlibSession encoded only `str`, so a
# default install died inside http.client with "can't concat str to bytes",
# which reads as a transport fault, not a missing encode. Separately, a portal
# whose certificate lapsed could only be reached by monkeypatching requests,
# a bypass that left no trace in any log or manifest.
# ---------------------------------------------------------------------------


def _capture_post(monkeypatch):
    monkeypatch.setattr(hc, "is_safe_url", lambda url: True)
    monkeypatch.setattr(hc, "_get_robot_parser", lambda url, user_agent: _AllowAll())
    monkeypatch.setattr(hc, "_rate_limit", lambda domain, interval: None)
    captured = {}

    def fake(req, timeout=None, context=None):
        captured["data"] = req.data
        captured["ctype"] = req.get_header("Content-type")
        return _ok_urlopen(req, timeout=timeout)

    _patch_transport(monkeypatch, fake)
    return captured


def test_stdlib_session_encodes_a_dict_form_body(monkeypatch):
    captured = _capture_post(monkeypatch)
    hc.StdlibSession().post("https://example.gov.in/form",
                            data={"a": "1", "ctl00$x": "y z"})
    assert captured["data"] == b"a=1&ctl00%24x=y+z"
    assert captured["ctype"] == "application/x-www-form-urlencoded"


def test_stdlib_session_keeps_a_callers_content_type_for_a_dict_body(monkeypatch):
    captured = _capture_post(monkeypatch)
    hc.StdlibSession().post("https://example.gov.in/form", data={"a": "1"},
                            headers={"content-type": "application/x-custom"})
    assert captured["data"] == b"a=1"
    assert captured["ctype"] == "application/x-custom"


def test_stdlib_session_verifies_certificates_by_default():
    import ssl
    ctx = hc.StdlibSession()._ssl_context
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True


def test_stdlib_session_verify_false_warns_and_disables_checks():
    import ssl
    with pytest.warns(hc.TLSVerificationDisabled):
        s = hc.StdlibSession(verify=False)
    assert s._ssl_context.verify_mode == ssl.CERT_NONE
    assert s._ssl_context.check_hostname is False


def test_stdlib_session_passes_its_tls_context_to_the_opener(monkeypatch):
    built = {}
    real = hc.urllib.request.build_opener

    def spy(*handlers):
        built["handlers"] = handlers
        return real(*handlers)

    monkeypatch.setattr(hc.urllib.request, "build_opener", spy)
    _capture_post(monkeypatch)
    with pytest.warns(hc.TLSVerificationDisabled):
        s = hc.StdlibSession(verify=False)
    s.get("https://example.gov.in/a")
    https = [h for h in built["handlers"] if isinstance(h, hc.urllib.request.HTTPSHandler)]
    assert https and https[0]._context is s._ssl_context


def test_stdlib_session_ca_bundle_builds_a_verifying_context(monkeypatch):
    import ssl
    loaded = {}
    monkeypatch.setattr(ssl.SSLContext, "load_verify_locations",
                        lambda self, cafile=None, **kw: loaded.setdefault("cafile", cafile))
    s = hc.StdlibSession(ca_bundle="/etc/ssl/custom.pem")
    assert loaded["cafile"] == "/etc/ssl/custom.pem"
    assert s._ssl_context.verify_mode == ssl.CERT_REQUIRED


@pytest.mark.skipif(not hasattr(hc, "RetrySession"), reason="requests not installed")
def test_retry_session_verify_false_warns_and_reaches_requests():
    with pytest.warns(hc.TLSVerificationDisabled):
        s = hc.RetrySession(verify=False)
    assert s._session.verify is False


@pytest.mark.skipif(not hasattr(hc, "RetrySession"), reason="requests not installed")
def test_retry_session_ca_bundle_reaches_requests():
    s = hc.RetrySession(ca_bundle="/etc/ssl/custom.pem")
    assert s._session.verify == "/etc/ssl/custom.pem"


@pytest.mark.skipif(not hasattr(hc, "RetrySession"), reason="requests not installed")
@pytest.mark.parametrize("kwargs,expected", [
    ({"verify": False}, False),
    ({"ca_bundle": "/etc/ssl/custom.pem"}, "/etc/ssl/custom.pem"),
])
def test_retry_session_tls_choice_beats_environment_ca_bundle(monkeypatch, kwargs, expected):
    import warnings

    import requests

    sent = {}

    def fake_send(self, request, **send_kwargs):
        sent["verify"] = send_kwargs.get("verify")
        response = requests.Response()
        response.status_code = 200
        response.request = request
        return response

    monkeypatch.setenv("REQUESTS_CA_BUNDLE", "/etc/ssl/env.pem")
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", fake_send)
    monkeypatch.setattr(hc, "is_safe_url", lambda url: True)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", hc.TLSVerificationDisabled)
        session = hc.RetrySession(rate_limit_sec=0, **kwargs)
    session.get("https://api.example.org/x", respect_robots=False)
    assert sent["verify"] == expected


def test_make_session_passes_the_tls_switch_through():
    with pytest.warns(hc.TLSVerificationDisabled):
        s = hc.make_session(verify=False)
    inner = getattr(s, "_session", None)
    if inner is not None:
        assert inner.verify is False
    else:
        assert s._ssl_context is not None
