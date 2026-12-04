"""Agent-grade rich --help / -h engine for solr-cli (strict man-page vs compact TTY)."""
from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass

import typer._click as click
import typer.core

COMPACT_TIP = "Tip: pass --help-full (or pipe) for full agent/man-page reference."
ALLOWED_SAFETY_TAGS = frozenset({
    "read-only",
    "mutates-local",
    "mutates-remote",
    "destructive",
    "idempotent",
    "invokes-harness",
})

_DIRECT_HELP_FLAGS = {"--help-full": "full", "--help-compact": "compact", "--help-json": "json"}
_MODIFIER_FLAGS = {"--full": "full", "--compact": "compact", "--concise": "compact", "--json": "json"}
_ROOT_GLOBAL_OPTS = frozenset({"-h", "--help", "--help-full", "--help-compact", "--help-json", "--version"})


@dataclass(frozen=True)
class HelpMeta:
    summary: str
    panel: str = "Commands"
    safety: tuple[str, ...] = ("read-only",)
    required: str = "none"
    key_flags: str = "none"
    constraints: str = "none"
    examples: tuple[str, ...] = ()
    output_shape: str = ""
    env_vars: str = ""


@dataclass(frozen=True)
class GroupMeta:
    summary: str
    workflow: str = ""


WORKFLOWS: tuple[tuple[str, str], ...] = (
    (
        "Schema-First Query",
        "solr-cli collections --profile prod -> solr-cli schema orders --grep track --profile prod "
        "-> solr-cli select orders -q 'label:PURCHASE AND state:FINISHED' -f id,amount -l 20 --profile prod",
    ),
    (
        "Facet Aggregation",
        "solr-cli facet orders --facet '{\"byState\":{\"type\":\"terms\",\"field\":\"state\"}}' --profile prod",
    ),
    (
        "Safe Mutation",
        "solr-cli doc orders DOC-123 --profile prod -> solr-cli update orders DOC-123 --set 'state=DONE' --dry-run "
        "-> solr-cli update orders DOC-123 --set 'state=DONE' --yes",
    ),
)

PANEL_ORDER: tuple[str, ...] = ("Query & Schema", "Mutations & Raw", "Profiles")

CONTRACT_GOTCHAS: tuple[tuple[str, str], ...] = (
    ("Output:", "stdout = JSON only (no --json flag needed); logs go to stderr."),
    ("Profiles:", "--profile NAME > ephemeral (SOLR_URL + auth env) > $SOLR_PROFILE > default_profile."),
    ("Cookie auth:", "--auth-cookie reads stdin (`printf '%s\\n' \"$SOLR_AUTH_COOKIE\" | solr-cli profile create ...`); SOLR_AUTH_COOKIE is ephemeral-only, NOT read by profile create/set. 302/401 = expired cookie."),
    ("Safe mutate:", "Always --dry-run before --yes on update/delete-by-query; delete-by-query kills by query scope (prefer id: scope)."),
    ("Facet shape:", "facet sends limit=0 and returns `facets` (not `response`); don't look for docs there."),
    ("Query syntax:", "Quote multi-word Lucene values ('label:\"A B\"'); --set-x values must be valid JSON (--set-x 'cursorMark=\"*\"')."),
    ("Retries/Proxy:", "429/5xx/connect retry automatically (--retries 3); bypass local proxy via NO_PROXY."),
    ("Help mode:", "Non-TTY defaults to full; TTY defaults to compact (--help-full / --help-compact / --help-json / SOLR_CLI_HELP=full|compact)."),
    ("Exit codes:", "0=ok | 1=runtime (inspect stderr/use --verbose) | 2=usage/refusal (check --yes/--dry-run or --help) | 3=network/timeout (check URL/NO_PROXY/cookie, or --retries)."),
)

GROUP_META: dict[str, GroupMeta] = {
    "profile": GroupMeta(
        "Manage connection profiles (0600 files under ~/.config/solr-cli/profiles/).",
        "solr-cli profile create prod --url https://solr.example.com --collection orders --default -> solr-cli profile list",
    ),
}

HELP_META: dict[str, HelpMeta] = {
    "collections": HelpMeta(
        summary="List collections on the active Solr cluster.",
        panel="Query & Schema",
        safety=("read-only",),
        key_flags="--raw, --profile",
        constraints="Uses active profile.",
        examples=("solr-cli collections --profile prod",),
        output_shape="newline-separated collection names (or raw JSON object with --raw)",
        env_vars="SOLR_PROFILE, SOLR_URL, SOLR_AUTH_COOKIE",
    ),
    "schema": HelpMeta(
        summary="Fetch LIVE managed-schema fields from Solr (/solr/<coll>/admin/file).",
        panel="Query & Schema",
        safety=("read-only",),
        required="<collection>",
        key_flags="--grep <substr|/regex/>, -F/--format csv|json|xml, --profile",
        constraints="Returns concrete <field> elements only (no dynamicField/fieldType/copyField); CSV with header by default.",
        examples=("solr-cli schema orders --grep track --profile prod", "solr-cli schema orders -F json --profile prod"),
        output_shape="CSV with header row by default (name,type,...); JSON array with -F json; <schema><field .../></schema> with -F xml",
        env_vars="SOLR_PROFILE, SOLR_URL, SOLR_AUTH_COOKIE",
    ),
    "select": HelpMeta(
        summary="Query Solr documents via JSON Query API.",
        panel="Query & Schema",
        safety=("read-only",),
        required="<collection> -q <lucene>",
        key_flags="-fq/--filter, -f/--fields, -l/--limit, -o/--offset, --sort, --facet, --rows-zero, --set-x <KEY=JSON>, --raw, --profile",
        constraints="Multi-word Lucene values need quotes; --set-x takes valid JSON values.",
        examples=(
            "solr-cli select orders -q 'label:PURCHASE AND state:FINISHED' -f id,amount -l 20 --profile prod",
            "solr-cli select orders -q '*:*' --set-x 'cursorMark=\"*\"' --sort 'id asc' --profile prod",
        ),
        output_shape="JSON {numFound, start, docs: [...]} (or full Solr response with --raw)",
        env_vars="SOLR_PROFILE, SOLR_URL, SOLR_AUTH_COOKIE",
    ),
    "doc": HelpMeta(
        summary="Fetch one document by ID.",
        panel="Query & Schema",
        safety=("read-only",),
        required="<collection> <id>",
        key_flags="--raw, --profile",
        constraints="Direct lookup by uniqueKey.",
        examples=("solr-cli doc orders DOC-123 --profile prod",),
        output_shape="single JSON document object (or full Solr response with --raw)",
        env_vars="SOLR_PROFILE, SOLR_URL, SOLR_AUTH_COOKIE",
    ),
    "facet": HelpMeta(
        summary="Run JSON Facet aggregations on a collection.",
        panel="Query & Schema",
        safety=("read-only",),
        required="<collection> --facet <json>",
        key_flags="-q <lucene>, -fq/--filter, --sort, --profile",
        constraints="Always sends limit=0; response contains `facets` (not `response`).",
        examples=("solr-cli facet orders --facet '{\"byLabel\":{\"type\":\"terms\",\"field\":\"label\"}}' --profile prod",),
        output_shape="JSON object from Solr `facets` key (buckets under facets.<name>.buckets)",
        env_vars="SOLR_PROFILE, SOLR_URL, SOLR_AUTH_COOKIE",
    ),
    "update": HelpMeta(
        summary="Atomic field update on one document by ID.",
        panel="Mutations & Raw",
        safety=("destructive", "mutates-remote", "idempotent"),
        required="<collection> <id> --set <field=val>",
        key_flags="--dry-run, --yes, --no-commit, --commit-within, --profile",
        constraints="Refuses without --yes (exit 2); always preview with --dry-run first.",
        examples=(
            "solr-cli update orders DOC-123 --set 'state=DONE' --dry-run --profile prod",
            "solr-cli update orders DOC-123 --set 'state=DONE' --yes --profile prod",
        ),
        env_vars="SOLR_PROFILE, SOLR_URL, SOLR_AUTH_COOKIE",
    ),
    "delete-by-query": HelpMeta(
        summary="Delete documents matching a Lucene query.",
        panel="Mutations & Raw",
        safety=("destructive", "mutates-remote", "idempotent"),
        required="<collection> <query>",
        key_flags="--dry-run, --yes, --no-commit, --profile",
        constraints="Kills by query scope (prefer id: scope); refuses without --yes (exit 2); always --dry-run first.",
        examples=("solr-cli delete-by-query orders 'id:DOC-123' --dry-run --profile prod",),
        env_vars="SOLR_PROFILE, SOLR_URL, SOLR_AUTH_COOKIE",
    ),
    "raw": HelpMeta(
        summary="Arbitrary HTTP call against the active Solr profile.",
        panel="Mutations & Raw",
        safety=("mutates-remote",),
        required="<path>",
        key_flags="-X/--method, -d/--data, --data-file, -H/--header, --param k=v, --profile",
        constraints="Path is relative to Solr base URL; profile auth and headers applied automatically.",
        examples=("solr-cli raw -X POST /solr/orders/update --data-file payload.json --param commit=true --profile prod",),
        env_vars="SOLR_PROFILE, SOLR_URL, SOLR_AUTH_COOKIE",
    ),
    "profile create": HelpMeta(
        summary="Create a connection profile (mode 0600).",
        panel="Profiles",
        safety=("mutates-local", "idempotent"),
        required="<name> --url <url>",
        key_flags="--collection, --default, --auth-cookie, --cookie-name, --basic, --no-verify-tls, --no-donotintercept",
        constraints="--auth-cookie reads stdin non-interactively; SOLR_AUTH_COOKIE env is NOT read here.",
        examples=("printf '%s\\n' \"$SOLR_AUTH_COOKIE\" | solr-cli profile create prod --url https://solr.example.com --collection orders --default --auth-cookie",),
        env_vars="SOLR_CLI_CONFIG_DIR",
    ),
    "profile set": HelpMeta(
        summary="Update an existing profile (or refresh --auth-cookie via stdin).",
        panel="Profiles",
        safety=("mutates-local", "idempotent"),
        required="<name>",
        key_flags="--url, --collection, --default, --auth-cookie, --cookie-name, --basic, --no-verify-tls, --no-donotintercept",
        constraints="Only supplied fields are updated.",
        examples=("printf '%s\\n' \"$SOLR_AUTH_COOKIE\" | solr-cli profile set prod --auth-cookie",),
        env_vars="SOLR_CLI_CONFIG_DIR",
    ),
    "profile list": HelpMeta(
        summary="List saved profiles (no secrets).",
        panel="Profiles",
        safety=("read-only",),
        examples=("solr-cli profile list",),
        output_shape="text lines: '<marker> <name> <auth> <url>' ('*' = default)",
        env_vars="SOLR_CLI_CONFIG_DIR",
    ),
    "profile show": HelpMeta(
        summary="Show one profile's non-secret configuration.",
        panel="Profiles",
        safety=("read-only",),
        required="<name>",
        examples=("solr-cli profile show prod",),
        output_shape="JSON object with redacted profile fields (no secrets)",
        env_vars="SOLR_CLI_CONFIG_DIR",
    ),
    "profile use": HelpMeta(
        summary="Set the default profile.",
        panel="Profiles",
        safety=("mutates-local", "idempotent"),
        required="<name>",
        examples=("solr-cli profile use prod",),
        env_vars="SOLR_CLI_CONFIG_DIR",
    ),
    "profile remove": HelpMeta(
        summary="Delete a saved profile.",
        panel="Profiles",
        safety=("destructive", "mutates-local", "idempotent"),
        required="<name>",
        key_flags="--yes",
        examples=("solr-cli profile remove staging",),
        env_vars="SOLR_CLI_CONFIG_DIR",
    ),
}


def preprocess_help_args(args: list[str]) -> tuple[list[str], str | None]:
    head = args[: args.index("--")] if "--" in args else args
    has_intent = any(t in ("-h", "--help") or t in _DIRECT_HELP_FLAGS for t in head)
    cleaned: list[str] = []
    mode: str | None = None
    for idx, tok in enumerate(args):
        if tok == "--":
            cleaned.extend(args[idx:])
            break
        if tok in _DIRECT_HELP_FLAGS:
            mode = _DIRECT_HELP_FLAGS[tok]
            if "--help" not in cleaned and "-h" not in cleaned:
                cleaned.append("--help")
            continue
        if has_intent and tok in _MODIFIER_FLAGS:
            mode = _MODIFIER_FLAGS[tok]
            continue
        cleaned.append(tok)
    return cleaned, mode


def resolve_help_mode(ctx: click.Context, env: Mapping[str, str] | None = None, is_tty: bool | None = None) -> str:
    explicit = ctx.find_root().meta.get("help_mode")
    if explicit in {"full", "compact", "json"}:
        return str(explicit)
    environ = env if env is not None else os.environ
    for var in ("SOLR_CLI_HELP", "CLI_HELP_MODE"):
        val = (environ.get(var) or "").strip().lower()
        if val in {"full", "compact", "json"}:
            return val
    return "compact" if (sys.stdout.isatty() if is_tty is None else is_tty) else "full"


def _is_argument(p: click.Parameter) -> bool:
    return getattr(p, "param_type_name", None) == "argument"


def _param_label(p: click.Parameter) -> str:
    if _is_argument(p):
        return f"<{p.name}>" if p.required else f"[{p.name}]"
    opts = "/".join(list(p.opts) + list(p.secondary_opts))
    if not getattr(p, "is_flag", False):
        opts = f"{opts} <{getattr(p.type, 'name', 'value')}>"
    return opts


def _render_block(name: str, meta: HelpMeta | None, fallback: str) -> list[str]:
    summary = meta.summary if meta else ((fallback.splitlines() or [""])[0])
    if not meta:
        return [f"  {name} — {summary}"]
    lines = [f"  {name} [{', '.join(meta.safety)}] — {summary}"]
    parts: list[str] = []
    if meta.required and meta.required != "none":
        parts.append(f"req: {meta.required}")
    if meta.key_flags and meta.key_flags != "none":
        parts.append(f"flags: {meta.key_flags}")
    if meta.constraints and meta.constraints != "none":
        parts.append(f"note: {meta.constraints}")
    if parts:
        lines.append(f"    {' | '.join(parts)}")
    if meta.examples:
        lines.append(f"    ex: {' ; '.join(meta.examples)}")
    return lines


def _render_group_stub(label: str, full_path: str, sub: typer.core.TyperGroup, prog: str) -> list[str]:
    gmeta = GROUP_META.get(full_path)
    summary = gmeta.summary if gmeta else ((sub.help or "").splitlines() or [""])[0]
    lines = [f"  {label} (group) — {summary}  (details: {prog} {full_path} --help-full)"]
    if gmeta and gmeta.workflow:
        lines.append(f"    flow: {gmeta.workflow}")
    return lines


def format_root_full(group: typer.core.TyperGroup, ctx: click.Context) -> str:
    prog = ctx.info_name or "solr-cli"
    out = [
        "NAME: solr-cli — Multi-profile CLI for Apache Solr Cloud: query, facet, mutate, administer.",
        f"USAGE: {prog} [OPTIONS] COMMAND [ARGS]...  (global: --version, -h/--help, --help-full, --help-compact, --help-json)",
        "",
        "WORKFLOWS",
    ]
    for idx, (title, chain) in enumerate(WORKFLOWS, 1):
        out.append(f"  {idx}. {title}: {chain}")
    by_panel: dict[str, list[tuple[str, click.Command]]] = {p: [] for p in PANEL_ORDER}
    other: list[tuple[str, click.Command]] = []
    for name in group.list_commands(ctx):
        sub = group.get_command(ctx, name)
        if sub is None or sub.hidden:
            continue
        meta = HELP_META.get(name)
        panel = meta.panel if meta else ("Profiles" if name in GROUP_META else "")
        (by_panel[panel] if panel in by_panel else other).append((name, sub))
    out.extend(["", "COMMANDS"])
    for panel in [*PANEL_ORDER, *(["Other"] if other else [])]:
        items = by_panel.get(panel, other if panel == "Other" else [])
        if not items:
            continue
        out.append(f"  [{panel}]")
        for name, sub in items:
            if isinstance(sub, typer.core.TyperGroup):
                out.extend(_render_group_stub(name, name, sub, prog))
            else:
                out.extend(_render_block(name, HELP_META.get(name), sub.help or ""))
        out.append("")
    out.append("CONTRACT & GOTCHAS")
    out.extend(f"  {k:<14} {v}" for k, v in CONTRACT_GOTCHAS)
    return "\n".join(out).rstrip() + "\n"


def format_group_full(group: typer.core.TyperGroup, ctx: click.Context, path: str) -> str:
    gmeta = GROUP_META.get(path)
    summary = gmeta.summary if gmeta else ((group.help or "").splitlines() or [""])[0]
    prog = ctx.find_root().info_name or "solr-cli"
    usage = f"USAGE: {ctx.command_path} SUBCOMMAND [ARGS]..."
    if gmeta and gmeta.workflow:
        usage += f" | WORKFLOW: {gmeta.workflow}"
    out = [f"NAME: {ctx.command_path} — {summary}", usage, "", "SUBCOMMANDS"]
    for name in group.list_commands(ctx):
        sub = group.get_command(ctx, name)
        if sub is not None and not sub.hidden:
            full = f"{path} {name}".strip()
            if isinstance(sub, typer.core.TyperGroup):
                out.extend(_render_group_stub(full, full, sub, prog))
            else:
                out.extend(_render_block(full, HELP_META.get(full), sub.help or ""))
    return "\n".join(out).rstrip() + "\n"


def format_leaf_full(cmd: click.Command, ctx: click.Context, path: str) -> str:
    meta = HELP_META.get(path)
    summary = meta.summary if meta else ((cmd.help or "").splitlines() or [""])[0]
    arg_str = " ".join(_param_label(p) for p in cmd.params if _is_argument(p))
    out = [
        f"NAME: {ctx.command_path} — {summary}",
        f"USAGE: {ctx.command_path} [OPTIONS]" + (f" {arg_str}" if arg_str else ""),
    ]
    if meta:
        safety_line = f"SAFETY: [{', '.join(meta.safety)}]"
        if meta.constraints and meta.constraints != "none":
            safety_line += f" | CONSTRAINTS: {meta.constraints}"
        out.append(safety_line)
        if meta.output_shape:
            out.append(f"OUTPUT: {meta.output_shape}")
        if meta.env_vars:
            out.append(f"ENV: {meta.env_vars} (precedence: flag > env > profile > default)")
    args_list = [p for p in cmd.params if _is_argument(p)]
    opts_list = [
        p
        for p in cmd.params
        if not _is_argument(p)
        and not getattr(p, "hidden", False)
        and not (set(p.opts) & _ROOT_GLOBAL_OPTS)
    ]
    if args_list:
        out.extend(["", "ARGUMENTS"])
        for p in args_list:
            req = "required" if p.required else f"optional, default={p.default}"
            out.append(f"  {_param_label(p):<20} ({req}) {getattr(p, 'help', '') or ''}")
    if opts_list:
        out.extend(["", "OPTIONS"])
        for p in opts_list:
            req = "required" if p.required else (f"default={p.default}" if p.default is not None and p.default is not False else "optional")
            out.append(f"  {_param_label(p):<30} [{req}] {getattr(p, 'help', '') or ''}")
    if meta and meta.examples:
        out.extend(["", f"EXAMPLES: {' ; '.join(meta.examples)}"])
    return "\n".join(out).rstrip() + "\n"


def _leaf_json_dict(cmd: click.Command, ctx: click.Context, path: str) -> dict[str, object]:
    meta = HELP_META.get(path)
    summary = meta.summary if meta else ((cmd.help or "").splitlines() or [""])[0]
    args_list = [
        {
            "name": p.name,
            "required": bool(p.required),
            "default": p.default,
            "help": getattr(p, "help", "") or "",
        }
        for p in cmd.params
        if _is_argument(p)
    ]
    opts_list = [
        {
            "opts": list(p.opts),
            "secondary_opts": list(p.secondary_opts),
            "type": getattr(p.type, "name", "value"),
            "required": bool(p.required),
            "default": p.default,
            "is_flag": bool(getattr(p, "is_flag", False)),
            "help": getattr(p, "help", "") or "",
        }
        for p in cmd.params
        if not _is_argument(p)
        and not getattr(p, "hidden", False)
        and not (set(p.opts) & _ROOT_GLOBAL_OPTS)
    ]
    return {
        "kind": "command",
        "name": ctx.command_path,
        "path": path,
        "summary": summary,
        "safety": list(meta.safety) if meta else [],
        "constraints": meta.constraints if meta and meta.constraints != "none" else "",
        "output_shape": meta.output_shape if meta else "",
        "env_vars": meta.env_vars if meta else "",
        "arguments": args_list,
        "options": opts_list,
        "examples": list(meta.examples) if meta else [],
    }


def format_root_json(group: typer.core.TyperGroup, ctx: click.Context) -> str:
    prog = ctx.info_name or "solr-cli"
    commands: list[dict[str, object]] = []
    for name in group.list_commands(ctx):
        sub = group.get_command(ctx, name)
        if sub is None or sub.hidden:
            continue
        if isinstance(sub, typer.core.TyperGroup):
            gmeta = GROUP_META.get(name)
            commands.append({
                "name": name,
                "kind": "group",
                "panel": "Profiles" if name in GROUP_META else "Other",
                "summary": gmeta.summary if gmeta else ((sub.help or "").splitlines() or [""])[0],
                "workflow": gmeta.workflow if gmeta else "",
            })
        else:
            meta = HELP_META.get(name)
            commands.append({
                "name": name,
                "kind": "command",
                "panel": meta.panel if meta else "Other",
                "summary": meta.summary if meta else ((sub.help or "").splitlines() or [""])[0],
                "safety": list(meta.safety) if meta else [],
                "output_shape": meta.output_shape if meta else "",
                "env_vars": meta.env_vars if meta else "",
                "examples": list(meta.examples) if meta else [],
            })
    payload = {
        "kind": "root",
        "name": prog,
        "summary": "Multi-profile CLI for Apache Solr Cloud: query, facet, mutate, administer.",
        "global_options": sorted(_ROOT_GLOBAL_OPTS),
        "workflows": [{"name": t, "chain": c} for t, c in WORKFLOWS],
        "commands": commands,
        "contract": {k.rstrip(":").lower().replace(" ", "_"): v for k, v in CONTRACT_GOTCHAS},
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def format_group_json(group: typer.core.TyperGroup, ctx: click.Context, path: str) -> str:
    gmeta = GROUP_META.get(path)
    summary = gmeta.summary if gmeta else ((group.help or "").splitlines() or [""])[0]
    subcommands: list[dict[str, object]] = []
    for name in group.list_commands(ctx):
        sub = group.get_command(ctx, name)
        if sub is None or sub.hidden:
            continue
        full = f"{path} {name}".strip()
        if isinstance(sub, typer.core.TyperGroup):
            sgmeta = GROUP_META.get(full)
            subcommands.append({
                "name": name,
                "path": full,
                "kind": "group",
                "summary": sgmeta.summary if sgmeta else ((sub.help or "").splitlines() or [""])[0],
                "workflow": sgmeta.workflow if sgmeta else "",
            })
        else:
            meta = HELP_META.get(full)
            subcommands.append({
                "name": name,
                "path": full,
                "kind": "command",
                "summary": meta.summary if meta else ((sub.help or "").splitlines() or [""])[0],
                "safety": list(meta.safety) if meta else [],
                "output_shape": meta.output_shape if meta else "",
                "env_vars": meta.env_vars if meta else "",
                "examples": list(meta.examples) if meta else [],
            })
    payload = {
        "kind": "group",
        "name": ctx.command_path,
        "path": path,
        "summary": summary,
        "workflow": gmeta.workflow if gmeta else "",
        "subcommands": subcommands,
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def format_leaf_json(cmd: click.Command, ctx: click.Context, path: str) -> str:
    return json.dumps(_leaf_json_dict(cmd, ctx, path), indent=2, ensure_ascii=False) + "\n"


class RichHelpCommand(typer.core.TyperCommand):
    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        cleaned, mode = preprocess_help_args(list(args))
        if mode is not None:
            ctx.find_root().meta["help_mode"] = mode
        return super().parse_args(ctx, cleaned)

    def format_help(self, ctx: click.Context, formatter: click.HelpFormatter) -> None:
        mode = resolve_help_mode(ctx)
        path = ctx.command_path.split(" ", 1)[1] if " " in ctx.command_path else ""
        if mode == "json":
            formatter.write(format_leaf_json(self, ctx, path))
            return
        if mode == "full":
            formatter.write(format_leaf_full(self, ctx, path))
            return
        super().format_help(ctx, formatter)
        formatter.write(f"\n{COMPACT_TIP}\n")


class RichHelpGroup(typer.core.TyperGroup):
    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        cleaned, mode = preprocess_help_args(list(args))
        if mode is not None:
            ctx.find_root().meta["help_mode"] = mode
        if not cleaned and self.no_args_is_help and not ctx.resilient_parsing:
            click.echo(ctx.get_help(), color=ctx.color)
            ctx.exit(0)
        return super().parse_args(ctx, cleaned)

    def get_command(self, ctx: click.Context, cmd_name: str) -> click.Command | None:
        cmd = super().get_command(ctx, cmd_name)
        if cmd is not None:
            upgrade_command_tree(cmd)
        return cmd

    def format_help(self, ctx: click.Context, formatter: click.HelpFormatter) -> None:
        mode = resolve_help_mode(ctx)
        path = ctx.command_path.split(" ", 1)[1] if " " in ctx.command_path else ""
        if mode == "json":
            formatter.write(format_root_json(self, ctx) if not path else format_group_json(self, ctx, path))
            return
        if mode == "full":
            formatter.write(format_root_full(self, ctx) if not path else format_group_full(self, ctx, path))
            return
        super().format_help(ctx, formatter)
        formatter.write(f"\n{COMPACT_TIP}\n")


def upgrade_command_tree(cmd: click.Command) -> None:
    if isinstance(cmd, typer.core.TyperGroup) and not isinstance(cmd, RichHelpGroup):
        cmd.__class__ = RichHelpGroup
    elif isinstance(cmd, typer.core.TyperCommand) and not isinstance(cmd, RichHelpCommand):
        cmd.__class__ = RichHelpCommand
    cs = dict(cmd.context_settings or {})
    cs["help_option_names"] = ["-h", "--help"]
    cmd.context_settings = cs
    if isinstance(cmd, typer.core.TyperGroup):
        for sub in (cmd.commands or {}).values():
            upgrade_command_tree(sub)
