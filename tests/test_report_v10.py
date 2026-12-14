"""v10 regression tests: the v7 developer fix list (FIX-01 ... FIX-08), on SOPs rebuilt from its descriptions.

Run: python tests/test_report_v10.py     (offline; the AI service is replaced by a fake)
"""
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
for k in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "SAFESOP_LLM_URL", "SAFESOP_LLM_MODEL", "SAFESOP_LLM_KEY"):
    os.environ.pop(k, None)
import safesop_audit as audit  # noqa: E402

results = []


def check(name, ok, info=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f"  ({info})" if info and not ok else ""))


def audit_text(text):
    return audit.analyse(text, lambda t: [])


def titles(r):
    return [f["title"] for f in r["findings"]]


def all_text(r):
    return " ".join(f[k] for f in r["findings"] for k in ("title", "detail", "fix")) + " " + \
        " ".join(it["text"] for s in r["revised"]["sections"] for it in s["items"])


def step_text(r, n):
    sec = next(s for s in r["revised"]["sections"] if s.get("numbered"))
    return next(it["text"] for it in sec["items"] if it.get("n") == n)


USE_CO2 = re.compile(r"use (?:a |an )?CO(?:2|₂)(?: fire)? extinguisher", re.I)

ORG = {
    "org_22_NaH": "Procedure\n1. Weigh 0.5 g of sodium hydride (60% in oil) into a dry flask under nitrogen.\n"
                  "2. Add 20 mL of dry THF and cool to 0 °C.\n3. Add the alcohol dropwise.",
    "org_24_nBuLi": "Procedure\n1. Under argon, add 10 mL of dry THF to an oven-dried flask.\n"
                    "2. Add 5 mL of n-BuLi (2.5 M in hexanes) with a glass syringe at -78 °C.\n3. Stir for 1 h.",
    "org_25_LDA": "Procedure\n1. Under nitrogen, cool 20 mL of dry THF to -78 °C.\n2. Add 2.0 M LDA solution (5 mL) dropwise.\n3. Add the ketone.",
    "org_36_Na": "Procedure\n1. Cut 0.5 g of sodium metal under mineral oil.\n2. Add it to 50 mL of dry diethyl ether under nitrogen.\n"
                 "3. Distil the ether.",
}


# ---------------------------------------------------------------- FIX-01 no CO2 advice with metal / hydride fires
def test_fix01_no_co2():
    for name, text in ORG.items():
        r = audit_text(text)
        check(f"FIX-01 {name}: Class D finding present", "No Class D extinguisher or dry sand for a reactive-metal fire" in titles(r), titles(r))
        check(f"FIX-01 {name}: no 'use a CO2 extinguisher' anywhere", not USE_CO2.search(all_text(r)))
    r = audit_text("Procedure\n1. Add 20 mL of ethanol to a beaker.\n2. Heat it on a hot plate to 60 °C.")
    check("FIX-01 a plain solvent SOP still gets the CO2 advice", USE_CO2.search(all_text(r)))
    check("FIX-01 CO2 advice from an AI is rewritten", "Class D" in audit._no_co2("Switch off the heat and use a CO₂ extinguisher."))


# ---------------------------------------------------------------- FIX-02 high-hazard organic rules
def test_fix02_rules():
    r = audit_text("Procedure\n1. Take the old bottle of diethyl ether that was opened 2 years ago.\n"
                   "2. Scrape the dry residue around the cap with a metal spatula.\n3. Distill the ether nearly to dryness on a heating mantle.")
    check("FIX-02.1 old ether + metal spatula is high", "Peroxide-containing solid is scraped or handled with a metal spatula" in titles(r), titles(r))
    sev = {f["title"]: f["severity"] for f in r["findings"]}
    check("FIX-02.1 peroxide case: eye protection is high", sev.get("Eye protection is not specified") == "high", sev)
    check("FIX-02.1 peroxide case: emergency is high", sev.get("No emergency information") == "high", sev)
    check("FIX-05 revision drops 'metal spatula'", "metal spatula" not in step_text(r, 2), step_text(r, 2))
    check("FIX-05 revision drops 'nearly to dryness'", "nearly to dryness" not in step_text(r, 3), step_text(r, 3))
    r = audit_text("Procedure\n1. Weigh 2.0 g of mCPBA with a metal spatula into a flask.\n2. Add 20 mL of dichloromethane.")
    check("FIX-02.1 mCPBA + metal spatula is high", "Peroxide-containing solid is scraped or handled with a metal spatula" in titles(r), titles(r))
    r = audit_text("Procedure\n1. Add oxalyl chloride (1.1 mL) to 20 mL of dichloromethane at room temperature.\n"
                   "2. Add DMSO (1.8 mL) in one portion.\n3. Add the alcohol and then triethylamine.")
    check("FIX-02.2 Swern: carbon monoxide ventilation finding", "Swern oxidation gives off carbon monoxide" in titles(r), titles(r))
    check("FIX-02.2 Swern: -78 °C / dropwise finding", "Swern oxidation is not kept cold or added slowly" in titles(r))
    r = audit_text("Procedure\n1. Dissolve 2 mL of aniline in 10 mL of concentrated hydrochloric acid.\n"
                   "2. Add a solution of sodium nitrite (1.5 g in 5 mL water) at room temperature.\n3. Add the coupling partner.")
    check("FIX-02.3 diazotisation at room temperature is high", "Diazotisation is not kept at 0–5 °C" in titles(r), titles(r))
    r2 = audit_text("Procedure\n1. Dissolve 2 mL of aniline in 10 mL of concentrated hydrochloric acid and cool in an ice bath to 0-5 °C.\n"
                    "2. Add sodium nitrite solution dropwise, keeping the temperature below 5 °C.")
    check("FIX-02.3 a cold diazotisation is not flagged", "Diazotisation is not kept at 0–5 °C" not in titles(r2), titles(r2))
    r = audit_text("Procedure\n1. Reflux the acid with 5 mL of thionyl chloride for 1 h in the fume hood.\n"
                   "2. Store the remaining thionyl chloride residue in a tightly capped bottle.")
    check("FIX-02.4 SOCl2 residue in a tightly capped bottle is high", "Acid chloride residue is stored in a tightly closed container" in titles(r), titles(r))
    r = audit_text("Procedure\n1. Add MeI (1.0 mL) to the phenoxide in acetone in the fume hood.\n2. Collect the filtrate in the non-halogenated waste container.")
    mei = next((c for c in r["chemicals"] if c["name"] == "iodomethane"), None)
    check("FIX-02.5 MeI is iodomethane: toxic, carcinogen, halogenated", mei and {"toxic", "carcinogen", "halogenated"} <= set(mei["hazards"]))
    check("FIX-02.5 MeI waste must be halogenated", "Halogenated waste is not kept separate" in titles(r), titles(r))


# ---------------------------------------------------------------- FIX-07 abbreviations, brackets, noise, duplicates
def test_fix07_names():
    r = audit_text("Procedure\n1. Add Et3N (2 mL), DMAP (10 mg) and PCC (3.2 g) to xylene.\n2. Cool and add LDA in THF.")
    names = {c["name"] for c in r["chemicals"]}
    for n in ("triethylamine", "4-dimethylaminopyridine", "pyridinium chlorochromate", "xylene", "lithium diisopropylamide"):
        check(f"FIX-07 recognises {n}", n in names, names)
    r = audit_text("Procedure\n1. Golda added the pcc samples to the tray.\n2. Rinse with water.")
    check("FIX-07 lower-case 'pcc' and 'Golda' are not reagents", not {"pyridinium chlorochromate", "lithium diisopropylamide"} & {c["name"] for c in r["chemicals"]})
    text = "Add Pd(OAc)2 (5 mol%) to the flask."
    ents = audit.clean_entities(text, [{"text": "OAc", "label": "Material", "start": 7, "end": 10}])
    check("FIX-07 a mark on 'OAc' becomes 'Pd(OAc)2'", ents and ents[0]["text"] == "Pd(OAc)2", ents)
    r = audit.analyse("Procedure\n1. Add Pd(OAc)2 (5 mol%) and the aryl bromide to toluene.\n2. Heat to 80 °C.",
                      lambda t: [(t.find("OAc"), t.find("OAc") + 3, "Material")] if "OAc" in t else [])
    check("FIX-07 Pd(OAc)2 is palladium(II) acetate, not 'OAc'",
          any(c["name"] == "palladium(ii) acetate" for c in r["chemicals"]) and not any(c["as_written"] == "OAc" for c in r["chemicals"]),
          [c["as_written"] for c in r["chemicals"]])
    for w in ("Boil", "Collect", "concentrate", "residual", "filtrates", "alkaline", "ammoniacal", "chemical/CO2"):
        check(f"FIX-07 '{w}' is not a substance", not audit._looks_like_substance(w))
    check("FIX-07 Pd/C is still a substance", audit._looks_like_substance("Pd/C"))
    found = audit.find_chemicals("Add AlCl3 (1.3 g).", ["aluminum(III) chloride"])
    check("FIX-07 AlCl3 and aluminum(III) chloride are one chemical", len(found) == 1, [c["as_written"] for c in found])
    import safesop_sds as sds
    check("FIX-07 Celite is a mixture with a CAS link", sds.lookup("Celite", online=False)["reason"] == "mixture")


# ---------------------------------------------------------------- FIX-08 hydrogen evolution is not a gas cylinder
def test_fix08_gas():
    r = audit_text("Procedure\n1. Add 0.5 g of sodium borohydride portionwise at 0 °C in the fume hood; exothermic hydrogen gas evolution occurs.\n"
                   "2. Stir for 30 min.")
    check("FIX-08 hydrogen evolution does not ask for cylinder checks", "Compressed gas used without cylinder checks" not in titles(r), titles(r))
    r = audit_text("Procedure\n1. Connect the hydrogen gas cylinder to the flask through a needle valve.\n2. Stir under hydrogen for 2 h.")
    check("FIX-08 a real hydrogen cylinder still does", "Compressed gas used without cylinder checks" in titles(r), titles(r))
    r = audit_text("Procedure\n1. Heat 20 mL of water on a hot plate set to 80 C.\n2. Add 1 g of sodium chloride.")
    check("FIX-08 'hot plate set to 80 C' is not 'temperature not stated'", "Heating temperature is not stated" not in titles(r), titles(r))


# ---------------------------------------------------------------- FIX-03 / 04 / 05 with a fake AI answer
class FakeAI:
    """Answers like the v7 Gemini outputs in the report: Procedure only, PPE appended as last steps, a note to the developers."""

    def __init__(self):
        self.calls = []

    def __call__(self, cfg, prompt, timeout):
        self.calls.append(prompt)
        if prompt.startswith("Translate each laboratory SOP sentence"):
            items = json.loads(prompt[prompt.index("INPUT:") + 6:])
            return json.dumps({"items": ["（中）" + x for x in items]}, ensure_ascii=False)
        payload = json.loads(prompt[prompt.index("INPUT:") + 6:])
        steps = payload["steps"]
        fs = [dict(f) for f in payload["rule_findings"] if f["severity"] == "high"]
        low = [f for f in payload["rule_findings"] if f["severity"] != "high"]
        if low:
            fs.append({**low[0], "fix": "Remove this finding since no compressed gas cylinder is used."})
        items = [{"text": s["text"], "kind": "original", "n": s["n"], "refs": []} for s in steps]
        items[0] = {"text": "Weigh 3.23 g of PCC on the open bench and suspend it in 25 mL of DCM inside a working fume hood.",
                    "kind": "revised", "n": 1, "refs": [], "was": steps[0]["text"]}
        items[1] = {"text": "Pour 4 mL of concentrated H2SO4 slowly into the flask without adding boiling chips and heat (state exact temperature).",
                    "kind": "revised", "n": 2, "refs": [], "was": steps[1]["text"]}
        n = len(steps)
        items += [{"text": "Wear chemical splash goggles, nitrile gloves and a lab coat.", "kind": "added", "n": n + 1, "refs": []},
                  {"text": "Before starting, review all chemical SDS.", "kind": "added", "n": n + 2, "refs": []}]
        return json.dumps({"findings": fs, "revised": {"title": "T (suggested revision)", "sections": [
            {"heading": "Procedure", "numbered": True, "items": items}]}})


def with_fake(fake, fn):
    old_call, old_cfg = audit._call_llm, audit._llm_config
    audit._call_llm = fake
    audit._llm_config = lambda: {"kind": "openai", "key": "x" * 12, "label": "Gemini review", "url": "https://x/", "model": "fake"}
    try:
        return fn()
    finally:
        audit._call_llm, audit._llm_config = old_call, old_cfg


SOP = ("Procedure\n1. Weigh 3.23 g of pyridinium chlorochromate on the open bench and suspend it in 25 mL of dichloromethane.\n"
       "2. Pour 4 mL of concentrated sulfuric acid slowly into the flask without adding boiling chips and heat it.\n"
       "3. Pour the mixture into the sink.")


def test_fix03_04_05_ai():
    base = audit_text(SOP)
    out, engine, note = with_fake(FakeAI(), lambda: audit.enhance_with_claude(base, retries=0))
    heads = [s["heading"] for s in out["revised"]["sections"]]
    kinds = [audit._section_kind(s) for s in out["revised"]["sections"]]
    check("FIX-03 revision has Hazards, Before you start, Procedure, Waste, Emergency in order",
          kinds == ["hazards", "before", "procedure", "waste", "emergency"], heads)
    proc = next(s for s in out["revised"]["sections"] if s.get("numbered"))
    check("FIX-03 PPE / SDS items are no longer the last procedure steps",
          not any(re.search(r"goggles|review all chemical SDS", it["text"]) for it in proc["items"]), [it["text"] for it in proc["items"]])
    before = next(s for s in out["revised"]["sections"] if audit._section_kind(s) == "before")
    check("FIX-03 they moved to Before you start", any("goggles" in it["text"] for it in before["items"]))
    check("FIX-04 'Remove this finding ...' is not shown", "Remove this finding" not in json.dumps(out["findings"]))
    p1, p2 = step_text(out, 1), step_text(out, 2)
    check("FIX-05 'on the open bench' removed when the step says fume hood", "open bench" not in p1 and "fume hood" in p1, p1)
    check("FIX-05 'without adding boiling chips' replaced", "without adding boiling chips" not in p2 and "boiling chips" in p2, p2)
    check("FIX-04 'state exact temperature' becomes a placeholder", "state exact" not in p2 and "[to be specified by the instructor" in p2, p2)
    out_zh, _, _ = with_fake(FakeAI(), lambda: audit.enhance_with_claude(base, retries=0, lang="zh"))
    zh_heads = [s["heading"] for s in out_zh["revised"]["sections"]]
    check("FIX-03 Chinese report: missing sections added with Chinese headings", {"危害", "开始前", "废弃物处理", "应急处理"} <= set(zh_heads), zh_heads)
    em = next(s for s in out_zh["revised"]["sections"] if s["heading"] == "应急处理")
    check("FIX-03 Chinese report: added section text is translated", all(it["text"].startswith("（中）") for it in em["items"]))
    prompt = audit._PROMPT
    check("FIX-03/04/05 prompt states the sections, drop_rule_ids and unsafe-word rule",
          "Before you start" in prompt and "drop_rule_ids" in prompt and "on the open bench" in prompt)


def test_fix04_rule_wording():
    src = (ROOT / "safesop_audit.py").read_text(encoding="utf-8")
    check("FIX-04 no rule text starts with 'Tell students'", not re.search(r'"Tell students', src))
    r = audit_text("Procedure\n1. Add 20 mL of ethanol to a flask.\n2. Heat the mixture.\n3. Cool it.")
    added = [it["text"] for s in r["revised"]["sections"] for it in s["items"] if it["kind"] == "added"]
    check("FIX-04 author-directed fixes appear as gaps to fill, not student steps",
          any(t.startswith("[To complete before use: give the target temperature") for t in added), added)


# ---------------------------------------------------------------- FIX-06 back button
def test_fix06_back_button():
    d = (ROOT / "desktop.py").read_text(encoding="utf-8")
    h = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    check("FIX-06 desktop replaces the loading page instead of adding to history", "location.replace" in d)
    check("FIX-06 page blocks mouse back/forward buttons", "e.button === 3 || e.button === 4" in h and "popstate" in h)


# ================================================================ 50 public SOPs blind test (v6 report), rebuilt cases
W = ROOT / "tests" / "fixtures" / "web"


def web(name):
    return audit_text((W / name).read_text(encoding="utf-8"))


def test_web_parsing():
    p = audit.parse_sop((W / "W01_procedure_with_materials_safety_parts.txt").read_text(encoding="utf-8"))
    check("WEB P0-1 Procedure > Materials > Safety > Part A/B/C gives all 10 steps", len(p["steps"]) == 10, [s["text"][:30] for s in p["steps"]])
    check("WEB P0-1 the Source URL and Difficulty lines are not steps or the title",
          p["title"] == "Density of Liquids and Solids" and not any("http" in s["text"] or "Difficulty" in s["text"] for s in p["steps"]), p["title"])
    check("WEB P0-1 pre-lab questions are not steps", not any("What is density" in s["text"] for s in p["steps"]))
    check("WEB P0-1 the Safety sub-section still counts (goggles named)", "Eye protection is not specified" not in titles(web("W01_procedure_with_materials_safety_parts.txt")))
    r = web("W40_experimentals_heading_prose.txt")
    check("WEB P0-2 'Experimentals' is a procedure heading", audit.parse_sop((W / "W40_experimentals_heading_prose.txt").read_text())["found_procedure_heading"])
    check("WEB P0-2 the manganese SOP gives its 6 steps", len(r["steps"]) == 6, [s["text"][:30] for s in r["steps"]])
    names = {c["name"] for c in r["chemicals"]}
    check("WEB P0-2 nitric acid and potassium periodate are found (was 0 chemicals)", {"nitric acid", "potassium periodate"} <= names, names)
    check("WEB P0-2 the manganese SOP gets findings (was 0)", len(r["findings"]) >= 3, titles(r))
    r = web("W47_prose_with_short_list.txt")
    check("WEB P0-2 prose procedure after a short reagent list gives 5 steps", len(r["steps"]) == 5, [s["text"][:30] for s in r["steps"]])


def test_web_hazards():
    r = audit_text((W / "W39_brass_nitric.txt").read_text().replace("In the fume hood, ", ""))
    check("WEB P0-3 brass + nitric acid gives off NO2", "The reaction gives off nitrogen dioxide" in titles(r), titles(r))
    check("WEB P0-3 brass + nitric acid is not reported as hydrogen", "The reaction gives off hydrogen" not in titles(r))
    r = audit_text("Procedure\n1. Weigh 0.2 g of 2,4-dinitrophenylhydrazine into a test tube.\n2. Add 5 mL of methanol and 0.5 mL of concentrated sulfuric acid.")
    check("WEB P0-3 dry 2,4-DNPH is flagged", "Shock-sensitive solid may be handled dry" in titles(r), titles(r))
    r = audit_text("Procedure\n1. Add 1 mL of Brady's reagent solution to 2 drops of the ketone in the fume hood.")
    check("WEB P0-3 Brady's reagent solution is not flagged as dry", "Shock-sensitive solid may be handled dry" not in titles(r), titles(r))
    r = audit_text("Procedure\n1. Weigh 5.0 g of acrylamide powder.\n2. Dissolve it in 50 mL of water containing 0.02% sodium azide.")
    check("WEB P0-3 acrylamide neurotoxin finding", "Acrylamide is a neurotoxin and suspected carcinogen" in titles(r), titles(r))
    check("WEB P0-3 sodium azide waste finding", "Sodium azide needs its own waste container" in titles(r))
    r = audit_text("Procedure\n1. Dissolve the iron sample in hydrochloric acid.\n2. Titrate with 0.0167 M potassium dichromate.\n3. Pour the titrated solution into the waste beaker.")
    check("WEB P0-3 Cr(VI) waste and ventilation", {"Chromium(VI) waste is not collected separately", "Chromium(VI) is handled outside a fume hood"} <= set(titles(r)), titles(r))
    r = audit_text("Procedure\n1. Add 5 mL of aniline to 15 mL of water in the fume hood.\n2. Add 6 mL of acetic anhydride.")
    check("WEB P0-3 aniline skin absorption", "Aniline is absorbed through the skin" in titles(r), titles(r))
    r = web("W47_prose_with_short_list.txt")
    check("WEB P0-3 phenol needs PEG 300/400", "No PEG 300/400 at hand for phenol skin exposure" in titles(r), titles(r))
    check("WEB P0-3 benzoyl chloride gives off HCl", "Acid chloride gives off hydrogen chloride" in titles(r))
    r = audit_text("Procedure\n1. Weigh 1.0 g of potassium chlorate into a test tube.\n2. Heat the test tube strongly with a Bunsen burner.")
    check("WEB P0-3 heated potassium chlorate", "Potassium chlorate is heated without precautions" in titles(r), titles(r))
    r = audit_text("Procedure\n1. Dissolve 0.5 mL of sebacoyl chloride in 25 mL of hexane.\n2. Pour 25 mL of hexamethylenediamine solution in a beaker.\n"
                   "3. Remove your gloves before touching the nylon rope.")
    check("WEB P0-3 'remove your gloves' does not count as wearing gloves", "Gloves are not specified" in titles(r), titles(r))
    check("WEB P0-3 sebacoyl chloride gives off HCl", "Acid chloride gives off hydrogen chloride" in titles(r))
    r = audit_text("Procedure\n1. Weigh the copper(II) sulfate into a beaker.\n2. Add water.")
    check("WEB 'copper(II) sulfate' is not copper metal", not any(c["name"] == "copper" for c in r["chemicals"]), [c["name"] for c in r["chemicals"]])


def test_web_names():
    t = "Add ammonium molybdate\nCHEMICAL HANDLING notes. Pour the acid IN THE FUME HOOD now."
    i, j = t.find("ammonium"), t.find("acid IN")
    ents = audit.clean_entities(t, [{"label": "Material", "start": i, "end": i + 38}, {"label": "Material", "start": j, "end": j + 21}])
    check("WEB P1-6 marks stop at a line break and at a run of capitals", [e["text"] for e in ents] == ["ammonium molybdate"], ents)
    for w in ("ones", "one", "moles", "bidentate", "membrane", "chain", "radical end", "neutrals", "acids", "precipitates", "protein",
              "halide", "amide", "amines", "ketones", "carboxylic acids", "sulfates", "disodium salt of"):
        check(f"WEB P1-6 '{w}' is not a substance", not audit._looks_like_substance(w))
    found = audit.find_chemicals("Dissolve p-aminophenol in water.", ["p-amino-phenol"])
    check("WEB P1-6 p-aminophenol / p-amino-phenol are one", len(found) == 1, [c["as_written"] for c in found])
    found = audit.find_chemicals("Add t-butyl alcohol to HCl.", ["t-butanol"])
    check("WEB P1-6 t-butyl alcohol / t-butanol are one", sum(c["name"] == "tert-butanol" for c in found) == 1, [c["name"] for c in found])
    r = audit_text("Procedure\n1. Dissolve 2 g of 1,2-ethanedioic acid (oxalic acid) in water.\n2. Add 5 mL of HC2H3O2.")
    names = [c["name"] for c in r["chemicals"]]
    check("WEB P1-6 1,2-ethanedioic acid = oxalic acid; HC2H3O2 = acetic acid", names.count("oxalic acid") == 1 and "glacial acetic acid" in names, names)
    import safesop_sds as sds
    check("WEB P1-6 starch and Celite have CAS links", all(sds.lookup(n, online=False)["reason"] == "mixture" for n in ("starch", "Celite")))
    lst = (ROOT / "sds_reagents.txt").read_text(encoding="utf-8")
    check("WEB P1-6 KIO4 and 8-hydroxyquinoline are on the offline build list", "potassium periodate" in lst and "8-hydroxyquinoline" in lst)


def test_web_gemini_json():
    import io as _io
    import urllib.request
    sent = []

    class Resp(_io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=None):
        body = json.loads(req.data)
        sent.append(body)
        if len(sent) == 1:
            raise urllib.error.HTTPError(req.full_url, 400, "bad", {}, None)
        return Resp(json.dumps({"choices": [{"message": {"content": "```json\n{\"ok\": 1}\n```"}}]}).encode())

    import urllib.error
    old = urllib.request.urlopen
    urllib.request.urlopen = fake_urlopen
    try:
        cfg = {"kind": "openai", "key": "k", "url": "https://x/", "model": "m"}
        got, reason = audit._ask_json(cfg, "prompt", 5, 0, lambda d: d)
    finally:
        urllib.request.urlopen = old
    check("WEB P1-4 Gemini is asked for JSON mode with a large reply limit",
          sent[0].get("response_format") == {"type": "json_object"} and sent[0].get("max_tokens", 0) >= 8000, sent[0])
    check("WEB P1-4 a server without JSON mode is asked again without it", len(sent) == 2 and "response_format" not in sent[1])
    check("WEB P1-4 a reply wrapped in ```json fences is read", got == {"ok": 1}, (got, reason))


class EnglishZhAI(FakeAI):
    """A Chinese review that leaves the steps in English and repeats bilingual brackets."""

    def __call__(self, cfg, prompt, timeout):
        if prompt.startswith("Translate each laboratory SOP sentence"):
            return super().__call__(cfg, prompt, timeout)
        payload = json.loads(prompt[prompt.index("INPUT:") + 6:])
        steps = payload["steps"]
        return json.dumps({"findings": [dict(f, title="缺少护目镜 (goggles) (goggles)") for f in payload["rule_findings"] if f["severity"] == "high"],
                           "title": "T", "revised": {"title": "测试 (safety-reviewed)", "sections": [
                               {"heading": "步骤", "numbered": True,
                                "items": [{"text": s["text"], "kind": "original", "n": s["n"], "refs": []} for s in steps]}]}},
                          ensure_ascii=False)


def test_web_chinese_gate():
    base = audit_text(SOP)
    out, _, _ = with_fake(EnglishZhAI(), lambda: audit.enhance_with_claude(base, retries=0, lang="zh"))
    proc = next(s for s in out["revised"]["sections"] if s.get("numbered"))
    check("WEB P1-5 English steps in a Chinese report are translated again", all(it["text"].startswith("（中）") for it in proc["items"]),
          [it["text"][:20] for it in proc["items"]])
    check("WEB P1-5 the Chinese title has no English suffix", out["revised"]["title"].endswith("（建议修订稿）") and "safety-reviewed" not in out["revised"]["title"],
          out["revised"]["title"])
    check("WEB P1-5 repeated bilingual brackets are removed", all("(goggles) (goggles)" not in f["title"] for f in out["findings"]))


def test_web_word_export():
    from docx import Document
    import io as _io
    rev = {"title": "T", "sections": [{"heading": "Procedure", "numbered": True, "items": [
        {"text": "Put on goggles.", "kind": "added", "refs": []}, {"text": "Add water.", "kind": "original", "n": 1, "refs": []},
        {"text": "Stir.", "kind": "original", "n": 2, "refs": []}]}]}
    sds_rec = [{"found": True, "name": "ethanol", "cas": "64-17-5", "signal": "Danger", "hazards": [], "properties": {}, "links": {}}]
    d = Document(_io.BytesIO(audit.revised_to_docx(rev, sds_rec)))
    nums = [p.text.split(" ")[0] for p in d.paragraphs if re.match(r"^\d+\. ", p.text)]
    check("WEB P1-5 Word export: an added note takes no number (no second '1.')", nums == ["1.", "2."], nums)
    rows = [r for tb in d.tables for r in tb.rows]
    check("WEB P1-5 every Word table row has cantSplit", rows and all(r._tr.trPr is not None and r._tr.trPr.find(
        "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}cantSplit") is not None for r in rows))
    check("WEB P1-5 the table header repeats on each page", d.tables[0].rows[0]._tr.trPr.find(
        "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}tblHeader") is not None)
    md = audit.revised_to_markdown(rev)
    check("WEB P1-5 Markdown: an added note takes no number", "1. Add water." in md and "1. **[Added]**" not in md, md)


def test_web_offline_start():
    check("WEB P2 start.command sets HF_HUB_OFFLINE when base_model is shipped", "HF_HUB_OFFLINE=1" in (ROOT / "start.command").read_text())
    check("WEB P2 app.py sets HF_HUB_OFFLINE when base_model is shipped", 'setdefault("HF_HUB_OFFLINE", "1")' in (ROOT / "app.py").read_text())


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print(f"{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)
