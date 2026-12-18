"""prisma_api.case_sync / prisma-case: link file, ahead/behind detection, push, publish, pull, fork; study-build client calls."""
import copy
import hashlib
import json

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
                "revision": b.get("revision", 1), "revision_of": b.get("revision_of"),
                "forked_from": b.get("forked_from"), "forked_from_revision": b.get("forked_from_revision"),
                "client": b["client"], "state": {"graph": b["graph"], "study": b["study"], "aud": b.get("aud")}, "urls": {"edit": f"http://x/studies/builder-next/{b['id']}/"},
                "analysis": {"id": 9, "name": "s", "url": "http://x/studies/9/"} if b["status"] == "published" else None}

    def get_study_build(self, pk):
        if pk not in self.builds:
            r = requests.Response()
            r.status_code = 404
            raise requests.HTTPError("404", response=r)
        return self._out(self.builds[pk])

    def create_study_build(self, graph=None, study=None, client=None, state=None, dry_run=False, **_):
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
        before = self._hash(b)
        b.update(graph=copy.deepcopy(graph), study=copy.deepcopy(study or {}), client=client)
        if self._hash(b) != before:
            b["revision"] = b.get("revision", 1) + 1
        return self._out(b)

    def publish_study_build(self, pk, base_hash):
        b = self.builds[pk]
        assert base_hash == self._hash(b)
        b["status"] = "published"
        return self._out(b)

    def fork_study_build(self, pk, name=None, graph=None, study=None, client=None, **_):
        src = self.builds[pk]
        out = self.create_study_build(graph if graph is not None else src["graph"],
                                      study if graph is not None else src["study"], client)
        self.builds[out["id"]].update(forked_from=pk, forked_from_revision=src.get("revision", 1))
        return self._out(self.builds[out["id"]])

    def revise_study_build(self, pk, name=None, graph=None, study=None, client=None, **_):
        src = self.builds[pk]
        assert src["status"] != "draft", "a draft is revised in place"
        out = self.create_study_build(graph, study, client)
        self.builds[out["id"]].update(revision=src.get("revision", 1) + 1, revision_of=pk)
        return self._out(self.builds[out["id"]])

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


def test_revise_updates_a_draft_and_counts_its_revision(case, server):
    first = cs.push(server, case)
    assert first["revision"] == 1
    edit_local(case, desc="revised")
    entry = cs.revise(server, case)
    assert (entry["build_id"], entry["revision"]) == (1, 2) and server.builds[1]["study"]["desc"] == "revised"
    assert cs.read_link(case, "dev:8021")["revision"] == 2 and cs.check(server, case).state == "in_sync"


def test_revise_a_published_build_makes_its_next_revision(case, server):
    cs.push(server, case, publish=True)
    edit_local(case, desc="after publishing")
    entry = cs.revise(server, case)
    assert (entry["build_id"], entry["revision"], entry["revision_of"], entry["history"]) == (2, 2, 1, [1])
    assert server.builds[1]["status"] == "published" and server.builds[2]["study"]["desc"] == "after publishing"
    fork = cs.fork(server, case)
    assert (fork["revision"], fork["forked_from"], fork["forked_from_revision"]) == (1, 2, 2)


def test_revise_overwrites_online_changes_seen_by_the_user(case, server):
    cs.push(server, case)
    seen = server.get_study_build(1)["design_hash"]
    server.edit_online(1, desc="online")
    edit_local(case, desc="local")
    assert cs.check(server, case).state == "diverged"
    with pytest.raises(PrismaConflictError):     # the build changed again after the user saw it
        cs.revise(server, case, base_hash=seen)
    entry = cs.revise(server, case, base_hash=server.get_study_build(1)["design_hash"])
    assert entry["revision"] == 2 and server.builds[1]["study"]["desc"] == "local"


def test_touch_only_stamps_an_in_step_case(case, server):
    cs.push(server, case)
    before = cs.read_link(case, "dev:8021")
    before["synced_at"] = "2000-01-01T00:00:00+00:00"
    cs.write_link(case, "dev:8021", before)
    sent = copy.deepcopy(server.builds)
    entry = cs.touch(server, case)
    assert entry["synced_at"] > "2000" and entry["synced_at"] != before["synced_at"]
    assert {k: v for k, v in entry.items() if k != "synced_at"} == {**{k: v for k, v in before.items() if k != "synced_at"},
                                                                     "revision": 1}
    assert server.builds == sent
    edit_local(case, desc="x")
    with pytest.raises(cs.SyncError, match="not in step"):
        cs.touch(server, case)


def test_fork_to_local_makes_a_new_case_folder_linked_to_a_fork(case, server):
    cs.push(server, case)
    server.edit_online(1, desc="online")
    original = case.read_text()
    entry = cs.fork_to_local(server, case, "dac_mini_alt")
    new = case.parents[1] / "dac_mini_alt" / "dac_mini_alt.json"
    assert entry["path"] == str(new) and case.read_text() == original
    doc = json.loads(new.read_text())
    assert doc["template_id"] == "dac_mini_alt" and doc["graph"] == graph()["graph"]
    assert "desc: online" in new.with_name("dac_mini_alt.study.yaml").read_text()
    assert (entry["build_id"], entry["forked_from"], entry["revision"], entry["history"]) == (2, 1, 1, [1])
    assert cs.check(server, new).state == "in_sync" and cs.check(server, case).state == "online_ahead"
    with pytest.raises(cs.SyncError, match="exists"):
        cs.fork_to_local(server, case, "dac_mini_alt")
    with pytest.raises(cs.SyncError, match="not a case name"):
        cs.fork_to_local(server, case, "bad-name")


def test_merge3_takes_each_sides_changes_and_lists_conflicts():
    base = graph()
    local, online = copy.deepcopy(base), copy.deepcopy(base)
    local["graph"]["nodes"][0]["config"]["hours_per_year"] = 8000          # local only
    online["graph"]["nodes"][1]["config"]["fan_efficiency"] = 0.8          # online only, a new key
    online["graph"]["nodes"].append({"node_id": "dryer", "model_path": "m", "config": {}})
    local["description"], online["description"] = "local", "online"     # both, differently
    merged, conflicts = cs.merge3(base, local, online)
    nodes = {n["node_id"]: n for n in merged["graph"]["nodes"]}
    assert nodes["plant"]["config"]["hours_per_year"] == 8000 and nodes["contactor"]["config"] == {"fan_efficiency": 0.8}
    assert list(nodes) == ["plant", "contactor", "tea", "dryer"]
    online["graph"]["nodes"][1] = dict(reversed(list(online["graph"]["nodes"][1].items())))  # the server's key order
    assert list(cs.merge3(base, local, online)[0]["graph"]["nodes"][1]) == ["node_id", "model_path", "config"]
    assert conflicts == [{"path": "description", "base": None, "local": "local", "online": "online"}]
    assert merged["description"] == "local"
    assert cs.merge3(base, local, online, prefer="online")[0]["description"] == "online"
    del local["graph"]["nodes"][2]                                         # removed locally, unchanged online
    merged, _ = cs.merge3(base, local, online)
    assert [n["node_id"] for n in merged["graph"]["nodes"]] == ["plant", "contactor", "dryer"]
    online["graph"]["nodes"][0]["config"]["hours_per_year"] = 7000
    assert cs.merge3(base, local, online)[1][-1]["path"] == "graph.nodes[plant].config.hours_per_year"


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
    resp_lib.add(resp_lib.POST, BASE + "4/revise/", json={"id": 6, "revision": 3}, status=201,
                 match=[resp_lib.matchers.json_params_matcher({"graph": graph(), "study": {}})])
    assert api.revise_study_build(4, graph=graph(), study={})["revision"] == 3
    assert api.get_study_build_graph(4) == {"graph": {}}
    assert api.set_study_build_status(4, "abandon")["status"] == "abandoned"


def test_exactly_one_design(api):
    with pytest.raises(ValueError):
        api.create_study_build()
    with pytest.raises(ValueError):
        api.create_study_build(graph=graph(), state={})


# ── Materials sent with the case ─────────────────────────────────────────────

DESICCANT = {"material_type": "desiccant", "material_id": "Zeolite_13X", "crystal_density_kg_per_m3": 1483.0,
             "water_resistance_coefficient": 2.81068e-4,
             "wilkins_mdsl": {"coadsorption": {"alpha": 0.0574, "beta": 0.5146}}}


def material_graph():
    doc = graph()
    doc["graph"]["nodes"] += [
        {"node_id": "sorbent", "model_path": "prisma_v2.materials.material_data",
         "config": {"material": {"material_id": "LAGNAK_clean", "source": "local"}}},
        {"node_id": "desiccant_material", "model_path": "prisma_v2.materials", "config": {"material": DESICCANT}},
        {"node_id": "desiccant_synthesis", "model_path": "prisma_v2.process.models.mof_synthesis",
         "config": {"$node_config": ["desiccant_material"], "keys": ["material"]}}]
    return doc


def read_local(block, node):
    return {"data": {"material_name": block["material_id"], "crystal_density_kg_per_m3": 1023.46},
            "record_type": "local_data", "origin": "sim", "phase": "solid"} if block.get("source") == "local" else None


def test_materials_of_sends_inline_blocks_reads_pointers_and_skips_copies():
    docs = {d["node_id"]: d for d in cs.materials_of(material_graph(), read_local)}
    assert set(docs) == {"sorbent", "desiccant_material"}
    assert docs["desiccant_material"]["data"] == DESICCANT
    assert json.loads(docs["desiccant_material"]["data_text"]) == DESICCANT
    assert docs["sorbent"]["data"]["crystal_density_kg_per_m3"] == 1023.46
    assert (docs["sorbent"]["source"], docs["sorbent"]["origin"], docs["sorbent"]["phase"]) == ("local", "sim", "solid")


def test_materials_of_without_a_reader_names_pointers_only():
    docs = {d["node_id"]: d for d in cs.materials_of(material_graph())}
    assert docs["sorbent"]["data"] is None and "data_text" not in docs["sorbent"]
    with pytest.raises(cs.SyncError):
        cs.materials_of(material_graph(), lambda block, node: {"data": [1]})


class MaterialServer(FakeServer):
    """The fake server, recording the materials each call sends and answering as the server does."""

    def __init__(self):
        super().__init__()
        self.sent = []

    def _stored(self, materials):
        self.sent.append(materials)
        return [{"name": m["name"], "node_id": m["node_id"], "record": 1 if m.get("data") else None,
                 "record_created": True, "mof": None} for m in materials or []]

    def create_study_build(self, graph=None, study=None, client=None, state=None, dry_run=False, materials=None,
                           **_):
        return {**super().create_study_build(graph, study, client, state, dry_run), "materials": self._stored(materials)}

    def update_study_build(self, pk, base_hash, graph=None, study=None, client=None, materials=None, **_):
        return {**super().update_study_build(pk, base_hash, graph, study, client), "materials": self._stored(materials)}

    def fork_study_build(self, pk, name=None, graph=None, study=None, client=None, materials=None, **_):
        out = FakeServer.create_study_build(self, graph, study, client)
        self.builds[out["id"]]["forked_from"] = pk
        return {**out, "materials": self._stored(materials)}


def test_push_and_fork_send_the_case_materials(case):
    case.write_text(json.dumps(material_graph(), indent=2) + "\n")
    srv = MaterialServer()
    entry = cs.push(srv, case, material_reader=read_local)
    assert [m["node_id"] for m in srv.sent[0]] == ["sorbent", "desiccant_material"]
    assert entry["materials"][0]["record"] == 1
    assert "materials" not in json.loads(cs.link_path(case).read_text())["targets"]["dev:8021"]
    out = cs.fork(srv, case, name="snapshot", material_reader=read_local)
    assert srv.sent[1][0]["data"]["material_name"] == "LAGNAK_clean"
    assert out["build_id"] == 2 and len(out["materials"]) == 2


@resp_lib.activate
def test_study_build_calls_carry_materials_and_the_material_endpoints(api):
    docs = cs.materials_of(material_graph(), read_local)
    resp_lib.add(resp_lib.POST, BASE, json={"id": 1, "materials": []}, status=201,
                 match=[resp_lib.matchers.json_params_matcher({"graph": material_graph(), "materials": docs})])
    resp_lib.add(resp_lib.POST, BASE + "4/fork/", json={"id": 5}, status=201,
                 match=[resp_lib.matchers.json_params_matcher({"name": "N", "graph": material_graph(), "materials": docs})])
    mat = "https://prisma-platform.org/api/v2/material-definitions/"
    text = '{"a": 5.0, "big": 1e30}'
    resp_lib.add(resp_lib.GET, mat + "Zeolite_13X/records/1/", json={"data": {"a": 5, "big": 10**30}, "data_text": text})
    resp_lib.add(resp_lib.GET, mat, json={"count": 1, "records": [{"name": "Zeolite_13X"}]},
                 match=[resp_lib.matchers.query_param_matcher({"q": "13X", "mof": "true", "limit": "500", "offset": "0"})])
    resp_lib.add(resp_lib.POST, mat, json={"materials": [{"name": "LAGNAK_clean"}]}, status=201,
                 match=[resp_lib.matchers.json_params_matcher({"materials": docs[:1]})])
    assert api.create_study_build(graph=material_graph(), materials=docs)["id"] == 1
    assert api.fork_study_build(4, name="N", graph=material_graph(), materials=docs)["id"] == 5
    record = api.get_material_definition_record("Zeolite_13X", 1)
    assert record["data"] == {"a": 5.0, "big": 1e30} and isinstance(record["data"]["a"], float)
    assert api.list_material_definitions(q="13X", mof=True)["count"] == 1
    assert api.send_material_definitions(docs[:1])["materials"][0]["name"] == "LAGNAK_clean"
    with pytest.raises(ValueError):
        api.create_study_build(state={}, materials=docs)


# ── Equipment sent with the case ─────────────────────────────────────────────

def equipment_graph():
    doc = graph()
    doc["graph"]["nodes"] += [
        {"node_id": "co2_compressor", "model_path": "prisma_v2.process.models.compressor", "role": "downstream",
         "boundaries": ["co2_capture"], "config": {"process": {"component_class": "CentrifugalCompressor"}}},
        {"node_id": "drying_cycle", "model_path": "prisma_v2.process.models.adsorber",
         "config": {"process": {"$node_config": "contactor"}}},
        {"node_id": "desiccant_material", "model_path": "prisma_v2.materials", "config": {"material": DESICCANT}}]
    return doc


def resolve(node, graph):
    return {"process": {"resolved_from": node["config"]["process"]["$node_config"]}}


def test_equipment_of_sends_process_nodes_and_resolves_references():
    docs = {d["node_id"]: d for d in cs.equipment_of(equipment_graph(), resolve)}
    assert set(docs) == {"contactor", "co2_compressor", "drying_cycle"}
    assert docs["co2_compressor"]["boundaries"] == ["co2_capture"] and "data" not in docs["co2_compressor"]
    cycle = docs["drying_cycle"]
    assert cycle["config"] == {"process": {"$node_config": "contactor"}}
    assert cycle["data"] == {"process": {"resolved_from": "contactor"}} and cycle["resolved"] is True
    assert json.loads(cycle["data_text"]) == cycle["data"]
    assert "data" not in {d["node_id"]: d for d in cs.equipment_of(equipment_graph())}["drying_cycle"]
    with pytest.raises(cs.SyncError):
        cs.equipment_of(equipment_graph(), lambda node, graph: [1])


class EquipmentServer(FakeServer):
    """The fake server, recording the equipment each call sends and answering as the server does."""

    def __init__(self):
        super().__init__()
        self.sent = []

    def _stored(self, equipment):
        self.sent.append(equipment)
        return [{"tag": e["node_id"], "node_id": e["node_id"], "class": "Compressor", "lumped_classes": [],
                 "record": 1, "record_created": True, "resolved": bool(e.get("resolved")),
                 "legacy_equipment": None} for e in equipment or []]

    def create_study_build(self, graph=None, study=None, client=None, state=None, dry_run=False, equipment=None, **_):
        return {**super().create_study_build(graph, study, client, state, dry_run), "equipment": self._stored(equipment)}

    def fork_study_build(self, pk, name=None, graph=None, study=None, client=None, equipment=None, **_):
        out = FakeServer.create_study_build(self, graph, study, client)
        self.builds[out["id"]]["forked_from"] = pk
        return {**out, "equipment": self._stored(equipment)}


def test_push_and_fork_send_the_case_equipment(case, capsys):
    case.write_text(json.dumps(equipment_graph(), indent=2) + "\n")
    srv = EquipmentServer()
    entry = cs.push(srv, case, equipment_resolver=resolve)
    assert [e["node_id"] for e in srv.sent[0]] == ["contactor", "co2_compressor", "drying_cycle"]
    assert entry["equipment"][2]["resolved"] is True
    assert "equipment" not in json.loads(cs.link_path(case).read_text())["targets"]["dev:8021"]
    out = cs.fork(srv, case, name="snapshot", equipment_resolver=resolve)
    assert out["build_id"] == 2 and len(out["equipment"]) == 3
    cs._print_entry("forked", out, type("Args", (), {"json": False})())
    assert "equipment drying_cycle: Compressor, record 1 (new), resolved" in capsys.readouterr().out


@resp_lib.activate
def test_study_build_calls_carry_equipment_and_the_equipment_endpoints(api):
    docs = cs.equipment_of(equipment_graph(), resolve)
    resp_lib.add(resp_lib.POST, BASE, json={"id": 1, "equipment": []}, status=201,
                 match=[resp_lib.matchers.json_params_matcher({"graph": equipment_graph(), "equipment": docs})])
    resp_lib.add(resp_lib.POST, BASE + "4/fork/", json={"id": 5}, status=201,
                 match=[resp_lib.matchers.json_params_matcher({"name": "N", "graph": equipment_graph(),
                                                               "equipment": docs})])
    eq = "https://prisma-platform.org/api/v2/equipment-items/"
    resp_lib.add(resp_lib.GET, eq, json={"count": 1, "records": [{"tag": "co2_compressor"}]},
                 match=[resp_lib.matchers.query_param_matcher({"case_id": "dac_min", "class": "Compressor",
                                                               "limit": "500", "offset": "0"})])
    resp_lib.add(resp_lib.GET, eq + "7/records/1/", json={"data": {"a": 5}, "data_text": '{"a": 5.0}'})
    resp_lib.add(resp_lib.GET, "https://prisma-platform.org/api/v2/equipment-classes/",
                 json={"count": 1, "records": [{"name": "Fan", "parent": "ProcessEquipment"}]})
    assert api.create_study_build(graph=equipment_graph(), equipment=docs)["id"] == 1
    assert api.fork_study_build(4, name="N", graph=equipment_graph(), equipment=docs)["id"] == 5
    assert api.list_case_equipment(case_id="dac_min", equipment_class="Compressor")["count"] == 1
    record = api.get_case_equipment_record(7, 1)
    assert record["data"] == {"a": 5.0} and isinstance(record["data"]["a"], float)
    assert api.list_equipment_classes()["records"][0]["name"] == "Fan"
    with pytest.raises(ValueError):
        api.create_study_build(state={}, equipment=docs)
