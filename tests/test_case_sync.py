"""prisma_api.case_sync / prisma-case: link file, ahead/behind detection, push, publish, pull, fork; study-build client calls."""
import copy
import hashlib
import json
import re

import pytest
import requests
import responses as resp_lib

from prisma_api import PrismaAPIv2, PrismaConflictError
from prisma_api import case_sync as cs

BASE = "https://prisma-platform.org/api/v2/study-builds/"


def graph(**over):
    doc = {"format": cs.GRAPH_FORMAT, "template_id": "dac_mini", "label": None, "description": None,
           "evidence_refs": [], "warnings": [], "gaps": [],
           "graph": {"nodes": [{"node_id": "plant", "model_path": "prisma_v2.tea.plant", "config": {"hours_per_year": 8500}},
                               {"node_id": "contactor", "model_path": "prisma_v2.process.models.adsorber", "config": {}},
                               {"node_id": "tea", "model_path": "prisma_v2.tea", "role": "economics", "config": {}}],
                     "edges": [{"src_node_id": "plant", "dst_node_id": "contactor", "stream_id": "air", "lca_spec": None}]}}
    doc.update(over)
    return doc


class FakeServer:
    """The study-build endpoints in memory: a design is (graph, study); edits online change its hash."""

    def __init__(self):
        self.builds, self.next_id = {}, 1
        self._dev, self._dev_host_port = True, "8021"

    def _hash(self, b):
        return hashlib.sha256(json.dumps([b["graph"], b["study"]], sort_keys=True).encode()).hexdigest()

    def _out(self, b):
        return {"id": b["id"], "status": b["status"], "design_hash": self._hash(b), "fixes": [], "warns": [],
                "client": b["client"], "state": {"graph": b["graph"], "study": b["study"], "aud": b.get("aud")}, "urls": {"edit": f"http://x/studies/builder-next/{b['id']}/"},
                "analysis": {"id": 9, "name": "s", "url": "http://x/studies/9/"} if b["status"] == "published" else None}

    def get_study_build(self, pk):
        if pk not in self.builds:
            r = requests.Response()
            r.status_code = 404
            raise requests.HTTPError("404", response=r)
        return self._out(self.builds[pk])

    def create_study_build(self, graph=None, study=None, client=None, state=None, dry_run=False):
        if dry_run:
            b = {"graph": graph, "study": study or {}}
            return {"dry_run": True, "design_hash": self._hash(b), "fixes": [], "warns": [], "state": b}
        b = {"id": self.next_id, "status": "draft", "graph": copy.deepcopy(graph), "study": copy.deepcopy(study or {}),
             "client": client, "forked_from": None}
        self.next_id += 1
        self.builds[b["id"]] = b
        return self._out(b)

    def update_study_build(self, pk, base_hash, graph=None, study=None, client=None, **_):
        b = self.builds[pk]
        if b["status"] != "draft" or base_hash != self._hash(b):
            raise PrismaConflictError("409", {"conflict": "online_changed"})
        b.update(graph=copy.deepcopy(graph), study=copy.deepcopy(study or {}), client=client)
        return self._out(b)

    def publish_study_build(self, pk, base_hash):
        b = self.builds[pk]
        assert base_hash == self._hash(b)
        b["status"] = "published"
        return self._out(b)

    def fork_study_build(self, pk, name=None, graph=None, study=None, client=None, **_):
        out = self.create_study_build(graph, study, client)
        self.builds[out["id"]]["forked_from"] = pk
        return out

    def get_study_build_graph(self, pk):
        b = self.builds[pk]
        return {"graph": copy.deepcopy(b["graph"]), "study": copy.deepcopy(b["study"]), "placeholders": [],
                "design_hash": self._hash(b)}

    def edit_online(self, pk, **study):
        self.builds[pk]["study"].update(study)

    def resave_on_page(self, pk):
        """What the browser does when the page saves a build again: a view setting changes and 40000.0 -> 40000."""
        ints = lambda v: (int(v) if isinstance(v, float) and v.is_integer() else
                          {k: ints(x) for k, x in v.items()} if isinstance(v, dict) else
                          [ints(x) for x in v] if isinstance(v, list) else v)
        b = self.builds[pk]
        b.update(graph=ints(b["graph"]), study=ints(b["study"]), aud="guide")


@pytest.fixture
def case(tmp_path):
    folder = tmp_path / "cases" / "dac_mini"
    folder.mkdir(parents=True)
    path = folder / "dac_mini.json"
    path.write_text(json.dumps(graph(), indent=2) + "\n")
    (folder / "dac_mini.study.yaml").write_text("name: DAC mini\ntime: '2030'\n")
    return path


@pytest.fixture
def server():
    return FakeServer()


def edit_local(case, **study_lines):
    p = cs.study_path_for(case)
    p.write_text(p.read_text() + "".join(f"{k}: {v}\n" for k, v in study_lines.items()))


def test_unlinked_then_push_creates_a_draft_and_links_it(case, server):
    assert cs.check(server, case).state == "unlinked"
    entry = cs.push(server, case)
    assert entry["build_id"] == 1 and entry["status"] == "draft"
    link = json.loads(cs.link_path(case).read_text())
    assert link["targets"]["dev:8021"]["build_id"] == 1
    assert "key" not in json.dumps(link).lower()
    assert server.builds[1]["client"]["case_id"] == "dac_mini"
    assert server.builds[1]["study"] == {"name": "DAC mini", "time": "2030"}
    assert cs.check(server, case).state == "in_sync"


def test_client_link_carries_the_checkout_release(case, server):
    """The build's provenance names the case's repo (not its URL), commit and release tag, and the caller's version."""
    import subprocess
    root = case.parents[2]
    git = ["git", "-C", str(root), "-c", "user.email=t@example.com", "-c", "user.name=t"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "remote", "add", "origin", "https://tok@github.com/org/PrISMa-Platform-v2.git"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "case"], check=True)
    subprocess.run([*git, "tag", "v2.0.1"], check=True)
    cs.push(server, case, tool="prisma-v2", tool_version="2.0.1")
    client = server.builds[1]["client"]
    assert (client["tool"], client["tool_version"]) == ("prisma-v2", "2.0.1")
    assert (client["repo"], client["git_tag"]) == ("PrISMa-Platform-v2", "v2.0.1")
    assert client["git_commit"] and "tok" not in json.dumps(client)


def test_client_link_outside_a_checkout_has_no_git_keys(case, server):
    cs.push(server, case)
    assert not {"repo", "git_commit", "git_tag", "tool_version"} & set(server.builds[1]["client"])


def test_local_and_online_changes_are_told_apart(case, server):
    cs.push(server, case)
    edit_local(case, desc="local")
    assert cs.check(server, case).state == "local_ahead"
    cs.push(server, case)
    assert cs.check(server, case).state == "in_sync"
    server.edit_online(1, desc="online")
    st = cs.check(server, case)
    assert (st.state, st.actions) == ("online_ahead", ["pull"])
    edit_local(case, scen="SSP2-PkBudg500")
    st = cs.check(server, case)
    assert st.state == "diverged" and st.actions == ["fork", "pull", "overwrite"]
    with pytest.raises(cs.SyncError):
        cs.push(server, case)                       # never overwrites unseen


def test_a_build_only_resaved_by_the_page_is_in_step(case, server):
    """Opening a draft on the page re-saves it (whole floats as ints): same values, so not 'online ahead'."""
    doc = graph()
    doc["graph"]["nodes"][0]["config"]["hours_per_year"] = 8500.0
    case.write_text(json.dumps(doc, indent=2) + "\n")
    entry = cs.push(server, case)
    server.resave_on_page(1)
    assert server.get_study_build(1)["design_hash"] != entry["design_hash"]
    assert cs.check(server, case).state == "in_sync"
    entry = cs.push(server, case)                     # nothing sent; the link takes the build's current hash
    assert entry["design_hash"] == server.get_study_build(1)["design_hash"] and len(server.builds) == 1
    server.edit_online(1, desc="a real change")
    assert cs.check(server, case).state == "online_ahead"


def test_push_in_step_refreshes_provenance_from_a_newer_checkout(case, server, monkeypatch):
    monkeypatch.setattr(cs, "_git_commit", lambda folder: "aaa1111")
    cs.push(server, case, tool="prisma-v2")
    assert server.builds[1]["client"]["git_commit"] == "aaa1111"
    calls = []
    real = server.update_study_build
    server.update_study_build = lambda *a, **k: calls.append(1) or real(*a, **k)
    cs.push(server, case, tool="prisma-v2")
    assert calls == []                                # same checkout: nothing to send
    monkeypatch.setattr(cs, "_git_commit", lambda folder: "bbb2222")
    monkeypatch.setattr(cs, "_git_tag", lambda folder: "v2.0.2")
    assert cs.provenance_changes(server.get_study_build(1), {"git_commit": "bbb2222", "git_tag": "v2.0.2"}) == \
        {"git_commit": ("aaa1111", "bbb2222")}        # a key the build lacks counts only for git_commit
    cs.push(server, case, tool="prisma-v2")
    assert calls == [1] and server.builds[1]["client"]["git_commit"] == "bbb2222"
    assert server.builds[1]["client"]["git_tag"] == "v2.0.2" and cs.check(server, case).state == "in_sync"


def test_publish_then_local_change_needs_a_fork(case, server):
    entry = cs.push(server, case, publish=True)
    assert entry["status"] == "published" and entry["study_url"]
    edit_local(case, desc="after publishing")
    st = cs.check(server, case)
    assert (st.state, st.actions) == ("local_ahead", ["fork"])
    with pytest.raises(cs.SyncError):
        cs.push(server, case)
    entry = cs.fork(server, case)
    assert entry["build_id"] == 2 and entry["history"] == [1]
    assert server.builds[2]["forked_from"] == 1 and server.builds[2]["study"]["desc"] == "after publishing"
    assert cs.check(server, case).state == "in_sync"


def test_pull_writes_the_case_in_its_own_layout(case, server):
    cs.push(server, case)
    online = server.builds[1]["graph"]
    online["graph"]["nodes"].reverse()              # the server may order nodes differently
    online["graph"]["nodes"][0]["config"] = {"t_des": 370}
    server.edit_online(1, desc="online")
    cs.pull(server, case)
    doc = json.loads(case.read_text())
    assert [n["node_id"] for n in doc["graph"]["nodes"]] == ["plant", "contactor", "tea"]
    assert doc["graph"]["nodes"][2]["config"] == {"t_des": 370}
    assert list(doc) == list(graph())
    assert case.read_text().endswith("}\n")
    assert "desc: online" in cs.study_path_for(case).read_text()
    assert cs.check(server, case).state == "in_sync"


def test_pull_refuses_to_discard_local_changes(case, server):
    cs.push(server, case)
    server.edit_online(1, desc="online")
    edit_local(case, scen="x")
    with pytest.raises(cs.SyncError, match="discard"):
        cs.pull(server, case)
    cs.pull(server, case, force=True)
    assert cs.check(server, case).state == "in_sync"


def test_missing_build_relinks_on_push(case, server):
    cs.push(server, case)
    del server.builds[1]
    assert cs.check(server, case).state == "missing"
    entry = cs.push(server, case)
    assert entry["build_id"] == 2 and entry["history"] == [1]


def test_overwrite_a_draft_that_changed_online(case, server):
    cs.push(server, case)
    server.edit_online(1, desc="online")
    edit_local(case, desc="local")
    cs.push(server, case, overwrite=True)
    assert server.builds[1]["study"]["desc"] == "local"


def test_unknown_study_keys_and_wrong_formats_are_refused(case, server):
    edit_local(case, colour="red")
    with pytest.raises(cs.SyncError, match="unknown study settings"):
        cs.load_case(case)
    case.write_text(json.dumps({"format": "other"}))
    with pytest.raises(cs.SyncError, match="process_graph"):
        cs.load_case(case)


def test_system_graphs_by_path(case):
    (case.parent / "alt.json").write_text(json.dumps(graph(template_id="alt")))
    edit_local(case, systems="[{name: Alt, graph: alt.json}]")
    _, study = cs.load_case(case)
    assert study["systems"][0]["graph"]["template_id"] == "alt"


def test_cli_without_a_terminal_needs_a_decision(case, server, monkeypatch, capsys):
    cs.push(server, case)
    server.edit_online(1, desc="online")
    edit_local(case, desc="local")

    class Api:
        v2 = server
    monkeypatch.setattr("prisma_api.init", lambda local_dev=False: Api)
    server.set_return_format = lambda fmt: None
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert cs.main(["publish", str(case), "--dev"]) == 2
    assert "on-conflict" in capsys.readouterr().err
    assert cs.main(["publish", str(case), "--dev", "--on-conflict", "fork", "--yes"]) == 0
    assert server.builds[2]["forked_from"] == 1


def test_cli_repush_after_viewing_and_a_new_commit(case, server, monkeypatch, capsys):
    """The demo loop: push, open the draft on the page, commit, push again -> the draft's provenance is refreshed."""
    class Api:
        v2 = server
    monkeypatch.setattr("prisma_api.init", lambda local_dev=False: Api)
    server.set_return_format = lambda fmt: None
    monkeypatch.setattr(cs, "_git_commit", lambda folder: "aaa1111")
    assert cs.main(["push", str(case), "--dev", "--yes"], tool="prisma-v2") == 0
    server.resave_on_page(1)
    assert cs.main(["push", str(case), "--dev", "--yes"], tool="prisma-v2") == 0
    assert "nothing to send" in capsys.readouterr().out
    assert cs.read_link(case, "dev:8021")["design_hash"] == server.get_study_build(1)["design_hash"]
    monkeypatch.setattr(cs, "_git_commit", lambda folder: "bbb2222")
    assert cs.main(["push", str(case), "--dev", "--yes"], tool="prisma-v2", tool_version="2.0.1") == 0
    assert "pushed" in capsys.readouterr().out
    assert (server.builds[1]["client"]["git_commit"], len(server.builds)) == ("bbb2222", 1)


def test_install_skill(tmp_path):
    dest = cs.install_skill(tmp_path)
    assert (dest / "SKILL.md").read_text().startswith("---\nname: prisma-case")
    with pytest.raises(FileExistsError):
        cs.install_skill(tmp_path)


# ── HTTP client methods ──────────────────────────────────────────────────────

@pytest.fixture
def api():
    return PrismaAPIv2(key="test-api-key", dev=False, return_format="json")


@resp_lib.activate
def test_create_sends_graph_study_and_client(api):
    resp_lib.add(resp_lib.POST, BASE, json={"id": 1, "design_hash": "h"}, status=201,
                 match=[resp_lib.matchers.header_matcher({"X-API-Key": "test-api-key"}),
                        resp_lib.matchers.json_params_matcher({"graph": graph(), "study": {"name": "x"},
                                                              "client": {"case_id": "c"}})])
    assert api.create_study_build(graph=graph(), study={"name": "x"}, client={"case_id": "c"})["id"] == 1


@resp_lib.activate
def test_dry_run_flag(api):
    resp_lib.add(resp_lib.POST, BASE, json={"dry_run": True},
                 match=[resp_lib.matchers.query_param_matcher({"dry_run": "true"})])
    assert api.create_study_build(graph=graph(), dry_run=True)["dry_run"]


@resp_lib.activate
def test_conflict_raises_with_the_current_build(api):
    resp_lib.add(resp_lib.PUT, BASE + "4/", status=409,
                 json={"detail": "changed", "conflict": "online_changed", "build": {"id": 4, "design_hash": "new"}})
    with pytest.raises(PrismaConflictError) as err:
        api.update_study_build(4, "old", graph=graph())
    assert err.value.conflict == "online_changed" and err.value.build["design_hash"] == "new"


@resp_lib.activate
def test_forbidden_is_an_http_error_with_the_server_message(api):
    resp_lib.add(resp_lib.GET, BASE + "catalogue/", status=403,
                 json={"detail": "The study builder API is restricted to the case study builder team."})
    with pytest.raises(requests.HTTPError, match="restricted"):
        api.study_build_catalogue()


@resp_lib.activate
def test_publish_fork_graph_and_status_paths(api):
    resp_lib.add(resp_lib.POST, BASE + "4/publish/", json={"status": "published"},
                 match=[resp_lib.matchers.json_params_matcher({"base_hash": "h"})])
    resp_lib.add(resp_lib.POST, BASE + "4/fork/", json={"id": 5}, status=201,
                 match=[resp_lib.matchers.json_params_matcher({"name": "N"})])
    resp_lib.add(resp_lib.GET, BASE + "4/graph/", json={"graph": {}})
    resp_lib.add(resp_lib.POST, BASE + "4/status/", json={"status": "abandoned"},
                 match=[resp_lib.matchers.json_params_matcher({"action": "abandon"})])
    assert api.publish_study_build(4, "h")["status"] == "published"
    assert api.fork_study_build(4, name="N")["id"] == 5
    assert api.get_study_build_graph(4) == {"graph": {}}
    assert api.set_study_build_status(4, "abandon")["status"] == "abandoned"


def test_exactly_one_design(api):
    with pytest.raises(ValueError):
        api.create_study_build()
    with pytest.raises(ValueError):
        api.create_study_build(graph=graph(), state={})


# ── resolve: $data / $request inputs ─────────────────────────────────────────

API_V2 = "https://prisma-platform.org/api/v2"
DENSITY = "/material/property/pure#density"
SPEC = {"get": "/cost-indices/", "params": {"year": 2024}, "take": "/results/0/CEPCI", "unit": "1"}
ZEOPP = {"endpoint": "/api/v2/carbon-zeopp/", "group": "science", "views": [{
    "server_status": "live record", "paths": ["/api/v2/carbon-zeopp/"],
    "read": {"path": "/carbon-zeopp/", "results": "results", "table": "Carbon_ZeoPP",
             "filters": {"material": "mof"}, "row": {"id": "id", "material": "mof"}},
    "blocks": ["dset", "ppure"],
    "fields": [{"field": "id", "seen": "both", "relation": "close", "key": {"block": "dset", "group": "Keys", "item": "id"}},
               {"field": "mof", "seen": "both", "relation": "close", "key": {"block": "dset", "group": "Keys", "item": "+material"}},
               {"field": "Density_g_per_cm3", "seen": "both", "relation": "close", "unit": "g/cm3",
                "key": {"block": "ppure", "group": "All phases", "item": "density"}}]}]}
PRICE = "/cost/operating/price-record#price"
PRICES = {"endpoint": "/api/v2/region-costs/", "group": "tea_lca", "views": [{
    "server_status": "live record", "paths": ["/api/v2/region-costs/"],
    "read": {"path": "/region-costs/", "results": "results", "row": {"id": "id", "price_year": "Year"}},
    "blocks": ["tprc", "tpb", "pval"],
    "fields": [{"field": "Value", "seen": "both", "relation": "close", "unit_field": "Units",
                "key": {"block": "tprc", "group": "Keys", "item": "price"}},
               {"field": "Units", "seen": "both", "relation": "close", "key": {"block": "pval", "group": "Keys", "item": "unit"}},
               {"field": "Year", "seen": "both", "relation": "close",
                "key": {"block": "tpb", "group": "Keys", "item": "price year · calendar year; a period is its low and high"}}]}]}


@pytest.fixture
def ref_maps(tmp_path, monkeypatch):
    import shutil

    import yaml

    from prisma_api import data_access as da
    folder = tmp_path / "mappings"
    folder.mkdir()
    for name in ("items.csv", "SOURCE.json"):
        shutil.copy(da.FOLDER / name, folder / name)
    (folder / "carbon-zeopp.yaml").write_text(yaml.safe_dump(ZEOPP, sort_keys=False), encoding="utf-8")
    (folder / "region-costs.yaml").write_text(yaml.safe_dump(PRICES, sort_keys=False), encoding="utf-8")
    monkeypatch.setattr(da, "_package_maps", lambda: da._load(folder))


def ref_doc():
    doc = graph()
    doc["graph"]["nodes"][0]["config"]["cepci"] = {"$request": SPEC}
    doc["graph"]["nodes"][1]["config"] = {
        "rho": {"$data": DENSITY, "material": "LAGNAK"},
        "sorbent": {"$data": "/material/property", "name": "LAGNAK", "binding": "sorbent", "override": {"cp": 0.9}}}
    return doc


@pytest.fixture
def ref_case(tmp_path):
    folder = tmp_path / "cases" / "dac_ref"
    folder.mkdir(parents=True)
    (folder / "bindings.yaml").write_text(f"sorbent:\n  rho: {{key: '{DENSITY}', unit: kg/m3}}\n", encoding="utf-8")
    path = folder / "dac_ref.json"
    path.write_text(json.dumps(ref_doc(), indent=2) + "\n")
    return path


def add_cloud(density=1.2, cepci=800.0):
    resp_lib.add(resp_lib.GET, f"{API_V2}/cost-indices/", json={"results": [{"year": 2024, "CEPCI": cepci}]},
                 match=[resp_lib.matchers.query_param_matcher({"year": "2024"})])
    resp_lib.add(resp_lib.GET, f"{API_V2}/carbon-zeopp/", json={"results": [{"id": 1, "mof": "LAGNAK", "Density_g_per_cm3": density}]},
                 match=[resp_lib.matchers.query_param_matcher({"mof": "LAGNAK"})])
    resp_lib.add(resp_lib.GET, f"{API_V2}/table-timestamps/", json={"timestamps": {"Carbon_ZeoPP": "2026-11-01T10:00:00Z"}})


@resp_lib.activate
def test_resolve_writes_the_resolved_case_and_the_lock(ref_maps, ref_case, api, tmp_path):
    add_cloud()
    lock = cs.resolve(api, ref_case, ref_case.with_name("bindings.yaml"))
    resolved_path = ref_case.with_name("dac_ref" + cs.RESOLVED_SUFFIX)
    lock_path = ref_case.with_name("dac_ref" + cs.LOCK_SUFFIX)
    resolved = json.loads(resolved_path.read_text())
    assert resolved_path.read_text() == json.dumps(resolved, indent=2) + "\n"
    assert lock_path.read_text() == json.dumps(lock, indent=2) + "\n"
    assert resolved["graph"]["nodes"][0]["config"] == {"hours_per_year": 8500, "cepci": 800.0}
    cfg = resolved["graph"]["nodes"][1]["config"]
    assert cfg["rho"] == 1.2 and cfg["sorbent"] == {"rho": pytest.approx(1200.0), "cp": 0.9}
    assert [r["path"] for r in lock["references"]] == [
        "/graph/nodes/0/config/cepci", "/graph/nodes/1/config/rho", "/graph/nodes/1/config/sorbent"]
    assert lock["references"][1]["rows"][0]["table_timestamp"] == "2026-11-01T10:00:00Z"
    assert json.loads(ref_case.read_text()) == ref_doc()
    out = tmp_path / "out"
    cs.resolve(api, ref_case, {"sorbent": {"rho": DENSITY}}, out=out)
    assert json.loads((out / "dac_ref.resolved.json").read_text())["graph"]["nodes"][1]["config"]["sorbent"] == {
        "rho": 1.2, "cp": 0.9}
    assert (out / "dac_ref.lock.json").is_file()


@resp_lib.activate
def test_lock_changes_lists_changed_values_and_rows(ref_maps, ref_case, api):
    with pytest.raises(cs.SyncError, match="no lock file"):
        cs.lock_changes(api, ref_case, ref_case.with_name("bindings.yaml"))
    add_cloud()
    cs.resolve(api, ref_case, ref_case.with_name("bindings.yaml"))
    lock_path = ref_case.with_name("dac_ref.lock.json")
    before = lock_path.read_text(), ref_case.with_name("dac_ref.resolved.json").read_text()
    assert cs.lock_changes(api, ref_case, ref_case.with_name("bindings.yaml")) == []
    resp_lib.reset()
    add_cloud(density=1.3)
    changes = cs.lock_changes(api, ref_case, ref_case.with_name("bindings.yaml"))
    assert [c["path"] for c in changes] == ["/graph/nodes/1/config/rho", "/graph/nodes/1/config/sorbent"]
    assert (changes[0]["was"]["value"], changes[0]["now"]["value"]) == (1.2, 1.3)
    assert changes[0]["was"]["hashes"] != changes[0]["now"]["hashes"]
    assert (lock_path.read_text(), ref_case.with_name("dac_ref.resolved.json").read_text()) == before


@resp_lib.activate
def test_cli_resolve_and_check(ref_maps, ref_case, api, monkeypatch, capsys):
    class Api:
        v2 = api
    monkeypatch.setattr("prisma_api.init", lambda local_dev=False: Api)
    binding = str(ref_case.with_name("bindings.yaml"))
    add_cloud()
    assert cs.main(["resolve", str(ref_case), "--binding", binding]) == 0
    out = capsys.readouterr().out
    assert "dac_ref.resolved.json" in out and "dac_ref.lock.json" in out and "references: 3" in out
    assert cs.main(["resolve", str(ref_case), "--binding", binding, "--check"]) == 0
    assert "in step with the lock" in capsys.readouterr().out
    resp_lib.reset()
    add_cloud(cepci=810.0)
    assert cs.main(["resolve", str(ref_case), "--binding", binding, "--check"]) == 1
    assert "/graph/nodes/0/config/cepci: 800.0 -> 810.0" in capsys.readouterr().out
    assert cs.main(["resolve", str(ref_case), "--binding", binding, "--check", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)[0]["now"]["value"] == 810.0
    assert cs.main(["resolve", str(ref_case), "--json"]) == 2
    assert "binding 'sorbent' is not in the bindings" in capsys.readouterr().err


@resp_lib.activate
def test_lock_changes_lists_a_row_change_with_the_same_value(ref_maps, ref_case, api, monkeypatch, capsys):
    binding = ref_case.with_name("bindings.yaml")
    add_cloud()
    cs.resolve(api, ref_case, binding)
    resp_lib.reset()
    resp_lib.add(resp_lib.GET, f"{API_V2}/cost-indices/", json={"results": [{"year": 2024, "CEPCI": 800.0}]})
    resp_lib.add(resp_lib.GET, f"{API_V2}/carbon-zeopp/",
                 json={"results": [{"id": 1, "mof": "LAGNAK", "Density_g_per_cm3": 1.2, "Round": 2}]})
    resp_lib.add(resp_lib.GET, f"{API_V2}/table-timestamps/", json={"timestamps": {"Carbon_ZeoPP": "2026-11-01T10:00:00Z"}})
    changes = cs.lock_changes(api, ref_case, binding)
    assert [c["path"] for c in changes] == ["/graph/nodes/1/config/rho", "/graph/nodes/1/config/sorbent"]
    assert changes[0]["was"]["value"] == changes[0]["now"]["value"] == 1.2
    assert changes[0]["was"]["hashes"] != changes[0]["now"]["hashes"]

    class Api:
        v2 = api
    monkeypatch.setattr("prisma_api.init", lambda local_dev=False: Api)
    assert cs.main(["resolve", str(ref_case), "--binding", str(binding), "--check"]) == 1
    assert "/graph/nodes/1/config/rho: 1.2 -> 1.2 (rows changed)" in capsys.readouterr().out


@resp_lib.activate
def test_a_case_without_references_resolves_to_an_empty_lock(api, tmp_path):
    path = tmp_path / "plain.json"
    path.write_text(json.dumps(graph(), indent=2) + "\n")
    assert cs.resolve(api, path)["references"] == []
    assert json.loads(path.with_name("plain.resolved.json").read_text()) == graph()
    assert cs.lock_changes(api, path) == []


def test_a_file_that_is_not_a_lock_is_a_sync_error(api, tmp_path, monkeypatch, capsys):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(graph()) + "\n")
    class Api:
        v2 = api
    monkeypatch.setattr("prisma_api.init", lambda local_dev=False: Api)
    for text in ("[]", '{"references": [{"value": 1}]}', '{"references": 3}',
                 '{"references": [{"path": "/a", "binding": {}, "reference": {"$data": "/b"}}]}'):
        path.with_name("bad.lock.json").write_text(text)
        with pytest.raises(cs.SyncError, match="is not a lock file"):
            cs.lock_changes(api, path)
        assert cs.main(["resolve", str(path), "--check"]) == 2
        assert "is not a lock file" in capsys.readouterr().err
        assert cs.main(["resolve", str(path)]) == 2
        assert "is not a lock file" in capsys.readouterr().err


def test_a_file_that_cannot_be_written_is_a_sync_error(tmp_path, monkeypatch):
    path = tmp_path / "x.lock.json"
    path.write_text("{}")

    def locked(self, target):
        raise PermissionError("Access is denied")
    monkeypatch.setattr(cs.Path, "replace", locked)
    with pytest.raises(cs.SyncError, match="cannot write"):
        cs._write_json(path, {"a": 2})
    assert [p.name for p in tmp_path.iterdir()] == ["x.lock.json"]


def test_a_folder_that_cannot_be_made_is_a_sync_error(tmp_path):
    (tmp_path / "file").write_text("")
    with pytest.raises(cs.SyncError, match="cannot write"):
        cs._write_json(tmp_path / "file" / "sub" / "x.lock.json", {"a": 2})


def files_of(folder):
    return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in sorted(folder.iterdir())}


def edit_case(path, hours):
    doc = json.loads(path.read_text())
    doc["graph"]["nodes"][0]["config"]["hours_per_year"] = hours
    path.write_text(json.dumps(doc, indent=2) + "\n")


@resp_lib.activate
def test_load_resolved_needs_the_lock_in_step(ref_maps, ref_case, api, tmp_path):
    plain = tmp_path / "plain.json"
    plain.write_text(json.dumps(graph()) + "\n")
    assert cs.load_resolved(plain) == graph()
    plain.write_text(json.dumps({**graph(), "study": {"note": {"$data": DENSITY}}}) + "\n")
    assert cs.load_resolved(plain) == {**graph(), "study": {"note": {"$data": DENSITY}}}
    with pytest.raises(cs.SyncError, match=re.escape(f"run prisma-case resolve {ref_case}")):
        cs.load_resolved(ref_case)
    add_cloud()
    cs.resolve(api, ref_case, ref_case.with_name("bindings.yaml"))
    resolved_path = ref_case.with_name("dac_ref.resolved.json")
    text = resolved_path.read_text()
    assert cs.load_resolved(ref_case) == json.loads(text)
    resolved_path.write_text(text.replace("800.0", "801.0"))
    with pytest.raises(cs.SyncError, match="is not in step"):
        cs.load_resolved(ref_case)
    resolved_path.write_text(text)
    edit_case(ref_case, 8000)
    with pytest.raises(cs.SyncError, match="is not in step"):
        cs.load_resolved(ref_case)


@resp_lib.activate
def test_resolve_in_step_sends_no_request_and_writes_nothing(ref_maps, ref_case, api):
    binding = ref_case.with_name("bindings.yaml")
    add_cloud()
    lock = cs.resolve(api, ref_case, binding)
    assert not list(ref_case.parent.glob("*.tmp"))
    before = files_of(ref_case.parent)
    resp_lib.reset()
    assert cs.resolve(None, ref_case, binding) == lock
    assert len(resp_lib.calls) == 0 and files_of(ref_case.parent) == before


@resp_lib.activate
def test_resolve_after_a_case_edit_stops_at_a_cloud_change_until_upgrade(ref_maps, ref_case, api):
    binding = ref_case.with_name("bindings.yaml")
    add_cloud()
    cs.resolve(api, ref_case, binding)
    edit_case(ref_case, 8000)
    before = files_of(ref_case.parent)
    resp_lib.reset()
    add_cloud(density=1.3)
    with pytest.raises(cs.LockChanged, match="--upgrade") as err:
        cs.resolve(api, ref_case, binding)
    assert [(c["path"], c["cause"]) for c in err.value.changes] == [
        ("/graph/nodes/1/config/rho", "cloud"), ("/graph/nodes/1/config/sorbent", "cloud"), ("", "case")]
    assert files_of(ref_case.parent) == before
    lock = cs.resolve(api, ref_case, binding, upgrade=True)
    assert lock["references"][1]["value"] == 1.3
    assert json.loads(ref_case.with_name("dac_ref.lock.json").read_text()) == lock
    assert cs.load_resolved(ref_case)["graph"]["nodes"][1]["config"]["rho"] == 1.3


@resp_lib.activate
def test_a_case_edit_without_a_cloud_change_is_written(ref_maps, ref_case, api):
    binding = ref_case.with_name("bindings.yaml")
    add_cloud()
    cs.resolve(api, ref_case, binding)
    edit_case(ref_case, 8000)
    assert cs.lock_changes(api, ref_case, binding) == [{"path": "", "cause": "case", "was": None, "now": None}]
    cs.resolve(api, ref_case, binding)
    assert cs.load_resolved(ref_case)["graph"]["nodes"][0]["config"]["hours_per_year"] == 8000


@resp_lib.activate
def test_a_binding_table_change_has_the_cause_case(ref_maps, ref_case, api):
    add_cloud()
    cs.resolve(api, ref_case, ref_case.with_name("bindings.yaml"))
    changes = cs.lock_changes(api, ref_case, {"sorbent": {"rho": DENSITY}})
    assert [(c["path"], c["cause"]) for c in changes] == [("/graph/nodes/1/config/sorbent", "case")]
    assert cs.resolve(api, ref_case, {"sorbent": {"rho": DENSITY}})["references"][2]["binding"] == {"rho": DENSITY}


@resp_lib.activate
def test_a_study_filter_change_has_the_cause_case(ref_maps, api, tmp_path):
    doc = graph()
    doc["graph"]["nodes"][0]["config"]["price"] = {"$data": PRICE}
    doc["study"] = {"price_year": 2030}
    path = tmp_path / "priced.json"
    path.write_text(json.dumps(doc) + "\n")
    resp_lib.add(resp_lib.GET, f"{API_V2}/region-costs/", json={"results": [
        {"id": 1, "Value": 0.18, "Units": "GBP/kWh", "Year": 2030}, {"id": 2, "Value": 0.25, "Units": "GBP/kWh", "Year": 2040}]})
    assert cs.resolve(api, path)["references"][0]["value"] == 0.18
    doc["study"]["price_year"] = 2040
    path.write_text(json.dumps(doc) + "\n")
    changes = cs.lock_changes(api, path)
    assert [(c["path"], c["cause"], c["was"]["value"], c["now"]["value"]) for c in changes] == [
        ("/graph/nodes/0/config/price", "case", 0.18, 0.25)]
    assert cs.resolve(api, path)["references"][0]["value"] == 0.25


@resp_lib.activate
def test_cli_resolve_connects_only_to_send_a_request(ref_maps, ref_case, api, monkeypatch, capsys):
    class Api:
        v2 = api

    def init(local_dev=False):
        print("prisma_api: connected to PRODUCTION API")
        return Api

    def no_init(local_dev=False):
        raise AssertionError("an in-step resolve connected")
    monkeypatch.setattr("prisma_api.init", init)
    binding = str(ref_case.with_name("bindings.yaml"))
    add_cloud()
    assert cs.main(["resolve", str(ref_case), "--binding", binding, "--json"]) == 0
    out = capsys.readouterr()
    assert json.loads(out.out)["references"] == 3 and "connected" in out.err
    monkeypatch.setattr("prisma_api.init", no_init)
    assert cs.main(["resolve", str(ref_case), "--binding", binding, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["references"] == 3


@resp_lib.activate
def test_cli_resolve_exit_codes(ref_maps, ref_case, api, monkeypatch, capsys):
    class Api:
        v2 = api
    monkeypatch.setattr("prisma_api.init", lambda local_dev=False: Api)
    binding = str(ref_case.with_name("bindings.yaml"))
    add_cloud()
    assert cs.main(["resolve", str(ref_case), "--binding", binding]) == 0
    capsys.readouterr()
    edit_case(ref_case, 8000)
    resp_lib.reset()
    add_cloud(density=1.3)
    assert cs.main(["resolve", str(ref_case), "--binding", binding]) == 1
    out = capsys.readouterr()
    assert "  cloud: /graph/nodes/1/config/rho: 1.2 -> 1.3" in out.out
    assert "  case: the case changed outside its references" in out.out and "--upgrade" in out.err
    assert cs.main(["resolve", str(ref_case), "--binding", binding, "--upgrade"]) == 0
    resp_lib.reset()
    resp_lib.add(resp_lib.GET, f"{API_V2}/cost-indices/", status=500)
    assert cs.main(["resolve", str(ref_case), "--binding", binding, "--upgrade"]) == 2
    assert "500 Server Error" in capsys.readouterr().err
    resp_lib.reset()
    assert cs.main(["resolve", str(ref_case), "--binding", binding, "--check"]) == 2
    assert "Connection refused" in capsys.readouterr().err
