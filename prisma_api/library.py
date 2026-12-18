"""
The library form of a case: links to records stored on the PrISMa platform, and the values a client adds to them.

A case is kept in two forms. Its verbose form writes every value out (the process-graph document a run reads).
Its library form (``<name>.library.json``, from ``prisma-case library`` or the server's ``GET
.../study-builds/{id}/library/``) replaces each material block and equipment config that the platform stores as
a record with the record's library name, in the node's ``library`` key, in the config's place::

    {"node_id": "co2_compressor", "model_path": "...", "library": "compressor_0001"}
    {"node_id": "sorbent", "model_path": "...", "library": "LAGNAK_clean_0001",
     "config": {"material": {"source": "local"}}}

A library name is the record's fixed serial name on the platform: the process model's kind for equipment
(``adsorber_0001``, counted across all cases), the material name for a material (``Zeolite_13X_0002`` is its
second record). Each record also has a nice name users choose on the platform; files are written with the serial
name, which never changes, and a nice name is read too.

A node's ``config`` holds only what the case adds to the record: for equipment, values over the record's config
(``{"process": {"efficiency_polytropic": 0.9}}``); for a material, values over the record's block under
``config.material``, any other config key staying as it is. A material read from a client store keeps its
pointer keys (``"source": "local"``...) in ``config.material``.

``<name>.library.lock.json`` next to the case pins each name to the content it named when the library form was
written (server, kind, nice name, content hash, history): expanding a name whose content on the server differs
from the pinned one (another server, where the same name is other data) is refused.

Links of earlier layouts are still read: ``{"$material": "Zeolite_13X", "record": 1, "hash": "9c41d0"}`` written
in the config (``"config": {"$equipment": ...}``, ``"material": {"$material": ...}``) with added values next to
the ``$`` key, or written in the ``library`` key with added values in the config.

Sending a library-form case (``prisma-case push|publish|fork <name>.library.json``) expands each link to the
record it names (``plan``) and sends the verbose form. Each value the case adds to a record is compared with
the record, and reported:

    (a) redundant   the record holds the same value: it changes nothing and should be removed (the library
                    file is rewritten without it after the send);
    (b) changed     the record holds a different value;
    (c) added       the record has no such key.

For (b) and (c) the user is asked once whether this is intended; the answer is saved next to the case
(``<name>.library-answers.json``) and used on later runs. "yes": the block is sent with the values applied
and with ``derived_from`` naming the record, so the server stores a new record (with the next serial name)
whose provenance tells the story; the library file is then rewritten clean, linked to the new record. "no":
the values are not applied (the record's are sent) and are dropped from the library file.

    is_library(graph)                         -> does the case hold links?
    read_lock(case) / write_lock(case, ...)   -> the names pinned next to the case
    links_of(graph)                           -> the links, with the values the client adds to each
    classify(base, extras)                    -> {"redundant", "changed", "added"} (dotted paths)
    plan(v2, case, graph, ask=..., policy=...)  -> Plan: the verbose graph to send and the derivations
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path


class LibraryError(RuntimeError):
    """A library-form case cannot be expanded as written (a link names no record, a value cannot apply...)."""


class DecisionNeeded(LibraryError):
    """Values added to links need the user's answer, and none is saved or given (run in a terminal, or pass
    ``--overrides accept|reject``)."""


# ── LIBRARY-FORM CONTRACT ─────────────────────────────────────────────────────────────────────────────────────
# Shared with prisma_cloud/prisma_cloud/library_form.py (which composes library forms, links in the config, and
# stores derived records; library_names.py names them) and PrISMa-Platform-v2 .claude/skills/case-history (which
# saves <case>.json and <case>.library.json) and prisma_v2.runner.datastore.cloud (which expands a library form for
# a run). Files hold library names in the node's ``library`` key (NODE_LINK); earlier layouts are still read. Saved
# library files and answer files hold these keys: renaming one, or changing how extras are classified or
# answered, breaks them. Change all three sides together.
MATERIAL_REF = "$material"
EQUIPMENT_REF = "$equipment"
#: Keys a link holds besides its ``$`` key; any other key is a value the client adds.
LINK_KEYS = ("record", "hash", "history")
#: The node key of a link: the record's library name, in the config's place (``config`` holds what the case adds).
NODE_LINK = "library"
#: A library name: letters, digits and underscores (serial names); a nice name may also hold dots.
NAME_RE = re.compile(r"^[A-Za-z0-9_.]+$")
LOCK_SUFFIX = ".library.lock.json"
#: Pointer keys of a material read from a client store: how the case uses it, kept next to the link.
POINTER_KEYS = ("source", "water_source", "material_type", "property_basis")
LIBRARY_SUFFIX = ".library"
#: The server's verbose form of a case, written next to it by the round trip (``case_sync.round_trip_forms``).
VERBOSE_SUFFIX = ".verbose"
ANSWERS_SUFFIX = ".library-answers.json"
# ── END LIBRARY-FORM CONTRACT ─────────────────────────────────────────────────────────────────────────────────


def base_stem(case: str | Path) -> str:
    """The case's name without the form's suffix: ``dac_min`` for dac_min.json, dac_min.library.json and
    dac_min.verbose.json (the three share the link and study settings)."""
    stem = Path(case).stem
    for suffix in (LIBRARY_SUFFIX, VERBOSE_SUFFIX):
        if stem.endswith(suffix):
            return stem.removesuffix(suffix)
    return stem


def is_form(case: str | Path) -> bool:
    """True for a file the round trip writes (``<name>.library.json``, ``<name>.verbose.json``), not the case."""
    return base_stem(case) != Path(case).stem


def library_path(case: str | Path) -> Path:
    """``<name>.library.json`` next to the case."""
    case = Path(case)
    return case.with_name(base_stem(case) + LIBRARY_SUFFIX + ".json")


def verbose_path(case: str | Path) -> Path:
    """``<name>.verbose.json`` next to the case."""
    case = Path(case)
    return case.with_name(base_stem(case) + VERBOSE_SUFFIX + ".json")


def answers_path(case: str | Path) -> Path:
    case = Path(case)
    return case.with_name(base_stem(case) + ANSWERS_SUFFIX)


def lock_path(case: str | Path) -> Path:
    """``<name>.library.lock.json`` next to the case."""
    case = Path(case)
    return case.with_name(base_stem(case) + LOCK_SUFFIX)


def _nodes(graph):
    return [n for n in ((graph or {}).get("graph") or {}).get("nodes") or [] if isinstance(n, dict)]


def _link_at(node):
    """(kind, block path, link) of a node's link, or None."""
    config = node.get("config")
    if isinstance(config, dict) and EQUIPMENT_REF in config:
        return "equipment", "config", config
    block = config.get("material") if isinstance(config, dict) else None
    if isinstance(block, dict) and MATERIAL_REF in block:
        return "material", "config.material", block
    return None


def _node_link(node):
    """A node's ``library`` value checked: a library name, or a link object of the earlier layout; None if absent."""
    if NODE_LINK not in node:
        return None
    nid, link = node.get("node_id"), node[NODE_LINK]
    if _link_at(node):
        raise LibraryError(f"{nid}: a link in both '{NODE_LINK}' and 'config'; keep the one in '{NODE_LINK}'")
    if isinstance(link, str):
        if not NAME_RE.fullmatch(link):
            raise LibraryError(f"{nid}: '{NODE_LINK}' {link!r} is not a library name (letters, digits, _ and .)")
        return link
    if isinstance(link, dict) and (EQUIPMENT_REF in link) != (MATERIAL_REF in link):
        return link
    raise LibraryError(f"{nid}: '{NODE_LINK}' names a record: a library name such as 'adsorber_0001'")


def is_library(graph) -> bool:
    """True when the case holds at least one library link (in a node's ``library`` key or in its config)."""
    return any(NODE_LINK in n or _link_at(n) for n in _nodes(graph))


def links_of(graph) -> list[dict]:
    """One entry per link: ``{"node_id", "ref", "name", "kind", "layout", "link"}``.

    ``ref`` is what names the record to the server: the library name, or for a link of the earlier layout its
    ``$`` key, record and hash. ``kind`` is None for a library name until the server tells it. ``layout`` is
    ``"node"`` for a link in the node's ``library`` key (the values added to the record are in the config) and
    ``"config"`` for one written in the config, whose other keys (``extras``) are the values added."""
    out = []
    for node in _nodes(graph):
        nid = node.get("node_id")
        link = _node_link(node)
        if isinstance(link, str):
            out.append({"kind": None, "node_id": nid, "name": link, "ref": link, "layout": "node", "link": link})
            continue
        if link is not None:
            kind, layout = ("equipment" if EQUIPMENT_REF in link else "material"), "node"
            extras = {}
        else:
            found = _link_at(node)
            if not found:
                continue
            kind, _, link = found
            layout = "config"
        key = MATERIAL_REF if kind == "material" else EQUIPMENT_REF
        if not isinstance(link.get(key), str) or not link[key]:
            raise LibraryError(f"{nid}: {key} must name the {kind}")
        ref = {key: link[key], **{k: link[k] for k in ("record", "hash") if link.get(k) is not None}}
        if layout == "config":
            extras = {k: v for k, v in link.items() if k != key and k not in LINK_KEYS}
        out.append({"kind": kind, "node_id": nid, "name": link[key], "ref": ref, "layout": layout, "link": link,
                    "extras": extras})
    return out


def _added(node: dict, lk: dict, kind: str) -> dict:
    """The values a case adds to a linked record: the config (equipment) or ``config.material`` (material) of a
    node whose link is in its ``library`` key, else the keys written next to the link."""
    if lk["layout"] == "config":
        return lk["extras"]
    nid, config = lk["node_id"], node.get("config") or {}
    block = config.get("material") or {} if isinstance(config, dict) and kind == "material" else config
    if not isinstance(config, dict) or not isinstance(block, dict):
        raise LibraryError(f"{nid}: the config next to a '{NODE_LINK}' link must be an object")
    clash = sorted(k for k in block if k in LINK_KEYS or str(k).startswith("$"))
    if clash:
        raise LibraryError(f"{nid}: {', '.join(clash)} belong to the '{NODE_LINK}' link, not to the config")
    return block


def _place(node: dict, kind: str, block) -> None:
    """Write the expanded block into ``node`` and drop its link: the config (in the link's place) for equipment,
    ``config.material`` for a material."""
    if NODE_LINK not in node:   # a link written in the config itself
        _set(node, "config" if kind == "equipment" else "config.material", block)
        return
    config = node.get("config") if isinstance(node.get("config"), dict) else {}
    config = block if kind == "equipment" else {**config, "material": block} if "material" in config \
        else {"material": block, **config}
    items = [(k, v) for k, v in node.items() if k != "config"]
    node.clear()
    for k, v in items:
        if k == NODE_LINK:
            node["config"] = config
        else:
            node[k] = v


# ── The lock: names pinned to their content ───────────────────────────────────────────────────────────────────

def server_of(v2) -> str:
    """``"dev:<port>"`` or ``"prod"``: the server a v2 client talks to (as ``case_sync.target_of``)."""
    v2 = getattr(v2, "v2", v2)
    return f"dev:{getattr(v2, '_dev_host_port', '')}" if getattr(v2, "_dev", False) else "prod"


def read_lock(case: str | Path) -> dict:
    """``{"server", "names": {name: {"kind", "nice_name", "content_hash", "history"}}}``; empty when none."""
    path = lock_path(case)
    try:
        doc = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except ValueError as exc:
        raise LibraryError(f"{path.name} does not read as JSON: {exc}") from exc
    return {"server": doc.get("server") or "", "names": doc.get("names") if isinstance(doc.get("names"), dict) else {}}


def write_lock(case: str | Path, server: str, refs, keep: bool = False) -> Path | None:
    """Pin the names of ``refs`` (the server's ``refs`` of a library form, or resolved links) to their content;
    the other names pinned are dropped unless ``keep``. Nothing is written when there is no name to pin."""
    lock = read_lock(case) if keep else {"server": server, "names": {}}
    names = dict(lock["names"]) if keep and lock["server"] == server else {}
    for r in refs or []:
        name = r.get("name")
        if r.get("content_hash") and isinstance(name, str) and NAME_RE.fullmatch(name):
            names[name] = {k: r[k] for k in ("kind", "nice_name", "content_hash", "history") if r.get(k)}
    if not names:
        return None
    path = lock_path(case)
    doc = {"_about": "Library names this case links, pinned to the content they named (prisma_api/library.py). "
                     "A name whose content on the server differs is refused. Written with the library form; "
                     "no secrets; safe to commit.",
           "server": server, "names": dict(sorted(names.items()))}
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def _check_pins(case, server: str, links: list[dict], got: list[dict]) -> None:
    """LibraryError when a name resolves to other content than the lock pins for it."""
    lock = read_lock(case)
    bad = []
    for lk, rec in zip(links, got):
        pin = lock["names"].get(rec.get("name")) or lock["names"].get(lk["name"])
        if pin and pin.get("content_hash") and pin["content_hash"] != rec.get("content_hash"):
            bad.append(f"{lk['node_id']}: {lk['name']} is {rec.get('content_hash', '')[:12]} on {server}, "
                       f"pinned as {pin['content_hash'][:12]}" + (f" on {lock['server']}" if lock["server"] else ""))
    if bad:
        raise LibraryError(f"library names that name other content than {lock_path(case).name} pins (another "
                           "server, or a different record): " + "; ".join(bad))


# ── Classifying what a client adds ────────────────────────────────────────────────────────────────────────────

def same(a, b) -> bool:
    """Equal JSON values; an int and a float of one value count as equal (as on the server)."""
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    num = (int, float)
    if isinstance(a, num) and isinstance(b, num) and not isinstance(a, bool) and not isinstance(b, bool):
        return a == b or float(a) == float(b)
    return a == b and type(a) is type(b)


# LIBRARY-FORM CONTRACT: (a) redundant, (b) changed, (c) added, compared leaf by leaf with the record's data.
def classify(base, extras, path: str = "") -> dict:
    """What ``extras`` (keys a link adds) do to ``base`` (the record's data), leaf by leaf: ``{"redundant",
    "changed", "added"}``, each a list of ``{"path", "value"}`` (``"db"`` too where the record has one)."""
    out = {"redundant": [], "changed": [], "added": []}
    for key, value in extras.items():
        p = f"{path}.{key}" if path else str(key)
        if not isinstance(base, dict) or key not in base:
            out["added"].append({"path": p, "value": value})
        elif isinstance(base[key], dict) and isinstance(value, dict):
            sub = classify(base[key], value, p)
            for k, items in out.items():
                items.extend(sub[k])
        elif same(base[key], value):
            out["redundant"].append({"path": p, "value": value, "db": base[key]})
        else:
            out["changed"].append({"path": p, "value": value, "db": base[key]})
    return out


def merge(base, extras):
    """``base`` with ``extras`` written over it (nested objects merged), in ``base``'s key order."""
    out = copy.deepcopy(base)
    for key, value in extras.items():
        if isinstance(out.get(key), dict) and isinstance(value, dict):
            out[key] = merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def prune(extras: dict, paths) -> dict:
    """``extras`` without the dotted ``paths`` (and any object they leave empty)."""
    out = copy.deepcopy(extras)
    for path in paths:
        parts, parent = path.split("."), out
        trail = []
        for p in parts[:-1]:
            trail.append((parent, p))
            parent = parent.get(p) if isinstance(parent, dict) else None
        if isinstance(parent, dict):
            parent.pop(parts[-1], None)
            for holder, key in reversed(trail):
                if holder.get(key) == {}:
                    holder.pop(key)
    return out


def _v(x) -> str:
    text = json.dumps(x, ensure_ascii=False)
    return text if len(text) <= 60 else text[:57] + "..."


def describe(found: dict) -> list[str]:
    """Lines telling the user what a link's extras do (``classify`` output)."""
    lines = []
    for c in found["changed"]:
        lines.append(f"    {c['path']}: {_v(c['value'])} (the record holds {_v(c['db'])})")
    for c in found["added"]:
        lines.append(f"    {c['path']}: {_v(c['value'])} (new: the record has no such key)")
    return lines


# ── Answers ───────────────────────────────────────────────────────────────────────────────────────────────────

class Answers:
    """The user's answers about values added to links, kept in ``<name>.library-answers.json`` next to the case.
    One answer per (link's record, the exact changes): the same changes on a later run are not asked again."""

    def __init__(self, case: str | Path):
        self.path = answers_path(case)
        doc = json.loads(self.path.read_text(encoding="utf-8")) if self.path.is_file() else {}
        self.answers = doc.get("answers") if isinstance(doc.get("answers"), dict) else {}

    @staticmethod
    def key(kind: str, name: str, content_hash: str, found: dict) -> str:
        body = json.dumps({"kind": kind, "name": name, "record": content_hash,
                           "changes": sorted([c["path"], c["value"]] for c in found["changed"] + found["added"])},
                          sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
        return hashlib.sha256(body.encode()).hexdigest()[:16]

    def get(self, key: str) -> dict | None:
        return self.answers.get(key)

    def put(self, key: str, answer: str, what: str, found: dict) -> dict:
        entry = {"answer": answer, "answered_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                 "link": what, "changed": [c["path"] for c in found["changed"]],
                 "added": [c["path"] for c in found["added"]]}
        self.answers[key] = entry
        doc = {"_about": "Answers to prisma-case about values a library-form case adds to its links "
                         "(prisma_api/library.py): 'yes' makes them a new record on the platform, 'no' leaves them "
                         "out. Delete an entry to be asked again. Safe to commit.",
               "answers": self.answers}
        self.path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return entry


def ask_terminal(question: str) -> str | None:
    """Ask in a terminal: 'yes' or 'no'; None when there is no terminal to ask in."""
    if not sys.stdin.isatty():
        return None
    reply = input(f"{question} [y/N] ").strip().lower()
    return "yes" if reply in ("y", "yes") else "no"


# ── Expanding ─────────────────────────────────────────────────────────────────────────────────────────────────

@dataclass
class Plan:
    """What sending a library-form case does: the verbose graph to send, the blocks derived from records (keyed
    ``("material", node_id, block_path)`` or ``("equipment", node_id)``: ``{"derived_from", "decision"}``),
    and the messages for the user."""
    graph: dict
    links: list[dict] = field(default_factory=list)
    derived: dict = field(default_factory=dict)
    messages: list[str] = field(default_factory=list)


def _set(node: dict, path: str, value) -> None:
    parts = path.split(".")
    parent = node
    for p in parts[:-1]:
        parent = parent[p]
    parent[parts[-1]] = value


def plan(v2, case: str | Path, graph: dict, ask=ask_terminal, policy: str | None = None, save: bool = True) -> Plan:
    """Expand a library-form case to the verbose form to send, reporting what the case adds to its records.

    ``v2`` resolves the links (``resolve_library_refs``). ``ask(question)`` returns 'yes', 'no' or None (cannot
    ask); ``policy`` ('accept' or 'reject') answers questions no saved answer covers, as the user would.
    Answers, and pins for names the lock does not hold yet, are saved for later runs unless ``save`` is false
    (a dry run, or a run reading the file). Raises LibraryError when a link names no single record, a name
    names other content than the lock pins, or a value cannot apply, and DecisionNeeded when an answer is
    needed and none can be had. The verbose graph holds no ``library`` key."""
    links = links_of(graph)
    out = Plan(copy.deepcopy(graph), links)
    if not links:
        return out
    got = v2.resolve_library_refs([lk["ref"] for lk in links])
    bad = [f"{lk['node_id']}: {r.get('error')}" for lk, r in zip(links, got) if not r.get("ok")]
    if bad or len(got) != len(links):
        raise LibraryError("library links that name no record: " + "; ".join(bad or ["the server answered short"]))
    server = server_of(v2)
    _check_pins(case, server, links, got)
    answers, pending = Answers(case), []
    nodes = {n.get("node_id"): n for n in _nodes(out.graph)}
    for lk, rec in zip(links, got):
        lk["resolved"] = rec
        kind = lk["kind"] = rec.get("kind") or lk["kind"]
        lk["block_path"] = "config.material" if kind == "material" else "config"
        node = nodes[lk["node_id"]]
        base = json.loads(rec["data_text"])
        named = rec.get("library_name") or rec.get("name") or lk["name"]
        nice = rec.get("nice_name")
        what = f"{kind} {named}" + (f" '{nice}'" if nice and nice != named else "") + f" ({rec['hash']})"
        if rec.get("note"):
            out.messages.append(f"{lk['node_id']}: {what}: {rec['note']}")
        if rec.get("history"):
            out.messages.append(f"{lk['node_id']}: {what}: {rec['history']}")
        added = _added(node, lk, kind)
        store = kind == "material" and rec.get("record_kind") == "store"
        use = {k: v for k, v in added.items() if store and k in POINTER_KEYS}
        extras = {k: v for k, v in added.items() if k not in use}
        found = classify(base, extras)
        lk["found"] = found
        if found["redundant"]:
            out.messages.append(
                f"{lk['node_id']}: {what}: redundant, the record already holds "
                + ", ".join(f"{c['path']} = {_v(c['value'])}" for c in found["redundant"])
                + ". Remove them to avoid confusion (the library file is rewritten without them).")
        applied = False
        if found["changed"] or found["added"]:
            if store:
                raise LibraryError(
                    f"{lk['node_id']}: {what} is read from the client's '{rec.get('source')}' store by the run, so "
                    f"values added to it cannot apply ({', '.join(c['path'] for c in found['changed'] + found['added'])}). "
                    "Change the store's data, or write the block in full.")
            key = Answers.key(kind, rec.get("name") or lk["name"], rec["content_hash"], found)
            saved = answers.get(key)
            answer = saved["answer"] if saved else {"accept": "yes", "reject": "no"}.get(policy or "")
            if answer is None:
                question = "\n".join([f"{lk['node_id']}: {what}: the library file gives values the record does not hold:",
                                      *describe(found),
                                      "  Make them a new record of it on the platform? (no leaves them out)"])
                answer = ask(question) if ask is not None else None
                if answer is None:
                    pending.append("\n".join([f"{lk['node_id']}: {what}:", *describe(found)]))
                    continue
            entry = saved or (answers.put(key, answer, what, found) if save else
                              {"answer": answer, "answered_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
            if answer == "yes":
                applied = True
                out.derived[(kind, lk["node_id"], lk["block_path"]) if kind == "material"
                            else ("equipment", lk["node_id"])] = {
                    "derived_from": {"name": rec.get("name") or lk["name"], "record": rec["record"],
                                     "content_hash": rec["content_hash"]},
                    "decision": {"answer": "yes", "answered_at": entry["answered_at"],
                                 "kinds": [k for k in ("changed", "added") if found[k]]}}
                out.messages.append(f"{lk['node_id']}: {what}: sending as a new record derived from it"
                                    + (" (answered before)" if saved else ""))
            else:
                out.messages.append(f"{lk['node_id']}: {what}: values not applied (answered no"
                                    + (" before" if saved else "") + "); the record's are sent and the library "
                                    "file is rewritten without them: "
                                    + ", ".join(c["path"] for c in found["changed"] + found["added"]))
        if store:
            block = {"material_id": rec.get("material") or lk["name"], **use}
        else:
            block = merge(base, prune(extras, [c["path"] for c in found["redundant"]])) if applied else base
        _place(node, kind, block)
    if pending:
        redundant = [m for m in out.messages if ": redundant, the record already holds " in m]   # (a), told here too
        raise DecisionNeeded("values added to library links need an answer (run in a terminal, or pass "
                             "--overrides accept|reject):\n" + "\n".join(pending + redundant))
    if save:
        write_lock(case, server, [{**r, "kind": lk["kind"]} for lk, r in zip(links, got)
                                  if isinstance(lk["ref"], str)], keep=True)
    return out


def history_lines(refs) -> list[str]:
    """Lines for the links of a library form that carry a history (derived records)."""
    return [f"  {r.get('node_id')}: {r.get('name') or r.get('$material') or r.get('$equipment')} "
            f"({r.get('hash')}): {r['history']}" for r in refs or [] if r.get("history")]
