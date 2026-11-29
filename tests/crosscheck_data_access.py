"""
Cross-check script: data access mappings against the live server
================================================================
For each readable view of ``prisma_api/mappings`` (a view with a ``read`` mapping) this script
makes one GET of ``read.path`` with the smallest page the mapping permits (``limit=1`` when the
mapping has ``page``, else the whole list), then reports:

    status     HTTP status of the GET, or the error
    records    number of records in the response
    missing    mapped fields with ``seen: live`` or ``seen: both`` that neither the first record nor the
               response holds; ``a[].b`` is ``b`` in the first element of the list ``a``, and a field
               under an empty or absent list is not checked
    filters    for each ``read.filters`` name that is also a ``read.row`` field: the value of that row
               field in the first record, sent as the one query parameter (spelled through
               ``read.spell``) with a page of 50 records; ``ok`` when every returned record holds the
               same value; ``part: <names>`` when the server also returns other values (it matches a
               part of a text; ``data_access`` then keeps the rows with the exact value); the names
               that fail when no returned record holds the value; ``-`` with no record or no such filter
    table      whether ``read.table`` is a key of ``timestamps`` in the /table-timestamps/ response

It sends GET requests only and is not collected by pytest. A failure of one endpoint is recorded
and the run continues.

Usage
-----
    python tests/crosscheck_data_access.py
    python tests/crosscheck_data_access.py --dev
    python tests/crosscheck_data_access.py --json report.json

Exit codes
----------
0  every readable view answered, holds every live mapped field and passes its filters
1  one or more views failed, miss a mapped field or fail a filter
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import prisma_api
from prisma_api import data_access as da

_SEEN = ("live", "both")
_UNCHECKED = object()


# records of one response under read.results, or the response when it is the list
def _record_list(read: dict, resp: Any) -> list | None:
    recs = resp.get(read["results"]) if read.get("results") and isinstance(resp, dict) else resp
    return recs if isinstance(recs, list) else None


# value at a mapped field name: flat name, else dotted parts where ``a[]`` steps into the first list element
def _lookup(obj: Any, name: str) -> Any:
    if isinstance(obj, dict) and name in obj:
        return obj[name]
    cur = obj
    for part in name.split("."):
        key, many = (part[:-2], True) if part.endswith("[]") else (part, False)
        if not isinstance(cur, dict) or key not in cur:
            return _UNCHECKED if many else da._MISSING
        cur = cur[key]
        if many:
            if not isinstance(cur, list) or not cur:
                return _UNCHECKED
            cur = cur[0]
    return cur


# value of a mapped field in the first record, else in the response
def _seen_value(first: dict, resp: Any, name: str) -> Any:
    v = _lookup(first, name)
    if v is da._MISSING and isinstance(resp, dict):
        top = _lookup(resp, name)
        return v if top is da._MISSING or top is _UNCHECKED else top
    return v


# filters whose query does not return only records with the first record's row value
def _check_filters(v2, read: dict, first: dict, params: dict | None) -> tuple[int, list[str], list[str]]:
    row_heads = {str(k).split(".", 1)[0] for k in read.get("row") or {}}
    names = [n for n in read.get("filters") or {} if n in row_heads]
    want_all = da._row_fields(read, first)
    # one record cannot show that the server applies the filter, so the probe asks for 50
    probe = {**params, "limit": 50} if params else {}
    checked, failed, part = 0, [], []
    for n in names:
        want = want_all.get(n)
        if want is None or isinstance(want, dict):
            continue
        checked += 1
        query = {read["filters"][n]: ((read.get("spell") or {}).get(n) or {}).get(want, want), **probe}
        try:
            recs = _record_list(read, v2.get(read["path"], query))
        except (requests.RequestException, ValueError) as exc:
            failed.append(f"{n} ({type(exc).__name__}: {exc})")
            continue
        hits = [isinstance(r, dict) and da._row_fields(read, r).get(n) == want for r in recs or []]
        if not any(hits):
            failed.append(n)
        elif not all(hits):
            part.append(n)
    return checked, failed, part


# table names of the /table-timestamps/ response, or the error text
def _tables(v2) -> tuple[set | None, str | None]:
    try:
        resp = v2.get("/table-timestamps/")
    except (requests.RequestException, ValueError) as exc:
        return None, f"{type(exc).__name__}: {exc}"
    stamps = resp.get("timestamps") if isinstance(resp, dict) else None
    return (set(stamps), None) if isinstance(stamps, dict) else (None, "no timestamps object in the response")


# one row of the report for one readable view
def _check_view(v2, view, tables: set | None) -> dict:
    read = view.read
    page = read.get("page")
    params = {"limit": 1, "offset": page.get("offset", 0)} if isinstance(page, dict) else None
    row = {"file": view.file, "endpoint": view.endpoint, "path": read.get("path"), "params": params,
           "status": None, "error": None, "records": None, "missing": [], "unchecked": [], "filters": None, "filters_checked": 0, "filters_part": [],
           "table": read.get("table"),
           "table_in_timestamps": None if read.get("table") is None or tables is None else read["table"] in tables}
    try:
        resp = v2.get(read["path"], params)
        row["status"] = 200
    except requests.HTTPError as exc:
        row["status"] = exc.response.status_code if exc.response is not None else None
        row["error"] = str(exc)
        return row
    except (requests.RequestException, ValueError) as exc:
        row["error"] = f"{type(exc).__name__}: {exc}"
        return row
    recs = _record_list(read, resp)
    if recs is None:
        row["error"] = "no list of records" + (f" under {read['results']!r}" if read.get("results") else "")
        return row
    row["records"] = len(recs)
    first = recs[0] if recs and isinstance(recs[0], dict) else None
    if first is not None:
        live = [f["field"] for f, _ in view.fields if f.get("seen") in _SEEN]
        seen = {name: _seen_value(first, resp, name) for name in live}
        row["missing"] = [n for n in live if seen[n] is da._MISSING]
        row["unchecked"] = [n for n in live if seen[n] is _UNCHECKED]
        checked, failed, row["filters_part"] = _check_filters(v2, read, first, params)
        row["filters_checked"], row["filters"] = checked, failed if checked else None
    return row


# the report as one text table and a count line
def _print_report(rows: list[dict], table_error: str | None) -> None:
    print(f"{'endpoint':<44} {'status':>6} {'records':>7} {'table':<6} {'filters':<12} missing")
    for r in rows:
        status = r["status"] if r["status"] is not None else "error"
        records = "-" if r["records"] is None else r["records"]
        table = {True: "yes", False: "no", None: "-"}[r["table_in_timestamps"]]
        filters = "-" if r["filters"] is None else ", ".join(r["filters"]) or (
            "part: " + ", ".join(r["filters_part"]) if r["filters_part"] else "ok")
        missing = ", ".join(r["missing"]) or ("" if r["error"] is None else r["error"][:80])
        if r["unchecked"]:
            missing += f" (not checked, empty list: {', '.join(r['unchecked'])})"
        print(f"{r['endpoint']:<44} {status!s:>6} {records!s:>7} {table:<6} {filters:<12} {missing}")
    if table_error:
        print(f"/table-timestamps/: {table_error}")
    failed = sum(r["error"] is not None for r in rows)
    missing = sum(bool(r["missing"]) for r in rows)
    print(f"{len(rows)} readable views: {len(rows) - failed} answered, {failed} failed, "
          f"{missing} miss a mapped field, {sum(r['filters_checked'] for r in rows)} filters checked "
          f"({sum(len(r['filters_part']) for r in rows)} match a part of the text), "
          f"{sum(bool(r['filters']) for r in rows)} views fail a filter, "
          f"{sum(r['table_in_timestamps'] is False for r in rows)} table not in timestamps")


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Cross-check the data access mappings against the live server (GET only).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument("--dev", action="store_true", help="Local dev server (default: production).")
    p.add_argument("--json", metavar="PATH", help="Write the report as JSON to this file.")
    return p


def main() -> int:
    args = _build_parser().parse_args()
    v2 = prisma_api.init(local_dev=args.dev).v2
    v2.set_return_format("json")
    views = [v for v in da.mappings().views if v.read is not None]
    tables, table_error = _tables(v2)
    rows = [_check_view(v2, v, tables) for v in views]
    _print_report(rows, table_error)
    if args.json:
        Path(args.json).write_text(json.dumps({"server": v2._base_url(), "table_timestamps_error": table_error,
                                               "views": rows}, indent=2) + "\n", encoding="utf-8")
        print(f"report: {args.json}")
    return 1 if any(r["error"] is not None or r["missing"] or r["filters"] for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
