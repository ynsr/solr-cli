"""Tests for agent-grade rich --help / -h output in solr-cli."""
from __future__ import annotations

import re

from typer.testing import CliRunner

from solr_cli.cli import app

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
    markers = ["NAME\n", "\nUSAGE\n", "\nWORKFLOWS (COMMON USER STORIES)\n", "\nCOMMANDS\n", "\nCONTRACT & GOTCHAS\n", "Exit codes:"]
    pos = [res.output.index(m) for m in markers]
    assert pos == sorted(pos)
    for field in ("Summary:", "Safety:", "Required:", "Key flags:", "Constraints:", "Examples:"):
        assert field in res.output
    assert "SOLR_AUTH_COOKIE" in res.output
    assert "facets" in res.output


def test_compact_mode_includes_tip():
    runner = CliRunner()
    res = runner.invoke(app, ["--help-compact"])
    assert res.exit_code == 0
    assert "Tip: pass --help-full" in res.output
