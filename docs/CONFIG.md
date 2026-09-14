# Configuration reference

solr-cli stores everything under a config directory (override with `SOLR_CLI_CONFIG_DIR`):

```
~/.config/solr-cli/
  config.json            # {"default_profile": "prod"}
  profiles/<name>.json   # one file per profile, mode 0600
```

## Profile file fields

| Field | Type | Default | Meaning |
|---|---|---|---|
| `url` | str | required | Solr base URL, e.g. `https://solr.jibit.cloud` |
| `auth_cookie` | str | null | Session cookie value (e.g. `authelia_session`) |
| `cookie_name` | str | `authelia_session` | Cookie header name |
| `username` / `password` | str | null | Basic auth alternative |
| `verify_tls` | bool | true | Verify TLS certificates |
| `timeout` | float | 30.0 | Per-request timeout (seconds) |
| `retries` | int | 3 | Retries on 429/5xx/connect errors |
| `retry_delay` | float | 1.0 | Initial backoff; doubles per retry, capped at 30s |
| `donotintercept` | bool | true | Send `donotintercept: true` (proxy bypass, Jibit-style) |
| `default_collection` | str | null | Collection used when none is passed |
| `extra_headers` | map | {} | Additional static headers |

## Environment variables

| Variable | Effect |
|---|---|
| `SOLR_CLI_CONFIG_DIR` | Config directory override (also used by tests) |
| `SOLR_PROFILE` | Default profile name when no `--profile` given |
| `SOLR_URL` | Ephemeral profile URL (wins over SOLR_PROFILE) |
| `SOLR_AUTH_COOKIE` | Cookie for the ephemeral profile |
| `SOLR_USERNAME` / `SOLR_PASSWORD` | Basic auth for the ephemeral profile |
| `SOLR_CLI_VERBOSE` / `SOLR_CLI_QUIET` | Same as `--verbose` / `--quiet` |

Resolution order for the active profile:

1. `--profile NAME`
2. `SOLR_URL` (+ auth env vars) — ephemeral, unnamed
3. `SOLR_PROFILE` name
4. `default_profile` from `config.json`

## The `donotintercept` header

At Jibit, `solr.jibit.cloud` sits behind an Authelia + corporate proxy stack.
The example `.http` collections send `donotintercept: true` so intermediaries
leave the request alone. solr-cli sends it by default; disable per profile
with `--no-donotintercept` if your Solr is plain.
