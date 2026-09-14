"""Shared fixtures: isolated config dir and mock transport profiles."""

import json
import os
import sys
from pathlib import Path

import httpx
import pytest

# Make src/ importable without installing the package
SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from solr_cli import config as cfg  # noqa: E402
from solr_cli.client import SolrClient  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    """Every test gets its own config dir."""
    monkeypatch.setenv("SOLR_CLI_CONFIG_DIR", str(tmp_path / "cfg"))
    # never let ambient env leak into tests
    for var in ("SOLR_URL", "SOLR_AUTH_COOKIE", "SOLR_USERNAME", "SOLR_PASSWORD", "SOLR_PROFILE", "SOLR_CLI_VERBOSE", "SOLR_CLI_QUIET"):
        monkeypatch.delenv(var, raising=False)
    # httpx must not pick up ambient proxy config in unit tests
    for var in ("ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(var, raising=False)
    return tmp_path / "cfg"


@pytest.fixture
def make_profile():
    def _make(name="test", **overrides):
        p = cfg.Profile(
            name=name,
            url=overrides.pop("url", "https://solr.test"),
            **overrides,
        )
        cfg.save_profile(p)
        return p

    return _make


def mock_transport(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def docs_response(docs, num_found=None):
    return {
        "responseHeader": {"status": 0, "QTime": 3},
        "response": {"numFound": len(docs) if num_found is None else num_found, "start": 0, "docs": docs},
    }
