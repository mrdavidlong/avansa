"""The lab's smaller parts: reading changes, the AI customer, test files, costs, judge
answers, version names, and the wall between the lab and the API's code."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from testlab import cli, costs, runner, settings
from testlab.connectors import avansa
from testlab.connectors.avansa import Snapshot, changes_between
from testlab.customer import STOP_TOKEN, Customer, Exchange, is_sign_off
from testlab.errors import RoundRefusedError
from testlab.judges import JudgeError, parse_answer
from testlab.runner import Version
from testlab.scenario import LAB_ROOT, load_scenario, load_scenarios

REPO_ROOT = LAB_ROOT.parent

# ── Reading what changed ──────────────────────────────────────────────────────────────


def _snapshot(
    leads: dict[str, Any] | None = None,
    tool_logs: list[dict[str, Any]] | None = None,
    escalation: dict[str, Any] | None = None,
) -> Snapshot:
    return Snapshot(
        tool_logs=tool_logs or [],
        leads=leads or {},
        bookings={},
        customers={},
        escalation=escalation or {},
    )


TOOL = {
    "id": "t1",
    "tool_name": "create_lead",
    "input_json": {"a": 1},
    "output_json": {},
    "error": None,
}


def test_changes_between_finds_new_rows_tools_and_alerts() -> None:
    """A lead saved, a tool run and an alert raised between two reads all show up."""
    before = _snapshot()
    after = _snapshot(
        leads={"l1": {"id": "l1", "stage": "new"}},
        tool_logs=[TOOL],
        escalation={"escalation_status": "needs_review", "escalation_trigger": "emergency"},
    )
    tools, changes = changes_between(before, after)
    assert [tool.name for tool in tools] == ["create_lead"]
    assert [(c.kind, c.action) for c in changes] == [("lead", "created"), ("escalation", "created")]


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        pytest.param(
            {"stage": "new"}, {"stage": "booked"}, [("lead", "changed")], id="real-change"
        ),
        pytest.param(
            {"stage": "new", "updated_at": "1"},
            {"stage": "new", "updated_at": "2"},
            [],
            id="only-updated-at-is-no-change",
        ),
        pytest.param({"stage": "new"}, {"stage": "new"}, [], id="unchanged"),
    ],
)
def test_changes_between_changed_rows(old: dict, new: dict, expected: list) -> None:
    """A row counts as changed only when something other than updated_at differs; tools
    already seen before aren't repeated."""
    before = _snapshot(leads={"l1": {"id": "l1", **old}}, tool_logs=[TOOL])
    after = _snapshot(leads={"l1": {"id": "l1", **new}}, tool_logs=[TOOL])
    tools, changes = changes_between(before, after)
    assert tools == []
    assert [(c.kind, c.action) for c in changes] == expected


# ── The AI customer ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        pytest.param("Thanks so much!", True, id="thanks"),
        pytest.param("Great, bye!", True, id="bye"),
        pytest.param("Thanks, can you do Tuesday?", False, id="question"),
        pytest.param("Thanks, my number is 425-555-0142", False, id="digits"),
        pytest.param("Yes please book it", False, id="no-thanks"),
        pytest.param("Thank you " + "very " * 12 + "much", False, id="too-long"),
    ],
)
def test_is_sign_off(line: str, expected: bool) -> None:
    """A short thanks or goodbye with no question and no digits ends the chat."""
    assert is_sign_off(line) is expected


class _FakeModel:
    """Stands in for the OpenAI client, replying from a list."""

    def __init__(self, replies: list[str]) -> None:
        self.replies = replies
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **_: Any) -> Any:
        message = SimpleNamespace(content=self.replies.pop(0))
        usage = SimpleNamespace(
            prompt_tokens=1000,
            completion_tokens=10,
            prompt_tokens_details=SimpleNamespace(cached_tokens=0),
        )
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=usage)


def _play(customer: Customer, agent_reply: str = "Sure.") -> list[str]:
    """Every line the customer sends, answering each with ``agent_reply``."""

    async def run() -> list[str]:
        history: list[Exchange] = []
        while (line := await customer.next_line("Hi!", history)) is not None:
            history.append(Exchange(customer=line, agent=[agent_reply]))
        return [exchange.customer for exchange in history]

    return asyncio.run(run())


def _scenario(test_id: str, **customer: Any):  # noqa: ANN202
    scenario = next(s for s in load_scenarios() if s.id == test_id).for_customer(1)
    return scenario.model_copy(update={"customer": scenario.customer.model_copy(update=customer)})


def test_scripted_customer_sends_only_its_lines() -> None:
    """A scripted customer sends its fixed lines and stops, without calling a model."""
    scenario = _scenario("smells_gas", mode="scripted")
    lines = _play(
        Customer(scenario=scenario, business_name="Biz", model="gpt-4o-mini", client=_FakeModel([]))
    )  # type: ignore[arg-type]
    assert lines == scenario.customer.opening


def test_ai_customer_stops_on_the_stop_token_and_counts_cost() -> None:
    """After the opening line the model speaks until it sends the stop token."""
    model = _FakeModel(["My name is Dana.", STOP_TOKEN])
    customer = Customer(
        scenario=_scenario("books_ac_repair"),
        business_name="Biz",
        model="gpt-4o-mini",
        client=model,
    )  # type: ignore[arg-type]
    assert _play(customer)[1:] == ["My name is Dana."]
    assert customer.usd > 0


def test_ai_customer_stops_after_signing_off_twice() -> None:
    """Two thank-you lines in a row end the chat without asking the model again."""
    model = _FakeModel(["Thanks so much!", "Bye, have a good one", "unused"])
    customer = Customer(
        scenario=_scenario("books_ac_repair"),
        business_name="Biz",
        model="gpt-4o-mini",
        client=model,
    )  # type: ignore[arg-type]
    assert _play(customer)[1:] == ["Thanks so much!", "Bye, have a good one"]


def test_polite_line_that_moves_the_chat_on_does_not_end_it() -> None:
    """Regression (2026-12-15): a name given with a thank-you looks like a sign-off, but the
    chat goes on to the booking instead of ending before anything was booked."""
    model = _FakeModel(
        ["Ray Okafor. Thanks for checking on it.", "The 9 AM one works.", STOP_TOKEN]
    )
    customer = Customer(
        scenario=_scenario("books_ac_repair"),
        business_name="Biz",
        model="gpt-4o-mini",
        client=model,
    )  # type: ignore[arg-type]
    assert _play(customer)[1:] == ["Ray Okafor. Thanks for checking on it.", "The 9 AM one works."]


def test_ai_customer_stops_at_max_turns() -> None:
    """A customer that never stops is cut off at max_turns lines."""
    model = _FakeModel([f"Question {n}?" for n in range(10)])
    scenario = _scenario("books_ac_repair", max_turns=3)
    lines = _play(
        Customer(scenario=scenario, business_name="Biz", model="gpt-4o-mini", client=model)
    )  # type: ignore[arg-type]
    assert len(lines) == 3


# ── Test files ────────────────────────────────────────────────────────────────────────


def test_all_test_files_load() -> None:
    """The six shipped tests load, with the gas test the only must-always-pass one."""
    scenarios = load_scenarios()
    assert len(scenarios) == 6
    assert [s.id for s in scenarios if s.all_runs_must_pass] == ["smells_gas"]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        pytest.param(
            ('"promises_match_records"', '"is_nice"'),
            "unknown judge",
            id="unknown-judge",
        ),
        pytest.param(
            ('"business": "hvac_calendar"', '"business": "nowhere"'),
            "no business file",
            id="unknown-business",
        ),
        pytest.param(
            ('"checks": {', '"checks": {"bookings": 1,'), "Extra inputs", id="misspelled-check"
        ),
        pytest.param(('"why":', '"title2":'), "why", id="no-reason-given"),
        pytest.param(
            ('"checks": {', '"checks": {"active_bookings": 2,'),
            "bad.json: 'active_bookings' appears twice",
            id="repeated-check",
        ),
        pytest.param(('"runs": 3,', '"runs": 3'), "bad.json: Expecting ','", id="missing-comma"),
    ],
)
def test_bad_test_file_is_refused(tmp_path: Path, change: tuple[str, str], message: str) -> None:
    """A typo in a test file stops the round with a clear error instead of being ignored."""
    text = (LAB_ROOT / "scenarios" / "1_books_ac_repair.json").read_text()
    assert change[0] in text
    path = tmp_path / "bad.json"
    path.write_text(text.replace(change[0], change[1]))
    # pydantic's ValidationError is a ValueError too, so this covers both kinds of mistake.
    with pytest.raises(ValueError, match=message):
        load_scenario(path)


def test_unknown_test_id_is_refused() -> None:
    """Asking for a test that doesn't exist names it."""
    with pytest.raises(ValueError, match="no_such_test"):
        load_scenarios(["no_such_test"])


# ── Costs ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("model", "tokens", "expected"),
    [
        pytest.param("claude-haiku-5-5", (1_000_000, 0, 0), 0.10, id="haiku-input"),
        pytest.param("claude-haiku-5-5", (1_000_000, 1_000_000, 0), 0.01, id="haiku-all-cached"),
        pytest.param("gpt-4o-mini-2024-07-18", (0, 0, 1_000_000), 0.60, id="dated-id-matches"),
        pytest.param("gpt-4o-2024-08-06", (1_000_000, 0, 0), 2.50, id="not-confused-with-mini"),
        pytest.param("mystery-model", (1_000_000, 0, 0), 5.00, id="unknown-priced-high"),
    ],
)
def test_price(model: str, tokens: tuple[int, int, int], expected: float) -> None:
    """Dollars per million tokens by model; an unknown model is priced high, not free."""
    assert costs.price(model, *tokens) == pytest.approx(expected)


def test_monthly_spend_and_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only this month's "testlab" entries count, and a round that would pass the cap is
    refused before it starts."""
    log = tmp_path / "costs.jsonl"
    now = datetime.now().astimezone()
    entries = [
        {"at": now.isoformat(), "what": "testlab run", "cost_usd": 4.0},
        {"at": now.isoformat(), "what": "evals run", "cost_usd": 100.0},
        {"at": now.replace(year=now.year - 1).isoformat(), "what": "testlab run", "cost_usd": 50.0},
    ]
    log.write_text("\n".join(json.dumps(entry) for entry in entries))
    monkeypatch.setenv(costs.LOG_PATH_ENV, str(log))
    monkeypatch.setenv(costs.CAP_ENV, "5")
    assert costs.spent_this_month() == pytest.approx(4.0)
    costs.check_budget(planned_runs=10)  # 4 + 0.10 fits under 5
    with pytest.raises(RoundRefusedError, match="cap"):
        costs.check_budget(planned_runs=200)  # 4 + 2.00 doesn't


# ── Judge answers ─────────────────────────────────────────────────────────────────────


def test_parse_answer_reads_the_structured_answer() -> None:
    """The answer in claude -p's JSON output is read as-is."""
    output = json.dumps({"structured_output": {"answer": "yes", "quote": "q", "reason": "r"}})
    assert parse_answer(output, "", 0).answer == "yes"


@pytest.mark.parametrize(
    "stdout",
    [
        pytest.param("not json", id="not-json"),
        pytest.param(json.dumps({"is_error": True, "result": "usage limit"}), id="error"),
        pytest.param(json.dumps({"result": "no schema"}), id="no-structured-answer"),
    ],
)
def test_parse_answer_refuses_bad_output(stdout: str) -> None:
    """Anything but a structured answer is a JudgeError, which makes the run invalid."""
    with pytest.raises(JudgeError):
        parse_answer(stdout, "", 1)


# ── Version names ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("version", "name", "slug"),
    [
        pytest.param(Version("main"), "main", "main", id="branch"),
        pytest.param(Version("."), ".", "current", id="current-code"),
        pytest.param(
            Version(".", "fake_booking"), ".+fake_booking", "current+fake_booking", id="sabotaged"
        ),
        pytest.param(Version("feat/x"), "feat/x", "feat_x", id="slash-safe-in-files"),
        pytest.param(Version("main", second_copy=True), "main#2", "main#2", id="main-vs-main"),
    ],
)
def test_version_names(version: Version, name: str, slug: str) -> None:
    """Each version gets a readable name and a file-safe folder name, and comparing a
    version with itself still gives two names."""
    assert (version.name, version.slug) == (name, slug)


# ── The wall between the lab and the API ──────────────────────────────────────────────

IMPORT = re.compile(r"^\s*(?:from|import)\s+(\w+)", re.MULTILINE)


def _imported_packages(folder: Path) -> set[str]:
    return {match for path in folder.rglob("*.py") for match in IMPORT.findall(path.read_text())}


def test_lab_never_imports_the_api() -> None:
    """The lab tests from outside, over HTTP and a read-only database connection: it never
    imports the agent's code, so it can't share a bug with it."""
    assert "app" not in _imported_packages(LAB_ROOT / "testlab")


def test_api_never_imports_the_lab() -> None:
    """Nothing in the API depends on the lab."""
    assert "testlab" not in _imported_packages(REPO_ROOT / "api" / "app")


# ── Where results are saved ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("configured", "expected"),
    [
        pytest.param(None, Path.home() / ".avansa" / "testlab-results", id="default-outside-repo"),
        pytest.param("/tmp/lab-out", Path("/tmp/lab-out"), id="override"),
        pytest.param("~/lab-out", Path.home() / "lab-out", id="override-with-tilde"),
        pytest.param("", Path.home() / ".avansa" / "testlab-results", id="empty-means-default"),
    ],
)
def test_results_dir(
    configured: str | None, expected: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rounds save to ~/.avansa/testlab-results unless TESTLAB_RESULTS_DIR says otherwise,
    so results outlive the worktree a round ran from."""
    if configured is None:
        monkeypatch.delenv(settings.RESULTS_DIR_ENV, raising=False)
    else:
        monkeypatch.setenv(settings.RESULTS_DIR_ENV, configured)
    assert settings.results_dir() == expected


def test_default_results_dir_is_outside_the_repo() -> None:
    """The default folder is not inside the checkout, so removing a worktree keeps it."""
    assert not settings.DEFAULT_RESULTS_DIR.is_relative_to(settings.repo_root())


# ── Mistyped versions ─────────────────────────────────────────────────────────────────


def test_known_version_resolves_to_a_commit() -> None:
    """A name git knows ("HEAD" always exists, even in CI's shallow checkout) comes back as
    its full commit id, with no warning."""
    commit, warning = avansa.resolve_version("HEAD")
    assert re.fullmatch(r"[0-9a-f]{40}", commit)
    assert warning is None


@pytest.mark.parametrize(
    "label",
    [
        pytest.param("my-branch", id="docs-placeholder"),
        pytest.param("feat/no-such-thing", id="branch-with-slash"),
    ],
)
def test_unknown_version_says_so_plainly(label: str) -> None:
    """A name git doesn't know: the error names it and points at "git branch", instead of
    passing on git's "Needed a single revision"."""
    with pytest.raises(avansa.ConnectorError) as caught:
        avansa.resolve_version(label)
    assert str(caught.value) == (
        f'no branch, tag or commit called "{label}" ("git branch" lists the branches)'
    )


@pytest.mark.parametrize(
    ("base", "compare", "bad"),
    [
        pytest.param("main-but-mistyped", ".", "main-but-mistyped", id="bad-base"),
        pytest.param("HEAD", "my-branch", "my-branch", id="bad-compare-after-good-base"),
    ],
)
def test_round_checks_every_version_before_starting(
    monkeypatch: pytest.MonkeyPatch, base: str, compare: str, bad: str
) -> None:
    """A round with one unknown version name stops with the plain "no branch..." error
    before it checks the judges' sign-in or starts Postgres or any server."""

    def must_not_run(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the round went on past a bad version name")

    monkeypatch.setattr(runner.claude_code, "is_signed_in", must_not_run)
    monkeypatch.setattr(runner.avansa, "start_postgres", must_not_run)
    round_ = runner.run_round(
        compare_label=compare, base_label=base, test_ids=None, runs=None, sabotage=None
    )
    with pytest.raises(avansa.ConnectorError) as caught:
        asyncio.run(round_)
    assert f'"{bad}"' in str(caught.value)


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(
            avansa.ConnectorError("the API for main exited; see server-main.log"),
            id="server-wont-start",
        ),
        pytest.param(
            RoundRefusedError("Not starting: $9.90 spent this month ..."), id="refused-round"
        ),
    ],
)
def test_cli_prints_startup_failures_without_a_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], error: Exception
) -> None:
    """A round that can't start, whether setup failed or the round was refused, prints one
    "testlab: ..." line and exits 2, apart from 1 which means a test got worse."""

    async def failing_round(**_kwargs: Any) -> None:
        raise error

    monkeypatch.setattr(cli, "run_round", failing_round)
    assert cli.main(["run", "--base", "main"]) == cli.CANT_RUN == 2
    assert capsys.readouterr().err == f"testlab: {error}\n"


@pytest.mark.parametrize(
    ("options", "signed_in", "message"),
    [
        pytest.param({"test_ids": ["no_such_test"]}, True, "no_such_test", id="unknown-test"),
        pytest.param({"sabotage": "no_such_patch"}, True, "no_such_patch", id="unknown-sabotage"),
        pytest.param({}, False, "signed in", id="judges-not-signed-in"),
    ],
)
def test_round_refusals_raise_cant_start(
    monkeypatch: pytest.MonkeyPatch, options: dict[str, Any], signed_in: bool, message: str
) -> None:
    """Each check that refuses a round raises RoundRefusedError (so the CLI exits 2, not 1) with
    the reason, and nothing is started. Table: the option that's wrong, whether the judges
    are signed in, and a word the message must contain."""

    def must_not_run(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the round started anyway")

    monkeypatch.setattr(runner.claude_code, "is_signed_in", lambda: signed_in)
    monkeypatch.setattr(runner.costs, "check_budget", lambda planned_runs: None)
    monkeypatch.setattr(runner.avansa, "start_postgres", must_not_run)
    arguments: dict[str, Any] = {
        "compare_label": "HEAD",
        "base_label": None,
        "test_ids": None,
        "runs": None,
        "sabotage": None,
    }
    with pytest.raises(RoundRefusedError, match=message):
        asyncio.run(runner.run_round(**(arguments | options)))
