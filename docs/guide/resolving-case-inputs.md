---
title: Resolving case inputs
order: 30
---

# Resolving case inputs

An input in the `config` of a case node can be a plain value or can name data on the PrISMa
platform. `prisma-case resolve` replaces each reference by its value and writes a lock file that
names the cloud rows each value came from. The lock wins: while the case, its binding tables and
the two files are in step, no request is sent, and a changed cloud value is taken only with
`--upgrade`.

## Three ways to state an input

```json
"hours_per_year": 8500
"density_kg_m3": {"$data": "/material/property/pure#density", "material": "LAGNAK_clean",
                  "species": "CO2", "origin": "theoretical", "unit": "kg/m3"}
"cepci": {"$request": {"get": "/cost-indices/", "params": {"year": 2023},
                       "take": "/results/0/CEPCI", "unit": "1"}}
```

| Form | Meaning |
|---|---|
| value | used as written |
| `{"$data": <item address>, <filters>, "unit": ...}` | one value of an ontology item; exactly one cloud row must match: zero rows or more than one stop the command (the message names the filters, or the row fields that differ) |
| `{"$request": {"get", "params", "take", "unit"}}` | one GET below `/api/v2`; `take` is a JSON Pointer (RFC 6901) that starts with `/`, into the response; `unit` is stated, not converted; an optional `"key": <item address>` says what the value is; the reference holds no other key |

An item address is `<block path>#<item>`, or `<block path>#<group>#<item>` when the item name
occurs in more than one group of the block. The item is its name in the ontology, the name with
`_` for each space (`heat_capacity`), or its alias.

Filters are the names of `prisma_api.data_access.FILTERS`: `material`, `species`, `origin`,
`quantity`, `energy_kind`, `location`, `price_year`, `currency`, `assessment_year`,
`scenario_label`, `at`, `owner`, `endpoint`. Only `origin` takes a list, in order of preference
(`["experimental", "theoretical"]`). `owner` is the record that a row of `/properties/` belongs to:
`{"kind": "region", "id": 3}`. `unit` converts the value; the row records the conversion.
A key is read as it is written: a key that is not a filter name, `$data`, `$request`, `unit`,
`override`, `binding` or `name` stops the command.

A top-level `study` object gives `location`, `assessment_year`, `scenario_label`, `price_year` and
`currency` to every reference that does not state them, for the endpoints that know that filter.
The lock states for each filter whether it came from the reference, the study or the binding.

## Block references and the binding file

A reference to a block fills several model fields at once:

```json
"sorbent": {"$data": "/material/property", "name": "LAGNAK_clean", "species": "CO2",
            "origin": "theoretical", "binding": "sorbent", "override": {"void_fraction": 0.4}}
```

`name` is the `material` filter. `binding` names an entry of the binding file, which maps each
model field to an item address in that block (or below it), or to an object with `key`, an
optional `unit` and filters (the entry's filters and unit win over the reference's):

```yaml
sorbent:
  density_kg_m3: {key: "/material/property/pure#density", unit: kg/m3}
  cp_j_gk: "/material/property/pure#heat capacity"
  void_fraction: "/material/property/pure/solid#void fraction"
```

A field in `override` takes the override value and is not fetched. The block resolves to
`{<model field>: value}`.

## Commands

```
prisma-case resolve cases/dac_min/dac_min.json --binding bindings.yaml
prisma-case resolve cases/dac_min/dac_min.json --binding bindings.yaml --out runs/dac_min
prisma-case resolve cases/dac_min/dac_min.json --binding bindings.yaml --check
prisma-case resolve cases/dac_min/dac_min.json --binding bindings.yaml --upgrade
```

`resolve` writes two files beside the case, or in the folder `--out`:

| File | Content |
|---|---|
| `<stem>.resolved.json` | the case with each reference replaced by its value |
| `<stem>.lock.json` | `_schema`, `read_at` (UTC time of the cloud read), `source_hash`, `resolved_hash`, `client`, `server`, `mappings`, and per reference its JSON pointer `path`, the reference as written, the `binding` table (block references), the value and the rows (endpoint, field, record id, table, table timestamp, filters and their origin, unit conversion, `hash` of the record, or of the response for `$request`) |

Every hash is `sha256:<hex>`. `read_at` is part of no hash and no comparison.

The case is **in step** when the lock file exists, its `source_hash` is the hash of the case, the
resolved file exists and its hash is `resolved_hash`. Then:

| Situation | `resolve` | `resolve --upgrade` |
|---|---|---|
| in step, each `binding` of the lock equal to the binding file's table | returns the lock; no request, no write | resolves and writes |
| no lock file | resolves and writes | resolves and writes |
| any other case with no change of the cause `cloud` | resolves and writes | resolves and writes |
| a change with the cause `cloud` | writes nothing; lists the changes; exit 1 | resolves and writes |

`--check` resolves from the cloud, writes nothing, and lists each change against the lock. A
change has a cause:

- `cloud`: the reference as written, its binding table and the filters of its rows are equal in
  the two locks, but the value or a row hash differs;
- `case`: the reference, its binding table or its row filters differ, or the reference is in one
  lock only. When the hash of the case differs and no other change has the cause `case`, one
  `case` change with the path `""` is added: the case changed outside its references.

Output of `resolve` when it writes, or when the case is in step:

```
resolved: <folder>/<stem>.resolved.json
lock: <folder>/<stem>.lock.json
  references: <n>
```

Output of `--check`, and of `resolve` stopped by a cloud change (which also prints
`<case>: a cloud value changed since the lock; nothing written (take it with prisma-case resolve <case> --upgrade)`
on stderr), one line per change and a last line:

```
  cloud: /graph/nodes/4/config/cepci: 576.1 -> 590.2
  cloud: /graph/nodes/2/config/density_kg_m3: 1100.0 -> 1100.0 (rows changed)
  case: the case changed outside its references
3 change(s) against the lock
```

A value is `(not in the lock)` or `(not in the case)` for a reference in one lock only; with no
change the last line is `in step with the lock`. `--json` prints the report
`{"done": "resolved", "resolved", "lock", "references"}` or the list of changes
`{"path", "cause", "was", "now"}`. `--dev` reads the local dev server instead of production.

| Exit code | Meaning |
|---|---|
| 0 | files written, or in step; `--check` found no change |
| 1 | `--check` found a change, or a cloud change stopped `resolve` |
| 2 | an error: the case, the binding file or the lock cannot be read, `--check` finds no lock file, a reference does not resolve, or a request fails |

From Python:

```python
import prisma_api
from prisma_api import case_sync

api = prisma_api.init()
lock = case_sync.resolve(api, "cases/dac_min/dac_min.json", "bindings.yaml")
lock = case_sync.resolve(api, "cases/dac_min/dac_min.json", "bindings.yaml", upgrade=True)
changes = case_sync.lock_changes(api, "cases/dac_min/dac_min.json", "bindings.yaml")
doc = case_sync.load_resolved("cases/dac_min/dac_min.json")
api.v2.list_values("/material/property/pure#density", unit="kg/m3", material="LAGNAK_clean")
```

`resolve` raises `case_sync.LockChanged` (a `SyncError` with the list in `changes`) where the
command exits 1. `load_resolved` sends no request: it returns the case itself when the case holds
no `$data` and no `$request` key outside `study`, the resolved document when the case is in step, and else raises
`SyncError` that names `prisma-case resolve <case>`.
