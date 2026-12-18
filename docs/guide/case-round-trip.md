---
title: Case round trip
order: 20
---
# Case round trip: verbose and library forms

`prisma_api` keeps a local case study and its copy on the PrISMa platform in step. A case here means a
process-graph JSON file such as PrISMa-Platform-v2's `cases/dac_min/dac_min.json`, with an optional
`<name>.study.yaml`. Each time the case is sent, the client writes back two forms of the platform's copy,
next to the case:

| File | What it holds |
|---|---|
| `<name>.json` | Your case. The round trip reads it and never rewrites it. |
| `<name>.verbose.json` | The **verbose form**: the platform's copy with every value written out, as a run reads it. |
| `<name>.library.json` | The **library form**: the same flowsheet, with each material and piece of equipment the platform holds as a record replaced by a link to that record. |
| `<name>.cloud.json` | The link to the build on each server, with the hash of each form. No secrets. |
| `<name>.library.lock.json` | The names the library form links, pinned to the content they named on the server. |
| `<name>.library-answers.json` | Your answers about values added to linked records (see below). Created on the first answer. |

You need an API key in the platform's case-study-builder team to send cases. Any other key gets a
warning; see [Automatic round trip](#automatic-round-trip).

## The library form

A link is a record's library name, in the node's `library` key, in place of the node's `config`:

```json
{"node_id": "sorbent", "model_path": "prisma_v2.materials.material_data",
 "library": "LAGNAK_clean_0001",
 "config": {"material": {"source": "local"}}}
{"node_id": "feed_fan", "model_path": "prisma_v2.process.models.fan", "library": "fan_0002"}
```

- A library name is the record's **serial name** on the server. Equipment is named by its process model's
  kind and counted across all cases (`adsorber_0001` is the first adsorber config registered); a material
  by its name (`Zeolite_13X_0002` is its second record). Two cases that send the same config link the same
  name. A serial name never changes, so a saved flowsheet always names the same data.
- Each record also has a **nice name**, which starts as its serial name. Change it on the platform's
  library names page (`/library-names/`) or with `api.v2.rename_library_name("fan_0002", "fan_dp150Pa")`.
  Nice names are unique and use letters, digits, underscores and dots (no spaces or hyphens), and can't take
  the serial form `<word>_<digits>`. Files keep the serial name; a nice name written in `library` is read too.
- The node's `config` holds only what the case adds to the record. For equipment, it is written over the
  record's config. For a material, `config.material` is written over the record's block, and any other
  config key stays as it is. A node with nothing to add has no `config`.
- A material read from a store (`"source": "local"` or `"api"`) keeps its pointer keys in
  `config.material`, because the run reads them.
- `<name>.library.lock.json` pins each name to the content it named: the server, the kind, the nice name, the
  content hash and, for a record derived from another, its `history` (one line from the record's provenance).
  Expanding a name whose content differs (on another server the same name is other data) is refused.
- Links of earlier layouts are still read: `{"$material": "LAGNAK_clean", "record": 1, "hash": "e55a91"}`
  written in the config, or in `library`. A node with a link in both `library` and `config` is refused.

A block stays written out in full when:

- no record gives it back exactly;
- the node copies another node's config (`$node_config`);
- the node's material is already linked.

## Automatic round trip

`case_sync.auto_sync(case)` runs the round trip as a matter of course. PrISMa-Platform-v2 calls it every
time a run loads a case file (`load_case`). It checks where the case stands on the server, then:

| The case is | What is sent |
|---|---|
| Not on the server yet | A new draft is created (`push`). |
| Ahead of its draft | The draft is updated (`push`). |
| Ahead of a published build | A new draft is forked from it, and the link moves to the fork (`fork`). |
| In step | Nothing. |
| Changed online as well | Nothing, with a warning. Resolve it with `prisma-case status`, then `pull` or `fork`. |

After that, it writes `<name>.verbose.json` and `<name>.library.json` from the build.

It never stops your work. Anything that gets in the way gives one `AutoSyncWarning` and the run goes on.
That includes no config, no network, and a key outside the team. Each case content is handled once per process, so loading the same case again costs nothing.
Files the round trip writes (`*.library.json`, `*.verbose.json`) are never sent on their own.

Choose the server with `PRISMA_CASE_AUTOSYNC`:

| Value | Effect |
|---|---|
| unset or `on` | The server your config names (`dev: true` in `config.yaml` is the local dev server; otherwise production) |
| `dev` / `prod` | That server |
| `off` | No round trip |

In PrISMa-Platform-v2, tests never send cases.

The same round trip, run by hand, reports what it did:

```bash
prisma-case roundtrip cases/dac_min/dac_min.json --dev
python -m prisma_v2.runner.datastore.cloud roundtrip dac_min --dev   # from PrISMa-Platform-v2
```

```python
from prisma_api import case_sync, init

api = init(local_dev=True)
out = case_sync.round_trip(api, "cases/dac_min/dac_min.json")   # raises where auto_sync warns
out["action"], out["verbose"], out["library"], out["refs"]
```

## Revisions, forks and merges

Each build carries one integer `revision`: 1 when created, one more each time it is sent a changed design.
The link (`<name>.cloud.json`) keeps the build's revision and relations. Use these when you choose what to
send yourself (the cloud-sync skill in PrISMa-Platform-v2 asks the user and calls them):

| Call | What it does |
|---|---|
| `case_sync.revise(api, case)` | The case becomes the build's next revision. A draft is updated in place. A published build is revised into a new draft whose `revision_of` is the published build. |
| `case_sync.fork(api, case)` | A new draft, revision 1, `forked_from` the build at `forked_from_revision`. The build stays as it is. |
| `case_sync.pull(api, case, force=True)` | The build is written over the case file. |
| `case_sync.fork_to_local(api, case, name)` | The build is written as a new case `<cases>/<name>/<name>.json`, linked to a new draft forked from the build. |
| `case_sync.touch(api, case)` | A case in step with its build: only the link's `synced_at` is updated. |
| `case_sync.merge3(base, local, online)` | Merges the local and online edits against `<name>.verbose.json` from the last sync. Returns the merged case and the conflicts. |

`revise` takes `base_hash`, the design hash the user was shown. A build that changed again since then is refused (409).

## Using the library form

To change values in the library form, write them in the node's `config` in `<name>.library.json`, next to its
`library` link, and send that file. For example, `"config": {"process": {"fan_efficiency": 0.8}}` changes one
value of the linked feed fan record:

```bash
prisma-case push cases/dac_min/dac_min.library.json --dev
```

The client expands each link from the server, so the platform always stores the verbose form. It compares
each value you wrote with the linked record:

- **(a) Same value as the record:** you provided a redundant parameter. The client lists it, and the file is
  rewritten without it to avoid confusion.
- **(b) A different value, or (c) a new key:** you are asked once whether you mean it. The answer is saved
  in `<name>.library-answers.json` and used on later runs. Without a terminal, pass
  `--overrides accept|reject`.
  - **Yes:** the platform stores a new record derived from the linked one. Its provenance tells the story:
    what it was derived from, what changed, who decided, and when. It gets the next serial name (`fan_0003`).
    Both forms come back clean, with the link naming the new record; its `history` is in the lock file.
  - **No:** your values are left out and the record's values are sent.

A store material (`"source": ...`) can't take changed values: write its block out in full instead.

`auto_sync` sends only the case file and never asks a question. An edited library form goes to the
platform only when you send it yourself. A later automatic round trip rewrites `<name>.library.json` from
the build, so send your edits first.
