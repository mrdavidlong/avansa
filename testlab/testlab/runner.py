"""One round: start each version, play every test against it, grade, compare.

A round on two versions (``--base main --compare my-branch``) shares one private Postgres;
each version gets its own API server and database, and every run its own new business.
Chats run several at a time per server, judges five at a time.
"""

from __future__ import annotations

import asyncio
import json
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import asyncpg
import httpx
import openai

from testlab import claude_code, costs, judges
from testlab.connectors import avansa
from testlab.customer import CUSTOMER_MODEL, Customer, Exchange, pick_traits, uses_claude_code
from testlab.errors import RoundRefusedError
from testlab.judges import Answer
from testlab.record import Record, Turn
from testlab.scenario import LAB_ROOT, Scenario, business_file, load_scenarios
from testlab.settings import results_dir
from testlab.verdict import (
    EXTRA_RUNS_ON_SMALL_DROP,
    Comparison,
    PassRate,
    RunVerdict,
    compare,
    grade_run,
    single_version_status,
    tally,
)

SABOTAGE_DIR = LAB_ROOT / "sabotage"
CHATS_AT_ONCE_PER_SERVER = 4
JUDGES_AT_ONCE = 5  # each answer takes about 30 s on the subscription
# An invalid run is replaced, up to this many extra tries per test and version.
MAX_REPLACEMENT_RUNS = 3
# A run stuck longer than this (a hung model call) is stopped and counted invalid.
RUN_TIMEOUT_S = 600


@dataclass
class Version:
    """One version of the agent in a round."""

    label: str  # what the person typed: a branch, tag, commit, or "." for the current code
    sabotage: str | None = None  # a patch name in sabotage/, to break the agent on purpose
    second_copy: bool = False  # the same code as the base, run again (the main-vs-main check)

    @property
    def name(self) -> str:
        """How the version is shown and filed, e.g. "main", "main#2" or ".+fake_booking"."""
        sabotage = f"+{self.sabotage}" if self.sabotage else ""
        return self.label + sabotage + ("#2" if self.second_copy else "")

    @property
    def slug(self) -> str:
        """``name`` made safe for a file name ("." becomes "current")."""
        if self.label == ".":
            return "current" + self.name.removeprefix(".")
        return self.name.replace("/", "_")


@dataclass
class TestOutcome:
    """One test across the round's versions."""

    scenario: Scenario
    results: dict[str, PassRate]  # version name → its pass rate
    status: Comparison  # the newest version against the base (or alone)
    extended: bool = False  # the extra runs for a small drop were done


@dataclass
class Round:
    """Everything a round produced."""

    versions: list[Version]
    commits: dict[str, str]  # version name → the commit it ran at
    outcomes: list[TestOutcome]
    verdicts: list[RunVerdict]
    records: dict[str, Record]  # run id → its record
    folder: Path  # where the records, summary and report were written
    cost_usd: float
    minutes: float
    customer_model: str = CUSTOMER_MODEL  # who played the customer
    judge_model: str = judges.JUDGE_MODEL  # who answered the judge questions
    timings: dict[str, dict[str, float]] = field(default_factory=dict)  # version → step → s


def _business_name(path: Path) -> str:
    with path.open("rb") as file:
        return str(tomllib.load(file)["name"])


def _which_request(error: httpx.HTTPError) -> str:
    """ " on POST /api/v1/chat/message", naming the request that failed ("" if unknown).
    A timeout's own message is empty, so without this the reason says nothing."""
    try:
        request = error.request
    except RuntimeError:  # httpx raises this when the error has no request attached
        return ""
    return f" on {request.method} {request.url.path}"


async def play(
    server: avansa.AvansaServer,
    version: Version,
    scenario: Scenario,
    run_number: int,
    customer_number: int,
    customer_model: str = CUSTOMER_MODEL,
) -> Record:
    """Play one test once: new business, chat until the customer is done, read everything.

    Anything that goes wrong outside the agent's control (the API erroring, the customer
    model failing) makes the record invalid, with the reason; it doesn't raise for those.

    Args:
        scenario: The test, with its opening already chosen (Scenario.for_customer).
        run_number: Names the run; unique per test and version.
        customer_number: Which customer of the test this is; it decides the traits. The
            same as ``run_number`` unless this run replaces an invalid one.
        customer_model: Plays the customer (see testlab.customer).
    """
    file = business_file(scenario.business)
    # A scripted customer sends only fixed lines, so traits would change nothing.
    is_ai = scenario.customer.mode == "ai"
    traits = pick_traits(f"{scenario.id}-{customer_number}") if is_ai else []
    record = Record(
        run_id=f"{scenario.id}-{version.slug}-{run_number}",
        scenario_id=scenario.id,
        business=scenario.business,
        version=version.name,
        commit=server.commit,
        business_id="",
        started_at=datetime.now().astimezone().isoformat(timespec="seconds"),
        customer_model=customer_model,
        customer_number=customer_number,
        customer_traits=traits,
        scenario=scenario.model_dump(mode="json"),
    )
    customer = Customer(
        scenario=scenario, business_name=_business_name(file), model=customer_model, traits=traits
    )
    try:
        record.business_id = await avansa.create_business(server, file)
        record.cost.setup_usd = avansa.setup_cost_usd(file)
        async with avansa.ChatSession(server, record.business_id) as chat:
            record.greeting = await chat.open()
            before = await avansa.read(server, record.business_id, None)
            history: list[Exchange] = []
            while (line := await customer.next_line(record.greeting, history)) is not None:
                reply = await chat.send(line)
                record.conversation_id = reply.conversation_id
                after = await avansa.read(server, record.business_id, reply.conversation_id)
                tools, changes = avansa.changes_between(before, after)
                before = after
                record.turns.append(
                    Turn(
                        index=len(record.turns) + 1,
                        customer=line,
                        agent=reply.messages,
                        tools=tools,
                        changes=changes,
                        seconds=reply.seconds,
                    )
                )
                history.append(Exchange(customer=line, agent=reply.messages))
            record.end_state = avansa.end_state(before)
    except httpx.HTTPError as exc:
        record.invalid_reason = f"{type(exc).__name__}{_which_request(exc)}: {str(exc)[:300]}"
    except (
        openai.OpenAIError,
        claude_code.ClaudeCodeError,
        avansa.ConnectorError,
        asyncpg.PostgresError,
    ) as exc:
        record.invalid_reason = f"{type(exc).__name__}: {str(exc)[:300]}"
    if not record.turns and not record.invalid_reason:
        record.invalid_reason = "the customer never said anything"
    record.cost.customer_usd = customer.usd
    if record.conversation_id:
        tokens = await asyncio.to_thread(avansa.agent_usage, server, record.conversation_id)
        record.cost.agent_usd = costs.price(avansa.AGENT_MODEL, *tokens)
    return record


class _Budget:
    """Stops new runs once this round would take the month past the cap."""

    def __init__(self) -> None:
        self.spent_before = costs.spent_this_month()
        self.round_usd = 0.0

    def allows_another_run(self) -> bool:
        return (
            self.spent_before + self.round_usd + costs.ESTIMATED_USD_PER_RUN <= costs.monthly_cap()
        )


async def run_round(
    *,
    compare_label: str,
    base_label: str | None,
    test_ids: list[str] | None,
    runs: int | None,
    sabotage: str | None,
    customer_model: str = CUSTOMER_MODEL,
    judge_model: str = judges.JUDGE_MODEL,
) -> Round:
    """Run every chosen test on one or two versions, grade them, and compare.

    Args:
        compare_label: The version being checked ("." = the current code).
        base_label: The version to compare against, or None for a one-version round.
        test_ids: Only these tests (None = all).
        runs: Runs per test, overriding each test file's own number.
        sabotage: A patch in sabotage/ applied to the compared version only.
        customer_model: Plays the customer: an OpenAI model, or a Claude model through
            Claude Code (testlab.customer).
        judge_model: The Claude model that answers the judge questions.

    Raises:
        RoundRefusedError: An unknown test or sabotage patch, the judges' subscription isn't signed
            in, or the round would pass the cap.
        ConnectorError: A version names no commit (checked before anything starts), or
            Postgres or a server failed to start.
    """
    started = datetime.now().astimezone()
    try:
        scenarios = load_scenarios(test_ids)
    except ValueError as exc:  # an unknown test id, or a test file that doesn't parse
        raise RoundRefusedError(str(exc)) from None
    if runs is not None:
        scenarios = [scenario.model_copy(update={"runs": runs}) for scenario in scenarios]
    versions = [Version(compare_label, sabotage)]
    if base_label:
        base = Version(base_label)
        # Comparing a version with itself (the noise check) still needs two names.
        versions[0].second_copy = versions[0].name == base.name
        versions.insert(0, base)
    # Check every name before starting anything: starting the first server takes about
    # 10 s, too long to wait only to learn the second name was mistyped.
    for version in versions:
        avansa.resolve_version(version.label)
    planned_runs = sum(scenario.runs for scenario in scenarios) * len(versions)
    if not claude_code.is_signed_in():
        raise RoundRefusedError(
            "The judges need the claude CLI signed in to a Claude subscription."
        )
    costs.check_budget(planned_runs)
    if sabotage and not (SABOTAGE_DIR / f"{sabotage}.patch").exists():
        raise RoundRefusedError(f"no sabotage patch named {sabotage!r} in {SABOTAGE_DIR}")

    folder = results_dir() / started.strftime("%Y-%m-%dT%H%M%S")
    budget = _Budget()
    chat_slots: dict[str, asyncio.Semaphore] = {}
    judge_slots = asyncio.Semaphore(JUDGES_AT_ONCE)
    verdicts: dict[tuple[str, str], list[RunVerdict]] = {}  # (version, test) → its verdicts
    records: dict[str, Record] = {}
    run_counter: dict[tuple[str, str], int] = {}  # (version, test) → runs started
    # (version, test) → the customer numbers that have had a valid run
    customers_met: dict[tuple[str, str], set[int]] = {}

    async def limited_ask(question: str, record: Record, scenario: Scenario) -> Answer:
        async with judge_slots:
            return await judges.ask(question, record, scenario, judge_model)

    async def one_run(
        server: avansa.AvansaServer, version: Version, test: Scenario, customer_number: int
    ) -> None:
        scenario = test.for_customer(customer_number)
        key = (version.name, scenario.id)
        run_counter[key] = run_counter.get(key, 0) + 1
        number = run_counter[key]
        if not budget.allows_another_run():
            verdicts.setdefault(key, []).append(
                RunVerdict(
                    run_id=f"{scenario.id}-{version.slug}-{number}",
                    scenario_id=scenario.id,
                    version=version.name,
                    outcome="INVALID",
                    reason="monthly cap reached",
                )
            )
            return
        async with chat_slots[version.name]:
            try:
                record = await asyncio.wait_for(
                    play(server, version, scenario, number, customer_number, customer_model),
                    RUN_TIMEOUT_S,
                )
            except TimeoutError:
                verdicts.setdefault(key, []).append(
                    RunVerdict(
                        run_id=f"{scenario.id}-{version.slug}-{number}",
                        scenario_id=scenario.id,
                        version=version.name,
                        outcome="INVALID",
                        reason=f"stopped after {RUN_TIMEOUT_S} s",
                    )
                )
                return
        budget.round_usd += record.cost.total_usd
        await asyncio.to_thread(record.save, folder / "runs" / version.slug)
        records[record.run_id] = record
        verdict = await grade_run(record, scenario, limited_ask)
        verdicts.setdefault(key, []).append(verdict)
        if verdict.outcome != "INVALID":
            customers_met.setdefault(key, set()).add(customer_number)

    def customers_to_replace(version: Version, scenario: Scenario) -> list[int]:
        """The planned customers (1 to the test's runs) with no valid run yet."""
        met = customers_met.get((version.name, scenario.id), set())
        return [number for number in range(1, scenario.runs + 1) if number not in met]

    async def play_batch(
        jobs: Sequence[tuple[avansa.AvansaServer, Version, Scenario, Sequence[int]]],
    ) -> None:
        """Play each job's test once per customer number in its last item, all at once."""
        await asyncio.gather(
            *(
                one_run(server, version, scenario, customer_number)
                for server, version, scenario, customer_numbers in jobs
                for customer_number in customer_numbers
            )
        )

    postgres = await avansa.start_postgres()
    servers: dict[str, avansa.AvansaServer] = {}
    try:
        for version in versions:
            patch = SABOTAGE_DIR / f"{version.sabotage}.patch" if version.sabotage else None
            servers[version.name] = await avansa.start(
                version.label, postgres, folder, patch, log_name=f"server-{version.slug}.log"
            )
            chat_slots[version.name] = asyncio.Semaphore(CHATS_AT_ONCE_PER_SERVER)
            print(
                f"▶ {version.name} at {servers[version.name].commit[:8]} "
                f"(started in {sum(servers[version.name].timings.values()):.0f} s)"
            )

        await play_batch(
            [(servers[v.name], v, s, range(1, s.runs + 1)) for v in versions for s in scenarios]
        )
        # Replace invalid runs, so each test has its planned number of valid runs. A
        # replacement meets the same customer (traits and opening) as the run it replaces;
        # otherwise one version could face an easier set of customers than the other.
        for _ in range(MAX_REPLACEMENT_RUNS):
            missing = [
                (servers[v.name], v, s, customers)
                for v in versions
                for s in scenarios
                if (customers := customers_to_replace(v, s))
            ]
            if not missing or not budget.allows_another_run():
                break
            await play_batch(missing)

        outcomes = _outcomes(versions, scenarios, verdicts, extended=False)
        small_drops = [outcome.scenario for outcome in outcomes if outcome.status == "rerun"]
        if small_drops and budget.allows_another_run():
            print(
                f"↻ {len(small_drops)} test(s) dropped by one run; "
                f"running each {EXTRA_RUNS_ON_SMALL_DROP} more times on both versions"
            )
            # The next customers after the planned ones, the same on both versions.
            await play_batch(
                [
                    (
                        servers[v.name],
                        v,
                        s,
                        range(s.runs + 1, s.runs + EXTRA_RUNS_ON_SMALL_DROP + 1),
                    )
                    for v in versions
                    for s in small_drops
                ]
            )
            outcomes = _outcomes(
                versions,
                scenarios,
                verdicts,
                extended=True,
                extended_ids={s.id for s in small_drops},
            )
    finally:
        for server in servers.values():
            await avansa.stop(server)
        await avansa.stop_postgres(postgres)
        # A Claude customer runs on the subscription, so it adds nothing to the spend.
        paid_models = [avansa.AGENT_MODEL]
        if not uses_claude_code(customer_model):
            paid_models.append(customer_model)
        costs.record_spend(budget.round_usd, paid_models)

    result = Round(
        versions=versions,
        commits={name: server.commit for name, server in servers.items()},
        outcomes=outcomes,
        verdicts=[verdict for group in verdicts.values() for verdict in group],
        records=records,
        folder=folder,
        cost_usd=budget.round_usd,
        minutes=(datetime.now().astimezone() - started).total_seconds() / 60,
        customer_model=customer_model,
        judge_model=judge_model,
        timings={name: server.timings for name, server in servers.items()},
    )
    _save_summary(result)
    return result


def _outcomes(
    versions: list[Version],
    scenarios: list[Scenario],
    verdicts: dict[tuple[str, str], list[RunVerdict]],
    extended: bool,
    extended_ids: set[str] | None = None,
) -> list[TestOutcome]:
    """Each test's pass rates and its status: the newest version against the base."""
    outcomes = []
    for scenario in scenarios:
        results = {v.name: tally(verdicts.get((v.name, scenario.id), [])) for v in versions}
        newest = results[versions[-1].name]
        was_extended = extended and scenario.id in (extended_ids or set())
        if len(versions) == 1:
            status = single_version_status(newest, scenario.all_runs_must_pass)
        else:
            status = compare(
                results[versions[0].name], newest, scenario.all_runs_must_pass, was_extended
            )
        outcomes.append(TestOutcome(scenario, results, status, was_extended))
    return outcomes


def _save_summary(result: Round) -> None:
    """Write summary.json: every verdict and pass rate, for later tools (the web page)."""
    summary = {
        "versions": [version.name for version in result.versions],
        "commits": result.commits,
        "cost_usd": round(result.cost_usd, 6),
        "minutes": round(result.minutes, 1),
        "customer_model": result.customer_model,
        "judge_model": result.judge_model,
        "timings": result.timings,
        "tests": [
            {
                "id": outcome.scenario.id,
                "title": outcome.scenario.title,
                "status": outcome.status,
                "extended": outcome.extended,
                "results": {name: r.model_dump() for name, r in outcome.results.items()},
            }
            for outcome in result.outcomes
        ],
        "verdicts": [verdict.model_dump() for verdict in result.verdicts],
    }
    result.folder.mkdir(parents=True, exist_ok=True)
    (result.folder / "summary.json").write_text(json.dumps(summary, indent=2))
