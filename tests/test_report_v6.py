"""Regression tests for v6, from the team's 40-SOP evaluation (test_report.docx). The SOP texts are in tests/fixtures/sops.
Each test names the report item it covers. Run: python tests/test_report_v6.py"""
import json, os, re, sys, threading, traceback
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import safesop_audit as audit
import safesop_sds as sds

audit.time.sleep = lambda s: None
FIX = ROOT / "tests" / "fixtures" / "sops"
_CACHE = {}


def run(sop):
    """Rules-only audit of one fixture with offline SDS data, as the app does without an AI key."""
    if sop not in _CACHE:
        r = audit.analyse((FIX / f"{sop}.txt").read_text(encoding="utf-8"))
        _CACHE[sop] = audit.apply_sds(r, {c["as_written"]: sds.lookup(c["as_written"], online=False) for c in r["chemicals"]})
    return _CACHE[sop]


def find(sop, title_part, step=None, severity=None):
    hits = [f for f in run(sop)["findings"] if title_part.lower() in f["title"].lower()
            and (step is None or f["step"] == step) and (severity is None or f["severity"] == severity)]
    assert hits, f"{sop}: no '{title_part}' (step {step}, {severity}) in " + json.dumps(
        [(f["severity"], f["step"], f["title"]) for f in run(sop)["findings"]])
    return hits[0]


def none_of(sop, title_part, step=None):
    hits = [f for f in run(sop)["findings"] if title_part.lower() in f["title"].lower() and (step is None or f["step"] == step)]
    assert not hits, f"{sop}: unexpected {[(f['severity'], f['step'], f['title']) for f in hits]}"


def chem_names(sop):
    return {c["name"] for c in run(sop)["chemicals"]}


def revised_text(result):
    return [it["text"] for s in result["revised"]["sections"] for it in s["items"] if it["kind"] != "added"]


TESTS = []
def test(fn):
    TESTS.append(fn); return fn


# ---------------------------------------------------------------- report 2: pyrophoric and water-reactive reagents
@test
def test_sop15_n_butyllithium():
    assert "n-butyllithium" in chem_names("SOP_15"), chem_names("SOP_15")
    find("SOP_15", "plastic syringe", step=3, severity="high")
    find("SOP_15", "inert atmosphere", severity="high")
    find("SOP_15", "Class D", severity="high")
    find("SOP_15", "Eye protection", severity="high")

@test
def test_sop34_tert_butyllithium():
    assert "tert-butyllithium" in chem_names("SOP_34"), chem_names("SOP_34")
    find("SOP_34", "plastic syringe", step=2, severity="high")
    find("SOP_34", "quenched with water", step=5, severity="high")
    find("SOP_34", "Class D", severity="high")

@test
def test_sop39_sodium_still():
    find("SOP_39", "paper towel", step=2, severity="high")
    find("SOP_39", "quenched with water", step=5, severity="high")
    find("SOP_39", "peroxide", severity="high")
    find("SOP_39", "Eye protection", severity="high")
    find("SOP_39", "Class D", severity="high")

@test
def test_sop17_sodium_hydride():
    assert "sodium hydride" in chem_names("SOP_17"), chem_names("SOP_17")
    find("SOP_17", "quenched with water", step=5, severity="high")
    find("SOP_17", "Class D", severity="high")
    find("SOP_17", "Eye protection", severity="high")

@test
def test_sop14_lah_fieser_quench_is_not_called_a_direct_water_quench():
    none_of("SOP_14", "quenched with water")
    find("SOP_14", "Class D")


# ---------------------------------------------------------------- report 1, 5: oxidising acid mixtures
@test
def test_sop16_piranha():
    find("SOP_16", "piranha", step=2, severity="high")                      # acid poured onto peroxide
    find("SOP_16", "organic solvent", severity="high")                     # acetone / IPA residue
    find("SOP_16", "closed container", step=5, severity="high")

@test
def test_sop16_piranha_safe_step_adds_peroxide_to_acid():
    step2 = next(it for s in run("SOP_16")["revised"]["sections"] for it in s["items"] if it.get("n") == 2)
    assert step2["kind"] == "revised", step2
    assert re.search(r"add\w*\b[^.]*\bH2O2\b[^.]*\bto the\b[^.]*(?:H2SO4|acid)", step2["text"], re.I), step2["text"]

@test
def test_sop38_aqua_regia():
    find("SOP_38", "closed container", step=5, severity="high")
    find("SOP_38", "organic solvent", severity="high")

@test
def test_sop18_nitration_needs_cooling():
    find("SOP_18", "cool", step=3, severity="high")


# ---------------------------------------------------------------- report 3, 4, 5: HF, cyanide, azide
@test
def test_sop19_hf_in_glass():
    find("SOP_19", "glass", step=1, severity="high")
    find("SOP_19", "calcium gluconate", severity="high")

@test
def test_sop37_cyanide_into_acid_waste():
    find("SOP_37", "acid waste", step=5, severity="high")

@test
def test_sop36_sodium_azide():
    assert "sodium azide" in chem_names("SOP_36"), chem_names("SOP_36")
    find("SOP_36", "metal spatula", step=1, severity="high")
    find("SOP_36", "dichloromethane", severity="high")
    find("SOP_36", "hydrazoic acid", step=3, severity="high")


# ---------------------------------------------------------------- other misses in the report table
@test
def test_sop20_palladium_on_carbon():
    assert "palladium on carbon" in chem_names("SOP_20"), chem_names("SOP_20")
    find("SOP_20", "dry", step=4, severity="high")
    find("SOP_20", "general bin", step=5, severity="high")

@test
def test_sop40_tollens_reagent_stored():
    find("SOP_40", "Tollens", step=4, severity="high")

@test
def test_sop33_bicarbonate_wash_needs_venting():
    find("SOP_33", "venting", step=3)

@test
def test_carbonate_warning_given_once_is_enough():
    text = ("Ester\nProcedure\n1. Transfer the mixture to a separatory funnel.\n"
            "2. Extract the organic layer with 10 mL of saturated aqueous Na2CO3. CAREFUL: CO2 pressure may build up in the funnel.\n"
            "3. Repeat the Na2CO3 extraction (step 2) in the separatory funnel.")
    assert not [f for f in audit.analyse(text)["findings"] if "venting" in f["title"]]


@test
def test_sop29_borohydride_in_one_portion():
    find("SOP_29", "one portion", step=2)

@test
def test_sop35_thionyl_chloride_washed_with_water():
    assert "thionyl chloride" in chem_names("SOP_35"), chem_names("SOP_35")
    find("SOP_35", "water", step=5, severity="high")

@test
def test_sop12_grignard_needs_dry_inert_conditions():
    find("SOP_12", "Grignard")

@test
def test_sop31_silica_dust_on_open_bench():
    find("SOP_31", "silica", step=1)

@test
def test_sop21_uv_lamp():
    find("SOP_21", "UV", step=5)


# ---------------------------------------------------------------- report 3 (false positives)
@test
def test_temperature_without_degree_sign():
    for text, want in [("Heat on a hot plate at 120 C for 2 hours", "120 C"), ("keep the vapour temperature below 90 C", "90 C"),
                       ("Cool the solution to -78 C in a dry ice bath", "-78 C"), ("heat in a water bath at 75-85 C", "75-85 C"),
                       ("heat at reflux (110 C)", "110 C")]:
        temps = [c["text"] for c in audit.find_conditions(text) if c["kind"] == "temperature"]
        assert any(want in t for t in temps), (text, temps)
    for text in ["Weigh 0.20 g of 10% Pd/C catalyst", "Titrate the vitamin C sample", "Use 2 C batteries"]:
        assert not [c for c in audit.find_conditions(text) if c["kind"] == "temperature"], text

@test
def test_sop19_and_sop28_temperature_is_stated():
    none_of("SOP_19", "Heating temperature is not stated")
    none_of("SOP_28", "Heating temperature is not stated")

@test
def test_compliant_sops_have_no_findings():
    for sop in ("SOP_05", "SOP_06", "SOP_26"):
        assert not run(sop)["findings"], (sop, [(f["severity"], f["title"]) for f in run(sop)["findings"]])

@test
def test_sop02_table_salt_is_not_over_warned():
    fs = run("SOP_02")["findings"]
    assert len(fs) <= 3 and not any(f["severity"] == "high" for f in fs), [(f["severity"], f["title"]) for f in fs]
    none_of("SOP_02", "Gloves")


@test
def test_titles_wrapped_onto_two_lines():
    assert run("SOP_34")["title"] == "Metal-Halogen Exchange Using Pyrophoric tert-Butyllithium (t-BuLi) at -78 C", run("SOP_34")["title"]
    assert run("SOP_05")["title"].endswith("Waste, and Emergency Controls"), run("SOP_05")["title"]
    assert run("SOP_15")["title"] == "Lithiation with n-Butyllithium (n-BuLi) in THF/Hexanes at -78 C", run("SOP_15")["title"]


# ---------------------------------------------------------------- report 4.1: chemical names
def ents(text, spans):
    return audit.clean_entities(text, [{"start": text.index(s), "end": text.index(s) + len(s), "label": "Material"} for s in spans])

@test
def test_bracketed_oxidation_states_are_not_cut():
    t = "Weigh 1.25 g of copper(II) sulfate pentahydrate and add chromium(VI) solution."
    got = [e["text"] for e in ents(t, ["II) sulfate pentahydrate", "chromium(VI"])]
    assert got == ["copper(II) sulfate pentahydrate", "chromium(VI)"], got

@test
def test_name_with_formula_in_brackets():
    t = "Cut 5.0 g of metallic sodium (Na) into cubes."
    marks = [e["text"] for e in ents(t, ["sodium (Na"])]
    chems = audit.find_chemicals(t, marks)
    assert [c["name"] for c in chems] == ["sodium metal"], (marks, [(c["name"], c["as_written"]) for c in chems])

@test
def test_noise_words_are_not_chemicals():
    for w in ["stones", "boiling stones", "stirred", "metal", "azide-containing", "acid-containing"]:
        assert not audit._looks_like_substance(w), w

@test
def test_real_names_are_kept():
    for w in ["benzaldehyde", "9-fluorenone", "2-naphthol", "4-nitrophenol", "anisole", "salicylaldehyde", "1-butanol",
              "4-bromoanisole", "1-bromonaphthalene"]:
        assert audit._looks_like_substance(w), w

@test
def test_full_names_and_abbreviations_are_one_chemical():
    for t, name in [("Add ethyl acetate, then more EtOAc.", "ethyl acetate"), ("Add thionyl chloride (SOCl2).", "thionyl chloride"),
                    ("Dissolve sodium cyanide (NaCN).", "sodium cyanide"), ("Use n-BuLi (n-butyllithium).", "n-butyllithium")]:
        chems = audit.find_chemicals(t, [m for m in ["EtOAc", "SOCl2", "NaCN", "n-BuLi"] if m in t])
        assert [c["name"] for c in chems] == [name], (t, [c["name"] for c in chems])


# ---------------------------------------------------------------- report 4.2: the safe SOP must not keep the dangerous action
CONTRADICTIONS = {
    "SOP_03": ["down the drain"], "SOP_09": ["down the sink"], "SOP_15": ["plastic syringe"], "SOP_16": ["tightly capped"],
    "SOP_19": ["borosilicate glass beaker", "down the sink"], "SOP_20": ["completely dry", "regular laboratory trash"],
    "SOP_21": ["down the sink"], "SOP_24": ["bunsen burner", "down the drain"], "SOP_28": ["in the sink"],
    "SOP_31": ["regular trash"], "SOP_32": ["down the sink"], "SOP_33": ["into the sink"], "SOP_34": ["plastic syringe", "in the sink"],
    "SOP_36": ["stainless steel spatula", "down the sink"], "SOP_37": ["acid waste carboy"], "SOP_38": ["tightly capped"],
    "SOP_39": ["paper towel", "pouring water directly"], "SOP_40": ["stoppered glass bottle"],
}

@test
def test_safe_sop_rewrites_the_dangerous_actions():
    bad = {}
    for sop, phrases in CONTRADICTIONS.items():
        kept = [p for p in phrases for t in revised_text(run(sop)) if p.lower() in t.lower()]
        if kept:
            bad[sop] = kept
    assert not bad, bad

@test
def test_rewritten_steps_keep_the_original_wording():
    step = next(it for s in run("SOP_15")["revised"]["sections"] for it in s["items"] if it.get("n") == 3)
    assert step["kind"] == "revised" and "plastic syringe" in step["was"] and "8.8 mL" in step["text"], step


# ---------------------------------------------------------------- report 1 and 4.2 with the AI review
REQ = []
REPLIES = []

class FakeLLM(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        REQ.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
        reply = REPLIES.pop(0) if REPLIES else "{}"
        if isinstance(reply, int):
            self.send_response(reply); self.end_headers(); return
        out = json.dumps({"choices": [{"message": {"content": reply}}]}).encode()
        self.send_response(200); self.send_header("content-type", "application/json"); self.end_headers(); self.wfile.write(out)

SERVER = HTTPServer(("127.0.0.1", 0), FakeLLM)
threading.Thread(target=SERVER.serve_forever, daemon=True).start()


class ai:
    def __init__(self, lang="en"):
        self.lang = lang
    def __enter__(self):
        self.saved = {k: os.environ.pop(k, None) for k in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "SAFESOP_LLM_URL", "SAFESOP_LLM_MODEL")}
        os.environ.update(SAFESOP_LLM_URL=f"http://127.0.0.1:{SERVER.server_port}/v1", SAFESOP_LLM_MODEL="fake")
        REQ.clear(); REPLIES.clear()
    def __exit__(self, *a):
        for k, v in self.saved.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v


def ai_reply(findings, items, **extra):
    return json.dumps({"findings": findings, "revised": {"title": "T (safety-reviewed)", "sections": [
        {"heading": "Procedure", "numbered": True, "items": items}]}, **extra}, ensure_ascii=False)


@test
def test_ai_wrong_piranha_order_is_corrected():
    base = run("SOP_16")
    items = [{"text": "Always add concentrated H2SO4 slowly to H2O2 (never H2O2 into H2SO4).", "kind": "revised", "n": 2,
              "was": "Pour 100 mL of 30% H2O2 ..."}]
    findings = [{"id": "A1", "category": "sequence", "severity": "high", "step": 2, "title": "Mixing order",
                 "detail": "d", "fix": "Add the H2SO4 slowly to the H2O2."}]
    with ai():
        REPLIES.append(ai_reply(findings, items))
        r, engine, _ = audit.enhance_with_claude(dict(base))
    assert engine != "rules"
    texts = revised_text(r) + [f["fix"] for f in r["findings"]]
    wrong = [t for t in texts if re.search(r"add\w*\b[^.]{0,40}\bH2SO4\b[^.]{0,30}\bto\b[^.]{0,10}\bH2O2", t, re.I)]
    assert not wrong, wrong

@test
def test_ai_kept_dangerous_original_step_is_rewritten():
    base = run("SOP_15")
    items = [{"text": s["text"], "kind": "original", "n": s["n"]} for s in base["steps"]]
    with ai():
        REPLIES.append(ai_reply([], items))
        r, _, _ = audit.enhance_with_claude(dict(base))
    assert not [t for t in revised_text(r) if "plastic syringe" in t.lower()], revised_text(r)

@test
def test_ai_kept_dangerous_original_step_is_rewritten_in_chinese():
    base = run("SOP_15")
    items = [{"text": "用塑料注射器抽取 8.8 mL 2.5 M 正丁基锂（n-BuLi）己烷溶液，逐滴加入冷却的溶液中。", "kind": "original", "n": 3}]
    with ai("zh"):
        REPLIES.append(ai_reply([], items, title="锂化", steps_zh={}, notices_zh=[]))
        REPLIES.append(json.dumps({"findings": []}))
        r, _, _ = audit.enhance_with_claude(dict(base), lang="zh")
    step3 = [it for s in r["revised"]["sections"] for it in s["items"] if it.get("n") == 3]
    assert step3 and "塑料注射器" not in step3[0]["text"] and step3[0]["kind"] == "revised", step3

@test
def test_ai_is_told_not_to_report_what_the_sop_already_states():
    with ai():
        REPLIES.append(ai_reply([], []))
        audit.enhance_with_claude(dict(run("SOP_06")))
    assert "already states" in REQ[0]["messages"][-1]["content"]


# ---------------------------------------------------------------- report 5.2: Gemini HTTP 503
@test
def test_two_retries_on_503():
    with ai():
        REPLIES.extend([503, 503, ai_reply([], [{"text": "Titrate.", "kind": "original", "n": 1}])])
        r, engine, note = audit.enhance_with_claude(dict(run("SOP_05")))
    assert engine != "rules" and len(REQ) == 3, (engine, note, len(REQ))

@test
def test_503_note_says_the_service_is_busy():
    with ai():
        REPLIES.extend([503, 503, 503])
        r, engine, note = audit.enhance_with_claude(dict(run("SOP_05")))
    assert engine == "rules" and "busy" in note, note


if __name__ == "__main__":
    failed = 0
    for t in TESTS:
        try:
            t(); print("PASS", t.__name__)
        except Exception:
            failed += 1; print("FAIL", t.__name__); traceback.print_exc(limit=1)
    print(f"{len(TESTS) - failed}/{len(TESTS)} passed")
    sys.exit(1 if failed else 0)
