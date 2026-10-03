"""Tests for transcriber_keyterms: the per-business Deepgram vocabulary that
helps the phone line hear provider names and service words correctly."""

from __future__ import annotations

import pytest

from app.agents.config.agent_config_service import (
    _MAX_TRANSCRIBER_KEYTERMS,
    transcriber_keyterms,
)


def test_ace_wellness_call_vocabulary() -> None:
    """Regression (2026-10-02): on a live ACE Wellness call, nova-2 heard
    "Esther Poon" as "Asset points" / "Doctor Quinn" and "consultation" as
    "How's the patient". The keyterms must carry all three."""
    keyterms = transcriber_keyterms(
        "ACE Wellness",
        ["Dr. Esther Poon", "Dr. Jules Lin"],
        ["Fertility or Pregnancy Acupuncture Consultation", "Acupuncture, New Patient"],
    )
    assert keyterms[:5] == [
        "ACE Wellness",
        "Dr. Esther Poon",
        "Esther Poon",
        "Dr. Jules Lin",
        "Jules Lin",
    ]
    assert keyterms[5:] == [
        "fertility",
        "pregnancy",
        "acupuncture",
        "consultation",
        "new",
        "patient",
    ]


@pytest.mark.parametrize(
    ("provider_name", "expected"),
    [
        ("Dr. Esther Poon", ["Dr. Esther Poon", "Esther Poon"]),
        ("Doctor Kevin Fung", ["Doctor Kevin Fung", "Kevin Fung"]),
        ("Dr Gina Gu", ["Dr Gina Gu", "Gina Gu"]),
        ("Ava Monroe, RN", ["Ava Monroe"]),
        ("Mike Patterson", ["Mike Patterson"]),
        ("Dr. Amy", ["Dr. Amy", "Amy"]),
    ],
)
def test_provider_name_forms(provider_name: str, expected: list[str]) -> None:
    """Titles add a bare-name keyterm; a credential after a comma is dropped."""
    assert transcriber_keyterms("Biz", [provider_name], []) == ["Biz", *expected]


@pytest.mark.parametrize(
    ("service_name", "expected"),
    [
        # "&" and "," split words; the hyphenated "x-rays" stays whole.
        ("New Patient Exam, X-rays & Cleaning", ["new", "patient", "exam", "x-rays", "cleaning"]),
        # Parentheses split too; "or" is a stopword.
        (
            "Chiropractic Adjustment (returning patient)",
            ["chiropractic", "adjustment", "returning", "patient"],
        ),
        (
            "Crown, Filling or Root Canal Consultation",
            ["crown", "filling", "root", "canal", "consultation"],
        ),
        # Words under three letters are dropped.
        ("AC Tune-up", ["tune-up"]),
        # Numbers, number words and time units would compete with phone
        # numbers and times the caller says.
        ("Intro Golf Lesson (60 min)", ["intro", "golf", "lesson"]),
        ("Club Fitting, One Hour", ["club", "fitting"]),
        ("2-Hour Bay Rental", ["bay", "rental"]),
    ],
)
def test_service_name_words(service_name: str, expected: list[str]) -> None:
    assert transcriber_keyterms("Biz", [], [service_name]) == ["Biz", *expected]


def test_no_providers_or_services_keeps_business_name() -> None:
    assert transcriber_keyterms("Mike's HVAC", [], []) == ["Mike's HVAC"]


def test_duplicates_dropped_case_insensitively_keeping_first() -> None:
    keyterms = transcriber_keyterms(
        "Acupuncture Clinic",
        ["Dr. Lin", "dr. lin"],
        ["Acupuncture", "Cupping or Acupuncture"],
    )
    assert keyterms == ["Acupuncture Clinic", "Dr. Lin", "Lin", "acupuncture", "cupping"]


def test_capped_with_business_and_providers_first() -> None:
    # Letter-only unique words ("serviceaa", "serviceab", ...): digits are skipped.
    letters = "abcdefghijklmnopqrstuvwxyz"
    services = [f"service{first}{second}" for first in letters for second in letters][
        : _MAX_TRANSCRIBER_KEYTERMS * 2
    ]
    keyterms = transcriber_keyterms("Biz", ["Dr. Esther Poon"], services)
    assert len(keyterms) == _MAX_TRANSCRIBER_KEYTERMS
    assert keyterms[:3] == ["Biz", "Dr. Esther Poon", "Esther Poon"]
