"""Centralized, maintainable email domain lists for NetScope.

These lists are used for domain recognition, typo suggestions, and disposable-email
detection. The common-domain lists are NOT an allowlist: legitimate custom and
institutional domains remain fully supported.
"""

from __future__ import annotations

# Major international email providers.
INTERNATIONAL_PROVIDER_DOMAINS: frozenset[str] = frozenset({
    "gmail.com",
    "googlemail.com",
    "outlook.com",
    "hotmail.com",
    "hotmail.co.uk",
    "live.com",
    "msn.com",
    "yahoo.com",
    "yahoo.co.in",
    "yahoo.co.uk",
    "ymail.com",
    "icloud.com",
    "me.com",
    "mac.com",
    "proton.me",
    "protonmail.com",
    "zoho.com",
    "zohomail.com",
    "aol.com",
    "gmx.com",
    "gmx.net",
    "mail.com",
    "fastmail.com",
    "yandex.com",
    "yandex.ru",
    "tuta.com",
    "tutanota.com",
    "mail.ru",
    "web.de",
    "qq.com",
    "163.com",
    "126.com",
    "hey.com",
    "hushmail.com",
})

# Major Indian email providers.
INDIAN_PROVIDER_DOMAINS: frozenset[str] = frozenset({
    "rediffmail.com",
    "rediff.com",
    "sify.com",
    "indiatimes.com",
})

# Recognized academic and institutional domains (kept separate so they can grow independently).
INSTITUTIONAL_DOMAINS: frozenset[str] = frozenset({
    "rvce.edu.in",
    "iisc.ac.in",
    "iitb.ac.in",
    "iitd.ac.in",
    "iitm.ac.in",
    "iitk.ac.in",
    "bits-pilani.ac.in",
    "annauniv.edu",
})

# Combined set of recognized legitimate domains (NOT an allowlist).
COMMON_EMAIL_DOMAINS: frozenset[str] = (
    INTERNATIONAL_PROVIDER_DOMAINS
    | INDIAN_PROVIDER_DOMAINS
    | INSTITUTIONAL_DOMAINS
)

# Candidate domains for typo detection (consumer providers only, so custom/institutional
# domains are not falsely flagged against unrelated providers).
TYPO_CANDIDATE_DOMAINS: frozenset[str] = (
    INTERNATIONAL_PROVIDER_DOMAINS
    | INDIAN_PROVIDER_DOMAINS
)

# Expandable list of known disposable / temporary email domains.
# Kept strictly separate from typo detection.
DISPOSABLE_EMAIL_DOMAINS: frozenset[str] = frozenset({
    "10minutemail.com",
    "10minutemail.net",
    "33mail.com",
    "burnermail.io",
    "discard.email",
    "discardmail.com",
    "dispostable.com",
    "emailondeck.com",
    "fakeinbox.com",
    "getairmail.com",
    "getnada.com",
    "grr.la",
    "guerrillamail.biz",
    "guerrillamail.com",
    "guerrillamail.de",
    "guerrillamail.net",
    "guerrillamail.org",
    "guerrillamailblock.com",
    "harakirimail.com",
    "inboxbear.com",
    "mailcatch.com",
    "maildrop.cc",
    "mailinator.com",
    "mailinator.net",
    "mailnesia.com",
    "mintemail.com",
    "mohmal.com",
    "mytemp.email",
    "pokemail.net",
    "sharklasers.com",
    "spam4.me",
    "spambox.us",
    "spamgourmet.com",
    "temp-mail.org",
    "tempinbox.com",
    "tempmail.com",
    "tempmail.net",
    "tempmail.org",
    "throwaway.email",
    "throwawaymail.com",
    "tmpmail.net",
    "tmpmail.org",
    "trashmail.com",
    "trashmail.me",
    "trashmail.net",
    "yopmail.com",
    "yopmail.fr",
    "yopmail.net",
})

# Domain suffix patterns belonging to educational / government / research institutions.
# Typo detection skips these so legitimate academic domains are never flagged.
_INSTITUTIONAL_SUFFIXES: tuple[str, ...] = (
    ".edu",
    ".edu.in",
    ".ac.in",
    ".ac.uk",
    ".gov",
    ".gov.in",
    ".res.in",
    ".ernet.in",
)


def is_disposable_domain(domain: str) -> bool:
    """Return True if *domain* or any of its parent domains is a known disposable domain."""
    d = domain.lower().strip().rstrip(".")
    if not d:
        return False
    if d in DISPOSABLE_EMAIL_DOMAINS:
        return True
    parts = d.split(".")
    for i in range(1, len(parts) - 1):
        parent = ".".join(parts[i:])
        if parent in DISPOSABLE_EMAIL_DOMAINS:
            return True
    return False


def is_known_domain(domain: str) -> bool:
    """Return True if *domain* is in any recognized provider or institutional list."""
    return domain.lower().strip().rstrip(".") in COMMON_EMAIL_DOMAINS


def is_institutional_style_domain(domain: str) -> bool:
    """Return True if *domain* is listed as institutional or ends with an academic/gov suffix."""
    d = domain.lower().strip().rstrip(".")
    return d in INSTITUTIONAL_DOMAINS or any(d.endswith(suffix) for suffix in _INSTITUTIONAL_SUFFIXES)


def classify_domain(domain: str) -> str:
    """Classify a domain into a logical category without restricting custom domains."""
    d = domain.lower().strip().rstrip(".")
    if is_disposable_domain(d):
        return "disposable"
    if d in INTERNATIONAL_PROVIDER_DOMAINS:
        return "international"
    if d in INDIAN_PROVIDER_DOMAINS:
        return "indian"
    if d in INSTITUTIONAL_DOMAINS:
        return "institutional"
    return "custom"
