"""Tests for agent-grade rich --help / -h output in solr-cli."""
from __future__ import annotations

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
    assert len(res.output.splitlines()) <= 65
    markers = ["NAME:", "USAGE:", "WORKFLOWS", "COMMANDS", "CONTRACT & GOTCHAS", "Exit codes:"]
    pos = [res.output.index(m) for m in markers]
    assert pos == sorted(pos)
    for field in ("req:", "flags:", "note:", "ex:"):
        assert field in res.output
    assert "SOLR_AUTH_COOKIE" in res.output
    assert "facets" in res.output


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
            assert path in GROUP_META, f"group {path!r} missing from GROUP_META"
            markers = ["NAME:", "USAGE:", "SUBCOMMANDS"]
            pos = [out.index(m) for m in markers]
            assert pos == sorted(pos), f"{path} group sections out of order"
        else:
            assert path in HELP_META, f"leaf {path!r} missing from HELP_META"
            meta = HELP_META[path]
            assert set(meta.safety) <= ALLOWED_SAFETY_TAGS, f"{path} invalid safety tags: {meta.safety}"
            assert meta.examples, f"{path} missing examples in HELP_META"
            markers = ["NAME:", "USAGE:", "SAFETY:"]
            pos = [out.index(m) for m in markers]
            assert pos == sorted(pos), f"{path} leaf sections out of order"
            if meta.constraints in ("", "none"):
                assert "| CONSTRAINTS:" not in out, f"{path} should omit empty/none CONSTRAINTS"
            assert "EXAMPLES:" in out, f"{path} missing EXAMPLES:"
            if "OPTIONS" in out:
                opts_section = out.split("OPTIONS", 1)[1].split("EXAMPLES:", 1)[0]
                for global_flag in ("--help", "-h", "--help-full", "--help-compact", "--version"):
                    assert f"  {global_flag}" not in opts_section, f"{path} leaks global flag {global_flag}"

    assert "profile" in visited
    assert "profile create" in visited
    assert "select" in visited
    assert "schema" in visited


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
