---
title: Resolving case inputs
order: 30
---

# Resolving case inputs

An input in the `config` of a case node can be a plain value or can name data on the PrISMa
platform. `prisma-case resolve` replaces each reference by its value before a run and writes a lock
file that names the cloud rows each value came from. A run reads plain values only.

## Three ways to state an input

```json
"hours_per_year": 8500
"density_kg_m3": {"$data": "/material/property/pure#density", "material": "LAGNAK_clean",
                  "origin": "theoretical", "unit": "kg/m3"}
"cepci": {"$request": {"get": "/cost-indices/", "params": {"year": 2023},
                       "take": "results[0].CEPCI", "unit": "1"}}
```

| Form | Meaning |
|---|---|
| value | used as written |
| `{"$data": <item address>, <filters>, "unit": ...}` | one value of an ontology item; exactly one cloud row must match, else the command fails |
| `{"$request": {"get", "params", "take", "unit"}}` | one GET below `/api/v2`; `take` is keys joined by `.` with `[n]` indexes; `unit` is stated, not converted; an optional `"key": <item address>` says what the value is |

An item address is `<block path>#<item>`, or `<block path>#<group>#<item>` when the item name
occurs in more than one group of the block. The item is its name in the ontology, the name with
`_` for each space (`heat_capacity`), or its alias.

Filters are the names of `prisma_api.data_access.FILTERS`: `material`, `species`, `origin`,
`quantity`, `energy_kind`, `location`, `price_year`, `currency`, `assessment_year`,
`scenario_label`, `at`, `endpoint`. `origin` can be a list in order of preference
(`["experimental", "theoretical"]`). `unit` converts the value; the lock records the conversion. A
key that starts with `+` is read without the `+` (`"+energy_kind"` is `energy_kind`).

A top-level `study` (or `+study`) object gives `location`, `assessment_year`, `scenario_label`,
`price_year` and `currency` to every reference that does not state them, for the endpoints that
know that filter. The lock states for each filter whether it came from the reference, the study or
the binding.

## Block references and the binding file

A reference to a block fills several model fields at once:

```json
"sorbent": {"$data": "/material/property", "name": "LAGNAK_clean", "origin": "theoretical",
            "binding": "sorbent", "override": {"void_fraction": 0.4}}
```

`name` is the `material` filter. `binding` names an entry of the binding file, which maps each
model field to an item address of that block, or to an object with `key`, an optional `unit` and
filters (the entry's filters win over the reference's):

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
```

`resolve` writes two files beside the case, or in the folder `--out`:

| File | Content |
|---|---|
| `<stem>.resolved.json` | the case with each reference replaced by its value |
| `<stem>.lock.json` | `_schema`, `source_hash`, `resolved_hash`, `client`, `server`, `mappings`, and per reference its JSON pointer `path`, the reference as written, the value and the rows (endpoint, field, record id, table, table timestamp, filters and their origin, unit conversion, sha256 of the record) |

`--check` resolves again, writes nothing, and lists each reference whose value or row hashes
differ from the lock. It exits 1 when one differs and 0 when none does. An error status of the
server (401, 403, 500) also exits 1: then nothing is listed on stdout and the HTTP error is on
stderr. `--json` prints the
machine form; `--dev` reads the local dev server instead of production. A missing lock file, a
file that cannot be read, or a reference that does not resolve stops the command with exit code 2
and the reason.

From Python:

```python
import prisma_api
from prisma_api import case_sync

api = prisma_api.init()
lock = case_sync.resolve(api, "cases/dac_min/dac_min.json", "bindings.yaml")
changes = case_sync.lock_changes(api, "cases/dac_min/dac_min.json", "bindings.yaml")
api.v2.values("/material/property/pure#density", unit="kg/m3", material="LAGNAK_clean")
```
