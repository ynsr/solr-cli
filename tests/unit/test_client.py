"""Unit tests for the HTTP client (mock transport, no network)."""

import os

import httpx
import pytest

from solr_cli.client import NetworkError, SolrClient, SolrHTTPError


def make_client(handler, **kwargs) -> SolrClient:
    """Real SolrClient with real _build_client(); only the transport is swapped."""
    client = SolrClient(_profile(**kwargs))
    built = client._build_client()
    built._transport = httpx.MockTransport(handler)
    client._client = built
    return client


def _profile(**overrides):
    from solr_cli.config import Profile

    defaults = dict(name="t", url="https://solr.test", auth_cookie="tok")
    defaults.update(overrides)
    return Profile(**defaults)


def test_cookie_header_sent():
    seen = {}

    def handler(request):
        seen["cookie"] = request.headers.get("cookie")
        seen["donotintercept"] = request.headers.get("donotintercept")
        return httpx.Response(200, json={"ok": True})

    c = make_client(handler, auth_cookie="tok", donotintercept=True)
    c.request("GET", "/x")
    assert seen["cookie"] == "authelia_session=tok"
    assert seen["donotintercept"] == "true"


def test_basic_auth_sent():
    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"ok": True})

    c = make_client(handler, username="u", password="p", auth_cookie=None)
    c.request("GET", "/x")
    assert seen["auth"].startswith("Basic ")


def test_401_raises_solr_http_error():
    def handler(request):
        return httpx.Response(401, text="unauthorized", headers={"content-type": "text/html"})

    c = make_client(handler)
    with pytest.raises(SolrHTTPError) as exc:
        c.request("GET", "/x")
    assert exc.value.status_code == 401


def test_retries_on_503_then_success():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(503, json={"error": "overloaded"})
        return httpx.Response(200, json={"ok": True})

    c = make_client(handler, retries=3, retry_delay=0)
    result = c.request("GET", "/x")
    assert result == {"ok": True}
    assert calls["n"] == 3


def test_network_error_after_exhausted_retries():
    import httpx as _hx

    def handler(request):
        raise _hx.ConnectError("connection refused")

    c = make_client(handler, retries=1, retry_delay=0)
    with pytest.raises(NetworkError):
        c.request("GET", "/x")


def test_non_json_2xx_flags_auth_wall():
    def handler(request):
        return httpx.Response(200, text="<html>login</html>", headers={"content-type": "text/html"})

    c = make_client(handler)
    with pytest.raises(SolrHTTPError) as exc:
        c.request("GET", "/x")
    assert "auth wall" in str(exc.value)


def test_error_body_preserved():
    def handler(request):
        return httpx.Response(400, json={"error": {"msg": "bad query"}})

    c = make_client(handler)
    with pytest.raises(SolrHTTPError) as exc:
        c.request("POST", "/solr/orders/select", json_body={"query": "borken"})
    assert "bad query" in (exc.value.body or "")


# -- proxy env normalization (socks:// → socks5://) --------------------------


def test_normalize_proxy_env_rewrites_socks_scheme(monkeypatch):
    from solr_cli import client as client_mod

    for var in ("ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy"):
        monkeypatch.setenv(var, "socks://127.0.0.1:10808")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:10808")
    client_mod._normalize_proxy_env()
    assert os.environ["ALL_PROXY"] == "socks5://127.0.0.1:10808"
    assert os.environ["all_proxy"] == "socks5://127.0.0.1:10808"
    assert os.environ["HTTP_PROXY"] == "socks5://127.0.0.1:10808"
    assert os.environ["HTTPS_PROXY"] == "http://127.0.0.1:10808"  # untouched


def test_normalize_proxy_env_leaves_other_schemes(monkeypatch):
    from solr_cli import client as client_mod

    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:10808")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:10808")
    client_mod._normalize_proxy_env()
    assert os.environ["ALL_PROXY"] == "socks5://127.0.0.1:10808"
    assert os.environ["HTTP_PROXY"] == "http://127.0.0.1:10808"


def test_client_build_accepts_socks_proxy_env(monkeypatch):
    """End-to-end: ALL_PROXY=socks://... must not raise 'Unknown scheme' on build."""
    monkeypatch.setenv("ALL_PROXY", "socks://127.0.0.1:10808")
    monkeypatch.setenv("all_proxy", "socks://127.0.0.1:10808")
    c = SolrClient(_profile())
    try:
        built = c._build_client()  # would raise ValueError without normalization
        assert os.environ["ALL_PROXY"] == "socks5://127.0.0.1:10808"
        assert built is not None
    finally:
        c.close()
