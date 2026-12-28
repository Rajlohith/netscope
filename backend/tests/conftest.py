import io
import re
from urllib.parse import parse_qs, urlparse

import pytest

from app import create_app
from app.config import TestingConfig
from app.extensions import db
from app.services.email_service import InMemoryEmailBackend
from app.services.rate_limiter import rate_limiter


def extract_verification_token(email_body: str) -> str:
    """Extract the raw token query parameter from a verification email body."""
    match = re.search(r"https?://\S+/verify-email\?token=[^\s\"'<>]+", email_body)
    assert match, f"No verification link found in email body:\n{email_body}"
    parsed = urlparse(match.group(0))
    return parse_qs(parsed.query)["token"][0]


@pytest.fixture
def app(tmp_path):
    class Cfg(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'test.db'}"
        UPLOAD_FOLDER = str(tmp_path / "uploads")

    rate_limiter.reset()
    app = create_app(Cfg)
    app.extensions["email_backend"] = InMemoryEmailBackend()

    @app.before_request
    def _isolate_login_cache():
        # The fixture keeps one app context open so tests can use db.session, and
        # Flask reuses it for every test-client request. That would share g (where
        # Flask-Login caches the current user) between clients; production requests
        # each get a fresh context, so reset it per request here.
        from flask import g

        g.pop("_login_user", None)

    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()
        db.drop_all()
    rate_limiter.reset()


@pytest.fixture
def email_backend(app) -> InMemoryEmailBackend:
    return app.extensions["email_backend"]


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def make_client(app):
    """Independent clients, each with its own cookie jar (i.e. its own user)."""
    return app.test_client


def register(
    client,
    email="alice@example.com",
    password="Tr0ub4dor&Horse!",
    *,
    verify_and_login=True,
    accept_email_typo=False,
):
    response = client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": password,
            "accept_email_typo": accept_email_typo,
        },
    )
    if verify_and_login and response.status_code == 202:
        backend: InMemoryEmailBackend = client.application.extensions["email_backend"]
        if backend.sent:
            token = extract_verification_token(backend.sent[-1].text_body)
            verify_resp = client.post("/api/v1/auth/verify-email", json={"token": token})
            assert verify_resp.status_code == 200, verify_resp.get_json()
            login_resp = client.post(
                "/api/v1/auth/login",
                json={"email": email, "password": password},
            )
            assert login_resp.status_code == 200, login_resp.get_json()
    return response


@pytest.fixture
def auth_client(client):
    assert register(client).status_code == 202
    return client


@pytest.fixture
def pcap_bytes(tmp_path):
    """A small real capture (3 packets) written by Scapy."""
    from scapy.all import DNS, DNSQR, ICMP, IP, TCP, UDP, Ether, wrpcap

    path = tmp_path / "fixture.pcap"
    wrpcap(
        str(path),
        [
            Ether() / IP(src="10.0.0.1", dst="10.0.0.2") / TCP(sport=1234, dport=80, flags="S"),
            Ether() / IP(src="10.0.0.2", dst="10.0.0.1") / UDP(sport=53, dport=5353) / DNS(qd=DNSQR()),
            Ether() / IP(src="10.0.0.1", dst="10.0.0.3") / ICMP(),
        ],
    )
    return path.read_bytes()


def upload(client, data: bytes, filename="trace.pcap", **form):
    return client.post(
        "/api/v1/captures",
        data={"file": (io.BytesIO(data), filename), **form},
        content_type="multipart/form-data",
    )
