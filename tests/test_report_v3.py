"""Regression tests for the v3 test report (V3-01 ... V3-09). Run: python3 tests/test_report_v3.py"""
import json, sys, tempfile, traceback
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import safesop_audit as audit
import safesop_sds as sds

TESTS = []
def test(fn):
    TESTS.append(fn); return fn


# ---- V3-01: a handout that is not a procedure
MANUAL = """Experiment 1: General introduction to lab room, Safety
Guidelines, Basic Laboratory Procedures, Significant figures,
Theory of errors
Objectives:
1. Understand the general structure of the chemistry lab and understand the safety guidelines
together with basic laboratory procedures
2. Understand significant figures and theory of errors
Introduction:
Safety is the primary concern in any science laboratory including organic chemistry laboratory.
Chemicals, particularly organic chemicals, are almost all potentially hazardous.
General safety regulation:
 Students are not allowed to work alone without the supervision of lab instructor.
 Foods, drinks and smoking are strictly prohibited inside the laboratory.
 Wash your hands before and after the practical session.
 Keep the work space clean and tidy during and after the experiment.
Dress code in the laboratory:
 Students must wear lab coat during the whole practical session.
 Do not wear sandals, slippers and high heel shoes inside the lab.
 Students with long hair must get their hair tied up.
Instruments/Equipment:
 Handle all instruments and equipment with care.
 Get permission from the lab instructor before operating any equipment.
""" + "\n".join("Background sentence number %d about errors and significant figures in measurements." % i for i in range(60))

@test
def test_v301_bullets_beat_two_numbered_objectives():
    parsed = audit.parse_sop(MANUAL)
    texts = [s["text"] for s in parsed["steps"]]
    assert len(texts) >= 9, texts[:3]
    assert texts[0].startswith("Students are not allowed"), texts[0]
    assert not any("Dress code" in t for t in texts), texts      # sub-headings are not glued onto a rule
    assert max(len(t) for t in texts) < 1200
    assert parsed["title"] == ("Experiment 1: General introduction to lab room, Safety Guidelines, Basic Laboratory "
                               "Procedures, Significant figures, Theory of errors"), parsed["title"]
    notices = " ".join(n["text"] for n in audit.analyse(MANUAL)["notices"])
    assert "reads like safety rules" in notices or "rather than a procedure" in notices, notices

@test
def test_v301_few_steps_from_a_long_text_warns():
    text = "Experiment 4: Notes\nProcedure\n1. Weigh the sample.\n2. Dissolve it in water and then read the following.\n" + \
           "\n".join("A long background sentence about the theory behind the method, number %d." % i for i in range(90))
    parsed = audit.parse_sop(text)
    assert any("rather than a procedure" in n["text"] and n["level"] == "warning" for n in parsed["notices"]), parsed["notices"]

@test
def test_fullwidth_numbering_starts_steps():
    text = "Experiment 8: Iron\nProcedure\n1．Pipette 10.0 mL sample of the unknown Fe2+ solution into a flask.\n" \
           "2．Add 5.0 mL of 1 M H2SO4 into the flask.\n3．Fill a burette with the standard KMnO4 solution."
    assert len(audit.parse_sop(text)["steps"]) == 3


# ---- V3-02: headings and course words are not chemicals
@test
def test_v302_course_words_are_not_chemicals():
    for w in ["guidelines", "guideline", "procedure", "procedures", "apparatus", "instructor", "objectives", "chapter",
              "manual", "note", "notes", "introduction", "theory", "Guidelines"]:
        assert not audit._looks_like_substance(w), w
    assert audit.find_chemicals("Here are some guidelines to transferring solutions.", ["guidelines"]) == []


# ---- V3-03: the Word appendix is a compact table
def _bundle_records(names):
    bundle = sds.load_bundle()
    return {n: sds.tidy(dict(bundle[sds.normalise_name(n)], links=sds.links(n))) for n in names}

@test
def test_v303_word_appendix_is_short_and_local():
    text = """Experiment 6: Isopentyl acetate
Procedure
1. Add 5 mL of isopentyl alcohol and 7 mL of glacial acetic acid to the flask.
2. Add 1 mL of concentrated sulfuric acid and reflux with a condenser for 60 min.
3. Wash with 5% sodium bicarbonate solution.
4. Dry over anhydrous sodium sulfate."""
    names = ["isopentyl alcohol", "glacial acetic acid", "sulfuric acid", "sodium bicarbonate", "sodium sulfate"]
    r = audit.analyse(text, sds_lookup=lambda ns: _bundle_records(ns))
    assert sum(1 for x in r["sds"] if x["found"]) == 5
    data = audit.revised_to_docx(r["revised"], r["sds"])
    data = data.getvalue() if hasattr(data, "getvalue") else data
    full, _ = audit.read_upload_with_notes("x.docx", data)
    appendix = full.split("Reagent safety summaries", 1)[1]
    assert len(appendix) < 0.4 * len(full), (len(appendix), len(full))
    for bad in ("911", "ERG", "°F"):
        assert bad not in appendix, bad
    import docx, io
    d = docx.Document(io.BytesIO(data))
    assert d.tables, "appendix should be a table"
    assert any("hyperlink" in p._p.xml for p in d.paragraphs + [p for t in d.tables for c in t._cells for p in c.paragraphs])

@test
def test_v303_tidy_removes_us_only_text_and_uses_celsius():
    rec = {"found": True, "name": "X", "properties": {"boiling_point": "244 °F at 760 mmHg (NTP, 1992)",
                                                      "flash_point": "52 °C (closed cup)", "melting_point": "-4 to 5 °F"},
           "first_aid": ["Excerpt from ERG Guide 137 [Substances - Water-Reactive - Corrosive]: Call 911 or emergency medical service.",
                         "EYES: rinse with water for 15 minutes. Call 911 or emergency medical service."],
           "spill": ["Excerpt from ERG Guide 137: ELIMINATE all ignition sources."], "hazards": [], "storage": [], "disposal": [], "fire": []}
    t = sds.tidy(rec)
    assert t["properties"]["boiling_point"] == "118 °C", t["properties"]
    assert t["properties"]["flash_point"] == "52 °C (closed cup)"
    assert t["properties"]["melting_point"] == "-20 to -15 °C", t["properties"]
    assert sds._celsius("greater than 266 °F at 760 mmHg (USCG, 1999)") == "greater than 130 °C"
    assert sds._celsius("Sublimes at 572 °F (NTP, 1992)") == "Sublimes at 300 °C"
    assert sds._celsius("132 °C (270 °F) - closed cup") == "132 °C - closed cup"
    assert sds._celsius("315 °F (157 °C) (closed cup)") == "157 °C (closed cup)"
    assert t["first_aid"] == ["EYES: rinse with water for 15 minutes. Call emergency medical services."], t["first_aid"]
    assert t["spill"] == []


# ---- V3-04: oven drying is linked only to a solvent used just before
@test
def test_v304_oven_needs_a_solvent_in_nearby_steps():
    far = "Experiment 6: Alum\nProcedure\n" + "\n".join([
        "1. Cut 1 g of aluminium foil into small pieces.",
        "2. Add 25 mL of 1.5 M potassium hydroxide and heat until the foil dissolves.",
        "3. Wash the beaker with 10 mL of ethanol.",
        "4. Filter the solution.", "5. Cool the filtrate in ice.", "6. Add 10 mL of 9 M sulfuric acid.",
        "7. Stir and cool.", "8. Filter the crystals.",
        "9. Dry the crystal on filter paper in the oven at 60 °C."])
    assert "Solvent-wet material may go into an oven" not in [f["title"] for f in audit.analyse(far)["findings"]]
    near = far.replace("8. Filter the crystals.", "8. Wash the crystals with 10 mL of ethanol.")
    found = [f for f in audit.analyse(near)["findings"] if f["title"] == "Solvent-wet material may go into an oven"]
    assert found and found[0]["step"] == 9 and "H2" not in found[0]["detail"], found


# ---- V3-05: offline coverage of the course reagents
@test
def test_v305_formula_and_buffer_names_map_to_bundle_names():
    pairs = {"Na2EDTA": "edetate disodium", "EDTA": "edetate disodium", "Al(OH)3": "aluminium hydroxide", "CuI": "copper(i) iodide",
             "NaHSO3": "sodium bisulfite", "sodium bisulphite": "sodium bisulfite", "K2C2O4H2O": "potassium oxalate monohydrate",
             "ammonia-ammonium ion buffer": "ammonia", "aluminium foil": "aluminium"}
    for written, key in pairs.items():
        assert sds.normalise_name(written) == key, (written, sds.normalise_name(written))
    wanted = {l.strip().lower() for l in open(ROOT / "sds_reagents.txt", encoding="utf-8-sig") if l.strip() and not l.startswith("#")}
    for key in ["aluminium", "aluminium hydroxide", "copper(i) iodide", "sodium bisulfite", "potassium oxalate monohydrate"]:
        assert key in wanted, key
    assert sds.lookup("TISAB", cache_dir=Path(tempfile.gettempdir()) / "safesop_none", bundle={})["reason"] == "mixture"


# ---- V3-06: cards and appendix are titled with the handout's name
@test
def test_v306_label_uses_written_name():
    r = audit.analyse("Experiment 2: Drying\nProcedure\n1. Add 2 g of magnesium sulfate to the ether layer.\n2. Filter.",
                      sds_lookup=lambda ns: _bundle_records(ns))
    rec = r["sds"][0]
    assert rec["label"] == "magnesium sulfate (PubChem: Sulfuric acid magnesium salt (1:1))", rec["label"]


# ---- V3-07: words split by the PDF text layer
@test
def test_v307_split_words_rejoined_using_the_document_vocabulary():
    text = "Experiment 6: Ester\nProcedure\n1. Mos t of the layer is water; most of the ester floats.\n" \
           "2. D iscard the aqueous layer and discard the filter paper.\n3. Turn off the gas a nd water; turn off all the taps.\n" \
           "4. Pour a part of the solution into a beaker.\n5. Pour it in to the flask."
    steps = [s["text"] for s in audit.parse_sop(text)["steps"]]
    assert steps[0].startswith("Most of the layer"), steps[0]
    assert steps[1].startswith("Discard the aqueous"), steps[1]
    assert "gas and water" in steps[2], steps[2]
    assert "a part of" in steps[3] and "in to the" in steps[4]


# ---- V3-08: no chemicals still gets basic protection, and the notice says so
@test
def test_v308_basic_ppe_without_chemicals():
    text = "Experiment 2: Density\nProcedure\n1. Weigh a dry pycnometer.\n2. Fill the pycnometer with water and weigh it.\n" \
           "3. Fill the volumetric flask to the mark."
    r = audit.analyse(text)
    titles = [f["title"] for f in r["findings"]]
    assert "Eye protection is not specified" in titles and "Lab coat is not mentioned" in titles, titles
    assert any("basic protection" in n["text"] for n in r["notices"]), r["notices"]


# ---- V3-09: the old /api/extract limit matches the audit limit
@test
def test_v309_extract_limit():
    import safesop_web
    assert safesop_web.MAX_TEXT == audit.MAX_INPUT_CHARS


@test
def test_v301_real_rule_wording_is_recognised():
    rules = ["Students are not allowed to work alone without the supervision of lab instructor.",
             "Foods, drinks and smoking are strictly prohibited inside the laboratory.",
             "Wash your hands before and after the practical session.",
             "Students must wear lab coat during the whole practical session.",
             "Report all accidents to your demonstrator and record them in the log book.",
             "Get permission from the lab instructor before operating any equipment.",
             "Do not attempt to remove any parts of the equipment without permission.",
             "Turn off power supply to the instruments and gas supply before leaving the laboratory."]
    steps = [{"n": i, "text": t} for i, t in enumerate(rules, 1)]
    assert any("reads like safety rules" in n["text"] for n in audit._shape_notices(steps, [{"known": True}], []))

@test
def test_turning_off_the_gas_supply_is_not_gas_use():
    off = "Experiment 1: Rules\nProcedure\n1. Weigh the beaker.\n2. Turn off power supply to the instruments and gas supply before leaving the laboratory."
    assert "Compressed gas used without cylinder checks" not in [f["title"] for f in audit.analyse(off)["findings"]]
    on = "Experiment 8: AAS\nProcedure\n1. Turn on all of the necessary gases at the cylinders. Helium gas is the inert carrier gas, compressed air is used as the oxidant, and hydrogen gas for the fuel.\n2. Inject the sample."
    assert "Compressed gas used without cylinder checks" in [f["title"] for f in audit.analyse(on)["findings"]]


if __name__ == "__main__":
    failed = 0
    for fn in TESTS:
        try:
            fn(); print("PASS", fn.__name__)
        except Exception:
            failed += 1; print("FAIL", fn.__name__); traceback.print_exc(limit=2)
    print(f"{len(TESTS) - failed}/{len(TESTS)} passed")
    sys.exit(1 if failed else 0)
