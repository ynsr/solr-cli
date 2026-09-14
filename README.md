# solr-cli

Multi-profile CLI for Apache Solr Cloud — query, facet, mutate, and administer collections over HTTP. Built to be driven by AI agent harnesses (clean JSON out, destructive ops gated, stderr for logs).

## Introduction

Apache Solr is usually driven by hand-writing HTTP requests or clicking the admin UI. solr-cli packages the common operations — select queries with sort/filter/fields/facets, delete-by-query, atomic document updates, live schema discovery, raw passthrough, and collection admin — behind one command with named, switchable profiles. Each profile holds a Solr base URL and its auth (e.g. an Authelia session cookie in front of a Solr Cloud), so you can hop between production, staging, and local servers without editing any request file.

## Install

Requires Python 3.12+ and [pipx](https://pipx.pypa.io) (or `uv tool install`):

```bash
git clone https://github.com/ynsr/solr-cli
cd solr-cli
pipx install .
```

While developing/iterating:

```bash
pipx install --editable .
```

Uninstall:

```bash
pipx uninstall solr-cli
```

## Quick start

```bash
# 1. Create a profile (auth is prompted and stored in your keyring-backed config file, 0600)
solr-cli profile create prod \
  --url https://solr.jibit.cloud \
  --auth-cookie

# 2. List collections on that server
solr-cli collections --profile prod

# 3. Discover schema fields (live from the server; CSV+headers default, -F json|xml too)
solr-cli schema orders --profile prod
solr-cli schema orders --grep track_id --profile prod

# 4. Query
solr-cli select orders --profile prod -q 'label:PURCHASE AND state:FINISHED' --limit 5
solr-cli select orders -q 'payer_card:504172*6191' -f id,amount,verified_at --sort 'verified_at desc'
solr-cli doc orders PPG-1017452354136735771 --profile prod

# 5. Aggregate (JSON facet API)
solr-cli facet orders --profile prod \
  --facet '{"purchasePeriods":{"type":"range","field":"created_at","start":"2024-01-01T00:00:00Z","end":"NOW","gap":"+1DAY"}}' \
  -q 'label:PURCHASE AND state:FINISHED'

# 6. Mutate (always --yes-gated, use --dry-run to preview)
solr-cli delete-by-query orders 'label:TRANSFER_IN' --profile prod --dry-run
solr-cli delete-by-query orders 'label:TRANSFER_IN' --profile prod --yes
solr-cli update orders MNT-1146577586594709539 --set 'merchant_code=4pPDZ' --profile prod --dry-run

# 7. Anything not covered: raw passthrough (SOLR_PROFILE picked from env)
SOLR_PROFILE=prod solr-cli raw -X POST /solr/orders/update --data '{"add":{"doc":{...},"commitWithin":1000}}'
```

## Usage

Run `solr-cli --help` and `<subcommand> --help` — every subcommand documents its flags, defaults, and examples. Configuration reference is in [docs/CONFIG.md](docs/CONFIG.md).

Environment variables (override profile values):

- `SOLR_URL`, `SOLR_AUTH_COOKIE` / `SOLR_USERNAME` + `SOLR_PASSWORD`, `SOLR_PROFILE` (default profile name)

## Caveats

- **Auth cookie expiry**: cookie-based profiles store the `authelia_session` value you paste at creation. When Authelia rotates it, `solr-cli profile set <name> --auth-cookie` re-prompts.
- **`delete-by-query` and `update` are destructive** — they are `--yes`-gated and refuse to run non-interactively without it. Use `--dry-run` to see the exact request first.
- Commit behavior defaults to immediate (`commit=true`) for mutate operations; pass `--no-commit` / `--commit-within N` when you're doing bulk work.
- The tool speaks Solr's HTTP JSON API only — it does not manage schema files, configs, or replica placement beyond the admin endpoints it wraps.

## How It Works

A profile is a small YAML/JSON file under `~/.config/solr-cli/profiles/` holding base URL, auth material, TLS and timeout options; the active profile is resolved as env var > `--profile` flag > `default` profile. Commands build a request (JSON for select/facet/update, XML for delete-by-query), send it with retry/backoff, and print the parsed JSON response to stdout — logs and progress go to stderr, so stdout is always pipe-safe into `jq`.
