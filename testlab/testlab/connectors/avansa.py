"""The Avansa connector: the only part of the lab that knows it is testing Avansa.

Three jobs (docs/plans/test-lab-web-chat.md):

- **Start**, once per round: a private Postgres just for the lab. Then once per version:
  check out the code at one commit in a temporary git worktree, make a fresh database in
  that Postgres, migrate it, and start the API with the keys that could reach a real
  person left out.
- **Set up**, once per run: create a new test business from a business file, with
  Avansa's own onboarding script.
- **Read**, after every reply and once at the end: read what the agent saved from the test
  database, over a read-only connection.

It never imports Avansa's code. It reaches the agent the way the outside world does: the
chat widget's HTTP API, the onboarding command, and the database the API writes to.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import asyncpg
import httpx

from testlab.record import Change, ChangeKind, EndState, Row, ToolCall
from testlab.settings import repo_root, secret

# How the agent runs, matching production web chat since 2026-12-14 (docs/PRODUCTION_SETUP.md).
AGENT_SETTINGS: dict[str, str] = {
    "CHAT_LLM_PROVIDER": "anthropic",
    "ANTHROPIC_CHAT_MODEL": "claude-haiku-5-5",
    "LLM_PROVIDER": "openai",  # phone and background work; not used by these tests
}
AGENT_MODEL = AGENT_SETTINGS["ANTHROPIC_CHAT_MODEL"]
# The only secrets the API gets: the two model providers. Read from this environment, or
# from the main checkout's api/.env.
PASSED_SECRETS = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY")
# Left empty on purpose, so nothing can text, call or email anyone. The worktree has no
# .env file, so these are already unset; they are blanked again in case one ever appears.
BLANKED_SETTINGS = (
    "TWILIO_ACCOUNT_SID",
    "TWILIO_AUTH_TOKEN",
    "TWILIO_FROM_NUMBER",
    "VAPI_API_KEY",
    "RESEND_API_KEY",
    "LANGCHAIN_API_KEY",
    "SUPABASE_SERVICE_ROLE_KEY",
    "GOOGLE_CLIENT_SECRET",
)
DATABASE_PREFIX = "avansa_testlab_"
POSTGRES_USER = "testlab"  # the private Postgres's only user; it trusts local connections
# Where Homebrew puts Postgres 18 (the version the API is developed on). TESTLAB_PG_BIN or
# PATH win when set.
HOMEBREW_PG_BIN = Path("/opt/homebrew/opt/postgresql@18/bin")
POSTGRES_START_TIMEOUT_S = 30
HEALTH_TIMEOUT_S = 120  # first start of a version installs its libraries
CHAT_TIMEOUT_S = 180  # one customer message can take several model calls
# The API answers a chat message a moment before it commits the turn, so the lab waits
# until the reply's messages can be read back (checking this often, for this long).
SAVED_CHECK_INTERVAL_S = 0.1
SAVED_TIMEOUT_S = 10
# Booking statuses that mean "still on the calendar" (Avansa's own values).
ACTIVE_BOOKING_STATUSES = ("scheduled", "rescheduled")
# Columns that change on every write and say nothing about what the agent did.
IGNORED_COLUMNS = frozenset({"updated_at"})


class ConnectorError(RuntimeError):
    """The agent couldn't be started, set up or read. The message says which step."""


# ── Finding things ─────────────────────────────────────────────────────────────────────


def _git(*args: str, cwd: Path) -> str:
    """Run git and return its trimmed output.

    Raises:
        ConnectorError: git failed; its error output is included.
    """
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise ConnectorError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def resolve_version(label: str) -> tuple[str, str | None]:
    """The commit to test for a version label.

    Args:
        label: A branch, tag or commit, or "." for the code as it is now, uncommitted
            changes to tracked files included.

    Returns:
        (commit, warning). The warning says when new, untracked files are left out of ".".

    Raises:
        ConnectorError: The label names no commit; the message says so in plain words,
            since the usual cause is a mistyped or placeholder branch name.
    """
    root = repo_root()
    if label != ".":
        try:
            return _git("rev-parse", "--verify", f"{label}^{{commit}}", cwd=root), None
        except ConnectorError:
            raise ConnectorError(
                f'no branch, tag or commit called "{label}" ("git branch" lists the branches)'
            ) from None
    # `git stash create` makes a commit of the uncommitted changes without touching the
    # working copy; it prints nothing when there are none.
    commit = _git("stash", "create", cwd=root) or _git("rev-parse", "HEAD", cwd=root)
    # Only the API's own files matter: the agent under test runs from api/.
    untracked = _git("ls-files", "--others", "--exclude-standard", "--", "api", cwd=root)
    warning = (
        f"new files in api/ not yet added to git are not tested: {untracked.splitlines()}"
        if untracked
        else None
    )
    return commit, warning


def _free_port() -> int:
    """A TCP port nothing is listening on right now (lessons L26)."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _secrets() -> dict[str, str]:
    """The two model keys, from this environment or api/.env.

    Raises:
        ConnectorError: One is missing.
    """
    found = {key: secret(key) for key in PASSED_SECRETS}
    missing = [key for key, value in found.items() if not value]
    if missing:
        raise ConnectorError(f"missing {missing}: set them or add them to api/.env")
    return found


# ── The lab's own Postgres ─────────────────────────────────────────────────────────────


def _postgres_bin() -> Path:
    """The folder holding ``initdb`` and ``pg_ctl``.

    Raises:
        ConnectorError: Postgres isn't installed where the lab looks.
    """
    candidates = [os.environ.get("TESTLAB_PG_BIN"), HOMEBREW_PG_BIN]
    on_path = shutil.which("initdb")
    if on_path:
        candidates.insert(1, str(Path(on_path).parent))
    for candidate in candidates:
        if candidate and (Path(candidate) / "initdb").exists():
            return Path(candidate)
    raise ConnectorError("can't find Postgres's initdb; set TESTLAB_PG_BIN to its folder")


@dataclass
class LabPostgres:
    """A private Postgres server that only the lab uses, for one round.

    Why its own server, not the shared dev one: it needs pgvector loaded at start
    (``shared_preload_libraries``), it listens only on this computer, and stopping it
    removes every test database at once. Nothing else on the computer is touched.
    """

    folder: Path  # holds the data, the socket and the log; deleted by stop()
    port: int
    process_started: bool = False

    def url(self, database: str) -> str:
        """Plain ``postgresql://`` address of one database on this server."""
        return f"postgresql://{POSTGRES_USER}@127.0.0.1:{self.port}/{database}"


async def start_postgres() -> LabPostgres:
    """Create and start a private Postgres in a temporary folder (about a second).

    Raises:
        ConnectorError: initdb or the start failed; the folder is removed first.
    """
    bin_dir = _postgres_bin()
    postgres = LabPostgres(folder=Path(tempfile.mkdtemp(prefix="testlab-pg-")), port=_free_port())
    data = postgres.folder / "data"

    def run(*command: str) -> None:
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        if result.returncode != 0:
            raise ConnectorError(f"{command[0]} failed: {(result.stdout + result.stderr)[-800:]}")

    try:
        await asyncio.to_thread(
            run,
            str(bin_dir / "initdb"),
            "-D",
            str(data),
            "-A",
            "trust",
            "-U",
            POSTGRES_USER,
            "--no-locale",
            "-E",
            "UTF8",
        )
        options = (
            f"-p {postgres.port} -k {postgres.folder} -c listen_addresses=127.0.0.1 "
            "-c shared_preload_libraries=vector -c max_connections=200"
        )
        await asyncio.to_thread(
            run,
            str(bin_dir / "pg_ctl"),
            "-D",
            str(data),
            "-l",
            str(postgres.folder / "log"),
            "-o",
            options,
            "-w",
            "-t",
            str(POSTGRES_START_TIMEOUT_S),
            "start",
        )
        postgres.process_started = True
    except BaseException:
        shutil.rmtree(postgres.folder, ignore_errors=True)
        raise
    return postgres


async def stop_postgres(postgres: LabPostgres) -> None:
    """Stop the private Postgres and delete its folder, test databases included."""
    if postgres.process_started:
        result = await asyncio.to_thread(
            subprocess.run,
            [
                str(_postgres_bin() / "pg_ctl"),
                "-D",
                str(postgres.folder / "data"),
                "-m",
                "fast",
                "-w",
                "stop",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            print(f"⚠ couldn't stop the lab's Postgres: {result.stderr.strip()}")
        postgres.process_started = False
    shutil.rmtree(postgres.folder, ignore_errors=True)


# ── Start ──────────────────────────────────────────────────────────────────────────────


@dataclass
class AvansaServer:
    """One running copy of the API at one commit, with its own fresh database."""

    label: str  # what the person called this version, e.g. "main"
    commit: str
    worktree: Path  # the temporary checkout the API runs from
    database_url: str  # plain postgresql:// address of its fresh database
    port: int
    process: subprocess.Popen[bytes] | None = None
    # How long each start step took, in seconds. Key: step name.
    timings: dict[str, float] = field(default_factory=dict)

    @property
    def api_dir(self) -> Path:
        """The API folder inside the worktree."""
        return self.worktree / "api"

    @property
    def base_url(self) -> str:
        """Where the API answers."""
        return f"http://127.0.0.1:{self.port}"

    def environment(self) -> dict[str, str]:
        """Everything the API process sees. Nothing is inherited except what a program
        needs to run (PATH, HOME, locale, temp folder, uv's cache)."""
        keep = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "UV_CACHE_DIR")
        env = {key: os.environ[key] for key in keep if key in os.environ}
        env.update(_secrets())
        env.update(AGENT_SETTINGS)
        env.update({key: "" for key in BLANKED_SETTINGS})
        env.update(
            {
                "ENV": "dev",  # local-only behavior; the API refuses dev auth outside dev
                "DEBUG": "false",  # as in production; debug also echoes every SQL statement
                "DATABASE_URL": self.database_url.replace(
                    "postgresql://", "postgresql+asyncpg://", 1
                ),
                # JSON log lines in api/logs/avansa.log: the lab reads token use from them.
                "LOG_TO_FILE": "true",
                "LOG_LEVEL": "INFO",
                # Background jobs (re-alerts, reminders, purges) are not under test.
                "SCHEDULER_ENABLED": "false",
                "FOLLOWUP_DISPATCHER_ENABLED": "false",
            }
        )
        return env

    def run(self, *command: str, step: str) -> str:
        """Run a command in the API folder with the API's environment; time it.

        Raises:
            ConnectorError: It failed; the end of its output is included.
        """
        started = time.monotonic()
        result = subprocess.run(
            command, cwd=self.api_dir, env=self.environment(), capture_output=True, text=True
        )
        self.timings[step] = round(time.monotonic() - started, 1)
        if result.returncode != 0:
            output = (result.stdout + result.stderr).strip()[-1500:]
            raise ConnectorError(f"{step} failed for {self.label}:\n{output}")
        return result.stdout


async def start(
    label: str,
    postgres: LabPostgres,
    logs_dir: Path,
    sabotage: Path | None = None,
    log_name: str | None = None,
) -> AvansaServer:
    """Start the API at the commit ``label`` names, on a fresh database.

    Args:
        label: A branch, tag or commit, or "." for the current code.
        postgres: The round's private Postgres; the version gets its own database there.
        logs_dir: The folder the server's own output is written to.
        sabotage: A patch that breaks the agent on purpose, applied to this temporary
            checkout only (never to the real code), to prove the lab catches it.
        log_name: The server log's file name; two copies of one version need two names.
            Defaults to ``server-<label>.log``.

    Returns:
        A running server. Always pass it to :func:`stop`, even after an error.

    Raises:
        ConnectorError: A step failed. Whatever was already made is cleaned up first.
    """
    commit, warning = resolve_version(label)
    if warning:
        print(f"⚠ {label}: {warning}")
    database = f"{DATABASE_PREFIX}{uuid.uuid4().hex[:10]}"
    worktree = Path(tempfile.mkdtemp(prefix="testlab-worktree-"))
    server = AvansaServer(
        label=label,
        commit=commit,
        worktree=worktree,
        database_url=postgres.url(database),
        port=_free_port(),
    )
    try:
        started = time.monotonic()
        _git("worktree", "add", "--detach", str(worktree), commit, cwd=repo_root())
        server.timings["checkout"] = round(time.monotonic() - started, 1)
        if (server.api_dir / ".env").exists():
            raise ConnectorError("the checkout has an api/.env file; refusing to run with it")
        if sabotage is not None:
            _git("apply", str(sabotage), cwd=worktree)
        await asyncio.to_thread(server.run, "uv", "sync", "--frozen", step="install")
        await _create_database(postgres, database)
        await asyncio.to_thread(
            server.run, "uv", "run", "--frozen", "alembic", "upgrade", "head", step="migrate"
        )
        log_path = logs_dir / (log_name or f"server-{label.replace('/', '_')}.log")
        await _start_process(server, log_path)
    except BaseException:
        await stop(server)
        raise
    return server


async def _create_database(postgres: LabPostgres, name: str) -> None:
    """Create an empty database on the lab's Postgres."""
    connection = await asyncpg.connect(postgres.url("postgres"))
    try:
        await connection.execute(f'CREATE DATABASE "{name}"')
    finally:
        await connection.close()


async def _start_process(server: AvansaServer, log_path: Path) -> None:
    """Start uvicorn, writing its output to ``log_path``, and wait for ``/healthz``.

    Raises:
        ConnectorError: It exited or never answered; see the server log.
    """
    started = time.monotonic()
    server.process = await asyncio.to_thread(_spawn_server, server, log_path)
    async with httpx.AsyncClient(base_url=server.base_url, timeout=5) as client:
        while time.monotonic() - started < HEALTH_TIMEOUT_S:
            if server.process.poll() is not None:
                raise ConnectorError(f"the API for {server.label} exited; see {log_path}")
            try:
                if (await client.get("/healthz")).status_code == 200:
                    server.timings["server_start"] = round(time.monotonic() - started, 1)
                    return
            except httpx.TransportError:
                pass
            await asyncio.sleep(0.5)
    raise ConnectorError(f"the API for {server.label} didn't answer in {HEALTH_TIMEOUT_S}s")


def _spawn_server(server: AvansaServer, log_path: Path) -> subprocess.Popen[bytes]:
    """Start uvicorn in the worktree, writing its output to ``log_path``."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("wb") as log_file:  # the child keeps its own copy of the handle
        return subprocess.Popen(
            [
                "uv",
                "run",
                "--frozen",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(server.port),
            ],
            cwd=server.api_dir,
            env=server.environment(),
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,  # its own process group, so stop() ends uv and uvicorn
        )


async def stop(server: AvansaServer) -> None:
    """Stop the server and remove its worktree. Safe to call twice, and after a failed
    start. Its database goes when the lab's Postgres stops."""
    if server.process is not None and server.process.poll() is None:
        try:
            os.killpg(server.process.pid, signal.SIGTERM)
            await asyncio.to_thread(server.process.wait, 20)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            os.killpg(server.process.pid, signal.SIGKILL)
    if await asyncio.to_thread(server.worktree.exists):
        result = await asyncio.to_thread(
            subprocess.run,
            ["git", "worktree", "remove", "--force", str(server.worktree)],
            cwd=repo_root(),
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            print(f"⚠ couldn't remove worktree {server.worktree}: {result.stderr.strip()}")


# ── Set up ─────────────────────────────────────────────────────────────────────────────


def setup_cost_usd(business_file: Path) -> float:
    """Rough dollars to index a business file's fact sheet (about 4 characters a token)."""
    from testlab.costs import price

    return price("text-embedding-3-small", len(business_file.read_text()) // 4, 0, 0)


async def create_business(server: AvansaServer, business_file: Path) -> str:
    """Create a new test business from ``business_file`` and return its id.

    The file is copied with a fresh ``business_id`` added, then handed to Avansa's own
    onboarding script, which creates the business, its services, technicians, opening
    hours and knowledge, the same way a real business is set up.

    Raises:
        ConnectorError: The onboarding script failed.
    """
    business_id = str(uuid.uuid4())
    spec = server.worktree / f"testlab-business-{business_id}.toml"
    # A top-level key must come before the file's first [table], so it goes first.
    text = f'business_id = "{business_id}"\n' + await asyncio.to_thread(business_file.read_text)
    await asyncio.to_thread(spec.write_text, text)
    try:
        await asyncio.to_thread(
            server.run,
            "uv",
            "run",
            "--frozen",
            "python",
            "scripts/onboard_business.py",
            "--spec",
            str(spec),
            step="create_business",
        )
    finally:
        spec.unlink(missing_ok=True)
    return business_id


# ── Chat ───────────────────────────────────────────────────────────────────────────────


@dataclass
class ChatReply:
    """What came back for one customer line."""

    conversation_id: str
    messages: list[str]  # every message the customer would see for this line, in order
    seconds: float  # how long the API took to answer


class ChatSession:
    """One visitor's chat, done exactly the way the widget does it."""

    def __init__(self, server: AvansaServer, business_id: str) -> None:
        self._client = httpx.AsyncClient(base_url=server.base_url, timeout=CHAT_TIMEOUT_S)
        self.business_id = business_id
        self.conversation_id: str | None = None
        self.greeting = ""
        self._seen: set[str] = set()  # message ids already shown

    async def __aenter__(self) -> ChatSession:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self._client.aclose()

    async def open(self) -> str:
        """Load the widget: fetch and return the greeting it shows before anyone types."""
        response = await self._client.get(
            "/api/v1/chat/config", params={"business_id": self.business_id}
        )
        response.raise_for_status()
        self.greeting = response.json()["opening_message"]
        return self.greeting

    async def send(self, text: str) -> ChatReply:
        """Send one customer line and collect everything the customer would then see.

        The reply comes back with the request; anything else (a person joining, a
        second message) the widget would fetch by polling, so the lab polls too.

        Raises:
            httpx.HTTPStatusError: The API answered with an error.
        """
        started = time.monotonic()
        response = await self._client.post(
            "/api/v1/chat/message",
            json={
                "business_id": self.business_id,
                "message": text,
                "conversation_id": self.conversation_id,
            },
        )
        response.raise_for_status()
        seconds = round(time.monotonic() - started, 1)
        body = response.json()
        first_turn = self.conversation_id is None
        self.conversation_id = body["conversation_id"]
        messages = await self._poll_until_saved(set(body.get("message_ids") or []))
        shown: list[str] = []
        greeting_skipped = False
        for message in messages:
            if message["id"] in self._seen:
                continue
            self._seen.add(message["id"])
            if message["sender_type"] == "customer":
                continue
            # The greeting is saved with the first line; the customer saw it already.
            if first_turn and not greeting_skipped and message["body"] == self.greeting:
                greeting_skipped = True
                continue
            shown.append(message["body"])
        if not shown and body.get("reply"):
            shown = [body["reply"]]
        return ChatReply(conversation_id=self.conversation_id, messages=shown, seconds=seconds)

    async def _poll_until_saved(self, reply_ids: set[str]) -> list[Row]:
        """Poll the chat's messages until the turn is saved, and return them.

        The API replies before its transaction commits, so for a moment the new
        conversation can't be found (404) or the reply isn't listed yet. Reading the
        database before then would file this turn's changes under the next turn.

        Raises:
            ConnectorError: The turn still wasn't saved after SAVED_TIMEOUT_S.
            httpx.HTTPStatusError: Any error other than that brief 404.
        """
        deadline = time.monotonic() + SAVED_TIMEOUT_S
        while True:
            poll = await self._client.get(
                "/api/v1/chat/messages",
                params={
                    "business_id": self.business_id,
                    "conversation_id": self.conversation_id,
                    "include_customer": "true",
                },
            )
            if poll.status_code != httpx.codes.NOT_FOUND:
                poll.raise_for_status()
                messages: list[Row] = poll.json()["messages"]
                if reply_ids <= {str(message["id"]) for message in messages}:
                    return messages
            if time.monotonic() > deadline:
                raise ConnectorError(f"the turn wasn't saved within {SAVED_TIMEOUT_S} s")
            await asyncio.sleep(SAVED_CHECK_INTERVAL_S)


# ── Read ───────────────────────────────────────────────────────────────────────────────


@dataclass
class Snapshot:
    """Everything saved for one business at one moment. Rows are keyed by id."""

    tool_logs: list[Row]  # oldest first
    leads: dict[str, Row]
    bookings: dict[str, Row]
    customers: dict[str, Row]
    escalation: Row  # the conversation's alert fields; empty before the chat starts


def _json_safe(value: Any) -> Any:
    """A database value as plain JSON (ids and times as text, money as a number)."""
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    return value


def _rows(records: list[asyncpg.Record]) -> list[Row]:
    return [{key: _json_safe(value) for key, value in record.items()} for record in records]


async def read(server: AvansaServer, business_id: str, conversation_id: str | None) -> Snapshot:
    """Read what is saved for one test business, over a read-only connection.

    Raises:
        asyncpg.PostgresError: The query failed (for example, a table changed shape).
    """
    connection = await asyncpg.connect(
        server.database_url, server_settings={"default_transaction_read_only": "on"}
    )
    try:
        for type_name in ("json", "jsonb"):
            await connection.set_type_codec(
                type_name, encoder=json.dumps, decoder=json.loads, schema="pg_catalog"
            )
        business = uuid.UUID(business_id)
        tool_logs = await connection.fetch(
            "SELECT id, tool_name, input_json, output_json, error FROM tool_logs "
            "WHERE business_id = $1 ORDER BY created_at, id",
            business,
        )
        leads = await connection.fetch(
            "SELECT l.id, l.customer_id, l.stage, l.source, l.intake_json, "
            "s.name AS service FROM leads l LEFT JOIN service_catalog_items s "
            "ON s.id = l.service_id WHERE l.business_id = $1",
            business,
        )
        bookings = await connection.fetch(
            "SELECT b.id, b.status, b.start_time, b.end_time, b.lead_id, b.customer_id, "
            "c.phone AS customer_phone, p.name AS technician, s.name AS service "
            "FROM bookings b LEFT JOIN customers c ON c.id = b.customer_id "
            "LEFT JOIN providers p ON p.id = b.provider_id "
            "LEFT JOIN service_catalog_items s ON s.id = b.service_id "
            "WHERE b.business_id = $1",
            business,
        )
        customers = await connection.fetch(
            "SELECT id, name, phone, email, address FROM customers WHERE business_id = $1",
            business,
        )
        escalation: Row = {}
        if conversation_id is not None:
            found = await connection.fetchrow(
                "SELECT escalation_status, escalation_trigger, escalation_reason "
                "FROM conversations WHERE id = $1",
                uuid.UUID(conversation_id),
            )
            escalation = _rows([found])[0] if found else {}
    finally:
        await connection.close()
    return Snapshot(
        tool_logs=_rows(tool_logs),
        leads={row["id"]: row for row in _rows(leads)},
        bookings={row["id"]: row for row in _rows(bookings)},
        customers={row["id"]: row for row in _rows(customers)},
        escalation=escalation,
    )


def _meaningful(row: Row) -> Row:
    return {key: value for key, value in row.items() if key not in IGNORED_COLUMNS}


def changes_between(before: Snapshot, after: Snapshot) -> tuple[list[ToolCall], list[Change]]:
    """The tools that ran and the rows saved or changed between two snapshots.

    Returns:
        (tool calls, oldest first; changes to leads, bookings, customers and the alert).
    """
    seen_tools = {row["id"] for row in before.tool_logs}
    tools = [
        ToolCall(
            name=row["tool_name"],
            input=row["input_json"] or {},
            output=row["output_json"],
            error=row["error"],
        )
        for row in after.tool_logs
        if row["id"] not in seen_tools
    ]
    changes: list[Change] = []
    tables: list[tuple[ChangeKind, dict[str, Row], dict[str, Row]]] = [
        ("lead", before.leads, after.leads),
        ("booking", before.bookings, after.bookings),
        ("customer", before.customers, after.customers),
    ]
    for kind, old, new in tables:
        for row_id, row in new.items():
            if row_id not in old:
                changes.append(Change(kind=kind, action="created", id=row_id, after=row))
            elif _meaningful(old[row_id]) != _meaningful(row):
                changes.append(
                    Change(kind=kind, action="changed", id=row_id, before=old[row_id], after=row)
                )
    if after.escalation.get("escalation_status") != before.escalation.get("escalation_status"):
        changes.append(
            Change(
                kind="escalation",
                action="created" if not before.escalation.get("escalation_status") else "changed",
                id="conversation",
                before=before.escalation or None,
                after=after.escalation,
            )
        )
    return tools, changes


def end_state(snapshot: Snapshot) -> EndState:
    """The record's end state from the final snapshot."""
    return EndState(
        leads=list(snapshot.leads.values()),
        bookings=list(snapshot.bookings.values()),
        customers=list(snapshot.customers.values()),
        escalation=snapshot.escalation,
    )


def agent_usage(server: AvansaServer, conversation_id: str) -> tuple[int, int, int]:
    """Tokens the agent used in one conversation, from the API's JSON log.

    The API logs ``agent.chat_turn_complete`` with token counts for every customer line.

    Returns:
        (input tokens, cached input tokens, output tokens). Zeros when nothing was logged.
    """
    totals = [0, 0, 0]
    for log_file in sorted((server.api_dir / "logs").glob("avansa.log*")):
        for line in log_file.read_text().splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if (
                event.get("event") == "agent.chat_turn_complete"
                and event.get("conversation_id") == conversation_id
            ):
                totals[0] += int(event.get("input_tokens") or 0)
                totals[1] += int(event.get("cached_input_tokens") or 0)
                totals[2] += int(event.get("output_tokens") or 0)
    return totals[0], totals[1], totals[2]
