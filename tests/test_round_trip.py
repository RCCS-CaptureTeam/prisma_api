"""The automatic round trip of prisma-case: ``round_trip``, ``auto_sync`` and the two forms written next to a case."""
import json
import warnings

import pytest

from prisma_api import case_sync as cs
from prisma_api import library as lib
from tests.test_case_sync import read_local
from tests.test_library import LibraryServer, library_graph


@pytest.fixture
def case(tmp_path, monkeypatch):
    monkeypatch.setenv(cs.AUTO_ENV, "dev")
    cs._auto_done.clear()
    folder = tmp_path / "cases" / "dac_mini"
    folder.mkdir(parents=True)
    path = folder / "dac_mini.json"
    path.write_text(json.dumps(library_graph(), indent=2) + "\n")
    (folder / "dac_mini.study.yaml").write_text("name: DAC mini\n")
    return path


def test_the_form_files_share_the_case_name(tmp_path):
    verbose = lib.verbose_path(tmp_path / "dac_min.json")
    assert verbose.name == "dac_min.verbose.json" and lib.base_stem(verbose) == "dac_min"
    assert cs.link_path(verbose).name == "dac_min.cloud.json"
    assert lib.is_form(verbose) and lib.is_form(tmp_path / "x.library.json") and not lib.is_form(tmp_path / "x.json")


def test_a_new_case_is_pushed_and_both_forms_are_written_next_to_it(case):
    srv = LibraryServer()
    before = case.read_text()
    out = cs.round_trip(srv, case, material_reader=read_local)
    assert out["action"] == "pushed" and out["build_id"] == 1
    assert case.read_text() == before                   # the case itself is never rewritten
    verbose, library = json.loads(lib.verbose_path(case).read_text()), json.loads(lib.library_path(case).read_text())
    assert verbose["graph"] == json.loads(before)["graph"]
    assert lib.is_library(library) and len(out["refs"]) == 3
    assert cs.check(srv, case).state == "in_sync"
    again = cs.round_trip(srv, case, material_reader=read_local)
    assert again["action"] == "in step" and len(srv.sent) == 1      # nothing sent a second time


def test_a_case_ahead_of_its_draft_updates_it_and_of_a_published_build_forks_it(case):
    srv = LibraryServer()
    cs.round_trip(srv, case, material_reader=read_local)
    doc = json.loads(case.read_text())
    doc["label"] = "changed"
    case.write_text(json.dumps(doc, indent=2) + "\n")
    assert cs.round_trip(srv, case, material_reader=read_local)["action"] == "pushed"
    srv.builds[1]["status"] = "published"
    doc["label"] = "changed again"
    case.write_text(json.dumps(doc, indent=2) + "\n")
    out = cs.round_trip(srv, case, material_reader=read_local)
    assert out["action"] == "forked" and out["build_id"] == 2
    assert json.loads(lib.verbose_path(case).read_text())["label"] == "changed again"


def test_auto_sync_warns_instead_of_raising_and_never_sends_a_form_file(case):
    class Down(LibraryServer):
        def get_study_build(self, pk):
            raise ConnectionError("server down")

    srv = Down()
    cs.round_trip(LibraryServer(), case, material_reader=read_local)   # linked, so the status call is made
    with pytest.warns(cs.AutoSyncWarning, match="dac_mini.json skipped: server down"):
        assert cs.auto_sync(case, api=srv) is None
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert cs.auto_sync(lib.library_path(case), api=srv) is None   # a form, not a case: nothing done


def test_auto_sync_runs_once_per_content_and_can_be_switched_off(case, monkeypatch):
    srv = LibraryServer()
    first = cs.auto_sync(case, api=srv, material_reader=read_local)
    assert first["action"] == "pushed" and first["server"] == "dev"
    calls = []
    monkeypatch.setattr(cs, "check", lambda *a, **k: calls.append(a))
    assert cs.auto_sync(case, api=srv) is first and calls == []
    monkeypatch.setenv(cs.AUTO_ENV, "off")
    cs._auto_done.clear()
    assert cs.auto_sync(case, api=srv) is None and calls == []


def test_auto_sync_without_any_config_warns(case, monkeypatch):
    from prisma_api import config
    monkeypatch.setenv(cs.AUTO_ENV, "on")
    monkeypatch.setattr(config, "load_config", lambda: None)
    monkeypatch.setattr(config, "config_from_env", lambda: None)
    with pytest.warns(cs.AutoSyncWarning, match="no prisma_api config"):
        assert cs.auto_sync(case) is None


def test_a_case_that_changed_online_is_not_sent(case):
    srv = LibraryServer()
    cs.round_trip(srv, case, material_reader=read_local)
    srv.builds[1]["study"] = {"name": "renamed online"}
    doc = json.loads(case.read_text())
    doc["label"] = "local change"
    case.write_text(json.dumps(doc, indent=2) + "\n")
    with pytest.raises(cs.SyncError, match="not sent"):
        cs.round_trip(srv, case, material_reader=read_local)
