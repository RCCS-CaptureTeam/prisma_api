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
    """The fake study-build server with the record tables and the library endpoints, as prisma_cloud answers."""

    def __init__(self):
        super().__init__()
        self.records, self.uses, self.sent = {}, {}, []

    def _store(self, key, data_text, kind="inline", source="", derived=None):
        recs = self.records.setdefault(key, [])
        h = canonical_hash(json.loads(data_text))
        for r in recs:
            if r["content_hash"] == h:
                return r, False
        r = {"number": len(recs) + 1, "content_hash": h, "data_text": data_text, "kind": kind, "source": source,
             "history": f"r{len(recs) + 1} derived from r{derived['record']}" if derived else ""}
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
            out_m.append({"name": m["name"], "node_id": m["node_id"], "record": r["number"], "record_created": new})
        for e in equipment or []:
            name = f"{client['case_id']}/{e['node_id']}"
            r, new = self._store(("equipment", name), e.get("data_text") or json.dumps(e["config"]),
                                 derived=e.get("derived_from"))
            uses.setdefault(e["node_id"], ("equipment", name, r))
            out_e.append({"tag": e["node_id"], "node_id": e["node_id"], "class": None, "lumped_classes": [],
                          "record": r["number"], "record_created": new})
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

    def _short(self, key, r):
        n = 6
        while any(o is not r and o["content_hash"].startswith(r["content_hash"][:n]) for o in self.records[key]):
            n += 1
        return r["content_hash"][:n]

    def get_study_build_library(self, pk):
        out = self.get_study_build_graph(pk)
        refs = []
        for node in out["graph"]["graph"]["nodes"]:
            use = self.uses.get(pk, {}).get(node["node_id"])
            if not use:
                continue
            kind, name, r = use
            link = {f"${kind}": name, "record": r["number"], "hash": self._short((kind, name), r)}
            if r["history"]:
                link["history"] = r["history"]
            if kind == "material":
                block = node["config"]["material"]
                if r["kind"] == "store":
                    link.update({k: v for k, v in block.items() if k != "material_id"})
                elif block != json.loads(r["data_text"]):
                    continue
                node["config"]["material"] = link
            elif node["config"] and node["config"] == json.loads(r["data_text"]):
                node["config"] = link
            else:
                continue
            refs.append({"kind": kind, "node_id": node["node_id"], **link})
        return {**out, "refs": refs}

    def resolve_library_refs(self, refs):
        out = []
        for ref in refs:
            kind = "material" if "$material" in ref else "equipment"
            recs = self.records.get((kind, ref[f"${kind}"]), [])
            found = [r for r in recs if r["content_hash"].startswith(ref.get("hash") or "-")] or \
                [r for r in recs if r["number"] == ref.get("record")]
            if len(found) != 1:
                out.append({"ok": False, "error": f"no record of {ref[f'${kind}']}"})
                continue
            r = found[0]
            out.append({"ok": True, "kind": kind, "name": ref[f"${kind}"], "record": r["number"],
                        "content_hash": r["content_hash"], "hash": self._short((kind, ref[f"${kind}"]), r),
                        "record_kind": r["kind"], "source": r["source"], "data_text": r["data_text"],
                        "history": r["history"], "note": ""})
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
    desiccant = n["desiccant_material"]["library"]
    assert set(desiccant) == {"$material", "record", "hash"} and desiccant["record"] == 1
    assert "config" not in n["desiccant_material"]   # nothing added to the record
    assert n["sorbent"]["library"] == {"$material": "LAGNAK_clean", "record": 1,
                                       "hash": n["sorbent"]["library"]["hash"]}
    assert n["sorbent"]["config"] == {"material": {"source": "local"}}   # how the case reads the store
    assert n["co2_compressor"]["library"]["$equipment"] == "dac_mini/co2_compressor"
    assert list(n["co2_compressor"]) == ["node_id", "model_path", "library"]   # in the config's place
    assert n["contactor"]["config"] == {}            # an empty config stays as written
    assert lib.is_library(json.loads(path.read_text())) and len(out["refs"]) == 3
    assert cs.check(srv, path).state == "in_sync"
    assert cs.check(srv, case).state == "in_sync"


def test_a_clean_library_form_expands_to_the_verbose_case(linked):
    srv, case, path, _ = linked
    p = lib.plan(srv, path, json.loads(path.read_text()), ask=None)
    assert p.graph == json.loads(case.read_text()) and not p.derived and not p.messages
    big = {n["node_id"]: n for n in p.graph["graph"]["nodes"]}["co2_compressor"]["config"]["process"]["upper_limit"]
    assert isinstance(big, float)


def test_a_file_in_the_server_layout_reads_the_same(linked):
    srv, case, path, _ = linked
    doc = json.loads(path.read_text())
    inline = lib.inline_links(doc)
    assert not any("library" in n for n in inline["graph"]["nodes"])
    assert {n["node_id"]: n for n in inline["graph"]["nodes"]}["sorbent"]["config"]["material"] == {
        "$material": "LAGNAK_clean", "record": 1, "hash": nodes(path)["sorbent"]["library"]["hash"],
        "source": "local"}
    assert lib.lift_links(inline) == doc
    assert lib.is_library(inline) and lib.links_of(inline) == lib.links_of(doc)
    assert lib.plan(srv, path, inline, ask=None).graph == json.loads(case.read_text())


def test_a_link_in_both_places_or_link_keys_in_the_config_are_refused(linked):
    srv, _case, path, _ = linked
    doc = json.loads(path.read_text())
    node = {n["node_id"]: n for n in doc["graph"]["nodes"]}["co2_compressor"]
    node["config"] = {"$equipment": "dac_mini/co2_compressor", "record": 1}
    with pytest.raises(lib.LibraryError, match="in both 'library' and 'config'"):
        lib.plan(srv, path, doc, ask=None)
    node["config"] = {"record": 2}
    with pytest.raises(lib.LibraryError, match="record belong to the 'library' link"):
        lib.plan(srv, path, doc, ask=None)
    node["library"] = {"name": "x"}
    with pytest.raises(lib.LibraryError, match="must hold one"):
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
    assert p.derived[("equipment", "co2_compressor")]["derived_from"]["name"] == "dac_mini/co2_compressor"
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
    {n["node_id"]: n for n in doc["graph"]["nodes"]}["desiccant_material"]["library"] = \
        {"$material": "Zeolite_13X", "hash": "ffffff"}
    with pytest.raises(lib.LibraryError, match="name no record"):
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
    n = nodes(path)
    assert n["desiccant_material"]["library"] == {
        "$material": "Zeolite_13X", "record": 2, "hash": n["desiccant_material"]["library"]["hash"],
        "history": "r2 derived from r1"}
    assert "config" not in n["desiccant_material"]   # rewritten clean: the values are the new record's
    assert n["co2_compressor"]["library"]["record"] == 2 and "config" not in n["co2_compressor"]
    assert out["library"]["path"] == str(path)
    assert cs.check(srv, path).state == "in_sync"       # the clean file is what the link last wrote
    cs._print_entry("forked", out, type("Args", (), {"json": False})())
    printed = capsys.readouterr().out
    assert "library form: " in printed and "r2 derived from r1" in printed
    again = cs.fork(srv, path, name="again", material_reader=read_local, ask=None)   # clean: nothing to ask
    assert not any("derived_from" in m for m in srv.sent[-1]["materials"])
    assert again["build_id"] == 3


def test_pull_of_a_library_file_writes_the_library_form(linked):
    srv, _case, path, _ = linked
    srv.edit_online(1, time="2040")
    assert cs.check(srv, path).state == "online_ahead"
    cs.pull(srv, path)
    assert nodes(path)["desiccant_material"]["library"]["record"] == 1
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
