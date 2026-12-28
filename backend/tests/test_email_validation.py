import pytest

from app.services.email_domains import (
    COMMON_EMAIL_DOMAINS,
    INDIAN_PROVIDER_DOMAINS,
    INSTITUTIONAL_DOMAINS,
    INTERNATIONAL_PROVIDER_DOMAINS,
    classify_domain,
    is_disposable_domain,
)
from app.services.email_validation import (
    _DNS_RCODE_NOERROR,
    _DNS_RCODE_NXDOMAIN,
    _DNS_TYPE_A,
    _DNS_TYPE_AAAA,
    _DNS_TYPE_MX,
    check_domain_dns,
    normalize_email,
    suggest_email_typo,
    validate_email,
    validate_email_syntax,
)


def test_domain_lists_are_logically_separated_and_complete():
    assert "gmail.com" in INTERNATIONAL_PROVIDER_DOMAINS
    assert "proton.me" in INTERNATIONAL_PROVIDER_DOMAINS
    assert "rediffmail.com" in INDIAN_PROVIDER_DOMAINS
    assert "rvce.edu.in" in INSTITUTIONAL_DOMAINS
    assert "iitb.ac.in" in INSTITUTIONAL_DOMAINS
    assert "bits-pilani.ac.in" in INSTITUTIONAL_DOMAINS
    assert "annauniv.edu" in INSTITUTIONAL_DOMAINS

    assert INTERNATIONAL_PROVIDER_DOMAINS.isdisjoint(INDIAN_PROVIDER_DOMAINS)
    assert INTERNATIONAL_PROVIDER_DOMAINS.isdisjoint(INSTITUTIONAL_DOMAINS)
    assert INDIAN_PROVIDER_DOMAINS.isdisjoint(INSTITUTIONAL_DOMAINS)

    assert classify_domain("gmail.com") == "international"
    assert classify_domain("rediffmail.com") == "indian"
    assert classify_domain("rvce.edu.in") == "institutional"
    assert classify_domain("mailinator.com") == "disposable"
    assert classify_domain("my-startup.io") == "custom"


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("  Alice@Gmail.COM  ", "alice@gmail.com"),
        ("Student@RVCE.EDU.IN.", "student@rvce.edu.in"),
        ("user+tag@example.org", "user+tag@example.org"),
        (None, ""),
        ("   ", ""),
    ],
)
def test_normalize_email(raw, expected):
    assert normalize_email(raw) == expected


@pytest.mark.parametrize(
    "email",
    [
        "alice@gmail.com",
        "student@rvce.edu.in",
        "engineer@my-company.io",
        "first.last+tag@sub.example.co.uk",
        "user@rediffmail.com",
    ],
)
def test_valid_email_syntax(email):
    ok, normalized, err = validate_email_syntax(email)
    assert ok is True
    assert err is None
    assert "@" in normalized


@pytest.mark.parametrize(
    "bad_email",
    [
        "",
        "   ",
        None,
        "plainaddress",
        "missing-domain@",
        "@missing-local.com",
        "two@@example.com",
        "space inside@example.com",
        ".leadingdot@example.com",
        "trailingdot.@example.com",
        "double..dot@example.com",
        "user@nodot",
        "user@-badlabel.com",
        "user@badlabel-.com",
        "user@bad..domain.com",
        "user@domain.123",
        "user@domain.c",
        "a" * 65 + "@example.com",
        "user@" + "a" * 250 + ".com",
    ],
)
def test_invalid_email_syntax(bad_email):
    ok, _normalized, err = validate_email_syntax(bad_email)
    assert ok is False
    assert err is not None


@pytest.mark.parametrize(
    "typo_email,expected_domain",
    [
        ("alice@gnail.com", "gmail.com"),
        ("alice@gmai.com", "gmail.com"),
        ("alice@gmail.co", "gmail.com"),
        ("alice@gmial.com", "gmail.com"),
        ("alice@outllok.com", "outlook.com"),
        ("alice@hotmial.com", "hotmail.com"),
        ("alice@yaho.com", "yahoo.com"),
        ("alice@yahooo.com", "yahoo.com"),
        ("alice@protonmai.com", "protonmail.com"),
    ],
)
def test_common_domain_typos_detected(typo_email, expected_domain):
    suggestion = suggest_email_typo(typo_email)
    assert suggestion is not None
    assert suggestion.suggested_domain == expected_domain
    assert suggestion.suggested_email == f"alice@{expected_domain}"


@pytest.mark.parametrize(
    "clean_email",
    [
        "alice@gmail.com",
        "student@rvce.edu.in",
        "prof@iisc.ac.in",
        "researcher@customuni.edu.in",
        "admin@my-company.com",
        "ops@netscope-internal.io",
        "dev@acme-labs.org",
        "user@mailinator.com",  # disposable must NOT be treated as a typo
    ],
)
def test_typo_detection_avoids_false_positives_and_custom_domains(clean_email):
    assert suggest_email_typo(clean_email) is None


def test_disposable_email_detection_including_subdomains():
    assert is_disposable_domain("mailinator.com") is True
    assert is_disposable_domain("sub.mailinator.com") is True
    assert is_disposable_domain("10minutemail.com") is True
    assert is_disposable_domain("rvce.edu.in") is False
    assert is_disposable_domain("customdomain.dev") is False

    res = validate_email("throwaway@mailinator.com")
    assert res.is_disposable is True
    assert res.error_code == "disposable_domain"
    assert res.typo_suggestion is None


def test_dns_validation_mx_fallback_invalid_and_temporary_failure():
    # Valid MX record
    mx_res = check_domain_dns(
        "rvce.edu.in",
        query_fn=lambda _d, qtype, _t: (_DNS_RCODE_NOERROR, [(_DNS_TYPE_MX, b"mx.rvce.edu.in")])
        if qtype == _DNS_TYPE_MX
        else (_DNS_RCODE_NOERROR, []),
    )
    assert mx_res.status == "valid_mx"
    assert mx_res.is_valid is True

    # Fallback A record when no MX exists
    a_res = check_domain_dns(
        "custom-host.example",
        query_fn=lambda _d, qtype, _t: (_DNS_RCODE_NOERROR, [])
        if qtype == _DNS_TYPE_MX
        else (_DNS_RCODE_NOERROR, [(_DNS_TYPE_A, b"\x01\x02\x03\x04")])
        if qtype == _DNS_TYPE_A
        else (_DNS_RCODE_NOERROR, []),
    )
    assert a_res.status == "valid_fallback_a"
    assert a_res.is_valid is True

    # Fallback AAAA record when no MX or A exists
    aaaa_res = check_domain_dns(
        "ipv6-only.example",
        query_fn=lambda _d, qtype, _t: (_DNS_RCODE_NOERROR, [(_DNS_TYPE_AAAA, b"\x00" * 16)])
        if qtype == _DNS_TYPE_AAAA
        else (_DNS_RCODE_NOERROR, []),
    )
    assert aaaa_res.status == "valid_fallback_a"
    assert aaaa_res.is_valid is True

    # NXDOMAIN -> invalid_domain
    nx_res = check_domain_dns(
        "does-not-exist.invalid",
        query_fn=lambda _d, _qtype, _t: (_DNS_RCODE_NXDOMAIN, []),
    )
    assert nx_res.status == "invalid_domain"
    assert nx_res.is_valid is False

    # Null MX (RFC 7505) -> invalid_domain
    null_mx_res = check_domain_dns(
        "nomail.example",
        query_fn=lambda _d, _qtype, _t: (_DNS_RCODE_NOERROR, [(_DNS_TYPE_MX, b"")]),
    )
    assert null_mx_res.status == "invalid_domain"
    assert null_mx_res.is_valid is False

    # Timeout -> temporary_failure (distinct from invalid_domain!)
    def _timeout(_d, _qtype, _t):
        raise TimeoutError("DNS timed out")

    temp_res = check_domain_dns("slow.example", query_fn=_timeout)
    assert temp_res.status == "temporary_failure"
    assert temp_res.is_valid is False


def test_validate_email_api_and_typo_override_flow(client):
    # Typo suggestion returned by /validate-email without DNS
    val = client.post("/api/v1/auth/validate-email", json={"email": "alice@gmial.com"})
    assert val.status_code == 200
    body = val.get_json()
    assert body["valid_syntax"] is True
    assert body["suggestion"]["suggested_email"] == "alice@gmail.com"

    # Registering with a typo returns 422 suggestion unless user explicitly dismisses it
    typo_reg = client.post(
        "/api/v1/auth/register",
        json={"email": "alice@gmial.com", "password": "Tr0ub4dor&Horse!"},
    )
    assert typo_reg.status_code == 422
    assert typo_reg.get_json()["error"]["reason"] == "typo_suggestion"
    assert typo_reg.get_json()["error"]["suggestion"]["suggested_domain"] == "gmail.com"

    # Explicitly dismissing the typo allows registration to proceed and logs in immediately
    accepted = client.post(
        "/api/v1/auth/register",
        json={
            "email": "alice@gmial.com",
            "password": "Tr0ub4dor&Horse!",
            "accept_email_typo": True,
        },
    )
    assert accepted.status_code == 201
    assert accepted.get_json()["user"]["email"] == "alice@gmial.com"

    # Disposable domain rejected even if accept_email_typo=True
    disp = client.post(
        "/api/v1/auth/register",
        json={
            "email": "bot@mailinator.com",
            "password": "Tr0ub4dor&Horse!",
            "accept_email_typo": True,
        },
    )
    assert disp.status_code == 400
    assert disp.get_json()["error"]["reason"] == "disposable_domain"

    # Institutional domain (rvce.edu.in) accepted cleanly
    inst = client.post(
        "/api/v1/auth/register",
        json={"email": "student@rvce.edu.in", "password": "Tr0ub4dor&Horse!"},
    )
    assert inst.status_code == 201
    assert inst.get_json()["user"]["email"] == "student@rvce.edu.in"


def test_every_common_domain_is_recognized():
    assert len(COMMON_EMAIL_DOMAINS) >= 46
