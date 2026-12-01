---
name: prisma-dataset
description: Build or update prisma_manifest.yaml for the files ticked in this folder's PrISMa folder tree, check it with the platform's dry run, and send the data, in one command such as `/prisma-dataset my-dataset --tag "My tag" --prod` (the dataset page shows it above the folder tree). Use when asked to prepare, package, send or update this dataset for PrISMa, to write or fix the manifest, or after new results were added to the folder.
argument-hint: '<dataset-slug> --tag "<tag>" [--dev | --prod]'
---

# Build the manifest and send this folder to PrISMa

Arguments: `$ARGUMENTS`

The dataset page on the platform gives these arguments, in the command above its
**View folder tree**:

- the dataset slug (first);
- the tag the records go under (`--tag "..."`; there may be more than one);
- the server: `--prod` for the platform, `--dev` for a local development server.

If the slug or the tag is missing, ask the user to copy the command from the
dataset page; don't invent either. With no server flag, use `--prod`. Below,
`<server>`, `<slug>` and `<tag>` stand for these arguments; use them in every
command.

The folder belongs to the researchers: never move, rename or edit their files.
The only file you write is `prisma_manifest.yaml` at the folder root. The
format is in [manifest_guide.md](manifest_guide.md); read it first.

`prisma-dataset` comes with the `prisma_api` package. If it is missing, say so
and suggest `pip install prisma_api`. If commands report a missing API key,
suggest `python -c "import prisma_api; prisma_api.init()"` (with
`local_dev=True` inside `init(...)` for `--dev`).

## 1. Find the files to send

```bash
prisma-dataset ticked . <server> --dataset <slug>
prisma-dataset ticked . <server> --dataset <slug> --json    # the same, for reading
```

This lists the files the user ticked "in dataset" in the platform's folder tree,
with the dataset's title and tags. Only these files are sent, so the manifest
must cover every one of them; files that are not ticked need no source.

- **No tree yet:** the user first sends the folder structure with the dataset page's **Add un-managed dataset** command (`prisma-dataset tree . <server> --dataset <slug> --tag "<tag>"`), then ticks files in **View folder tree**. Give them that, and stop.
- **Nothing ticked:** ask them to tick the files to send on the dataset page, and stop.
- **"Newer than the tree":** these files are not sent. If the user wants them, they resend the tree (`prisma-dataset tree . <server>`) and tick them. Mention them in the hand-over.
- **"[by others]":** the user marked these files as data by others. Give their sources `by_others: true`.

## 2. Learn what the platform can store

```bash
prisma-dataset targets <server>
prisma-dataset targets <server> --json     # the full catalogue, including defaults and allowed keys
```

Base every target name, field name and key on this output, never on memory.
Targets whose fields are "any names you choose" take any columns: use them for
data with no fixed table instead of skipping it.

**A typed target beats a generic one.** Read each target's description and
decide what the data *means* before choosing where it goes. Generic targets
(`run_results`, `run_inputs`) store a JSON blob per material: nothing in them is
a queryable record, and they do not appear as the data's own table on the
dataset page. Use `run_inputs` only for values a model run *consumed*, and
`run_results` only when no typed target fits. Measurements and simulation
outputs that the catalogue has a table for (for example isotherms)
belong in that table.

## 3. Profile the ticked files (read-only)

Work out the following. For many files, sample rather than reading them all.

- **File families:** files grouped by naming pattern, with their counts, and the columns or keys of each family. For a git repository, also note the recent history: `git log --stat`, and any change notes the authors wrote.
- **The id column** of each family, and how ids are spelled across families: suffixes such as `.cif`, case differences, and names of benchmarks that are not materials.
- **Variants encoded in paths:** cases, conditions, model versions. Each distinct variant becomes a run.
- **PrISMa v2 flowsheet outputs:** results keyed by flowsheet node (a run store, `run_flowsheet` output, columns or JSON paths such as `tea/ncac_...` or `lca.climate_change`) are the results of a v2 screening analysis. Note the case (e.g. `cases/dac_min/dac_min.json`) and the run id; step 4 links the run to the analysis.
- **Rollups and copies:** which files summarise others (prefer the rollup where it is complete), and which are identical copies (compare hashes).
- **Units:** take them from column headers, READMEs and notebooks. Record only conditions you can source.
- **Wide files:** a file with one column per condition holding the same quantity (`223_K_5_bar`, `223_K_10_bar`, `uptake_30bar`, ...) is a *set of points*, not a set of unrelated columns. Work out the quantity (what is measured, its units), the condition each column stands for (pressure, temperature, time, ...) and the fixed conditions (gas, temperature). Several columns of one quantity at different conditions is the shape of an isotherm or any other curve.
- **How each value was obtained:** look for a column of notes or a source (`source`, `method`, `origin`) and for flag columns. Values in one file often come from different calculations: simulated or measured, rescaled from another temperature (Clausius-Clapeyron), fitted (Langmuir), interpolated, or not computed at all. Read the distinct texts (`sort | uniq -c`) and note which values each applies to, since a text may cover only some columns. This is data, not decoration: keep it with the values (step 4).

## 4. Build or update the manifest

If `prisma_manifest.yaml` exists, update it. Keep the authors' sources, runs,
comments and decisions. Add sources for ticked files that no source reads, and
fix what is out of date. Leave sources whose files are all unticked in place;
they are simply not sent. Otherwise write a new one with these sections, in
this order:

1. `dataset`
2. `material_id`
3. `reference_systems`
4. `parameter_sets`
5. `runs`
6. `sources`

The `dataset` section:

- `slug`: the `<slug>` argument.
- `tag`: the `<tag>` argument (a list if there are several).
- `name`: the dataset's title from step 1.
- `by_others`: keep the manifest's value. In a new manifest write `by_others: false  # our own data` and point it out in the hand-over. It decides whether the data may appear in the platform's Zenodo publications.

If an existing manifest names another slug or tag, replace it with the
argument and tell the user. The exception is a slug the step 1 output lists
under `lineage` (an older version of the same dataset); that one may stay.

For the other sections:

- Map each family to the best target in the catalogue. Map columns to the target's fields; for "any names you choose" targets, pick short snake_case names and give their `units`.
- A wide file of one quantity at several conditions goes to the catalogue's curve or point target (today `isotherms`: one stored curve per material, gas and temperature, with a value per pressure) with the condition of each column declared in the manifest, never to `run_inputs` or `run_results` as one column per condition. If the catalogue has no such target, say so in the hand-over instead of quietly storing the columns under chosen names.
- Do not drop how a value was obtained. Where the target can record a basis for each value (`isotherms` has `basis_column` and `basis_rules`), read the distinct notes from step 3 and write one rule per calculation, listing the conditions it applies to; the default basis is what the rest were. Keep the authors' own text (it is stored beside each value) and map flag columns to the target's quality column. Set `sim_or_exp: exp` on an `isotherms` source of measured data (the default is `sim`).
- For PrISMa v2 flowsheet outputs, give the run `screening_analysis: <analysis name>` (ask the user for the name if the files do not make it certain), send the per-material outputs to `run_results`, and name each column `<node_id>.<output>` after the node in the case's flowsheet, with `units` for every column. Without the node prefix an output only reaches the study page's Visualiser, not its TEA, LCA or Process tab.
- Files that are one object each (one structure per material, such as `.cif` files) go to the catalogue's per-file target (today `cifs`, kind `files`), not under `skip` and not as raw files. Check that the file names (or a `{material}` path capture) spell the same material ids as the data files, using the same `strip_suffixes`. Structures sent this way are never made primary; say so in the hand-over if the dataset's materials have no other structure.
- Use `rows: supplement` for per-material data that should join onto each run's records. Keep `rows: create` on the files that define which materials a run covered.
- Give every ticked file a source. Put ticked files that hold nothing to ingest (plots, notebooks, copies, partial or temporary files) under `target: skip` with a specific reason. Every ticked file is sent either way: a file no source reads goes as a raw file, kept and publishable on Zenodo but not ingested. If the user only wants the files kept and published for now, `sources: []` is a valid manifest; say so in the hand-over.
- Comment judgement calls in the YAML, e.g. `# 2,525 of 8,236 rows; the full file is X`.

## 5. Check until clean

```bash
prisma-dataset validate . <server>
prisma-dataset send . <server> --json        # pack the ticked files and dry run: writes nothing
```

Fix every error and repeat. Then read the dry-run counts critically:

- Rows per run should match the records in that run's files. For a typed target, find its own table in the dry-run counts (e.g. `Carbon_Isotherm: created N`, counting curves: one per material, not one per pressure). If the data you meant to store as records only shows as `AnalysisRunInput` / `AnalysisResult`, or the table is absent, the source is on the wrong target: go back to step 4.
- Blank values make no record. The run's report gives how many were skipped (`isotherm_blank_points`); that should match the empty cells you saw when profiling.
- For a per-file target, `CIF: created + linked + unchanged + repeated_in_package` should equal the number of files sent. A shortfall means files named materials that `on_missing: skip` dropped.
- Unexpected "materials created" usually mean id spellings need `strip_suffixes` or reference-system `aliases`.
- Any deletions should be explained.

A refusal about the dataset or the tag (no such dataset, deprecated, tag in use
elsewhere) is not a manifest problem: tell the user what the platform said and
stop.

## 6. Confirm, then send

Summarise for the user:

- the runs, with their row counts
- the benchmarks
- what was skipped and why
- the dataset version the upload will make (`version` in the dry run)
- `by_others`, if you set it
- files that are newer than the tree, or ticked but missing
- data problems the authors should check: outliers, files that shrank, partial runs

Then ask once: "Send this to the platform (`<server>`)?" Only on a clear yes, run:

```bash
prisma-dataset send . <server> --apply
```

Report the version it made and the dataset page link.

Never run `send --apply` or `upload --apply` without that yes. It writes to the
platform and removes records that are no longer in the package.

## Later updates

Run the same command again after new results arrive. The manifest is updated
the same way, and a send that changes records makes a minor version.

If files were added or removed, the user resends the tree first
(`prisma-dataset tree . <server>`) and ticks the new files. Once data has been
sent, a changed file list makes a new major version, `<slug>-v2` tagged
`"<tag> v2"`. The tree command prints the new command to use.
