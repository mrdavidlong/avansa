# Native calendar adapter + booking flow — assumptions log

Decisions made under ambiguity during implementation of the
`feature/native-calendar` branch. One entry per choice.

## Adapter ABC

- **Methods are async.** The rest of the codebase is async-everywhere
  (FastAPI + SQLAlchemy async). The ABC sketch in ARCHITECTURE §4 used
  sync signatures, but matching the project convention is more important
  than literal fidelity to the doc.
- **Adapters take an `AsyncSession` in their constructor.** Avoids a
  global container or hidden DI — the FastAPI dependency injects the
  session, the route hands it to the adapter factory.
- **Dataclasses for adapter payload types** (`AvailabilityRequest`,
  `Slot`, `BookingPayload`, …). Pydantic is reserved for HTTP boundary
  schemas; internal types stay lightweight.

## Native availability algorithm

- **Slot granularity: 30 minutes.** Seeded service durations are 60 or 90
  minutes; 30-minute starts give reasonable density without exploding
  the response.
- **Gap between appointments: per-business minutes on both sides of each
  existing booking (`settings_json.appointment_gap_min`, default 0; seed
  business sets 20).** Implemented by treating each existing non-cancelled
  booking as occupying `[start-gap, end+gap]` when reasoning about overlap. The
  spec's "between consecutive bookings" reads as symmetric — applied
  to both sides keeps the logic simple and correct regardless of which
  side a candidate sits on.
- **Provider's daily window is taken from `provider_availability` rows
  matching `weekday` (0=Mon..6=Sun) in the business's timezone.** Slots
  whose end falls outside that window are dropped.
- **Exception days in `provider_availability.exceptions_json` are not
  honored in V1.** The column exists but no shape is documented; will
  add when the schema is decided.
- **Booking does not require a provider.** If `provider_id` is null, the
  adapter persists the booking and lets the EXCLUDE constraint ignore
  it (the constraint filters on `provider_id IS NOT NULL`).

## EXCLUDE constraint

- **Requires the `btree_gist` extension** for `provider_id WITH =`. The
  migration enables it.
- **Constraint excludes `status = 'cancelled'`** so cancelled rows
  don't block new bookings in the same slot — matches the spec.
- **Constraint excludes rows where `provider_id IS NULL`.** A booking
  without a provider has no provider to conflict with, so the
  constraint shouldn't apply.

## Tests

- **SQLite tests cover adapter-level overlap detection.** EXCLUDE
  constraints are Postgres-only, so DB-level enforcement is covered by
  a `@pytest.mark.pg` test that runs when `TEST_DATABASE_URL` is set
  and skips otherwise. The project already established the `pg` marker
  convention in `tests/conftest.py`.

## Pre-existing baseline fixes (necessary to run `make test`)

- **`tests/conftest.py`**: replaced the broken
  `KnowledgeChunk.__table__.columns.remove(...)` call (mutating a
  read-only collection in current SQLAlchemy) with a `tables=` filter
  on `Base.metadata.create_all`. Same intent — skip
  `knowledge_chunks` in SQLite — but it works.
- **`Agent.instructions`**: changed model from `Mapped[str]`/`nullable=False`
  to `Mapped[str | None]`/`nullable=True`. The migration already declared
  the column nullable and `scripts/seed.py` and `tests/test_models.py` both
  pass `instructions=None`. Model was the outlier; aligning to the
  migration is the conservative fix.

## Migration revision slug length

- **Alembic revision shortened to `20260512_0002_provider_excl`.** The
  `alembic_version.version_num` column is VARCHAR(32) (alembic default),
  and the original slug `20260512_0002_bookings_provider_exclude` (39
  chars) failed to write on upgrade. New revision IDs must fit in 32
  chars unless the column is widened first.

## Wiring

- **`businesses.settings_json.booking_adapter` is read per request.**
  Default `"native"`. Only `"native"` is wired today;
  `"google_calendar"` will raise `NotImplementedError` until the
  GoogleCalendarAdapter lands.
