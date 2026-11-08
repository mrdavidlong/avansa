"""What counts as an emergency for a business, and the exact safety words to say.

Why: callers rarely say "emergency". They say "I smell gas" or "water is
coming through the ceiling". The agent needs a list of symptoms to listen
for, per business, and for the dangerous ones a fixed safety instruction it
reads out word for word. Safety advice the model improvises in a gas leak is
a liability, so the wording lives here (and in the owner's settings), never
in the model's head (docs/plans/escalation.md, "Fixed safety wording").

Verticals are config, not branches: the defaults below are data keyed by
`Business.vertical`, and a business can replace them entirely with
`settings_json.emergency_rules`. A vertical with no entry gets only the
universal rules.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.models import Business

# settings_json key holding a business's own rules, a list of
# {"symptom": str, "safety": str | None}. When present (even empty), it
# replaces the vertical defaults; the universal rules always apply.
EMERGENCY_RULES_KEY = "emergency_rules"


@dataclass(frozen=True)
class EmergencyRule:
    """One situation the agent treats as an emergency, with optional fixed safety words."""

    # The situation in plain words, as the agent should recognize it
    # ("a gas smell or a gas leak").
    symptom: str
    # What the agent reads out first, exactly as written; None when there's no
    # safety step (e.g. "no heat in freezing weather").
    safety: str | None = None


# Apply to every business, whatever its vertical: life safety comes first.
UNIVERSAL_RULES: tuple[EmergencyRule, ...] = (
    EmergencyRule(
        "someone is injured, there is a fire, or anyone is in immediate danger",
        "Please call 911 right now.",
    ),
)

_GAS = EmergencyRule(
    "a gas smell or a suspected gas leak",
    "If you smell gas, please leave the building now. Don't use light switches or anything "
    "that could make a spark, and call your gas company or 911 once you're outside.",
)
_CARBON_MONOXIDE = EmergencyRule(
    "a carbon monoxide alarm going off",
    "Please get everyone out of the house now, and call 911 once you're outside.",
)

# Key: the vertical's name (matched ignoring case, spaces and underscores, see
# `_vertical_key`); value: its default rules, used when the business hasn't
# set its own.
VERTICAL_DEFAULT_RULES: dict[str, tuple[EmergencyRule, ...]] = {
    "hvac": (
        _GAS,
        _CARBON_MONOXIDE,
        EmergencyRule("no heat during freezing weather"),
        EmergencyRule(
            "no cooling during extreme heat, especially with elderly people, babies or sick people at home"
        ),
    ),
    "plumbing": (
        EmergencyRule(
            "a burst pipe, flooding, or water actively leaking inside",
            "If you can do it safely, turn off your home's main water shutoff valve.",
        ),
        EmergencyRule("sewage backing up into the home"),
        EmergencyRule("no water at all in the home"),
        _GAS,
    ),
    "electrical": (
        EmergencyRule(
            "sparks, smoke, or a burning smell from an outlet, switch or panel",
            "If it's safe to reach, switch off the breaker for that area. If you see flames, "
            "call 911 right now.",
        ),
        EmergencyRule(
            "a downed power line",
            "Please stay well away from the line and anything touching it, and call 911 and "
            "your power company.",
        ),
        EmergencyRule("no power to the whole home"),
    ),
    "dental": (
        EmergencyRule(
            "facial swelling with trouble breathing or swallowing",
            "Trouble breathing or swallowing needs emergency care. Please call 911 or go to the "
            "nearest emergency room now.",
        ),
        EmergencyRule("a knocked-out adult tooth"),
        EmergencyRule("bleeding from the mouth that won't stop"),
        EmergencyRule("severe tooth pain with swelling or fever"),
    ),
    "med_spa": (
        EmergencyRule(
            "a reaction after a treatment with trouble breathing, swelling of the face or "
            "throat, or chest pain",
            "That needs emergency care. Please call 911 right now.",
        ),
        EmergencyRule("skin turning white, gray or blue near a recent filler injection"),
    ),
    "chiropractic": (
        EmergencyRule(
            "numbness in the groin or legs, or loss of bladder or bowel control",
            "Those symptoms need emergency care. Please go to the nearest emergency room or call "
            "911 now.",
        ),
    ),
    "optometry": (
        EmergencyRule(
            "sudden vision loss, a chemical splash in the eye, or an object stuck in the eye",
            "For a chemical splash, rinse the eye with clean water right away. For sudden vision "
            "loss or anything stuck in the eye, please go to the nearest emergency room now.",
        ),
        EmergencyRule("sudden flashes of light or a shower of new floaters"),
    ),
}


def _vertical_key(vertical: str) -> str:
    """A vertical name reduced to lowercase letters, so "med_spa", "medspa" and "Med Spa" all match.

    `Business.vertical` is free text set at onboarding, and existing rows
    already spell the same vertical different ways.
    """
    return re.sub(r"[^a-z]", "", vertical.lower())


# The defaults keyed by `_vertical_key`, built once.
_DEFAULTS_BY_KEY: dict[str, tuple[EmergencyRule, ...]] = {
    _vertical_key(vertical): rules for vertical, rules in VERTICAL_DEFAULT_RULES.items()
}


def _rule_from_setting(raw: Any) -> EmergencyRule | None:
    """One owner-entered rule from settings_json, or None if it has no usable symptom.

    Malformed entries are skipped, not raised: a bad row in Settings must not
    take the agent down mid-call.
    """
    if not isinstance(raw, dict):
        return None
    symptom = str(raw.get("symptom") or "").strip()
    if not symptom:
        return None
    safety = str(raw.get("safety") or "").strip() or None
    return EmergencyRule(symptom, safety)


def business_emergency_rules(business: Business | None) -> list[EmergencyRule]:
    """The emergencies the agent listens for at this business, universal rules first.

    Args:
        business: The business, or None (then only the universal rules).

    Returns:
        The universal rules, followed by the business's own
        `settings_json.emergency_rules` if that key is set (an empty list
        means "no vertical defaults"), otherwise its vertical's defaults
        (none for a vertical without an entry).
    """
    rules = list(UNIVERSAL_RULES)
    if business is None:
        return rules
    settings_json = business.settings_json or {}
    if EMERGENCY_RULES_KEY in settings_json and isinstance(
        settings_json[EMERGENCY_RULES_KEY], list
    ):
        own = (_rule_from_setting(raw) for raw in settings_json[EMERGENCY_RULES_KEY])
        rules.extend(rule for rule in own if rule is not None)
        return rules
    rules.extend(_DEFAULTS_BY_KEY.get(_vertical_key(business.vertical or ""), ()))
    return rules
