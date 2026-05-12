# Contributing

Conventions for future-self (and future collaborators) working on Avansa.

## Branch / commit hygiene

- Trunk-based. `main` is always deployable.
- Feature branches: `feat/<short-slug>`, `fix/<short-slug>`, `chore/<…>`.
- Commit messages follow Conventional Commits:
  - `feat(api): add followup approve endpoint`
  - `fix(web): preserve dark mode on inbox`
  - `chore(deps): bump anthropic to 0.41`
  - `docs: expand CLAUDE.md`
- Squash-merge to `main` to keep history clean.

## Before opening a PR

```bash
# Backend
cd api
make lint
make typecheck
make test

# Dashboard
cd web/app
pnpm typecheck
pnpm lint
```

CI runs all of these; locally is faster.

## When you change the database schema

1. Edit `api/app/models/__init__.py`.
2. `make revision m="describe change"` to generate an autogen migration.
3. **Open the generated file** in `alembic/versions/` and verify it:
   - Are indexes preserved?
   - Are server defaults preserved?
   - Did autogen accidentally try to drop a constraint?
4. `make migrate` locally.
5. Update `scripts/seed.py` if new required columns landed.
6. Commit both the model change and the migration file together.

## When you add an API endpoint

1. Add the route in `api/app/api/v1/<resource>.py`.
2. Use `Depends(get_current_user)` and filter by `user.business_id`.
3. Add a Pydantic schema in `api/app/schemas/__init__.py` if needed.
4. Add a smoke test under `api/tests/`.
5. Add a typed wrapper in `web/app/lib/api.ts`.

## When you add a dashboard page

1. New route at `web/app/app/<slug>/page.tsx`.
2. Add a nav entry in `components/nav/sidebar.tsx` if it should be top-level.
   Otherwise nest under an existing page.
3. Default to Server Components. Use `"use client"` only when you need
   browser APIs, state, or effects.
4. Use the API client from `lib/api.ts`. If a needed endpoint doesn't exist,
   stub it with demo data + a TODO, and create the endpoint in the same PR.

## When you change a Vapi assistant

1. Edit the JSON in `vapi/<assistant>.json`.
2. Re-upload via the Vapi dashboard, or use the curl pattern in
   `vapi/README.md`.
3. Test live by calling the demo number / using the landing-page widget.
4. Capture observed regressions in `vapi/README.md` under "Known issues".

## When you change pricing or scope

Update **PRD_v3.md** first. The repo follows PRD, not the other way around.
If PRD doesn't match reality, fix the PRD.

## Style

- **Python**: ruff handles it. Don't argue with the formatter.
- **TypeScript**: Prettier + ESLint. Same rule.
- **CSS**: Tailwind utility classes; avoid custom CSS unless it's a CSS var
  or a keyframe animation.
- **Naming**: snake_case for Python, camelCase for TS, kebab-case for files
  and URLs, PascalCase for components and classes.

## Things that take longer than expected

- Vapi assistant updates can take ~1 min to propagate.
- Supabase JWT secret rotation breaks existing dev tokens — re-issue.
- pgvector IVFFlat index needs `ANALYZE` after large inserts to be fast.

## Things you'll forget

- The dev-auth fallback business_id is `22222222-2222-2222-2222-222222222222`.
- `make reset-db` is destructive; it drops the database.
- Landing page form action: Tally (not Formspree anymore).
