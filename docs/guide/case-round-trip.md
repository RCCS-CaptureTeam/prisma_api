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
| `<name>.library-answers.json` | Your answers about values added to linked records (see below). Created on the first answer. |

You need an API key in the platform's case-study-builder team to send cases. Any other key gets a
warning; see [Automatic round trip](#automatic-round-trip).

## The library form

A link names one stored record. It sits in the node's `library` key, next to the node's `config`:

```json
{"node_id": "sorbent", "model_path": "prisma_v2.materials.material_data",
 "library": {"$material": "LAGNAK_clean", "record": 1, "hash": "e55a91"},
 "config": {"material": {"source": "local"}}}
{"node_id": "feed_fan", "model_path": "prisma_v2.process.models.fan",
 "library": {"$equipment": "dac_min/feed_fan", "record": 2, "hash": "01f069",
             "history": "r2 derived from r1 on 2026-12-17 by pm3006: process.fan_efficiency 0.725 -> 0.75"}}
```

The node's `config` holds only what the case adds to the record. For an equipment link, it is written over the
record's config. For a material link, `config.material` is written over the record's block, and any other config
key stays as it is. A node with nothing to add has no `config`.

- `$material` is a material name, and `$equipment` is a case's equipment item (`<case id>/<node id>`).
- `record` is the record number on that server.
- `hash` is the shortest prefix of at least 6 characters of the record's content hash that tells it
  apart from the other records of that material or item. It names the content on any server; the record
  number names it on one server only.
- `history` appears only when the record was derived from another one. It is one line built from the
  record's provenance.
- A material read from a store (`"source": "local"` or `"api"`) keeps its pointer keys in
  `config.material`, because the run reads them.
- The server composes the form with each link written in the config itself (`"config": {"$equipment": …}`,
  `"material": {"$material": …}`). The client moves the links into `library` when it writes the file, and reads
  a file in either layout. A node with a link in both places is refused.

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
    what it was derived from, what changed, who decided, and when. Both forms come back clean, with the
    link pointing at the new record and showing its `history`.
  - **No:** your values are left out and the record's values are sent.

A store material (`"source": ...`) can't take changed values: write its block out in full instead.

`auto_sync` sends only the case file and never asks a question. An edited library form goes to the
platform only when you send it yourself. A later automatic round trip rewrites `<name>.library.json` from
the build, so send your edits first.
