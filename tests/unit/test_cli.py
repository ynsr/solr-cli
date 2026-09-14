"""CLI-level tests: typer CliRunner with a mocked SolrClient transport."""

import inspect
import json

import httpx
import pytest
from typer.testing import CliRunner

from solr_cli import cli as cli_mod
from solr_cli.cli import app

if "mix_stderr" in inspect.signature(CliRunner.__init__).parameters:
    runner = CliRunner(mix_stderr=False)  # click 8.1: keep streams separate
else:
    runner = CliRunner()  # click >=8.2: separate by default


class FakeSolrClient:
    """Stands in for SolrClient; records requests, returns canned responses."""

    instances = []

    def __init__(self, profile, **kwargs):
        self.profile = profile
        self.requests = []
        FakeSolrClient.instances.append(self)
        self.responses = []  # list of (status, json_or_text)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def queue(self, *responses):
        self.responses.extend(responses)
        return self

    def request(self, method, path, *, json_body=None, data=None, headers=None, params=None, **kwargs):
        self.requests.append(
            {"method": method, "path": path, "json": json_body, "data": data, "headers": headers, "params": params}
        )
        status, payload = self.responses.pop(0) if self.responses else (200, {"ok": True})
        return payload if not isinstance(payload, Exception) else (_ for _ in ()).throw(payload)

    def get_json(self, path, params=None):
        return self.request("GET", path, params=params)

    def get_text(self, path, params=None):
        return self.request("GET", path, params=params)


@pytest.fixture
def fake_client(monkeypatch):
    FakeSolrClient.instances = []
    monkeypatch.setattr(cli_mod, "SolrClient", FakeSolrClient)
    return FakeSolrClient


def invoke(args):
    return runner.invoke(app, args)


def last(fake_cls) -> FakeSolrClient:
    assert fake_cls.instances, "no FakeSolrClient was constructed — is SolrClient patched?"
    return fake_cls.instances[-1]


# -- profile management ------------------------------------------------------


def test_profile_create_and_list(isolated_config):
    result = invoke(["profile", "create", "p1", "--url", "https://solr.test", "--collection", "orders"])
    assert result.exit_code == 0, result.output
    listing = invoke(["profile", "list"])
    assert "p1" in listing.stdout
    assert "https://solr.test" in listing.stdout
    assert "orders" in json.loads(invoke(["profile", "show", "p1"]).stdout)["default_collection"]


def test_profile_create_rejects_conflicting_auth(isolated_config):
    result = invoke(["profile", "create", "p1", "--url", "https://solr.test", "--auth-cookie", "--basic"])
    assert result.exit_code == 2


def test_profile_use_sets_default(isolated_config):
    invoke(["profile", "create", "p1", "--url", "https://solr.test"])
    result = invoke(["profile", "use", "p1"])
    assert result.exit_code == 0
    assert invoke(["profile", "list"]).stdout.startswith("*")


def test_profile_remove_requires_confirmation(isolated_config):
    invoke(["profile", "create", "p1", "--url", "https://solr.test"])
    # non-interactive without --yes → confirm() aborts
    result = invoke(["profile", "remove", "p1"])
    assert result.exit_code != 0
    result = invoke(["profile", "remove", "p1", "--yes"])
    assert result.exit_code == 0
    assert invoke(["profile", "list"]).exit_code == 0


# -- select / doc / facet ----------------------------------------------------


def test_select_sends_expected_payload(fake_client, make_profile):
    make_profile("t", auth_cookie="c", default_collection="orders")
    result = invoke(["select", "orders", "-q", "label:PURCHASE", "-f", "id,amount", "-s", "created_at desc", "-l", "5", "-p", "t"])
    assert result.exit_code == 0, result.output
    req = last(fake_client).requests[0]
    assert req["method"] == "POST"
    assert req["path"] == "/solr/orders/select"
    assert req["params"] == {"omitHeader": "true"}
    assert req["json"]["query"] == "label:PURCHASE"
    assert req["json"]["fields"] == ["id", "amount"]
    assert req["json"]["sort"] == "created_at desc"
    assert req["json"]["limit"] == 5


def test_select_without_profile_fails_with_usage_code(isolated_config):
    result = invoke(["select", "orders", "-q", "*:*"])
    assert result.exit_code == 2


def test_facet_sends_limit0_and_extracts(fake_client, make_profile, monkeypatch):
    make_profile("t", default_collection="orders")

    def request(self, method, path, *, json_body=None, **kwargs):
        self.requests.append({"method": method, "path": path, "json": json_body, **kwargs})
        return {"facets": {"count": 42, "byLabel": {"buckets": []}}}

    monkeypatch.setattr(FakeSolrClient, "request", request)
    result = invoke(["facet", "orders", "--facet", '{"byLabel":{"type":"terms","field":"label"}}', "-p", "t"])
    assert result.exit_code == 0, result.output
    out = json.loads(result.stdout)
    assert out["count"] == 42
    assert last(fake_client).requests[0]["json"]["limit"] == 0


def test_doc_outputs_single_doc(fake_client, make_profile, monkeypatch):
    make_profile("t", default_collection="orders")

    def request(self, method, path, **kwargs):
        self.requests.append({"method": method, "path": path, **kwargs})
        return {"response": {"numFound": 1, "docs": [{"id": "X1", "amount": 100}]}}

    monkeypatch.setattr(FakeSolrClient, "request", request)
    result = invoke(["doc", "orders", "X1", "-p", "t"])
    assert json.loads(result.stdout) == {"id": "X1", "amount": 100}


def test_doc_missing_exits_1(fake_client, make_profile, monkeypatch):
    make_profile("t", default_collection="orders")

    def request(self, method, path, **kwargs):
        return {"response": {"numFound": 0, "docs": []}}

    monkeypatch.setattr(FakeSolrClient, "request", request)
    result = invoke(["doc", "orders", "NOPE", "-p", "t"])
    assert result.exit_code == 1


# -- destructive gating ------------------------------------------------------


def test_update_dry_run_prints_payload_without_sending(fake_client, make_profile):
    make_profile("t", default_collection="orders")
    result = invoke(["update", "orders", "MNT-1", "--set", "merchant_code=4pPDZ", "--dry-run", "-p", "t"])
    assert result.exit_code == 0, result.output
    body = json.loads(result.stdout)
    assert body == [{"id": "MNT-1", "merchant_code": {"set": "4pPDZ"}}]
    assert FakeSolrClient.instances == []  # nothing constructed, nothing sent


def test_update_refuses_non_interactive_without_yes(fake_client, make_profile):
    make_profile("t", default_collection="orders")
    result = invoke(["update", "orders", "MNT-1", "--set", "f=v", "-p", "t"])
    assert result.exit_code == 2
    assert "refusing" in result.stderr


def test_update_with_yes_sends(fake_client, make_profile):
    make_profile("t", default_collection="orders")
    result = invoke(["update", "orders", "MNT-1", "--set", "merchant_code=4pPDZ", "--yes", "-p", "t"])
    assert result.exit_code == 0, result.output
    req = last(fake_client).requests[0]
    assert req["path"] == "/solr/orders/update"
    assert req["json"] == [{"id": "MNT-1", "merchant_code": {"set": "4pPDZ"}}]
    assert req["params"]["commit"] == "true"


def test_update_commit_within_disables_immediate_commit(fake_client, make_profile):
    make_profile("t", default_collection="orders")
    result = invoke(["update", "orders", "MNT-1", "--set", "f=v", "--commit-within", "1000", "--yes", "-p", "t"])
    assert result.exit_code == 0, result.output
    assert "commit" not in last(fake_client).requests[0]["params"]


def test_delete_dry_run_prints_xml(fake_client, make_profile):
    make_profile("t", default_collection="orders")
    result = invoke(["delete-by-query", "orders", "label:TRANSFER_IN", "--dry-run", "-p", "t"])
    assert result.exit_code == 0
    assert "<delete>" in result.stdout and "label:TRANSFER_IN" in result.stdout
    assert FakeSolrClient.instances == []  # nothing constructed, nothing sent


def test_delete_refuses_match_all(fake_client, make_profile):
    make_profile("t", default_collection="orders")
    result = invoke(["delete-by-query", "orders", "*:*", "--yes", "-p", "t"])
    assert result.exit_code == 2


def test_delete_refuses_non_interactive_without_yes(fake_client, make_profile):
    make_profile("t", default_collection="orders")
    result = invoke(["delete-by-query", "orders", "label:TRANSFER_IN", "-p", "t"])
    assert result.exit_code == 2
    assert "refusing" in result.stderr


def test_delete_with_yes_sends_xml(fake_client, make_profile, monkeypatch):
    make_profile("t", default_collection="orders")

    def request(self, method, path, **kwargs):
        self.requests.append({"method": method, "path": path, **kwargs})
        return {"responseHeader": {"status": 0}}

    monkeypatch.setattr(FakeSolrClient, "request", request)
    result = invoke(["delete-by-query", "orders", "label:TRANSFER_IN", "--yes", "-p", "t"])
    assert result.exit_code == 0, result.output
    req = last(fake_client).requests[0]
    assert req["data"].startswith("<delete>")
    assert req["headers"]["Content-Type"] == "text/xml"


# -- raw / collections -------------------------------------------------------


def test_raw_sends_as_specified(fake_client, make_profile):
    make_profile("t", default_collection="orders")
    result = invoke(
        ["raw", "-X", "POST", "/solr/orders/update", "-d", '{"x":1}', "--param", "commit=true", "-H", "X-Test: 1", "-p", "t"]
    )
    assert result.exit_code == 0, result.output
    req = last(fake_client).requests[0]
    assert req["method"] == "POST"
    assert req["data"] == '{"x":1}'
    assert req["params"] == {"commit": "true"}
    assert req["headers"]["X-Test"] == "1"


def test_raw_rejects_relative_path(make_profile):
    make_profile("t")
    result = invoke(["raw", "solr/orders/update", "-p", "t"])
    assert result.exit_code == 2


def test_collections_lists_names(fake_client, make_profile, monkeypatch):
    make_profile("t")

    def get_json(self, path, params=None):
        self.requests.append({"method": "GET", "path": path, "params": params})
        return {"collections": ["orders", "users"]}

    monkeypatch.setattr(FakeSolrClient, "get_json", get_json)
    result = invoke(["collections", "-p", "t"])
    assert result.stdout.splitlines() == ["orders", "users"]
    assert last(fake_client).requests[0]["params"] == {"action": "LISTCOLLECTIONS"}


# -- env-based ephemeral profile ---------------------------------------------


def test_env_url_and_cookie_used(fake_client, monkeypatch):
    monkeypatch.setenv("SOLR_URL", "https://env.test")
    monkeypatch.setenv("SOLR_AUTH_COOKIE", "tok")
    result = invoke(["select", "orders", "-q", "*:*"])
    assert result.exit_code == 0, result.output
    assert last(fake_client).profile.auth_cookie == "tok"
    assert last(fake_client).profile.url == "https://env.test"
