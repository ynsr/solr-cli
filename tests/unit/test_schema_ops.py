"""Tests for schema parsing: <field> extraction only, JSON + XML rendering."""

from xml.etree import ElementTree as ET

import pytest

from solr_cli import ops

SCHEMA_XML = """<?xml version="1.0" encoding="UTF-8"?>
<schema name="orders" version="1.7">
  <fieldType name="string" class="solr.StrField" sortMissingLast="true"/>
  <dynamicField name="*_txt" type="string" stored="true" indexed="true"/>
  <field name="_version_" type="plong" indexed="false" stored="false"/>
  <field name="id" type="string" multiValued="false" indexed="true" required="true" stored="true"/>
  <field name="channel_manager_numeric_track_id" type="string" uninvertible="false" indexed="true" stored="true"/>
  <copyField source="*" dest="_text_"/>
</schema>
"""


def test_parse_returns_only_field_elements():
    fields = ops.parse_schema_fields(SCHEMA_XML)
    names = [f["name"] for f in fields]
    # fieldType, dynamicField, copyField all excluded; field order preserved
    assert names == ["_version_", "id", "channel_manager_numeric_track_id"]


def test_parse_preserves_all_attributes():
    fields = ops.parse_schema_fields(SCHEMA_XML)
    track = [f for f in fields if f["name"] == "channel_manager_numeric_track_id"][0]
    assert track == {
        "name": "channel_manager_numeric_track_id",
        "type": "string",
        "uninvertible": "false",
        "indexed": "true",
        "stored": "true",
    }


def test_parse_invalid_xml_raises_operror():
    with pytest.raises(ops.OpError, match="schema XML parse failed"):
        ops.parse_schema_fields("<field name='unterminated")


def test_field_to_xml_roundtrip():
    attrs = {"name": "channel_manager_numeric_track_id", "type": "string",
             "uninvertible": "false", "indexed": "true", "stored": "true"}
    xml = ops.field_to_xml(attrs)
    assert xml == (
        '<field name="channel_manager_numeric_track_id" type="string"'
        ' uninvertible="false" indexed="true" stored="true"/>'
    )


def test_field_to_xml_escapes_values():
    xml = ops.field_to_xml({"name": 'weird"field'})
    # quoteattr picks single quotes for values containing '"' — still valid XML
    assert ET.fromstring(xml).get("name") == 'weird"field'
