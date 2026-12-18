# PrISMa API

[![CI](https://github.com/RCCS-CaptureTeam/prisma_api/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/RCCS-CaptureTeam/prisma_api/actions/workflows/ci.yml)

Python client for the PrISMa platform APIs.

This package provides:

- legacy v1 wrappers on the main `api` object
- a larger v2 REST client on `api.v2`
- local config-based API-key management

PrISMa is a platform for numerical synthesis and assessment of metal-organic frameworks and related carbon-capture workflows.

## Installation

### From PyPI

```bash
pip install prisma_api
```

### Requirements

- Python 3.10+
- Runtime dependencies are installed automatically from `pyproject.toml`

## Authentication and configuration

The client uses an API key stored in a local config file.

### First-time setup

```python
import prisma_api

api = prisma_api.init()
```

On first use, the package creates a config file and prompts for an API key.
Without a terminal (e.g. CI) it raises `RuntimeError` naming the environment
variables to set instead (see below).

`init()` prints whether it connected to production or a local dev server.
Production is the default; use `prisma_api.init(local_dev=True)` for a local
dev server on `localhost:<dev_host_port>`.

### Upgrades

```python
pip install --upgrade prisma_api
```

### Find the config path

```python
from prisma_api.config import locate_config

print(locate_config())
```

Typical locations:

- macOS/Linux: `~/.config/prisma_api/config.yaml`
- Windows: `%APPDATA%/prisma-api/prisma_api/config.yaml`

### Create or update the config programmatically

```python
from prisma_api.config import create_config_file

create_config_file(api_key="YOUR_API_KEY_HERE")
```

### Environment-variable mode

When no config file exists, `init()` reads these environment variables
instead (nothing is written to disk):

```bash
export PRISMA_API_KEY="YOUR_API_KEY_HERE"
export PRISMA_API_DEV_API_KEY="YOUR_DEV_KEY"     # optional; defaults to PRISMA_API_KEY
export PRISMA_API_DEV_HOST_PORT="8000"           # optional; used with local_dev=True
```

To ignore any config file and use only the environment variables:

```python
import prisma_api

api = prisma_api.init(use_config_file=False)
```

The target server is chosen only by `init(local_dev=...)`; there is no
environment variable for it.

## Quick start

```python
import prisma_api

api = prisma_api.init()

# v2 list endpoints return JSON by default in the main client
materials = api.v2.list_materials(name="ABEX")
print(materials[:2])

# switch list endpoints to pandas DataFrames if preferred
api.set_return_format("dataframe")
materials_df = api.v2.list_materials(name="ABEX")
print(materials_df.head())
```

### Flowsheets

```python
import prisma_api

api = prisma_api.init()

flowsheet = api.v2.get_flowsheet(name="dac_min")
```


## Bring your own dataset

Send a folder of your own results (CSV, JSON or YAML, organised any way) to the platform as one zip. Your files stay as they are; you add one file, `prisma_manifest.yaml`, that says what each file is and where its data goes.

1. **Install and connect.** You need your API key from your platform profile page.
   ```bash
   pip install prisma_api
   python -c "import prisma_api; prisma_api.init()"
   ```
2. **Find the dataset on the platform.** Data always goes to a dataset that already exists there. If yours doesn't, create it first on the web portal (from its project's page). On the dataset's page, **Add un-managed dataset** gives you the command for step 4, with the dataset's slug and a tag for its records.
3. **Leave files out** (optional). The listing skips whatever your `.gitignore` files match, and always leaves out `.git` and cache folders and anything named `*.claude`, `*.venv` or `*.DS_Store` (such as the `.claude` folder the skill is installed in), even if `.gitignore` doesn't list them. No other ignore file counts.
4. **Send the folder tree.** This sends only the folder structure: each file's path and size. No file contents, zip or manifest are sent. In your folder, paste the command from step 2:
   ```bash
   cd my_dataset_folder
   prisma-dataset tree . --prod --dataset my-dataset --tag "My dataset"
   ```
5. **Tick the files.** On the dataset's page, open **View folder tree** and tick the files to send. Every file starts unticked; ticks save automatically.
6. **Build the manifest and send, with Claude Code.** Copy the command shown above the folder tree, which has the dataset's slug and tag. In your folder:
   ```bash
   prisma-dataset install-skill .      # once
   claude                              # then paste the command, e.g.:
   /prisma-dataset my-dataset --tag "My dataset" --prod
   ```
   Claude writes (or updates) `prisma_manifest.yaml` for the ticked files: what each file holds and where its data goes. It checks the manifest with the platform's dry run (nothing is written) until it is clean, summarises what would be written, and sends the data once you say yes. Agree your first write with the platform team.

   To write the manifest yourself, read `prisma-dataset guide` and `prisma-dataset targets --prod`; `prisma-dataset ticked . --prod --dataset my-dataset` lists the ticked files it must cover. Then `prisma-dataset send . --prod` checks and packs the ticked files, shows the dry run and asks before writing.

When your results change, resend the tree if files were added or removed (`prisma-dataset tree . --prod`), tick any new files, and run the Claude Code command (or `send`) again. The platform updates the dataset to match and keeps a version history:

- **Same files, new data:** the tree is refreshed with your ticks kept. If the upload changes any records, the dataset goes up a minor version (1.0 → 1.1). If it changes nothing, the version stays as it is.
- **Files added or removed:** if the dataset already has data, the platform makes a new major version: a copy of the dataset called `<slug>-v2`, at version 2.0 and tagged `"<tag> v2"`. Its authors, project links and Zenodo record are copied, and your ticks are carried over. The command prints the new tree's id; `send` uploads to it. Your manifest can keep the original slug.

Each version records what its upload changed against the one before it: files added, removed or modified, and records created, updated or deleted per table and per run. A dry run reports the version it would make. To list a dataset's versions:
```bash
prisma-dataset versions my-dataset --prod
```
Older versions' values are not kept, only this record of the changes.

`send` does these steps in one go; you can also run them one at a time:
```bash
prisma-dataset validate . --prod                         # local check of the ticked files
prisma-dataset pack . --prod --out ../my_dataset.zip     # write the zip next to the folder, not inside it
prisma-dataset upload ../my_dataset.zip --prod           # dry run
prisma-dataset upload ../my_dataset.zip --prod --apply   # write
```
`pack` and `upload` take `--tag "Name"` (repeatable) to tag the records with more names than `dataset.tag`.
With a folder tree, `pack` packs every ticked file: ticked files no source reads go as raw files, which the platform
keeps (and can publish on Zenodo) but does not ingest; `sources: []` sends the ticked files as raw files only. Keeping
raw files needs prisma_cloud >= 0.6.30.

The same steps are available in Python: `prisma_api.dataset_package.send_tree`, `ticked_files`, `send`, `fetch_selection`, `validate`, `pack`, `upload` and `load_targets`.

## Return formats

All v2 list endpoints support two formats:

- `json`: returns `list[dict]`
- `dataframe`: returns `pandas.DataFrame`

Detail endpoints always return `dict`.

```python
api.set_return_format("json")
records = api.v2.get_molecules()

api.set_return_format("dataframe")
df = api.v2.get_molecules()
```

## Main objects

- `prisma_api.init()`
    Returns the main client object.
- `api`
    Legacy v1 wrappers plus configuration helpers.
- `api.v2`
    `PrismaAPIv2` instance with the v2 REST surface.

## v1 wrappers

The main client exposes these v1 methods:

- `get_mofs(payload={})`
- `get_carbon_isotherms(payload={})`
- `get_carbon_data_nested(payload={}, safe_names=False)`
- `get_materials_data(payload={}, separate_experimental=True)`
- `update_adsorption_singlepoint(df)`
- `update_heat_capacity_all_tidy(df)`
- `update_isotherm_h2(df)` — deprecated; still works (the server stores its rows in `adsorption_isotherm`)
- `update_mofchecker(df)`
- `update_zeopp_metrics(df)`

Configuration helpers on the main client:

- `set_return_format(fmt)`
- `update_dev_mode(dev)` — deprecated and no longer changes the target; use `prisma_api.init(local_dev=True|False)`

Module-level helpers exported from the package:

- `prisma_api.init`
- `prisma_api.__version__`
- `prisma_api.PrismaAPIv2`
- `prisma_api.update_dev_mode` — deprecated, as above
- `prisma_api.update_dev_host_port`
- `prisma_api.locate_config`
- `prisma_api.PrismaUpsertError`, `prisma_api.PrismaRowErrorWarning`, `prisma_api.PrismaUnknownFieldsWarning`, `prisma_api.PrismaNewStructureWarning`, `prisma_api.PrismaMd5WithoutCifWarning`
- `prisma_api.provenance_files(paths, root=None)` — the `meta_provenance.files` list (`path`, `sha256`, `bytes`) of the files one job read and wrote; the server keeps it from prisma_cloud >= 0.6.24

## v2 wrapper list

All methods below are available on `api.v2`.

### Health and flowsheets

- `health()`
- `get_flowsheet(name="dac_min")`
- `get_flowsheet_bundle(name="dac_min")`
- `upsert_flowsheets(flowsheets, screening_analysis_name=None, on_exists="append", appendix="_v4")`

### Materials and bundles

- `list_materials(name=None, limit=10000, structural_order=None)` — `structural_order` takes one value or a list, e.g. `'amorphous_polymer'` (materials with no unit cell, so no CIF); needs prisma_cloud >= 0.6.23
- `get_material(material_id=None, *, name=None, bundle=['isotherms','zeopp','water_kpis','cif'], sim_or_exp=None, good_structure=None, limit=500, offset=0, include_cif_text=False, cif_timeout=60)` (`bundle=None` returns root-only material detail; `name` may be a list)
- `list_cifs(tag=None)`
- `get_cifs(mof, structured=True, pandas=True, save_dir=None)` — one name or a list; `save_dir` writes the `.cif` files
- `get_materials_psdi(name=None, limit=500, offset=0, structural_order=None)` — `structural_order` needs prisma_cloud >= 0.6.23
- `get_material_psdi(material_id)`
- `get_material_property_bundle(mof, sim_or_exp=None, good_structure=None, limit=500, offset=0, query=None)`
- `get_material_bundle(mof, sim_or_exp=None, good_structure=None, limit=500, offset=0, query=None, include_cif=False, include_cif_text=False, cif_timeout=60)`
- `get_material_bundles(names=None, ids=None, sections=None, exclude=None, include_cif_content=False, match='exact', output='json', save_path=None, use_post=False, timeout=300)` — server-side bundle endpoints; accepts one name or a list of names. Includes a read-only `properties` section (see `get_material_properties`)
- `upsert_material_bundles(bundles, cif_files=None, create_materials=True, strip_ids=False, inline_cifs=False, derive_cif_metadata=True, tag_names=None, method=None, timeout=300)` — write counterpart of `get_material_bundles`; takes the same document the read endpoint returns, with optional CIF upload
- `get_material_properties(material=None, material_id=None, category=None, category_prefix=None, name=None, domain=None, match='exact', limit=2000, offset=0)` — per-material properties and model parameters (fitted isotherm models, pellet properties, prices, LCA links), keyed by material, category and name; `value` may be any JSON. Needs prisma_cloud >= 0.6.23
- `upsert_material_properties(payload, prune=False, raise_on_error=False)` — `prune=True` deletes a material's rows in each sent category that the payload doesn't list; row errors warn (`PrismaRowErrorWarning`) or, with `raise_on_error`, raise `PrismaUpsertError`
- `preflight_material_check(name)`

### Material definitions (the Material table)

The platform's Material table, next to the MOF table: one material per name (linked to the MOF of the
same name while both exist), its immutable records (the data cases used, kept as the exact JSON text sent,
fields mapped onto the PrISMa ontology), and the case blocks that use it. `prisma-case push|publish|fork`
fills it (see below). Needs prisma_cloud >= 0.6.33 (`/api/v2/material-definitions/`); older servers answer 404.

- `list_material_definitions(q=None, material_class=None, phase=None, mof=None, limit=500, offset=0)` — needs prisma_cloud >= 0.6.33
- `get_material_definition(name)` — the material, its records and uses; needs prisma_cloud >= 0.6.33
- `get_material_definition_record(name, number)` — `data` parsed from the exact `data_text`; `fields` with ontology terms; needs prisma_cloud >= 0.6.33
- `send_material_definitions(materials, client=None, dry_run=False)` — without a study build; team only; needs prisma_cloud >= 0.6.33

### Case equipment (equipment items)

The physical equipment of cases' flowsheets, described with the DEXPI 2.0.1 equipment classification
(Plant/ProcessEquipment: `Compressor`, `CentrifugalCompressor`, `HeatExchanger`, `PressureVessel`, `Fan`, …) and the
PrISMa ontology's unit operation types. One item per case and node, its configs kept as immutable records whose
fields map onto PrISMa ontology terms and DEXPI attributes. `prisma-case push|publish|fork` fills it (see below).
Separate from the TEA equipment library (`get_equipment`, `get_equipment_item`), which is unchanged. Needs
prisma_cloud >= 0.7.1 (`/api/v2/equipment-items/`); older servers answer 404.

- `list_equipment_classes()` — the DEXPI classes with their parents and design attributes
- `list_case_equipment(case_id=None, tag=None, equipment_class=None, group=None, q=None, limit=500, offset=0)` — `equipment_class` matches subclasses too
- `get_case_equipment(item_id)` — the item, its records and the study builds that use it
- `get_case_equipment_record(item_id, number)` — `data` parsed from the exact `data_text`; `fields` with ontology terms and DEXPI attributes

### Case bundles and pack builders

- `list_case_studies(name=None, limit=500, offset=0)`
- `get_cases_bundle(name=None, source=None, sink=None, region=None, limit_cases=100, limit_props=2000)`
- `build_case_spec(case_id)`
- `build_scenario_spec(scenario_id)`
- `build_case_pack(case_id, scenario_id=None)`
- `list_case_packs(source=None, sink=None, region=None, study=None, include_scenarios=False, limit=100, offset=0)`

### Case-study library (PrISMa_Platform sync)

- `upsert_case_study_library(document, dry_run=False, max_request_bytes=2_400_000, raise_on_error=False, timeout=600)` — sends a `prisma_v2.case_study_library.bundle.v1` document, split into requests if needed; replaces the pipeline 11 ZIP upload
- `get_case_study_library_bundle(sections=None, timeout=300)`
- `get_case_study_bundle(case_id, timeout=120)`
- `latest_case_study_library_sync()` — `None` before the first sync
- `list_case_study_library_sync_runs(status=None, limit=50, git_commit=None, offset=0)`
- `list_stale_case_study_library_records()`

### Case study builder (`prisma-case`, team only)

Publish a local case (a process-graph v6 JSON such as PrISMa-Platform-v2's `cases/<name>/<name>.json`, plus
optional `<name>.study.yaml` settings) to the platform's case study builder and keep the two in step.
Your key must belong to an active staff user in the platform's case-study-builder team.
Needs prisma_cloud >= 0.6.26.

```bash
prisma-case status cases/dac_min/dac_min.json --dev     # unlinked / in_sync / local_ahead / online_ahead / diverged
prisma-case publish cases/dac_min/dac_min.json --dev --dry-run
prisma-case publish cases/dac_min/dac_min.json --prod   # asks first; offers fork/pull when needed
prisma-case pull cases/dac_min/dac_min.json --dev
prisma-case install-skill .                             # Claude Code skill /prisma-case
```

Push, publish and fork also send the case's materials (`case_sync.materials_of`): one document per
`config.material` block, the block itself when it holds the data, and for a block that only names a store
(`{"material_id": ..., "source": "local"}`) the record a `material_reader` reads (PrISMa-Platform-v2 passes
one); the server stores them in its Material table and `prisma-case` prints one line per material. This needs
prisma_cloud >= 0.6.33; older servers accept the push but store no materials.

They also send the case's process nodes (`case_sync.equipment_of`): one document per `prisma_v2.process.models.*`
node, with its config as written and, when an `equipment_resolver` resolves its `$node_config` references
(PrISMa-Platform-v2 passes one), the resolved config. The server stores them as equipment items and `prisma-case`
prints one `equipment ...` line per node with its DEXPI class and record. This needs prisma_cloud >= 0.7.1; older
servers accept the push but store no equipment.

Each push records where the case came from on the build (its Provenance page): the calling tool and, from the
case's git checkout, the repository name, commit and release tag (`git describe --tags`). Servers before
prisma_cloud 0.6.27 drop the release tag and the tool version.

#### Round trip and automatic sync

`prisma-case roundtrip <case>` sends the case when it changed (push, or fork from a published build) and writes
the platform's two forms of it next to the case: `<name>.verbose.json` and `<name>.library.json` (below).
`case_sync.auto_sync(case)` does the same as a matter of course: PrISMa-Platform-v2 calls it on every
`load_case`. It never raises; anything that stops it is one `AutoSyncWarning`. Set `PRISMA_CASE_AUTOSYNC=off`
to turn it off, or `dev`/`prod` to pick the server (default: the one your config names). Needs prisma_cloud
>= 0.7.1; on older servers `auto_sync` only warns. Guide:
[Case round trip](docs/guide/case-round-trip.md).

#### Library form

`prisma-case library <case>` writes `<name>.library.json` next to the case. It is the build's flowsheet with
each material block and node config that the server holds as a record replaced by the record's library name, in
the node's `library` key:

```json
{"node_id": "feed_fan", "model_path": "…", "library": "fan_0002"}
{"node_id": "sorbent", "model_path": "…", "library": "LAGNAK_clean_0001",
 "config": {"material": {"source": "local"}}}
```

A library name is the record's fixed serial name on the server: the process model's kind for equipment
(`adsorber_0001`, counted across all cases), the material name for a material (`Zeolite_13X_0002` is its second
record). Each record also has a nice name you can change on the platform's library names page (`/library-names/`,
or `api.v2.rename_library_name`); files keep the serial name, and a nice name is read too. The node's `config`
holds only what the case adds to the record: values over an equipment record's config, or under
`config.material` over a material record's block (a store material's pointer keys stay there too). Blocks with
no exact record stay written out. `pull` keeps a library file in the library form.

`<name>.library.lock.json`, written with the library form, pins each name to the content it named (server, kind,
nice name, content hash and, for a derived record, its history). A name that names other content on the server
(another server, where it is other data) is refused.

A library file can be sent like the case: `push`, `publish` and `fork`. The client expands each link from the
server (`resolve_library_refs`), so the build is stored verbose. It compares each value the node's `config` adds
to its record with the record:

- **(a) Redundant:** the record holds the same value. It is reported, dropped, and removed from the file.
- **(b) Changed and (c) added:** you are asked once. The answer is saved in `<name>.library-answers.json`
  for later runs. Without a terminal, pass `--overrides accept|reject`; otherwise the command stops with
  exit 2. **Yes:** the server stores a new record, with the next serial name, derived from the linked one, with
  provenance (`derived_from`, `changes`, `decision`, `story`). The library file comes back linked to it; its
  `history` line is in the lock file. **No:** the record's values are sent, and the file is rewritten without
  yours.

A store material (`"source": "local"`, …) cannot take changed values; write its block out in full. The link
file records both forms (`source_hash` of the verbose form sent, `library_hash`). Details:
`prisma_api/library.py`. This needs prisma_cloud >= 0.7.1 (`/api/v2/library-names/`); older servers answer 404. Links of
earlier layouts (`{"$material": …, "record", "hash"}` in the config or in `library`) are still read.

The link lives in `<name>.cloud.json` next to the case (no secrets). Methods on `api.v2`:
`study_build_catalogue`, `list_study_builds`, `get_study_build`, `create_study_build`,
`update_study_build`, `publish_study_build`, `fork_study_build`, `get_study_build_graph`,
`study_build_timeline`, `set_study_build_status` (all need prisma_cloud >= 0.6.26; older servers answer 404), and
`revise_study_build`, `get_study_build_library`, `resolve_library_refs`, `list_library_names`, `get_library_name`,
`rename_library_name` (need prisma_cloud >= 0.7.1); a 409 raises `PrismaConflictError`. `create/update/fork_study_build` take `materials=[...]` (stored by prisma_cloud >= 0.6.33, ignored by older servers) and `equipment=[...]` (stored by prisma_cloud >= 0.7.1). Details:
`prisma_api/case_sync.py`.

### Curated ontology (`prisma-ontology`, team only to send)

Send a curated ontology folder (today PrISMa-Platform-v2's `src/ontology`: `tree/` and `simpletree/` YAML)
to the platform, where it is shown as an expandable tree at `/ontologies/<slug>/`. A send whose content
differs from the platform's current release becomes the next release; the same content makes none.
Sending needs a key of an active staff user in the platform's ontology curators group. Needs prisma_cloud >= 0.6.28.

```bash
prisma-ontology build src/ontology --out ontology.json   # no network: the document, counts and hashes
prisma-ontology status src/ontology --dev                # in_sync / local_changed / unpublished
prisma-ontology push src/ontology --dev --dry-run        # what would change
prisma-ontology push src/ontology --prod                 # asks before writing
prisma-ontology list --prod
```

```python
api.v2.push_ontology("../PrISMa-Platform-v2/src/ontology", dry_run=True, tool="prisma-v2")
```

Each release records its provenance: from the folder's git checkout the repository name and address
(credentials removed), folder, branch, commit, release tag and exact tag, commit date and author, the last
commit that changed the folder and whether it has uncommitted changes, plus links to them; the calling tool
and its version (`tool=`, `tool_version=`, e.g. `prisma-v2`); the installed prisma_api (`provenance.client`:
version, how it was installed, and for an editable install, a checkout or `pip install git+…@<tag>` the git
tag (`git describe --tags`), commit and local changes); the sender's git user name and the time sent; and sha256 hashes of every file, of the file
manifest and of the content. An optional `ontology.yaml` at the root sets the slug, name, description,
version and base IRI (default slug `prisma`). A send from a commit older than the current release's raises
`PrismaConflictError` unless `force=True`. Methods on `api.v2`: `push_ontology`, `send_ontology`,
`list_ontologies`, `get_ontology`, `list_ontology_releases`. Details: `prisma_api/ontology.py`.

### Datasets and screening outputs

- `get_dataset_targets()` — what a dataset manifest may write on the server: targets, kinds, allowed keys and fields
- `register_dataset_tree(tree, dataset, manifest=None, tags=None, package=None, timeout=600)` — sends a folder's structure (paths and sizes only) so files can be ticked on the dataset's page; `package` refreshes an existing tree, keeping its ticks. Used by `prisma-dataset tree`
- `list_dataset_trees(dataset=None, limit=50)` / `get_dataset_tree(package)` — registered trees, and one tree's files with their ticks
- `ingest_dataset(zip_path, dry_run=True, timeout=1800, tags=None, package=None, allow_unverified=False)` — sends a dataset package (files + `prisma_manifest.yaml`, built with `prisma-dataset pack`) to `POST /api/v2/datasets/ingest/`; returns the server report, including on rejection. Dry run unless `dry_run=False`. The format: `prisma-dataset guide`. From prisma_cloud 0.6.24 a zip whose manifest has no `files` checksums (hand-made, or packed by prisma_api < 0.4.9) is refused unless `allow_unverified=True`
- `list_dataset_versions(dataset, limit=50)` — a dataset's versions, newest first, each with what its upload changed
- `list_analysis_runs(dataset=None, limit=500, offset=0)` — runs loaded from dataset packages, with conditions, parameter set and row counts
- `get_analysis_run_rows(run_key, table='results', limit=500, offset=0)` — a run's free-form rows (`results`: metrics with no typed table; `inputs`: per-run inputs), each with its material or reference-system subject
- `ingest_screening_outputs(zip_path, timeout=7200, background=True, poll_every=15, progress=None)` — sends one batch of v1 case-study screening results (built with `prisma_api.screening_outputs.pack`) to `POST /api/v2/screening-outputs/ingest/` (pipeline 13); each case study / conditions / type becomes a scenario of the batch and its OutputKpi rows are replaced. Writes; no dry run. The server ingests in the background and the client polls until it is done, printing progress
- `screening_outputs_ingest_status(zip_upload)` — status of a screening-output batch sent earlier

From the command line: `prisma-outputs list <screening_results>` shows the batches, `prisma-outputs send <screening_results> --dev --batch NAME` (or `--all`) sends them after asking (`--yes` skips the question; `--prod` targets production; a failed batch is reported with the server's error and the next is still sent), and `prisma-outputs status <upload> --prod` checks a batch sent earlier.

### Catalog and reference data

- `get_coordinates(kinds=('sources', 'sinks', 'regions'))` — map coordinates of every source, sink and region (all pages), with `coords_reference` and `coords_note` provenance; older servers give no provenance and no region coordinates
- `upsert_coordinates(payload, only_missing=True, dry_run=False, raise_on_error=False)` — writes `lat`, `lon`, `coords_reference` and `coords_note` on stored rows (sources/sinks matched on `slug` or `name`, regions on `code`), never creates rows; with `only_missing` stored coordinates are never replaced. Needs prisma_cloud >= 0.6.22
- `get_molecules(name=None, limit=500, offset=0)`
- `get_molecule(molecule_id)`
- `get_elements(symbol=None, name=None, limit=500, offset=0)`
- `get_element(element_id)`
- `get_regions(code=None, name=None, limit=500, offset=0)`
- `get_region(region_id)`
- `get_sources(name=None, limit=500, offset=0)`
- `get_source(source_id)`
- `get_scopes(name=None, limit=500, offset=0)`
- `get_scope(scope_id)`
- `get_sinks(name=None, limit=500, offset=0)`
- `get_sink(sink_id)`
- `get_transport_scenarios(name=None, limit=500, offset=0)`
- `get_transport_scenario(ts_id)`
- `get_utilities(name=None, limit=500, offset=0)`
- `get_utility(utility_id)`
- `get_references(name=None, doi=None, limit=500, offset=0)`
- `get_reference(ref_id)`
- `get_transports(name=None, limit=500, offset=0)`
- `get_transport(transport_id)`
- `get_subsystems(name=None, type=None, limit=500, offset=0)`
- `get_subsystem(subsystem_id)`
- `get_properties(name=None, domain=None, category=None, object_id=None, limit=500, offset=0, content_type=None)` — object ids repeat across record types, so filter `object_id` together with `content_type` (`'mof'`, `'processconditions'`, `'sink'`, ...); `content_type` needs prisma_cloud >= 0.6.23
- `get_property(property_id)`
- `get_equipment(name=None, group=None, limit=500, offset=0)`
- `get_equipment_item(equipment_id)`
- `get_equipment_costs(equipment_id=None, limit=500, offset=0)`
- `get_equipment_cost(cost_id)`
- `get_equipment_designs(equipment_id=None, key=None, limit=500, offset=0)`
- `get_equipment_design(design_id)`
- `get_process_conditions(name=None, type=None, limit=500, offset=0)`
- `get_process_condition(condition_id)` — includes the condition's parameters as `properties` (prisma_cloud >= 0.6.23)
- `get_process_configurations(name=None, type=None, limit=500, offset=0)`
- `get_process_configuration(config_id)`
- `get_contactor_configurations(name=None, type=None, limit=500, offset=0)`
- `get_contactor_configuration(config_id)`
- `get_cost_indices(year=None, limit=500, offset=0)`
- `get_cost_index(index_id)`
- `get_constants(param=None, limit=500, offset=0)`
- `get_constant(constant_id)`
- `get_mea_baselines(name=None, limit=500, offset=0)`
- `get_mea_baseline(mea_id)`
- `get_mea_kpis(name=None, category=None, limit=500, offset=0)`
- `get_mea_kpi(kpi_id)`

### Science data

- `get_isotherm(mof=None, molecule=None, temperature_min=None, temperature_max=None, sim_or_exp=None, good_structure=None, limit=500, offset=0)`
- `get_water_kpis(mof=None, molecule=None, source=None, sim_or_exp=None, good_structure=None, limit=500, offset=0)`
- `get_carbon_zeopp(mof=None, good_structure=None, limit=500, offset=0)`
- `get_carbon_zeopp_item(item_id)`
- `get_carbon_zeopp_experimental(mof=None, limit=500, offset=0)`
- `get_carbon_zeopp_experimental_item(item_id)`

### AutoPrism tables

- `get_computation_runs(workflow_id=None, step=None, status=None, limit=500, offset=0)` / `get_computation_run(run_id)`
- `upsert_computation_runs(payload, timeout=None, raise_on_error=False)`
- `get_adsorption_singlepoint(...)` / `get_adsorption_singlepoint_item(row_id)` / `upsert_adsorption_singlepoint(payload, meta_provenance=None, repo_dir=None, timeout=None, raise_on_error=False, check_ids=True)`
- `get_heat_capacity(...)` / `get_heat_capacity_item(row_id)` / `upsert_heat_capacity(payload, meta_provenance=None, repo_dir=None, timeout=None, raise_on_error=False, check_ids=True)`
- `get_isotherm_h2(...)` / `get_isotherm_h2_item(row_id)` / `upsert_isotherm_h2(payload, meta_provenance=None, repo_dir=None, timeout=None, raise_on_error=False, check_ids=True)` — deprecated; use the `adsorption_isotherm` methods with `component='H2'`
- `get_adsorption_isotherm(structure=None, isotherm_id=None, component=None, temperature_K=None, pressure_bar=None, limit=500, offset=0, md5=None, match=None)` / `get_adsorption_isotherm_item(row_id)` / `upsert_adsorption_isotherm(payload, meta_provenance=None, repo_dir=None, timeout=None, raise_on_error=False, check_ids=True)` — every gas, H2 included; needs prisma_cloud **>= 0.6.16** (older servers return 404)
- `get_mofchecker(...)` / `get_mofchecker_item(row_id)` / `upsert_mofchecker(payload, meta_provenance=None, repo_dir=None, timeout=None, raise_on_error=False, check_ids=True)`
- `get_zeopp_metrics(...)` / `get_zeopp_metrics_item(row_id)` / `upsert_zeopp_metrics(payload, meta_provenance=None, repo_dir=None, timeout=None, raise_on_error=False, check_ids=True)`
- `upsert_autoprism_cifs(cifs, tags=None, create_materials=True, batch_size=50, raise_on_error=False, timeout=300)` — AutoPrism's own CIFs, stored as `{structure}__autoprism_{md5[:12]}.cif`
- `upload_computation_run_bundle(run_id, bundle_path)` / `download_computation_run_bundle(run_id, dest)` — a run's provenance bundle, stored on the platform and checked by SHA-256; needs prisma_cloud >= 0.6.24
- `get_autoprism_collection(...)` / `upsert_autoprism_collection(payload, meta_provenance=None, repo_dir=None, timeout=None, raise_on_error=False, check_ids=True, cif_tags=None)`

The getters take `match="exact"` for an exact (case-insensitive) name match
instead of the default substring match.

Rejected rows (HTTP 207, or 400 when nothing is stored) raise
`PrismaUpsertError` with `raise_on_error=True`, else emit
`PrismaRowErrorWarning`. Ignored payload fields and newly created MOF records
emit `PrismaUnknownFieldsWarning` / `PrismaNewStructureWarning`. See
[API_REFERENCE_V2.md](API_REFERENCE_V2.md#autoprism-tables).

### TEA, LCA, cases, and scenarios

- `get_output_kpis(scenario_id=None, mof=None, good_structure=None, limit=500, offset=0)`
- `get_output_kpi(kpi_id)`
- `upsert_output_kpis(df)`
- `get_region_costs(region=None, name=None, year=None, limit=500, offset=0)`
- `get_region_cost(rc_id)`
- `upsert_region_costs(df)`
- `get_ambient_parameters(name=None, limit=500, offset=0)`
- `get_ambient_parameter(ap_id)`
- `upsert_ambient_parameters(df)`
- `get_cases(source=None, sink=None, region=None, study=None, limit=500, offset=0)`
- `get_case(case_id)`
- `get_scenarios(case_id=None, name=None, type=None, limit=500, offset=0)`
- `get_scenario(scenario_id)`
- `get_screening_analysis_bundle(analysis_id)`
- `get_screening_summaries(scenario_id=None, limit=500, offset=0)`
- `get_screening_summary(summary_id)`

## Examples

### Materials

```python
import prisma_api

api = prisma_api.init()

materials = api.v2.list_materials(name="ABEX")
first = materials[0]
detail = api.v2.get_material(first["id"])
```

### PSDI detail

```python
psdi = api.v2.get_materials_psdi(name="Lewatit")
first_psdi = psdi[0]
record = api.v2.get_material_psdi(first_psdi["id"])
```

### Flowsheet retrieval

```python
flowsheet = api.v2.get_flowsheet(name="dac_min")
print(flowsheet["template_id"])
```

### Advanced property-bundle query

`get_material_property_bundle` supports a generic query dictionary for more complex endpoint-specific filtering.

Supported keys are:

- `common`
- `materials`
- `isotherms`
- `zeopp_simulated`
- `zeopp_experimental`
- `water_kpis`

Merge precedence is:

- defaults
- `common`
- endpoint-specific filters

```python
bundle = api.v2.get_material_property_bundle(
        "HKUST",
        good_structure=True,
        query={
                "common": {"limit": 50},
                "materials": {"limit": 20},
                "isotherms": {
                        "molecule": "CO2",
                        "temperature_min": 273,
                        "temperature_max": 350,
                },
                "water_kpis": {"source": "DAC"},
        },
)

print(bundle.keys())
```

### Cases and scenarios

```python
cases = api.v2.get_cases(region="GB", limit=10)
case_id = cases[0]["id"]

case_detail = api.v2.get_case(case_id)
scenario_list = api.v2.get_scenarios(case_id=case_id)
case_pack = api.v2.build_case_pack(case_id)
```

## Testing

Run the test suite with:

```bash
pytest tests/ -v --cov=prisma_api --cov-report=term-missing
```

## Additional documentation

- [API_REFERENCE_V1.md](API_REFERENCE_V1.md)
- [API_REFERENCE_V2.md](API_REFERENCE_V2.md)
- [DEVELOPMENT_SUMMARY.md](DEVELOPMENT_SUMMARY.md)
- [user_guide.md](user_guide.md)
- Release notes, one file per minor series: [v0.5.x](https://github.com/RCCS-CaptureTeam/prisma_api/blob/main/docs/release_notes/v0.5.x.md), [v0.4.x](https://github.com/RCCS-CaptureTeam/prisma_api/blob/main/docs/release_notes/v0.4.x.md), [v0.3.x](https://github.com/RCCS-CaptureTeam/prisma_api/blob/main/docs/release_notes/v0.3.x.md), [v0.2.x](https://github.com/RCCS-CaptureTeam/prisma_api/blob/main/docs/release_notes/v0.2.x.md)

## Release notes

Plain-language notes for every release, newest first, are in
[docs/release_notes/](https://github.com/RCCS-CaptureTeam/prisma_api/tree/main/docs/release_notes). Each release section links to its
GitHub release and to the full diff from the previous release. Check them
before upgrading for breaking changes and deprecations.

## Notes

- Production v2 base URL: `https://prisma-platform.org/api/v2`
- Authentication header: `X-API-Key`
- Local development routing is selected with `prisma_api.init(local_dev=True)`; the default targets production
- Server compatibility notes for recent releases are below; see [docs/release_notes/](https://github.com/RCCS-CaptureTeam/prisma_api/tree/main/docs/release_notes) for the full history
- 0.4.4: the `adsorption-isotherm` endpoints and the 400/notice handling need prisma_cloud >= 0.6.16
- 0.4.5: H2 isotherms go through `upsert_adsorption_isotherm` (prisma_cloud >= 0.6.16); the H2-only methods and the `isotherm_H2s` collection key are deprecated. New `upsert_autoprism_cifs` uses the existing bundle upsert endpoint. AutoPrism getters take `match="exact"`.
- 0.4.6: case-study library sync methods (`upsert_case_study_library` and the export, sync-run and stale-record readers) for the prisma_cloud `case-study-library` endpoints, which replace ingest pipeline 11.
- 0.4.7: the dataset endpoints (`ingest_dataset`, `get_dataset_targets`, the dataset-tree methods, `list_dataset_versions`, the analysis-run readers) and so the `prisma-dataset` command need prisma_cloud >= 0.6.19. `ingest_screening_outputs` and `prisma-outputs` need >= 0.6.20; background ingestion with progress and `screening_outputs_ingest_status` need >= 0.6.21 (on 0.6.20 the batch is ingested within the request instead).
- 0.4.8: `upsert_coordinates` and the coordinate provenance and region coordinates read by `get_coordinates` need prisma_cloud >= 0.6.22. `get_material_properties` / `upsert_material_properties` (and the `properties` bundle section), the `structural_order` filters on `list_materials` and `get_materials_psdi`, `content_type` on `get_properties` and the `properties` of `get_process_condition` need >= 0.6.23.
- 0.4.9: job file lists in `meta_provenance` (`provenance_files`), `upload_computation_run_bundle` / `download_computation_run_bundle`, the md5 check on uploaded CIFs and the `md5_without_cif` report (`PrismaMd5WithoutCifWarning`) need prisma_cloud >= 0.6.24. From 0.6.24 the server also refuses dataset zips without `files` checksums; re-pack with this version or pass `allow_unverified=True`.
- 0.4.10: the case study builder methods (`study_build_catalogue`, `list_study_builds`, `get_study_build`, `create_study_build`, `update_study_build`, `publish_study_build`, `fork_study_build`, `get_study_build_graph`, `study_build_timeline`, `set_study_build_status`) and so the `prisma-case` command need prisma_cloud >= 0.6.26; older servers answer 404. They also need a key belonging to an active staff user in the server's case-study-builder team.
- 0.4.11: the release tag and tool version recorded on case builds by `prisma-case push` / `fork` need prisma_cloud >= 0.6.27 (older servers drop them; nothing else changes). The ontology endpoints behind `prisma-ontology` and `push_ontology`, `send_ontology`, `list_ontologies`, `get_ontology` and `list_ontology_releases` need prisma_cloud >= 0.6.28; older servers answer 404. Sending also needs a key belonging to an active staff user in the server's ontology curators group.
- 0.5.0: packing ticked files that no manifest source reads as raw files (`prisma-dataset pack` / `send`, kept and publishable on Zenodo but not ingested) needs prisma_cloud >= 0.6.30. The Material table (`list_material_definitions`, `get_material_definition`, `get_material_definition_record`, `send_material_definitions`) and the materials sent by `prisma-case push` / `publish` / `fork` (`materials=` on `create_study_build`, `update_study_build`, `fork_study_build`) need prisma_cloud >= 0.6.33; older servers answer 404 to the material endpoints and accept case pushes without storing their materials. `send_material_definitions` also needs a key belonging to an active staff user in the server's case-study-builder team.
- 0.5.1: the case equipment endpoints (`list_equipment_classes`, `list_case_equipment`, `get_case_equipment`, `get_case_equipment_record`) and the process nodes sent by `prisma-case push` / `publish` / `fork` (`equipment=` on `create_study_build`, `update_study_build`, `fork_study_build`, and `equipment_resolver`) need prisma_cloud >= 0.7.1; older servers answer 404 to the equipment endpoints and accept case pushes without storing their equipment. Reading needs any API key.
- 0.5.2: the library form (`prisma-case library`, library-form `push` / `publish` / `fork` with `--overrides`, `get_study_build_library`, `resolve_library_refs`, `list_library_names`, `get_library_name`, `rename_library_name`), the round trip (`prisma-case roundtrip`, `case_sync.round_trip`, `case_sync.auto_sync`) and build revisions (`revise_study_build`, `case_sync.revise`) need prisma_cloud >= 0.7.1; older servers answer 404, and `auto_sync` only warns (`AutoSyncWarning`). Sending cases and renaming library names need a key in the server's case-study-builder team; resolving library names needs any API key. `PRISMA_CASE_AUTOSYNC=off` turns automatic sync off.
