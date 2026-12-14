"""Regression tests for the v4 test report (V4-01 ... V4-12). Run: python tests/test_report_v4.py"""
import sys, traceback
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import safesop_audit as audit

TESTS = []
def test(fn):
    TESTS.append(fn); return fn

def titles(text):
    return [f["title"] for f in audit.analyse(text)["findings"]]

def finding(text, title_part):
    return [f for f in audit.analyse(text)["findings"] if title_part.lower() in f["title"].lower()]


# ---- V4-01: water poured into concentrated acid (verb "pour", acid named "the acid")
ACID = """Dilution of Sulfuric Acid
Procedure
1. Measure 50 mL of concentrated sulfuric acid into a beaker.
2. Pour 200 mL of distilled water quickly into the acid and stir.
3. Collect the solution in the acid waste container."""

@test
def test_v401_pouring_water_into_concentrated_acid_is_flagged():
    found = finding(ACID, "Water is added to concentrated acid")
    assert found and found[0]["step"] == 2, titles(ACID)

@test
def test_v401_water_into_dilute_acid_is_not_flagged():
    text = "Buffer\nProcedure\n1. Measure 20 mL of 0.1 M acetic acid into a beaker.\n2. Add 50 mL of water to the acid and stir."
    assert not finding(text, "concentrated acid"), titles(text)


# ---- V4-02: "do not vent" is not venting, and the funnel can be named in the step before
@test
def test_v402_do_not_vent_is_flagged():
    text = """Extraction
Procedure
1. Add 30 mL of diethyl ether to the separatory funnel containing the aqueous layer.
2. Shake vigorously and do not vent the funnel.
3. Drain the lower layer into a beaker."""
    found = finding(text, "shaken without venting")
    assert found and found[0]["step"] == 2, titles(text)


# ---- V4-03: water-reactive metal put into water
@test
def test_v403_sodium_into_water_is_flagged():
    text = "Reactive metal demo\nProcedure\n1. Cut a large piece of sodium metal with a knife.\n2. Drop it into a beaker of water.\n3. Observe the reaction."
    found = finding(text, "water-reactive")
    assert found and found[0]["severity"] == "high" and found[0]["step"] == 2, titles(text)
    assert any("hydrogen" in f["detail"].lower() for f in found)


# ---- V4-04: wrong disposal routes are named as wrong, not as "no instructions"
@test
def test_v404_hazardous_liquid_down_the_sink():
    text = ACID.replace("3. Collect the solution in the acid waste container.", "3. Pour the diluted solution down the sink.")
    found = finding(text, "down the sink")
    assert found and found[0]["severity"] == "high" and found[0]["step"] == 3, titles(text)
    assert not finding(text, "No waste disposal instructions"), titles(text)

@test
def test_v404_neutralised_solution_down_the_sink_is_fine():
    text = """Titration
Procedure
1. Titrate 25 mL of 0.1 M sodium hydroxide with 0.1 M hydrochloric acid.
2. Neutralised solutions may be poured down the sink with plenty of water."""
    assert not finding(text, "down the sink"), titles(text)

@test
def test_v404_contaminated_paper_in_the_normal_bin():
    text = """Recrystallisation
Procedure
1. Dissolve 2 g of crude product in hot toluene on a hot plate.
2. Filter and leave to cool.
3. Throw the filter paper in the normal bin."""
    found = finding(text, "general bin")
    assert found and found[0]["step"] == 3, titles(text)


# ---- V4-05: mercury thermometer
@test
def test_v405_mercury_thermometer_is_flagged():
    text = "Melting point\nProcedure\n1. Heat the water bath to 80 °C.\n2. Measure the temperature with a mercury thermometer."
    found = finding(text, "mercury thermometer")
    assert found and found[0]["step"] == 2, titles(text)


# ---- V4-06: first-aid wording counts as emergency information
SAFE_TITRATION = """Titration of NaOH with HCl
Wear safety goggles, lab coat and nitrile gloves throughout.
1. Rinse the burette with 0.1 M HCl and fill it.
2. Pipette 25.0 mL of 0.1 M NaOH into a conical flask using a pipette filler.
3. Add 2 drops of phenolphthalein indicator.
4. Titrate until the pink colour just disappears.
5. Neutralised solutions may be poured down the sink with plenty of water; dispose of broken glass in the glass bin.
In case of skin contact, rinse with water for 15 minutes and inform the instructor."""

@test
def test_v406_skin_contact_instruction_is_emergency_info():
    assert not finding(SAFE_TITRATION, "No emergency information"), titles(SAFE_TITRATION)


# ---- V4-07: dilute acid and indicator drops do not need a high-severity fume hood warning
@test
def test_v407_dilute_titration_ventilation_is_not_high():
    found = finding(SAFE_TITRATION, "fume hood")
    assert all(f["severity"] == "low" for f in found), [(f["severity"], f["detail"]) for f in found]
    assert not any("phenolphthalein" in f["detail"] for f in found), [f["detail"] for f in found]

@test
def test_v407_concentrated_hcl_still_needs_a_hood():
    text = "Prep\nProcedure\n1. Measure 10 mL of concentrated hydrochloric acid into a beaker.\n2. Add it to 90 mL of water."
    found = finding(text, "fume hood")
    assert found and found[0]["severity"] == "high", titles(text)


# ---- V4-08: "Set up the reflux apparatus" is not heating, and only chemicals already in the flask are "heated"
BENZOIC = """Experiment 7: Synthesis of Benzoic Acid
Procedure
1. Dissolve 1.00 g of Na2CO3 in 10 mL of distilled water in 250 mL round bottomed flask.
2. Add 1.3 mL benzyl alcohol and 55 mL 0.32M KMnO4 and 3 piece of boiling chips into the round bottomed flask.
3. Set up the reflux apparatus as shown in figure 6.1.
4. Let the tap water run in the condenser
5. Reflux the mixture slowly for 1 hour with the heating mantle set to 100V.
6. Remove the heat source.
7. Pour the hot solution through the fluted filter paper in a funnel.
8. Let the solution cool down for a few minutes.
9. If the filtrate is in pink/purple or brown, add 8 mL of 10% sodium bisulfite to eliminate all permanganate.
10. Add 8 mL concentrated hydrochloric acid dropwise to the filtrate while stirring with glass rod slowly.
11. Filter the solid benzoic acid through Buchner funnel."""

@test
def test_v408_reflux_setup_is_not_heating_and_hcl_is_not_heated():
    for f in finding(BENZOIC, "No fume hood"):
        assert "step 3 heats" not in f["detail"], f["detail"]
        assert not ("heats" in f["detail"] and "hydrochloric" in f["detail"].split("heats")[1]), f["detail"]


# ---- V4-09: permanganate with hydrochloric acid can give chlorine
@test
def test_v409_permanganate_and_hcl_give_chlorine():
    found = finding(BENZOIC, "chlorine")
    assert found and found[0]["step"] == 10, titles(BENZOIC)


# ---- V4-10: sodium bisulfite is a known reagent
@test
def test_v410_sodium_bisulfite_is_recognised():
    names = [c["name"] for c in audit.analyse(BENZOIC)["chemicals"]]
    assert "sodium bisulfite" in names, names


# ---- V4-11: figure captions on their own line are not glued into a step
@test
def test_v411_figure_caption_is_dropped():
    text = ("Experiment 7\nProcedure\n5. Reflux the mixture slowly for 1 hour. (Timed from the \n"
            "Figure 7.1. Oxidation of benzyl alcohol \nmoment the solution starts boiling!) \n6. Remove the heat source.")
    steps = audit.parse_sop(text)["steps"]
    assert not any("Figure 7.1" in s["text"] for s in steps), [s["text"] for s in steps]
    assert any("moment the solution starts boiling" in s["text"] for s in steps)

@test
def test_v411_figure_reference_inside_a_step_is_kept():
    text = "Experiment 7\nProcedure\n1. Set up the apparatus as shown in\nFigure 6.1 and check the joints.\n2. Heat gently."
    steps = audit.parse_sop(text)["steps"]
    assert "Figure 6.1 and check the joints" in steps[0]["text"], steps[0]["text"]


if __name__ == "__main__":
    failed = 0
    for t in TESTS:
        try:
            t(); print("PASS", t.__name__)
        except Exception:
            failed += 1; print("FAIL", t.__name__); traceback.print_exc(limit=1)
    print(f"{len(TESTS) - failed}/{len(TESTS)} passed")
    sys.exit(1 if failed else 0)
