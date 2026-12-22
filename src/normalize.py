"""Field normalizers.

Every function here takes a raw string and returns a canonical form plus, where useful, a
flag describing what was wrong with the input. The flags are what the audit reports as
"format violations" -- so normalization and profiling are the same pass, not two.

Design rules for this module:
  * Pure functions. No I/O, no config, no global state. Trivially testable.
  * Never raise on bad input. Client data contains everything; a normalizer that throws
    stops a 400,000-row migration at row 12.
  * Return "" for absent values, never None, so downstream SQL sees a consistent empty.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime

# ---------------------------------------------------------------------------
# shared helpers
# ---------------------------------------------------------------------------

_WS_RE = re.compile(r"\s+")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9 ]+")


def strip_accents(value: str) -> str:
    """Fold accented characters to ASCII: 'Munoz' == 'Muñoz' for matching purposes."""
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def collapse_space(value: str) -> str:
    return _WS_RE.sub(" ", value).strip()


def basic_clean(value: object) -> str:
    """The first thing done to every incoming value.

    Handles the three most common export pathologies: None/NaN-ish placeholders, leading and
    trailing whitespace, and non-breaking spaces pasted in from a web page or Excel.
    """
    if value is None:
        return ""
    text = str(value)
    text = text.replace(" ", " ").replace("﻿", "")
    text = collapse_space(text)
    if text.lower() in _NULL_TOKENS:
        return ""
    return text


# Values that mean "empty" in real exports but are not empty strings. Seen in the wild often
# enough that treating them as data is a bug, not a nicety.
_NULL_TOKENS = frozenset(
    {
        "n/a",
        "na",
        "none",
        "null",
        "nil",
        "-",
        "--",
        ".",
        "?",
        "unknown",
        "not provided",
        "no data",
        "#n/a",
        "#value!",
        "#ref!",
        "nan",
        "tbd",
        "xxx",
    }
)


# ---------------------------------------------------------------------------
# organization / person names
# ---------------------------------------------------------------------------

# Suffixes and noise words dropped when building a *matching* key. They are kept in the
# display value -- "Acme Inc" and "Acme LLC" may or may not be the same company, which is
# exactly why that decision belongs to the scorer and not to the normalizer.
_ORG_SUFFIXES = frozenset(
    """inc inc. incorporated llc l.l.c llp lp ltd ltd. limited co co. company corp corp.
    corporation plc pllc pc pa gmbh sa nv bv ag srl pty holdings holding group enterprises
    enterprise partners partnership associates assoc trust foundation""".split()
)

_ORG_STOPWORDS = frozenset("the and of a an & at for on in".split())


def normalize_name(value: object) -> str:
    """Display form: cleaned, spacing fixed, casing left alone.

    Casing is deliberately not touched. Title-casing client data destroys 'MacDonald',
    'DBA', 'IBM' and every acronym, and a migration that mangles names is worse than one
    that leaves them ugly.
    """
    return basic_clean(value)


def name_key(value: object, drop_suffixes: bool = True) -> str:
    """Aggressive matching key: lowercase, unaccented, punctuation-free, suffixes dropped.

    'NORTHWEST TOWING AND RECOVERY INC.' -> 'northwest towing recovery'
    """
    text = strip_accents(basic_clean(value)).lower()
    text = text.replace("&", " and ")
    text = _NON_ALNUM_RE.sub(" ", text)
    tokens = [t for t in text.split() if t]
    if drop_suffixes:
        tokens = [t for t in tokens if t not in _ORG_SUFFIXES]
    tokens = [t for t in tokens if t not in _ORG_STOPWORDS]
    return " ".join(tokens)


# ---------------------------------------------------------------------------
# street addresses
# ---------------------------------------------------------------------------

_STREET_TYPES = {
    "street": "st", "st": "st", "str": "st",
    "avenue": "ave", "ave": "ave", "av": "ave",
    "boulevard": "blvd", "blvd": "blvd", "boul": "blvd",
    "road": "rd", "rd": "rd",
    "drive": "dr", "dr": "dr",
    "lane": "ln", "ln": "ln",
    "court": "ct", "ct": "ct",
    "place": "pl", "pl": "pl",
    "terrace": "ter", "ter": "ter",
    "circle": "cir", "cir": "cir",
    "parkway": "pkwy", "pkwy": "pkwy", "pky": "pkwy",
    "highway": "hwy", "hwy": "hwy",
    "square": "sq", "sq": "sq",
    "trail": "trl", "trl": "trl",
    "suite": "ste", "ste": "ste", "su": "ste",
    "apartment": "apt", "apt": "apt",
    "unit": "unit", "building": "bldg", "bldg": "bldg", "floor": "fl", "fl": "fl",
}

_DIRECTIONS = {
    "north": "n", "n": "n", "south": "s", "s": "s", "east": "e", "e": "e",
    "west": "w", "w": "w", "northeast": "ne", "ne": "ne", "northwest": "nw", "nw": "nw",
    "southeast": "se", "se": "se", "southwest": "sw", "sw": "sw",
}


def normalize_address(value: object) -> str:
    """Canonical street address for matching.

    '2643 N. Haymond Street, Suite 4' -> '2643 n haymond st ste 4'

    Deliberately not a geocoder. Standardizing abbreviations and casing catches the large
    majority of real duplicates; a geocoding pass is a separate, paid, per-client step and
    is not pretended at here.
    """
    text = strip_accents(basic_clean(value)).lower()
    text = _NON_ALNUM_RE.sub(" ", text)
    out = []
    for token in text.split():
        token = _DIRECTIONS.get(token, token)
        token = _STREET_TYPES.get(token, token)
        out.append(token)
    return " ".join(out)


# ---------------------------------------------------------------------------
# phone
# ---------------------------------------------------------------------------

_PHONE_STRIP_RE = re.compile(r"[^0-9x]+")


def normalize_phone(value: object, default_country: str = "1") -> tuple[str, str]:
    """Return (e164_ish, flag).

    Handles the six shapes every export contains: '(312) 555-0100', '312.555.0100',
    '3125550100', '+1 312 555 0100', '312-555-0100 x12', and '1-800-FLOWERS'-style junk.

    Returns E.164 when the digits support it, otherwise the digits as-found with a flag, so
    the audit can count 'unparseable' separately from 'missing'. Extensions are preserved
    after an 'x' because losing them breaks real workflows.
    """
    raw = basic_clean(value)
    if not raw:
        return "", "missing"

    lowered = raw.lower().replace("ext.", "x").replace("ext", "x").replace("#", "x")
    digits = _PHONE_STRIP_RE.sub("", lowered)

    ext = ""
    if "x" in digits:
        head, _, tail = digits.partition("x")
        digits, ext = head, _PHONE_STRIP_RE.sub("", tail)

    if not digits:
        return "", "unparseable"

    if len(digits) == 11 and digits.startswith("1"):
        core, country = digits[1:], "1"
    elif len(digits) == 10:
        core, country = digits, default_country
    else:
        # Too short, too long, or non-NANP. Keep it -- do not silently drop a phone number
        # because it is Mexican or has a typo -- but flag it for review.
        formatted = "+" + digits if len(digits) > 11 else digits
        return (formatted + ("x" + ext if ext else "")), "unexpected_length"

    formatted = f"+{country}{core}"
    if ext:
        formatted += "x" + ext

    # Placeholder is checked before NANP validity on purpose: 000-000-0000 is both, and
    # "someone typed filler into a required field" is a more actionable diagnosis for the
    # client than "the area code is invalid".
    if len(set(core)) <= 2:
        # 0000000000, 1111111111, and similar filler.
        return formatted, "placeholder"
    if core[0] in "01" or core[3] in "01":
        # NANP forbids 0/1 as the first digit of an area code or exchange.
        return formatted, "invalid_nanp"
    return formatted, "ok"


# ---------------------------------------------------------------------------
# email
# ---------------------------------------------------------------------------

# Deliberately permissive: the goal is to sort usable from unusable, not to implement
# RFC 5322. Anything this rejects genuinely will not deliver.
_EMAIL_RE = re.compile(r"^[^@\s;,]+@[^@\s;,.]+(\.[^@\s;,.]+)+$")

_ROLE_LOCALPARTS = frozenset(
    """info sales support admin office contact hello enquiries inquiries help billing
    accounts noreply no-reply donotreply postmaster webmaster team marketing""".split()
)


def normalize_email(value: object) -> tuple[str, str]:
    """Return (email, flag).

    Flags 'role' addresses separately from personal ones. That distinction matters in a CRM
    migration: 'info@' addresses are duplicated across dozens of contacts legitimately, so
    matching on them creates false merges. The dedupe scorer reads this flag.
    """
    raw = basic_clean(value).lower()
    if not raw:
        return "", "missing"

    # 'Jane Doe <jane@x.com>' and 'jane@x.com; jane2@x.com' both appear in real exports.
    if "<" in raw and ">" in raw:
        raw = raw[raw.index("<") + 1 : raw.index(">")].strip()
    for sep in (";", ",", " "):
        if sep in raw:
            raw = raw.split(sep)[0].strip()
            break

    if not _EMAIL_RE.match(raw):
        return raw, "invalid"

    local = raw.split("@", 1)[0]
    if local in _ROLE_LOCALPARTS:
        return raw, "role"
    return raw, "ok"


# ---------------------------------------------------------------------------
# state / postcode
# ---------------------------------------------------------------------------

_US_STATES = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA",
    "colorado": "CO", "connecticut": "CT", "delaware": "DE", "florida": "FL", "georgia": "GA",
    "hawaii": "HI", "idaho": "ID", "illinois": "IL", "indiana": "IN", "iowa": "IA",
    "kansas": "KS", "kentucky": "KY", "louisiana": "LA", "maine": "ME", "maryland": "MD",
    "massachusetts": "MA", "michigan": "MI", "minnesota": "MN", "mississippi": "MS",
    "missouri": "MO", "montana": "MT", "nebraska": "NE", "nevada": "NV",
    "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM", "new york": "NY",
    "north carolina": "NC", "north dakota": "ND", "ohio": "OH", "oklahoma": "OK",
    "oregon": "OR", "pennsylvania": "PA", "rhode island": "RI", "south carolina": "SC",
    "south dakota": "SD", "tennessee": "TN", "texas": "TX", "utah": "UT", "vermont": "VT",
    "virginia": "VA", "washington": "WA", "west virginia": "WV", "wisconsin": "WI",
    "wyoming": "WY", "district of columbia": "DC", "puerto rico": "PR",
}
_US_STATE_CODES = frozenset(_US_STATES.values())


def normalize_state(value: object) -> tuple[str, str]:
    """Return (two_letter_code, flag). Accepts full names, codes, and mixed casing."""
    raw = basic_clean(value)
    if not raw:
        return "", "missing"
    upper = raw.upper().replace(".", "")
    if upper in _US_STATE_CODES:
        return upper, "ok"
    mapped = _US_STATES.get(strip_accents(raw).lower())
    if mapped:
        return mapped, "expanded"
    return raw, "unrecognized"


_ZIP_RE = re.compile(r"^(\d{5})(?:-?(\d{4}))?$")


def normalize_postcode(value: object) -> tuple[str, str]:
    """Return (zip5, flag).

    Truncates ZIP+4 to five digits for blocking and restores the leading zeros Excel eats --
    '1234' from a Massachusetts record is '01234', and that single behaviour resolves a
    surprising share of "our New England records are all broken".
    """
    raw = basic_clean(value)
    if not raw:
        return "", "missing"
    compact = re.sub(r"\s+", "", raw)
    match = _ZIP_RE.match(compact)
    if match:
        return match.group(1), "ok"
    digits = re.sub(r"[^0-9]", "", compact)
    if 1 <= len(digits) <= 4 and re.search(r"[A-Za-z]", compact):
        # A Canadian or UK postcode ('H3P 3C', 'SW1A 1AA') is not a ZIP that Excel ate the
        # leading zero of; stitching its digits into '00033' would invent a US ZIP.
        return raw, "unparseable"
    if 1 <= len(digits) <= 4:
        return digits.zfill(5), "leading_zero_restored"
    if len(digits) >= 5:
        return digits[:5], "truncated"
    return raw, "unparseable"


# ---------------------------------------------------------------------------
# dates
# ---------------------------------------------------------------------------

# Order matters and is the whole ballgame for slash-separated dates. Unambiguous ISO shapes
# come first; then month-first, because the default assumption is US-style input. Setting
# dayfirst=True on the profile promotes the day-first shapes above them.
_DATE_FORMATS = (
    "%Y-%m-%d", "%Y/%m/%d", "%Y%m%d",
    "%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y",
    "%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y",
    "%d %b %Y", "%b %d %Y", "%d %B %Y", "%B %d %Y",
)

_DAYFIRST_FORMATS = ("%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y")


def normalize_date(value: object, dayfirst: bool = False) -> tuple[str, str]:
    """Return (iso_date, flag).

    The ambiguity is real and cannot be resolved by cleverness: 03/04/2026 is either 3 April
    or 4 March depending on who typed it. `dayfirst` comes from the source profile, so the
    assumption is recorded per client rather than guessed per row -- and 'ambiguous' is
    reported so the client can confirm it.
    """
    raw = basic_clean(value)
    if not raw:
        return "", "missing"

    # The whole value is tried first, so the spaced shapes ('5 Mar 2026', 'March 5, 2026')
    # can match; then its first token, which is the date part of an ISO 8601 timestamp (what
    # most APIs return) or of 'MM/DD/YYYY HH:MM'.
    whole = collapse_space(raw.replace(",", " "))
    head = raw.replace("T", " ").split(" ")[0]

    if dayfirst:
        # Promote day-first shapes ahead of the ISO-then-month-first default order.
        candidates = ["%Y-%m-%d", "%Y/%m/%d", *_DAYFIRST_FORMATS]
        candidates += [f for f in _DATE_FORMATS if f not in candidates]
    else:
        candidates = list(_DATE_FORMATS)

    parsed: date | None = None
    used = ""
    for fmt in candidates:
        for text in (whole, head):
            try:
                parsed = datetime.strptime(text, fmt).date()
                used = fmt
                break
            except ValueError:
                continue
        if parsed is not None:
            break

    if parsed is None:
        return "", "unparseable"

    flag = "ok"
    if used in ("%m/%d/%Y", "%d/%m/%Y", "%m/%d/%y", "%d/%m/%y", "%m-%d-%Y", "%d-%m-%Y") and parsed.day <= 12:
        # Both readings are valid calendar dates, so this row's interpretation rests entirely
        # on the profile's dayfirst setting. Surface the count; let the client confirm it.
        flag = "ambiguous"
    if parsed.year < 1900 or parsed.year > date.today().year + 30:
        flag = "implausible"
    return parsed.isoformat(), flag


# ---------------------------------------------------------------------------
# registry used by the loader
# ---------------------------------------------------------------------------

def normalize_field(role: str, value: object, options: dict | None = None) -> tuple[str, str]:
    """Dispatch by canonical role name. Returns (normalized, flag).

    Roles are declared in the source profile, which is how this stays free of any
    per-client logic.
    """
    options = options or {}
    if role in ("name", "org_name", "person_name", "dba"):
        return normalize_name(value), "ok" if basic_clean(value) else "missing"
    if role in ("address", "street"):
        cleaned = normalize_address(value)
        return cleaned, "ok" if cleaned else "missing"
    if role == "phone":
        return normalize_phone(value, options.get("default_country", "1"))
    if role == "email":
        return normalize_email(value)
    if role == "state":
        return normalize_state(value)
    if role in ("postcode", "zip"):
        return normalize_postcode(value)
    if role == "date":
        return normalize_date(value, options.get("dayfirst", False))
    if role == "city":
        cleaned = basic_clean(value)
        return cleaned, "ok" if cleaned else "missing"
    # Unknown roles pass through cleaned. Better to carry a field we do not understand than
    # to drop it during a migration.
    cleaned = basic_clean(value)
    return cleaned, "ok" if cleaned else "missing"
