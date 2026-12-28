"""Email normalization, syntax validation, typo detection, and DNS MX/A/AAAA checks.

This module is intentionally free of Flask, SQLAlchemy, authentication, and email-delivery
imports so it can be reused and unit-tested cleanly on its own.
"""

from __future__ import annotations

import logging
import re
import socket
import struct
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from app.services.email_domains import (
    COMMON_EMAIL_DOMAINS,
    TYPO_CANDIDATE_DOMAINS,
    classify_domain,
    is_disposable_domain,
    is_institutional_style_domain,
)

logger = logging.getLogger(__name__)

MAX_EMAIL_LENGTH = 254
MAX_LOCAL_PART_LENGTH = 64
MAX_DOMAIN_LENGTH = 253
MAX_LABEL_LENGTH = 63

# Strict RFC 5322 unquoted dot-atom local part characters (ASCII only).
_LOCAL_PART_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+$")
_DOMAIN_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_TLD_RE = re.compile(r"^(?:[a-z]{2,63}|xn--[a-z0-9-]{2,59})$")

DnsStatus = Literal["valid_mx", "valid_fallback_a", "invalid_domain", "temporary_failure", "skipped"]

_DNS_TYPE_A = 1
_DNS_TYPE_MX = 15
_DNS_TYPE_AAAA = 28
_DNS_CLASS_IN = 1
_DNS_RCODE_NOERROR = 0
_DNS_RCODE_NXDOMAIN = 3


@dataclass(frozen=True)
class TypoSuggestion:
    original_email: str
    suggested_email: str
    original_domain: str
    suggested_domain: str
    distance: int

    def to_dict(self) -> dict:
        return {
            "original_email": self.original_email,
            "suggested_email": self.suggested_email,
            "original_domain": self.original_domain,
            "suggested_domain": self.suggested_domain,
        }


@dataclass(frozen=True)
class DnsCheckResult:
    status: DnsStatus
    domain: str
    has_mx: bool = False
    has_address: bool = False
    message: str | None = None

    @property
    def is_valid(self) -> bool:
        return self.status in ("valid_mx", "valid_fallback_a", "skipped")


@dataclass(frozen=True)
class EmailValidationResult:
    normalized: str
    valid_syntax: bool
    domain: str | None = None
    domain_category: str | None = None
    is_disposable: bool = False
    error: str | None = None
    error_code: str | None = None
    typo_suggestion: TypoSuggestion | None = None
    dns_result: DnsCheckResult | None = None


def normalize_email(email: str | None) -> str:
    """Normalize an email address consistently before validation, storage, and lookup.

    Strips outer whitespace, lowercases the address, and removes a single trailing dot
    on a valid single-'@' domain part if present.
    """
    if not isinstance(email, str):
        return ""
    stripped = email.strip()
    if not stripped:
        return ""
    if stripped.count("@") == 1:
        local, domain = stripped.split("@", 1)
        domain = domain.lower().rstrip(".")
        return f"{local.lower()}@{domain}"
    return stripped.lower()


def validate_email_syntax(email: str | None) -> tuple[bool, str, str | None]:
    """Validate email syntax strictly.

    Returns ``(is_valid, normalized_email, error_message)``.
    """
    if not isinstance(email, str):
        return False, "", "Enter a valid email address."

    raw = email.strip()
    if not raw:
        return False, "", "Enter an email address."

    # Reject any internal whitespace or control characters.
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        return False, normalize_email(raw), "Email address must not contain spaces or invalid characters."

    normalized = normalize_email(raw)

    if len(normalized) > MAX_EMAIL_LENGTH:
        return False, normalized, "Email address is too long."

    if normalized.count("@") != 1:
        return False, normalized, "Enter a valid email address containing a single '@'."

    local, domain = normalized.split("@", 1)

    # Local-part validation.
    if not local or len(local) > MAX_LOCAL_PART_LENGTH:
        return False, normalized, "Enter a valid email address."
    if local.startswith(".") or local.endswith(".") or ".." in local:
        return False, normalized, "Enter a valid email address."
    if not _LOCAL_PART_RE.match(local):
        return False, normalized, "Email address contains invalid characters."

    # Domain validation.
    if not domain or len(domain) > MAX_DOMAIN_LENGTH:
        return False, normalized, "Enter an email address with a valid domain."
    if "." not in domain:
        return False, normalized, "Email domain must include a top-level domain (e.g. .com)."
    if domain.startswith(".") or domain.endswith(".") or ".." in domain:
        return False, normalized, "Enter an email address with a valid domain structure."

    labels = domain.split(".")
    for label in labels:
        if not label or len(label) > MAX_LABEL_LENGTH or not _DOMAIN_LABEL_RE.match(label):
            return False, normalized, "Email domain contains invalid characters or structure."

    if not _TLD_RE.match(labels[-1]):
        return False, normalized, "Email domain must end with a valid top-level domain."

    return True, normalized, None


def damerau_levenshtein(a: str, b: str) -> int:
    """Optimal string alignment (restricted Damerau-Levenshtein) distance."""
    if a == b:
        return 0
    len_a, len_b = len(a), len(b)
    if not len_a:
        return len_b
    if not len_b:
        return len_a

    dp = [[0] * (len_b + 1) for _ in range(len_a + 1)]
    for i in range(len_a + 1):
        dp[i][0] = i
    for j in range(len_b + 1):
        dp[0][j] = j

    for i in range(1, len_a + 1):
        for j in range(1, len_b + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            best = min(
                dp[i - 1][j] + 1,      # deletion
                dp[i][j - 1] + 1,      # insertion
                dp[i - 1][j - 1] + cost,  # substitution
            )
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                best = min(best, dp[i - 2][j - 2] + 1)  # transposition
            dp[i][j] = best
    return dp[len_a][len_b]


def suggest_email_typo(email: str | None) -> TypoSuggestion | None:
    """Detect probable typos in common email domains without false positives.

    Returns a ``TypoSuggestion`` or ``None``. Never flags:
    - exact matches in ``COMMON_EMAIL_DOMAINS`` (including institutional domains)
    - disposable domains (handled separately by disposable detection)
    - institutional-style domains (``*.edu``, ``*.ac.in``, ``*.edu.in``, ``*.gov``, ...)
    - unrelated custom domains
    """
    valid, normalized, _ = validate_email_syntax(email)
    if not valid:
        return None

    local, domain = normalized.split("@", 1)

    if domain in COMMON_EMAIL_DOMAINS:
        return None
    if is_disposable_domain(domain):
        return None
    if is_institutional_style_domain(domain):
        return None

    # Do not try to "correct" multi-level subdomains (e.g. mail.company.co.uk) to a consumer provider
    # unless the candidate itself has the same label count.
    domain_labels = domain.split(".")

    best_candidate: str | None = None
    best_distance: int | None = None
    ambiguous = False

    for candidate in TYPO_CANDIDATE_DOMAINS:
        cand_labels = candidate.split(".")
        if len(domain_labels) != len(cand_labels):
            continue

        dist = damerau_levenshtein(domain, candidate)
        if dist == 0:
            return None

        # Adaptive threshold to prevent false positives on short or unrelated domains.
        min_len = min(len(domain), len(candidate))
        sld_domain = domain_labels[0]
        sld_cand = cand_labels[0]
        tld_domain = ".".join(domain_labels[1:])
        tld_cand = ".".join(cand_labels[1:])

        accepted = False
        if dist == 1:
            if min_len >= 6:
                # Avoid suggesting a different short provider name (e.g. "kmail.com" -> "gmail.com"
                # vs "gnail.com" -> "gmail.com"): if only 1 char differs in the TLD (gmail.co),
                # always suggest; if in the SLD, require length >= 4 or matching first letter.
                if sld_domain == sld_cand:
                    accepted = True
                elif len(sld_cand) >= 4 and (
                    sld_domain[0] == sld_cand[0]
                    or damerau_levenshtein(sld_domain, sld_cand) == 1 and len(sld_cand) >= 5
                ):
                    accepted = True
        elif dist == 2 and min_len >= 8:
            # Allow distance 2 only when the TLD matches and the first character matches
            # (catches double typos like "gmaill.co" or "outloook.com"? Wait: outloook is 1).
            if tld_domain == tld_cand and domain[0] == candidate[0]:
                # Also require the SLD itself to be reasonably long to avoid unrelated names.
                if len(sld_cand) >= 5:
                    accepted = True

        if not accepted:
            continue

        if best_distance is None or dist < best_distance:
            best_candidate = candidate
            best_distance = dist
            ambiguous = False
        elif dist == best_distance:
            # Prefer exact same TLD when breaking a tie (e.g. "gmai.com" prefers "gmail.com").
            best_tld = ".".join(best_candidate.split(".")[1:]) if best_candidate else ""
            if tld_domain == tld_cand and tld_domain != best_tld:
                best_candidate = candidate
                ambiguous = False
            elif tld_domain != tld_cand and tld_domain == best_tld:
                continue
            else:
                ambiguous = True

    if best_candidate is None or ambiguous or best_distance is None:
        return None

    return TypoSuggestion(
        original_email=normalized,
        suggested_email=f"{local}@{best_candidate}",
        original_domain=domain,
        suggested_domain=best_candidate,
        distance=best_distance,
    )


def _read_nameservers() -> list[str]:
    """Read IPv4/IPv6 nameserver addresses from /etc/resolv.conf."""
    servers: list[str] = []
    try:
        with open("/etc/resolv.conf", encoding="utf-8") as fh:
            for line in fh:
                line = line.split("#", 1)[0].split(";", 1)[0].strip()
                if line.startswith("nameserver"):
                    parts = line.split()
                    if len(parts) >= 2:
                        servers.append(parts[1])
    except OSError:
        pass
    return servers


def _encode_dns_name(domain: str) -> bytes:
    parts = domain.strip(".").split(".")
    encoded = bytearray()
    for part in parts:
        raw = part.encode("ascii")
        encoded.append(len(raw))
        encoded.extend(raw)
    encoded.append(0)
    return bytes(encoded)


def _skip_dns_name(packet: bytes, offset: int) -> int:
    while offset < len(packet):
        length = packet[offset]
        if length == 0:
            return offset + 1
        if (length & 0xC0) == 0xC0:
            return offset + 2
        offset += 1 + length
    return offset


def _decode_dns_name(packet: bytes, offset: int) -> tuple[str, int]:
    labels: list[str] = []
    jumped = False
    original_end = offset
    seen_offsets: set[int] = set()
    while offset < len(packet):
        if offset in seen_offsets:
            break
        seen_offsets.add(offset)
        length = packet[offset]
        if length == 0:
            if not jumped:
                original_end = offset + 1
            break
        if (length & 0xC0) == 0xC0:
            if offset + 1 >= len(packet):
                break
            pointer = ((length & 0x3F) << 8) | packet[offset + 1]
            if not jumped:
                original_end = offset + 2
                jumped = True
            offset = pointer
            continue
        offset += 1
        labels.append(packet[offset : offset + length].decode("ascii", errors="ignore"))
        offset += length
    return ".".join(labels), original_end


def _udp_dns_query(domain: str, qtype: int, nameservers: list[str], timeout: float) -> tuple[int, list[tuple[int, bytes]]]:
    """Perform a minimal RFC 1035 DNS query over UDP.

    Returns ``(rcode, answers)`` where each answer is ``(rtype, rdata_or_mx_host_bytes)``.
    Raises ``TimeoutError`` or ``OSError`` on network/temporary failures.
    """
    import secrets

    tx_id = secrets.randbelow(65536)
    header = struct.pack("!HHHHHH", tx_id, 0x0100, 1, 0, 0, 0)  # RD=1
    question = _encode_dns_name(domain) + struct.pack("!HH", qtype, _DNS_CLASS_IN)
    packet = header + question

    last_error: Exception | None = None
    for server in nameservers:
        family = socket.AF_INET6 if ":" in server else socket.AF_INET
        sock = socket.socket(family, socket.SOCK_DGRAM)
        sock.settimeout(timeout)
        try:
            sock.sendto(packet, (server, 53))
            data, _ = sock.recvfrom(4096)
        except OSError as exc:
            last_error = exc
            continue
        finally:
            sock.close()

        if len(data) < 12:
            last_error = OSError("Truncated DNS response header")
            continue

        resp_id, flags, qdcount, ancount, _nscount, _arcount = struct.unpack("!HHHHHH", data[:12])
        if resp_id != tx_id:
            last_error = OSError("Mismatched DNS transaction id")
            continue

        rcode = flags & 0x0F
        if rcode not in (_DNS_RCODE_NOERROR, _DNS_RCODE_NXDOMAIN):
            # SERVFAIL (2), REFUSED (5), etc. are temporary/server errors.
            raise OSError(f"DNS server returned RCODE {rcode}")

        offset = 12
        for _ in range(qdcount):
            offset = _skip_dns_name(data, offset)
            offset += 4

        answers: list[tuple[int, bytes]] = []
        for _ in range(ancount):
            if offset >= len(data):
                break
            offset = _skip_dns_name(data, offset)
            if offset + 10 > len(data):
                break
            rtype, _rclass, _ttl, rdlength = struct.unpack("!HHIH", data[offset : offset + 10])
            offset += 10
            rdata_start = offset
            rdata_end = offset + rdlength
            if rdata_end > len(data):
                break
            if rtype == _DNS_TYPE_MX and rdlength >= 3:
                exchange, _ = _decode_dns_name(data, rdata_start + 2)
                answers.append((rtype, exchange.encode("ascii", errors="ignore")))
            else:
                answers.append((rtype, data[rdata_start:rdata_end]))
            offset = rdata_end

        return rcode, answers

    if last_error is not None:
        raise last_error
    raise OSError("No DNS nameservers configured")


# Type alias for pluggable DNS resolver: (domain, qtype, timeout) -> (rcode, answers)
DnsQueryFn = Callable[[str, int, float], tuple[int, list[tuple[int, bytes]]]]


def check_domain_dns(
    domain: str,
    *,
    timeout: float = 3.0,
    query_fn: DnsQueryFn | None = None,
) -> DnsCheckResult:
    """Verify that *domain* exists and can receive email (MX with A/AAAA fallback).

    Distinguishes clearly between:
    - ``valid_mx``: domain has one or more non-null MX records.
    - ``valid_fallback_a``: domain has no MX record, but has valid A or AAAA records.
    - ``invalid_domain``: NXDOMAIN, explicit null MX (RFC 7505), or neither MX nor A/AAAA.
    - ``temporary_failure``: DNS timeout, unreachable server, SERVFAIL, etc.
    """
    d = domain.lower().strip().rstrip(".")
    if not d:
        return DnsCheckResult(
            status="invalid_domain",
            domain=d,
            message="Email domain is missing or invalid.",
        )

    if query_fn is None:
        nameservers = _read_nameservers()
        if not nameservers:
            return DnsCheckResult(
                status="temporary_failure",
                domain=d,
                message="Unable to verify email domain right now due to a temporary DNS issue.",
            )

        def _default_query(qdomain: str, qtype: int, qtimeout: float):
            return _udp_dns_query(qdomain, qtype, nameservers, qtimeout)

        query_fn = _default_query

    try:
        rcode, mx_answers = query_fn(d, _DNS_TYPE_MX, timeout)
    except (TimeoutError, OSError) as exc:
        logger.warning("DNS MX lookup failed temporarily for %s: %s", d, exc)
        return DnsCheckResult(
            status="temporary_failure",
            domain=d,
            message="Unable to verify email domain right now due to a temporary DNS issue. Please try again.",
        )

    if rcode == _DNS_RCODE_NXDOMAIN:
        return DnsCheckResult(
            status="invalid_domain",
            domain=d,
            message=f"The domain '{d}' does not appear to exist.",
        )

    mx_hosts = [raw.decode("ascii", errors="ignore").strip(".") for rtype, raw in mx_answers if rtype == _DNS_TYPE_MX]
    # RFC 7505 Null MX: single record with empty exchange (".") explicitly forbids mail.
    if mx_hosts and all(host == "" for host in mx_hosts):
        return DnsCheckResult(
            status="invalid_domain",
            domain=d,
            message=f"The domain '{d}' does not accept email.",
        )
    if any(host for host in mx_hosts):
        return DnsCheckResult(status="valid_mx", domain=d, has_mx=True)

    # Fallback: check A and AAAA records when no MX records are present.
    has_address = False
    temp_failure = False
    for addr_type in (_DNS_TYPE_A, _DNS_TYPE_AAAA):
        try:
            a_rcode, a_answers = query_fn(d, addr_type, timeout)
        except (TimeoutError, OSError) as exc:
            logger.warning("DNS address fallback lookup failed for %s: %s", d, exc)
            temp_failure = True
            continue
        if a_rcode == _DNS_RCODE_NXDOMAIN:
            return DnsCheckResult(
                status="invalid_domain",
                domain=d,
                message=f"The domain '{d}' does not appear to exist.",
            )
        if any(rtype == addr_type for rtype, _ in a_answers):
            has_address = True
            break

    if has_address:
        return DnsCheckResult(status="valid_fallback_a", domain=d, has_mx=False, has_address=True)

    if temp_failure:
        return DnsCheckResult(
            status="temporary_failure",
            domain=d,
            message="Unable to verify email domain right now due to a temporary DNS issue. Please try again.",
        )

    return DnsCheckResult(
        status="invalid_domain",
        domain=d,
        message=f"The domain '{d}' has no mail server (MX) or host records.",
    )


def validate_email(
    email: str | None,
    *,
    check_dns: bool = False,
    dns_timeout: float = 3.0,
    dns_query_fn: DnsQueryFn | None = None,
    allow_typo: bool = False,
) -> EmailValidationResult:
    """Run the full email validation pipeline (syntax, disposable, typo, optional DNS)."""
    valid_syntax, normalized, syntax_error = validate_email_syntax(email)
    if not valid_syntax:
        return EmailValidationResult(
            normalized=normalized,
            valid_syntax=False,
            error=syntax_error,
            error_code="invalid_syntax",
        )

    domain = normalized.split("@", 1)[1]
    category = classify_domain(domain)

    # Disposable check is strictly separate from typo detection.
    if is_disposable_domain(domain):
        return EmailValidationResult(
            normalized=normalized,
            valid_syntax=True,
            domain=domain,
            domain_category="disposable",
            is_disposable=True,
            error="Disposable or temporary email addresses are not allowed. Please use a permanent email address.",
            error_code="disposable_domain",
        )

    typo = suggest_email_typo(normalized)
    if typo is not None and not allow_typo:
        return EmailValidationResult(
            normalized=normalized,
            valid_syntax=True,
            domain=domain,
            domain_category=category,
            error=f"Did you mean {typo.suggested_email}?",
            error_code="typo_suggestion",
            typo_suggestion=typo,
        )

    dns_result: DnsCheckResult | None = None
    if check_dns:
        dns_result = check_domain_dns(domain, timeout=dns_timeout, query_fn=dns_query_fn)
        if not dns_result.is_valid:
            error_code = (
                "dns_temporary_failure"
                if dns_result.status == "temporary_failure"
                else "invalid_domain"
            )
            return EmailValidationResult(
                normalized=normalized,
                valid_syntax=True,
                domain=domain,
                domain_category=category,
                error=dns_result.message,
                error_code=error_code,
                typo_suggestion=typo,
                dns_result=dns_result,
            )

    return EmailValidationResult(
        normalized=normalized,
        valid_syntax=True,
        domain=domain,
        domain_category=category,
        typo_suggestion=typo,
        dns_result=dns_result,
    )
