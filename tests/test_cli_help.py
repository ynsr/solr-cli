"""Tests for agent-grade rich --help / -h output in solr-cli."""
from __future__ import annotations

import json
import re

import typer
import typer._click as click
from typer.testing import CliRunner

from solr_cli.cli import app
from solr_cli.cli_help import ALLOWED_SAFETY_TAGS, GROUP_META, HELP_META, RichHelpGroup

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
BOX_RE = re.compile(r"[╭╰│├└]")


def test_help_variants_and_subcommands():
    runner = CliRunner()
    for args in (
        ["-h"],
        ["--help"],
        ["--help-full"],
        ["--help-compact"],
        ["--help", "--compact"],
        ["-h", "--full"],
        ["select", "-h"],
        ["select", "--help-full"],
        ["profile", "-h"],
        ["profile", "create", "--help-full"],
    ):
        res = runner.invoke(app, args)
        assert res.exit_code == 0, f"{args} exited {res.exit_code}: {res.output}"
        if "--help-full" in args or "--full" in args:
            assert not ANSI_RE.search(res.output)
            assert not BOX_RE.search(res.output)


def test_root_full_strict_sections_and_skill_gotchas():
    runner = CliRunner()
    res = runner.invoke(app, ["--help-full"])
    assert res.exit_code == 0
    assert len(res.output.splitlines()) <= 120
    assert len(res.output) <= 12000
    markers = ["NAME:", "USAGE:", "WORKFLOWS", "COMMANDS", "CONTRACT & GOTCHAS", "Exit codes:"]
    pos = [res.output.index(m) for m in markers]
    assert pos == sorted(pos)
    for field in ("req:", "flags:", "note:", "ex:"):
        assert field in res.output
    assert "SOLR_AUTH_COOKIE" in res.output
    assert "facets" in res.output
    assert "check --yes/--dry-run or --help" in res.output


def test_compact_mode_includes_tip():
    runner = CliRunner()
    res = runner.invoke(app, ["--help-compact"])
    assert res.exit_code == 0
    assert "Tip: pass --help-full" in res.output


def _walk_click_tree(group: typer.core.TyperGroup, prefix: tuple[str, ...] = ()):
    ctx = click.Context(group)
    for name in group.list_commands(ctx):
        cmd = group.get_command(ctx, name)
        if cmd is None or cmd.hidden:
            continue
        path_parts = (*prefix, name)
        yield path_parts, cmd
        if isinstance(cmd, typer.core.TyperGroup):
            yield from _walk_click_tree(cmd, path_parts)


def test_recursive_click_tree_help_full_and_root_dedup():
    runner = CliRunner()
    root_cmd = typer.main.get_command(app)
    assert isinstance(root_cmd, typer.core.TyperGroup)

    visited: list[str] = []
    for path_parts, cmd in _walk_click_tree(root_cmd):
        path = " ".join(path_parts)
        visited.append(path)
        res = runner.invoke(app, [*path_parts, "--help-full"])
        assert res.exit_code == 0, f"{path} --help-full exited {res.exit_code}: {res.output}"
        out = res.output
        assert not ANSI_RE.search(out), f"{path} has ANSI escapes"
        assert not BOX_RE.search(out), f"{path} has box-drawing chars"
        assert "EXIT CODES:" not in out, f"{path} duplicates root EXIT CODES"

        if isinstance(cmd, typer.core.TyperGroup):
            assert len(out.splitlines()) <= 80, f"{path} exceeds 80 lines"
            assert len(out) <= 6500, f"{path} exceeds 6500 chars"
            assert path in GROUP_META, f"group {path!r} missing from GROUP_META"
            markers = ["NAME:", "USAGE:", "SUBCOMMANDS"]
            pos = [out.index(m) for m in markers]
            assert pos == sorted(pos), f"{path} group sections out of order"
        else:
            assert len(out.splitlines()) <= 55, f"{path} exceeds 55 lines"
            assert len(out) <= 4500, f"{path} exceeds 4500 chars"
            assert path in HELP_META, f"leaf {path!r} missing from HELP_META"
            meta = HELP_META[path]
            assert set(meta.safety) <= ALLOWED_SAFETY_TAGS, f"{path} invalid safety tags: {meta.safety}"
            assert not ({"read-only", "idempotent"} <= set(meta.safety)), f"{path} cannot be both read-only and idempotent"
            assert meta.examples, f"{path} missing examples in HELP_META"
            markers = ["NAME:", "USAGE:", "SAFETY:"]
            pos = [out.index(m) for m in markers]
            assert pos == sorted(pos), f"{path} leaf sections out of order"
            if meta.constraints in ("", "none"):
                assert "| CONSTRAINTS:" not in out, f"{path} should omit empty/none CONSTRAINTS"
            if meta.output_shape:
                assert f"OUTPUT: {meta.output_shape}" in out, f"{path} missing OUTPUT:"
            if meta.env_vars:
                assert f"ENV: {meta.env_vars} (precedence: flag > env > profile > default)" in out, f"{path} missing ENV:"
            assert "EXAMPLES:" in out, f"{path} missing EXAMPLES:"
            if "OPTIONS" in out:
                opts_section = out.split("OPTIONS", 1)[1].split("EXAMPLES:", 1)[0]
                for global_flag in ("--help", "-h", "--help-full", "--help-compact", "--help-json", "--version"):
                    assert f"  {global_flag}" not in opts_section, f"{path} leaks global flag {global_flag}"

    assert "profile" in visited
    assert "profile create" in visited
    assert "select" in visited
    assert "schema" in visited

    for data_leaf in ("select", "doc", "facet", "collections", "schema", "profile list", "profile show"):
        assert HELP_META[data_leaf].output_shape, f"{data_leaf} missing output_shape"
    for idem_leaf in ("profile create", "profile set", "profile use", "profile remove", "delete-by-query"):
        assert "idempotent" in HELP_META[idem_leaf].safety, f"{idem_leaf} missing idempotent tag"


def test_help_json_across_full_click_tree():
    runner = CliRunner()
    root_res = runner.invoke(app, ["--help-json"])
    assert root_res.exit_code == 0, root_res.output
    assert not ANSI_RE.search(root_res.output)
    root_data = json.loads(root_res.output)
    assert root_data["kind"] == "root"
    assert root_data["name"] == "solr-cli"
    assert root_data["commands"]

    root_cmd = typer.main.get_command(app)
    assert isinstance(root_cmd, typer.core.TyperGroup)
    for path_parts, cmd in _walk_click_tree(root_cmd):
        path = " ".join(path_parts)
        res = runner.invoke(app, [*path_parts, "--help-json"])
        assert res.exit_code == 0, f"{path} --help-json exited {res.exit_code}: {res.output}"
        assert not ANSI_RE.search(res.output), f"{path} --help-json has ANSI"
        data = json.loads(res.output)
        assert data["path"] == path
        if isinstance(cmd, typer.core.TyperGroup):
            assert data["kind"] == "group"
            assert data["subcommands"]
        else:
            assert data["kind"] == "command"
            opt_flags = {opt for o in data["options"] for opt in o["opts"]}
            assert not (opt_flags & {"-h", "--help", "--help-full", "--help-compact", "--help-json", "--version"})


def test_nested_group_renders_recursive_two_line_stub():
    parent = typer.Typer(name="solr-cli", cls=RichHelpGroup, no_args_is_help=True)
    outer = typer.Typer(name="outer", help="Outer group.", no_args_is_help=True)
    inner = typer.Typer(name="inner", help="Inner group.", no_args_is_help=True)

    @inner.command("ping")
    def _ping() -> None:
        """Ping inner."""

    outer.add_typer(inner, name="inner")
    parent.add_typer(outer, name="outer")

    res = CliRunner().invoke(parent, ["outer", "--help-full"])
    assert res.exit_code == 0
    assert "outer inner (group) — Inner group.  (details: solr-cli outer inner --help-full)" in res.output
    assert "EXIT CODES:" not in res.output


def test_one_block_per_command_no_merged_entries():
    runner = CliRunner()
    root_cmd = typer.main.get_command(app)
    assert isinstance(root_cmd, typer.core.TyperGroup)
    merged_re = re.compile(r"^  \S+(?: \S+)* / ", re.MULTILINE)

    def _check_group(group: typer.core.TyperGroup, prefix: tuple[str, ...] = ()) -> None:
        res = runner.invoke(app, [*prefix, "--help-full"])
        assert res.exit_code == 0, res.output
        if not prefix:
            section = res.output.split("\nCOMMANDS\n", 1)[1].split("\nCONTRACT & GOTCHAS\n", 1)[0]
        else:
            section = res.output.split("\nSUBCOMMANDS\n", 1)[1]
        assert not merged_re.search(section), f"merged entry found at {prefix or ('root',)}: {section}"

        ctx = click.Context(group)
        for name in group.list_commands(ctx):
            sub = group.get_command(ctx, name)
            if sub is None or sub.hidden:
                continue
            pat = re.compile(rf"^  (?:\S+ )*{re.escape(name)} [\[(—]", re.MULTILINE)
            assert pat.search(section), f"missing individual block for {(*prefix, name)!r} in:\n{section}"
            if isinstance(sub, typer.core.TyperGroup):
                _check_group(sub, (*prefix, name))

    _check_group(root_cmd)
