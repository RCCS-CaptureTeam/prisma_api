"""prisma_api.data_access: addresses, mapping check, values, $request, resolve and resolve_document."""
import json
import re
import shutil

import pytest
import responses as resp_lib
import yaml
from responses import matchers

import prisma_api
from prisma_api import PrismaAPIv2
from prisma_api import data_access as da
from prisma_api.ontology import sha256_of

API = "https://prisma-platform.org/api/v2"
DENSITY = "/material/property/pure#density"
CP = "/material/property/pure#heat capacity"
VOID = "/material/property/pure/solid#void fraction"
PRICE = "/cost/operating/price-record#price"


def fld(field, block, group, item, **extra):
    return {"field": field, "seen": "both", "relation": "close", "key": {"block": block, "group": group, "item": item}, **extra}


WIDE = {"endpoint": "/api/v2/carbon-zeopp/", "group": "science", "views": [{
    "server_status": "live record", "paths": ["/api/v2/carbon-zeopp/"],
    "read": {"path": "/carbon-zeopp/", "page": {"limit": 2, "offset": 0}, "results": "results",
             "table": "Carbon_ZeoPP", "filters": {"material": "mof", "species": "molecule"},
             "row": {"id": "id", "material": "mof", "species": "molecule", "origin": "sim_or_exp",
                     "source": "reference_doi"},
             "spell": {"origin": {"theoretical": "sim", "experimental": "exp"}}},
    "blocks": ["dset", "ppure", "psol"],
    "fields": [fld("id", "dset", "Keys", "id"), fld("mof", "dset", "Keys", "+material"),
               fld("molecule", "dset", "Keys", "species"),
               fld("sim_or_exp", "dset", "Keys", "origin · How obtained pick (Provenance · How obtained)"),
               fld("Density_g_per_cm3", "ppure", "All phases", "density", unit="g/cm3"),
               fld("Cp_J_per_gK", "ppure", "All phases", "heat capacity", unit="J/(g·K)"),
               fld("POAVF", "psol", "Pore", "void fraction"),
               fld("reference_doi", "vsrc", "Keys", "+source bibliographic id")]}]}

TABLE = {"endpoint": "/api/v2/material-properties/", "group": "catalog", "views": [{
    "server_status": "live record", "paths": ["/api/v2/material-properties/"],
    "read": {"path": "/material-properties/", "results": "results", "filters": {"material": "material"},
             "row": {"id": "id", "material": "material", "quantity": "name",
                     "origin": {"field": "category", "split": [".", 0]},
                     "species": {"field": "category", "split": [".", 1]}},
             "names": {"density": DENSITY}},
    "blocks": ["dset", "pval"],
    "fields": [fld("id", "dbrec", "Record identity and references", "+row identifier", kind="housekeeping"),
               fld("material", "dset", "Keys", "+material"),
               fld("category", "dset", "Keys", "origin · How obtained pick (Provenance · How obtained)"),
               fld("name", "pval", "Keys", "+quantity"),
               fld("value", "pval", "Keys", "value", unit_note="per row, given by units", unit_field="units"),
               fld("units", "pval", "Keys", "unit")]}]}

PRICES = {"endpoint": "/api/v2/region-costs/", "group": "tea_lca", "views": [{
    "server_status": "live record", "paths": ["/api/v2/region-costs/"],
    "read": {"path": "/region-costs/", "results": "results",
             "row": {"id": "id", "location.country": "region", "price_year": "Year"}},
    "blocks": ["tprc", "tpb", "pval"],
    "fields": [fld("id", "dbrec", "Record identity and references", "+row identifier", kind="housekeeping"),
               fld("region", "tpb", "Location record", "+country · ISO 3166-1 alpha-2 code"),
               fld("Value", "tprc", "Keys", "price", unit_field="Units"),
               fld("Units", "pval", "Keys", "unit"),
               fld("Year", "tpb", "Keys", "price year · calendar year; a period is its low and high")]}]}

UNREAD = {"endpoint": "/api/v2/heat-capacity/", "group": "science", "views": [{
    "server_status": "live record", "paths": ["/api/v2/heat-capacity/"], "blocks": ["ppure"],
    "fields": [fld("phase", "ppure", "Keys", "phase"),
               fld("note", "ppure", "Keys", "no such item")]}]}

R1 = {"id": 1, "mof": "LAGNAK", "molecule": "CO2", "sim_or_exp": "sim", "Density_g_per_cm3": 1.2,
      "Cp_J_per_gK": 0.9, "POAVF": 0.6, "reference_doi": "10.1/x"}
R2 = {"id": 2, "mof": "LAGNAK", "molecule": "N2", "sim_or_exp": "exp", "Density_g_per_cm3": 1.25,
      "Cp_J_per_gK": None, "POAVF": 0.6, "reference_doi": None}
R3 = {"id": 3, "mof": "LAGNAK", "molecule": "CO2", "sim_or_exp": "exp", "Cp_J_per_gK": 1.1}
T1 = {"id": 7, "material": "LAGNAK", "category": "analytical.CO2", "name": "density", "value": 1300, "units": "kg/m3"}
T2 = {"id": 8, "material": "LAGNAK", "category": "analytical.CO2", "name": "q_s_b", "value": 3.1, "units": "mol/kg"}
P1 = {"id": 1, "region": "GB", "Value": 0.18, "Units": "GBP/kWh", "Year": 2030}
P2 = {"id": 2, "region": "FR", "Value": 0.2, "Units": "EUR/kWh", "Year": 2030}
P3 = {"id": 3, "region": "GB", "Value": 0.25, "Units": "GBP/kWh", "Year": 2040}


def write_folder(path, docs):
    path.mkdir(parents=True, exist_ok=True)
    for name in ("items.csv", "SOURCE.json"):
        shutil.copy(da.FOLDER / name, path / name)
    for name, doc in docs.items():
        (path / name).write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return path


@pytest.fixture
def maps(tmp_path, monkeypatch):
    folder = write_folder(tmp_path / "mappings", {"carbon-zeopp.yaml": WIDE, "material-properties.yaml": TABLE,
                                                  "region-costs.yaml": PRICES, "heat-capacity.yaml": UNREAD})
    monkeypatch.setattr(da, "_package_maps", lambda: da._load(folder))
    return folder


@pytest.fixture
def v2():
    return PrismaAPIv2(key="test-api-key", dev=False, return_format="json")


def add_wide(**params):
    q = {k: str(v) for k, v in params.items()}
    resp_lib.add(resp_lib.GET, f"{API}/carbon-zeopp/", json={"count": 3, "results": [R1, R2]},
                 match=[matchers.query_param_matcher({**q, "limit": "2", "offset": "0"})])
    resp_lib.add(resp_lib.GET, f"{API}/carbon-zeopp/", json={"count": 3, "results": [R3]},
                 match=[matchers.query_param_matcher({**q, "limit": "2", "offset": "2"})])


def add_table(records=(T1, T2), **params):
    resp_lib.add(resp_lib.GET, f"{API}/material-properties/", json={"results": list(records)},
                 match=[matchers.query_param_matcher(params)])


def add_prices():
    resp_lib.add(resp_lib.GET, f"{API}/region-costs/", json={"results": [P1, P2, P3]})


# ── Addresses ────────────────────────────────────────────────────────────────

def test_json_key():
    assert da.json_key("heat capacity") == "heat_capacity"


def test_address_unique_name_alias_and_underscore_form():
    a = da.parse_address(DENSITY)
    assert a == da.Address("/material/property/pure", "All phases", "density")
    assert da.address_of(*a) == DENSITY
    assert da.parse_address("/material/property/pure#heat_capacity").item == "heat capacity"
    src = da.Address("/common/provenance/source", "Keys", "source bibliographic id")
    assert da.parse_address("/common/provenance/source#source_ref") == src                     # key_alias
    assert da.parse_address("/common/provenance/source#source_bibliographic_id") == src        # "_" form
    assert da.parse_address("/material/property") == da.Address("/material/property", None, None)


def test_address_group_form():
    a = da.parse_address("/common/condition#Geometry#length")
    assert a == da.Address("/common/condition", "Geometry", "length")
    assert da.address_of(*a) == "/common/condition#Geometry#length"
    assert da.address_of("/common/condition", "State and composition", "temperature") == "/common/condition#temperature"


@pytest.mark.parametrize("text, part", [
    ("/common/condition#length", "ambiguous: item 'length' occurs in groups Geometry, Length dimension"),
    ("/no/such/block#x", "block path '/no/such/block' is not in items.csv"),
    ("/no/such/block", "block path '/no/such/block' is not in items.csv"),
    ("/material/property/pure#no such item", "item 'no such item' is not in block"),
    ("/common/condition#Geometry#temperature", "group 'Geometry'"),
    ("material#density", "does not start with a block path"),
    ("/common/condition#a#b#c", "more than two '#'"),
])
def test_address_errors(text, part):
    with pytest.raises(da.DataAccessError) as e:
        da.parse_address(text)
    assert part in str(e.value)


# ── Mapping check ────────────────────────────────────────────────────────────

def test_shipped_files_load_with_every_field():
    m = da._load(da.FOLDER)
    assert m.errors == ()
    fields = [a for v in m.views for _, a in v.fields]
    assert (len(m.files), len(fields), sum(a is not None for a in fields)) == (55, 1081, 1073)


def test_validate_mappings_counts(maps):
    assert da.validate_mappings() == {"files": 4, "views": 4, "readable_views": 3, "fields": 21,
                                      "fields_with_item": 20, "fields_with_unit": 4}


def test_validate_mappings_lists_every_defect(tmp_path, monkeypatch):
    bad = json.loads(json.dumps(WIDE))
    r = bad["views"][0]["read"]
    del r["path"]
    r["sort"] = "id"
    r["filters"]["colour"] = "c"
    r["row"]["material"] = "mof_name"
    r["row"]["shade.tone"] = "mof"
    r["row"]["species"] = {"field": "molecule", "split": ["."]}
    r["spell"]["id"] = {"a": "b"}
    r["fixed"] = {"source": "x", "tint": 1}
    r["names"] = {"T": "/common/condition#no such item"}
    bad["views"][0]["fields"][4]["unit"] = "per row, given by units"
    bad["views"][0]["fields"][5]["unit_field"] = "units"
    folder = write_folder(tmp_path / "m", {"a.yaml": bad})
    (folder / "b.yaml").write_text("endpoint: [\n", encoding="utf-8")
    monkeypatch.setattr(da, "_package_maps", lambda: da._load(folder))
    with pytest.raises(da.DataAccessError) as e:
        da.validate_mappings()
    msg = str(e.value)
    for part in ("13 mapping defects", "b.yaml: does not parse", "read.names needs read.row.quantity", "read has no path", "read key 'sort'",
                 "read.filters key 'colour'", "record field 'mof_name' is not a field", "read.row key 'shade.tone'",
                 "split is not [<separator>, <index>]", "read.spell key 'id'", "read.fixed key 'tint'",
                 "read.names 'T'", "unit 'per row, given by units'", "unit_field 'units' is not a field"):
        assert part in msg
    assert "read.fixed key 'source'" not in msg


@pytest.mark.parametrize("change, part", [
    (lambda r: r["page"].update(limit="500"), "read.page.limit '500' is not an integer > 0"),
    (lambda r: r["page"].update(offset=None), "read.page.offset None is not an integer"),
    (lambda r: r.update(page=500), "read.page is not a mapping"),
    (lambda r: r["row"].pop("species"), "read.filters 'species' has no row field to confirm it"),
    (lambda r: r.update(results=1), "read.results 1 is not a text"),
    (lambda r: r.update(table=["x"]), "read.table ['x'] is not a text"),
    (lambda r: r["spell"].update(origin={"theoretical": "sim", "experimental": "sim"}), "same cloud spelling"),
    (lambda r: r.update(names={"density": DENSITY}), "read.names needs read.row.quantity"),
    (lambda r: r.update(names={"density": DENSITY}), "read.names needs a field with unit_field"),
])
def test_validate_mappings_read_shapes(tmp_path, monkeypatch, change, part):
    bad = json.loads(json.dumps(WIDE))
    change(bad["views"][0]["read"])
    folder = write_folder(tmp_path / "m", {"a.yaml": bad})
    monkeypatch.setattr(da, "_package_maps", lambda: da._load(folder))
    with pytest.raises(da.DataAccessError) as e:
        da.validate_mappings()
    assert part in str(e.value)


def test_validate_mappings_dotted_record_field(tmp_path, monkeypatch):
    ok = json.loads(json.dumps(WIDE))
    ok["views"][0]["read"]["row"]["source"] = "reference_doi.Doi"
    ok["views"][0]["fields"][4]["unit_field"] = "reference_doi.unit"
    folder = write_folder(tmp_path / "m", {"a.yaml": ok})
    monkeypatch.setattr(da, "_package_maps", lambda: da._load(folder))
    assert da.validate_mappings()["readable_views"] == 1
    ok["views"][0]["read"]["row"]["source"] = "reference.Doi"
    write_folder(folder, {"a.yaml": ok})
    with pytest.raises(da.DataAccessError, match="record field 'reference.Doi' is not a field"):
        da.validate_mappings()


# ── values ───────────────────────────────────────────────────────────────────

@resp_lib.activate
def test_list_values_wide_and_name_value_tables(maps, v2):
    add_wide(mof="LAGNAK")
    add_table(material="LAGNAK")
    rows = v2.list_values(DENSITY, material="LAGNAK")
    assert [(r["endpoint"], r["id"], r["value"], r["unit"]) for r in rows] == [
        ("/api/v2/carbon-zeopp/", 1, 1.2, "g/cm3"), ("/api/v2/carbon-zeopp/", 2, 1.25, "g/cm3"),
        ("/api/v2/material-properties/", 7, 1300, "kg/m3")]
    assert rows[0] == {"key": DENSITY, "value": 1.2, "unit": "g/cm3", "id": 1, "material": "LAGNAK",
                       "species": "CO2", "origin": "theoretical", "source": "10.1/x",
                       "endpoint": "/api/v2/carbon-zeopp/", "field": "Density_g_per_cm3", "table": "Carbon_ZeoPP",
                       "hash": da.content_hash(R1)}
    assert rows[2] == {"key": DENSITY, "value": 1300, "unit": "kg/m3", "id": 7, "material": "LAGNAK",
                       "quantity": "density", "origin": "analytical", "species": "CO2",
                       "endpoint": "/api/v2/material-properties/", "field": "value", "table": None,
                       "hash": da.content_hash(T1)}
    assert [c.request.params for c in resp_lib.calls] == [
        {"mof": "LAGNAK", "limit": "2", "offset": "0"}, {"mof": "LAGNAK", "limit": "2", "offset": "2"},
        {"material": "LAGNAK"}]


@resp_lib.activate
def test_list_values_name_value_table_value_field_item(maps, v2):
    add_table()
    rows = da.list_values(v2, "/common/value#value", quantity="q_s_b")
    assert [(r["id"], r["value"], r["unit"], r["quantity"]) for r in rows] == [(8, 3.1, "mol/kg", "q_s_b")]


@resp_lib.activate
def test_list_values_filters_on_row_and_query(maps, v2):
    add_wide(mof="LAGNAK", molecule="CO2")
    add_table(material="LAGNAK")
    rows = da.list_values(v2, CP, material="LAGNAK", species="CO2", origin="experimental")
    assert [(r["id"], r["value"]) for r in rows] == [(3, 1.1)]
    resp_lib.calls.reset()
    add_table()
    rows = da.list_values(v2, DENSITY, quantity="density")       # carbon-zeopp knows no quantity: left out
    assert [r["id"] for r in rows] == [7]
    assert [c.request.url.split("?")[0] for c in resp_lib.calls] == [f"{API}/material-properties/"]


@resp_lib.activate
def test_list_values_endpoint_filter(maps, v2):
    add_wide()
    rows = da.list_values(v2, DENSITY, endpoint="/api/v2/carbon-zeopp/")
    assert {r["endpoint"] for r in rows} == {"/api/v2/carbon-zeopp/"}
    assert len(resp_lib.calls) == 2


@resp_lib.activate
def test_list_values_origin_list_takes_first_origin_with_rows(maps, v2):
    add_wide(mof="LAGNAK")
    add_table(material="LAGNAK")
    rows = da.list_values(v2, DENSITY, material="LAGNAK", origin=["computed", "experimental", "theoretical"])
    assert [(r["id"], r["origin"]) for r in rows] == [(2, "experimental")]


@resp_lib.activate
def test_list_values_dict_filter_matches_each_key(maps, v2):
    add_prices()
    rows = da.list_values(v2, PRICE, location={"country": "GB"})
    assert [(r["id"], r["location"]) for r in rows] == [(1, {"country": "GB"}), (3, {"country": "GB"})]


@resp_lib.activate
def test_list_values_unit_conversion(maps, v2):
    add_wide(mof="LAGNAK")
    add_table(material="LAGNAK")
    rows = da.list_values(v2, DENSITY, unit="kg/m3", material="LAGNAK")
    assert [r["value"] for r in rows] == pytest.approx([1200.0, 1250.0, 1300.0])
    assert rows[0]["unit"] == "kg/m3"
    assert rows[0]["conversion"] == {"from": "g/cm3", "to": "kg/m3", "scale": pytest.approx(1000.0), "offset": 0.0}
    assert rows[2]["conversion"] == {"from": "kg/m3", "to": "kg/m3", "scale": 1.0, "offset": 0.0}


@resp_lib.activate
def test_list_values_pages_by_count_when_the_server_caps_the_page(maps, v2):
    for off, rec in enumerate((R1, R2, R3)):
        resp_lib.add(resp_lib.GET, f"{API}/carbon-zeopp/", json={"count": 3, "results": [rec]},
                     match=[matchers.query_param_matcher({"limit": "2", "offset": str(off)})])
    rows = da.list_values(v2, CP, endpoint="/api/v2/carbon-zeopp/")
    assert [r["id"] for r in rows] == [1, 3]
    assert len(resp_lib.calls) == 3


@resp_lib.activate
def test_list_values_server_that_does_not_page_raises(maps, v2):
    resp_lib.add(resp_lib.GET, f"{API}/carbon-zeopp/", json={"results": [R1, R2]})
    with pytest.raises(da.DataAccessError, match="GET /carbon-zeopp/: offset 2 returns the same records"):
        da.list_values(v2, DENSITY, endpoint="/api/v2/carbon-zeopp/")
    assert len(resp_lib.calls) == 2


def test_list_values_list_filter_other_than_origin_raises(maps, v2):
    with pytest.raises(da.DataAccessError, match="filter material is a list: only origin takes a list"):
        da.list_values(v2, DENSITY, material=["LAGNAK"])


def test_list_values_unknown_filter_and_block_raise(maps, v2):
    with pytest.raises(da.DataAccessError, match="unknown filter version"):
        da.list_values(v2, DENSITY, version="1")
    with pytest.raises(TypeError):
        da.list_values(v2, DENSITY, "kg/m3")
    with pytest.raises(da.DataAccessError, match="unknown filter colour"):
        da.list_values(v2, DENSITY, colour="red")
    with pytest.raises(da.DataAccessError, match="is a block, not an item"):
        da.list_values(v2, "/material/property")


def test_list_values_no_readable_candidate(maps, v2):
    with pytest.raises(da.DataAccessError) as e:
        da.list_values(v2, "/material/property/pure#phase")
    assert "no readable endpoint maps /material/property/pure#phase" in str(e.value)
    assert "/api/v2/heat-capacity/ (heat-capacity.yaml): no read mapping" in str(e.value)
    with pytest.raises(da.DataAccessError, match="left out by endpoint='/api/v2/sources/'"):
        da.list_values(v2, DENSITY, endpoint="/api/v2/sources/")
    with pytest.raises(da.DataAccessError, match="no mapping file maps the item"):
        da.list_values(v2, "/common/condition#temperature")


@resp_lib.activate
def test_list_values_unit_errors(maps, v2):
    add_wide()
    with pytest.raises(da.DataAccessError, match="field 'POAVF' has no unit: cannot convert to '1'"):
        da.list_values(v2, VOID, unit="1")
    with pytest.raises(da.DataAccessError, match="does not convert"):
        da.list_values(v2, DENSITY, unit="K", endpoint="/api/v2/carbon-zeopp/")
    add_table([{**T1, "value": "DSL_WILKINS"}])
    with pytest.raises(da.DataAccessError, match="'DSL_WILKINS' is not a number"):
        da.list_values(v2, DENSITY, unit="kg/m3", endpoint="/api/v2/material-properties/")


@resp_lib.activate
def test_list_values_response_without_record_list(maps, v2):
    resp_lib.add(resp_lib.GET, f"{API}/material-properties/", json={"detail": "x"})
    with pytest.raises(da.DataAccessError, match="did not return a list of records under 'results'"):
        da.list_values(v2, DENSITY, endpoint="/api/v2/material-properties/")


# ── request ──────────────────────────────────────────────────────────────────

CEPCI = {"results": [{"year": 2024, "CEPCI": 800.0}]}
SPEC = {"get": "/cost-indices/", "params": {"year": 2024}, "take": "/results/0/CEPCI", "unit": "1"}


def test_content_hash_names_its_algorithm():
    assert da.content_hash(CEPCI) == "sha256:" + sha256_of(CEPCI)


@resp_lib.activate
def test_request_take_json_pointer_escapes(maps, v2):
    resp_lib.add(resp_lib.GET, f"{API}/x/", json={"a/b": {"c~d": [5, 6]}, "": 7})
    assert da.request(v2, {"get": "/x/", "take": "/a~1b/c~0d/1", "unit": "1"})["value"] == 6
    assert da.request(v2, {"get": "/x/", "take": "/", "unit": "1"})["value"] == 7


@resp_lib.activate
def test_request(maps, v2):
    resp_lib.add(resp_lib.GET, f"{API}/cost-indices/", json=CEPCI, match=[matchers.query_param_matcher({"year": "2024"})])
    assert da.request(v2, SPEC) == {"request": SPEC, "value": 800.0, "unit": "1", "key": None, "hash": da.content_hash(CEPCI)}
    row = da.request(v2, {**SPEC, "key": "/material/property/pure#heat_capacity"})
    assert row["key"] == CP


@resp_lib.activate
@pytest.mark.parametrize("spec, part", [
    ({"get": "/cost-indices/", "take": "/results/0/CEPCI"}, "has no unit"),
    ({"take": "/x", "unit": "1"}, "has no get"),
    ({"get": "/cost-indices/", "unit": "1"}, "has no take"),
    ({**SPEC, "take": "/results/3/CEPCI"}, "holds no '3'"),
    ({**SPEC, "take": "/results/0/CEPCI2"}, "holds no 'CEPCI2'"),
    ({**SPEC, "take": "/results/x"}, "holds no 'x'"),
    ({**SPEC, "take": "/results/00/CEPCI"}, "holds no '00'"),
    ({**SPEC, "take": "/results//CEPCI"}, "holds no ''"),
    ({**SPEC, "take": "results[0].CEPCI"}, "take 'results[0].CEPCI' is not a JSON pointer"),
    ({**SPEC, "take": ""}, "is not a JSON pointer"),
    ({**SPEC, "take": "/~2"}, "is not a JSON pointer"),
    ({**SPEC, "take": "/results~"}, "is not a JSON pointer"),
    ({**SPEC, "unit": None}, "has no unit"),
    ({**SPEC, "get": None}, "has no get"),
    ({**SPEC, "get": "cost-indices/"}, "has no get"),
])
def test_request_errors(maps, v2, spec, part):
    resp_lib.add(resp_lib.GET, f"{API}/cost-indices/", json=CEPCI)
    with pytest.raises(da.DataAccessError) as e:
        da.request(v2, spec)
    assert part in str(e.value)


# ── resolve ──────────────────────────────────────────────────────────────────

@resp_lib.activate
def test_resolve_one_value(maps, v2):
    add_wide(mof="LAGNAK", molecule="N2")
    add_table(material="LAGNAK")
    res = v2.resolve({"$data": DENSITY, "material": "LAGNAK", "species": "N2", "unit": "kg/m3"})
    assert res.value == pytest.approx(1250.0)
    assert [r["id"] for r in res.rows] == [2]
    assert res.rows[0]["filters"] == {"material": {"value": "LAGNAK", "from": "reference"},
                                      "species": {"value": "N2", "from": "reference"}}


@resp_lib.activate
def test_resolve_request(maps, v2):
    resp_lib.add(resp_lib.GET, f"{API}/cost-indices/", json=CEPCI)
    res = da.resolve(v2, {"$request": SPEC})
    assert res.value == 800.0 and res.rows[0]["hash"] == da.content_hash(CEPCI)


@resp_lib.activate
def test_resolve_study_filters_and_their_from(maps, v2):
    add_prices()
    study = {"location": {"country": "GB"}, "price_year": 2030, "assessment_year": 2050}
    res = da.resolve(v2, {"$data": PRICE}, study=study)
    assert res.value == 0.18
    assert res.rows[0]["filters"] == {"location": {"value": {"country": "GB"}, "from": "study"},
                                      "price_year": {"value": 2030, "from": "study"}}
    res = da.resolve(v2, {"$data": PRICE, "price_year": 2040}, study=study)
    assert res.value == 0.25
    assert res.rows[0]["filters"] == {"price_year": {"value": 2040, "from": "reference"},
                                      "location": {"value": {"country": "GB"}, "from": "study"}}


@resp_lib.activate
def test_resolve_zero_and_many_rows(maps, v2):
    add_prices()
    with pytest.raises(da.DataAccessError) as e:
        da.resolve(v2, {"$data": PRICE, "price_year": 1999})
    assert f"no value for {PRICE} with filters {{'price_year': 1999}}" in str(e.value)
    with pytest.raises(da.DataAccessError) as e:
        da.resolve(v2, {"$data": PRICE, "price_year": 2030})
    assert "2 values for" in str(e.value) and "differ in id, location, unit, value" in str(e.value)


@resp_lib.activate
def test_resolve_block_with_binding_and_override(maps, v2):
    add_wide(mof="LAGNAK", molecule="CO2")
    add_table(material="LAGNAK")
    binding = {"density": {"key": DENSITY, "unit": "kg/m3"},
               "cp": "/material/property/pure#heat_capacity",
               "cp_exp": {"key": CP, "origin": "experimental"},
               "void": VOID}
    ref = {"$data": "/material/property", "name": "LAGNAK", "species": "CO2", "origin": "theoretical",
           "binding": "sorbent", "override": {"void": 0.4}}
    res = da.resolve(v2, ref, binding=binding)
    assert res.value == {"density": pytest.approx(1200.0), "cp": 0.9, "cp_exp": 1.1, "void": 0.4}
    assert [r["model_field"] for r in res.rows] == ["density", "cp", "cp_exp", "void"]
    assert res.rows[2]["filters"]["origin"] == {"value": "experimental", "from": "binding"}
    assert res.rows[2]["filters"]["material"] == {"value": "LAGNAK", "from": "reference"}
    assert res.rows[3] == {"model_field": "void", "value": 0.4, "override": True}


def test_resolve_reference_errors(maps, v2):
    cases = [
        ({"$data": DENSITY, "$request": SPEC}, "exactly one of $data and $request"),
        ({"material": "x"}, "exactly one of $data and $request"),
        ({"$data": DENSITY, "colour": "red"}, "reference key 'colour' is not one of"),
        ({"$data": "/material/property", "name": "x"}, "block reference '/material/property' has no binding"),
        ({"$data": DENSITY, "name": "a", "material": "b"}, "name and material differ"),
        ("x", "is not an object"),
        ({"$data": DENSITY, "+species": "N2"}, "reference key '+species' is not one of"),
        ({"$data": DENSITY, "material": "x", "override": {"x": 1}}, "override is for a block, not an item"),
        ({"$data": DENSITY, "material": "x", "binding": "zz"}, "binding is for a block, not an item"),
        ({"$request": SPEC, "material": "X", "unit": "kg"}, "a $request reference holds no other key"),
    ]
    for ref, part in cases:
        with pytest.raises(da.DataAccessError) as e:
            da.resolve(v2, ref)
        assert part in str(e.value)
    block = {"$data": "/material/property/pure", "name": "x"}
    for binding, part in [({"t": "/common/condition#temperature"}, "is not an item of block '/material/property/pure'"),
                          ({"t": {"unit": "K"}}, "is not an item address or an object with a key"),
                          ({"t": {"key": DENSITY, "colour": 1}}, "key 'colour' is not key, unit or a filter name"),
                          ({"t": {"key": DENSITY, "+origin": "b"}}, "key '+origin' is not key, unit or a filter name")]:
        with pytest.raises(da.DataAccessError) as e:
            da.resolve(v2, block, binding=binding)
        assert part in str(e.value)


# ── resolve_document ─────────────────────────────────────────────────────────

def case_doc():
    return {"format": "prisma_v2.case_graph.v1",
            "graph": {"nodes": [
                {"node_id": "plant", "config": {"hours_per_year": 8500, "cepci": {"$request": SPEC}}},
                {"node_id": "contactor", "config": {
                    "rho/kg": {"$data": DENSITY, "material": "LAGNAK", "species": "N2", "unit": "kg/m3"},
                    "sorbent": {"$data": "/material/property", "name": "LAGNAK", "species": "CO2",
                                "origin": "theoretical", "binding": "sorbent", "override": {"void": 0.4}},
                    "list": [1, {"$request": SPEC}]}}]},
            "study": {"price_year": 2030, "note": {"$data": "/not/a/reference"}}}


@resp_lib.activate
def test_resolve_document_all_three_forms_and_lock(maps, v2):
    resp_lib.add(resp_lib.GET, f"{API}/cost-indices/", json=CEPCI)
    resp_lib.add(resp_lib.GET, f"{API}/table-timestamps/", json={"timestamps": {"Carbon_ZeoPP": "2026-11-01T10:00:00Z"}})
    add_wide(mof="LAGNAK", molecule="N2")
    add_wide(mof="LAGNAK", molecule="CO2")
    add_table(material="LAGNAK")
    doc = case_doc()
    bindings = {"sorbent": {"cp": CP, "void": VOID}}
    resolved, lock = da.resolve_document(v2, doc, bindings=bindings)
    assert doc == case_doc()
    cfg = resolved["graph"]["nodes"][1]["config"]
    assert resolved["graph"]["nodes"][0]["config"] == {"hours_per_year": 8500, "cepci": 800.0}
    assert cfg["rho/kg"] == pytest.approx(1250.0)
    assert cfg["sorbent"] == {"cp": 0.9, "void": 0.4}
    assert cfg["list"] == [1, 800.0]
    assert resolved["study"] == doc["study"]
    assert {k: lock[k] for k in ("_schema", "source_hash", "resolved_hash", "client", "server", "mappings")} == {
        "_schema": "prisma_api.case_lock.v1", "source_hash": da.content_hash(doc), "resolved_hash": da.content_hash(resolved),
        "client": {"tool": "prisma_api", "tool_version": prisma_api.__version__}, "server": API,
        "mappings": json.loads((da.FOLDER / "SOURCE.json").read_text(encoding="utf-8"))}
    assert [r["path"] for r in lock["references"]] == [
        "/graph/nodes/0/config/cepci", "/graph/nodes/1/config/rho~1kg", "/graph/nodes/1/config/sorbent",
        "/graph/nodes/1/config/list/1"]
    rho = lock["references"][1]
    assert rho["reference"] == doc["graph"]["nodes"][1]["config"]["rho/kg"]
    assert rho["value"] == pytest.approx(1250.0)
    assert rho["rows"][0]["table_timestamp"] == "2026-11-01T10:00:00Z"
    assert "table_timestamp" not in lock["references"][0]["rows"][0]
    assert [r.get("model_field") for r in lock["references"][2]["rows"]] == ["cp", "void"]
    assert sum(c.request.url.startswith(f"{API}/table-timestamps/") for c in resp_lib.calls) == 1
    assert sum(c.request.url.startswith(f"{API}/cost-indices/") for c in resp_lib.calls) == 1
    assert list(lock)[:2] == ["_schema", "read_at"]
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", lock["read_at"])
    assert lock["references"][2]["binding"] == bindings["sorbent"]
    assert lock["references"][2]["binding"] is not bindings["sorbent"]
    assert ["binding" in r for r in lock["references"]] == [False, False, True, False]


@resp_lib.activate
def test_resolve_document_reads_each_source_once(tmp_path, monkeypatch, v2):
    wide = json.loads(json.dumps(WIDE))
    del wide["views"][0]["read"]["page"]
    folder = write_folder(tmp_path / "m", {"carbon-zeopp.yaml": wide})
    monkeypatch.setattr(da, "_package_maps", lambda: da._load(folder))
    resp_lib.add(resp_lib.GET, f"{API}/carbon-zeopp/", json={"results": [R1]})
    resp_lib.add(resp_lib.GET, f"{API}/table-timestamps/", json={"timestamps": {}})
    ref = {"$data": "/material/property", "name": "LAGNAK", "species": "CO2", "binding": "b"}
    doc = {"format": "f", "graph": {"nodes": [{"config": {"s": ref}}]}}
    resolved, _ = da.resolve_document(v2, doc, bindings={"b": {"rho": DENSITY, "cp": CP, "void": VOID}})
    assert resolved["graph"]["nodes"][0]["config"]["s"] == {"rho": 1.2, "cp": 0.9, "void": 0.6}
    assert [c.request.url.split("?")[0] for c in resp_lib.calls] == [f"{API}/carbon-zeopp/", f"{API}/table-timestamps/"]


def test_resolve_document_reads_no_plus_study(maps, v2):
    doc = {"format": "f", "+study": {"note": {"$data": "/not/a/block"}}}
    with pytest.raises(da.DataAccessError, match="block path '/not/a/block' is not in items.csv"):
        da.resolve_document(v2, doc)


@resp_lib.activate
def test_resolve_document_unknown_table_timestamp(maps, v2):
    resp_lib.add(resp_lib.GET, f"{API}/table-timestamps/", json={"timestamps": {}})
    add_wide(mof="LAGNAK", molecule="N2")
    add_table(material="LAGNAK")
    doc = {"format": "f", "graph": {"nodes": [{"config": {"rho": {"$data": DENSITY, "material": "LAGNAK", "species": "N2"}}}]}}
    _, lock = da.resolve_document(v2, doc)
    assert lock["references"][0]["rows"][0]["table_timestamp"] is None


@resp_lib.activate
def test_resolve_document_without_reference(maps, v2):
    doc = {"format": "f", "graph": {"nodes": [{"config": {"a": 1, "b": [{"c": 2}]}}]}, "study": {"x": {"$data": DENSITY}}}
    resolved, lock = da.resolve_document(v2, doc)
    assert resolved == doc and resolved is not doc
    assert lock["references"] == [] and len(resp_lib.calls) == 0


def test_resolve_document_missing_binding(maps, v2):
    doc = {"format": "f", "graph": {"nodes": [{"config": {"s": {"$data": "/material/property", "binding": "sorbent"}}}]}}
    with pytest.raises(da.DataAccessError, match="/graph/nodes/0/config/s: binding 'sorbent' is not in the bindings"):
        da.resolve_document(v2, doc, bindings={"other": {}})
