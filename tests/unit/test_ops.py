"""Unit tests for payload builders (ops)."""

import json

import pytest

from solr_cli.ops import (
    OpError,
    build_atomic_update_body,
    build_delete_xml,
    build_select_body,
    parse_field_spec,
    shape_response,
)


def test_parse_field_spec_csv():
    assert parse_field_spec("id, amount ,created_at") == ["id", "amount", "created_at"]


def test_parse_field_spec_json():
    assert parse_field_spec('["id","amount"]') == ["id", "amount"]


def test_parse_field_spec_none():
    assert parse_field_spec(None) == []


def test_select_body_minimal():
    body = build_select_body("label:PURCHASE")
    assert body == {"query": "label:PURCHASE"}


def test_select_body_full():
    body = build_select_body(
        "q",
        filter_queries=["state:FINISHED"],
        fields=["id"],
        sort="created_at desc",
        limit=10,
        offset=5,
        facet={"t": {"type": "terms", "field": "label"}},
        extra={"min_match": "75%"},
    )
    assert body["filter"] == ["state:FINISHED"]
    assert body["fields"] == ["id"]
    assert body["sort"] == "created_at desc"
    assert body["limit"] == 10
    assert body["offset"] == 5
    assert body["facet"] == {"t": {"type": "terms", "field": "label"}}
    assert body["min_match"] == "75%"


def test_select_body_rejects_empty_query():
    with pytest.raises(OpError):
        build_select_body("  ")


def test_select_body_extra_conflict():
    with pytest.raises(OpError):
        build_select_body("q", extra={"query": "other"})


def test_delete_xml_escapes():
    xml = build_delete_xml('label:X AND id:<1>')
    assert "<query>label:X AND id:&lt;1&gt;</query>" in xml
    assert xml.startswith("<delete>")


def test_delete_xml_refuses_match_all():
    with pytest.raises(OpError):
        build_delete_xml("*:*")
    with pytest.raises(OpError):
        build_delete_xml("*")


def test_delete_xml_refuses_empty():
    with pytest.raises(OpError):
        build_delete_xml("")


def test_atomic_update_coerces_json_values():
    body = build_atomic_update_body("ID-1", {"amount": "4200", "merchant_code": "4pPDZ"})
    assert body == [
        {
            "id": "ID-1",
            "amount": {"set": 4200},
            "merchant_code": {"set": "4pPDZ"},
        }
    ]


def test_atomic_update_commit_within():
    body = build_atomic_update_body("ID-1", {"f": "v"}, commit_within=1000)
    assert body[0]["commitWithin"] == 1000


def test_atomic_update_rejects_bad_id():
    with pytest.raises(OpError):
        build_atomic_update_body("bad id with space", {"f": "v"})
    with pytest.raises(OpError):
        build_atomic_update_body("", {"f": "v"})


def test_atomic_update_rejects_empty_sets():
    with pytest.raises(OpError):
        build_atomic_update_body("ID-1", {})


def test_shape_response():
    raw = {"response": {"numFound": 2, "start": 0, "docs": [{"id": 1}, {"id": 2}]}}
    shaped = shape_response(raw)
    assert shaped["numFound"] == 2
    assert len(shaped["docs"]) == 2


def test_atomic_update_matches_jibit_pattern():
    # the exact payload shape from update_settlements.http
    body = build_atomic_update_body("MNT-1146577586594709539", {"merchant_code": "4pPDZ"})
    assert body == [{"id": "MNT-1146577586594709539", "merchant_code": {"set": "4pPDZ"}}]
    json.dumps(body)  # serializable
