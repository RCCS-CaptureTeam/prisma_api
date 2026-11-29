# PrISMa API — Python Client Reference (v2)

> **Package:** `prisma_api` v0.4.6  
> **v2 Base URL:** `https://prisma-platform.org/api/v2/`  
> **Authentication:** `X-API-Key` header (set via config file or `PRISMA_API_KEY` env var)

See [API_REFERENCE_V1.md](API_REFERENCE_V1.md) for the v1 (`api.get_materials_data`) reference.

---

## Initialisation

```python
import prisma_api

api = prisma_api.init()                # PRODUCTION (prisma-platform.org)
api = prisma_api.init(local_dev=True)  # local dev server on localhost:<dev_host_port>
api.v2                                 # PrismaAPIv2 instance, attached automatically
```

`init()` prints the API base URL it connected to. `local_dev=False` (the
default) means **production**, so test uploads should use `local_dev=True`.

API key lookup with the default `use_config_file=True`:

1. `config.yaml` (see `prisma_api.locate_config()`), if it exists;
2. otherwise the env vars `PRISMA_API_KEY`, `PRISMA_API_DEV_API_KEY`,
   `PRISMA_API_DEV_HOST_PORT`;
3. otherwise an interactive prompt that writes `config.yaml`. Without a
   terminal (e.g. CI) this raises `RuntimeError` naming the env vars instead.

`init(use_config_file=False)` reads the env vars only.
`init(upload_timeout=300)` sets the default timeout (seconds, default 120)
for PUT upserts; change it later with `api.v2.upload_timeout = ...`.

All upsert bodies are cleaned before sending: NaN/±inf/`pd.NA`/`NaT` become
`null` and numpy values become plain JSON values.

---

## v2 Methods (`api.v2`)

All v2 methods are accessed via the `api.v2` attribute. List endpoints return a
`pd.DataFrame` by default; detail endpoints return a `dict`. Call
`api.v2.set_return_format('json')` to make all list endpoints return
`list[dict]` instead (`'dataframe'` restores the default).

---

### Health

#### `api.v2.health()`

```python
api.v2.health()
# {'status': 'ok', 'version': '2.0.0'}
```

---

### Data access by ontology item

The mapping files in `prisma_api/mappings/` join each cloud field to one ontology item. These
methods read values by item address (`<block path>#<item>`, or `<block path>#<group>#<item>` when
the name occurs in more than one group of the block). `get` and `list_values` return plain JSON
whatever `set_return_format` says; `resolve` returns `Resolved(value, rows)`. A reference or filter error raises
`prisma_api.data_access.DataAccessError`; an error status of the server raises `requests.HTTPError`. The guide
[Resolving case inputs](docs/guide/resolving-case-inputs.md) shows the case-file side
(`prisma-case resolve`).

#### `api.v2.get(path, params=None)`

GET of any path below `/api/v2`; returns the raw JSON. `$request` references use it.

```python
api.v2.get('/cost-indices/', {'year': 2023})
# {'count': ..., 'results': [{'id': ..., 'Year': 2023, 'HIPC': ..., 'CEPCI': ..., 'UStoEUR_FX': ...}, ...]}
```

---

#### `api.v2.list_values(key, *, unit=None, **filters)`

One value row per record and matching field, from every readable endpoint that maps the item.
`filters` are the names of `prisma_api.data_access.FILTERS` (`material`, `species`, `origin`,
`quantity`, `energy_kind`, `location`, `price_year`, `currency`, `assessment_year`,
`scenario_label`, `at`, `endpoint`). A filter goes into the query where the endpoint takes it and
is then applied to the row; an endpoint that knows neither is left out. Only `origin` takes a
list, in order of preference; `endpoint='/api/v2/<name>/'` keeps one endpoint. `unit` converts
each value and adds a `conversion` entry.

```python
api.v2.list_values('/material/property/pure#density', unit='kg/m3', material='LAGNAK_clean')
# one row per record, of this shape:
# [{'key': '/material/property/pure#density', 'value': ..., 'unit': 'kg/m3',
#   'id': 12, 'material': 'LAGNAK_clean', 'species': ..., 'origin': 'theoretical',
#   'endpoint': '/api/v2/carbon-zeopp/', 'field': 'Density_g_per_cm3', 'table': 'Carbon_ZeoPP',
#   'hash': 'sha256:<hex of the canonical JSON of the record>',
#   'conversion': {'from': 'g/cm3', 'to': 'kg/m3', 'scale': 1000.0, 'offset': 0.0}}]
```

Only the row fields the endpoint's mapping gives are present. A record whose field is absent or
`None` gives no row; the list can be empty. An unknown filter name, a list in a filter other than
`origin`, an address that is not an item, an item that no readable endpoint maps, or a value that
cannot be converted to `unit` raises `DataAccessError`.

---

#### `api.v2.resolve(reference, study=None, binding=None)`

Value of one reference, as `prisma_api.data_access.Resolved(value, rows)`:

```python
api.v2.resolve({'$data': '/material/property/pure#density', 'material': 'LAGNAK_clean', 'species': 'CO2',
                'unit': 'kg/m3'})
api.v2.resolve({'$request': {'get': '/cost-indices/', 'params': {'year': 2023},
                             'take': '/results/0/CEPCI', 'unit': '1'}})
api.v2.resolve({'$data': '/material/property', 'name': 'LAGNAK_clean', 'species': 'CO2',
                'override': {'void': 0.4}},
               binding={'rho': {'key': '/material/property/pure#density', 'unit': 'kg/m3'},
                        'cp': '/material/property/pure#heat capacity',
                        'void': '/material/property/pure/solid#void fraction'})
# Resolved(value={'rho': ..., 'cp': ..., 'void': 0.4}, rows=[...])
```

- A one-value reference must match exactly one row: zero rows (the message names the filters), or
  more than one (the message names the row fields that differ), raise.
- `take` of a `$request` is a JSON Pointer (RFC 6901) that starts with `/`, into the response; `unit` is stated, not
  converted. Its row is `{'request', 'value', 'unit', 'key', 'hash'}`, `hash` being
  `sha256:<hex>` of the response. A `$request` reference holds no other key.
- A key of a reference that is not `$data`, `$request`, `unit`, `override`, `binding`, `name` or a
  name of `FILTERS` raises.
- `study` gives `location`, `assessment_year`, `scenario_label`, `price_year` and `currency` where
  the reference states none, for the endpoints that know that filter.
- A block reference needs `binding`; each entry is an item of that block or below it, or
  `{'key': ..., 'unit': ..., <filters>}` (the entry's filters and unit win). A field in
  `override` is not fetched and gives the row `{'model_field', 'value', 'override': True}`.
- Each `$data` row carries `filters` (`{name: {'value': ..., 'from': 'reference' | 'study' | 'binding'}}`)
  and, for a block, `model_field`.

---

### Flowsheets

#### `api.v2.get_flowsheet(name='dac_min')`

Returns the DB-normalised flowsheet payload for the named object.

```python
api.v2.get_flowsheet('dac_min')
```

---

#### `api.v2.get_flowsheet_bundle(name='dac_min')`

Returns the bundled flowsheet payload for the named object.

```python
api.v2.get_flowsheet_bundle('dac_min')
```

---

#### `api.v2.upsert_flowsheets(flowsheets, screening_analysis_name=None, on_exists='append', appendix='_v4')`

Bulk-upserts flowsheet records via `PUT /api/v2/flowsheets/upsert/`.

| Argument | Type | Default | Description |
|---|---|---|---|
| `flowsheets` | `pd.DataFrame \| list[dict]` | — | Records to upload. |
| `screening_analysis_name` | `str \| None` | `None` | Should match one of the nested screening-analysis names returned by `list_case_studies()`. Omitting it is experimentation-only and raises a `UserWarning`. |
| `on_exists` | `str` | `'append'` | `'append'` (adds `appendix` suffix on conflict) or `'overwrite'`. |
| `appendix` | `str` | `'_v4'` | Suffix used only in append mode. |

```python
api.v2.upsert_flowsheets(df, screening_analysis_name='UK_2030_screening')
api.v2.upsert_flowsheets(df, on_exists='overwrite')
```

---

### Catalog

#### `api.v2.list_materials(name=None, limit=10_000, structural_order=None)`

Fetches all matching materials, paginating internally (page size 500) so
result sets larger than the server default page size are returned
transparently. Prints a one-line summary (`"N materials loaded from <server>"`).

```python
api.v2.list_materials()
api.v2.list_materials(name='ABEX')     # substring filter
api.v2.list_materials(limit=0)          # no cap — fetch everything
api.v2.list_materials(structural_order='amorphous_polymer')  # materials with no unit cell, so no CIF
```
```
   id    name                                           cif_url  material_id material_backend        gas_basis
0   1  ABEXEM  https://prisma-platform.org/media/structures/ABEXEM.cif       ABEXEM  tabular_binary_iast  [CO2, N2, H2O]
1   2  FOOFOO  https://prisma-platform.org/media/structures/FOOFOO.cif       FOOFOO  tabular_binary_iast       [CO2, N2]
```

Each record also includes `supports_humid_ternary`, `tags`, `provenance`,
`lifecycle`, `metadata`, and `source_path` (mostly reserved/`None` fields).

---

#### `api.v2.preflight_material_check(name)`

Returns `True` if at least one material matches `name` (substring), `False`
otherwise. Thin wrapper over `list_materials(name=name, limit=1)`.

```python
api.v2.preflight_material_check('ABEXEM')   # True
```

---

#### `api.v2.list_cifs(tag=None)`

Returns a plain `list[str]` of MOF names that have CIF files, optionally
filtered by `tag`.

```python
api.v2.list_cifs()
# ['ABEXEM', 'FOOFOO', ...]
```

---

#### `api.v2.get_cifs(mof, structured=True, pandas=True, save_dir=None)`

Fetch CIF payload(s) for one or more MOF names via `GET /api/v2/cifs/files/`.

| Argument | Type | Default | Description |
|---|---|---|---|
| `mof` | `str \| list[str]` | — | One MOF name, or a list for batch fetch. |
| `structured` | `bool` | `True` | Return structured JSON instead of raw CIF text. |
| `pandas` | `bool` | `True` | When `structured=True`, convert tabular sections (e.g. `elements`, `atom_site`) to `pd.DataFrame`. |
| `save_dir` | `str \| None` | `None` | Only valid when `structured=False`; downloads and saves the CIF file(s) to this directory. |

```python
api.v2.get_cifs('ABEXEM')                          # structured dict, nested DataFrames
api.v2.get_cifs(['ABEXEM', 'FOOFOO'])              # list of structured dicts
api.v2.get_cifs('ABEXEM', structured=False, save_dir='./downloads/cifs')
# './downloads/cifs/ABEXEM.cif'
```

---

#### `api.v2.get_material(material_id=None, *, name=None, bundle=<all>, sim_or_exp=None, good_structure=None, limit=500, offset=0, include_cif_text=False, cif_timeout=60)`

Return one or more material detail records, optionally bundled with related
isotherms / Zeo++ / water KPIs / CIF metadata.

| Argument | Description |
|---|---|
| `material_id` | Fetch one material by integer PK. |
| `name` | `str` for one material (name-matched), or `list[str]` for many. Exactly one of `material_id`/`name` must be given. |
| `bundle` | Omit for all bundles `['isotherms','zeopp','water_kpis','cif']`; `None` for root-only; or an explicit subset list. |
| `sim_or_exp`, `good_structure`, `limit`, `offset` | Forwarded as filters to the bundled science-data sub-queries. |
| `include_cif_text` | If `True` (with `'cif'` bundle selected), downloads and parses the CIF text into a structured dict. |
| `cif_timeout` | Timeout (seconds) for the CIF text download. |

```python
api.v2.get_material(1)                                       # by id, all bundles
api.v2.get_material(1, bundle=None)                          # root-only
api.v2.get_material(name='ABEXEM')                           # direct name lookup
api.v2.get_material(name=['ABEXEM', 'HKUST'], bundle=None)   # list lookup -> list[dict]
api.v2.get_material(1, bundle=['isotherms'])                 # only isotherms bundle
```
```python
{
    'id': 1,
    'name': 'ABEXEM',
    'cif_url': 'https://prisma-platform.org/media/structures/ABEXEM.cif',
    'isotherms': [...],
    'zeopp': [...],
    'water_kpis': [...],
    'cif': {'url': '...', 'filename': 'ABEXEM.cif'},
}
```

---

#### `api.v2.get_materials_psdi(name=None, limit=500, offset=0, structural_order=None)`

Returns a `pd.DataFrame` of PSDI (extended crystallographic) material records.

| Parameter | Type | Description |
|-----------|------|-------------|
| `name` | `str \| None` | Filter by name substring (case-insensitive) |
| `limit` | `int` | Max records per page (default 500) |
| `offset` | `int` | Pagination offset (default 0) |

Columns returned: `id`, `name`, `cif_url`, `cif_filename`, `formula_descriptive`, `formula_hill`, `formula_reduced`, `formula_anonymous`, `formula`, `formula_calculated`, `chemical_name`, `periodic_dimensions`, `smiles`, `spacegroup_hm`, `spacegroup_hall`, `spacegroup_number`, `cell_volume`, `cell_lengths`, `cell_angles`, `cell_ratios`, `unit_cell`

```python
df = api.v2.get_materials_psdi()
df = api.v2.get_materials_psdi(name='ABEX')
df = api.v2.get_materials_psdi(structural_order=['crystalline', 'amorphous_polymer'])
```

---

#### `api.v2.get_material_psdi(material_id)`

Returns a `dict` with the full PSDI detail record for a single material, including all list fields plus linker/node chemistry and element composition.

Extra fields over `get_materials_psdi`: `smiles_linker`, `formula_linker`, `smiles_linker_PubChem`, `formula_linker_PubChem`, `count_dict_PubChem`, `smiles_node`, `formula_node`, `elements` (list of dicts with `symbol`, `atomic_number`, `mass_fraction`)

```python
api.v2.get_material_psdi(1)
```

---

#### `api.v2.get_molecules(name=None, limit=500, offset=0)` / `api.v2.get_molecule(molecule_id)`

```python
api.v2.get_molecules()
api.v2.get_molecule(1)
# {'id': 1, 'name': 'CO2'}
```

---

#### `api.v2.get_elements(symbol=None, name=None, limit=500, offset=0)` / `api.v2.get_element(element_id)`

```python
api.v2.get_elements(symbol='Fe')
api.v2.get_element(26)
# {'id': 26, 'symbol': 'Fe', 'name': 'Iron', 'atomic_number': 26, 'atomic_weight': 55.845}
```

---

#### `api.v2.get_regions(code=None, name=None, limit=500, offset=0)` / `api.v2.get_region(region_id)`

```python
api.v2.get_regions(code='GB')
api.v2.get_region(1)
# {'id': 1, 'name': 'United Kingdom', 'code': 'GB'}
```

---

#### `api.v2.get_coordinates(kinds=("sources", "sinks", "regions"))`

Map coordinates of every source, sink and region (all pages), with their provenance.
Rows have `id`, `name`, `slug` (sources/sinks) or `code` (regions), `lat`, `lon`,
`coords_reference` and `coords_note`. Servers older than prisma_cloud 0.6.22 give no
provenance and no region coordinates.

```python
api.v2.get_coordinates(["sources"])
# {'sources': [{'id': 11, 'name': 'DAC Source Northernlights', 'slug': 'DAC_source_northernlights',
#               'lat': 60.555712, 'lon': 4.886031,
#               'coords_reference': {'id': 874, 'Name': 'https://maps.app.goo.gl/...', 'Url': ..., ...},
#               'coords_note': 'Location of the CO2 source. From PrISMa_Platform ...'}]}
```

---

#### `api.v2.upsert_coordinates(payload, only_missing=True, dry_run=False, raise_on_error=False)`

`PUT /api/v2/{sources,sinks,regions}/` (prisma_cloud >= 0.6.22). Writes `lat`, `lon`,
`coords_reference` and `coords_note` of stored rows; rows are matched (sources/sinks on
`slug` or `name`, regions on `code`), never created. `coords_reference` is a Reference
Name or `{Name, Url, Doi, Description, Year}`; a stored Reference with the same Name, Url
or Doi is reused. With `only_missing` (the default) stored coordinates are never replaced:
a row whose stored lat/lon differ is listed in `skipped`. Row errors warn
(`PrismaRowErrorWarning`) or, with `raise_on_error`, raise `PrismaUpsertError`.

`python manage.py compare_case_studies --payload FILE` on the server writes a payload of the
coordinates it lacks, from the PrISMa_Platform library and production.

```python
payload = json.load(open("coords_payload.json"))
api.v2.upsert_coordinates(payload, dry_run=True)
api.v2.upsert_coordinates(payload)
# {'sources': {'created': 0, 'updated': 4, 'unchanged': 0, 'skipped': [], 'changes': [...], ...}}
```

---

#### `api.v2.get_sources(name=None, limit=500, offset=0)` / `api.v2.get_source(source_id)`

```python
api.v2.get_sources()
api.v2.get_source(1)
# {'id': 1, 'name': 'Coal Plant', 'short_name': 'CP', 'slug': 'coal_source', 'lat': None, 'lon': None,
#  'coords_reference': None, 'coords_note': None, ...}
```

---

#### `api.v2.get_scopes(name=None, limit=500, offset=0)` / `api.v2.get_scope(scope_id)`

Scope wrappers normalise common scalar payload values to practical runtime types:

- `"7"` -> `int`
- `"0.935"` -> `float`
- `"true"`/`"false"` -> `bool`
- ISO datetime strings (for example `2026-07-01T12:34:56Z`) -> `datetime`
- JSON-encoded arrays/objects (for example `'["pilot", "uk"]'`) -> `list`/`dict`

For `get_scopes(...)` in default DataFrame mode, datetime-like columns are converted to pandas datetime dtype.

```python
api.v2.get_scopes()
api.v2.get_scopes(name='point')
api.v2.get_scope(7)
# {'id': 7, 'name': 'Point Source'}
```

---

#### `api.v2.get_sinks(name=None, limit=500, offset=0)` / `api.v2.get_sink(sink_id)`

```python
api.v2.get_sinks()
api.v2.get_sink(1)
# {'id': 1, 'name': 'North Sea'}
```

---

#### `api.v2.get_transport_scenarios(name=None, limit=500, offset=0)` / `api.v2.get_transport_scenario(ts_id)`

```python
api.v2.get_transport_scenarios()
api.v2.get_transport_scenario(1)
# {'id': 1, 'name': 'Pipeline 200km'}
```

---

#### `api.v2.get_transports(name=None, limit=500, offset=0)` / `api.v2.get_transport(transport_id)`

Transport mode/leg records (distinct from `get_transport_scenarios`).

```python
api.v2.get_transports()
api.v2.get_transport(1)
```

---

#### `api.v2.get_utilities(name=None, limit=500, offset=0)` / `api.v2.get_utility(utility_id)`

```python
api.v2.get_utilities()
api.v2.get_utility(1)
# {'id': 1, 'name': 'Steam'}
```

---

#### `api.v2.get_references(name=None, doi=None, limit=500, offset=0)` / `api.v2.get_reference(ref_id)`

```python
api.v2.get_references(doi='10.1017/9781009157896')
api.v2.get_reference(1)
# {'id': 1, 'Name': 'IPCC AR6', 'Doi': '10.1017/9781009157896'}
```

---

#### `api.v2.get_subsystems(name=None, type=None, limit=500, offset=0)` / `api.v2.get_subsystem(subsystem_id)`

```python
api.v2.get_subsystems(type='dac')
api.v2.get_subsystem(1)
```

---

#### `api.v2.get_properties(name=None, domain=None, category=None, object_id=None, limit=500, offset=0, content_type=None)` / `api.v2.get_property(property_id)`

Generic key/value property records linked to any model object via a Django
`GenericForeignKey` (`content_type` + `object_id`). Object ids are only unique
per owner model, so filter on `content_type` (`'mof'`, `'processconditions'`,
`'sink'`, ...) together with `object_id`.

```python
api.v2.get_properties(domain='TEA', category='params_amb')
api.v2.get_properties(content_type='processconditions', object_id=34)
api.v2.get_property(1)
```

---

#### `api.v2.get_material_properties(material=None, material_id=None, category=None, category_prefix=None, name=None, domain=None, match='exact', limit=2000, offset=0)` / `api.v2.upsert_material_properties(payload, prune=False, raise_on_error=False)`

Per-material properties and model parameters: fitted isotherm models,
pellet properties, prices, LCA links. Stored as `Property` rows on the
material and keyed by `(material, category, name)`; `value` may be any JSON.
They also appear, read-only, as the `properties` section of
`get_material_bundles`.

```python
api.v2.get_material_properties(material='Zeolite_13X', category_prefix='analytical.')
api.v2.upsert_material_properties([
    {'material': 'Zeolite_13X', 'category': 'analytical.CO2', 'name': 'q_s_b',
     'value': 3.257, 'units': 'mol/kg',
     'reference': {'doi': '10.1007/s10450-020-00199-3', 'name': 'Wilkins et al. 2020'}},
], prune=True)   # prune: rows of analytical.CO2 on Zeolite_13X not listed are deleted
```

---

#### `api.v2.get_equipment(name=None, group=None, limit=500, offset=0)` / `api.v2.get_equipment_item(equipment_id)`

```python
api.v2.get_equipment(group='Blower')
api.v2.get_equipment_item(1)
```

---

#### `api.v2.get_equipment_costs(equipment_id=None, limit=500, offset=0)` / `api.v2.get_equipment_cost(cost_id)`

```python
api.v2.get_equipment_costs(equipment_id=1)
api.v2.get_equipment_cost(1)
```

---

#### `api.v2.get_equipment_designs(equipment_id=None, key=None, limit=500, offset=0)` / `api.v2.get_equipment_design(design_id)`

```python
api.v2.get_equipment_designs(equipment_id=1, key='D1')
api.v2.get_equipment_design(1)
```

---

#### `api.v2.get_process_conditions(name=None, type=None, limit=500, offset=0)` / `api.v2.get_process_condition(condition_id)`

```python
api.v2.get_process_conditions(type='tvsa')
api.v2.get_process_condition(1)
```

`get_process_condition` also returns the condition's parameters as
`properties` (one `{name, value, units, description, reference_name, reference_doi}`
per record of the source YAML).

---

#### `api.v2.get_process_configurations(name=None, type=None, limit=500, offset=0)` / `api.v2.get_process_configuration(config_id)`

```python
api.v2.get_process_configurations(type='dac')
api.v2.get_process_configuration(1)
```

---

#### `api.v2.get_contactor_configurations(name=None, type=None, limit=500, offset=0)` / `api.v2.get_contactor_configuration(config_id)`

```python
api.v2.get_contactor_configurations(type='kiln')
api.v2.get_contactor_configuration(1)
```

---

#### `api.v2.get_cost_indices(year=None, limit=500, offset=0)` / `api.v2.get_cost_index(index_id)`

```python
api.v2.get_cost_indices(year=2030)
api.v2.get_cost_index(1)
```

---

#### `api.v2.get_constants(param=None, limit=500, offset=0)` / `api.v2.get_constant(constant_id)`

```python
api.v2.get_constants(param='R')
api.v2.get_constant(1)
```

---

#### `api.v2.get_mea_baselines(name=None, limit=500, offset=0)` / `api.v2.get_mea_baseline(mea_id)`

```python
api.v2.get_mea_baselines()
api.v2.get_mea_baseline(1)
```

---

#### `api.v2.get_mea_kpis(name=None, category=None, limit=500, offset=0)` / `api.v2.get_mea_kpi(kpi_id)`

```python
api.v2.get_mea_kpis(category='CAC')
api.v2.get_mea_kpi(1)
```

---

### Science Data

#### `api.v2.get_isotherm(mof=None, molecule=None, temperature_min=None, temperature_max=None, sim_or_exp=None, good_structure=None, limit=500, offset=0)`

> Renamed from `get_isotherms` (plural) — the singular `get_isotherm` is the
> current method name.

```python
api.v2.get_isotherm()                                        # all records
api.v2.get_isotherm(mof='ABEXEM', molecule='CO2')           # by MOF + molecule
api.v2.get_isotherm(sim_or_exp='sim', good_structure=True)  # simulated, good structures only
api.v2.get_isotherm(temperature_min=273, temperature_max=350)
```
```
   id     mof molecule  T_ref_K sim_or_exp  good_structure  Henry_mol_per_kg_Pa  Uptake_mol_per_kg  Heat_kJ_per_mol
0   1  ABEXEM      CO2    298.0        sim            True             1.23e-05               2.45            35.0
1   2  FOOFOO      CO2    303.0        exp           False             4.10e-06               1.12            28.4
```

---

#### `api.v2.get_water_kpis(mof=None, molecule=None, source=None, sim_or_exp=None, good_structure=None, limit=500, offset=0)`

```python
api.v2.get_water_kpis()
api.v2.get_water_kpis(mof='ABEXEM', source='Coal Plant')
api.v2.get_water_kpis(sim_or_exp='sim', good_structure=True)
```
```
   id     mof molecule        source sim_or_exp  good_structure  water_uptake_kg_per_tCO2
0  10  ABEXEM      H2O    Coal Plant        sim            True                      4.12
1  11  FOOFOO      H2O  Natural Gas          exp           True                      5.78
```

Integer FK columns `MOF` / `Molecule` are stripped automatically — use the
human-readable `mof` / `molecule` string columns instead.

---

#### `api.v2.get_carbon_zeopp(mof=None, good_structure=None, limit=500, offset=0)` / `api.v2.get_carbon_zeopp_item(item_id)`

Simulated Zeo++ geometric characterisation data.

```python
api.v2.get_carbon_zeopp(mof='ABEXEM', good_structure=True)
api.v2.get_carbon_zeopp_item(1)
```

---

#### `api.v2.get_carbon_zeopp_experimental(mof=None, limit=500, offset=0)` / `api.v2.get_carbon_zeopp_experimental_item(item_id)`

Experimental Zeo++ geometric characterisation data.

```python
api.v2.get_carbon_zeopp_experimental(mof='ABEXEM')
api.v2.get_carbon_zeopp_experimental_item(1)
```

---

### AutoPrism Tables

> `adsorption-isotherm`, the HTTP 400 "no rows stored" response, match-by-value
> for `mixture`/`config`, and the `unknown_fields` / `new_structures` notices
> need prisma_cloud **>= 0.6.16**. Older servers return 404 for
> `adsorption-isotherm`.
>
> Since 0.6.16, `adsorption_isotherm` holds isotherms for **every gas, H2
> included**. `/isotherm-h2/` is a deprecated alias over the same table: GET
> returns its `component == "H2"` rows, PUT writes there (`component` defaults
> to `"H2"`, other gases are rejected), and ids are `adsorption_isotherm` ids.
> The `*_isotherm_h2*` methods still work but emit a `DeprecationWarning`.

#### Exact-match name filter

The AutoPrism getters take `match` next to their name filter (`structure`, or
`mof` on `get_zeopp_metrics`), and `get_autoprism_collection` forwards it.
`match="exact"` makes the name filter an exact (case-insensitive) match;
the default is a substring match (`"LAGNAK"` also returns `"LAGNAK_clean"`).
Any other value than `None`, `"exact"` or `"contains"` raises `ValueError`
before a request is sent. Servers without the filter ignore it.

```python
api.v2.get_heat_capacity(structure='LAGNAK', match='exact')
```

AutoPrism table upserts share one signature:

```python
api.v2.upsert_<table>(payload, meta_provenance=None, repo_dir=None, timeout=None,
                      raise_on_error=False, check_ids=True)
```

`payload` may be a `dict`, `list[dict]`, `pd.DataFrame`, or the collection
form `{"<collection key>": [...]}`. All fields are forwarded unchanged except
`meta_provenance`.

#### Provenance

Every row's `meta_provenance` is replaced with:

- `meta_provenance`, used as-is, when given (recommended for programs that
  know their own provenance);
- otherwise provenance derived from git in `repo_dir`, or in the current
  working directory when `repo_dir` is omitted. This describes the calling
  program's repository, not prisma_api. Keys: `source_repo`,
  `source_repo_url` (with any `user:token@` credentials removed),
  `source_repo_semantic_version` (from that repo's `pyproject.toml`),
  `source_repo_tag`, `source_commit_hash`.

```python
api.v2.upsert_zeopp_metrics(rows, meta_provenance={
    'source_repo': 'AutoPrism',
    'source_repo_url': 'https://github.com/AutoPrism/AutoPrism',
    'source_repo_semantic_version': '0.1.0',
    'source_repo_tag': '0.1.0',
    'source_commit_hash': '724b0306f6b21f953fba21e424cdda230525862f',
})
```

**Job files.** A row may carry `meta_provenance: {"files": [...]}`, the files
the job that produced it read and wrote; that `files` list is kept on the row
(everything else in the row's `meta_provenance` is replaced as above). Build it
with `prisma_api.provenance_files(paths, root=job_dir)`, which returns
`[{"path", "sha256", "bytes"}]` with paths relative to `root`. A malformed list
raises `ValueError` before sending. The server (prisma_cloud >= 0.6.24) links
each row to a provenance record identified by repo, commit and the file list,
so rows from jobs with the same files share one record; their GETs return it
as `meta_provenance`, with `files` and `files_sha256`.

```python
from prisma_api import provenance_files
files = provenance_files(['results/mofchecker.csv', 'cifs/LAGNAK.cif'], root=job_dir)
rows = [{**row, 'meta_provenance': {'files': files}} for row in rows]
api.v2.upsert_mofchecker(rows)
```

#### Lookup keys

The server keeps **one row per configuration**: an upsert updates the stored
row with the same lookup key, otherwise it creates a new one. A new `config`,
zeo++ `scale` or CIF `md5` therefore adds a row rather than replacing the
earlier result.

| Method | Lookup key | Send to avoid overwrites/ambiguity |
|---|---|---|
| `upsert_adsorption_singlepoint` | structure, md5, mixture, config, component, temperature_K, pressure_bar | `config` / `config_hash` |
| `upsert_heat_capacity` | structure, md5, temperature_K | `md5` |
| `upsert_isotherm_h2` (deprecated) | shared with `upsert_adsorption_isotherm`, including `config` | `config` |
| `upsert_adsorption_isotherm` | structure, md5, isotherm_id, config, component, temperature_K, pressure_bar | `config` |
| `upsert_mofchecker` | structure, md5 | — |
| `upsert_zeopp_metrics` | mof, md5, probe, scale | `scale` |

If a row leaves out a key field and more than one stored row matches, the
server rejects that row as ambiguous; it appears in `errors`.

#### Nested objects

| Nested object | Identified by |
|---|---|
| `run` | `id` (required) |
| `run.workflow` | `id` (required) |
| `result` | `id` (required) |
| `mixture` | `id`, or `mixture_id` (nested, or flat on the row) |
| `config` | `id`, or `config_hash` (nested, or flat on the row) |
| `structure` | MOF pk (`id`), or exact `name` |

- `mixture` / `config` without an `id` are matched by value, or created with
  an id derived from the value, so every client converges on the same record.
- For `run`, `run.workflow` and `result`, derive the `id` from the content so
  repeat uploads update the same records:

  ```python
  import uuid
  NS = uuid.uuid5(uuid.NAMESPACE_URL, "https://github.com/<org>/<repo>/runs")
  row["run"] = {"id": str(uuid.uuid5(NS, f"{step}:{key}")),
                "workflow": {"id": str(uuid.uuid5(NS, f"workflow:{step}"))}}
  ```

- `structure` names match exactly (`LAGNAK` and `LAGNAK_clean` are different
  MOFs). An unknown name **creates a MOF** (see `new_structures` below). Only
  `id` and `name` are read from `structure`; other keys (e.g. `source`) are
  not stored.

With `check_ids=True` (default) the client raises `ValueError` before sending
if a row breaks these rules. Pass `check_ids=False` to skip the check.

#### Responses, rejected rows and warnings

Response body: `created`, `updated`, and when non-empty `errors`
(`[{"item": ..., "errors": {...}}]`), `unknown_fields` and `new_structures`.

| Status | Meaning | Client behaviour |
|---|---|---|
| 200 | All rows stored | Returns the body |
| 207 | Some rows rejected | Returns the body; `PrismaRowErrorWarning` |
| 400 with `errors` | **No rows stored** | Returns the body; `PrismaRowErrorWarning` saying "no rows stored" |
| 400 without `errors`, other 4xx/5xx | Request failed | Raises `requests.HTTPError` |

With `raise_on_error=True`, rejected rows raise `prisma_api.PrismaUpsertError`
instead (a `RuntimeError`; `.result` holds the body). `upsert_computation_runs`
behaves the same. Other v2 upserts (flowsheets, TEA/LCA tables, material
bundles) keep raising `requests.HTTPError` on any 400; the body is on
`exc.response`.

Server notices are warnings only, never errors (`raise_on_error` does not
apply):

- `prisma_api.PrismaUnknownFieldsWarning` — `unknown_fields`
  (`{field: row_count}`) lists payload keys the server did not store, i.e.
  schema drift. `meta_provenance` is never listed.
- `prisma_api.PrismaNewStructureWarning` — `new_structures` lists MOF names
  this request created because the `structure` name matched no existing MOF.
- `prisma_api.PrismaMd5WithoutCifWarning` — `md5_without_cif`
  (`[{"structure", "md5"}]`) lists stored rows whose input CIF (named by its
  md5) the platform does not have. Upload the files with
  `upsert_autoprism_cifs`; the key is absent once every row has its CIF.

Example payloads (generated from a real AutoPrism export):
`reference_data/autoprism/01/mock_payload_*.json`.

---

#### `api.v2.upsert_autoprism_cifs(cifs, tags=None, create_materials=True, batch_size=50, raise_on_error=False, timeout=300)`

Uploads the exact CIF file each AutoPrism result was computed from, bound to
the MOF named by `structure`. Each item is
`{"structure": name, "content": cif_text, "md5": md5_of_the_bytes}`;
`content` must be the file's exact text (bytes decoded as UTF-8, no newline
translation), and a given `md5` that doesn't match it raises `ValueError`.
Each CIF row is sent with its `md5`, which the server checks again and records
on the `CIF` row (with its `sha256`).

Files are stored as **`{structure}__autoprism_{md5[:12]}.cif`**, never under
the bare structure name. The server stores CIFs as `cifs/<basename>`, and a
new file replaces an old one of the same basename; that stored file is often
shared by `MOF.cif_file` and several `CIF` rows (e.g. `cifs/LAGNAK_clean.cif`
backs the MOF and 4 CIF records), so a bare-name upload would overwrite the
platform's curated CIF. A stored path over 100 characters (`CIF.file`) raises
`ValueError`.

The upload goes through `upsert_material_bundles` (`PUT
/materials/bundle/upsert/`), one bundle per structure in batches of
`batch_size`, each bundle in its own server transaction. The material is
matched by **exact** name, as the table upserts are, and created if missing
(`create_materials=True`), so a CIF and its results land on the same MOF.
Tags must already exist on the server; send them spelled as stored
(`'autoprism'`).

Re-sending an unchanged CIF updates the same row. A changed CIF has a new md5,
hence a new file name and a new `CIF` row beside the old one.

Returns `{"created": n, "updated": n, "materials_created": [names], "errors":
[{index, material, error}]}`. The server answers **207 when any bundle failed,
even all of them**, so failures are judged from `errors`: a non-empty list
emits `PrismaRowErrorWarning`, or raises `PrismaUpsertError` with
`raise_on_error=True`. `materials_created` emits `PrismaNewStructureWarning`.

```python
api.v2.upsert_autoprism_cifs(
    [{'structure': 'LAGNAK', 'content': text, 'md5': md5}],
    tags=['autoprism'],
)
```

Read them back with `get_material_bundles` / `get_cifs`: AutoPrism's are the
material's `*__autoprism_*.cif` rows.

---

#### `api.v2.get_computation_runs(workflow_id=None, step=None, status=None, limit=500, offset=0)` / `api.v2.get_computation_run(run_id)`

```python
api.v2.get_computation_runs(workflow_id='wf-1', step='adsorption', status='done')
api.v2.get_computation_run(7)
```

---

#### `api.v2.upsert_computation_runs(payload, timeout=None, raise_on_error=False)`

PUT wrapper for `/api/v2/computation-runs/`. `payload` may be a `dict`,
`list[dict]`, or `pd.DataFrame`. All provided fields are forwarded unchanged,
including newly introduced server fields. Rejected rows are handled as above.

```python
api.v2.upsert_computation_runs({
    'id': 7,
    'workflow_id': 'wf-7',
    'step': 'adsorption',
    'status': 'done',
})
```

---

#### `api.v2.upload_computation_run_bundle(run_id, bundle_path, timeout=None)` / `api.v2.download_computation_run_bundle(run_id, dest, verify=True, timeout=300)`

Stores a run's provenance bundle (any file, e.g. a `.tar.gz`) on the platform
(`PUT /api/v2/computation-runs/<id>/bundle/`, prisma_cloud >= 0.6.24). The
SHA-256 is computed here and sent with the file; the server measures the upload
again and refuses it on a mismatch, or when it differs from a bundle hash
already on the run (raises `requests.HTTPError` with the server's reason). It
then sets the run's `provenance_bundle_sha256` and `provenance_bundle_uri`.
The run must already exist. Returns `{"id", "sha256", "bytes", "uri", "replaced"}`.

`download_computation_run_bundle` saves the bundle to `dest` (a file, or a
folder to use the server's file name) and, with `verify=True`, raises
`ValueError` if it doesn't match the run's `provenance_bundle_sha256`.

```python
api.v2.upload_computation_run_bundle(run_id, 'bundles/job_42.tar.gz')
api.v2.download_computation_run_bundle(run_id, 'downloads/')
```

---

#### `api.v2.get_adsorption_singlepoint(structure=None, md5=None, mixture_id=None, component=None, limit=500, offset=0, match=None)`

```python
api.v2.get_adsorption_singlepoint(structure='ABEXEM', component='CO2')
```

`api.v2.get_adsorption_singlepoint_item(row_id)` returns one row by id.
`api.v2.upsert_adsorption_singlepoint(payload, ...)` — collection key
`adsorption_singlepoints`.

---

#### `api.v2.get_heat_capacity(structure=None, temperature_K=None, limit=500, offset=0, match=None)`

```python
api.v2.get_heat_capacity(structure='ABEXEM', temperature_K=298.0)
```

`api.v2.get_heat_capacity_item(row_id)` returns one row by id.
`api.v2.upsert_heat_capacity(payload, ...)` — collection key
`heat_capacities`.

---

#### `api.v2.get_isotherm_h2(structure=None, isotherm_id=None, component=None, temperature_K=None, pressure_bar=None, limit=500, offset=0, match=None)` — deprecated

Deprecated (`DeprecationWarning`): results and ids come from
`adsorption_isotherm`. Use `get_adsorption_isotherm(component='H2')`.

```python
api.v2.get_adsorption_isotherm(structure='ABEXEM', component='H2')
```

`api.v2.get_isotherm_h2_item(row_id)` (deprecated) returns one
`adsorption_isotherm` row by id; use `get_adsorption_isotherm_item`.
`api.v2.upsert_isotherm_h2(payload, ...)` (deprecated) writes to
`adsorption_isotherm` with `component` defaulting to `"H2"`; other gases are
rejected. Use `upsert_adsorption_isotherm` with `component='H2'`. Collection
key `isotherm_H2s` (deprecated).

---

#### `api.v2.get_adsorption_isotherm(structure=None, isotherm_id=None, component=None, temperature_K=None, pressure_bar=None, limit=500, offset=0, md5=None, match=None)`

Isotherms for **every gas, H2 included** (prisma_cloud >= 0.6.16), with the
gas in `component`, which is required on upload. The `component` filter is an
exact match, so `'H2'` won't return `'H2O'`.

```python
api.v2.get_adsorption_isotherm(structure='ABEXEM', component='CO2')
```

`api.v2.get_adsorption_isotherm_item(row_id)` returns one row by id.
`api.v2.upsert_adsorption_isotherm(payload, ...)` — collection key
`adsorption_isotherms`. H2 rows go here too (`component='H2'`).

---

#### `api.v2.get_mofchecker(structure=None, md5=None, is_mof=None, MOFQ=None, limit=500, offset=0, match=None)`

```python
api.v2.get_mofchecker(structure='ABEXEM', is_mof=True)
```

`api.v2.get_mofchecker_item(row_id)` returns one row by id.
`api.v2.upsert_mofchecker(payload, ...)` — collection key `mofchecker`. The
server stores the formal-charge columns `positive_charge_from_linkers`,
`negative_charge_from_linkers`, `linker_formal_charge`,
`implied_metal_oxidation_sum`, `implied_metal_oxidation_per_metal`,
`formal_charge_plausible`, `formal_charge_reason`, `has_high_charges`,
`cif_net_atom_site_charge` and `cif_charge_neutral`.

---

#### `api.v2.get_zeopp_metrics(mof=None, md5=None, probe=None, limit=500, offset=0, match=None)`

```python
api.v2.get_zeopp_metrics(mof='ABEXEM', probe='N2')
```

`api.v2.get_zeopp_metrics_item(row_id)` returns one row by id.
`api.v2.upsert_zeopp_metrics(payload, ...)` — collection key
`zeopp_metrics`.

---

#### `api.v2.get_autoprism_collection(workflow_id=None, step=None, status=None, structure=None, mof=None, md5=None, mixture_id=None, component=None, isotherm_id=None, temperature_K=None, pressure_bar=None, probe=None, is_mof=None, MOFQ=None, limit=500, offset=0, match=None, include_deprecated_h2=True)`

Fetches AutoPrism records in one call and returns a dict with:

- `computation_runs`
- `adsorption_singlepoints`
- `heat_capacities`
- `isotherm_H2s` — deprecated subset of `adsorption_isotherms` (its
  `component == "H2"` rows); don't add it to `adsorption_isotherms`. Left out
  with `include_deprecated_h2=False`, which becomes the default in the next
  minor release before the key is removed.
- `adsorption_isotherms` — every gas, H2 included
- `mofchecker`
- `zeopp_metrics`
- `meta_provenance`

`structure` filters adsorption_singlepoint, heat_capacity, isotherm_h2,
adsorption_isotherm and mofchecker; `mof` filters zeopp_metrics. If
`structure` is omitted and `mof` is provided, `mof` is used for both. A section
whose request fails is returned empty with a `UserWarning` (e.g.
`adsorption_isotherms` against a server older than 0.6.16). `match` is
forwarded to every request that sends `structure` or `mof`.

CIFs are not part of the collection; see `upsert_autoprism_cifs` above.

```python
bundle = api.v2.get_autoprism_collection(
    mof='ABEXEM',
    md5='abc123',
    component='CO2',
    probe='N2',
)

bundle['adsorption_isotherms']
bundle['zeopp_metrics']
```

---

#### `api.v2.upsert_autoprism_collection(payload, meta_provenance=None, repo_dir=None, timeout=None, raise_on_error=False, check_ids=True, cif_tags=None)`

Upserts every section present in a combined AutoPrism payload
(`cifs`, `computation_runs`, `adsorption_singlepoints`, `heat_capacities`,
`adsorption_isotherms`, `mofchecker`, `zeopp_metrics`; `isotherm_H2s` is
deprecated).

`cifs` holds `upsert_autoprism_cifs` items and is uploaded **first**, tagged
with `cif_tags`, so new MOFs are created with their CIF. Its summary is
`sections["cifs"]` (same status values); its counts are added to `totals` and
its `materials_created` to `totals["new_structures"]`.

An `isotherms` key may hold isotherm rows for mixed gases, H2 included: all
are added to `adsorption_isotherms`. The deprecated `isotherm_H2s` key is
still accepted (with a `DeprecationWarning`): its rows go through the H2
alias endpoint, with `component: "H2"` added where missing.

Provenance for the AutoPrism tables comes from, in order: the
`meta_provenance` argument, the payload's top-level `meta_provenance`, then
git in `repo_dir` / the current directory.

A section fails if its request raises or if the server rejects any of its
rows (HTTP 207, or 400 when no row is stored). A failed section has
`status: "error"` (nothing written) or `"partial"` (some rows written), plus
`rejected` (count) and `errors` (the first few row errors).
`totals["rejected"]` counts rejected rows across sections.

Failures **do not raise by default**: `overall_status` is `"partial_failure"`
and one `PrismaRowErrorWarning` summarises any rejected rows. Pass
`raise_on_error=True` to raise `prisma_api.PrismaUpsertError` (a
`RuntimeError`) once all sections have been attempted; its `.result` holds the
summary. `check_ids` is passed to every table upsert.

Server notices are collected rather than warned per table: each section's
summary carries its `unknown_fields` / `new_structures`,
`totals["new_structures"]` is the sorted union of names, and one combined
`PrismaUnknownFieldsWarning` / `PrismaNewStructureWarning` is emitted per kind.
Likewise `totals["md5_without_cif"]` lists each `(structure, md5)` pair with
results but no stored CIF once (one `PrismaMd5WithoutCifWarning`); since the
`cifs` section is sent first, a pair listed there had no file in the payload.
Like the other notices it does not count as a failure: callers that must not
publish results without their input CIF should check it.

```python
result = api.v2.upsert_autoprism_collection(payload, raise_on_error=True)
result['totals']
# {'created': ..., 'updated': ..., 'rejected': 0, 'failed_sections': 0, 'new_structures': [],
#  'md5_without_cif': []}
```

---

### TEA / LCA Data

#### `api.v2.get_output_kpis(scenario_id=None, mof=None, good_structure=None, limit=500, offset=0)`

```python
api.v2.get_output_kpis()
api.v2.get_output_kpis(scenario_id=830)
api.v2.get_output_kpis(mof='ABEXEM', good_structure=True)
```
```
    id  scenario_id mof_name  purity  recovery  CAPEX_M_USD  LCOC_USD_per_tCO2
0  100          830   ABEXEM    0.96      0.88        42.10              58.30
1  101          830   FOOFOO    0.91      0.79        38.50              64.10
```

---

#### `api.v2.get_output_kpi(kpi_id)`

```python
api.v2.get_output_kpi(100)
```
```python
{
    'id': 100,
    'scenario_id': 830,
    'mof_name': 'ABEXEM',
    'purity': 0.96,
    'recovery': 0.88,
    'CAPEX_M_USD': 42.10,
    'LCOC_USD_per_tCO2': 58.30,
    'good_structure': True,
}
```

---

#### `api.v2.upsert_output_kpis(df)`

Bulk-creates or updates output KPI records. Lookup key: `(scenario, MOF)` integer PKs.

```python
import pandas as pd

df = pd.DataFrame([
    {'scenario': 830, 'MOF': 1, 'purity': 0.96, 'recovery': 0.88},
    {'scenario': 830, 'MOF': 2, 'purity': 0.91, 'recovery': 0.79},
])
api.v2.upsert_output_kpis(df)
# {'created': 2, 'updated': 0}
```

On partial failure (HTTP 207):
```python
# {'created': 1, 'updated': 0, 'errors': [{'item': {...}, 'errors': {'scenario': ['Invalid pk']}}]}
```

---

#### `api.v2.get_region_costs(region=None, name=None, year=None, limit=500, offset=0)`

```python
api.v2.get_region_costs()
api.v2.get_region_costs(region='GB', year=2030)
api.v2.get_region_costs(name='electricity')
```
```
   id                   Name region  Units   Value  Year
0  55  GB_electricity_2030      GB  £/kWh    0.18  2030
1  56      GB_gas_2030          GB  £/GJ    4.50  2030
```

---

#### `api.v2.get_region_cost(rc_id)`

```python
api.v2.get_region_cost(55)
# {'id': 55, 'Name': 'GB_electricity_2030', 'region': 'GB', 'Units': '£/kWh', 'Value': 0.18, 'Year': 2030}
```

---

#### `api.v2.upsert_region_costs(df)`

Bulk-creates or updates region cost records. Lookup key: `Name` (unique).

```python
df = pd.DataFrame([
    {'Name': 'GB_electricity_2030', 'region': 'GB', 'Units': '£/kWh', 'Value': 0.20, 'Year': 2030},
])
api.v2.upsert_region_costs(df)
# {'created': 0, 'updated': 1}
```

---

#### `api.v2.get_ambient_parameters(name=None, limit=500, offset=0)`

```python
api.v2.get_ambient_parameters()
```
```
   id          Name Units
0   1  ambient_T_K      K
1   2  ambient_P_Pa    Pa
2   3  ambient_RH      %
```

---

#### `api.v2.get_ambient_parameter(ap_id)`

```python
api.v2.get_ambient_parameter(1)
# {'id': 1, 'Name': 'ambient_T_K', 'Units': 'K'}
```

---

#### `api.v2.upsert_ambient_parameters(df)`

Bulk-creates or updates ambient parameter records. Lookup key: `Name` (unique).

```python
df = pd.DataFrame([
    {'Name': 'ambient_T_K', 'Units': 'K', 'Value': 288.15},
])
api.v2.upsert_ambient_parameters(df)
# {'created': 0, 'updated': 1}
```

---

### Cases & Scenarios

#### `api.v2.get_cases(source=None, sink=None, region=None, study=None, limit=500, offset=0)`

```python
api.v2.get_cases()
api.v2.get_cases(source='Coal Plant', region='GB')
```
```
     id                  name       source        sink region transport_scenario utilities
0  3372  UK Coal CCS 2030    Coal Plant   North Sea     GB     Pipeline 200km     Steam
1  3373  UK NGCC CCS 2030    Natural Gas  North Sea     GB     Pipeline 200km     Steam
```

---

#### `api.v2.get_case(case_id)`

```python
api.v2.get_case(3372)
```
```python
{
    'id': 3372,
    'name': 'UK Coal CCS 2030',
    'source': 'Coal Plant',
    'sink': 'North Sea',
    'region': 'GB',
    'transport_scenario': 'Pipeline 200km',
    'utilities': 'Steam',
}
```

---

#### `api.v2.list_case_studies(name=None, limit=500, offset=0)`

```python
api.v2.list_case_studies()
api.v2.list_case_studies(name='UK Coal')
```

---

#### `api.v2.get_scenarios(case_id=None, name=None, type=None, limit=500, offset=0)`

```python
api.v2.get_scenarios()
api.v2.get_scenarios(case_id=3372)
api.v2.get_scenarios(case_id=3372, type='TEA')
```
```
    id             name          print_name  type  case_study_id
0  830  baseline_2030   Baseline 2030         TEA           3372
1  831  highcost_2030   High Cost 2030        TEA           3372
2  832  baseline_2030   Baseline 2030         LCA           3372
```

---

#### `api.v2.get_scenario(scenario_id)`

```python
api.v2.get_scenario(830)
```
```python
{
    'id': 830,
    'name': 'baseline_2030',
    'print_name': 'Baseline 2030',
    'type': 'TEA',
    'case_study_id': 3372,
}
```

---

#### `api.v2.get_screening_analysis_bundle(analysis_id)`

```python
api.v2.get_screening_analysis_bundle(1)
```

---

#### `api.v2.get_screening_summaries(scenario_id=None, limit=500, offset=0)` / `api.v2.get_screening_summary(summary_id)`

```python
api.v2.get_screening_summaries(scenario_id=830)
api.v2.get_screening_summary(1)
```

---

### Case-Study Library (PrISMa_Platform sync)

PrISMa_Platform syncs its case-study library (case studies, sources, sinks,
regions, utilities, subsystems, transport, process configurations, equipment
and the TEA tables) through these methods. This replaces uploading a `data/`
ZIP to ingest pipeline 11. PrISMa_Platform composes the
`prisma_v2.case_study_library.bundle.v1` document; the client only sends it,
splits it into requests and reports errors. prisma_cloud validates and writes
it. The document format is specified in prisma_cloud's
`docs/case_study_bundle_brief.md`.

```python
last = api.v2.latest_case_study_library_sync()          # None before the first sync
base = (last or {}).get("git_commit") or None           # "" or None -> full run
document = compose_case_study_library(repo=".", since=base)   # PrISMa_Platform side
result = api.v2.upsert_case_study_library(document, dry_run=True)   # optional check
result = api.v2.upsert_case_study_library(document)
for cs in result["case_studies"]:
    if cs["missing_links"]:
        print(cs["name"], "unresolved:", cs["missing_links"])
```

---

#### `api.v2.upsert_case_study_library(document, dry_run=False, max_request_bytes=2_400_000, raise_on_error=False, timeout=600)`

`PUT /api/v2/case-study-library/bundle/upsert/`. Checks the envelope:
`_schema` is filled in if missing and must be the bundle schema, and
`package.git_commit` must be non-empty. Everything else goes through
unchanged. Nodes, key order and numbers are sent as given; NaN/inf become
`null`.

**Splitting.** A document that serialises to at most `max_request_bytes` goes
in one request. A larger one is split by section, in dependency order:
`references`, `economic_data`, `sources`, `sinks`, `regions`, `utilities`,
`subsystems`, `transport_scenarios`, `transports`, `process_conditions`,
`contactor_configurations`, `process_configurations`, `equipment`,
`cost_indices`, `constants`, `mea`, `mea_kpis`, `case_studies`, then
`deleted_source_files`. Small sections share a request.

- With `"complete": true`, each section in a request is treated as the whole
  table, so a section is never split. One that won't fit raises `ValueError`;
  send shared objects as references rather than nested copies.
- With `"complete": false`, a large section is split between nodes.
- Every request but the last has `package.git_commit` set to
  `package.base_commit`, or `""` on a full run. The server's sync history
  therefore reaches HEAD only once the last request is applied. If a sync
  stops partway, `latest_case_study_library_sync()` still points at the base
  and re-running the same sync converges.

**Failures.** Each request is its own transaction, all-or-nothing. Sending
stops at the first rejected request (HTTP 400); earlier requests stay applied
(every write is an upsert). The server's `errors` list,
`[{"at": "<path in the document>", "error": "<message>"}]`, is returned
unchanged, and a `PrismaRowErrorWarning` is emitted. With `raise_on_error=True`,
`PrismaUpsertError` is raised instead, with the merged result on `.result`. An
HTML 400 (body over the server's 2.5 MB limit) is reported as "request too
large". Don't retry a 400 unchanged.

A dry run split across requests warns that a request can't see rows only an
earlier one defines, so "unknown reference" errors may be spurious.

```python
# merged result
{'dry_run': False, 'requests': 1, 'requests_planned': 1,
 'counts': {'Reference': {'created': 32, 'updated': 0, 'unchanged': 0}, ...},
 'case_studies': [{'name': 'DAC_carbfix_NO_heatpump_80', 'id': 1,
                   'source_file': 11, 'missing_links': []}],
 'renamed': [], 'deleted_source_files': [], 'stale_records': [], 'absent_records': [],
 'm2m_links_changed': 2, 'property_sets_replaced': 12,
 'owned_row_sets_replaced': 2, 'commit_links_created': 70,
 'sync_runs': [1], 'errors': [], 'failed_request': None}
```

`counts` and the integer totals are summed across requests; the lists are
concatenated. `failed_request` is the 0-based index of the rejected request.

---

#### `api.v2.get_case_study_library_bundle(sections=None, timeout=300)`

`GET /api/v2/case-study-library/bundle/`: the whole library, or the named
sections (`['sources', 'sinks']` or `'sources,sinks'`). Case studies reference
shared objects instead of repeating them. Any export can be sent back
unchanged; every row then reports `unchanged`.

```python
lib = api.v2.get_case_study_library_bundle()
api.v2.upsert_case_study_library(lib, dry_run=True)["counts"]   # all 'unchanged'
```

---

#### `api.v2.get_case_study_bundle(case_id, timeout=120)`

`GET /api/v2/cases/{case_id}/bundle/`: one case study, fully nested, as a
library document. `requests.HTTPError` (404) for an unknown id.

---

#### `api.v2.latest_case_study_library_sync()`

`GET /api/v2/case-study-library/sync-runs/latest/`: the last applied sync
(`id`, `status`, `package_name`, `git_repo`, `git_commit`, `base_commit`,
`complete`, `started_at`, `finished_at`, `created_by`, `summary`, `error`), or
`None` before the first. Its `git_commit` is where the next incremental sync
starts. An empty `git_commit` means the last split full run stopped partway;
do a full run.

---

#### `api.v2.list_case_study_library_sync_runs(status=None, limit=50, git_commit=None, offset=0)`

`GET /api/v2/case-study-library/sync-runs/`: sync history as `list[dict]`.
`status` is `'success'`, `'partial'` or `'failed'`; `git_commit` matches a
prefix.

---

#### `api.v2.list_stale_case_study_library_records()`

`GET /api/v2/case-study-library/stale/`: records whose upstream source files
have all been deleted, as
`[{'model': 'Sink', 'id': 4, 'label': '...', 'paths': ['case_studies/sinks/old.yaml']}]`.
They are kept for review, never deleted.

---

### Bundled / Aggregate Queries

These helper methods make several internal calls to assemble a single
structured payload, and print a one-line summary of what was fetched.

#### `api.v2.get_material_property_bundle(mof=None, sim_or_exp=None, good_structure=None, limit=500, offset=0, query=None, name=None)`

Fetches all science data for one MOF in a single call: isotherms, simulated
Zeo++, experimental Zeo++, and water KPIs, with consistent filters applied
across all four sub-queries. `name` is an alias for `mof`.

```python
api.v2.get_material_property_bundle('ABEXEM')
api.v2.get_material_property_bundle('ABEXEM', sim_or_exp='sim', good_structure=True)

# Endpoint-specific overrides via `query`
api.v2.get_material_property_bundle(
    'ABEXEM',
    query={'common': {'limit': 100}, 'isotherms': {'molecule': 'CO2'}},
)
```
```python
{
    'isotherms': ...,            # DataFrame/list
    'zeopp_simulated': ...,
    'zeopp_experimental': ...,
    'water_kpis': ...,           # 'MOF'/'Molecule' PK columns stripped
}
```

Raises `ValueError` if `mof` matches more than one material (use a more
specific name).

---

#### `api.v2.get_material_bundle(mof, sim_or_exp=None, good_structure=None, limit=500, offset=0, query=None, include_cif=False, include_cif_text=False, cif_timeout=60)`

Fetches material detail, PSDI detail, and the full science property bundle
for one MOF in a single call.

```python
api.v2.get_material_bundle('ABEXEM')
api.v2.get_material_bundle('ABEXEM', include_cif=True, include_cif_text=True)
```
```python
{
    'material': {...},           # get_material(..., bundle=None)
    'material_psdi': {...},      # get_material_psdi(...)
    'property_bundle': {...},    # get_material_property_bundle(...)
    'cif': {'url': ..., 'filename': ..., 'text': {...}} | None,
}
```

Raises `ValueError` if `mof` resolves to zero or multiple materials.

---

#### `api.v2.get_cases_bundle(name=None, source=None, sink=None, region=None, limit_cases=100, limit_props=2000)`

Aggregates all related data for one or more `CaseStudy` records, walking the
full relationship graph (source/sink/region/utilities/subsystems, each with
their linked `Property` records, plus scenarios → process conditions →
process configurations). Returns `list[dict]`, one entry per matched case,
and prints a one-line summary per case.

```python
api.v2.get_cases_bundle(source='Coal Plant', region='GB')
```
```python
[
    {
        'case': {...},
        'source': {'record': {...}, 'properties': [...]},
        'sink': {'record': {...}, 'properties': [...]},
        'region': {'record': {...}, 'properties': [...]},
        'utilities': [{'record': {...}, 'properties': [...]}, ...],
        'subsystems': [{'record': {...}, 'properties': [...]}, ...],
        'scenarios': [
            {
                'record': {...},
                'process_conditions': {
                    'record': {...},
                    'properties': [...],
                    'configurations': [{'record': {...}, 'properties': [...]}, ...],
                } | None,
            },
            ...
        ],
    },
    ...
]
```

---

### Case-Pack Builders (`ImportedCasePack` spec)

These helpers reshape live DB records into the nested `CaseSpec` /
`ScenarioSpec` / `ImportedCasePack` schema used for import/export tooling.
Fields that only exist in the originating YAML pack (e.g. `document`,
`root_case_path`, `available_documents`) are not stored server-side and are
returned as `None` / `[]`.

#### `api.v2.build_case_spec(case_id)`

```python
api.v2.build_case_spec(3372)
```
```python
{
    'case_name': 'UK Coal CCS 2030',
    'source_name': 'Coal Plant',
    'sink_name': 'North Sea',
    'region': 'GB',
    'root_case_path': None,
    'source': {'component_type': 'source', 'name': 'Coal Plant', 'document': None, ...},
    'sink': {...},
    'transport': {...} | None,
    'utilities': [{...}, ...],
    'tea_general': None,
    'import_issues': [],
}
```

---

#### `api.v2.build_scenario_spec(scenario_id)`

```python
api.v2.build_scenario_spec(830)
```
```python
{
    'scenario_name': 'baseline_2030',
    'case_name': 'UK Coal CCS 2030',
    'source_name': None,
    'sink_name': None,
    'region': None,
    'process': None,
    'adsorption_scenario': None,
    'process_preview': None,
    'utilities': [],
    'tea_general': None,
    'import_issues': [],
}
```

---

#### `api.v2.build_case_pack(case_id, scenario_id=None)`

Assembles an `ImportedCasePack`-shaped dict for a single case. When
`scenario_id` is omitted, the first scenario found for the case is used (if
any); pass `scenario_id=-1` to force `scenario_spec: None`.

```python
api.v2.build_case_pack(3372)                 # auto-resolves first scenario
api.v2.build_case_pack(3372, scenario_id=830)
api.v2.build_case_pack(3372, scenario_id=-1)  # scenario_spec always None
```
```python
{
    'pack_root': None,
    'case_spec': {...},
    'scenario_spec': {...} | None,
    'available_documents': [],
    'import_issues': [],
}
```

---

#### `api.v2.list_case_packs(source=None, sink=None, region=None, study=None, include_scenarios=False, limit=100, offset=0)`

Returns `list[dict]` of `ImportedCasePack`-shaped records for every matching
case. `scenario_spec` is `None` for every record unless
`include_scenarios=True` (adds one extra request per case — use with small
result sets).

```python
api.v2.list_case_packs(region='GB')
api.v2.list_case_packs(region='GB', include_scenarios=True, limit=20)
```

---

## Pagination

All list endpoints accept `limit` and `offset` parameters for pagination:

```python
# First page
df1 = api.v2.get_output_kpis(scenario_id=830, limit=100, offset=0)

# Second page
df2 = api.v2.get_output_kpis(scenario_id=830, limit=100, offset=100)
```

---

## API Endpoint

All v2 methods route to:

| | URL |
|---|---|
| **Production** | `https://prisma-platform.org/api/v2/` |
| **Dev mode** | `http://localhost:{dev_host_port}/api/v2/` |

---

## Dev Mode

```python
# Choose the target at init time
api = prisma_api.init()                # PRODUCTION (default)
api = prisma_api.init(local_dev=True)  # local dev server

# Dev host port and key come from config.yaml (`dev_host_port`, `dev_api_key`)
# or, when there is no config file, from env vars:
# PRISMA_API_DEV_API_KEY=... PRISMA_API_DEV_HOST_PORT=8000 python script.py
```

`init()` prints the base URL it connected to. Only `local_dev=` selects the
target: there is no env var for it, and the deprecated `update_dev_mode()`
only writes a `dev` flag to `config.yaml`, which `init()` does not read.

In dev mode all requests (v1 and v2) are routed to `http://localhost:{dev_host_port}/`.
