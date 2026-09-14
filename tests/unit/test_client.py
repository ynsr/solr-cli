"""Unit tests for the HTTP client (mock transport, no network)."""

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
