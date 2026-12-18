"""
Publish a local case study to the PrISMa platform's case study builder, and keep the two in step.

A local case is a process-graph document (``prisma_v2.flowsheet.process_graph.v6``, e.g.
PrISMa-Platform-v2's ``cases/<name>/<name>.json``) plus optional study settings in a sidecar
``<name>.study.yaml`` (or ``.study.json``) next to it: name, desc, locs, time, scen, tea, lca,
kpis, samp, group, systems. On the platform it becomes a builder draft with the same metadata as
one drawn at /studies/builder-next/, and publishing it makes the v2 study.

The link between the two is kept in ``<name>.cloud.json`` next to the case, one entry per server
(``prod`` / ``dev``): the build id, the hash of the local files and the build's design hash when
the two last agreed. From those, ``check`` tells:

    unlinked      no build yet                        -> push / publish creates one
    in_sync       nothing changed on either side (a build only re-saved by the page, with the same
                  values, counts as unchanged; push then refreshes the link and the build's provenance)
    local_ahead   the local case changed              -> push (draft) or fork (published)
    online_ahead  the build changed on the platform   -> pull
    diverged      both changed                        -> fork the local case, pull, or overwrite (draft)
    missing       the linked build is gone            -> push creates a new one

Nothing is overwritten unseen: updates send the design hash last seen and the server refuses
(409) when the build moved on. The local case file is only written by ``pull``.

Revisions and forks: each build carries one integer ``revision`` (1 when created). ``revise`` sends the local
case as the build's next revision: a draft is updated in place, a published build is revised into a new draft
``revision_of`` it. ``fork`` sends it as a new draft, revision 1, ``forked_from`` the build (at
``forked_from_revision``). ``fork_to_local`` brings the build down as a new case folder, linked to a new draft
forked from it. The link entry keeps the build's revision and relations. ``merge3`` merges the local and online
edits of a case against the form both last agreed on (``<name>.verbose.json``).

Materials: push, publish and fork also send one document per material block of the case
(``materials_of``), which the server keeps in its Material table (``api.v2.list_material_definitions``).
A block written in full is sent as it is. A block that only names a material and its store
(``{"material_id": ..., "source": "local"}``) is sent with the data the caller's ``material_reader``
reads for it (PrISMa-Platform-v2 passes one for its local material files), or named only without one.

Equipment: push, publish and fork also send one document per process node of the case (``equipment_of``),
which the server keeps as equipment items described with DEXPI classes (``api.v2.list_case_equipment``). A
node's config is sent as written; with the caller's ``equipment_resolver`` (PrISMa-Platform-v2 passes one)
its references to other nodes' configs (``{"$node_config": ...}``) are sent resolved as well.

Library form: a case may also be kept as ``<name>.library.json`` (``library`` writes it from the linked build),
whose material blocks and equipment configs are links to the records the platform stores. Push, publish and
fork of a library-form file expand the links (``prisma_api.library.plan``), report values the file adds to
them (redundant, changed, added; changed and added need the user's answer, saved in
``<name>.library-answers.json``), send the verbose form, and rewrite the library file clean, linked to any new
record. A library file shares the link and study settings of ``<name>.json``.

Automatic round trip: ``auto_sync(case)`` sends the case as a matter of course (a tool calls it whenever it
reads a case; PrISMa-Platform-v2 does so on every ``load_case``) and writes the server's two forms next to it:
``<name>.verbose.json`` (every value written out) and ``<name>.library.json`` (links to stored records). The
case file itself is never rewritten. It never raises: anything that stops it is one ``AutoSyncWarning``.
``PRISMA_CASE_AUTOSYNC`` = ``off`` | ``dev`` | ``prod`` | ``on`` (default: the server the config's ``dev``
flag names).

    check(api, case)                    -> Status
    push(api, case, publish=False)      -> link entry (creates or updates the draft; publishes)
    pull(api, case)                     -> link entry (writes the case and study files)
    fork(api, case, name=None)          -> link entry (a new draft from the local case)
    revise(api, case)                   -> link entry (the build's next revision from the local case)
    touch(api, case)                    -> link entry (an in-step case: synced_at updated, nothing sent)
    fork_to_local(api, case, name)      -> link entry of a new case <cases>/<name>/<name>.json
    merge3(base, local, online)         -> (merged document, conflicts)
    library(api, case)                  -> writes <name>.library.json from the linked build
    round_trip_forms(api, case)         -> writes <name>.verbose.json and <name>.library.json
    auto_sync(case)                     -> sends the case and writes both forms; warns instead of raising
    materials_of(graph, reader=None)    -> the material documents sent with the case
    equipment_of(graph, resolver=None)  -> the equipment documents sent with the case

Command line (``prisma-case``)::

    prisma-case status cases/dac_min/dac_min.json --dev
    prisma-case publish cases/dac_min/dac_min.json --prod        # asks before writing
    prisma-case push cases/dac_min/dac_min.json --dev --yes      # draft only
    prisma-case pull cases/dac_min/dac_min.json --dev
    prisma-case fork cases/dac_min/dac_min.json --dev --name "DAC min UK r2"
    prisma-case library cases/dac_min/dac_min.json --dev          # writes dac_min.library.json
    prisma-case roundtrip cases/dac_min/dac_min.json --dev        # send, then write both forms
    prisma-case push cases/dac_min/dac_min.library.json --dev --overrides accept
    prisma-case install-skill .                                   # Claude Code skill /prisma-case

Exit codes: 0 done, 1 error, 2 a decision is needed (run without --yes in a terminal, or pass
--on-conflict).
"""
from __future__ import annotations

import argparse
import contextlib
import copy
import hashlib
import io
import json
import os
import subprocess
import sys
import warnings
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from . import library

GRAPH_FORMAT = "prisma_v2.flowsheet.process_graph.v6"
#: Keys of a material block that only names a material and where to read it, without its data.
MATERIAL_POINTER_KEYS = frozenset({"material_id", "source", "water_source", "material_type", "property_basis"})
#: Model paths whose nodes are equipment: process unit models (not materials, TEA, LCA or utility factories).
EQUIPMENT_MODEL_PREFIXES = ("prisma_v2.process.models.",)
STUDY_KEYS = ("name", "desc", "locs", "time", "scen", "tea", "lca", "kpis", "samp", "group", "systems", "system_name")
LINK_SUFFIX = ".cloud.json"
DOCS = Path(__file__).parent / "case_docs"

STATES = ("unlinked", "in_sync", "local_ahead", "online_ahead", "diverged", "missing")
VOLATILE = ("aud", "mode", "gStep", "gScript", "seq")   # the page's view settings: not part of a design (as on the server)
PROVENANCE = ("tool", "tool_version", "repo", "git_commit", "git_tag")


class SyncError(RuntimeError):
    """The case cannot be synced as asked (bad files, a decision needed, placeholders on pull…)."""


# ── Local files ───────────────────────────────────────────────────────────────

def study_path_for(case: str | Path) -> Path | None:
    """The study sidecar next to the case (``<stem>.study.yaml|yml|json``), or None."""
    case = Path(case)
    for ext in (".study.yaml", ".study.yml", ".study.json"):
        p = case.with_name(library.base_stem(case) + ext)   # <name>.library.json shares <name>'s settings
        if p.is_file():
            return p
    return None


def load_case(case: str | Path, study: str | Path | None = None) -> tuple[dict, dict]:
    """(graph document, study settings) of a local case."""
    case = Path(case)
    try:
        graph = json.loads(case.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SyncError(f"cannot read {case}: {exc}") from exc
    if not isinstance(graph, dict) or graph.get("format") != GRAPH_FORMAT:
        raise SyncError(f"{case} is not a {GRAPH_FORMAT} document")
    path = Path(study) if study else study_path_for(case)
    settings: dict = {}
    if path is not None:
        text = path.read_text(encoding="utf-8")
        if path.suffix == ".json":
            settings = json.loads(text)
        else:
            import yaml
            settings = yaml.safe_load(text) or {}
        if not isinstance(settings, dict):
            raise SyncError(f"{path} must hold a mapping of study settings")
        unknown = sorted(set(settings) - set(STUDY_KEYS))
        if unknown:
            raise SyncError(f"{path}: unknown study settings {unknown}; allowed: {', '.join(STUDY_KEYS)}")
        systems = []
        for alt in settings.get("systems") or []:     # alternative systems: graph inline, or a path next to the study
            if isinstance(alt, dict) and isinstance(alt.get("graph"), str):
                alt = {**alt, "graph": json.loads((path.parent / alt["graph"]).read_text(encoding="utf-8"))}
            systems.append(alt)
        if systems:
            settings["systems"] = systems
    return graph, settings


def source_hash(graph: dict, study: dict) -> str:
    """sha256 of the case's content (key order and formatting do not count)."""
    body = json.dumps({"graph": graph, "study": study or {}}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(body.encode()).hexdigest()


def link_path(case: str | Path) -> Path:
    case = Path(case)
    return case.with_name(library.base_stem(case) + LINK_SUFFIX)   # shared by <name>.json and <name>.library.json


def read_link(case: str | Path, target: str) -> dict | None:
    path = link_path(case)
    if not path.is_file():
        return None
    return (json.loads(path.read_text(encoding="utf-8")).get("targets") or {}).get(target)


def write_link(case: str | Path, target: str, entry: dict | None) -> Path:
    """Store (or with None remove) the link for one server, keeping the others."""
    path = link_path(case)
    doc = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    doc.setdefault("_about", "Link between this case and its study build on the PrISMa platform (prisma-case). "
                             "No secrets; safe to commit.")
    targets = doc.setdefault("targets", {})
    if entry is None:
        targets.pop(target, None)
    else:
        targets[target] = entry
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def _write_json(path: Path, doc: dict) -> None:
    # PrISMa-Platform-v2 case files: 2-space indent, ASCII escapes, trailing newline
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def _git(folder: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None if out.returncode == 0 else None


def _git_commit(folder: Path) -> str | None:
    return _git(folder, "rev-parse", "--short", "HEAD")


def _git_tag(folder: Path) -> str | None:
    """The release the case's checkout is at: 'v2.0.1' on a tagged commit, 'v2.0.1-3-g70eaa92' three commits on."""
    return _git(folder, "describe", "--tags")


def _git_repo(folder: Path) -> str | None:
    """The repository's name from its origin remote ('PrISMa-Platform-v2'), never the URL (it can hold a token)."""
    url = _git(folder, "remote", "get-url", "origin")
    if not url:
        return None
    name = url.rstrip("/").replace(":", "/").rsplit("/", 1)[-1]
    return name[:-4] if name.endswith(".git") else name or None


def _client_info(case: Path, graph: dict, lhash: str, tool: str, tool_version: str | None = None) -> dict:
    """The build's provenance link: who sent the case and from which checkout (servers keep the keys they know)."""
    info = {"tool": tool, "case_id": graph.get("template_id") or library.base_stem(case), "source_hash": lhash}
    if tool_version:
        info["tool_version"] = str(tool_version)
    for key, value in (("repo", _git_repo(case.parent)), ("git_commit", _git_commit(case.parent)),
                       ("git_tag", _git_tag(case.parent))):
        if value:
            info[key] = value
    return info


def materials_of(graph: dict, reader=None) -> list[dict]:
    """One document per ``config.material`` block of the graph's nodes, as the server's Material table takes it.

    A block written in full is its own data. A block holding only ``MATERIAL_POINTER_KEYS`` names a material
    in a store: ``reader(block, node)`` may return ``{"data": {...}, "record_type", "origin", "phase",
    "material_class"}`` (any but ``data`` optional) for it, or None to send the name only. A block holding a
    ``$`` reference (a copy of another node's block) is skipped: the node it copies is sent.
    """
    out = []
    for node in ((graph or {}).get("graph") or {}).get("nodes") or []:
        config = node.get("config") if isinstance(node, dict) else None
        block = config.get("material") if isinstance(config, dict) else None
        if not isinstance(block, dict) or not isinstance(block.get("material_id"), str) \
                or any(str(k).startswith("$") for k in block):
            continue
        doc = {"name": block["material_id"], "node_id": node.get("node_id"),
               "model_path": node.get("model_path") or "", "block_path": "config.material",
               "block": block, "source": block.get("source") or ""}
        if set(block) <= MATERIAL_POINTER_KEYS:
            got = reader(block, node) if reader is not None else None
            if got:
                if not isinstance(got.get("data"), dict):
                    raise SyncError(f"material reader gave no data object for {block['material_id']!r}")
                doc.update({k: got[k] for k in ("record_type", "origin", "phase", "material_class") if got.get(k)})
                doc["data"] = got["data"]
            else:
                doc["data"] = None
        else:
            doc["data"] = block
        if doc["data"] is not None:
            doc["data_text"] = json.dumps(doc["data"], ensure_ascii=False)
        out.append(doc)
    return out


def _with_materials(graph: dict, reader, derived: dict | None = None) -> dict:
    """``{"materials": [...]}`` for a study-build call, or {} when the case has no material block. ``derived``
    (``library.Plan.derived``) adds ``derived_from`` and ``decision`` to the blocks a library link changed."""
    docs = materials_of(graph, reader)
    for d in docs:
        d.update((derived or {}).get(("material", d["node_id"], d["block_path"])) or {})
    return {"materials": docs} if docs else {}


def _has_refs(x) -> bool:
    if isinstance(x, dict):
        return "$node_config" in x or any(_has_refs(v) for v in x.values())
    if isinstance(x, list):
        return any(_has_refs(v) for v in x)
    return False


def equipment_of(graph: dict, resolver=None) -> list[dict]:
    """One document per process node of the graph (``EQUIPMENT_MODEL_PREFIXES``), as the server's equipment
    items take it: node id, model path, role, boundaries and the config as written.

    A config holding references to other nodes' configs (``{"$node_config": ...}``) is also sent resolved when
    ``resolver(node, graph)`` is given: it returns the node's config with the references replaced (None to send
    the config as written), and the document carries it as ``data`` with ``resolved: true``.
    """
    out = []
    for node in ((graph or {}).get("graph") or {}).get("nodes") or []:
        path = node.get("model_path") if isinstance(node, dict) else None
        if not isinstance(path, str) or not path.startswith(EQUIPMENT_MODEL_PREFIXES):
            continue
        config = node.get("config") if isinstance(node.get("config"), dict) else {}
        doc = {"node_id": node.get("node_id"), "model_path": path, "role": node.get("role") or "",
               "boundaries": list(node.get("boundaries") or []), "config": config}
        if resolver is not None and _has_refs(config):
            data = resolver(node, graph)
            if data is not None:
                if not isinstance(data, dict):
                    raise SyncError(f"equipment resolver gave no config object for {node.get('node_id')!r}")
                doc.update({"data": data, "data_text": json.dumps(data, ensure_ascii=False), "resolved": True})
        out.append(doc)
    return out


def _with_equipment(graph: dict, resolver, derived: dict | None = None) -> dict:
    """``{"equipment": [...]}`` for a study-build call, or {} when the case has no process node. ``derived`` as
    for ``_with_materials``."""
    docs = equipment_of(graph, resolver)
    for d in docs:
        d.update((derived or {}).get(("equipment", d["node_id"])) or {})
    return {"equipment": docs} if docs else {}


def link_slots(local: dict, remote: dict) -> dict:
    """``local`` with a ``library`` key, before ``config``, in each node to which ``remote`` gives a library link
    and that has none: laid out by it, the link takes the config's place."""
    out = copy.deepcopy(local)
    linked = {n.get("node_id") for n in (remote.get("graph") or {}).get("nodes") or []
              if isinstance(n, dict) and library.NODE_LINK in n}
    for n in (out.get("graph") or {}).get("nodes") or []:
        if not isinstance(n, dict) or n.get("node_id") not in linked or library.NODE_LINK in n or "config" not in n:
            continue
        items = list(n.items())
        n.clear()
        for k, v in items:
            if k == "config":
                n[library.NODE_LINK] = None
            n[k] = v
    return out


def merge_graph(local: dict, remote: dict) -> dict:
    """``remote`` laid out like ``local``: local key order and node/edge order kept, so a pull diffs minimally."""
    def ordered(old: dict, new: dict) -> dict:
        out = {k: new[k] for k in old if k in new and (new[k] is not None or old[k] is None)}
        out.update({k: v for k, v in new.items() if k not in out and (v is not None or k in old)})
        return out

    merged = ordered(local, remote)
    lg, rg = local.get("graph") or {}, remote.get("graph") or {}
    r_nodes = {n["node_id"]: n for n in rg.get("nodes") or []}
    nodes = [ordered(n, r_nodes.pop(n["node_id"])) for n in lg.get("nodes") or [] if n.get("node_id") in r_nodes]
    nodes += list(r_nodes.values())
    key = lambda e: (e.get("src_node_id"), e.get("dst_node_id"))  # noqa: E731
    r_edges = {key(e): e for e in rg.get("edges") or []}
    edges = [ordered(e, r_edges.pop(key(e))) for e in lg.get("edges") or [] if key(e) in r_edges]
    edges += list(r_edges.values())
    graph = {**lg, "nodes": nodes, "edges": edges}
    merged["graph"] = {k: graph[k] for k in list(lg) + [k for k in graph if k not in lg]}
    return merged


def _same_design(v2, build: dict, graph: dict, settings: dict) -> bool:
    """True when ``build`` holds the design the local case makes, though its design hash moved on.

    Opening a build on the page can save it again (e.g. switching guide/expert view), and the browser writes
    40000.0 back as 40000, which changes the hash without changing a value. The server's dry run of the local
    case gives the design it would store; Python's ``==`` treats 40000.0 and 40000 as the same number."""
    online = build.get("state")
    if not isinstance(online, dict):
        return False
    try:
        fresh = v2.create_study_build(graph=graph, study=settings, dry_run=True).get("state")
    except requests.HTTPError:
        return False
    if not isinstance(fresh, dict):
        return False
    design = lambda st: {k: v for k, v in st.items() if k not in VOLATILE}
    return design(online) == design(fresh)


def provenance_changes(build: dict | None, client: dict) -> dict:
    """``{key: (on the build, now)}`` for provenance the build records differently from the local checkout.

    A key the build lacks counts only for ``git_commit``, so a server that does not store the newer keys is
    not updated on every push."""
    online = (build or {}).get("client") or {}
    return {k: (online.get(k), client[k]) for k in PROVENANCE
            if k in client and (k in online or k == "git_commit") and online.get(k) != client[k]}


# ── Status ────────────────────────────────────────────────────────────────────

@dataclass
class Status:
    state: str
    case: str
    target: str
    local_hash: str
    link: dict | None = None
    build: dict | None = None                  # the server's summary of the linked build
    actions: list[str] = field(default_factory=list)
    message: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def target_of(api) -> str:
    v2 = getattr(api, "v2", api)
    return f"dev:{v2._dev_host_port}" if getattr(v2, "_dev", False) else "prod"


def check(api, case: str | Path, study: str | Path | None = None) -> Status:
    """Where the local case stands against its build on the server ``api`` points at."""
    v2 = getattr(api, "v2", api)
    case = Path(case)
    graph, settings = load_case(case, study)
    lhash, target = source_hash(graph, settings), target_of(api)
    link = read_link(case, target)
    st = Status("unlinked", str(case), target, lhash, link)
    if not link:
        st.actions, st.message = ["push", "publish"], "not on the platform yet"
        return st
    try:
        st.build = v2.get_study_build(link["build_id"])
    except requests.HTTPError as exc:
        if exc.response is not None and exc.response.status_code == 404:
            st.state, st.actions = "missing", ["push", "publish", "unlink"]
            st.message = f"build {link['build_id']} no longer exists on {target}"
            return st
        raise
    lib = library.is_library(graph)   # a library file is compared with the library form last written
    local_changed = lhash != link.get("library_hash" if lib else "source_hash")
    online_changed = st.build["design_hash"] != link.get("design_hash")
    draft = st.build["status"] == "draft"
    where = f"build {st.build['id']} ({st.build['status']})"
    if local_changed and online_changed:
        st.state, st.actions = "diverged", ["fork", "pull"] + (["overwrite"] if draft else [])
        st.message = f"both the local case and {where} changed since they last agreed"
    elif local_changed:
        st.state, st.actions = "local_ahead", ["push", "publish"] if draft else ["fork"]
        st.message = f"the local case is ahead of {where}" + ("" if draft else "; a published build cannot change")
    elif online_changed and (lib or not _same_design(v2, st.build, graph, settings)):
        st.state, st.actions = "online_ahead", ["pull"]
        st.message = f"{where} is ahead of the local case (changed on the platform)"
    else:
        st.state, st.actions = "in_sync", ["publish"] if draft else []
        st.message = f"in step with {where}"
    return st


# ── Operations ────────────────────────────────────────────────────────────────

def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _entry(build: dict, lhash: str, history: list | None = None) -> dict:
    """The link to ``build``: its id, status, hashes, revision tag and relations (``revision_of``, ``forked_from``
    at ``forked_from_revision``, as the server gives them), and when it was synced."""
    entry = {"build_id": build["id"], "status": build["status"], "source_hash": lhash, "design_hash": build["design_hash"],
             "edit_url": (build.get("urls") or {}).get("edit"), "synced_at": _now()}
    for key in ("revision", "revision_of", "forked_from", "forked_from_revision"):
        if build.get(key) is not None:
            entry[key] = build[key]
    if build.get("analysis"):
        entry["study_url"] = build["analysis"]["url"]
    if history:
        entry["history"] = history
    return entry


def _prepare(v2, case: Path, graph: dict, overrides: str | None, ask) -> library.Plan | None:
    """The library plan of a library-form case (the verbose graph to send), or None for a verbose case."""
    if not library.is_library(graph):
        return None
    return library.plan(v2, case, graph, ask=ask, policy=overrides)


def _write_library(v2, case: str | Path, build_id: int, settings: dict) -> tuple[Path, dict, str]:
    """Write the build's library form to ``<name>.library.json`` (laid out like the file there, else like the
    case, each node's ``library`` name in its config's place) and pin its names in ``<name>.library.lock.json``;
    returns (path, the server's answer, the file's source hash)."""
    case = Path(case)
    out = v2.get_study_build_library(build_id)
    path = library.library_path(case)
    layout = path if path.is_file() else case
    try:
        local = json.loads(layout.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        local = out["graph"]
    graph = merge_graph(link_slots(local, out["graph"]), out["graph"])
    _write_json(path, graph)
    library.write_lock(case, target_of(v2), out.get("refs"))
    return path, out, source_hash(graph, settings)


def _after_library_send(v2, case: Path, build: dict, settings: dict, plan: library.Plan, entry: dict) -> dict:
    """After a library-form case was sent: rewrite the library file clean (linked to any new record) and point
    the link at the verbose form sent. Returns what to report under ``library``."""
    path, out, lhash = _write_library(v2, case, build["id"], settings)
    entry["source_hash"] = source_hash(plan.graph, settings)
    entry["library_hash"] = lhash
    return {"path": str(path), "messages": plan.messages, "refs": out.get("refs") or []}


def push(api, case: str | Path, study: str | Path | None = None, publish: bool = False,
         overwrite: bool = False, tool: str = "prisma_api", tool_version: str | None = None,
         material_reader=None, equipment_resolver=None, overrides: str | None = None,
         ask=library.ask_terminal) -> dict:
    """Create the draft (unlinked/missing) or update it (local ahead / in sync), then publish if asked.

    Raises SyncError when the status needs another action (pull or fork); ``overwrite`` replaces a draft that
    changed online with the local case. The case's materials go with it (``materials_of`` with
    ``material_reader``), and its process nodes (``equipment_of`` with ``equipment_resolver``). A library-form
    case is expanded first (``library.plan``: ``overrides`` 'accept'/'reject' answers what ``ask`` would be asked)
    and rewritten clean after. Returns the new link entry, with ``materials`` and ``equipment`` as the server
    stored them when sent, and ``library`` (the file, messages, links) for a library-form case."""
    v2 = getattr(api, "v2", api)
    case = Path(case)
    st = check(api, case, study)
    graph, settings = load_case(case, study)
    plan = _prepare(v2, case, graph, overrides, ask)
    graph = plan.graph if plan else graph
    derived = plan.derived if plan else None
    client = _client_info(case, graph, st.local_hash, tool, tool_version)
    materials = {**_with_materials(graph, material_reader, derived),
                 **_with_equipment(graph, equipment_resolver, derived)}
    history = (st.link or {}).get("history")
    if st.state in ("unlinked", "missing"):
        if st.state == "missing":
            history = (history or []) + [st.link["build_id"]]
        build = v2.create_study_build(graph=graph, study=settings, client=client, **materials)
    elif st.state in ("local_ahead", "in_sync") and st.build["status"] == "draft" or st.state == "diverged" and overwrite:
        if st.build["status"] != "draft":
            raise SyncError(f"build {st.build['id']} is {st.build['status']}: fork instead")
        if st.state == "in_sync" and not provenance_changes(st.build, client):
            build = st.build                    # nothing to send; the link takes the build's current hash
        elif st.state == "in_sync":             # same design, newer checkout: the build's provenance is refreshed
            build = v2.update_study_build(st.build["id"], st.build["design_hash"], graph=graph, study=settings,
                                          client=client, **materials)
        else:
            base = st.build["design_hash"] if overwrite else st.link["design_hash"]
            build = v2.update_study_build(st.build["id"], base, graph=graph, study=settings, client=client,
                                          **materials)
    else:
        raise SyncError(f"{st.message}: {' / '.join(st.actions) or 'nothing to push'}")
    stored = {k: build[k] for k in ("materials", "equipment") if build.get(k) is not None}
    if publish and build["status"] == "draft":
        if build.get("fixes"):
            write_link(case, st.target, _entry(build, st.local_hash, history))
            raise SyncError(f"draft {build['id']} saved but not published: {build['fixes'][0]}")
        build = v2.publish_study_build(build["id"], build["design_hash"])
    entry = _entry(build, st.local_hash, history)
    lib = _after_library_send(v2, case, build, settings, plan, entry) if plan else None
    write_link(case, st.target, entry)
    return {**entry, **stored, **({"library": lib} if lib else {})}


def pull(api, case: str | Path, study: str | Path | None = None, allow_placeholders: bool = False,
         force: bool = False) -> dict:
    """Write the build's design into the local case (and study sidecar). Refuses when the local case changed
    since the last sync unless ``force``, and when the build has nodes with no platform model unless
    ``allow_placeholders``. Returns the new link entry."""
    v2 = getattr(api, "v2", api)
    case = Path(case)
    st = check(api, case, study)
    if st.state in ("unlinked", "missing"):
        raise SyncError(st.message)
    if st.state in ("local_ahead", "diverged") and not force:
        raise SyncError(f"{st.message}: pulling would discard the local changes (force to do so, or fork)")
    local_doc, _ = load_case(case, study)
    lib = library.is_library(local_doc)
    out = v2.get_study_build_library(st.build["id"]) if lib else v2.get_study_build_graph(st.build["id"])
    if out.get("placeholders") and not allow_placeholders:
        raise SyncError(f"the build has nodes with no platform model yet ({', '.join(out['placeholders'])}); "
                        "the local runner cannot run them")
    local, _ = load_case(case, study)
    graph = merge_graph(link_slots(local, out["graph"]) if lib else local, out["graph"])
    if lib:
        library.write_lock(case, st.target, out.get("refs"))
    spath = Path(study) if study else study_path_for(case) or case.with_name(case.stem + ".study.yaml")
    settings = _online_settings(out, spath)
    _write_json(case, graph)
    _write_study(spath, settings)
    graph, settings = load_case(case, spath)
    build = {**st.build, "design_hash": out["design_hash"]}
    if lib:   # the verbose case keeps its hash; the library file's is recorded next to it
        entry = {**_entry(build, st.link.get("source_hash"), st.link.get("history")),
                 "library_hash": source_hash(graph, settings)}
    else:
        entry = _entry(build, source_hash(graph, settings), st.link.get("history"))
    write_link(case, st.target, entry)
    return entry


def _online_settings(out: dict, spath: Path) -> dict:
    """The build's study settings, with the local-only keys (system graphs, as written) of ``spath``."""
    raw = {}
    if spath.is_file():
        import yaml
        raw = (json.loads(spath.read_text(encoding="utf-8")) if spath.suffix == ".json"
               else yaml.safe_load(spath.read_text(encoding="utf-8"))) or {}
    settings = {k: raw[k] for k in ("systems", "system_name") if k in raw}
    settings.update({k: v for k, v in (out.get("study") or {}).items() if v not in (None, "", [], {})})
    return settings


def _write_study(spath: Path, settings: dict) -> None:
    if spath.suffix == ".json":
        spath.write_text(json.dumps(settings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    else:
        import yaml
        spath.write_text(yaml.safe_dump(settings, sort_keys=False, allow_unicode=True), encoding="utf-8")


def touch(api, case: str | Path, study: str | Path | None = None) -> dict:
    """Record that the case was found in step with its build: the link's ``synced_at`` (and the build's status,
    revision and design hash) updated, nothing sent. Raises SyncError when the case is not in step."""
    st = check(api, case, study)
    if st.state != "in_sync":
        raise SyncError(f"{st.message}: not in step")
    entry = {**st.link, "status": st.build["status"], "design_hash": st.build["design_hash"], "synced_at": _now()}
    for key in ("revision", "revision_of", "forked_from", "forked_from_revision"):
        if st.build.get(key) is not None:
            entry[key] = st.build[key]
    write_link(case, st.target, entry)
    return entry


def revise(api, case: str | Path, study: str | Path | None = None, base_hash: str | None = None,
           publish: bool = False, tool: str = "prisma_api", tool_version: str | None = None,
           material_reader=None, equipment_resolver=None, overrides: str | None = None,
           ask=library.ask_terminal) -> dict:
    """Send the local case as the next revision of its build (the revision tag goes up by one).

    A draft is updated in place, replacing what it holds online (``base_hash``: the design hash the caller
    showed the user, so a build that changed again since is refused; default the build's current one). A build
    that cannot change (published) is revised into a new draft, ``revision_of`` it; the link moves to it and the
    old build joins its ``history``. An unlinked case is pushed (revision 1); one in step is left as it is.
    Materials, equipment and library forms as for ``push``. Returns the new link entry."""
    v2 = getattr(api, "v2", api)
    case = Path(case)
    st = check(api, case, study)
    if st.state in ("unlinked", "missing", "in_sync"):
        return push(api, case, study, publish=publish, tool=tool, tool_version=tool_version,
                    material_reader=material_reader, equipment_resolver=equipment_resolver,
                    overrides=overrides, ask=ask)
    graph, settings = load_case(case, study)
    plan = _prepare(v2, case, graph, overrides, ask)
    graph = plan.graph if plan else graph
    derived = plan.derived if plan else None
    body = {"graph": graph, "study": settings, "client": _client_info(case, graph, st.local_hash, tool, tool_version),
            **_with_materials(graph, material_reader, derived), **_with_equipment(graph, equipment_resolver, derived)}
    history = st.link.get("history")
    if st.build["status"] == "draft":
        build = v2.update_study_build(st.build["id"], base_hash or st.build["design_hash"], **body)
    else:
        build = v2.revise_study_build(st.build["id"], **body)
        history = (history or []) + [st.build["id"]]
    stored = {k: build[k] for k in ("materials", "equipment") if build.get(k) is not None}
    if publish and build["status"] == "draft":
        if build.get("fixes"):
            write_link(case, st.target, _entry(build, st.local_hash, history))
            raise SyncError(f"revision {build.get('revision')} of build {build['id']} saved but not published: "
                            f"{build['fixes'][0]}")
        build = v2.publish_study_build(build["id"], build["design_hash"])
    entry = _entry(build, st.local_hash, history)
    lib = _after_library_send(v2, case, build, settings, plan, entry) if plan else None
    write_link(case, st.target, entry)
    return {**entry, **stored, **({"library": lib} if lib else {})}


def fork_to_local(api, case: str | Path, name: str, study: str | Path | None = None, tool: str = "prisma_api",
                  tool_version: str | None = None, material_reader=None, equipment_resolver=None) -> dict:
    """Bring the linked build down as a new case: ``<cases>/<name>/<name>.json`` (and its study settings) next
    to the case's folder, laid out like the case, its ``template_id`` ``name``. On the server it becomes a new
    draft ``forked_from`` the build (at its revision), and the new case links to it. The case and its build
    are left as they are. Returns the new case's link entry, with ``path``."""
    v2 = getattr(api, "v2", api)
    case = Path(case)
    if not name or not name.isascii() or not name.replace("_", "").isalnum():
        raise SyncError(f"{name!r} is not a case name (letters, digits and underscores)")
    st = check(api, case, study)
    if st.state in ("unlinked", "missing"):
        raise SyncError(f"{st.message}: nothing to fork from")
    new_case = case.parent.parent / name / f"{name}.json"
    if new_case.parent.exists():
        raise SyncError(f"{new_case.parent} exists: choose another name")
    out = v2.get_study_build_graph(st.build["id"])
    local, _ = load_case(case, study)
    graph = merge_graph(out["graph"] if library.is_library(local) else local, out["graph"])
    if "template_id" in graph:
        graph["template_id"] = name
    spath = Path(study) if study else study_path_for(case) or case.with_name(case.stem + ".study.yaml")
    settings = _online_settings(out, spath)
    new_case.parent.mkdir(parents=True)
    _write_json(new_case, graph)
    _write_study(new_case.with_name(f"{name}.study.json" if spath.suffix == ".json" else f"{name}.study.yaml"), settings)
    graph, settings = load_case(new_case)
    lhash = source_hash(graph, settings)
    build = v2.fork_study_build(st.build["id"], graph=graph, study=settings,
                                client=_client_info(new_case, graph, lhash, tool, tool_version),
                                **_with_materials(graph, material_reader), **_with_equipment(graph, equipment_resolver))
    stored = {k: build[k] for k in ("materials", "equipment") if build.get(k) is not None}
    entry = _entry(build, lhash, [st.build["id"]])
    write_link(new_case, st.target, entry)
    return {**entry, **stored, "path": str(new_case)}


_MISSING = object()


def _item_key(item):
    if isinstance(item, dict) and "node_id" in item:
        return ("node", item["node_id"])
    if isinstance(item, dict) and "src_node_id" in item:
        return ("edge", item.get("src_node_id"), item.get("dst_node_id"), item.get("stream_id"))
    return None


def _keyed(value):
    """A list of nodes or edges as ``{key: item}`` (None for any other value)."""
    if not isinstance(value, list) or not all(_item_key(x) for x in value):
        return None
    out = {_item_key(x): x for x in value}
    return out if len(out) == len(value) else None


def _like(value, layout):
    """``value`` with the key order (and node/edge order) of ``layout`` where the two have the same keys."""
    if isinstance(value, dict) and isinstance(layout, dict):
        return {k: _like(value[k], layout.get(k)) for k in [k for k in layout if k in value] + [k for k in value if k not in layout]}
    kv, kl = _keyed(value), _keyed(layout)
    if kv is not None and kl is not None:
        return [_like(kv[k], kl.get(k)) for k in [k for k in kl if k in kv] + [k for k in kv if k not in kl]]
    return value


def _same3(a, b) -> bool:
    return a is b if a is _MISSING or b is _MISSING else library.same(a, b)


def merge3(base, local, online, prefer: str | None = None, path: str = "") -> tuple[Any, list[dict]]:
    """Three-way merge of two edits of one document: ``base`` (as both last agreed, e.g. the verbose form the
    last sync wrote), ``local`` and ``online``. A value one side changed takes that side's value; one both
    changed the same way is kept. Objects merge key by key, node and edge lists item by item (by ``node_id``,
    by source, target and stream), other values whole. Where both sides changed a value differently, the
    conflict is listed (``{path, base, local, online}``) and ``prefer`` ('local' or 'online') says which
    side's value is taken (default local). The result keeps local's key and node order. Returns (merged
    document, conflicts)."""
    if _same3(local, online):
        return local, []
    if _same3(base, local):
        return (online if local is _MISSING or online is _MISSING else _like(online, local)), []
    if _same3(base, online):
        return local, []
    if isinstance(local, dict) and isinstance(online, dict):
        b = base if isinstance(base, dict) else {}
        out, conflicts = {}, []
        for k in list(local) + [k for k in online if k not in local]:
            v, c = merge3(b.get(k, _MISSING), local.get(k, _MISSING), online.get(k, _MISSING), prefer,
                          f"{path}.{k}" if path else str(k))
            conflicts += c
            if v is not _MISSING:
                out[k] = v
        return out, conflicts
    kl, ko = _keyed(local), _keyed(online)
    if kl is not None and ko is not None:
        kb, items, conflicts = _keyed(base) or {}, [], []
        for k in list(kl) + [k for k in ko if k not in kl]:
            label = k[1] if k[0] == "node" else f"{k[1]}->{k[2]}:{k[3]}"
            v, c = merge3(kb.get(k, _MISSING), kl.get(k, _MISSING), ko.get(k, _MISSING), prefer, f"{path}[{label}]")
            conflicts += c
            if v is not _MISSING:
                items.append(v)
        return items, conflicts
    taken = local if prefer != "online" else online if _MISSING in (local, online) else _like(online, local)
    shown = {side: "(missing)" if v is _MISSING else v for side, v in (("base", base), ("local", local), ("online", online))}
    return taken, [{"path": path, **shown}]


def fork(api, case: str | Path, study: str | Path | None = None, name: str | None = None,
         publish: bool = False, tool: str = "prisma_api", tool_version: str | None = None,
         material_reader=None, equipment_resolver=None, overrides: str | None = None,
         ask=library.ask_terminal) -> dict:
    """A new draft from the local case, forked from the linked build (kept as it is); the link moves to it.
    The case's materials and process nodes go with it, and a library-form case is expanded, as for ``push``."""
    v2 = getattr(api, "v2", api)
    case = Path(case)
    st = check(api, case, study)
    if st.state in ("unlinked", "missing"):
        raise SyncError(f"{st.message}: nothing to fork from (push instead)")
    graph, settings = load_case(case, study)
    plan = _prepare(v2, case, graph, overrides, ask)
    graph = plan.graph if plan else graph
    derived = plan.derived if plan else None
    build = v2.fork_study_build(st.build["id"], name=name, graph=graph, study=settings,
                                client=_client_info(case, graph, st.local_hash, tool, tool_version),
                                **_with_materials(graph, material_reader, derived),
                                **_with_equipment(graph, equipment_resolver, derived))
    stored = {k: build[k] for k in ("materials", "equipment") if build.get(k) is not None}
    history = (st.link.get("history") or []) + [st.build["id"]]
    if publish:
        if build.get("fixes"):
            write_link(case, st.target, _entry(build, st.local_hash, history))
            raise SyncError(f"fork {build['id']} saved but not published: {build['fixes'][0]}")
        build = v2.publish_study_build(build["id"], build["design_hash"])
    entry = _entry(build, st.local_hash, history)
    lib = _after_library_send(v2, case, build, settings, plan, entry) if plan else None
    write_link(case, st.target, entry)
    return {**entry, **stored, **({"library": lib} if lib else {})}


def library_form(api, case: str | Path, study: str | Path | None = None) -> dict:
    """Write the linked build's library form to ``<name>.library.json`` next to the case; returns
    ``{"path", "build_id", "refs"}`` (``refs``: the links, with ``history`` for derived records)."""
    v2 = getattr(api, "v2", api)
    case = Path(case)
    target = target_of(api)
    link_entry = read_link(case, target)
    if not link_entry:
        raise SyncError(f"{case} is not linked on {target}: push it first")
    _, settings = load_case(case, study)
    path, out, lhash = _write_library(v2, case, link_entry["build_id"], settings)
    if out.get("design_hash") == link_entry.get("design_hash"):   # written from the build the link agrees with
        write_link(case, target, {**link_entry, "library_hash": lhash})
    return {"path": str(path), "build_id": link_entry["build_id"], "refs": out.get("refs") or []}


def round_trip_forms(api, case: str | Path, study: str | Path | None = None) -> dict:
    """Write the linked build's two forms next to the case: ``<name>.verbose.json`` (the build's design, every
    value written out, laid out like the case) and ``<name>.library.json`` (``library_form``). The case file is
    not touched. Returns ``{"verbose", "library", "build_id", "refs"}``."""
    v2 = getattr(api, "v2", api)
    case = Path(case)
    link_entry = read_link(case, target_of(api))
    if not link_entry:
        raise SyncError(f"{case} is not linked on {target_of(api)}: push it first")
    out = v2.get_study_build_graph(link_entry["build_id"])
    local, _ = load_case(case, study)
    vpath = library.verbose_path(case)
    _write_json(vpath, merge_graph(local, out["graph"]))
    lib = library_form(api, case, study)
    return {"verbose": str(vpath), "library": lib["path"], "build_id": link_entry["build_id"], "refs": lib["refs"]}


# ── Automatic round trip ──────────────────────────────────────────────────────

AUTO_ENV = "PRISMA_CASE_AUTOSYNC"
_OFF = ("0", "off", "false", "no", "none")


class AutoSyncWarning(UserWarning):
    """``auto_sync`` could not send a case or write its forms; the caller's work goes on."""


_auto_done: dict[tuple, dict] = {}   # (case, server, content hash) -> result: one round trip per content per process


def auto_target() -> str | None:
    """``"dev"``, ``"prod"`` or None (off): ``PRISMA_CASE_AUTOSYNC`` when it names one, else the server the
    config's ``dev`` flag names. Raises SyncError when there is no config (nothing is prompted for)."""
    raw = os.getenv(AUTO_ENV, "on").strip().lower()
    if raw in _OFF:
        return None
    if raw in ("dev", "prod"):
        return raw
    from .config import config_from_env, load_config
    cfg = load_config() or config_from_env()
    if cfg is None:
        raise SyncError("no prisma_api config or PRISMA_API_KEY (set one up, or set PRISMA_CASE_AUTOSYNC=off)")
    return "dev" if cfg.get("dev") else "prod"


def round_trip(api, case: str | Path, study: str | Path | None = None, tool: str = "prisma_api",
               tool_version: str | None = None, material_reader=None, equipment_resolver=None) -> dict:
    """Send the case as its state on the server asks, then write both forms (``round_trip_forms``).

    Not there yet, or ahead of its draft: ``push`` (creates or updates the draft); ahead of a published build:
    ``fork`` (a new draft, the link moves to it); in step: nothing is sent. Raises SyncError for a case that
    changed online (pull or fork it first), and library.DecisionNeeded for a library form whose added values
    need the user's answer (nothing is asked here). Returns ``{"action", "build_id", "edit_url", "verbose",
    "library", "refs"}`` (plus ``materials``/``equipment`` when sent)."""
    st = check(api, case, study)
    kw = {"tool": tool, "tool_version": tool_version, "material_reader": material_reader,
          "equipment_resolver": equipment_resolver, "ask": None}
    if st.state in ("unlinked", "missing") or st.state == "local_ahead" and st.build["status"] == "draft":
        entry, action = push(api, case, study, **kw), "pushed"
    elif st.state == "local_ahead":
        entry, action = fork(api, case, study, **kw), "forked"
    elif st.state == "in_sync":
        entry, action = st.link, "in step"
    else:
        raise SyncError(f"{st.message}; not sent (see prisma-case status {case})")
    stored = {k: entry[k] for k in ("materials", "equipment") if k in entry}
    return {"action": action, "build_id": entry["build_id"], "edit_url": entry.get("edit_url"),
            **stored, **round_trip_forms(api, case, study)}


def auto_sync(case: str | Path, study: str | Path | None = None, *, api=None, tool: str = "prisma_api",
              tool_version: str | None = None, material_reader=None, equipment_resolver=None) -> dict | None:
    """Send the case to the platform and write its verbose and library forms next to it, without raising.

    ``round_trip`` on the server ``auto_target`` names. A case that changed online is not sent: that is a
    warning, as is any other failure (no config, no network, a key outside the case-study-builder team). Runs once per case content per process; off with
    ``PRISMA_CASE_AUTOSYNC=off``. ``<name>.library.json``/``.verbose.json`` files are forms, never sent here.
    Returns ``round_trip``'s answer with ``server``, or None."""
    case = Path(case)
    try:
        if library.is_form(case):
            return None
        server = auto_target()
        if server is None:
            return None
        graph, settings = load_case(case, study)
        key = (str(case.resolve()), server, source_hash(graph, settings))
        if key in _auto_done:
            return _auto_done[key]
        if api is None:
            with contextlib.redirect_stdout(io.StringIO()):   # init announces the server; stay quiet
                from . import init
                api = init(local_dev=server == "dev")
        out = {**round_trip(api, case, study, tool, tool_version, material_reader, equipment_resolver),
               "server": server}
        _auto_done[key] = out
        return out
    except Exception as exc:  # noqa: BLE001 -- never stops the caller: one warning
        warnings.warn(f"prisma-case auto-sync of {case.name} skipped: {exc}", AutoSyncWarning, stacklevel=2)
        return None


def link(api, case: str | Path, build_id: int) -> dict:
    """Link the case to an existing build (e.g. drawn on the page). The local case then counts as changed:
    status shows what differs, and push/pull/fork resolve it."""
    v2 = getattr(api, "v2", api)
    build = v2.get_study_build(build_id)
    entry = {**_entry(build, ""), "source_hash": None}
    write_link(case, target_of(api), entry)
    return entry


def install_skill(folder: str | Path = ".", force: bool = False) -> Path:
    """Copy the Claude Code skill ``/prisma-case`` into ``<folder>/.claude/skills/prisma-case/``."""
    dest = Path(folder) / ".claude" / "skills" / "prisma-case"
    if (dest / "SKILL.md").exists() and not force:
        raise FileExistsError(f"{dest / 'SKILL.md'} exists; pass force=True (--force) to replace it")
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "SKILL.md").write_text((DOCS / "SKILL.md").read_text(encoding="utf-8"), encoding="utf-8")
    return dest


# ── Command line ──────────────────────────────────────────────────────────────

_CHOICE_HELP = {
    "push": "send the local case to the draft", "publish": "send the local case and publish the v2 study",
    "fork": "send the local case as a new draft forked from the build (the build stays as it is)",
    "pull": "replace the local case with the build's design", "overwrite": "replace the draft's design with the local case",
    "unlink": "forget the link", "abort": "do nothing",
}


def _ask(st: Status, choices: list[str], args) -> str:
    """The action to take: --on-conflict when it applies, else a prompt in a terminal, else 'abort' (exit 2)."""
    if args.on_conflict and args.on_conflict in choices:
        return args.on_conflict
    if args.yes and len(choices) == 1:
        return choices[0]
    if not sys.stdin.isatty():
        return "abort"
    print(f"{st.case} [{st.target}]: {st.message}.")
    for i, c in enumerate(choices + ["abort"], 1):
        print(f"  {i}. {c:<9} {_CHOICE_HELP.get(c, '')}")
    ans = input("Choose: ").strip().lower()
    opts = choices + ["abort"]
    return opts[int(ans) - 1] if ans.isdigit() and 0 < int(ans) <= len(opts) else ans if ans in opts else "abort"


def _confirm(question: str, args) -> bool:
    if args.yes:
        return True
    if not sys.stdin.isatty():
        return False
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def _print_entry(verb: str, entry: dict, args) -> None:
    if args.json:
        print(json.dumps({"done": verb, **entry}, indent=2))
        return
    print(f"{verb}: build {entry['build_id']} ({entry['status']})")
    for key in ("edit_url", "study_url"):
        if entry.get(key):
            print(f"  {key.replace('_', ' ')}: {entry[key]}")
    for m in entry.get("materials") or []:
        record = (f"record {m['record']}" + (" (new)" if m.get("record_created") else "")) if m.get("record") \
            else "named only"
        print(f"  material {m['name']} ({m['node_id']}): {record}" + (f", MOF {m['mof']}" if m.get("mof") else ""))
    for e in entry.get("equipment") or []:
        what = e.get("class") or ("lumps " + ", ".join(e["lumped_classes"]) if e.get("lumped_classes") else "no class")
        record = f"record {e['record']}" + (" (new)" if e.get("record_created") else "")
        print(f"  equipment {e['tag']}: {what}, {record}" + (", resolved" if e.get("resolved") else "")
              + (f", Equipment {e['legacy_equipment']}" if e.get("legacy_equipment") else ""))
    for item in (entry.get("materials") or []) + (entry.get("equipment") or []):
        if item.get("story"):
            print(f"    {item.get('name') or item.get('tag')}: {item['story']}")
    lib = entry.get("library")
    if lib:
        for line in lib.get("messages") or []:
            print(f"  library: {line}")
        print(f"  library form: {lib['path']} ({len(lib.get('refs') or [])} links)")
        for line in library.history_lines(lib.get("refs")):
            print(line)


def main(argv: list[str] | None = None, tool: str = "prisma_api", tool_version: str | None = None,
         material_reader=None, equipment_resolver=None) -> int:
    """The prisma-case command. ``tool`` names the caller in the build's provenance (e.g. "prisma-v2") and
    ``tool_version`` its installed version; the case's repo, commit and release tag are read from its git checkout.
    ``material_reader`` reads the data of a material block that names a store (see ``materials_of``);
    ``equipment_resolver`` resolves a process node's references to other nodes' configs (see ``equipment_of``)."""
    parser = argparse.ArgumentParser(prog="prisma-case", description=__doc__.strip().split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    def server(p):
        g = p.add_mutually_exclusive_group(required=True)
        g.add_argument("--dev", action="store_true", help="Local dev server (localhost:<dev_host_port>, dev_api_key)")
        g.add_argument("--prod", action="store_true", help="Production (prisma-platform.org)")
        p.add_argument("--json", action="store_true", help="Machine-readable output")

    def case_args(p):
        p.add_argument("case", help="The case's process-graph JSON, e.g. cases/dac_min/dac_min.json")
        p.add_argument("--study", help="Study settings file (default: <case>.study.yaml|json next to it)")
        server(p)

    p = sub.add_parser("status", help="Is the local case ahead of, behind or in step with its build?")
    case_args(p)
    for name, text in [("push", "Send the case to its draft (creates one if needed)"),
                       ("publish", "Send the case and publish the v2 study")]:
        p = sub.add_parser(name, help=text)
        case_args(p)
        p.add_argument("--yes", action="store_true", help="Do not ask before writing")
        p.add_argument("--on-conflict", choices=["fork", "pull", "overwrite", "abort"],
                       help="What to do when the build changed online or is published (default: ask)")
        p.add_argument("--name", help="Study name for a fork")
        p.add_argument("--dry-run", action="store_true",
                       help="Show the design the server would make, its checks and the sync state; write nothing")
        p.add_argument("--overrides", choices=["accept", "reject"],
                       help="A library-form case: answer for values its links add that no saved answer covers "
                            "(accept: new records derived from the linked ones; reject: leave them out)")
    p = sub.add_parser("pull", help="Write the build's design into the local case")
    case_args(p)
    p.add_argument("--yes", action="store_true")
    p.add_argument("--force", action="store_true", help="Discard local changes made since the last sync")
    p.add_argument("--allow-placeholders", action="store_true", help="Pull nodes that have no platform model yet")
    p = sub.add_parser("fork", help="Send the local case as a new draft forked from its build")
    case_args(p)
    p.add_argument("--name", help="Study name (default '<name> rN')")
    p.add_argument("--publish", action="store_true", help="Publish the fork too")
    p.add_argument("--yes", action="store_true")
    p.add_argument("--overrides", choices=["accept", "reject"],
                   help="A library-form case: answer for values its links add (see push)")
    p = sub.add_parser("library", help="Write the linked build's library form to <name>.library.json")
    case_args(p)
    p = sub.add_parser("roundtrip", help="Send the case if it changed, then write <name>.verbose.json and "
                                         "<name>.library.json from its build")
    case_args(p)
    p = sub.add_parser("link", help="Link the case to an existing build")
    case_args(p)
    p.add_argument("build_id", type=int)
    p = sub.add_parser("unlink", help="Forget the link to the build on this server")
    case_args(p)
    p = sub.add_parser("list", help="Builds on the server (optionally for one case id)")
    server(p)
    p.add_argument("--case-id")
    p.add_argument("--status", choices=["draft", "published", "abandoned"])
    p = sub.add_parser("catalogue", help="Node catalogue and study choices the builder accepts")
    server(p)
    p = sub.add_parser("install-skill", help="Install the /prisma-case Claude Code skill into a folder")
    p.add_argument("folder", nargs="?", default=".")
    p.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)

    if args.command == "install-skill":
        try:
            print(f"installed {install_skill(args.folder, args.force) / 'SKILL.md'}")
        except FileExistsError as exc:
            print(exc, file=sys.stderr)
            return 1
        return 0

    from . import init
    api = init(local_dev=args.dev)
    v2 = api.v2
    v2.set_return_format("json")
    from .prisma_api_v2 import PrismaConflictError
    try:
        if args.command == "list":
            out = v2.list_study_builds(status=args.status, case_id=args.case_id)
            if args.json:
                print(json.dumps(out, indent=2))
            else:
                for b in out["records"]:
                    case_id = (b.get("client") or {}).get("case_id") or "-"
                    print(f"{b['id']:>6}  {b['status']:<10} {case_id:<24} {b['title']}")
            return 0
        if args.command == "catalogue":
            out = v2.study_build_catalogue()
            if args.json:
                print(json.dumps(out, indent=2, ensure_ascii=False))
            else:
                for c in out["catalogue"]:
                    print(f"{c['id']:<22} {c['group']:<12} {c['model_path'] or '(no model yet)'}")
            return 0
        if args.command == "unlink":
            write_link(args.case, target_of(api), None)
            print(f"unlinked {args.case} from {target_of(api)}")
            return 0
        if args.command == "link":
            _print_entry("linked", link(api, args.case, args.build_id), args)
            return 0

        if args.command == "library":
            out = library_form(api, args.case, args.study)
            if args.json:
                print(json.dumps(out, indent=2, ensure_ascii=False))
            else:
                print(f"library form of build {out['build_id']}: {out['path']} ({len(out['refs'])} links)")
                for line in library.history_lines(out["refs"]):
                    print(line)
            return 0

        if args.command == "roundtrip":
            out = round_trip(api, args.case, args.study, tool, tool_version, material_reader, equipment_resolver)
            if args.json:
                print(json.dumps(out, indent=2, ensure_ascii=False))
            else:
                print(f"{out['action']}: build {out['build_id']}" + (f"\n  edit url: {out['edit_url']}" if out.get("edit_url") else ""))
                print(f"  verbose form: {out['verbose']}\n  library form: {out['library']} ({len(out['refs'])} links)")
                for line in library.history_lines(out["refs"]):
                    print(line)
            return 0

        st = check(api, args.case, args.study)
        if args.command == "status":
            if args.json:
                print(json.dumps(st.to_dict(), indent=2))
            else:
                print(f"{st.state}: {st.message}")
                if st.actions:
                    print(f"  next: {' / '.join(st.actions)}")
            return 0 if st.state == "in_sync" else 2 if st.state == "diverged" else 0

        if args.command in ("push", "publish"):
            publish = args.command == "publish"
            if args.dry_run:
                graph, settings = load_case(args.case, args.study)
                plan = library.plan(v2, args.case, graph, ask=None, policy=args.overrides or "reject", save=False) \
                    if library.is_library(graph) else None
                for line in (plan.messages if plan else []):
                    print(f"  library: {line}")
                graph = plan.graph if plan else graph
                out = v2.create_study_build(graph=graph, study=settings, dry_run=True)
                report = {"status": st.to_dict(), "fixes": out["fixes"], "warns": out["warns"],
                          "design": {k: out["state"][k] for k in ("name", "desc", "locs", "time", "scen", "tea", "lca", "kpis")},
                          "nodes": [n["u"] for n in out["state"]["placed"]], "systems": [y["name"] for y in out["state"]["systems"]]}
                if args.json:
                    print(json.dumps(report, indent=2, ensure_ascii=False))
                else:
                    print(f"{st.state}: {st.message}")
                    print(f"  study {report['design']['name']!r}: {len(report['nodes'])} nodes, systems {report['systems']}")
                    for f in out["fixes"]:
                        print(f"  must fix: {f}")
                    for w in out["warns"]:
                        print(f"  warning:  {w}")
                return 0
            if st.state in ("online_ahead", "diverged") or st.state == "local_ahead" and "fork" in st.actions:
                choice = _ask(st, [a for a in st.actions if a in ("fork", "pull", "overwrite")], args)
                if choice == "fork":
                    _print_entry("forked", fork(api, args.case, args.study, args.name, publish, tool=tool, tool_version=tool_version, material_reader=material_reader, equipment_resolver=equipment_resolver, overrides=getattr(args, 'overrides', None)), args)
                elif choice == "pull":
                    _print_entry("pulled", pull(api, args.case, args.study, force=st.state == "diverged"), args)
                elif choice == "overwrite":
                    _print_entry("pushed", push(api, args.case, args.study, publish, overwrite=True, tool=tool, tool_version=tool_version, material_reader=material_reader, equipment_resolver=equipment_resolver, overrides=getattr(args, 'overrides', None)), args)
                else:
                    print(f"{st.state}: {st.message}. Nothing done; choose with --on-conflict "
                          f"{'|'.join(st.actions)}", file=sys.stderr)
                    return 2
                return 0
            if st.state == "in_sync" and not (publish and st.build and st.build["status"] == "draft"):
                graph, _ = load_case(args.case, args.study)
                changes = {} if st.build["status"] != "draft" else provenance_changes(
                    st.build, _client_info(Path(args.case), graph, st.local_hash, tool, tool_version))
                if not changes:
                    if st.link.get("design_hash") != st.build["design_hash"]:
                        push(api, args.case, args.study, tool=tool, tool_version=tool_version, material_reader=material_reader, equipment_resolver=equipment_resolver, overrides=getattr(args, 'overrides', None))  # link only
                    print(f"in step with build {st.build['id']} ({st.build['status']}): nothing to send")
                    return 0
                what = f"refresh draft {st.build['id']}'s provenance (" + ", ".join(
                    f"{k} {a or '-'} -> {b}" for k, (a, b) in changes.items()) + ")"
            else:
                what = "create a draft" if st.state in ("unlinked", "missing") else f"update draft {st.build['id']}"
            if not _confirm(f"{what}{' and publish it' if publish else ''} on {st.target}?", args):
                print("Nothing sent (pass --yes to skip this question).", file=sys.stderr)
                return 2
            _print_entry("published" if publish else "pushed", push(api, args.case, args.study, publish, tool=tool, tool_version=tool_version, material_reader=material_reader, equipment_resolver=equipment_resolver, overrides=getattr(args, 'overrides', None)), args)
            return 0

        if args.command == "pull":
            if st.state == "in_sync":
                print(f"in step with build {st.build['id']}: nothing to pull")
                return 0
            if not _confirm(f"{st.message}. Overwrite {args.case} with build {st.build['id']}?", args):
                print("Nothing written.", file=sys.stderr)
                return 2
            _print_entry("pulled", pull(api, args.case, args.study, args.allow_placeholders, args.force), args)
            return 0

        if args.command == "fork":
            if not _confirm(f"send {args.case} as a new draft forked from build {(st.build or {}).get('id')}?", args):
                print("Nothing sent.", file=sys.stderr)
                return 2
            _print_entry("forked", fork(api, args.case, args.study, args.name, args.publish, tool=tool, tool_version=tool_version, material_reader=material_reader, equipment_resolver=equipment_resolver, overrides=getattr(args, 'overrides', None)), args)
            return 0
    except (SyncError, PrismaConflictError, library.LibraryError) as exc:
        print(exc, file=sys.stderr)
        return 2
    except requests.HTTPError as exc:
        print(exc, file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
