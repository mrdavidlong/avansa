"""The ``testlab`` command.

testlab run                                 # every test on the current code
testlab run --base main --compare feat/x    # is branch feat/x worse than main?
testlab run --test smells_gas --runs 5      # one test, five times
testlab run --sabotage fake_booking         # prove the lab catches a known bug
testlab run --customer-model claude-opus-5-5 --judge-model claude-opus-5-5
testlab regrade ~/.avansa/testlab-results/<round> --judge-model claude-opus-5-5
testlab show ~/.avansa/testlab-results/<round>/runs/<version>/<run>.json
testlab spend                               # this month's spend against the cap
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from testlab import costs, regrade
from testlab.connectors.avansa import ConnectorError
from testlab.customer import CUSTOMER_MODEL
from testlab.errors import RoundRefusedError
from testlab.judges import JUDGE_MODEL
from testlab.report import BLOCKING, show, summary, write_report
from testlab.runner import run_round

# Exit code when the round couldn't start (a bad option or a setup failure), kept apart from
# 1 (a test got worse) so a merge gate can tell a broken setup from a failed test.
CANT_RUN = 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="testlab", description="Test Avansa's web chat agent.")
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="run the tests on one or two versions")
    run.add_argument(
        "--compare", default=".", help='the version to check: branch, tag, commit, or "." (default)'
    )
    run.add_argument("--base", help="compare against this version (for example main)")
    run.add_argument("--test", action="append", dest="tests", help="only this test (repeatable)")
    run.add_argument("--runs", type=int, help="runs per test (default: each test's own)")
    run.add_argument("--sabotage", help="break the compared version with this patch from sabotage/")
    run.add_argument(
        "--customer-model",
        default=CUSTOMER_MODEL,
        help=f"plays the customer (default {CUSTOMER_MODEL}); a claude-... id runs in Claude Code",
    )
    run.add_argument(
        "--judge-model",
        default=JUDGE_MODEL,
        help=f"the Claude model that judges, in Claude Code (default {JUDGE_MODEL})",
    )

    regrade_command = commands.add_parser(
        "regrade", help="grade a finished round's saved chats again, without replaying them"
    )
    regrade_command.add_argument(
        "round_folder", type=Path, help="a round's folder, e.g. ~/.avansa/testlab-results/<round>"
    )
    regrade_command.add_argument(
        "--judge-model",
        default=JUDGE_MODEL,
        help=f"the Claude model that judges (default {JUDGE_MODEL})",
    )

    show_command = commands.add_parser("show", help="print one saved run")
    show_command.add_argument("run_file", type=Path)

    commands.add_parser("spend", help="this month's Test Lab spend and the cap")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the command. Exit code 1 means a test got worse or a safety test failed, so the
    command can gate a merge."""
    arguments = _parser().parse_args(argv)
    if arguments.command == "spend":
        print(f"${costs.spent_this_month():.3f} of ${costs.monthly_cap():.2f} this month")
        return 0
    if arguments.command == "show":
        print(show(arguments.run_file))
        return 0
    if arguments.command == "regrade":
        results, seconds = asyncio.run(
            regrade.regrade(arguments.round_folder, arguments.judge_model)
        )
        path = regrade.save(arguments.round_folder, arguments.judge_model, results, seconds)
        print(regrade.table(results, arguments.judge_model, seconds))
        print(f"Saved: {path}")
        return 0
    if arguments.runs is not None and arguments.runs < 1:
        print("--runs must be at least 1", file=sys.stderr)
        return CANT_RUN
    try:
        result = asyncio.run(
            run_round(
                compare_label=arguments.compare,
                base_label=arguments.base,
                test_ids=arguments.tests,
                runs=arguments.runs,
                sabotage=arguments.sabotage,
                customer_model=arguments.customer_model,
                judge_model=arguments.judge_model,
            )
        )
    except (RoundRefusedError, ConnectorError) as exc:
        # A refused round or a setup failure (git, Postgres, a server that won't start)
        # already says what went wrong and where its log is; a traceback would bury it.
        print(f"testlab: {exc}", file=sys.stderr)
        return CANT_RUN
    write_report(result)
    print(summary(result))
    return 1 if any(outcome.status in BLOCKING for outcome in result.outcomes) else 0


if __name__ == "__main__":
    sys.exit(main())
