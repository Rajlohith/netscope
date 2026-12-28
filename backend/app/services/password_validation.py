"""Password policy validation, blocklist checking, and strength scoring.

This module is free of Flask, SQLAlchemy, and network imports. Passwords are NEVER
logged or transmitted to external services.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

logger = logging.getLogger(__name__)

MIN_PASSWORD_LENGTH = 8
# Upper bound prevents password hashing from being used as a CPU/memory exhaustion vector.
MAX_PASSWORD_LENGTH = 128

_UPPER_RE = re.compile(r"[A-Z]")
_LOWER_RE = re.compile(r"[a-z]")
_DIGIT_RE = re.compile(r"[0-9]")
_SPECIAL_RE = re.compile(r"[^A-Za-z0-9\s]")
_REPEATED_RE = re.compile(r"(.)\1{2,}")

# Expandable offline blocklist of commonly used and known-compromised passwords.
# Stored lowercase for normalized matching.
COMMON_PASSWORDS: frozenset[str] = frozenset({
    # Explicitly required entries
    "password",
    "password123",
    "123456",
    "12345678",
    "qwerty123",
    "admin123",
    "letmein",
    "welcome123",
    "iloveyou",
    "abc123",
    # Widely compromised / weak passwords
    "1234567",
    "123456789",
    "1234567890",
    "0123456789",
    "000000",
    "00000000",
    "111111",
    "11111111",
    "22222222",
    "654321",
    "987654321",
    "123123",
    "123123123",
    "12341234",
    "1q2w3e4r",
    "1q2w3e4r5t",
    "1qaz2wsx",
    "1qaz@wsx",
    "q1w2e3r4",
    "qwerty",
    "qwertyuiop",
    "qwerty1234",
    "asdfgh",
    "asdfghjkl",
    "zxcvbnm",
    "abc12345",
    "abcd1234",
    "password1",
    "password12",
    "password1234",
    "password!",
    "password1!",
    "passw0rd",
    "passw0rd!",
    "p@ssword",
    "p@ssword1",
    "p@ssw0rd",
    "p@ssw0rd!",
    "p@ssw0rd1",
    "p@ssw0rd123",
    "pass1234",
    "admin",
    "admin1",
    "admin1234",
    "admin@123",
    "administrator",
    "root",
    "root1234",
    "toor",
    "guest",
    "guest123",
    "test",
    "test1234",
    "testing123",
    "demo",
    "demo1234",
    "user",
    "user1234",
    "login",
    "access",
    "secret",
    "secret123",
    "changeme",
    "changeme1",
    "default",
    "welcome",
    "welcome1",
    "welcome1!",
    "welcome@123",
    "letmein1",
    "letmein1!",
    "monkey",
    "monkey123",
    "dragon",
    "dragon123",
    "master",
    "master123",
    "princess",
    "sunshine",
    "football",
    "baseball",
    "shadow",
    "superman",
    "batman",
    "trustno1",
    "starwars",
    "killer",
    "ashley",
    "michael",
    "jennifer",
    "jessica",
    "mustang",
    "pepper",
    "hunter",
    "hunter2",
    "silver",
    "summer",
    "winter",
    "spring",
    "autumn",
    "flower",
    "charlie",
    "daniel",
    "andrew",
    "thomas",
    "matthew",
    "robert",
    "george",
    "nicole",
    "freedom",
    "whatever",
    "nothing",
    "loveme",
    "iloveyou1",
    "iloveyou!",
    "football1",
    "super123",
    "ninja123",
    "matrix123",
    "netscope",
    "netscope1",
    "netscope123",
    "netscope!1",
})

# Common keyboard / alphanumeric sequences (lowercased, length 4).
_SEQUENCES: tuple[str, ...] = (
    "0123", "1234", "2345", "3456", "4567", "5678", "6789", "7890",
    "9876", "8765", "7654", "6543", "5432", "4321", "3210",
    "abcd", "bcde", "cdef", "defg", "efgh", "fghi", "ghij", "hijk",
    "qwer", "wert", "erty", "rtyu", "tyui", "yuio", "uiop",
    "asdf", "sdfg", "dfgh", "fghj", "ghjk", "hjkl",
    "zxcv", "xcvb", "cvbn", "vbnm",
)

_LEET_MAP = str.maketrans({
    "@": "a",
    "4": "a",
    "8": "b",
    "3": "e",
    "1": "i",
    "!": "i",
    "0": "o",
    "$": "s",
    "5": "s",
    "7": "t",
})

_extra_blocklist_cache: dict[str, frozenset[str]] = {}

StrengthLabel = Literal["Weak", "Fair", "Good", "Strong"]


@dataclass(frozen=True)
class PasswordRequirement:
    id: str
    label: str
    met: bool

    def to_dict(self) -> dict:
        return {"id": self.id, "label": self.label, "met": self.met}


@dataclass(frozen=True)
class PasswordStrengthResult:
    score: int  # 0..4
    label: StrengthLabel
    requirements: list[PasswordRequirement] = field(default_factory=list)
    suggestions: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "score": self.score,
            "label": self.label,
            "requirements": [r.to_dict() for r in self.requirements],
            "suggestions": self.suggestions,
        }


def load_offline_blocklist(file_path: str | None) -> frozenset[str]:
    """Load an optional offline newline-delimited password blocklist file."""
    if not file_path:
        return frozenset()
    cached = _extra_blocklist_cache.get(file_path)
    if cached is not None:
        return cached
    entries: set[str] = set()
    try:
        path = Path(file_path)
        if path.is_file():
            with path.open("r", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    item = line.strip().lower()
                    if item and not item.startswith("#"):
                        entries.add(item)
    except OSError as exc:
        logger.warning("Could not load offline password blocklist %s: %s", file_path, exc)
    result = frozenset(entries)
    _extra_blocklist_cache[file_path] = result
    return result


def is_common_password(password: str, *, extra_blocklist: frozenset[str] | None = None) -> bool:
    """Return True if *password* matches a known common/compromised password or trivial variant."""
    lowered = password.lower()
    if lowered in COMMON_PASSWORDS:
        return True
    if extra_blocklist and lowered in extra_blocklist:
        return True

    # Strip trailing digits/punctuation (catches e.g. "Password1!", "Admin123!", "Welcome123@").
    base = re.sub(r"[0-9!@#$%^&*._-]+$", "", lowered)
    if base and base in COMMON_PASSWORDS:
        return True

    # Check common leetspeak substitution of the stripped base (catches "P@ssw0rd1!", "Adm1n@123").
    deleet = base.translate(_LEET_MAP) if base else ""
    if deleet and deleet in COMMON_PASSWORDS:
        return True
    deleet_full = lowered.translate(_LEET_MAP)
    if deleet_full in COMMON_PASSWORDS:
        return True

    return False


def _email_portions(email: str | None) -> list[str]:
    """Extract obvious lowercase substrings of an email address to forbid inside passwords."""
    if not isinstance(email, str):
        return []
    cleaned = email.strip().lower()
    if not cleaned or "@" not in cleaned:
        return []

    portions: set[str] = {cleaned}
    local, domain = cleaned.split("@", 1)
    if len(local) >= 3:
        portions.add(local)
    for token in re.split(r"[._+-]+", local):
        if len(token) >= 3:
            portions.add(token)

    domain_clean = domain.rstrip(".")
    if len(domain_clean) >= 4:
        portions.add(domain_clean)

    return sorted(portions, key=len, reverse=True)


def contains_email_portion(password: str, email: str | None) -> bool:
    """Return True if *password* contains the user's email address or an obvious portion of it."""
    if not password or not email:
        return False
    lowered = password.lower()
    return any(part in lowered for part in _email_portions(email))


def _has_sequence(password: str) -> bool:
    lowered = password.lower()
    return any(seq in lowered for seq in _SEQUENCES)


def evaluate_password_requirements(
    password: str,
    *,
    email: str | None = None,
    extra_blocklist: frozenset[str] | None = None,
) -> list[PasswordRequirement]:
    """Return the individual requirement checks for *password*."""
    has_no_edge_ws = bool(password) and password == password.strip()
    length_ok = MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH
    has_upper = bool(_UPPER_RE.search(password))
    has_lower = bool(_LOWER_RE.search(password))
    has_digit = bool(_DIGIT_RE.search(password))
    has_special = bool(_SPECIAL_RE.search(password))
    not_common = bool(password) and not is_common_password(password, extra_blocklist=extra_blocklist)
    not_email = bool(password) and not contains_email_portion(password, email)

    return [
        PasswordRequirement("length", f"{MIN_PASSWORD_LENGTH}–{MAX_PASSWORD_LENGTH} characters", length_ok),
        PasswordRequirement("uppercase", "At least one uppercase letter (A–Z)", has_upper),
        PasswordRequirement("lowercase", "At least one lowercase letter (a–z)", has_lower),
        PasswordRequirement("digit", "At least one number (0–9)", has_digit),
        PasswordRequirement("special", "At least one special character", has_special),
        PasswordRequirement("whitespace", "No leading or trailing spaces", has_no_edge_ws),
        PasswordRequirement("not_common", "Not a common or compromised password", not_common),
        PasswordRequirement("not_email", "Does not contain your email address", not_email),
    ]


def validate_password_policy(
    password: str | None,
    *,
    email: str | None = None,
    confirm_password: str | None = None,
    require_confirm: bool = False,
    extra_blocklist: frozenset[str] | None = None,
) -> tuple[str | None, str | None]:
    """Validate *password* (and optional *confirm_password*) against the mandatory policy.

    Returns ``(password_error, confirm_error)``. Both are ``None`` when valid.
    """
    if not isinstance(password, str) or not password:
        return "Password is required.", None

    if password != password.strip():
        return "Password must not start or end with spaces.", None

    if len(password) < MIN_PASSWORD_LENGTH:
        return f"Password must be at least {MIN_PASSWORD_LENGTH} characters.", None

    if len(password) > MAX_PASSWORD_LENGTH:
        return f"Password must be at most {MAX_PASSWORD_LENGTH} characters.", None

    if not _UPPER_RE.search(password):
        return "Password must include at least one uppercase letter (A–Z).", None

    if not _LOWER_RE.search(password):
        return "Password must include at least one lowercase letter (a–z).", None

    if not _DIGIT_RE.search(password):
        return "Password must include at least one number (0–9).", None

    if not _SPECIAL_RE.search(password):
        return "Password must include at least one special character.", None

    if is_common_password(password, extra_blocklist=extra_blocklist):
        return "This password is too common or has appeared in data breaches. Choose a stronger password.", None

    if contains_email_portion(password, email):
        return "Password must not contain your email address or parts of it.", None

    confirm_error: str | None = None
    if require_confirm or confirm_password is not None:
        if not isinstance(confirm_password, str) or confirm_password != password:
            confirm_error = "Passwords do not match."

    return None, confirm_error


def assess_password_strength(
    password: str | None,
    *,
    email: str | None = None,
    extra_blocklist: frozenset[str] | None = None,
) -> PasswordStrengthResult:
    """Assess password strength on a 4-level scale: Weak, Fair, Good, Strong.

    Satisfying the minimum mandatory complexity rules alone does NOT yield "Strong".
    """
    pwd = password if isinstance(password, str) else ""
    requirements = evaluate_password_requirements(pwd, email=email, extra_blocklist=extra_blocklist)
    if not pwd:
        return PasswordStrengthResult(
            score=0,
            label="Weak",
            requirements=requirements,
            suggestions=["Enter a password with at least 12 characters for better protection."],
        )

    all_required_met = all(r.met for r in requirements)
    has_rep = bool(_REPEATED_RE.search(pwd))
    has_seq = _has_sequence(pwd)
    unique_chars = len(set(pwd))
    length = len(pwd)

    suggestions: list[str] = []
    if length < 12:
        suggestions.append("Use at least 12–16 characters or a passphrase.")
    if has_rep:
        suggestions.append("Avoid repeating the same character three or more times.")
    if has_seq:
        suggestions.append("Avoid predictable keyboard or character sequences.")
    for req in requirements:
        if not req.met:
            suggestions.append(req.label + ".")

    if not all_required_met:
        return PasswordStrengthResult(
            score=1 if length >= MIN_PASSWORD_LENGTH else 0,
            label="Weak",
            requirements=requirements,
            suggestions=suggestions[:4],
        )

    # All mandatory rules met: classify into Fair / Good / Strong based on length & diversity.
    points = 0
    if length >= 12:
        points += 1
    if length >= 16:
        points += 2
    elif length >= 14 and unique_chars >= 10:
        points += 1
    if unique_chars >= 10:
        points += 1
    if has_rep:
        points -= 1
    if has_seq:
        points -= 1

    if points >= 3:
        return PasswordStrengthResult(score=4, label="Strong", requirements=requirements, suggestions=[])
    if points >= 1:
        return PasswordStrengthResult(
            score=3,
            label="Good",
            requirements=requirements,
            suggestions=suggestions[:2] or ["Add a few more characters to make it Strong."],
        )
    return PasswordStrengthResult(
        score=2,
        label="Fair",
        requirements=requirements,
        suggestions=suggestions[:3] or ["Use a longer passphrase with more unique characters."],
    )
