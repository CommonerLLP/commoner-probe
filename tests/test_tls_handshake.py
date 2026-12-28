# SPDX-License-Identifier: MIT
"""Real TLS handshakes on loopback, against a server that omits its intermediate."""

from __future__ import annotations

import datetime
import ssl
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

requests = pytest.importorskip("requests")
pytest.importorskip("cryptography")

from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from cryptography.x509.oid import NameOID  # noqa: E402

from commoner_probe import http_client as hc  # noqa: E402


def _issue(name, issuer=None, *, ca):
    """Return (certificate, key), signed by *issuer* or by itself."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    issuer_cert, issuer_key = issuer or (None, key)
    now = datetime.datetime.now(datetime.timezone.utc)
    signer = issuer_key.public_key()
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer_cert.subject if issuer_cert else subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(signer), critical=False)
    )
    if ca:
        builder = builder.add_extension(
            x509.KeyUsage(False, False, False, False, False, True, True, False, False),
            critical=True)
    else:
        builder = builder.add_extension(
            x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
    return builder.sign(issuer_key, hashes.SHA256()), key


def _write(path, *certs, key=None):
    body = b"".join(c.public_bytes(serialization.Encoding.PEM) for c in certs)
    if key is not None:
        body += key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption())
    path.write_bytes(body)
    return str(path)


class _Ok(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"known client" if self.connection.getpeercert() else b"ok"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class _QuietServer(HTTPServer):
    def handle_error(self, request, client_address):
        pass


@pytest.fixture
def site(tmp_path, monkeypatch):
    """A server that sends its leaf alone. The package bundle holds the intermediate."""
    for name in ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "SSL_CERT_FILE", "SSL_CERT_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "localhost")
    root = _issue("root", ca=True)
    intermediate = _issue("intermediate", root, ca=True)
    leaf, leaf_key = _issue("localhost", intermediate, ca=False)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(_write(tmp_path / "leaf.pem", leaf, key=leaf_key))
    root_path = _write(tmp_path / "root.pem", root[0])
    client, client_key = _issue("client", root, ca=False)
    context.load_verify_locations(cafile=root_path)
    context.verify_mode = ssl.CERT_OPTIONAL
    server = _QuietServer(("127.0.0.1", 0), _Ok)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(
        hc, "_INTERMEDIATES", tmp_path / "intermediates.pem")
    _write(tmp_path / "intermediates.pem", intermediate[0])
    yield {
        "url": f"https://localhost:{server.server_port}/",
        "root": root_path,
        "client": _write(tmp_path / "client.pem", client, key=client_key),
        "unrelated": _write(tmp_path / "unrelated.pem", _issue("unrelated", ca=True)[0]),
    }
    server.shutdown()
    server.server_close()


@pytest.fixture
def session():
    s = requests.Session()
    s.mount("https://", hc._DefaultTlsAdapter())
    yield s
    s.close()


def test_plain_requests_cannot_verify_the_incomplete_chain(site):
    with pytest.raises(requests.exceptions.SSLError):
        requests.get(site["url"], verify=site["root"], timeout=10)


def test_the_bundled_intermediate_completes_the_chain(site, session):
    assert session.get(site["url"], verify=site["root"], timeout=10).text == "ok"


def test_the_default_roots_verify_a_site(site, session, monkeypatch):
    # requests 2.32.2 to 2.32.4 put the default roots in a context of their own
    # and pass no bundle path, so the replacement context must load them.
    monkeypatch.setattr(requests.adapters, "DEFAULT_CA_BUNDLE_PATH", site["root"])
    assert session.get(site["url"], timeout=10).text == "ok"
    assert session.get(site["url"], verify=True, timeout=10).text == "ok"


def test_the_intermediate_alone_is_not_trusted(site, session):
    with pytest.raises(requests.exceptions.SSLError):
        session.get(site["url"], verify=True, timeout=10)


def test_each_bundle_keeps_its_own_roots(site, session):
    # urllib3 loads a bundle INTO the context, so a shared context would keep
    # the first root and accept this server for the second bundle too.
    assert session.get(site["url"], verify=site["root"], timeout=10).text == "ok"
    with pytest.raises(requests.exceptions.SSLError):
        session.get(site["url"], verify=site["unrelated"], timeout=10)
    with pytest.raises(requests.exceptions.SSLError):
        session.get(site["url"], verify=True, timeout=10)


def test_a_client_certificate_is_sent_only_when_the_call_names_it(site, session):
    def get(**kw):
        return session.get(site["url"], verify=site["root"], timeout=10, **kw).text

    assert get(cert=site["client"]) == "known client"
    assert get() == "ok"


def test_an_unverified_call_does_not_loosen_the_next_one(site, session):
    assert session.get(site["url"], verify=False, timeout=10).text == "ok"
    with pytest.raises(requests.exceptions.SSLError):
        session.get(site["url"], verify=site["unrelated"], timeout=10)
