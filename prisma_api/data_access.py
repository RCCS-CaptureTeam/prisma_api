"""Read ontology-item values from the PrISMa cloud and resolve the references of a case document.

An input of a case names an ontology item by its address (``<block path>#<item>``) or asks one
cloud request (``$request``). The mapping files in ``prisma_api/mappings`` join each cloud field
to one ontology item and say, per readable view, how to read it: the GET path, paging, the query
parameter of each filter and the record field behind each row field. ``list_values`` returns one
value row per record and matching field; ``resolve`` reduces a reference to one value (or, for a
block, one value per model field of a binding); ``resolve_document`` replaces every reference of a
case and writes a lock that names the rows each value came from.

Terms:
    address: ``<block path>#<item>``, or ``<block path>#<group>#<item>`` when the item name occurs
        in more than one group of the block; a block address has no ``#``.
    filter: one name of ``FILTERS``; a query parameter, a row field, or both, per view.
    value row: ``key``, ``value``, ``unit``, the row fields the mapping gives, ``endpoint``,
        ``field``, ``table`` and ``hash`` (``sha256:<hex>`` of the canonical JSON of the record),
        and, when a unit is asked for, ``conversion`` (``from``, ``to``, ``scale``, ``offset``).

Only ``PrismaAPIv2.get`` reaches the cloud, and one ``resolve_document`` sends each equal GET one
time. A reference resolves to exactly one row or raises; nothing is picked silently.
"""

from __future__ import annotations

import copy
import csv
import functools
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple

from prisma_api import units
from prisma_api.ontology import OntologyError, _yaml, canonical_json, name_of, sha256_of

__all__ = [
    "FILTERS", "STUDY_FILTERS", "Address", "DataAccessError", "Resolved", "address_of",
    "content_hash", "json_key", "list_values", "parse_address", "request", "resolve",
    "resolve_document", "validate_mappings",
]

FILTERS = ("material", "species", "origin", "quantity", "energy_kind", "location", "price_year",
           "currency", "assessment_year", "scenario_label", "at", "endpoint")
STUDY_FILTERS = ("location", "assessment_year", "scenario_label", "price_year", "currency")

FOLDER = Path(__file__).parent / "mappings"
_READ_KEYS = ("path", "page", "results", "table", "filters", "row", "spell", "fixed", "names")
_ROW_FILTERS = tuple(f for f in FILTERS if f != "endpoint")
_REFERENCE_KEYS = ("$data", "$request", "unit", "override", "binding", "name")
_PICK = re.compile(r": pick (one|any)$")
_MISSING = object()


class DataAccessError(RuntimeError):
    """A mapping, an address, a reference or a cloud response does not give the value asked for."""


class Address(NamedTuple):
    """An ontology address: ``group`` and ``item`` are None for a block."""

    block: str
    group: str | None
    item: str | None


@dataclass(frozen=True)
class Resolved:
    """The value of one reference and the rows it came from."""

    value: Any
    rows: list


# one view of a mapping file, with the item address of each field
@dataclass(frozen=True)
class _View:
    file: str
    endpoint: str
    view: dict
    read: dict | None
    fields: tuple  # ((field dict, address or None), ...)


# items.csv and the mapping files of one folder
@dataclass(frozen=True)
class _Maps:
    lookup: dict  # block path of each items.csv row -> {text: {(group, item name)}}
    files: tuple  # ((file name, parsed doc), ...)
    views: tuple
    source: dict
    errors: tuple


# read items.csv, SOURCE.json and every mapping file of a folder; parse errors are collected
def _load(folder: Path) -> _Maps:
    lookup, by_key = {}, {}
    with open(folder / "items.csv", encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            path, group, name = r["path"], r["group"], r["key"]
            by_key[(r["block_code"], group, name)] = (path, group, name)
            texts = lookup.setdefault(path, {})
            for text in {name, json_key(name), r["key_alias"]} - {""}:
                texts.setdefault(text, set()).add((group, name))
    src = folder / "SOURCE.json"
    source = json.loads(src.read_text(encoding="utf-8")) if src.is_file() else {}
    files, views, errors = [], [], []
    for p in sorted(folder.glob("*.yaml")):
        try:
            doc = _yaml(p)
        except OntologyError as exc:
            errors.append(f"{p.name}: does not parse: {exc}")
            continue
        if not isinstance(doc, dict) or not isinstance(doc.get("views"), list):
            errors.append(f"{p.name}: no views list")
            continue
        files.append((p.name, doc))
        for view in doc["views"]:
            fields = []
            for f in view.get("fields") or []:
                k = f.get("key") or {}
                hit = by_key.get((k.get("block"), _PICK.sub("", k.get("group") or ""), name_of(k.get("item") or "")))
                fields.append((f, None if hit is None else _short(lookup, *hit)))
            read = view.get("read")
            views.append(_View(p.name, doc.get("endpoint", ""), view, read if isinstance(read, dict) else None, tuple(fields)))
    return _Maps(lookup, tuple(files), tuple(views), source, tuple(errors))


# mappings of the package folder, read once
@functools.lru_cache(maxsize=1)
def _package_maps() -> _Maps:
    return _load(FOLDER)


# the mappings in use; raises when a mapping file does not parse
def mappings() -> _Maps:
    m = _package_maps()
    if m.errors:
        raise DataAccessError("mapping files do not load:\n  " + "\n  ".join(m.errors))
    return m


# ── Addresses ────────────────────────────────────────────────────────────────

def json_key(name: str) -> str:
    """Item name with ``_`` for each space.

    Args:
        name: ontology item name, such as ``heat capacity``.

    Returns:
        The name as a JSON key, such as ``heat_capacity``.
    """
    return name.replace(" ", "_")


# address text of an item, short when its name is unique in the block
def _short(lookup: dict, block: str, group: str, item: str) -> str:
    return f"{block}#{item}" if len(lookup.get(block, {}).get(item, ())) <= 1 else f"{block}#{group}#{item}"


def address_of(block: str, group: str, item: str) -> str:
    """Address text of an ontology item.

    Args:
        block: block path, such as ``/material/property/pure``.
        group: group of the item in the block.
        item: item name.

    Returns:
        ``<block>#<item>`` when the name is unique in the block, else ``<block>#<group>#<item>``.
    """
    return _short(mappings().lookup, block, group, item)


def parse_address(text: str) -> Address:
    """Parse an item or block address against ``items.csv``.

    Args:
        text: ``<block path>``, ``<block path>#<item>`` or ``<block path>#<group>#<item>``; the
            item is its name, the name with ``_`` for each space, or its ``key_alias``.

    Returns:
        ``Address(block, group, item)`` with the item name of ``items.csv``; group and item are
        None for a block.

    Raises:
        DataAccessError: the block or the item is not in ``items.csv``, or the item name occurs in
            more than one group of the block (the message lists the groups).
    """
    return _parse_in(mappings(), text)


# address parsed against given mappings
def _parse_in(m: _Maps, text: str) -> Address:
    if not isinstance(text, str) or not text.startswith("/"):
        raise DataAccessError(f"address {text!r} does not start with a block path")
    parts = text.split("#")
    block = parts[0]
    if block not in m.lookup:
        raise DataAccessError(f"address {text!r}: block path {block!r} is not in items.csv")
    if len(parts) == 1:
        return Address(block, None, None)
    if len(parts) > 3:
        raise DataAccessError(f"address {text!r} has more than two '#'")
    hits = m.lookup[block].get(parts[-1], set())
    if len(parts) == 3:
        hits = {h for h in hits if h[0] == parts[1]}
    if not hits:
        raise DataAccessError(f"address {text!r}: item {parts[-1]!r} is not in block {block!r}"
                              + (f" group {parts[1]!r}" if len(parts) == 3 else ""))
    if len(hits) > 1:
        groups = ", ".join(sorted(g for g, _ in hits))
        raise DataAccessError(f"address {text!r} is ambiguous: item {parts[-1]!r} occurs in groups {groups}; "
                              f"write <block>#<group>#<item>")
    (group, item), = hits
    return Address(block, group, item)


# canonical address text of an item address, against given mappings
def _canon_in(m: _Maps, text: str) -> str:
    a = _parse_in(m, text)
    if a.item is None:
        raise DataAccessError(f"address {text!r} is a block, not an item")
    return _short(m.lookup, *a)


# ── Mapping check ────────────────────────────────────────────────────────────

# is a record field text a field of the view, or a dotted path below one
def _is_field(text: Any, names: set) -> bool:
    if not isinstance(text, str):
        return text in names
    parts = text.split(".")
    return any(".".join(parts[:i]) in names for i in range(1, len(parts) + 1))


def validate_mappings() -> dict:
    """Check the executable part of the shipped mapping files.

    Returns:
        Counts: ``files``, ``views``, ``readable_views``, ``fields``, ``fields_with_item`` and
        ``fields_with_unit``.

    Raises:
        DataAccessError: one or more defects; the message lists every one.
    """
    m = _package_maps()
    bad = list(m.errors)
    counts = {"files": len(m.files) + len(m.errors), "views": len(m.views), "readable_views": 0,
              "fields": 0, "fields_with_item": 0, "fields_with_unit": 0}
    for v in m.views:
        where = f"{v.file} {v.endpoint}"
        names = {f.get("field") for f, _ in v.fields}
        counts["fields"] += len(v.fields)
        counts["fields_with_item"] += sum(a is not None for _, a in v.fields)
        counts["fields_with_unit"] += sum("unit" in f or "unit_field" in f for f, _ in v.fields)
        for f, _ in v.fields:
            if "unit_field" in f and not _is_field(f["unit_field"], names):
                bad.append(f"{where}: field {f.get('field')!r}: unit_field {f['unit_field']!r} is not a field of the view")
        if "read" not in v.view:
            continue
        r = v.view["read"]
        if not isinstance(r, dict):
            bad.append(f"{where}: read is not a mapping")
            continue
        counts["readable_views"] += 1
        if not isinstance(r.get("path"), str):
            bad.append(f"{where}: read has no path")
        bad += [f"{where}: read key {k!r} is not one of {', '.join(_READ_KEYS)}" for k in r if k not in _READ_KEYS]
        for part in ("page", "filters", "row", "spell", "fixed", "names"):
            if part in r and not isinstance(r[part], dict):
                bad.append(f"{where}: read.{part} is not a mapping")
        sub = {p: r.get(p) if isinstance(r.get(p), dict) else {} for p in ("filters", "row", "spell", "fixed", "names")}
        for part, extra in (("filters", ()), ("row", ("id", "source")), ("spell", ()), ("fixed", ("id", "source"))):
            for k in sub[part]:
                head = str(k).split(".", 1)[0] if part == "row" else k
                if head not in _ROW_FILTERS and head not in extra:
                    bad.append(f"{where}: read.{part} key {k!r} is not a filter name"
                               + (" or id/source" if extra else ""))
        # the server matches a part of a text by default, so the row must confirm each server filter
        bad += [f"{where}: read.filters {k!r} has no row field to confirm it"
                for k in sub["filters"] if k in _ROW_FILTERS and k not in _row_names(sub)]
        for k, target in sub["row"].items():
            field = target.get("field") if isinstance(target, dict) else target
            if isinstance(target, dict):
                split = target.get("split")
                if not (isinstance(split, list) and len(split) == 2 and isinstance(split[0], str)
                        and isinstance(split[1], int)):
                    bad.append(f"{where}: read.row {k!r}: split is not [<separator>, <index>]")
            if not _is_field(field, names):
                bad.append(f"{where}: read.row {k!r}: record field {field!r} is not a field of the view")
        page = r.get("page") if isinstance(r.get("page"), dict) else {}
        if "limit" in page and not (type(page["limit"]) is int and page["limit"] > 0):
            bad.append(f"{where}: read.page.limit {page['limit']!r} is not an integer > 0")
        if "offset" in page and type(page["offset"]) is not int:
            bad.append(f"{where}: read.page.offset {page['offset']!r} is not an integer")
        for part in ("results", "table"):
            if part in r and not isinstance(r[part], str):
                bad.append(f"{where}: read.{part} {r[part]!r} is not a text")
        for k, spelled in sub["spell"].items():
            if not isinstance(spelled, dict):
                bad.append(f"{where}: read.spell {k!r} is not a mapping")
            elif len({json.dumps(c, sort_keys=True) for c in spelled.values()}) != len(spelled):
                bad.append(f"{where}: read.spell {k!r}: two values have the same cloud spelling")
        if sub["names"] and "quantity" not in sub["row"]:
            bad.append(f"{where}: read.names needs read.row.quantity")
        if sub["names"] and _value_field(v) is None:
            bad.append(f"{where}: read.names needs a field with unit_field or a field named 'value'")
        for name, addr in sub["names"].items():
            try:
                _canon_in(m, addr)
            except DataAccessError as exc:
                bad.append(f"{where}: read.names {name!r}: {exc}")
        for f, _ in v.fields:
            if "unit" in f:
                try:
                    units.check(str(f["unit"]))
                except units.UnitError as exc:
                    bad.append(f"{where}: field {f.get('field')!r}: {exc}")
    if bad:
        raise DataAccessError(f"{len(bad)} mapping defects:\n  " + "\n  ".join(bad))
    return counts


# ── Reading values ───────────────────────────────────────────────────────────

# value of a record field, flat name first, then a dotted path into nested objects
def _field(record: dict, name: str) -> Any:
    if name in record:
        return record[name]
    cur: Any = record
    for part in name.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return _MISSING
        cur = cur[part]
    return cur


# row fields of a record: read.row (spelled back) and read.fixed
def _row_fields(read: dict, record: dict) -> dict:
    out: dict = {}
    spell = read.get("spell") or {}
    for name, target in (read.get("row") or {}).items():
        if isinstance(target, dict):
            v = _field(record, target["field"])
            sep, idx = target["split"]
            parts = v.split(sep) if isinstance(v, str) else []
            v = parts[idx] if -len(parts) <= idx < len(parts) else None
        else:
            v = _field(record, target)
        v = None if v is _MISSING else v
        head, _, rest = str(name).partition(".")
        back = {c: r for r, c in (spell.get(head) or {}).items()}
        v = back.get(v, v) if isinstance(v, (str, int, float)) else v
        if rest:
            out.setdefault(head, {})
            if isinstance(out[head], dict):
                out[head][rest] = v
        else:
            out[head] = v
    out.update(read.get("fixed") or {})
    return out


# filter names a view knows as a row field (row or fixed)
def _row_names(read: dict) -> set:
    return {str(k).split(".", 1)[0] for k in (read.get("row") or {})} | set(read.get("fixed") or {})


# does a row value satisfy a filter value (a dict filter matches key by key)
def _match(row_value: Any, want: Any) -> bool:
    if isinstance(want, dict):
        return isinstance(row_value, dict) and all(row_value.get(k) == v for k, v in want.items())
    return row_value == want


# every record of a view for a query, through all pages
def _records(v2, read: dict, params: dict) -> list:
    page = read.get("page")
    limit, offset = (page.get("limit"), page.get("offset", 0)) if isinstance(page, dict) else (None, 0)
    out, prev = [], None
    while True:
        p = dict(params)
        if limit is not None:
            p.update(limit=limit, offset=offset)
        resp = v2.get(read["path"], p or None)
        recs = resp.get(read["results"]) if read.get("results") and isinstance(resp, dict) else resp
        if not isinstance(recs, list):
            raise DataAccessError(f"GET {read['path']} did not return a list of records"
                                  + (f" under {read['results']!r}" if read.get("results") else ""))
        if limit is not None and recs and recs == prev:
            raise DataAccessError(f"GET {read['path']}: offset {offset} returns the same records as the page "
                                  "before; the server does not page")
        out += recs
        count = resp.get("count") if isinstance(resp, dict) else None
        more = offset + len(recs) < count if isinstance(count, int) else len(recs) >= (limit or 0)
        if limit is None or not recs or not more:
            return out
        offset, prev = offset + len(recs), recs


# the field that holds the value of a name/value table
def _value_field(v: _View) -> dict | None:
    return next((f for f, _ in v.fields if "unit_field" in f),
                next((f for f, _ in v.fields if f.get("field") == "value"), None))


# one value row
def _value_row(v: _View, key: str, field: dict, record: dict, base: dict, value: Any) -> dict:
    unit = field.get("unit")
    if unit is None and field.get("unit_field"):
        u = _field(record, field["unit_field"])
        unit = u if isinstance(u, str) and u.strip() else None
    return {"key": key, "value": value, "unit": None if unit is None else str(unit), **base,
            "endpoint": v.endpoint, "field": field.get("field"), "table": v.read.get("table"),
            "hash": content_hash(record)}


# rows of one key with hard filters (a candidate must know each) and soft filters (used where known)
def _query(v2, key: str, hard: dict, soft: dict) -> list[tuple[dict, set]]:
    m = mappings()
    endpoint = hard.pop("endpoint", None)
    candidates, why = [], []
    for v in m.views:
        direct = [f for f, a in v.fields if a == key]
        named = []
        if v.read is not None:
            for name, addr in (v.read.get("names") or {}).items():
                try:
                    if _canon_in(m, addr) == key:
                        named.append(name)
                except DataAccessError:
                    continue
        if not direct and not named:
            continue
        if v.read is None:
            why.append(f"{v.endpoint} ({v.file}): no read mapping")
        elif endpoint is not None and v.endpoint != endpoint:
            why.append(f"{v.endpoint}: left out by endpoint={endpoint!r}")
        else:
            candidates.append((v, direct, named))
    if not candidates:
        raise DataAccessError(f"no readable endpoint maps {key}"
                              + (": " + "; ".join(why) if why else ": no mapping file maps the item"))
    out = []
    for v, direct, named in candidates:
        read, rows_known, query_known = v.read, _row_names(v.read), v.read.get("filters") or {}
        if any(n not in query_known and n not in rows_known for n in hard):
            continue
        if any(isinstance(val, dict) and n not in rows_known for n, val in hard.items()):
            continue
        used_soft = {n: val for n, val in soft.items()
                     if n in rows_known or (n in query_known and not isinstance(val, dict))}
        want = {**hard, **used_soft}
        spell = read.get("spell") or {}
        params = {query_known[n]: (spell.get(n) or {}).get(val, val)
                  for n, val in want.items() if n in query_known and not isinstance(val, dict)}
        value_field = _value_field(v) if named else None
        qfield = (read.get("row") or {}).get("quantity")
        for record in _records(v2, read, params):
            if not isinstance(record, dict):
                raise DataAccessError(f"GET {read['path']}: a record is not an object")
            base = _row_fields(read, record)
            if any(n in rows_known and not _match(base.get(n), val) for n, val in want.items()):
                continue
            for f in direct:
                val = _field(record, f["field"])
                if val is not _MISSING and val is not None:
                    out.append((_value_row(v, key, f, record, base, val), set(used_soft)))
            if value_field is not None and qfield is not None:
                qname = _field(record, qfield if isinstance(qfield, str) else qfield["field"])
                val = _field(record, value_field["field"])
                if qname in named and val is not _MISSING and val is not None:
                    out.append((_value_row(v, key, value_field, record, base, val), set(used_soft)))
    return out


# is a value a number or a (nested) list of numbers
def _numeric(v: Any) -> bool:
    if isinstance(v, list):
        return all(_numeric(x) for x in v)
    return isinstance(v, (int, float)) and not isinstance(v, bool)


# rows of a key with origin preference and unit conversion
def _values(v2, key: str, unit: str | None, hard: dict, soft: dict) -> list[tuple[dict, set]]:
    unknown = sorted(set(hard) - set(FILTERS))
    if unknown:
        raise DataAccessError(f"unknown filter {', '.join(unknown)}: filters are {', '.join(FILTERS)}")
    lists = sorted(n for n, val in {**soft, **hard}.items() if isinstance(val, list) and n != "origin")
    if lists:
        raise DataAccessError(f"filter {', '.join(lists)} is a list: only origin takes a list")
    key = _canon_in(mappings(), key)
    origins = hard.get("origin")
    if isinstance(origins, list):
        out = []
        for o in origins:
            out = _query(v2, key, {**hard, "origin": o}, soft)
            if out:
                break
    else:
        out = _query(v2, key, dict(hard), soft)
    if unit is not None:
        for row, _ in out:
            if row["unit"] is None:
                raise DataAccessError(f"{key} from {row['endpoint']} field {row['field']!r} has no unit: "
                                      f"cannot convert to {unit!r}")
            if not _numeric(row["value"]):
                raise DataAccessError(f"{key} from {row['endpoint']} field {row['field']!r}: value "
                                      f"{row['value']!r} is not a number or a list of numbers")
            try:
                scale, offset = units.factor(row["unit"], unit)
                row["value"] = units.convert(row["value"], row["unit"], unit)
            except units.UnitError as exc:
                raise DataAccessError(f"{key} from {row['endpoint']}: {exc}") from exc
            row["conversion"] = {"from": row["unit"], "to": unit, "scale": scale, "offset": offset}
            row["unit"] = unit
    return out


def content_hash(obj: Any) -> str:
    """Hash of a JSON value that names its algorithm.

    Args:
        obj: JSON value.

    Returns:
        ``sha256:<hex>`` of ``prisma_api.ontology.canonical_json(obj)``.
    """
    return "sha256:" + sha256_of(obj)


def list_values(v2, key: str, *, unit: str | None = None, **filters) -> list[dict]:
    """Value rows of one ontology item from every readable endpoint that maps it.

    Args:
        v2: ``PrismaAPIv2`` object; only its ``get`` is called.
        key: item address, such as ``/material/property/pure#density``.
        unit: unit to convert each value to; None keeps the stated unit.
        **filters: names of ``FILTERS``. ``origin`` may be a list in order of preference;
            ``endpoint="/api/v2/<name>/"`` keeps one endpoint; a dict filter matches when each of
            its keys is equal in the row.

    Returns:
        One value row per record and matching field (the list can be empty).

    Raises:
        DataAccessError: a filter name is not known, a filter other than ``origin`` is a list,
            the key is not an item address, the mapping files do not load, no readable endpoint
            maps the item, a GET does not return a list of records, a record is not an object, a
            server does not page, or a value cannot be converted to ``unit``.
        requests.HTTPError: the server answers with an error status.
    """
    return [row for row, _ in _values(v2, key, unit, filters, {})]


# value at a JSON pointer (RFC 6901) that starts with "/"
def _take(obj: Any, pointer: str) -> Any:
    if not pointer.startswith("/"):
        raise DataAccessError(f"take {pointer!r} is not a JSON pointer")
    for part in pointer[1:].split("/"):
        if re.search(r"~(?![01])", part):
            raise DataAccessError(f"take {pointer!r} is not a JSON pointer")
        part = part.replace("~1", "/").replace("~0", "~")
        if isinstance(obj, list) and re.fullmatch(r"0|[1-9]\d*", part) and int(part) < len(obj):
            obj = obj[int(part)]
        elif isinstance(obj, dict) and part in obj:
            obj = obj[part]
        else:
            raise DataAccessError(f"take {pointer!r}: the response holds no {part!r}")
    return obj


def request(v2, spec: dict) -> dict:
    """One cloud request of a ``$request`` reference and the value it takes.

    Args:
        v2: ``PrismaAPIv2`` object; only its ``get`` is called.
        spec: ``{"get": <path>, "params": {...}, "take": <JSON pointer (RFC 6901) that starts
            with "/", into the response>, "unit": <unit>}`` with an optional
            ``"key": <item address>``; the unit is stated, not converted.

    Returns:
        ``{"request", "value", "unit", "key", "hash"}``; ``hash`` is the ``content_hash`` of the
        response.

    Raises:
        DataAccessError: ``spec`` is not an object, ``get``, ``take`` or ``unit`` is missing or
            not a text, ``get`` does not start with ``/``, ``key`` is not an item address,
            ``take`` is not a JSON pointer, or the response does not hold it.
        requests.HTTPError: the server answers with an error status.
    """
    if not isinstance(spec, dict):
        raise DataAccessError(f"$request {spec!r} is not an object")
    missing = [k for k in ("get", "take", "unit") if not isinstance(spec.get(k), str)
               or (k == "get" and not spec[k].startswith("/"))]
    if missing:
        raise DataAccessError(f"$request {spec!r} has no {', '.join(missing)}")
    key = _canon_in(mappings(), spec["key"]) if spec.get("key") is not None else None
    resp = v2.get(spec["get"], spec.get("params"))
    return {"request": spec, "value": _take(resp, spec["take"]), "unit": spec["unit"], "key": key,
            "hash": content_hash(resp)}


# ── References ───────────────────────────────────────────────────────────────

# binding entry as {"key", "unit"?, <filters>} with every key checked
def _entry(field: str, entry: Any) -> dict:
    if isinstance(entry, str):
        entry = {"key": entry}
    if not isinstance(entry, dict) or "key" not in entry:
        raise DataAccessError(f"binding entry {field!r} is not an item address or an object with a key")
    for k in entry:
        if k not in ("key", "unit") and k not in FILTERS:
            raise DataAccessError(f"binding entry {field!r} key {k!r} is not key, unit or a filter name")
    return entry


# one value: given filters {name: (value, from)} plus the study filters a candidate knows
def _one(v2, key: str, unit: str | None, given: dict, study: dict | None) -> tuple[Any, dict]:
    hard = {n: val for n, (val, _) in given.items()}
    soft = {n: study[n] for n in STUDY_FILTERS if n not in hard and isinstance(study, dict) and n in study}
    rows = _values(v2, key, unit, hard, soft)
    if not rows:
        raise DataAccessError(f"no value for {key} with filters {hard}"
                              + (f" and study filters {soft}" if soft else ""))
    if len(rows) > 1:
        differ = sorted({k for r, _ in rows for k in r if k != "hash" and any(o.get(k) != r.get(k) for o, _ in rows)})
        raise DataAccessError(f"{len(rows)} values for {key} with filters {hard}: the rows differ in "
                              f"{', '.join(differ) or 'hash'}")
    row, used = rows[0]
    filters = {n: {"value": val, "from": src} for n, (val, src) in given.items()}
    filters.update({n: {"value": soft[n], "from": "study"} for n in sorted(used)})
    return row["value"], {**row, "filters": filters}


def resolve(v2, reference: dict, study: dict | None = None, binding: dict | None = None) -> Resolved:
    """Value of one ``$data`` or ``$request`` reference.

    Args:
        v2: ``PrismaAPIv2`` object; only its ``get`` is called.
        reference: ``{"$request": {...}}``; ``{"$data": <item address>, <filters>, "unit": ...}``;
            or ``{"$data": <block path>, "name" | "material": ..., <filters>, "override": {...},
            "binding": <name>}``.
        study: study values; each name of ``STUDY_FILTERS`` that the reference does not state is
            used for the endpoints that know that filter.
        binding: for a block, ``{<model field>: <item address> | {"key": <item address>,
            "unit": ..., <filters>}}``.

    Returns:
        ``Resolved(value, rows)``; for a block the value is ``{<model field>: value}``.

    Raises:
        DataAccessError: the reference is not an object, holds both or none of ``$data`` and
            ``$request``, a key that is not known, or a key besides ``$request`` in a
            ``$request`` reference; an address is not in ``items.csv``; ``name`` and
            ``material`` differ; ``override`` or ``binding`` is on an item address, or
            ``override`` is not an object; a block has no binding, or a binding entry is
            malformed or outside the block; a ``$request`` fails as in ``request``; or a value
            has zero or more than one row.
        requests.HTTPError: the server answers with an error status.
    """
    ref = reference
    if not isinstance(ref, dict):
        raise DataAccessError(f"reference {reference!r} is not an object")
    for k in ref:
        if k not in _REFERENCE_KEYS and k not in FILTERS:
            raise DataAccessError(f"reference key {k!r} is not one of {', '.join(_REFERENCE_KEYS + FILTERS)}")
    if ("$data" in ref) == ("$request" in ref):
        raise DataAccessError(f"reference {reference!r} must hold exactly one of $data and $request")
    if "$request" in ref:
        if len(ref) > 1:
            raise DataAccessError(f"reference {reference!r}: a $request reference holds no other key")
        row = request(v2, ref["$request"])
        return Resolved(row["value"], [row])
    given = {n: (v, "reference") for n, v in ref.items() if n in FILTERS}
    if "name" in ref:
        if "material" in ref and ref["material"] != ref["name"]:
            raise DataAccessError(f"reference {reference!r}: name and material differ")
        given["material"] = (ref["name"], "reference")
    addr = parse_address(ref["$data"])
    if addr.item is not None:
        extra = [k for k in ("override", "binding") if k in ref]
        if extra:
            raise DataAccessError(f"reference {reference!r}: {', '.join(extra)} is for a block, not an item")
        value, row = _one(v2, address_of(*addr), ref.get("unit"), given, study)
        return Resolved(value, [row])
    if not isinstance(binding, dict):
        raise DataAccessError(f"block reference {ref['$data']!r} has no binding: a block needs "
                              "{<model field>: <item address>}")
    override = ref.get("override") or {}
    if not isinstance(override, dict):
        raise DataAccessError(f"reference {reference!r}: override is not an object")
    value, rows = {}, []
    for field, entry in binding.items():
        if field in override:
            continue
        entry = _entry(field, entry)
        a = parse_address(entry["key"])
        if a.item is None or not (a.block == addr.block or a.block.startswith(addr.block.rstrip("/") + "/")):
            raise DataAccessError(f"binding entry {field!r}: {entry['key']!r} is not an item of block {addr.block!r}")
        mine = {**given, **{n: (v, "binding") for n, v in entry.items() if n in FILTERS}}
        value[field], row = _one(v2, address_of(*a), entry.get("unit", ref.get("unit")), mine, study)
        rows.append({**row, "model_field": field})
    for field, v in override.items():
        value[field] = v
        rows.append({"model_field": field, "value": v, "override": True})
    return Resolved(value, rows)


# JSON pointer text of one key (RFC 6901)
def _pointer(key: Any) -> str:
    return str(key).replace("~", "~0").replace("/", "~1")


def resolve_document(v2, doc: dict, bindings: dict | None = None) -> tuple[dict, dict]:
    """Replace every reference of a case document by its value and build the lock.

    Args:
        v2: ``PrismaAPIv2`` object; only its ``get`` is called.
        doc: case document (``format``, ``graph.nodes[].config``, optional ``study``); every dict
            outside ``study`` that holds ``$data`` or ``$request`` is a reference.
        bindings: ``{<binding name>: {<model field>: ...}}`` for block references.

    Returns:
        ``(resolved, lock)``: a copy of the document with values in place of references, and the
        lock that names the UTC time of the read and, per reference, the reference, its binding
        table, value and rows.

    Raises:
        DataAccessError: a binding name is not in ``bindings``, or a reference does not resolve.
    """
    import prisma_api

    study = doc.get("study")
    refs = []
    responses = {}

    # GET of v2, sent one time per equal (path, params)
    def get(path: str, params: dict | None = None) -> Any:
        key = (path, canonical_json(params or {}))
        if key not in responses:
            responses[key] = v2.get(path, params)
        return responses[key]

    read_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # copy of a node with each reference replaced
    def walk(node: Any, path: str) -> Any:
        if isinstance(node, dict):
            if "$data" in node or "$request" in node:
                name = node.get("binding")
                if name is not None and name not in (bindings or {}):
                    raise DataAccessError(f"{path}: binding {name!r} is not in the bindings")
                table = (bindings or {}).get(name)
                res = resolve(SimpleNamespace(get=get), node, study, table)
                ref = {"path": path, "reference": copy.deepcopy(node)}
                if name is not None:
                    ref["binding"] = copy.deepcopy(table)
                refs.append({**ref, "value": copy.deepcopy(res.value), "rows": res.rows})
                return copy.deepcopy(res.value)
            return {k: copy.deepcopy(v) if path == "" and k == "study" else walk(v, f"{path}/{_pointer(k)}")
                    for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v, f"{path}/{i}") for i, v in enumerate(node)]
        return copy.deepcopy(node)

    resolved = walk(doc, "")
    rows = [r for ref in refs for r in ref["rows"] if r.get("table") is not None]
    if rows:
        stamps = get("/table-timestamps/")
        stamps = stamps.get("timestamps") if isinstance(stamps, dict) else None
        for r in rows:
            r["table_timestamp"] = stamps.get(r["table"]) if isinstance(stamps, dict) else None
    lock = {"_schema": "prisma_api.case_lock.v1", "read_at": read_at,
            "source_hash": content_hash(doc), "resolved_hash": content_hash(resolved),
            "client": {"tool": "prisma_api", "tool_version": prisma_api.__version__},
            "server": v2._base_url(), "mappings": copy.deepcopy(mappings().source),
            "references": refs}
    return resolved, lock
