"""Tests for the schema command: live fetch, <field>-only extraction, formats."""

import csv
import json

import pytest
from test_cli import FakeSolrClient, invoke, last

from solr_cli import cli as cli_mod

SCHEMA_XML = """<?xml version="1.0" encoding="UTF-8"?>
<schema name="orders" version="1.7">
  <fieldType name="string" class="solr.StrField" sortMissingLast="true"/>
  <dynamicField name="*_txt" type="string" indexed="true" stored="true"/>
  <field name="id" type="string" required="true" indexed="true" stored="true"/>
  <field name="channel_manager_numeric_track_id" type="string" uninvertible="false" indexed="true" stored="true"/>
  <copyField source="*" dest="_text_"/>
</schema>
"""


@pytest.fixture
def fake_client(monkeypatch):
    FakeSolrClient.instances = []
    monkeypatch.setattr(cli_mod, "SolrClient", FakeSolrClient)
    return FakeSolrClient


def mock_get_text(self, path, params=None, **kwargs):
    self.requests.append({"method": "GET", "path": path, "params": params})
    return SCHEMA_XML


def test_schema_default_output_is_csv(fake_client, make_profile, monkeypatch):
    make_profile("t", default_collection="orders")
    monkeypatch.setattr(FakeSolrClient, "get_text", mock_get_text)
    result = invoke(["schema", "orders", "-p", "t"])
    assert result.exit_code == 0, result.output
    req = last(fake_client).requests[0]
    assert req["path"] == "/solr/orders/admin/file"
    assert req["params"]["file"] == "managed-schema"
    rows = list(csv.reader(result.stdout.splitlines()))
    assert rows[0] == ["name", "type", "required", "indexed", "stored", "uninvertible"]
    # only concrete <field> elements — no fieldType/dynamicField/copyField
    assert [r[0] for r in rows[1:]] == ["id", "channel_manager_numeric_track_id"]
    track = rows[2]
    assert track[1] == "string" and track[5] == "false"
    # id has no uninvertible attr → empty cell
    assert rows[1][5] == ""


def test_schema_json_format(fake_client, make_profile, monkeypatch):
    make_profile("t", default_collection="orders")
    monkeypatch.setattr(FakeSolrClient, "get_text", mock_get_text)
    result = invoke(["schema", "orders", "-F", "json", "-p", "t"])
    assert result.exit_code == 0, result.output
    fields = json.loads(result.stdout)
    assert [f["name"] for f in fields] == ["id", "channel_manager_numeric_track_id"]
    assert fields[1]["uninvertible"] == "false"


def test_schema_xml_format_renders_field_elements(fake_client, make_profile, monkeypatch):
    make_profile("t", default_collection="orders")
    monkeypatch.setattr(FakeSolrClient, "get_text", mock_get_text)
    result = invoke(["schema", "orders", "-F", "xml", "-p", "t"])
    assert result.exit_code == 0, result.output
    assert '<field name="id" type="string" required="true" indexed="true" stored="true"/>' in result.stdout
    assert "fieldType" not in result.stdout
    assert "dynamicField" not in result.stdout
    assert "copyField" not in result.stdout


def test_schema_grep_filters_names(fake_client, make_profile, monkeypatch):
    make_profile("t", default_collection="orders")
    monkeypatch.setattr(FakeSolrClient, "get_text", mock_get_text)
    result = invoke(["schema", "orders", "-g", "track", "-p", "t"])
    assert result.exit_code == 0, result.output
    rows = list(csv.reader(result.stdout.splitlines()))
    assert [r[0] for r in rows[1:]] == ["channel_manager_numeric_track_id"]


def test_schema_grep_regex_form(fake_client, make_profile, monkeypatch):
    make_profile("t", default_collection="orders")
    monkeypatch.setattr(FakeSolrClient, "get_text", mock_get_text)
    result = invoke(["schema", "orders", "-g", "/^id$/", "-p", "t"])
    assert result.exit_code == 0, result.output
    rows = list(csv.reader(result.stdout.splitlines()))
    assert [r[0] for r in rows[1:]] == ["id"]


def test_schema_bad_format_is_usage_error(make_profile, isolated_config):
    make_profile("t", default_collection="orders")
    result = invoke(["schema", "orders", "-F", "yaml", "-p", "t"])
    assert result.exit_code == 2


def test_schema_parse_error_maps_to_runtime_error(fake_client, make_profile, monkeypatch):
    make_profile("t", default_collection="orders")

    def bad_get_text(self, path, params=None, **kwargs):
        return "<not valid xml"

    monkeypatch.setattr(FakeSolrClient, "get_text", bad_get_text)
    result = invoke(["schema", "orders", "-p", "t"])
    assert result.exit_code == 2  # house convention: OpError → usage code
    assert "schema XML parse failed" in result.stderr or "schema XML parse failed" in result.output
