# AGENTS.md

Commands, architecture, and module map for AI agents working on solr-cli.

## Build / test / run

```bash
uv sync                     # create .venv with deps (or: python3.12 -m venv .venv && .venv/bin/pip install -e .)
uv run pytest               # full test suite
uv run pytest tests/unit -q # unit only
uv run pytest --cov=solr_cli --cov-report=term  # coverage (target ≥75% on core logic)
uv run ruff check src tests # lint (if configured)
solr-cli --help             # installed via: pipx install . (dev: pipx install --editable .)
```

All tests pass offline — HTTP is mocked with httpx.MockTransport. Never write tests that hit a real Solr server.

## Architecture (end-to-end)

1. `cli.py` — Typer app; parses args, resolves active profile via `config.resolve_profile()`, dispatches to ops, prints JSON to stdout / logs to stderr.
2. `config.py` — profile store: `~/.config/solr-cli/profiles/*.json` (0600). Resolution order: env vars > `--profile` flag > `default` profile. Raises `ProfileError` with actionable messages.
3. `client.py` — httpx.Client wrapper: injects auth (cookie/basic), `donotintercept` header when profile flags it, retry with exponential backoff on 5xx/timeouts/connect errors, request+response logging to stderr when verbose.
4. `ops.py` — business operations shared by CLI and tests: build select JSON payload, build delete XML, build atomic-update payload, parse schema XML (`<field>`-only extraction), parse Solr response, error mapping.
5. `cli.py` subcommand wiring: `profile` (create/set/list/show/remove/use), `select`, `doc`, `facet`, `update`, `delete-by-query`, `raw`, `collections`, `schema` (live `managed-schema` fetch via `/solr/<coll>/admin/file`, `<field>` elements only, CSV/JSON/XML out).
6. `client.py` proxy handling — `_normalize_proxy_env()` rewrites bare `socks://` proxy URLs to `socks5://` in ALL_PROXY/HTTP(S)_PROXY (upper+lower) before each client build; httpx rejects `socks://` with "Unknown scheme", curl treats it as SOCKS5.

## Responsibility → module map

- Profile CRUD + resolution → `src/solr_cli/config.py`
- HTTP session, auth injection, retries → `src/solr_cli/client.py`
- Payload builders + response parsing → `src/solr_cli/ops.py`
- Typer commands, output formatting (table/JSON) → `src/solr_cli/cli.py`
- Tests → `tests/unit/` (no network)

## Conventions

- stdout carries ONLY command output (JSON or table); every log/progress line goes to stderr — `--json` pipes into `jq` must never break.
- Destructive ops (delete-by-query, update) require `--yes` non-interactively; `--dry-run` prints the exact request that would be sent. A missing `--yes` exits with the usage code (2), not 1.
- Exit codes: 0 success · 1 general/runtime error · 2 usage error (incl. refusing destructive op without `--yes`) · 3 network/timeout.
- No credentials in code or tests; profile files hold them locally under the user's config dir only.

## CLI Help Contract
- `-h` / `--help` is TTY-aware: non-TTY → plain-text `full` man-page (`--help-full`); TTY → `compact` (`--help-compact` / `--help --compact`); machine-readable JSON via `--help-json`. Override with `SOLR_CLI_HELP=full|compact|json`.
- Root `full` section order: `NAME:` + `USAGE:` (with global flags) → `WORKFLOWS` → `COMMANDS` (2–3 line dense blocks: `<cmd> [<safety>] — <summary>`, `req:/flags:/note:`, `ex:`, plus 2-line `(group)` stubs) → `CONTRACT & GOTCHAS` (`Exit codes:` once at root with inline recovery hints).
- Group `full` section order (root-deduped): `NAME:` + `USAGE:` → `SUBCOMMANDS` (2–3 line dense blocks + recursive 2-line `(group)` stubs; no duplicated `EXIT CODES:`).
- Leaf `full` section order (root-deduped): `NAME:` + `USAGE:` → `SAFETY:` (valid tags incl. `idempotent` mutually exclusive with `read-only`; `| CONSTRAINTS:` only when non-empty and not `"none"`) → `OUTPUT:` (for data-returning leaves) → `ENV: ... (precedence: flag > env > profile > default)` → `ARGUMENTS`/`OPTIONS` (root global options, `-h/--help`, and `--help-json` filtered out) → `EXAMPLES:` (no duplicated `EXIT CODES:`).
- Size budgets: root `<=120` lines / `<=12000` chars; group `<=80` lines / `<=6500` chars; leaf `<=55` lines / `<=4500` chars.
- One block per command: every direct subcommand gets its own entry in root COMMANDS / group SUBCOMMANDS, generated from the command tree/metadata (never merged as `a / b`, never omitted).
- Any change adding/modifying commands, flags, workflows, or constraints MUST update `src/solr_cli/cli_help.py` (`HELP_META`/`GROUP_META`) with sanitized examples and pass the recursive Click-tree & `--help-json` tests in `tests/test_cli_help.py` (`uv run pytest -q`).

## AI Rules Architecture
- `.agents/rules/` is a flat directory of relative symlinks pointing to nested `AGENTS.md` files as single sources of truth (no duplicated rule content).
- Nested `AGENTS.md` files include `trigger: glob` and `globs:` YAML frontmatter so Antigravity scopes them automatically when symlinked — do not remove this frontmatter.
- Every nested `AGENTS.md` (except root index and `vendored/`) needs a matching `.agents/rules/` symlink, `trigger: glob` + `globs:` frontmatter, and ≤12,000 chars per file including root — enforced by `tests/test_ai_rules.py`.
