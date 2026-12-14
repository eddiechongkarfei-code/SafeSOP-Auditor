"""Tests for safesop_sds. Run: python3 tests/test_sds.py"""
import json, sys, tempfile, traceback
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import safesop_sds as sds

TESTS = []
def test(fn):
    TESTS.append(fn); return fn

# ---- Task 1: names and CID lookup
@test
def test_normalise_formula_and_abbreviation():
    assert sds.normalise_name("NaCl") == "sodium chloride"
    assert sds.normalise_name("DCM") == "dichloromethane"

@test
def test_normalise_strips_grade_and_concentration():
    assert sds.normalise_name("anhydrous sodium sulfate") == "sodium sulfate"
    assert sds.normalise_name("Ethanol (95%)") == "ethanol"
    assert sds.normalise_name("1 M sulfuric acid") == "sulfuric acid"
    assert sds.normalise_name("glacial acetic acid") == "acetic acid"

@test
def test_find_cid_reads_identifier_list():
    orig = sds.fetch_json
    sds.fetch_json = lambda url, timeout=8: {"IdentifierList": {"CID": [702, 9999]}}
    try:
        assert sds.find_cid("ethanol") == 702
    finally:
        sds.fetch_json = orig

@test
def test_find_cid_none_when_unknown_raises_when_offline():
    orig = sds.fetch_json
    def missing(url, timeout=8): raise sds.NotFound("404")
    def offline(url, timeout=8): raise sds.LookupFailed("offline")
    try:
        sds.fetch_json = missing
        assert sds.find_cid("not a chemical") is None
        sds.fetch_json = offline
        try:
            sds.find_cid("ethanol"); assert False, "should raise"
        except sds.LookupFailed:
            pass
    finally:
        sds.fetch_json = orig

# ---- Task 2: parsing PubChem into an SDS record
FIX = ROOT / "tests" / "fixtures"
def _load(cid):
    d = json.load(open(FIX / f"pubchem_{cid}.json"))
    return d["safety"], d["props"]

@test
def test_parse_ghs_signal_pictograms_and_hazards():
    rec = sds.parse_record(702, *_load(702))
    assert rec["found"] is True and rec["name"] == "Ethanol" and rec["cid"] == 702
    assert rec["signal"] == "Danger"
    assert [p["code"] for p in rec["pictograms"]] == ["GHS02", "GHS07"]
    codes = [h["code"] for h in rec["hazards"]]
    assert codes[0] == "H225" and codes.count("H225") == 1
    assert "H319" in codes and "H371" not in codes          # 5.2 % of notifications: dropped
    assert "H226" not in codes                              # second source ignored once the first gave statements
    assert rec["hazards"][0]["text"] == "Highly Flammable liquid and vapor"
    assert rec["precautions"] == ["P210", "P233", "P240", "P305+P351+P338", "P501"]

@test
def test_parse_sections_and_properties():
    rec = sds.parse_record(702, *_load(702))
    assert rec["cas"] == "64-17-5"
    assert rec["properties"] == {"boiling_point": "78.2 °C", "melting_point": "-114 °C", "flash_point": "13 °C (closed cup)"}
    assert rec["first_aid"][0].startswith("EYES:") and "Fresh air, rest." in rec["first_aid"]
    assert rec["storage"] == ["Fireproof. Separated from strong oxidants."]
    assert rec["spill"][0].startswith("Collect leaking liquid")
    assert rec["disposal"][0].startswith("SRP:")
    assert rec["fire"] == ["Use powder, alcohol-resistant foam, water in large amounts, carbon dioxide."]
    assert rec["source_url"] == "https://pubchem.ncbi.nlm.nih.gov/compound/702"

@test
def test_parse_no_ghs_classification():
    rec = sds.parse_record(5234, *_load(5234))
    assert rec["hazards"] == [] and rec["signal"] is None and rec["pictograms"] == []
    assert rec["ghs_note"].startswith("Reported as not meeting GHS hazard criteria")

@test
def test_parse_limits_items_and_length():
    safety, props = _load(702)
    long = "x" * 900
    safety["Record"]["Section"][0]["Section"][1]["Section"][0]["Information"] = [
        {"ReferenceNumber": 1, "Name": "First Aid", "Value": {"StringWithMarkup": [{"String": long}]}} for _ in range(7)]
    rec = sds.parse_record(702, safety, props)
    assert len(rec["first_aid"]) <= 4 and all(len(x) <= 300 for x in rec["first_aid"])

@test
def test_hazards_from_ghs_maps_codes():
    assert sds.hazards_from_ghs(["H225", "H319"]) == ["flammable", "irritant"]
    assert sds.hazards_from_ghs(["H314", "H350", "H331", "H300"]) == ["corrosive", "carcinogen", "toxic", "acutely toxic"]
    assert sds.hazards_from_ghs(["H220", "H272", "H260", "H360", "H317", "H999"]) == \
        ["flammable gas", "oxidiser", "water-reactive", "reproductive toxin", "sensitiser"]

# ---- Task 3: bundled data, cache, batch lookup
def _fake_fetch(calls):
    safety, props = _load(702)
    def fetch(url, timeout=8):
        calls.append(url)
        if "/cids/" in url:
            return {"IdentifierList": {"CID": [702]}}
        if "Safety" in url:
            return safety
        for heading, rec in props.items():
            if urllib.parse.quote_plus(heading) in url or urllib.parse.quote(heading) in url:
                return rec
        raise sds.LookupFailed("404")
    return fetch

import urllib.parse

@test
def test_lookup_fetches_then_uses_cache_offline():
    calls = []
    orig = sds.fetch_json
    with tempfile.TemporaryDirectory() as d:
        try:
            sds.fetch_json = _fake_fetch(calls)
            rec = sds.lookup("Ethanol (95%)", cache_dir=Path(d), bundle={})
            assert rec["found"] and rec["cid"] == 702 and rec["properties"]["boiling_point"] == "78.2 °C"
            assert (Path(d) / "ethanol.json").exists()
            def boom(url, timeout=8): raise sds.LookupFailed("offline")
            sds.fetch_json = boom
            again = sds.lookup("ethanol", cache_dir=Path(d), bundle={})
            assert again["found"] and again["cid"] == 702
        finally:
            sds.fetch_json = orig

@test
def test_lookup_bundle_wins_without_network():
    orig = sds.fetch_json
    def boom(url, timeout=8): raise AssertionError("network used")
    sds.fetch_json = boom
    try:
        with tempfile.TemporaryDirectory() as d:
            rec = sds.lookup("EtOH", cache_dir=Path(d), bundle={"ethanol": {"found": True, "name": "Ethanol", "cid": 702}})
            assert rec["found"] and rec["name"] == "Ethanol"
            assert rec["links"]["pubchem"].endswith("/compound/702")
    finally:
        sds.fetch_json = orig

@test
def test_lookup_offline_uncached_is_not_found_with_links():
    orig = sds.fetch_json
    def boom(url, timeout=8): raise sds.LookupFailed("offline")
    sds.fetch_json = boom
    try:
        with tempfile.TemporaryDirectory() as d:
            rec = sds.lookup("zinc chloride", cache_dir=Path(d), bundle={})
            assert rec["found"] is False and rec["name"] == "zinc chloride"
            assert set(rec["links"]) == {"pubchem", "sigma", "fisher"}
            assert "zinc%20chloride" in rec["links"]["sigma"] and "zinc%20chloride" in rec["links"]["fisher"]
            assert not (Path(d) / "zinc chloride.json").exists()        # a miss is not cached: retry next time
    finally:
        sds.fetch_json = orig

@test
def test_lookup_many_budget_zero_skips_network():
    calls = []
    orig = sds.fetch_json
    sds.fetch_json = _fake_fetch(calls)
    try:
        with tempfile.TemporaryDirectory() as d:
            out = sds.lookup_many(["ethanol", "hexane"], budget_s=0, cache_dir=Path(d), bundle={})
            assert calls == [] and [r["found"] for r in out.values()] == [False, False]
            assert list(out) == ["ethanol", "hexane"]
    finally:
        sds.fetch_json = orig

@test
def test_build_bundle_writes_found_records():
    calls = []
    orig = sds.fetch_json
    sds.fetch_json = _fake_fetch(calls)
    sds.PAUSE_S = 0
    try:
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "sds_data.json"
            report = sds.build_bundle(["ethanol", "EtOH"], path)
            data = json.load(open(path, encoding="utf-8"))
            assert list(data) == ["ethanol"] and data["ethanol"]["cid"] == 702
            assert report == {"found": ["ethanol"], "missing": [], "mixtures": []}
    finally:
        sds.fetch_json = orig

# ---- Task 4: SDS data feeds the audit
import safesop_audit as audit

ZN_SOP = """Experiment 2: Zinc salts
Procedure
1. Dissolve 2 g of zinc chloride in 20 mL of ethanol in a beaker.
2. Stir until clear."""

def _zn_ner(text):
    i = text.find("zinc chloride")
    return [(i, i + len("zinc chloride"), "Material")] if i >= 0 else []

def _fake_lookup(names):
    out = {}
    for n in names:
        if n.lower() == "zinc chloride":
            out[n] = {"found": True, "name": "Zinc chloride", "cid": 5727, "hazards": [{"code": "H314", "text": "Causes severe skin burns"}],
                      "ghs_note": None, "links": sds.links("zinc chloride", 5727)}
        elif n.lower() == "ethanol":
            out[n] = {"found": True, "name": "Ethanol", "cid": 702, "hazards": [{"code": "H225", "text": "Highly flammable"}, {"code": "H319", "text": "eye"}],
                      "ghs_note": None, "links": sds.links("ethanol", 702)}
        else:
            out[n] = sds.not_found(n)
    return out

@test
def test_unknown_chemical_gets_ghs_hazards_and_findings():
    plain = audit.analyse(ZN_SOP, _zn_ner)
    zn = next(c for c in plain["chemicals"] if c["as_written"] == "zinc chloride")
    assert zn["known"] is False and zn["hazards"] == []
    r = audit.analyse(ZN_SOP, _zn_ner, sds_lookup=_fake_lookup)
    zn = next(c for c in r["chemicals"] if c["as_written"] == "zinc chloride")
    assert zn["hazards"] == ["corrosive"] and zn["known_from"] == "PubChem" and zn["known"] is True
    gloves = next(f for f in r["findings"] if f["title"] == "Gloves are not specified")
    assert gloves["severity"] == "high"
    eth = next(c for c in r["chemicals"] if c["name"] == "ethanol")
    assert eth["hazards"] == ["flammable", "volatile"] and "known_from" not in eth   # built-in hazards kept
    assert [x["name"] for x in r["sds"]] == ["Ethanol" if c["name"] == "ethanol" else "Zinc chloride" for c in r["chemicals"]]

@test
def test_sds_lookup_failure_does_not_break_audit():
    def broken(names): raise RuntimeError("boom")
    r = audit.analyse(ZN_SOP, _zn_ner, sds_lookup=broken)
    assert r["findings"] and all(not x["found"] for x in r["sds"])

@test
def test_web_stream_has_sds_stage_and_records():
    import safesop_web
    orig = sds.lookup_many
    sds.lookup_many = lambda names, **kw: _fake_lookup(names)
    try:
        client = safesop_web.make_app(_zn_ner).test_client()
        resp = client.post("/api/audit", json={"text": ZN_SOP})
        events = [json.loads(l) for l in resp.data.decode().splitlines() if l.strip()]
        stages = [(e["stage"], e["state"]) for e in events if e["type"] == "stage"]
        assert ("sds", "done") in stages and stages.index(("sds", "done")) < stages.index(("check", "done"))
        done = next(e for e in events if e["type"] == "stage" and e["stage"] == "sds" and e["state"] == "done")
        assert done["detail"] == "2 of 2 found"
        result = next(e for e in events if e["type"] == "result")["result"]
        assert len(result["sds"]) == 2 and "working_text" not in result
    finally:
        sds.lookup_many = orig

# ---- Task 5: Word appendix
@test
def test_word_export_has_sds_appendix():
    import io
    from docx import Document
    rec = sds.parse_record(702, *_load(702)); rec["links"] = sds.links("ethanol", 702, "64-17-5")
    revised = {"title": "X (safety-reviewed)", "sections": [{"heading": "Procedure", "numbered": True, "items": [{"text": "Add ethanol.", "kind": "original", "refs": [], "n": 1}]}]}
    doc = Document(io.BytesIO(audit.revised_to_docx(revised, [rec, sds.not_found("zinc chloride")])))
    text = "\n".join([p.text for p in doc.paragraphs] + [c.text for t in doc.tables for r in t.rows for c in r.cells])
    assert "Reagent safety summaries (from PubChem)" in text
    assert "H225" in text and "Danger" in text and "78.2 °C" in text     # compact table since the v3 report: no first-aid text
    assert "zinc chloride" in text and sds.not_found("zinc chloride")["reason_text"] in text
    plain = Document(io.BytesIO(audit.revised_to_docx(revised)))
    assert "Reagent safety summaries" not in "\n".join(p.text for p in plain.paragraphs)

# ---- Final review fixes
import http.client, time as _time

def _http_error(code):
    return sds.LookupFailed(f"HTTP {code}") if code != 404 else sds.NotFound("HTTP 404")

@test
def test_throttled_safety_request_is_not_cached_as_unclassified():
    safety, props = _load(702)
    def fetch(url, timeout=8):
        if "/cids/" in url: return {"IdentifierList": {"CID": [6344]}}
        if "Safety" in url: raise sds.LookupFailed("HTTP 503 ServerBusy")
        raise sds.NotFound("404")
    orig = sds.fetch_json; sds.fetch_json = fetch
    try:
        with tempfile.TemporaryDirectory() as d:
            rec = sds.lookup("dichloromethane", cache_dir=Path(d), bundle={})
            assert rec["found"] is False and not list(Path(d).glob("*.json"))
            path = Path(d) / "b.json"
            report = sds.build_bundle(["dichloromethane"], path)
            assert report["missing"] == ["dichloromethane"] and json.load(open(path)) == {}
    finally:
        sds.fetch_json = orig

@test
def test_missing_safety_section_404_still_found():
    def fetch(url, timeout=8):
        if "/cids/" in url: return {"IdentifierList": {"CID": 5234 and [5234]}}
        raise sds.NotFound("PUGVIEW.NotFound")
    orig = sds.fetch_json; sds.fetch_json = fetch
    try:
        with tempfile.TemporaryDirectory() as d:
            rec = sds.lookup("sodium chloride", cache_dir=Path(d), bundle={})
            assert rec["found"] is True and rec["cid"] == 5234 and rec["hazards"] == []
    finally:
        sds.fetch_json = orig

@test
def test_network_failure_stops_further_requests():
    calls = []
    def fetch(url, timeout=8):
        calls.append(url); raise sds.LookupFailed("URLError: no route")
    orig = sds.fetch_json; sds.fetch_json = fetch
    try:
        with tempfile.TemporaryDirectory() as d:
            names = [f"reagent {i}" for i in range(10)] + ["hexane"]
            out = sds.lookup_many(names, cache_dir=Path(d), bundle={}, workers=4)
            assert len(calls) <= 4 and all(not r["found"] for r in out.values())   # at most the requests already in flight
            assert out["hexane"]["reason"] == "offline"
    finally:
        sds.fetch_json = orig

@test
def test_budget_is_enforced_inside_a_reagent():
    seen = []
    def slow(url, timeout=8):
        seen.append(timeout); _time.sleep(min(timeout, 0.15))
        if "/cids/" in url: return {"IdentifierList": {"CID": [702]}}
        raise sds.NotFound("404")
    orig = sds.fetch_json; sds.fetch_json = slow
    try:
        with tempfile.TemporaryDirectory() as d:
            t0 = _time.monotonic()
            out = sds.lookup_many(["a1", "a2", "a3", "a4", "a5", "a6"], budget_s=0.4, cache_dir=Path(d), bundle={}, workers=1)
            assert _time.monotonic() - t0 < 0.9
            assert all(t <= 0.4 for t in seen)
            assert any(r.get("reason") == "time limit" for r in out.values())
    finally:
        sds.fetch_json = orig

@test
def test_unexpected_errors_become_not_found_and_bundle_survives():
    def fetch(url, timeout=8):
        if "acetone" in url: raise http.client.IncompleteRead(b"")
        if "/cids/" in url: return {"IdentifierList": {"CID": [702]}}
        if "Safety" in url: return {"Record": {"RecordTitle": "X", "Section": [{"TOCHeading": "GHS Classification", "Information": [{"Name": "Signal"}]}]}}
        raise sds.NotFound("404")
    orig = sds.fetch_json; sds.fetch_json = fetch
    try:
        with tempfile.TemporaryDirectory() as d:
            out = sds.lookup_many(["acetone", "weird"], cache_dir=Path(d), bundle={"ethanol": {"found": True, "name": "Ethanol", "cid": 702}})
            assert out["acetone"]["found"] is False
            out2 = sds.lookup_many(["ethanol"], cache_dir=Path(d), bundle={"ethanol": {"found": True, "name": "Ethanol", "cid": 702}})
            assert out2["ethanol"]["found"] is True
    finally:
        sds.fetch_json = orig

@test
def test_fetch_json_wraps_http_exceptions():
    import urllib.request as ur
    orig = ur.urlopen
    def bad(req, timeout=8): raise http.client.IncompleteRead(b"")
    ur.urlopen = bad
    try:
        try:
            sds.fetch_json("https://example.invalid/x")
            assert False, "should raise"
        except sds.LookupFailed:
            pass
    finally:
        ur.urlopen = orig

@test
def test_normalise_keeps_chemical_parentheses():
    assert sds.normalise_name("iron(III) chloride") == "iron(iii) chloride"
    assert sds.normalise_name("tris(hydroxymethyl)aminomethane") == "tris(hydroxymethyl)aminomethane"
    assert sds.normalise_name("95% ethanol") == "ethanol"
    assert sds.normalise_name("hydrogen peroxide 30%") == "hydrogen peroxide"
    assert sds.normalise_name("conc. H2SO4") == "sulfuric acid"
    assert sds.normalise_name("silver nitrate solution") == "silver nitrate"
    assert sds.normalise_name("aq. ammonium thiocyanate") == "ammonium thiocyanate"
    assert sds.normalise_name("sodium hydroxide (0.1 M)") == "sodium hydroxide"

@test
def test_ghs_uses_company_share_and_orders_by_share():
    def ghs(*strings):
        return {"Record": {"RecordTitle": "T", "Section": [{"TOCHeading": "GHS Classification", "Information": [
            {"ReferenceNumber": 1, "Name": "Signal", "Value": {"StringWithMarkup": [{"String": "Warning"}]}},
            {"ReferenceNumber": 1, "Name": "GHS Hazard Statements", "Value": {"StringWithMarkup": [{"String": x} for x in strings]}}]}]}}
    nacl = sds.parse_record(5234, ghs("Reported as not meeting GHS hazard criteria by 2394 of 2444 companies. For more detailed information, please visit ECHA C&L website.",
                                      "Of the 1 notification(s) provided by 50 of 2444 companies with hazard statement code(s):",
                                      "H319 (100%): Causes serious eye irritation [Warning Serious eye damage/eye irritation]"), {})
    assert nacl["hazards"] == [] and nacl["signal"] is None and nacl["ghs_note"].startswith("Reported as not meeting")
    eth = sds.parse_record(702, ghs("Reported as not meeting GHS hazard criteria by 4 of 3018 companies.",
                                    "Of the 45 notification(s) provided by 3014 of 3018 companies with hazard statement code(s):",
                                    "H319 (85.3%): Causes serious eye irritation [Warning]", "H225 (99.9%): Highly Flammable liquid and vapor [Danger]"), {})
    assert [h["code"] for h in eth["hazards"]] == ["H225", "H319"] and eth["signal"] == "Warning"

# ---- Real PubChem data (checked 2026-12-06): several GHS groups per compound
def _info(ref, name, *strings):
    return {"ReferenceNumber": ref, "Name": name, "Value": {"StringWithMarkup": [{"String": x} for x in strings]}}

def _ghs_record(*infos):
    return {"Record": {"RecordTitle": "T", "Section": [{"TOCHeading": "GHS Classification", "Information": list(infos)}]}}

_ECHA_SUMMARY = "ECHA C&L Notifications Summary"

@test
def test_ghs_prefers_echa_majority_over_mislinked_first_group():
    # Sodium chloride: group 97 is an EU CLP entry for a dyestuff that PubChem links to NaCl; ECHA says 89.2% not hazardous
    nacl = sds.parse_record(5234, _ghs_record(
        _info(97, "Signal", "Danger"),
        _info(97, "GHS Hazard Statements", "H318: Causes serious eye damage [Danger Serious eye damage/eye irritation]",
              "H412: Harmful to aquatic life with long lasting effects [Hazardous to the aquatic environment, long-term hazard]"),
        _info(52, "Note", "This chemical does not meet GHS hazard criteria for 89.2% (1840 of 2063) of all reports."),
        _info(52, "Signal", "Warning"),
        _info(52, "GHS Hazard Statements", "H319 (10.8%): Causes serious eye irritation [Warning Serious eye damage/eye irritation]"),
        _info(52, _ECHA_SUMMARY, "Aggregated GHS information provided per 2063 reports by companies from 13 notifications to the ECHA C&L Inventory.",
              "Reported as not meeting GHS hazard criteria per 1840 of 2063 reports by companies.",
              "There are 9 notifications provided by 223 of 2063 reports by companies with hazard statement code(s).")), {})
    assert nacl["hazards"] == [] and nacl["signal"] is None and nacl["pictograms"] == []
    assert nacl["ghs_note"].startswith("Reported as not meeting GHS hazard criteria") and "1840 of 2063" in nacl["ghs_note"]

@test
def test_ghs_not_classified_echa_beats_later_nite_group():
    na2so4 = sds.parse_record(24436, _ghs_record(
        _info(39, "Note", "This chemical does not meet GHS hazard criteria for 96.5% (4127 of 4277) of all reports."),
        _info(39, "GHS Hazard Statements", "Not Classified",
              "Reported as not meeting GHS hazard criteria by 4127 of 4277 companies (only 3.5% companies provided GHS information)."),
        _info(39, _ECHA_SUMMARY, "Reported as not meeting GHS hazard criteria per 4127 of 4277 reports by companies."),
        _info(43, "GHS Hazard Statements", "Not Classified", "Reported as not meeting GHS hazard criteria by 1 of 1 companies."),
        _info(70, "Signal", "Danger"),
        _info(70, "GHS Hazard Statements", "H320: Causes eye irritation [Warning Serious eye damage/eye irritation]",
              "H370: Causes damage to organs [Danger Specific target organ toxicity, single exposure]")), {})
    assert na2so4["hazards"] == [] and na2so4["signal"] is None
    assert na2so4["ghs_note"].startswith("Reported as not meeting GHS hazard criteria") and "4127 of 4277" in na2so4["ghs_note"]

@test
def test_ghs_uses_echa_group_when_classified():
    caffeine = sds.parse_record(2519, _ghs_record(
        _info(259, "Signal", "Danger"),
        _info(259, "GHS Hazard Statements", "H301: Toxic if swallowed [Danger Acute toxicity, oral]",
              "H360: May damage fertility or the unborn child [Danger Reproductive toxicity]"),
        _info(48, "Note", "This chemical does not meet GHS hazard criteria for 0.6% (13  of 2217) of reports."),
        _info(48, "Signal", "Warning"),
        _info(48, "GHS Hazard Statements", "H302 (98.9%): Harmful if swallowed [Warning Acute toxicity, oral]"),
        _info(48, _ECHA_SUMMARY, "Reported as not meeting GHS hazard criteria per 13 of 2217 reports by companies.")), {})
    assert [h["code"] for h in caffeine["hazards"]] == ["H302"] and caffeine["signal"] == "Warning"

@test
def test_ghs_without_echa_falls_back_to_first_group():
    rec = sds.parse_record(1, _ghs_record(
        _info(259, "Signal", "Danger"),
        _info(259, "GHS Hazard Statements", "H301: Toxic if swallowed [Danger Acute toxicity, oral]")), {})
    assert [h["code"] for h in rec["hazards"]] == ["H301"] and rec["signal"] == "Danger"

@test
def test_records_carry_parser_version_and_stale_ones_are_refreshed():
    calls = []
    orig = sds.fetch_json
    sds.fetch_json = _fake_fetch(calls)
    sds.PAUSE_S = 0
    try:
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "sds_data.json"
            stale = {"found": True, "name": "Ethanol", "cid": 702, "hazards": []}
            json.dump({"ethanol": stale}, open(path, "w", encoding="utf-8"))
            report = sds.build_bundle(["ethanol"], path)
            data = json.load(open(path, encoding="utf-8"))
            assert report["found"] == ["ethanol"] and data["ethanol"]["v"] == sds.PARSER_VERSION
            assert "H225" in [h["code"] for h in data["ethanol"]["hazards"]]
            # stale cache file is ignored and fetched again
            cache = Path(d) / "cache"; cache.mkdir()
            json.dump(stale, open(cache / "ethanol.json", "w", encoding="utf-8"))
            rec = sds.lookup("ethanol", cache_dir=cache, bundle={})
            assert rec["v"] == sds.PARSER_VERSION and rec["hazards"]
    finally:
        sds.fetch_json = orig

@test
def test_silica_gel_and_mixtures():
    assert sds.normalise_name("silica gel") == "silicon dioxide"
    assert sds.normalise_name("sodium acetate") == "127-09-3"  # by name PubChem returns a minor record without CAS or GHS data
    orig = sds.fetch_json
    def boom(url, timeout=8): raise AssertionError("network used for a mixture")
    sds.fetch_json = boom
    try:
        for name, cas in (("starch", "9005-25-8"), ("petroleum ether", "8032-32-4")):
            rec = sds.lookup(name, cache_dir=Path(tempfile.mkdtemp()), bundle={})
            assert rec["found"] is False and rec["reason"] == "mixture" and rec["cas"] == cas
            assert cas in rec["links"]["sigma"] and "mixture" in rec["reason_text"]
        with tempfile.TemporaryDirectory() as d:
            report = sds.build_bundle(["starch"], Path(d) / "b.json")
            assert report == {"found": [], "missing": [], "mixtures": ["starch"]}
    finally:
        sds.fetch_json = orig

@test
def test_ghs_reads_greater_than_percentages():
    acetone = sds.parse_record(180, _ghs_record(
        _info(81, "Note", "This chemical does not meet GHS hazard criteria for < 0.1% (2  of 5005) of reports."),
        _info(81, "Signal", "Danger"),
        _info(81, "GHS Hazard Statements", "H225 (> 99.9%): Highly Flammable liquid and vapor [Danger Flammable liquids]",
              "H319 (> 99.9%): Causes serious eye irritation [Warning Serious eye damage/eye irritation]",
              "H336 (98.7%): May cause drowsiness or dizziness [Warning Specific target organ toxicity, single exposure; Narcotic effects]"),
        _info(81, _ECHA_SUMMARY, "Reported as not meeting GHS hazard criteria per 2 of 5005 reports by companies.")), {})
    assert [h["code"] for h in acetone["hazards"]] == ["H225", "H319", "H336"]
    assert acetone["hazards"][0]["text"] == "Highly Flammable liquid and vapor"
    note_only = sds.parse_record(180, _ghs_record(
        _info(81, "Note", "This chemical does not meet GHS hazard criteria for < 0.1% (2  of 5005) of reports."),
        _info(81, "GHS Hazard Statements", "H225 (> 99.9%): Highly Flammable liquid and vapor [Danger Flammable liquids]")), {})
    assert [h["code"] for h in note_only["hazards"]] == ["H225"]

if __name__ == "__main__":
    failed = 0
    for fn in TESTS:
        try:
            fn(); print("PASS", fn.__name__)
        except Exception:
            failed += 1; print("FAIL", fn.__name__); traceback.print_exc(limit=1)
    print(f"{len(TESTS) - failed}/{len(TESTS)} passed")
    sys.exit(1 if failed else 0)
