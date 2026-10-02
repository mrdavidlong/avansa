"""Phone-number validation shared by every agent tool that saves or texts a number.

The model passes whatever the customer said, which isn't always a number:
"this number", "same one", or a mangled 9-digit transcription all reached the
customers table before this existed. Tools run every phone argument through
``resolve_customer_phone`` so only a real, normalized number is stored, and a
caller who points at their own line ("this number") gets the caller-ID number
the server received from Vapi rather than the literal words.
"""

from __future__ import annotations

import re

from app.agents.context import current_caller_number

# E.164 after normalization: "+", a country code starting 1-9, 8-15 digits total.
_E164_RE = re.compile(r"^\+[1-9]\d{7,14}$")
# US/Canada (NANP) national number: 10 digits, area code can't start with 0 or 1.
# The exchange (next three digits) isn't checked: real exchanges can't start
# with 0/1 either, but test numbers like 206-123-4578 do, and rejecting them
# would break founder testing for no safety gain.
_NANP_RE = re.compile(r"^[2-9]\d{9}$")

# Returned to the model when it passed something that isn't a usable number.
INVALID_PHONE_MESSAGE = (
    "Nothing was saved: that isn't a complete phone number. Ask the customer for "
    "it again, politely and without saying it was invalid. For example: \"Sorry, "
    "I didn't catch the full number. Could you give me your 10-digit phone "
    "number?\" On a phone call, you can instead offer the number they're calling "
    "from. Then call this tool again with the number."
)


def normalize_phone(raw: str | None) -> str | None:
    """Normalize a phone number to E.164, or return None if it isn't one.

    Stricter than ``app.services.sms.normalize_e164`` on purpose: that helper
    turns any 8-15 digits into "+<digits>", which would accept a 9-digit
    mis-transcription as an international number. Here, a number without a
    leading "+" must be a valid 10-digit US/Canada number (optionally prefixed
    with 1). An explicit "+" number is accepted as international E.164.

    Args:
        raw: The number as the customer gave it, in any format
            ("(206) 555-0123", "206.555.0123", "+1 206 555 0123").

    Returns:
        The E.164 form (e.g. "+12065550123"), or None for empty input, words,
        or a digit string that isn't a plausible number.
    """
    if not raw:
        return None
    text = raw.strip()
    digits = re.sub(r"\D", "", text)
    if text.startswith("+"):
        candidate = f"+{digits}"
        if candidate.startswith("+1"):
            # +1 numbers must still be valid NANP numbers.
            return candidate if _NANP_RE.match(candidate[2:]) else None
        return candidate if _E164_RE.match(candidate) else None
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return f"+1{digits}" if _NANP_RE.match(digits) else None


def resolve_customer_phone(raw: str | None) -> str | None:
    """Turn the model's phone argument into a number that's safe to store.

    Order of preference:
      1. The number the customer gave, if it normalizes.
      2. On a phone call, if the model passed something that isn't a number
         ("this number", "the one I'm calling from"), the caller-ID number.
         The model can't read caller ID; it comes from the Vapi webhook
         (``current_caller_number``), so it can't be spoofed by the prompt.
      3. None, and the tool asks the model to collect a number.

    Empty input deliberately does NOT fall back to caller ID: tools treat an
    empty phone as "not collected yet" (e.g. handoff_to_human asks for a
    callback number), and silently filling it in would skip that question.

    Args:
        raw: The phone argument exactly as the model passed it.

    Returns:
        An E.164 number, or None when there's nothing usable.
    """
    normalized = normalize_phone(raw)
    if normalized:
        return normalized
    if raw and raw.strip():
        return normalize_phone(current_caller_number.get())
    return None


def phone_match_variants(e164: str) -> list[str]:
    """Return the stored forms a customer's number may have, for lookups.

    Numbers saved before validation existed are stored as the raw text the
    model passed: mostly "2065550123", some "+12065550123", and formatted ones
    like "206-555-0123". Matching every common form keeps a returning customer
    on one record whichever way their number was saved. Once stored numbers
    are normalized to E.164 (a one-off data cleanup), only the first form can
    occur, and the rest simply never match.

    Args:
        e164: A number already normalized by ``normalize_phone``.

    Returns:
        The E.164 form plus, for +1 numbers, the common US written forms.
    """
    if not (e164.startswith("+1") and len(e164) == 12):
        return [e164]
    national = e164[2:]
    area, exchange, line = national[:3], national[3:6], national[6:]
    return [
        e164,
        national,
        f"1{national}",
        f"{area}-{exchange}-{line}",
        f"({area}) {exchange}-{line}",
        f"{area}.{exchange}.{line}",
    ]
