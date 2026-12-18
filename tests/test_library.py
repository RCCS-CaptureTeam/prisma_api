"""prisma_api.library and the library form in prisma-case: links, values a client adds, answers, derived records."""
import copy
import hashlib
import json

import pytest
import responses as resp_lib

from prisma_api import PrismaAPIv2
from prisma_api import case_sync as cs
from prisma_api import library as lib
from tests.test_case_sync import FakeServer, graph, read_local

DESICCANT = {"material_type": "desiccant", "material_id": "Zeolite_13X", "heat_capacity_kj_per_kg_k": 0.88,
             "wilkins_mdsl": {"h2o": {"q_s_b": 5.103, "q_s_d": 12.82}, "co2": {"q_s_b": 3.257, "q_s_d": 3.24}}}

COMPRESSOR = {"process": {"component_class": "CentrifugalCompressor", "efficiency_polytropic": 0.86,
                          "upper_limit": 1e30}}


def library_graph():
    doc = graph()
    doc["graph"]["nodes"] += [
        {"node_id": "sorbent", "model_path": "prisma_v2.materials.material_data",
         "config": {"material": {"material_id": "LAGNAK_clean", "source": "local"}}},
        {"node_id": "desiccant_material", "model_path": "prisma_v2.materials",
         "config": {"material": copy.deepcopy(DESICCANT)}},
        {"node_id": "co2_compressor", "model_path": "prisma_v2.process.models.compressor",
         "config": copy.deepcopy(COMPRESSOR)}]
    return doc


def canonical_hash(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class LibraryServer(FakeServer):
    """The fake study-build server with the record tables, library names and the library endpoints, as prisma_cloud
    answers: each record content gets a serial name (``<prefix>_<serial>``: the material name, or the equipment's
    model kind counted across cases) and a nice name that starts as the serial name."""

    def __init__(self):
        super().__init__()
        self.records, self.uses, self.sent, self.names, self.serials = {}, {}, [], {}, {}

    def _name(self, kind, prefix, r):
        for name, (k, p, other) in self.names.items():
            if (k, p) == (kind, prefix) and other["content_hash"] == r["content_hash"]:
                return name
        self.serials[prefix] = self.serials.get(prefix, 0) + 1
        name = f"{prefix}_{self.serials[prefix]:04d}"
        self.names[name] = (kind, prefix, r)
        r["nice_name"] = name
        return name

    def _store(self, key, data_text, kind="inline", source="", derived=None, prefix=""):
        recs = self.records.setdefault(key, [])
        h = canonical_hash(json.loads(data_text))
        for r in recs:
            if r["content_hash"] == h:
                return r, False
        r = {"number": len(recs) + 1, "content_hash": h, "data_text": data_text, "kind": kind, "source": source,
             "owner": key[1], "material": key[1] if key[0] == "material" else None}
        r["name"] = self._name(key[0], prefix or key[1], r)
        base = (derived or {}).get("name")
        r["history"] = f"{r['name']} derived from {base}" if derived else ""
        recs.append(r)
        return r, True

    def _ingest(self, bid, client, materials, equipment):
        self.sent.append({"materials": materials or [], "equipment": equipment or []})
        uses, out_m, out_e = {}, [], []
        for m in materials or []:
            if m.get("data") is None:
                continue
            r, new = self._store(("material", m["name"]), m["data_text"], "store" if m.get("source") else "inline",
                                 m.get("source") or "", m.get("derived_from"))
            uses[m["node_id"]] = ("material", m["name"], r)
            out_m.append({"name": m["name"], "node_id": m["node_id"], "record": r["number"], "record_created": new,
                          "library_name": r["name"]})
        for e in equipment or []:
            key = f"{client['case_id']}/{e['node_id']}"
            r, new = self._store(("equipment", key), e.get("data_text") or json.dumps(e["config"]),
                                 derived=e.get("derived_from"), prefix=(e.get("model_path") or "x").rsplit(".", 1)[-1])
            uses.setdefault(e["node_id"], ("equipment", key, r))
            out_e.append({"tag": e["node_id"], "node_id": e["node_id"], "class": None, "lumped_classes": [],
                          "record": r["number"], "record_created": new, "library_name": r["name"]})
        self.uses[bid] = uses
        return {"materials": out_m, "equipment": out_e}

    def create_study_build(self, graph=None, study=None, client=None, state=None, dry_run=False, materials=None,
                           equipment=None, **_):
        out = super().create_study_build(graph, study, client, state, dry_run)
        return out if dry_run else {**out, **self._ingest(out["id"], client, materials, equipment)}

    def fork_study_build(self, pk, name=None, graph=None, study=None, client=None, materials=None, equipment=None, **_):
        out = FakeServer.create_study_build(self, graph, study, client)
        self.builds[out["id"]]["forked_from"] = pk
        return {**out, **self._ingest(out["id"], client, materials, equipment)}

    def _ref(self, kind, r):
        others = [o["content_hash"] for n, (k, p, o) in self.names.items() if p == self.names[r["name"]][1]]
        n = 6
        while any(o != r["content_hash"] and o.startswith(r["content_hash"][:n]) for o in others):
            n += 1
        out = {"kind": kind, "name": r["name"], "nice_name": r["nice_name"], "owner": r["owner"],
               "record": r["number"], "content_hash": r["content_hash"], "hash": r["content_hash"][:n]}
        if kind == "material":
            out.update(material=r["material"], record_kind=r["kind"], source=r["source"])
        return {**out, "history": r["history"]} if r["history"] else out

    @staticmethod
    def _link(node, name, config):
        items = list(node.items())
        node.clear()
        for k, v in items:
            if k == "config":
                node["library"] = name
                if config:
                    node["config"] = config
            else:
                node[k] = v

    def get_study_build_library(self, pk):
        out = self.get_study_build_graph(pk)
        refs = []
        for node in out["graph"]["graph"]["nodes"]:
            use = self.uses.get(pk, {}).get(node["node_id"])
            if not use:
                continue
            kind, _, r = use
            if kind == "material":
                block = node["config"]["material"]
                if r["kind"] == "store":
                    keep = {k: v for k, v in block.items() if k != "material_id"}
                elif block == json.loads(r["data_text"]):
                    keep = {}
                else:
                    continue
                config = {k: (keep if k == "material" else v) for k, v in node["config"].items()
                          if k != "material" or keep}
                self._link(node, r["name"], config)
            elif node["config"] and node["config"] == json.loads(r["data_text"]):
                self._link(node, r["name"], {})
            else:
                continue
            refs.append({**self._ref(kind, r), "node_id": node["node_id"]})
        return {**out, "refs": refs}

    def resolve_library_refs(self, refs):
        out = []
        for ref in refs:
            if isinstance(ref, str):
                hit = self.names.get(ref) or next((v for v in self.names.values() if v[2]["nice_name"] == ref), None)
                if hit is None:
                    out.append({"ok": False, "error": f"no library name {ref!r}"})
                    continue
                kind, _, r = hit
                note = f"{ref!r} is the nice name of {r['name']}" if ref != r["name"] else ""
                out.append({"ok": True, **self._ref(kind, r), "data_text": r["data_text"], "note": note})
                continue
            kind = "material" if "$material" in ref else "equipment"
            recs = self.records.get((kind, ref[f"${kind}"]), [])
            found = [r for r in recs if r["content_hash"].startswith(ref.get("hash") or "-")] or \
                [r for r in recs if r["number"] == ref.get("record")]
            if len(found) != 1:
                out.append({"ok": False, "error": f"no record of {ref[f'${kind}']}"})
                continue
            r = found[0]
            out.append({"ok": True, **self._ref(kind, r), "name": ref[f"${kind}"], "library_name": r["name"],
                        "data_text": r["data_text"], "note": ""})
        return out


@pytest.fixture
def linked(tmp_path):
    """A verbose case pushed to the fake server, with its library form written next to it."""
    folder = tmp_path / "cases" / "dac_mini"
    folder.mkdir(parents=True)
    case = folder / "dac_mini.json"
    case.write_text(json.dumps(library_graph(), indent=2) + "\n")
    (folder / "dac_mini.study.yaml").write_text("name: DAC mini\n")
    srv = LibraryServer()
    cs.push(srv, case, material_reader=read_local)
    out = cs.library_form(srv, case)
    return srv, case, lib.library_path(case), out


def nodes(path):
    return {n["node_id"]: n for n in json.loads(path.read_text())["graph"]["nodes"]}


# ── Pure functions ──────────────────────────────────────────────────────────────

def test_classify_tells_redundant_changed_and_added_leaf_by_leaf():
    base = {"a": 1.0, "m": {"x": 1, "y": 2}, "s": "t"}
    found = lib.classify(base, {"a": 1, "m": {"x": 1, "y": 3, "z": 0}, "s": "t", "new": [1]})
    assert [c["path"] for c in found["redundant"]] == ["a", "m.x", "s"]
    assert found["changed"] == [{"path": "m.y", "value": 3, "db": 2}]
    assert [c["path"] for c in found["added"]] == ["m.z", "new"]


def test_merge_and_prune_keep_the_base_order():
    merged = lib.merge({"a": 1, "m": {"x": 1, "y": 2}}, {"m": {"y": 3}, "b": 0})
    assert list(merged) == ["a", "m", "b"] and merged["m"] == {"x": 1, "y": 3}
    assert lib.prune({"m": {"x": 1}, "b": 2}, ["m.x"]) == {"b": 2}


def test_library_paths_share_the_case_name(tmp_path):
    case = tmp_path / "dac_min.library.json"
    assert lib.base_stem(case) == "dac_min"
    assert cs.link_path(case).name == "dac_min.cloud.json"
    assert lib.answers_path(case).name == "dac_min.library-answers.json"
    assert lib.library_path(tmp_path / "dac_min.json").name == "dac_min.library.json"


# ── The library form written from a build ──────────────────────────────────────

def test_library_form_links_records_and_keeps_store_pointers(linked):
    srv, case, path, out = linked
    n = nodes(path)
    assert n["desiccant_material"]["library"] == "Zeolite_13X_0001"
    assert "config" not in n["desiccant_material"]   # nothing added to the record
    assert n["sorbent"]["library"] == "LAGNAK_clean_0001"
    assert n["sorbent"]["config"] == {"material": {"source": "local"}}   # how the case reads the store
    assert n["co2_compressor"]["library"] == "compressor_0001"
    assert list(n["co2_compressor"]) == ["node_id", "model_path", "library"]   # in the config's place
    assert n["contactor"]["config"] == {}            # an empty config stays as written
    assert lib.is_library(json.loads(path.read_text())) and len(out["refs"]) == 3
    pins = json.loads(lib.lock_path(case).read_text())
    assert pins["server"] == cs.target_of(srv) and set(pins["names"]) == {"Zeolite_13X_0001", "LAGNAK_clean_0001",
                                                               "compressor_0001"}
    assert pins["names"]["compressor_0001"]["kind"] == "equipment"
    assert len(pins["names"]["compressor_0001"]["content_hash"]) == 64
    assert cs.check(srv, path).state == "in_sync"
    assert cs.check(srv, case).state == "in_sync"


def test_a_clean_library_form_expands_to_the_verbose_case(linked):
    srv, case, path, _ = linked
    p = lib.plan(srv, path, json.loads(path.read_text()), ask=None)
    assert p.graph == json.loads(case.read_text()) and not p.derived and not p.messages
    big = {n["node_id"]: n for n in p.graph["graph"]["nodes"]}["co2_compressor"]["config"]["process"]["upper_limit"]
    assert isinstance(big, float)


def earlier_layouts(doc):
    """``doc`` with its links written as the earlier layouts did: in the config, and as objects in ``library``."""
    in_config, in_node = copy.deepcopy(doc), copy.deepcopy(doc)
    for d, where in ((in_config, "config"), (in_node, "node")):
        n = {x["node_id"]: x for x in d["graph"]["nodes"]}
        links = {"desiccant_material": {"$material": "Zeolite_13X", "record": 1},
                 "sorbent": {"$material": "LAGNAK_clean", "record": 1},
                 "co2_compressor": {"$equipment": "dac_mini/co2_compressor", "record": 1}}
        for nid, link in links.items():
            if where == "node":
                n[nid]["library"] = link
            elif "$equipment" in link:
                n[nid].pop("library")
                n[nid]["config"] = link
            else:
                n[nid].pop("library")
                n[nid]["config"] = {"material": {**link, **(n[nid].get("config") or {}).get("material", {})}}
    return in_config, in_node


def test_earlier_layouts_and_nice_names_read_the_same(linked):
    srv, case, path, _ = linked
    verbose = json.loads(case.read_text())
    for doc in earlier_layouts(json.loads(path.read_text())):
        assert lib.is_library(doc)
        assert lib.plan(srv, path, doc, ask=None).graph == verbose
    srv.names["compressor_0001"][2]["nice_name"] = "blower_dp1.02"
    doc = json.loads(path.read_text())
    {n["node_id"]: n for n in doc["graph"]["nodes"]}["co2_compressor"]["library"] = "blower_dp1.02"
    p = lib.plan(srv, path, doc, ask=None)
    assert p.graph == verbose
    assert any("'blower_dp1.02' is the nice name of compressor_0001" in m for m in p.messages)


def test_a_name_naming_other_content_than_the_lock_pins_is_refused(linked):
    srv, case, path, _ = linked
    pins = json.loads(lib.lock_path(case).read_text())
    pins["server"] = "prod"
    pins["names"]["compressor_0001"]["content_hash"] = "0" * 64
    lib.lock_path(case).write_text(json.dumps(pins))
    here = cs.target_of(srv)
    with pytest.raises(lib.LibraryError, match=f"compressor_0001 is .* on {here}, pinned as 000000000000 on prod"):
        lib.plan(srv, path, json.loads(path.read_text()), ask=None)


def test_malformed_links_are_refused(linked):
    srv, _case, path, _ = linked
    doc = json.loads(path.read_text())
    node = {n["node_id"]: n for n in doc["graph"]["nodes"]}["co2_compressor"]
    node["config"] = {"$equipment": "dac_mini/co2_compressor", "record": 1}
    with pytest.raises(lib.LibraryError, match="in both 'library' and 'config'"):
        lib.plan(srv, path, doc, ask=None)
    node["config"] = {"record": 2}
    with pytest.raises(lib.LibraryError, match="record belong to the 'library' link"):
        lib.plan(srv, path, doc, ask=None)
    node.pop("config")
    for bad in ({"name": "x"}, "has space", 3):
        node["library"] = bad
        with pytest.raises(lib.LibraryError, match="library"):
            lib.plan(srv, path, doc, ask=None)


# ── Values a client adds ────────────────────────────────────────────────────────

def edit_links(path):
    doc = json.loads(path.read_text())
    n = {x["node_id"]: x for x in doc["graph"]["nodes"]}
    n["desiccant_material"]["config"] = {"material": {
        "heat_capacity_kj_per_kg_k": 0.88, "wilkins_mdsl": {"h2o": {"q_s_b": 5.2}}, "note": "batch 3"}}
    n["co2_compressor"]["config"] = {"process": {"efficiency_polytropic": 0.9}}
    path.write_text(json.dumps(doc, indent=2) + "\n")


def test_values_added_to_links_are_reported_asked_once_and_saved(linked):
    srv, _case, path, _ = linked
    edit_links(path)
    asked = []
    p = lib.plan(srv, path, json.loads(path.read_text()), ask=lambda q: asked.append(q) or "yes")
    assert len(asked) == 2
    assert "wilkins_mdsl.h2o.q_s_b: 5.2 (the record holds 5.103)" in asked[0]
    assert "note: \"batch 3\" (new: the record has no such key)" in asked[0]
    assert any("redundant, the record already holds heat_capacity_kj_per_kg_k = 0.88" in m for m in p.messages)
    block = {n["node_id"]: n for n in p.graph["graph"]["nodes"]}["desiccant_material"]["config"]["material"]
    assert block["wilkins_mdsl"]["h2o"]["q_s_b"] == 5.2 and block["note"] == "batch 3"
    assert block["wilkins_mdsl"]["co2"] == DESICCANT["wilkins_mdsl"]["co2"]
    derived = p.derived[("material", "desiccant_material", "config.material")]
    assert derived["derived_from"]["record"] == 1 and derived["decision"]["answer"] == "yes"
    assert p.derived[("equipment", "co2_compressor")]["derived_from"]["name"] == "compressor_0001"
    saved = json.loads(lib.answers_path(path).read_text())["answers"]
    assert sorted(a["answer"] for a in saved.values()) == ["yes", "yes"]
    again = lib.plan(srv, path, json.loads(path.read_text()), ask=lambda q: pytest.fail("asked again"))
    assert any("answered before" in m for m in again.messages)


def test_no_terminal_and_no_answer_is_a_decision_needed(linked):
    srv, _case, path, _ = linked
    edit_links(path)
    with pytest.raises(lib.DecisionNeeded, match="--overrides accept|reject") as stop:
        lib.plan(srv, path, json.loads(path.read_text()), ask=None)
    assert "redundant, the record already holds heat_capacity_kj_per_kg_k" in str(stop.value)  # (a) told too
    assert not lib.answers_path(path).exists()


def test_rejected_values_are_left_out_and_the_answer_kept(linked):
    srv, case, path, _ = linked
    edit_links(path)
    p = lib.plan(srv, path, json.loads(path.read_text()), ask=None, policy="reject")
    assert p.graph == json.loads(case.read_text()) and not p.derived
    assert any("values not applied (answered no)" in m for m in p.messages)
    assert {a["answer"] for a in json.loads(lib.answers_path(path).read_text())["answers"].values()} == {"no"}


def test_a_dry_run_does_not_save_answers(linked):
    srv, _case, path, _ = linked
    edit_links(path)
    lib.plan(srv, path, json.loads(path.read_text()), ask=None, policy="accept", save=False)
    assert not lib.answers_path(path).exists()


def test_values_on_a_store_material_cannot_apply(linked):
    srv, _case, path, _ = linked
    doc = json.loads(path.read_text())
    {n["node_id"]: n for n in doc["graph"]["nodes"]}["sorbent"]["config"]["material"]["crystal_density"] = 1.0
    with pytest.raises(lib.LibraryError, match="read from the client's 'local' store"):
        lib.plan(srv, path, doc, ask=None)


def test_a_link_naming_no_record_is_refused(linked):
    srv, _case, path, _ = linked
    doc = json.loads(path.read_text())
    {n["node_id"]: n for n in doc["graph"]["nodes"]}["desiccant_material"]["library"] = "Zeolite_13X_0009"
    with pytest.raises(lib.LibraryError, match="name no record: desiccant_material: no library name"):
        lib.plan(srv, path, doc, ask=None)


# ── Sending a library-form case ─────────────────────────────────────────────────

def test_fork_of_a_library_file_makes_derived_records_and_rewrites_it_clean(linked, capsys):
    srv, _case, path, _ = linked
    edit_links(path)
    out = cs.fork(srv, path, name="tuned", material_reader=read_local, overrides="accept", ask=None)
    sent = {m["node_id"]: m for m in srv.sent[-1]["materials"]}
    assert sent["desiccant_material"]["derived_from"]["record"] == 1
    assert sent["desiccant_material"]["data"]["wilkins_mdsl"]["h2o"]["q_s_b"] == 5.2
    eq = {e["node_id"]: e for e in srv.sent[-1]["equipment"]}["co2_compressor"]
    assert eq["config"]["process"]["efficiency_polytropic"] == 0.9 and eq["derived_from"]["record"] == 1
    assert sent["desiccant_material"]["derived_from"]["name"] == "Zeolite_13X_0001"
    n = nodes(path)
    assert n["desiccant_material"]["library"] == "Zeolite_13X_0002"
    assert "config" not in n["desiccant_material"]   # rewritten clean: the values are the new record's
    assert n["co2_compressor"]["library"] == "compressor_0002" and "config" not in n["co2_compressor"]
    pins = json.loads(lib.lock_path(path).read_text())["names"]
    assert pins["Zeolite_13X_0002"]["history"] == "Zeolite_13X_0002 derived from Zeolite_13X_0001"
    assert "Zeolite_13X_0001" not in pins   # the file no longer links it
    assert out["library"]["path"] == str(path)
    assert cs.check(srv, path).state == "in_sync"       # the clean file is what the link last wrote
    cs._print_entry("forked", out, type("Args", (), {"json": False})())
    printed = capsys.readouterr().out
    assert "library form: " in printed and "Zeolite_13X_0002 derived from Zeolite_13X_0001" in printed
    again = cs.fork(srv, path, name="again", material_reader=read_local, ask=None)   # clean: nothing to ask
    assert not any("derived_from" in m for m in srv.sent[-1]["materials"])
    assert again["build_id"] == 3


def test_pull_of_a_library_file_writes_the_library_form(linked):
    srv, _case, path, _ = linked
    srv.edit_online(1, time="2040")
    assert cs.check(srv, path).state == "online_ahead"
    cs.pull(srv, path)
    assert nodes(path)["desiccant_material"]["library"] == "Zeolite_13X_0001"
    assert "time: '2040'" in cs.study_path_for(path).read_text()
    assert cs.check(srv, path).state == "in_sync"


def test_cli_library_and_overrides(linked, monkeypatch, capsys):
    srv, case, path, _ = linked
    api = type("Api", (), {"v2": srv})()
    srv.set_return_format = lambda fmt: None
    monkeypatch.setattr("prisma_api.init", lambda local_dev=False: api)
    assert cs.main(["library", str(case), "--dev"]) == 0
    assert "library form of build 1" in capsys.readouterr().out
    edit_links(path)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert cs.main(["fork", str(path), "--dev", "--yes"], material_reader=read_local) == 2
    assert "need an answer" in capsys.readouterr().err
    assert cs.main(["fork", str(path), "--dev", "--yes", "--overrides", "accept"], material_reader=read_local) == 0
    assert "sending as a new record derived from it" in capsys.readouterr().out


# ── Client calls ────────────────────────────────────────────────────────────────

@resp_lib.activate
def test_library_endpoints():
    api = PrismaAPIv2(key="k", dev=False, return_format="json")
    resp_lib.add(resp_lib.GET, "https://prisma-platform.org/api/v2/study-builds/4/library/",
                 json={"graph": {}, "refs": [{"kind": "material"}]})
    resp_lib.add(resp_lib.POST, "https://prisma-platform.org/api/v2/library-refs/",
                 json={"refs": [{"ok": True, "data_text": '{"a": 1e30}'}, {"ok": False, "error": "x"}]},
                 match=[resp_lib.matchers.json_params_matcher({"refs": [{"$material": "M", "hash": "abcdef"},
                                                                        {"$material": "N", "record": 1}]})])
    assert api.get_study_build_library(4)["refs"][0]["kind"] == "material"
    out = api.resolve_library_refs([{"$material": "M", "hash": "abcdef"}, {"$material": "N", "record": 1}])
    assert isinstance(out[0]["data"]["a"], float) and out[1]["ok"] is False


@resp_lib.activate
def test_library_name_endpoints():
    api = PrismaAPIv2(key="k", dev=False, return_format="json")
    base = "https://prisma-platform.org/api/v2/library-names/"
    resp_lib.add(resp_lib.POST, "https://prisma-platform.org/api/v2/library-refs/",
                 json={"refs": [{"ok": True, "name": "fan_0001", "data_text": "{}"}]},
                 match=[resp_lib.matchers.json_params_matcher({"refs": ["fan_0001"]})])
    resp_lib.add(resp_lib.GET, base, json={"count": 1, "records": [{"name": "fan_0001"}]},
                 match=[resp_lib.matchers.query_param_matcher({"q": "fan", "limit": "500", "offset": "0"})])
    resp_lib.add(resp_lib.GET, base + "fan_0001/", json={"name": "fan_0001", "records": []})
    resp_lib.add(resp_lib.PATCH, base + "fan_0001/", json={"name": "fan_0001", "nice_name": "fan.small"},
                 match=[resp_lib.matchers.json_params_matcher({"nice_name": "fan.small"})])
    assert api.resolve_library_refs(["fan_0001"])[0]["data"] == {}
    assert api.list_library_names(q="fan")["records"][0]["name"] == "fan_0001"
    assert api.get_library_name("fan_0001")["records"] == []
    assert api.rename_library_name("fan_0001", "fan.small")["nice_name"] == "fan.small"
