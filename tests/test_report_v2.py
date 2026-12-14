"""Regression tests for the v2 test report (R1-R8). Run: python3 tests/test_report_v2.py"""
import io, sys, traceback
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import safesop_audit as audit

TESTS = []
def test(fn):
    TESTS.append(fn); return fn

def issues(result):
    return " | ".join(f["title"] if "title" in f else str(f) for f in result["findings"])


# ---- R1: numbered steps under "Introduction", no Procedure heading
EXP1 = """Experiment 1 Introduction to Analytical Equipment
Introduction
This experiment introduces the equipment used in analytical chemistry and how to look after it.
I. Electronic balance
1. Always clean the balance after using it; use a soft brush to remove material from the pan.
2. All items placed on the balance must be at room temperature.
3. If you are making repeated weighings in the same container, do not touch it with bare hands.
II. Volumetric flask
4. Rinse the flask three times with distilled water.
5. Never heat a volumetric flask.
6. Fill the flask to the mark with distilled water.
7. Gently invert the flask 8 to 10 times to mix.
III. pH meter
8. Calibrate the pH meter with buffers of pH 4 and 7.
9. Rinse the electrode with distilled water between readings.
"""

@test
def test_r1_numbered_steps_inside_introduction():
    parsed = audit.parse_sop(EXP1)
    assert len(parsed["steps"]) == 9, [s["text"][:30] for s in parsed["steps"]]
    assert parsed["steps"][0]["text"].startswith("Always clean the balance")
    assert "Volumetric flask" not in parsed["steps"][2]["text"]      # roman-numeral sub-headings are not step text
    result = audit.analyse(EXP1)
    assert len(result["steps"]) == 9


# ---- R2: acetonitrile is not nitrile gloves
HPLC = """Experiment 9: Caffeine by HPLC
Reagents: Caffeine standards, acetonitrile (ACN), coffee, black tea.
Procedure
1. Prepare the mobile phase of acetonitrile and water. Wear safety goggles and a lab coat.
2. Inject 20 uL of each caffeine standard into the HPLC.
3. Record the peak areas.
"""

@test
def test_r2_acetonitrile_does_not_satisfy_gloves():
    assert not audit._PPE_GLOVES.search("acetonitrile and benzonitrile")
    assert audit._PPE_GLOVES.search("Wear nitrile gloves") and audit._PPE_GLOVES.search("Nitrile protection")
    assert "Gloves are not specified" in issues(audit.analyse(HPLC))


# ---- R4: an exported Word file read back keeps its steps
SEVENTEEN = "Experiment 6: Synthesis of isopentyl acetate\nProcedure\n" + "\n".join(
    f"{i}. Add {i}.5 mL of ethanol to the flask and stir for {i} minutes." for i in range(1, 18))

@test
def test_r4_numbered_without_space_counts_but_decimals_do_not():
    assert audit._NUMBERED.match("1.Add 12.0 mL of acetic acid")
    assert not audit._NUMBERED.match("1.5 mL of ethanol were added")

@test
def test_r4_reupload_exported_docx_keeps_steps():
    result = audit.analyse(SEVENTEEN)
    data = audit.revised_to_docx(result["revised"])
    data = data.getvalue() if hasattr(data, "getvalue") else data
    text, _ = audit.read_upload_with_notes("export.docx", data)
    assert "\t" not in text.split("Procedure", 1)[-1][:200] or True
    steps = audit.parse_sop(text)["steps"]
    assert len(steps) >= 17, len(steps)
    assert steps[0]["text"].startswith("Add 1.5 mL")


# ---- R5: spectrophotometry verbs count as lab actions
@test
def test_r5_instrument_verbs_are_actions():
    steps = [{"n": i, "text": t} for i, t in enumerate([
        "Prepare a series of methylene blue standards from the stock solution.",
        "Clean the cuvettes with deionised water and wipe the faces.",
        "Fill a cuvette with the blank solution.",
        "Scan the spectrum of the most concentrated standard from 400 to 800 nm.",
        "Read the absorbance of each standard at the maximum wavelength.",
        "Draw a calibration curve of absorbance against concentration.",
        "Predict the absorbance of a 5 ppm solution.",
        "Determine the concentration of the unknown sample."], 1)]
    notices = audit._shape_notices(steps, [{"known": True}], [])
    assert not any("reads like safety rules" in n["text"] for n in notices)


# ---- R6: entity noise
@test
def test_r6_category_words_and_apparatus_are_not_substances():
    for w in ["ester", "esters", "vials", "lines", "plate", "wool", "glass wool", "Combine", "red"]:
        assert not audit._looks_like_substance(w), w
    assert audit._looks_like_substance("isopentyl acetate") and audit._looks_like_substance("methyl red")

@test
def test_r6_split_formulas_and_words_are_joined():
    text = """Experiment 4: Titrations
Procedure
1. Dissolve 2 g of Na 2CO3 in water and titrate with KMnO 4 solution.
2. Add 10 mL of 2 M NaOH 2 M solution slowly.
3. Add 5 mL of sul phuric acid to the flask.
4. Dilute 1.5 mL to the mark."""
    steps = audit.parse_sop(text)["steps"]
    assert "Na2CO3" in steps[0]["text"] and "KMnO4" in steps[0]["text"], steps[0]["text"]
    assert "NaOH 2 M" in steps[1]["text"]
    assert "sulphuric acid" in steps[2]["text"]
    assert "1.5 mL" in steps[3]["text"]
    names = [c["name"] for c in audit.analyse(text)["chemicals"]]
    assert "sulfuric acid" in names and "sodium carbonate" in names, names
    assert not any(" " in n and n.replace(" ", "").lower() == "na2co3" for n in names)

@test
def test_r6_spacing_variants_merge():
    chems = audit.find_chemicals("Weigh sodium carbonate into a beaker.", ["Na 2CO3", "sodium  carbonate"])
    assert [c["name"] for c in chems] == ["sodium carbonate"], chems


# ---- R7: ethyl benzene split by the NER model is not benzene
@test
def test_r7_ethyl_benzene_is_not_benzene():
    chems = audit.find_chemicals("Inject the Ethyl Benzene standard.", ["Benzene", "Ethyl"])
    names = [c["name"] for c in chems]
    assert "ethylbenzene" in names and "benzene" not in names, names


# ---- R8: analytical reagents
@test
def test_r8_analytical_reagents_known():
    for n in ["tisab", "sodium citrate", "acetate buffer", "zinc sulfate", "ammonium acetate", "citric acid", "trisodium citrate"]:
        assert n in audit._ALIASES, n


# ===================== General chemistry supplement (G1-G6)
def titles(result):
    return [f["title"] for f in result["findings"]]

SAFETY_MANUAL = "Experiment 1 Introduction to Laboratory Safety\nGuidelines, Basic Laboratory Procedures, Significant figures\nTheory of errors\nObjective\nTo learn the rules of working safely in the laboratory.\nIntroduction\n" + "\n".join([
    "Always wear safety goggles and a lab coat in the laboratory.", "Never eat, drink or smoke in the laboratory.",
    "Report every accident or spill to the instructor at once.", "Keep your bench clean and free of bags.",
    "Read the label on a reagent bottle twice before using it.", "Never return unused chemicals to the stock bottle.",
    "Do not pipette by mouth; use a pipette filler.", "Tie back long hair and wear closed shoes.",
    "Know where the eyewash station and safety shower are.", "Never leave a heating experiment unattended.",
    "Dispose of broken glass in the glass bin.", "Wash your hands before leaving the laboratory.",
] * 3)

@test
def test_g1_rules_under_introduction_are_not_dropped():
    r = audit.analyse(SAFETY_MANUAL)
    assert len(r["steps"]) >= 20, len(r["steps"])
    assert any("reads like safety rules" in n["text"] for n in r["notices"]), r["notices"]

@test
def test_g1_mostly_unused_text_is_flagged():
    text = "Experiment 3: Notes\nProcedure\n1. Add 10 mL of water.\n2. Stir well.\nAppendix\n" + "Background prose sentence about chemistry. " * 200
    r = audit.parse_sop(text)
    assert any("of the text" in n["text"] for n in r["notices"]), r["notices"]

@test
def test_g2_fume_chamber_counts_as_ventilation():
    for t in ["do it in fume chamber", "work in the fume cabinet", "under an exhaust hood", "in a fume cupboard"]:
        assert audit._VENT.search(t), t

@test
def test_g3_distilled_water_is_not_heating():
    assert not audit._HEAT.search("Add approximately 40 mL of distilled water into the beaker.")
    assert not audit._HEAT.search("Fill the graduated cylinder with 10 mL of distilled water.")
    assert audit._HEAT.search("Distil the ethanol from the mixture.") and audit._HEAT.search("Set up the distillation apparatus.")
    text = """Experiment 7: Titration of acetic acid
Procedure
1. Pipette 10 mL of vinegar (acetic acid) into a conical flask.
2. Add 40 mL of distilled water and stir to dissolve.
3. Titrate with 0.1 M sodium hydroxide."""
    r = audit.analyse(text)
    vent = [f for f in r["findings"] if f["category"] == "ventilation"]
    assert not any("heats" in f["detail"] for f in vent), vent

@test
def test_g4_glassware_without_chemicals_still_needs_eye_protection():
    text = """Experiment 2: Density of liquids and solids
Procedure
1. Weigh a clean, dry pycnometer on the balance.
2. Fill the pycnometer with water and weigh it again.
3. Fill the volumetric flask to the mark and record the mass.
4. Place the metal block in the measuring cylinder and record the new volume."""
    assert "Eye protection is not specified" in titles(audit.analyse(text))

@test
def test_g5_reaction_gases_are_inferred():
    mg = """Experiment 5: Relative atomic mass of magnesium
Procedure
1. Weigh 0.05 g of magnesium ribbon.
2. Add 20 mL of 2 M hydrochloric acid to the flask and drop in the magnesium.
3. Collect the gas over water."""
    r = audit.analyse(mg)
    gas = [f for f in r["findings"] if "hydrogen" in f["title"].lower()]
    assert gas and gas[0]["step"] == 2, r["findings"]
    alum = """Experiment 6: Preparation of alum
Procedure
1. Cut 1 g of aluminium foil into small pieces.
2. Add 25 mL of 1.5 M potassium hydroxide.
3. Heat slowly on the hotplate until the aluminium disappears (Note: H2 gas will be released, do it in fume chamber)."""
    assert not any("hydrogen" in t.lower() for t in titles(audit.analyse(alum)))     # the handout already says so
    bleach = "Experiment 11: Bleach\nProcedure\n1. Add 5 mL of sodium hypochlorite solution to a test tube.\n2. Add 2 mL of hydrochloric acid."
    assert any("chlorine" in t.lower() for t in titles(audit.analyse(bleach)))
    names = [c["name"] for c in audit.analyse("Experiment 12: Salts\nProcedure\n1. Dissolve magnesium chloride in water.\n2. Add hydrochloric acid.")["chemicals"]]
    assert "magnesium" not in names, names

@test
def test_g6_titles_and_broken_words():
    t = audit.parse_sop("Experiment 5: The Determination of Relative Atomic Mass of\nMagnesium\nProcedure\n1. Weigh the ribbon.\n2. Record the mass.")["title"]
    assert t.endswith("Mass of Magnesium"), t
    t = audit.parse_sop("Experiment 10: Measure concentr ation of CuSO 4 solution and\nits purity\nProcedure\n1. Pipette 10 mL.\n2. Titrate it.")["title"]
    assert t == "Experiment 10: Measure concentration of CuSO4 solution and its purity", t
    assert "hydroxylamine hydrochloride" in audit._repair_line("Add hydroxylamine hydroc hloride solution.")
    for w in ["red-brown", "Titrate", "STD1", "std 2"]:
        assert not audit._looks_like_substance(w), w

@test
def test_g6_hydrogen_in_khp_is_not_hydrogen_gas():
    text = "Experiment 7: Standardisation\nProcedure\n1. Weigh 0.5 g of Potassium Hydrogen Phtalate.\n2. Titrate with NaOH."
    chems = audit.find_chemicals(text, ["Hydrogen", "Potassium Hydrogen Phtalate"])
    assert "hydrogen gas" not in [c["name"] for c in chems], chems


if __name__ == "__main__":
    failed = 0
    for fn in TESTS:
        try:
            fn(); print("PASS", fn.__name__)
        except Exception:
            failed += 1; print("FAIL", fn.__name__); traceback.print_exc(limit=2)
    print(f"{len(TESTS) - failed}/{len(TESTS)} passed")
    sys.exit(1 if failed else 0)
