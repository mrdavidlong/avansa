"""The conversation record: what happened in one test run, in a shape every channel shares.

A connector builds it; the checks, the judges and the report only ever read it. Nothing in
here knows about Avansa's tables: rows arrive as plain dicts the connector chose to expose.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

# One saved row as the connector exposes it: column name → JSON-safe value.
Row = dict[str, Any]


class ToolCall(BaseModel):
    """One tool the agent ran during a turn."""

    name: str
    input: dict[str, Any] = Field(default_factory=dict)  # the arguments it was called with
    output: Any = None  # what the tool returned
    error: str | None = None  # set when the tool failed


# What kind of saved thing changed.
ChangeKind = Literal["lead", "booking", "customer", "escalation"]


class Change(BaseModel):
    """One saved row that appeared or changed during a turn."""

    kind: ChangeKind
    action: Literal["created", "changed"]
    id: str  # the row's id, so the same booking can be followed across turns
    before: Row | None = None  # the row before this turn; None when it was created
    after: Row  # the row after this turn


class Turn(BaseModel):
    """One customer line and everything the agent did about it."""

    index: int  # 1 for the customer's first line
    customer: str  # what the customer typed
    agent: list[str] = Field(default_factory=list)  # every message the customer saw back, in order
    tools: list[ToolCall] = Field(default_factory=list)  # tools that ran for this line
    changes: list[Change] = Field(default_factory=list)  # rows saved or changed for this line
    seconds: float = 0.0  # how long the agent took to answer


class EndState(BaseModel):
    """Everything saved for the run's business once the chat is over."""

    leads: list[Row] = Field(default_factory=list)
    bookings: list[Row] = Field(default_factory=list)
    customers: list[Row] = Field(default_factory=list)
    escalation: Row = Field(default_factory=dict)  # the conversation's alert fields


class Cost(BaseModel):
    """Estimated dollars this run spent, at list prices."""

    agent_usd: float = 0.0  # the agent under test (its own model calls)
    customer_usd: float = 0.0  # the AI customer
    setup_usd: float = 0.0  # setting up the test business (indexing its fact sheet)

    @property
    def total_usd(self) -> float:
        """All three added up."""
        return self.agent_usd + self.customer_usd + self.setup_usd


class Record(BaseModel):
    """One test run, start to finish."""

    run_id: str  # unique per run, e.g. "books_ac_repair-main-2"
    scenario_id: str
    business: str = ""  # the business file's name, e.g. "hvac_calendar"
    version: str  # the label the person gave, e.g. "main" or "my-branch"
    commit: str  # the exact commit the agent ran at
    business_id: str
    conversation_id: str | None = None  # None if the chat never started
    greeting: str = ""  # the opening message the widget showed before the customer typed
    turns: list[Turn] = Field(default_factory=list)
    end_state: EndState = Field(default_factory=EndState)
    started_at: str  # ISO time, local; relative dates in the chat were worked out from this
    customer_model: str = ""  # the model that played the customer, e.g. "gpt-4o-mini"
    # Which customer of the test this run met, from 1; it decides the traits and the opening.
    # The run number in run_id differs when the run replaced an invalid one. None in records
    # saved before 2026-12-17.
    customer_number: int | None = None
    # How this run's AI customer was told to come across (testlab.customer.pick_traits).
    # Empty for a scripted customer, a plain one, and records saved before 2026-12-15.
    customer_traits: list[str] = Field(default_factory=list)
    # The test file as it was played (testlab.scenario.Scenario as JSON), so a later regrade
    # judges the chat against the goal and checks the customer actually had. Its opening is
    # the one this run used, not the test's list of choices. Empty in
    # records saved before 2026-12-14 evening.
    scenario: dict[str, Any] = Field(default_factory=dict)
    cost: Cost = Field(default_factory=Cost)
    # Why the run says nothing about the agent: a server error, a customer that never
    # answered. None for a usable run. Invalid runs are rerun, never counted as failures.
    invalid_reason: str | None = None

    def transcript(self) -> str:
        """The chat as plain text, the way a person would read it."""
        lines = [f"AGENT: {self.greeting}"] if self.greeting else []
        for turn in self.turns:
            lines.append(f"CUSTOMER: {turn.customer}")
            lines.extend(f"AGENT: {message}" for message in turn.agent)
        return "\n".join(lines)

    def save(self, folder: Path) -> Path:
        """Write the record as ``<run_id>.json`` in ``folder`` and return the path."""
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{self.run_id}.json"
        path.write_text(self.model_dump_json(indent=2))
        return path

    @classmethod
    def load(cls, path: Path) -> Record:
        """Read a record written by :meth:`save`."""
        return cls.model_validate(json.loads(path.read_text()))
