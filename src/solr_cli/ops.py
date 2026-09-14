"""Business operations: payload builders and response shaping.

Kept free of I/O so tests can exercise them directly, and shared between the
CLI layer and future callers (e.g. agent harnesses importing the module).
"""

from __future__ import annotations

import json
import re
from typing import Any
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape, quoteattr

__all__ = [
    "OpError",
    "parse_field_spec",
    "build_select_body",
    "build_delete_xml",
    "build_atomic_update_body",
    "parse_csv_or_json",
    "parse_schema_fields",
    "field_to_xml",
    "shape_response",
]


class OpError(Exception):
    """Invalid arguments for a payload builder."""


def parse_field_spec(spec: str | None) -> list[str]:
    """Parse a field list like ``id,amount, score`` or ``[\"id\",\"amount\"]``."""
    if spec is None:
        return []
    s = spec.strip()
    if not s:
        return []
    if s.startswith("["):
        try:
            parsed = json.loads(s)
        except json.JSONDecodeError as exc:
            raise OpError(f"invalid JSON field list: {exc}") from exc
        if not isinstance(parsed, list) or not all(isinstance(x, str) for x in parsed):
            raise OpError("field list JSON must be an array of strings")
        return parsed
    return [f.strip() for f in s.split(",") if f.strip()]


def parse_csv_or_json(spec: str | None, what: str) -> list[Any]:
    """Accept ``a,b,c`` or a JSON array; return a list (JSON values preserved)."""
    if spec is None or spec == "":
        return []
    s = spec.strip()
    if s.startswith("["):
        try:
            parsed = json.loads(s)
        except json.JSONDecodeError as exc:
            raise OpError(f"invalid JSON for {what}: {exc}") from exc
        if not isinstance(parsed, list):
            raise OpError(f"{what} JSON must be an array")
        return parsed
    return [part.strip() for part in s.split(",") if part.strip()]


def _coerce_json_value(raw: str, what: str) -> Any:
    """Parse a single CLI-supplied value as JSON, falling back to string."""
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def build_select_body(
    query: str,
    *,
    filter_queries: list[str] | None = None,
    fields: list[str] | None = None,
    sort: str | None = None,
    limit: int | None = None,
    offset: int | None = None,
    facet: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a Solr JSON query API payload (POST /solr/<collection>/select)."""
    if not query or not query.strip():
        raise OpError("query must not be empty (use *:* to match everything)")
    body: dict[str, Any] = {"query": query}
    if filter_queries:
        body["filter"] = filter_queries
    if fields:
        body["fields"] = fields
    if sort:
        body["sort"] = sort
    if limit is not None:
        body["limit"] = limit
    if offset is not None:
        body["offset"] = offset
    if facet is not None:
        if not isinstance(facet, dict):
            raise OpError("facet must be a JSON object")
        body["facet"] = facet
    if extra:
        for key, value in extra.items():
            if key in body:
                raise OpError(f"--set-x {key} conflicts with a built-in parameter")
            body[key] = value
    return body


def build_delete_xml(query: str) -> str:
    """Build a delete-by-query XML body for POST /solr/<collection>/update."""
    if not query or not query.strip():
        raise OpError("delete query must not be empty (refusing to match everything)")
    q = query.strip()
    if q in ("*:*", "*"):
        raise OpError("refusing to delete all documents (*:*); be explicit")
    return f"<delete>\n  <query>{escape(q)}</query>\n</delete>"


_ID_RE = re.compile(r"^[A-Za-z0-9._:@+\-#]+$")


def build_atomic_update_body(
    doc_id: str,
    sets: dict[str, str],
    *,
    commit_within: int | None = None,
) -> dict[str, Any]:
    """Build an atomic-update payload: [{"id": ..., "field": {"set": value}}]."""
    if not doc_id:
        raise OpError("document id is required")
    if not _ID_RE.match(doc_id):
        raise OpError(f"suspicious document id {doc_id!r}")
    if not sets:
        raise OpError("at least one --set field=value is required")
    doc: dict[str, Any] = {"id": doc_id}
    for fname, raw in sets.items():
        doc[fname] = {"set": _coerce_json_value(raw, fname)}
    payload: list[dict[str, Any]] = [doc]
    if commit_within is not None:
        payload[0] = {"commitWithin": commit_within, **doc}
    return payload


def shape_response(raw: dict[str, Any]) -> dict[str, Any]:
    """Extract the interesting parts of a Solr response for concise output."""
    if "response" not in raw:
        return raw
    resp = raw["response"]
    return {
        "numFound": resp.get("numFound"),
        "start": resp.get("start", 0),
        "docs": resp.get("docs", []),
    }


def parse_schema_fields(schema_xml: str) -> list[dict[str, str]]:
    """Extract only the ``<field>`` elements of a Solr schema (managed-schema).

    Returns a list of attribute dicts (name, type, stored, indexed, …) in
    document order. ``dynamicField``, ``fieldType``, ``copyField`` etc. are
    ignored — callers want the concrete fields only.
    """
    try:
        root = ET.fromstring(schema_xml)
    except ET.ParseError as exc:
        raise OpError(f"schema XML parse failed: {exc}") from exc
    return [dict(el.attrib) for el in root.iter("field")]


def field_to_xml(attrs: dict[str, str]) -> str:
    """Render one schema field's attributes back as a ``<field …/>`` element."""
    inner = " ".join(f"{k}={quoteattr(v)}" for k, v in attrs.items())
    return f"<field {inner}/>" if inner else "<field/>"


def extract_facets(raw: dict[str, Any]) -> dict[str, Any]:
    """Pull the JSON-facet buckets out of a select response."""
    facets = raw.get("facets")
    if facets is None:
        raise OpError("response has no 'facets' — did the query include a facet? (count rows missing? try --rows 0)")
    return facets
