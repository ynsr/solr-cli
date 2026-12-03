"""Typer CLI for solr-cli.

stdout carries command output only (JSON / tables); logs go to stderr.
Destructive commands are --yes-gated with --dry-run previews.

Exit codes: 0 success · 1 general/runtime · 2 usage · 3 network/timeout.
"""

from __future__ import annotations

import csv
import json
import os
import re
import sys
from pathlib import Path
from typing import Annotated, Any, List, Optional

import typer

from . import __version__, config as cfg, ops
from .cli_help import RichHelpGroup
from .client import NetworkError, SolrClient, SolrHTTPError
from .config import Profile

app = typer.Typer(
    name="solr-cli",
    cls=RichHelpGroup,
    help="""Multi-profile CLI for Apache Solr Cloud: query, facet, mutate, administer.

    \b
    Typical Projectx flow (orders = purchases/transfers, settlements = payouts):
      solr-cli collections --profile prd
      solr-cli schema orders --grep track --profile prd
      solr-cli select orders -q 'label:PURCHASE AND state:FINISHED' -l 20 --profile prd
      solr-cli facet orders --facet '{"byState":{"type":"terms","field":"state"}}' --profile prd
      solr-cli update orders MNT-1146577586594709539 --set 'merchant_code=4pPDZ' --yes --profile prd

    Destructive commands (update, delete-by-query) are --yes-gated with --dry-run.
    Exit codes: 0 ok, 1 runtime, 2 usage/refusal, 3 network.
    """,
    no_args_is_help=True,
    context_settings={"help_option_names": ["-h", "--help"]},
    pretty_exceptions_enable=False,
)
profile_app = typer.Typer(
    name="profile",
    help="Manage connection profiles (auth material stays in local files, mode 0600).",
    no_args_is_help=True,
    context_settings={"help_option_names": ["-h", "--help"]},
)
app.add_typer(profile_app, name="profile")

EXIT_GENERAL = 1
EXIT_USAGE = 2
EXIT_NETWORK = 3

# ---------------------------------------------------------------------------
# output helpers
# ---------------------------------------------------------------------------


def _echo_json(data: Any) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False, default=str))


def _err(msg: str) -> None:
    if os.environ.get("SOLR_CLI_QUIET"):
        return
    print(msg, file=sys.stderr)


def _fail(msg: str, code: int = EXIT_GENERAL) -> None:
    print(f"error: {msg}", file=sys.stderr)
    raise typer.Exit(code)


def _parse_json_arg(name: str, value: str | None) -> Any:
    if value is None:
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError as exc:
        _fail(f"--{name} is not valid JSON: {exc}", EXIT_USAGE)


def _parse_fields(spec: Optional[str]) -> List[str]:
    try:
        return ops.parse_field_spec(spec)
    except ops.OpError as exc:
        _fail(str(exc), EXIT_USAGE)


def _resolve(profile_name: Optional[str]) -> Profile:
    try:
        return cfg.resolve_profile(profile_name)
    except cfg.ProfileError as exc:
        _fail(str(exc), EXIT_USAGE)


def _collection(profile: Profile, collection: Optional[str]) -> str:
    name = collection or profile.default_collection
    if not name:
        _fail(
            f"no collection given and profile '{profile.name}' has no default_collection. "
            "Pass a collection argument or set one: solr-cli profile set "
            f"{profile.name} --collection <name>",
            EXIT_USAGE,
        )
    return name


# ---------------------------------------------------------------------------
# error handling wrapper
# ---------------------------------------------------------------------------


def _run(fn) -> Any:
    """Execute a client-calling closure, mapping exceptions to exit codes."""
    try:
        return fn()
    except ops.OpError as exc:
        _fail(str(exc), EXIT_USAGE)
    except cfg.ProfileError as exc:
        _fail(str(exc), EXIT_USAGE)
    except NetworkError as exc:
        _fail(str(exc), EXIT_NETWORK)
    except SolrHTTPError as exc:
        _fail(str(exc), EXIT_GENERAL)


# ---------------------------------------------------------------------------
# main callback (--version / --verbose / --quiet)
# ---------------------------------------------------------------------------


def _version_callback(value: bool) -> None:
    if value:
        print(f"solr-cli {__version__}")
        raise typer.Exit(0)


@app.callback()
def main_callback(
    version: Annotated[
        Optional[bool],
        typer.Option("--version", callback=_version_callback, is_eager=True, help="Show version and exit."),
    ] = None,
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Verbose request/response logging to stderr.")] = False,
    quiet: Annotated[bool, typer.Option("--quiet", "-q", help="Suppress non-essential stderr output.")] = False,
) -> None:
    if verbose:
        os.environ["SOLR_CLI_VERBOSE"] = "1"
    if quiet:
        os.environ["SOLR_CLI_QUIET"] = "1"


# ---------------------------------------------------------------------------
# profile subcommands
# ---------------------------------------------------------------------------


def _prompt_secret(prompt: str) -> str:
    import getpass

    value = getpass.getpass(prompt)
    if not value:
        _fail("empty value", EXIT_USAGE)
    return value


@profile_app.command("create")
def profile_create(
    name: str = typer.Argument(..., help="Profile name (used with --profile NAME)."),
    url: str = typer.Option(..., "--url", "-u", help="Solr base URL, e.g. https://solr.example.com"),
    auth_cookie: bool = typer.Option(False, "--auth-cookie", help="Prompt for an authelia_session-style cookie value."),
    cookie_name: str = typer.Option("authelia_session", "--cookie-name", help="Cookie name for --auth-cookie."),
    basic: bool = typer.Option(False, "--basic", help="Prompt for username/password (basic auth)."),
    collection: Optional[str] = typer.Option(None, "--collection", help="Default collection for this profile."),
    default: bool = typer.Option(False, "--default", "-d", help="Mark as the default profile."),
    verify_tls: bool = typer.Option(True, "--verify-tls/--no-verify-tls", help="Verify TLS certificates."),
    donotintercept: bool = typer.Option(True, "--donotintercept/--no-donotintercept", help="Send 'donotintercept: true' header (proxy bypass)."),
) -> None:
    """Create (or overwrite) a profile. Auth material is prompted, never a flag."""
    if auth_cookie and basic:
        _fail("choose either --auth-cookie or --basic, not both", EXIT_USAGE)
    kwargs: dict[str, Any] = dict(
        name=name,
        url=url.rstrip("/"),
        cookie_name=cookie_name,
        verify_tls=verify_tls,
        donotintercept=donotintercept,
        default_collection=collection,
    )
    if auth_cookie:
        kwargs["auth_cookie"] = _prompt_secret(f"auth cookie value for '{name}' ({cookie_name}): ")
    if basic:
        kwargs["username"] = input("username: ")
        kwargs["password"] = _prompt_secret("password: ")
    if not auth_cookie and not basic:
        _err(f"note: no auth material given — '{name}' saved without auth (fine for unauthenticated Solr).")
    existed = cfg.profile_path(name).is_file()
    try:
        profile = cfg.Profile(**kwargs)
        path = cfg.save_profile(profile)
    except cfg.ProfileError as exc:
        _fail(str(exc), EXIT_USAGE)
    _err(f"profile '{name}' saved to {path} (mode 0600){' (overwrote existing)' if existed else ''}")
    if default:
        cfg.set_default_profile_name(name)
        _err(f"default profile set to '{name}'")


@profile_app.command("set")
def profile_set(
    name: str = typer.Argument(..., help="Profile name."),
    url: Optional[str] = typer.Option(None, "--url", "-u", help="New base URL."),
    auth_cookie: bool = typer.Option(False, "--auth-cookie", help="Prompt for a new cookie value."),
    cookie_name: Optional[str] = typer.Option(None, "--cookie-name", help="New cookie name."),
    basic: bool = typer.Option(False, "--basic", help="Prompt for new username/password."),
    collection: Optional[str] = typer.Option(None, "--collection", help="New default collection ('' to clear)."),
    default: bool = typer.Option(False, "--default", "-d", help="Also mark as default."),
    verify_tls: Optional[bool] = typer.Option(None, "--verify-tls/--no-verify-tls"),
    donotintercept: Optional[bool] = typer.Option(None, "--donotintercept/--no-donotintercept"),
) -> None:
    """Update fields of an existing profile (only the given options change)."""
    try:
        profile = cfg.load_profile(name)
    except cfg.ProfileError as exc:
        _fail(str(exc), EXIT_USAGE)
    if url:
        profile.url = url.rstrip("/")
    if auth_cookie:
        profile.auth_cookie = _prompt_secret(f"new auth cookie value for '{name}': ")
    if cookie_name:
        profile.cookie_name = cookie_name
    if basic:
        profile.username = input("username: ")
        profile.password = _prompt_secret("password: ")
    if collection is not None:
        profile.default_collection = collection or None
    if verify_tls is not None:
        profile.verify_tls = verify_tls
    if donotintercept is not None:
        profile.donotintercept = donotintercept
    cfg.save_profile(profile)
    _err(f"profile '{name}' updated ({cfg.profile_path(name)})")
    if default:
        cfg.set_default_profile_name(name)
        _err(f"default profile set to '{name}'")


def _profile_show_or_list(name: Optional[str]) -> None:
    if name:
        try:
            p = cfg.load_profile(name)
        except cfg.ProfileError as exc:
            _fail(str(exc), EXIT_USAGE)
        _echo_json(p.redacted())
    else:
        profiles = cfg.list_profiles()
        if not profiles:
            _err("no profiles defined. Create one: solr-cli profile create <name> --url <url> --auth-cookie")
            return
        default_name = cfg.get_default_profile_name()
        for p in profiles:
            marker = "*" if p.name == default_name else " "
            auth = "cookie" if p.auth_cookie else ("basic" if p.username else "none")
            print(f"{marker} {p.name:<20} {auth:<7} {p.url}")


@profile_app.command("list", help="List profiles ('*' = default).")
def profile_list() -> None:
    _profile_show_or_list(None)


@profile_app.command("show", help="Show one profile (redacted).")
def profile_show(name: str = typer.Argument(..., help="Profile name.")) -> None:
    _profile_show_or_list(name)


@profile_app.command("use", help="Mark a profile as default.")
def profile_use(name: str = typer.Argument(..., help="Profile name.")) -> None:
    try:
        cfg.set_default_profile_name(name)
    except cfg.ProfileError as exc:
        _fail(str(exc), EXIT_USAGE)
    _err(f"default profile set to '{name}'")


@profile_app.command("remove", help="Remove a profile.")
def profile_remove(
    name: str = typer.Argument(..., help="Profile name."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation."),
) -> None:
    if not yes:
        typer.confirm(f"Remove profile '{name}'?", abort=True)
    try:
        cfg.delete_profile(name)
    except cfg.ProfileError as exc:
        _fail(str(exc), EXIT_USAGE)
    _err(f"profile '{name}' removed")


# ---------------------------------------------------------------------------
# query commands
# ---------------------------------------------------------------------------


@app.command("select")
def select(
    collection: str = typer.Argument(..., help="Collection/core name (e.g. orders)."),
    query: str = typer.Option(..., "--query", "-q", help="Solr query string, e.g. 'label:PURCHASE AND state:FINISHED' (use *:* for all)."),
    fq: List[str] = typer.Option(None, "--filter", "-fq", help="Filter query (repeatable)."),
    fields: Optional[str] = typer.Option(None, "--fields", "-f", help="Comma-separated field list, e.g. id,amount,created_at."),
    sort: Optional[str] = typer.Option(None, "--sort", "-s", help="Sort spec, e.g. 'created_at desc'."),
    limit: Optional[int] = typer.Option(None, "--limit", "-l", min=0, help="Max docs to return (Solr default: 10)."),
    offset: Optional[int] = typer.Option(None, "--offset", "-o", min=0, help="Cursor start (pagination)."),
    facet: Optional[str] = typer.Option(None, "--facet", help="JSON facet block, e.g. '{\"types\":{\"type\":\"terms\",\"field\":\"label\"}}'."),
    rows_zero: bool = typer.Option(False, "--rows-zero", help="Shorthand for limit=0 (facets-only queries)."),
    set_x: List[str] = typer.Option(None, "--set-x", help="Extra JSON Query API param KEY=JSON (repeatable), e.g. --set-x 'min_match=75%'."),
    raw_response: bool = typer.Option(False, "--raw", help="Print the full Solr response (incl. header) instead of the shaped one."),
    profile_name: Optional[str] = typer.Option(None, "--profile", "-p", envvar="SOLR_PROFILE", help="Profile to use."),
    timeout: Optional[float] = typer.Option(None, "--timeout", help="Per-request timeout in seconds."),
    retries: Optional[int] = typer.Option(None, "--retries", min=0, help="Retries on 5xx/429/timeouts."),
    retry_delay: Optional[float] = typer.Option(None, "--retry-delay", help="Initial backoff seconds (doubles per retry)."),
) -> None:
    """Query a collection (POST /solr/<collection>/select, JSON Query API).

    \b
    Real Projectx examples:
      # Finished purchases for one merchant, newest first
      solr-cli select orders -q 'label:PURCHASE AND state:FINISHED' \\
        --filter 'merchant_code:4pPDZ' -f id,amount,created_at \\
        -s 'created_at desc' -l 20 --profile prd

      # A specific purchase by its track id (find the exact field via: schema --grep)
      solr-cli select orders -q 'channel_manager_numeric_track_id:"123456789"' \\
        -f id,label,state,amount --profile prd

      # Count only — blast radius before any mutation
      solr-cli select settlements -q 'state:PENDING' -l 0 --profile prd

      # Page through everything, 100 at a time
      solr-cli select orders -q '*:*' -f id -l 100 --offset 100 --profile prd
    """
    profile = _resolve(profile_name)
    coll = _collection(profile, collection)
    fields_list = _parse_fields(fields)
    facet_obj = _parse_json_arg("facet", facet)
    extra: dict[str, Any] = {}
    for item in set_x or []:
        key, _, value = item.partition("=")
        if not key or not _:
            _fail(f"--set-x expects KEY=JSON, got {item!r}", EXIT_USAGE)
        extra[key.strip()] = _parse_json_arg(f"set-x {key}", value)

    try:
        body = ops.build_select_body(
            query,
            filter_queries=fq or None,
            fields=fields_list or None,
            sort=sort,
            limit=0 if rows_zero else limit,
            offset=offset,
            facet=facet_obj,
            extra=extra or None,
        )
    except ops.OpError as exc:
        _fail(str(exc), EXIT_USAGE)

    def do(client: SolrClient) -> None:
        raw = client.request(
            "POST",
            f"/solr/{coll}/select",
            json_body=body,
            params={"omitHeader": "true"} if not raw_response else None,
            retries=retries,
            retry_delay=retry_delay,
            timeout=timeout,
        )
        if raw_response:
            _echo_json(raw)
        else:
            _echo_json(ops.shape_response(raw))

    _run(lambda: do(SolrClient(profile)))


@app.command("doc")
def doc(
    collection: str = typer.Argument(..., help="Collection/core name."),
    doc_id: str = typer.Argument(..., help="Document id (uniqueKey)."),
    raw_response: bool = typer.Option(False, "--raw", help="Full Solr response."),
    profile_name: Optional[str] = typer.Option(None, "--profile", "-p", envvar="SOLR_PROFILE", help="Profile to use."),
    timeout: Optional[float] = typer.Option(None, "--timeout"),
    retries: Optional[int] = typer.Option(None, "--retries", min=0),
    retry_delay: Optional[float] = typer.Option(None, "--retry-delay"),
) -> None:
    """Fetch one document by id.

    \b
    Real Projectx examples:
      solr-cli doc orders PPG-1017452354136735771 --profile prd
      solr-cli doc settlements MNT-1146577586594709539 --profile prd
    """
    profile = _resolve(profile_name)
    coll = _collection(profile, collection)
    doc_id_escaped = doc_id.replace(":", r"\:")

    def do(client: SolrClient) -> None:
        raw = client.request(
            "POST",
            f"/solr/{coll}/select",
            json_body={"query": f"id:{doc_id_escaped}", "limit": 1},
            params={"omitHeader": "true"},
            retries=retries,
            retry_delay=retry_delay,
            timeout=timeout,
        )
        docs = raw.get("response", {}).get("docs", [])
        if raw_response:
            _echo_json(raw)
        elif not docs:
            _fail(f"no document with id {doc_id!r} in {coll}", EXIT_GENERAL)
        else:
            _echo_json(docs[0])

    _run(lambda: do(SolrClient(profile)))


@app.command("facet")
def facet(
    collection: str = typer.Argument(..., help="Collection/core name."),
    facet_block: str = typer.Option(..., "--facet", help="JSON facet object, e.g. '{\"types\":{\"type\":\"terms\",\"field\":\"label\"}}'."),
    query: str = typer.Option("*:*", "--query", "-q", help="Query to scope the facet computation."),
    fq: List[str] = typer.Option(None, "--filter", "-fq", help="Filter query (repeatable)."),
    sort: Optional[str] = typer.Option(None, "--sort"),
    profile_name: Optional[str] = typer.Option(None, "--profile", "-p", envvar="SOLR_PROFILE", help="Profile to use."),
    timeout: Optional[float] = typer.Option(None, "--timeout"),
    retries: Optional[int] = typer.Option(None, "--retries", min=0),
    retry_delay: Optional[float] = typer.Option(None, "--retry-delay"),
) -> None:
    """Run a JSON facet aggregation (always sends limit=0).

    \b
    Real Projectx examples:
      # Purchases per label for one merchant
      solr-cli facet orders --facet '{"byLabel":{"type":"terms","field":"label"}}' \\
        -q 'merchant_code:4pPDZ' --profile prd

      # Purchase states in a date window (buckets under facets.byState.buckets)
      solr-cli facet orders --facet '{"byState":{"type":"terms","field":"state"}}' \\
        -q 'label:PURCHASE AND created_at:[2026-08-01T00:00:00Z TO *]' --profile prd

      # Volume per PSP
      solr-cli facet orders --facet '{"byPsp":{"type":"terms","field":"psp"}}' \\
        -q 'label:PURCHASE AND state:FINISHED' --profile prd
    """
    profile = _resolve(profile_name)
    coll = _collection(profile, collection)
    facet_obj = _parse_json_arg("facet", facet_block)
    if not isinstance(facet_obj, dict):
        _fail("--facet must be a JSON object", EXIT_USAGE)

    try:
        body = ops.build_select_body(
            query,
            filter_queries=fq or None,
            sort=sort,
            limit=0,
            facet=facet_obj,
        )
    except ops.OpError as exc:
        _fail(str(exc), EXIT_USAGE)

    def do(client: SolrClient) -> None:
        raw = client.request(
            "POST",
            f"/solr/{coll}/select",
            json_body=body,
            params={"omitHeader": "true"},
            retries=retries,
            retry_delay=retry_delay,
            timeout=timeout,
        )
        _echo_json(ops.extract_facets(raw))

    _run(lambda: do(SolrClient(profile)))


# ---------------------------------------------------------------------------
# mutate commands (destructive: --yes-gated, --dry-run previews)
# ---------------------------------------------------------------------------


@app.command("update")
def update(
    collection: str = typer.Argument(..., help="Collection/core name."),
    doc_id: str = typer.Argument(..., help="Document id (uniqueKey) to update."),
    sets: List[str] = typer.Option(..., "--set", help="field=value (value parsed as JSON, falls back to string). Repeatable."),
    commit: bool = typer.Option(True, "--commit/--no-commit", help="Immediate commit after update."),
    commit_within: Optional[int] = typer.Option(None, "--commit-within", min=0, help="commitWithin ms (implies no immediate commit)."),
    overwrite: bool = typer.Option(True, "--overwrite/--no-overwrite", help="Solr overwrite param."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print the request that would be sent, don't send it."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip the confirmation prompt (required non-interactively)."),
    profile_name: Optional[str] = typer.Option(None, "--profile", "-p", envvar="SOLR_PROFILE", help="Profile to use."),
    timeout: Optional[float] = typer.Option(None, "--timeout"),
    retries: Optional[int] = typer.Option(None, "--retries", min=0),
    retry_delay: Optional[float] = typer.Option(None, "--retry-delay"),
) -> None:
    """Atomic update of one document's fields.

    \b
    Real Projectx examples:
      # Fix a merchant code on one purchase
      solr-cli update orders MNT-1146577586594709539 --set 'merchant_code=4pPDZ' --yes --profile prd

      # Several fields at once (values parse as JSON; quote strings)
      solr-cli update orders MNT-1146577586594709539 \\
        --set 'state=CANCELED' --set 'cancel_reason="duplicate"' --yes --profile prd

      # Bulk reindex-friendly: defer the commit instead of one per op
      solr-cli update orders MNT-1146577586594709539 --set 'state=CANCELED' \\
        --yes --no-commit --profile prd

    Preview the exact payload first with --dry-run (no request sent).
    """
    profile = _resolve(profile_name)
    coll = _collection(profile, collection)
    sets_dict = {s.split("=", 1)[0].strip(): s.split("=", 1)[1] for s in sets if "=" in s}
    if len(sets_dict) != len(sets):
        _fail("--set expects field=value", EXIT_USAGE)

    try:
        body = ops.build_atomic_update_body(doc_id, sets_dict, commit_within=commit_within)
    except ops.OpError as exc:
        _fail(str(exc), EXIT_USAGE)

    params: dict[str, str] = {"overwrite": "true" if overwrite else "false"}
    if commit_within is not None:
        commit = False
    if commit:
        params["commit"] = "true"

    if dry_run:
        _err("dry-run: would POST /solr/%s/update?%s" % (coll, "&".join(f"{k}={v}" for k, v in params.items())))
        _echo_json(body)
        return
    if not yes and not sys.stdin.isatty():
        _fail("refusing to update non-interactively without --yes (use --dry-run to preview)", EXIT_USAGE)
    if not yes and sys.stdin.isatty():
        _err("about to POST /solr/%s/update with:" % coll)
        _echo_json(body)
        typer.confirm("Proceed?", abort=True)

    def do(client: SolrClient) -> None:
        raw = client.request(
            "POST",
            f"/solr/{coll}/update",
            json_body=body,
            params=params,
            retries=retries,
            retry_delay=retry_delay,
            timeout=timeout,
        )
        _echo_json(raw)

    _run(lambda: do(SolrClient(profile)))


@app.command("delete-by-query")
def delete_by_query(
    collection: str = typer.Argument(..., help="Collection/core name."),
    query: str = typer.Argument(..., help="Query selecting documents to delete, e.g. 'label:TRANSFER_IN'."),
    commit: bool = typer.Option(True, "--commit/--no-commit", help="Immediate commit after delete."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print the XML that would be sent, don't send it."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip the confirmation prompt (required non-interactively)."),
    profile_name: Optional[str] = typer.Option(None, "--profile", "-p", envvar="SOLR_PROFILE", help="Profile to use."),
    timeout: Optional[float] = typer.Option(None, "--timeout"),
    retries: Optional[int] = typer.Option(None, "--retries", min=0),
    retry_delay: Optional[float] = typer.Option(None, "--retry-delay"),
) -> None:
    """Delete documents matching a query (sends XML <delete><query>).

    DANGEROUS: double-check with --dry-run first. Refuses '*:*'.

    \b
    Real Projectx examples — always count first, then dry-run, then fire:
      # 1. How many docs would this hit?
      solr-cli select orders -q 'label:TRANSFER_IN AND state:CANCELED' -l 0 --profile prd

      # 2. Preview the exact XML (nothing sent)
      solr-cli delete-by-query orders 'label:TRANSFER_IN AND state:CANCELED' --dry-run --profile prd

      # 3. Execute
      solr-cli delete-by-query orders 'label:TRANSFER_IN AND state:CANCELED' --yes --profile prd

      # A time-scoped cleanup on settlements
      solr-cli delete-by-query settlements \\
        'label:SETTLEMENT AND created_at:[2025-01-01T00:00:00Z TO 2025-02-01T00:00:00Z]' \\
        --yes --profile prd

    A bare term like label:PURCHASE matches every purchase EVER made — always
    add state/time/id scope.
    """
    profile = _resolve(profile_name)
    coll = _collection(profile, collection)
    try:
        xml = ops.build_delete_xml(query)
    except ops.OpError as exc:
        _fail(str(exc), EXIT_USAGE)

    params: dict[str, str] = {"commit": "true"} if commit else {}

    if dry_run:
        _err("dry-run: would POST /solr/%s/update%s with Content-Type: text/xml" % (coll, "?commit=true" if commit else ""))
        print(xml)
        return
    if not yes and not sys.stdin.isatty():
        _fail("refusing to delete non-interactively without --yes (use --dry-run to preview)", EXIT_USAGE)
    if not yes and sys.stdin.isatty():
        _err("about to delete documents matching:")
        print(xml)
        typer.confirm("Proceed?", abort=True)

    def do(client: SolrClient) -> None:
        raw = client.request(
            "POST",
            f"/solr/{coll}/update",
            data=xml,
            headers={"Content-Type": "text/xml"},
            params=params,
            retries=retries,
            retry_delay=retry_delay,
            timeout=timeout,
        )
        _echo_json(raw)

    _run(lambda: do(SolrClient(profile)))


# ---------------------------------------------------------------------------
# raw passthrough + admin
# ---------------------------------------------------------------------------


@app.command("raw")
def raw(
    path: str = typer.Argument(..., help="Path on the Solr server, e.g. /solr/orders/update or /api/cores."),
    method: str = typer.Option("GET", "-X", "--method", help="HTTP method."),
    data: Optional[str] = typer.Option(None, "--data", "-d", help="Request body as a string (JSON/XML — sent as-is)."),
    data_file: Optional[str] = typer.Option(None, "--data-file", help="Read request body from this file ('-' = stdin)."),
    header: List[str] = typer.Option(None, "-H", "--header", help="Extra header 'Name: value' (repeatable)."),
    param: List[str] = typer.Option(None, "--param", help="Extra query param KEY=VALUE (repeatable)."),
    profile_name: Optional[str] = typer.Option(None, "--profile", "-p", envvar="SOLR_PROFILE", help="Profile to use."),
    timeout: Optional[float] = typer.Option(None, "--timeout"),
    retries: Optional[int] = typer.Option(None, "--retries", min=0),
    retry_delay: Optional[float] = typer.Option(None, "--retry-delay"),
) -> None:
    """Raw HTTP passthrough to the Solr server (profile URL + auth applied).

    Escape hatch for anything the typed commands don't cover. Prints the
    parsed JSON response; on non-JSON responses the raw text is printed.

    \b
    Real Projectx examples:
      # Index a new purchase doc
      echo '{"add":{"doc":{"id":"PPG-TEST-1","label":"PURCHASE","state":"NEW","amount":1000},"commitWithin":1000}}' \\
        | solr-cli raw -X POST /solr/orders/update --data-file - --param commit=true --profile prd

      # Peek at the raw schema API (the schema command wraps the common case)
      solr-cli raw -X GET /solr/orders/admin/file \\
        --param file=managed-schema --param contentType=application/xml --profile prd

      # Luke / schema introspection
      solr-cli raw -X GET /solr/orders/schema/fields --profile prd
    """
    profile = _resolve(profile_name)
    if not path.startswith("/"):
        _fail(f"path must start with / (got {path!r})", EXIT_USAGE)
    method = method.upper()
    if method not in {"GET", "POST", "PUT", "DELETE", "HEAD", "PATCH"}:
        _fail(f"unsupported method {method!r}", EXIT_USAGE)

    body: Optional[str] = data
    if data_file == "-":
        body = sys.stdin.read()
    elif data_file:
        body = Path(data_file).read_text(encoding="utf-8")

    headers: dict[str, str] = {}
    for h in header or []:
        name, sep, value = h.partition(":")
        if not sep or not name.strip():
            _fail(f"-H expects 'Name: value', got {h!r}", EXIT_USAGE)
        headers[name.strip()] = value.strip()

    params: dict[str, str] = {}
    for p in param or []:
        key, sep, value = p.partition("=")
        if not sep:
            _fail(f"--param expects KEY=VALUE, got {p!r}", EXIT_USAGE)
        params[key.strip()] = value

    def do(client: SolrClient) -> None:
        try:
            result = client.request(
                method,
                path,
                data=body,
                headers=headers or None,
                params=params or None,
                retries=retries,
                retry_delay=retry_delay,
                timeout=timeout,
            )
            _echo_json(result)
        except SolrHTTPError as exc:
            # raw may legitimately target non-JSON endpoints: fall back to text.
            if exc.body is not None and exc.status_code < 500:
                print(exc.body)
                raise typer.Exit(0)
            raise

    _run(lambda: do(SolrClient(profile)))


@app.command("collections")
def collections(
    raw_response: bool = typer.Option(False, "--raw", help="Full API response."),
    profile_name: Optional[str] = typer.Option(None, "--profile", "-p", envvar="SOLR_PROFILE", help="Profile to use."),
    timeout: Optional[float] = typer.Option(None, "--timeout"),
    retries: Optional[int] = typer.Option(None, "--retries", min=0),
    retry_delay: Optional[float] = typer.Option(None, "--retry-delay"),
) -> None:
    """List collections on the server (Solr Cloud LISTCOLLECTIONS API).

    \b
    Real Projectx examples:
      solr-cli collections --profile prd            # orders, settlements
      solr-cli collections --raw --profile prd      # full API response
    """
    profile = _resolve(profile_name)

    def do(client: SolrClient) -> None:
        raw = client.get_json("/solr/admin/collections", params={"action": "LISTCOLLECTIONS"})
        if raw_response:
            _echo_json(raw)
        else:
            names = raw.get("collections", [])
            for name in names:
                print(name)

    _run(lambda: do(SolrClient(profile)))


@app.command("schema")
def schema(
    collection: str = typer.Argument(..., help="Collection/core whose schema to fetch."),
    fmt: str = typer.Option("csv", "--format", "-F", help="Output format: csv (default, headers) | json | xml."),
    grep: Optional[str] = typer.Option(None, "--grep", "-g", help="Case-insensitive substring or /regex/ filter on field names."),
    profile_name: Optional[str] = typer.Option(None, "--profile", "-p", envvar="SOLR_PROFILE", help="Profile to use."),
    timeout: Optional[float] = typer.Option(None, "--timeout", help="Per-request timeout in seconds."),
    retries: Optional[int] = typer.Option(None, "--retries", min=0, help="Retries on 5xx/429/timeouts."),
    retry_delay: Optional[float] = typer.Option(None, "--retry-delay", help="Initial backoff seconds (doubles per retry)."),
) -> None:
    """Fetch the LIVE schema from the server and print its <field> elements only.

    Reads /solr/<collection>/admin/file?file=managed-schema from the server —
    never a local file — so the output is always the deployed truth. Only
    concrete <field> elements are returned: no dynamicField, fieldType,
    copyField, or anything else.

    Default output is CSV with a header row. Columns are the union of the
    fields' attributes (name, type first, then the rest in first-seen order);
    a field lacking an attribute gets an empty cell. -F json for jq; -F xml
    for schema-file style <field .../> lines.

    Examples:
      # All fields of the orders collection (CSV with headers)
      solr-cli schema orders --profile prd

      # As JSON for jq
      solr-cli schema orders -F json --profile prd | jq '.[] | {name, type}'

      # As raw <field .../> XML lines (schema-file style)
      solr-cli schema orders -F xml --profile prd

      # Find the right field name before writing a query
      solr-cli schema orders --grep track_id --profile prd
    """
    profile = _resolve(profile_name)
    coll = _collection(profile, collection)
    fmt_l = fmt.lower()
    if fmt_l not in {"csv", "json", "xml"}:
        _fail(f"--format must be 'csv', 'json', or 'xml' (got {fmt!r})", EXIT_USAGE)

    def do(client: SolrClient) -> None:
        xml_text = client.get_text(
            f"/solr/{coll}/admin/file",
            params={"file": "managed-schema", "contentType": "application/xml; charset=utf-8"},
            retries=retries,
            retry_delay=retry_delay,
            timeout=timeout,
        )
        fields = ops.parse_schema_fields(xml_text)
        if grep:
            g = grep.strip()
            if g.startswith("/") and g.endswith("/") and len(g) > 2:
                pattern = re.compile(g[1:-1], re.IGNORECASE)
                fields = [f for f in fields if pattern.search(f.get("name", ""))]
            else:
                needle = g.lower()
                fields = [f for f in fields if needle in f.get("name", "").lower()]
        if fmt_l == "xml":
            print("<schema>")
            for f in fields:
                print(f"  {ops.field_to_xml(f)}")
            print("</schema>")
        elif fmt_l == "json":
            _echo_json(fields)
        else:
            # CSV: header row = union of attributes, name/type first
            keys: list[str] = []
            for f in fields:
                for k in f:
                    if k not in keys:
                        keys.append(k)
            ordered = [k for k in ("name", "type") if k in keys] + [k for k in keys if k not in ("name", "type")]
            w = csv.writer(sys.stdout)
            w.writerow(ordered)
            for f in fields:
                w.writerow([f.get(k, "") for k in ordered])

    _run(lambda: do(SolrClient(profile)))


def main() -> None:
    app()


if __name__ == "__main__":
    main()
