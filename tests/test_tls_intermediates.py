# SPDX-License-Identifier: MIT
"""The bundled intermediates complete a chain and never replace a trusted root."""

from __future__ import annotations

import ssl
import time

import pytest

from commoner_probe import http_client as hc
from commoner_probe.dmft.mines import MinesDmftProbe


def _bundled() -> list[dict]:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cafile=str(hc._INTERMEDIATES))
    return ctx.get_ca_certs()


def test_every_bundled_certificate_is_an_intermediate_and_not_a_root():
    certs = _bundled()
    assert certs
    for cert in certs:
        assert cert["subject"] != cert["issuer"], cert["subject"]


def test_no_bundled_certificate_has_expired():
    for cert in _bundled():
        assert ssl.cert_time_to_seconds(cert["notAfter"]) > time.time(), cert["subject"]


def test_the_default_context_verifies_and_does_not_trust_a_partial_chain():
    # With VERIFY_X509_PARTIAL_CHAIN, OpenSSL accepts an intermediate as an anchor.
    ctx = hc.verifying_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True
    assert not ctx.verify_flags & ssl.VERIFY_X509_PARTIAL_CHAIN


def test_certifi_roots_are_added_unless_the_user_chose_their_own(monkeypatch):
    certifi = pytest.importorskip("certifi")
    loaded = []
    monkeypatch.setattr(hc, "_add_intermediates", lambda ctx: ctx)
    monkeypatch.setattr(ssl.SSLContext, "load_verify_locations",
                        lambda self, cafile=None, **kw: loaded.append(cafile))
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    hc.verifying_context()
    assert certifi.where() in loaded
    loaded.clear()
    monkeypatch.setenv("SSL_CERT_FILE", "/etc/ssl/custom.pem")
    hc.verifying_context()
    assert certifi.where() not in loaded


def test_the_robots_check_uses_the_same_context(monkeypatch):
    seen = {}

    class _Body:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b"User-agent: *\nDisallow: /"

    def fake_urlopen(req, timeout=None, context=None):
        seen["context"] = context
        return _Body()

    monkeypatch.setattr(hc, "_robot_parsers", {})
    monkeypatch.setattr(hc.urllib.request, "urlopen", fake_urlopen)
    rules = hc._get_robot_parser("https://example.gov.in/a")
    assert not rules.can_fetch(hc.USER_AGENT, "https://example.gov.in/a")
    subjects = [c["subject"] for c in seen["context"].get_ca_certs()]
    assert all(c["subject"] in subjects for c in _bundled())


def test_the_mines_adapter_verifies_certificates(tmp_path):
    opener = MinesDmftProbe(tmp_path)._build_opener()
    https = [h for h in opener.handlers if isinstance(h, hc.urllib.request.HTTPSHandler)]
    assert https[0]._context.verify_mode == ssl.CERT_REQUIRED
    assert https[0]._context.check_hostname is True


@pytest.mark.skipif(not hasattr(hc, "RetrySession"), reason="needs requests")
@pytest.mark.parametrize("verify, uses_bundle", [
    (True, True),
    (False, False),
    ("/etc/ssl/custom.pem", True),
])
def test_only_an_unverified_call_skips_the_intermediates(monkeypatch, verify, uses_bundle):
    from requests.adapters import HTTPAdapter

    used = []
    monkeypatch.setattr(HTTPAdapter, "send", lambda self, request, **kw: used.append(self))
    adapter = hc.make_session()._session.get_adapter("https://example.gov.in/")
    adapter.send(object(), verify=verify)
    assert (used == [adapter]) is uses_bundle
