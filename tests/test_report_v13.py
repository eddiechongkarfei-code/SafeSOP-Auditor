"""v13 regression tests: the 116-sample test report after v12 (P0-P2).

Run: python tests/test_report_v13.py     (offline; the AI service is replaced by a fake)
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
import safesop_sds  # noqa: E402

FIX = ROOT / "tests" / "fixtures" / "sops"
results = []


def check(name, ok, info=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f"  ({info})" if info and not ok else ""))


def no_ner(t):
    return []


def run(text):
    return audit.analyse(text, no_ner)


def proc_items(r):
    return next(s for s in r["revised"]["sections"] if s.get("numbered"))["items"]


def step_text(r, n):
    return next(it["text"] for it in proc_items(r) if it.get("n") == n)


STEPS_PROSE = ("Pipette 25 mL of the lead nitrate sample into a 250 mL beaker. Add 5 mL of concentrated nitric acid. "
               "Titrate with 0.01 M EDTA until the colour changes. Pour the waste into the heavy-metal waste container.\n")
STEPS_BULLETS = ("- Pipette 25 mL of the lead nitrate sample into a 250 mL beaker.\n- Add 5 mL of concentrated nitric acid.\n"
                 "- Titrate with 0.01 M EDTA.\n")
P1 = ("Place 2.0 g of salicylic acid in a 125 mL Erlenmeyer flask. Add 5 mL of acetic anhydride and 5 drops of concentrated "
      "sulfuric acid, and swirl the flask to mix. Heat the flask in a water bath at 80 C for 15 minutes.")
P2 = ("Remove the flask from the bath and let it cool. Add 50 mL of cold water slowly while stirring. Cool the mixture in an "
      "ice bath until crystals form. Collect the crystals by vacuum filtration.")


# ---------------------------------------------------------------- P0 steps that were not found
def test_equipment_subheading():
    cases = {
        "Procedure / Equipment / prose steps": "Lead in water\nProcedure\nEquipment\n250 mL beaker\nburette\nhot plate\n" + STEPS_PROSE,
        "Procedure / Equipment (bullets) / bullet steps": "Lead in water\nProcedure\nEquipment\n- 250 mL beaker\n- burette\n" + STEPS_BULLETS,
        "'Materials and Equipment:' / prose steps": "Lead in water\nMaterials and Equipment:\nbeaker, burette\n" + STEPS_PROSE,
        "'Materials and Equipment: list' inline / prose": "Lead in water\nMaterials and Equipment: beaker, burette, nitric acid\n" + STEPS_PROSE,
        "'Materials and Equipment:' / bullet steps": "Lead in water\nMaterials and Equipment:\n- beaker\n- burette\n" + STEPS_BULLETS,
    }
    for name, text in cases.items():
        r = run(text)
        check(f"P0 {name}: the steps are found", len(r["steps"]) >= 3 and r["steps"][0]["text"].startswith("Pipette"),
              [s["text"][:30] for s in r["steps"]])
        check(f"P0 {name}: the equipment list is not a step", not any(s["text"].lower().startswith(("250 ml beaker", "beaker"))
                                                                      for s in r["steps"]))
    z = run("铅的测定\n实验步骤\n仪器\n250 mL 烧杯\n滴定管\n用移液管移取 25 mL 硝酸铅样品于 250 mL 烧杯中。\n加入 5 mL 浓硝酸。\n用 0.01 M EDTA 滴定。\n")
    check("P0 Chinese: steps after an instrument list are found, one per sentence", len(z["steps"]) == 3, [s["text"] for s in z["steps"]])
    r = run("Lead\nMaterials\n- 5 mL pipette\n- beaker\nProcedure\n1. Add water.\n2. Heat to 50 C.")
    check("P0 a normal Materials list before numbered steps is unchanged", [s["text"] for s in r["steps"]] == ["Add water.", "Heat to 50 C."])


def test_narrative_sops():
    cases = {
        "two numbered paragraphs": f"Aspirin\nProcedure\n1. {P1}\n2. {P2}",
        "two bullet paragraphs": f"Aspirin\nProcedure\n• {P1}\n• {P2}",
        "Step 1 / Step 2 paragraphs": f"Aspirin\nProcedure\nStep 1: {P1}\nStep 2: {P2}",
    }
    for name, text in cases.items():
        r = run(text)
        check(f"P0 narrative ({name}): one step per sentence, not 2", len(r["steps"]) == 7, len(r["steps"]))
        check(f"P0 narrative ({name}): the paragraph numbers are kept as 1.1, 2.1",
              r["steps"][0].get("orig") == "1.1" and r["steps"][3].get("orig") == "2.1", [s.get("orig") for s in r["steps"]][:4])
    r = run(f"Aspirin\nProcedure\n{P1}\n{P2}\nNotes\n1. Wear goggles.\n2. Work in the hood.")
    check("P0 prose followed by a short numbered Notes list: the prose is the procedure",
          len(r["steps"]) == 7 and r["steps"][0]["text"].startswith("Place"), [s["text"][:25] for s in r["steps"]])
    check("P0 ... and the notes still count (goggles are seen)", not any(f["title"] == "Eye protection is not specified" for f in r["findings"]))
    r = run("Procedure\n1. Add 5 mL water. Stir well.\n2. Heat to 50 C.\n3. Cool.")
    check("P0 short numbered steps are not split", len(r["steps"]) == 3)
    for n in (1, 7, 36):
        before = len(run((FIX / f"SOP_{n:02d}.txt").read_text(encoding="utf-8"))["steps"])
        check(f"P0 SOP_{n:02d} keeps its step count", before == 5, before)


def test_aliases():
    for name in ("2,4-dinitrophenylhydrazine", "2,4‑dinitrophenylhydrazine", "2, 4-dinitrophenylhydrazine", "2,4-dinitrophenyl hydrazine"):
        r = run(f"Procedure\n1. Weigh 1 g of solid {name} using a metal spatula.\n2. Grind it in a mortar.")
        check(f"P0 DNPH as '{name}' fires the shock-sensitive rule", any(f["title"] == "Shock-sensitive solid may be handled dry" for f in r["findings"]),
              [c["name"] for c in r["chemicals"]])
    for name in ("dichromate", "ammonium dichromate", "chromic acid", "potassium chromate", "Na2Cr2O7"):
        r = run(f"Procedure\n1. Dissolve 2 g of {name} in 50 mL of water.\n2. Pour it into a beaker.")
        check(f"P0 '{name}' fires the chromium(VI) rules", any("Chromium(VI)" in f["title"] for f in r["findings"]), [c["name"] for c in r["chemicals"]])
    check("P0 en dashes and non-breaking hyphens become plain hyphens", audit._normalise_dashes("5–10 mL of 2,4‑DNPH") == "5-10 mL of 2,4-DNPH")


class FakeAI:
    def __init__(self, answer):
        self.answer = answer

    def __call__(self, cfg, prompt, timeout):
        if prompt.startswith("Translate"):
            items = json.loads(prompt[prompt.index("INPUT:") + 6:])
            key = "items" if prompt.startswith("Translate each") else "findings"
            return json.dumps({key: ["中文" + str(i) for i, _ in enumerate(items)] if key == "items" else items}, ensure_ascii=False)
        return self.answer(json.loads(prompt[prompt.index("INPUT:") + 6:]), prompt)


def run_ai(base, answer, lang="en"):
    old = audit._call_llm, audit._llm_config
    audit._call_llm = FakeAI(answer)
    audit._llm_config = lambda: {"kind": "openai", "key": "x" * 12, "label": "Gemini review", "url": "https://x/", "model": "fake"}
    try:
        return audit.enhance_with_claude(base, retries=0, lang=lang)
    finally:
        audit._call_llm, audit._llm_config = old


def test_sop36_ai_hcl():
    base = run((FIX / "SOP_36.txt").read_text(encoding="utf-8"))

    def answer(p, prompt):
        items = [{"text": s["text"].replace("DCM", "ethyl acetate"), "kind": "revised" if "DCM" in s["text"] else "original",
                  "n": s["n"], "refs": []} for s in p["steps"]]
        return json.dumps({"findings": p["rule_findings"], "title": "T",
                           "revised": {"title": "T", "sections": [{"heading": "Procedure", "numbered": True, "items": items}]}})
    out = run_ai(base, answer)[0]
    check("P0 SOP_36 AI path: the AI kept 'quench with 1 M HCl'; the revision does not", "HCl" not in step_text(out, 3), step_text(out, 3))


# ---------------------------------------------------------------- P1 Chinese mode
def test_zh_terms():
    hf = run((FIX / "SOP_19.txt").read_text(encoding="utf-8"))["chemicals"]
    check("P1 '48% 氟化氯 (HF)' becomes '48% 氢氟酸 (HF)'", audit._fix_zh_terms("加入 48% 氟化氯 (HF) 溶液", hf) == "加入 48% 氢氟酸 (HF) 溶液")
    check("P1 '琉璃蚀刻' becomes '玻璃刻蚀'", "玻璃刻蚀" in audit._fix_zh_terms("琉璃蚀刻实验", hf))
    check("P1 '日性性毒性' becomes '急性毒性'", audit._fix_zh_terms("日性性毒性：吞咽致命", hf) == "急性毒性：吞咽致命")
    check("P1 a right name is left alone", audit._fix_zh_terms("将浓硝酸 (HNO3) 加入", hf) == "将浓硝酸 (HNO3) 加入")
    check("P1 the verb before a name is kept", audit._fix_zh_terms("加入硫化氢 (HNO3)", hf).startswith("加入"))
    g = audit._zh_glossary(hf)
    check("P1 the AI gets a glossary with the report's chemicals", "hydrofluoric acid = 氢氟酸" in g and "glass etching = 玻璃刻蚀" in g, g[:120])
    seen = {}

    def answer(p, prompt):
        seen["prompt"] = prompt
        items = [{"text": "步骤" + str(s["n"]) + "：加入 48% 氟化氯 (HF)", "kind": "original", "n": s["n"], "refs": []} for s in p["steps"]]
        return json.dumps({"findings": p["rule_findings"], "title": "琉璃蚀刻（建议修订版）", "steps_zh": {},
                           "revised": {"title": "琉璃蚀刻（建议修订版）", "sections": [
                               {"heading": "危险性", "items": [{"text": "日性性毒性", "kind": "added"}]},
                               {"heading": "Hazards", "items": [{"text": "腐蚀性", "kind": "added"}]},
                               {"heading": "开始之前", "items": [{"text": "戴护目镜", "kind": "added"}]},
                               {"heading": "Procedure", "numbered": True, "items": items},
                               {"heading": "开始前", "items": [{"text": "穿实验服", "kind": "added"}]}]}}, ensure_ascii=False)
    out = run_ai(run((FIX / "SOP_19.txt").read_text(encoding="utf-8")), answer, "zh")[0]
    check("P1 the main AI prompt carries the glossary", "hydrofluoric acid = 氢氟酸" in seen.get("prompt", ""))
    heads = [s["heading"] for s in out["revised"]["sections"]]
    check("P1 no duplicate or English section headings", len(heads) == len(set(heads)) and not any(re.search(r"[A-Za-z]", h) for h in heads), heads)
    check("P1 one title suffix only", out["revised"]["title"].count("建议修订") == 1 and out["revised"]["title"].startswith("玻璃刻蚀"),
          out["revised"]["title"])
    texts = " ".join(it["text"] for s in out["revised"]["sections"] for it in s["items"])
    check("P1 mistranslations are fixed in the revision", "氟化氯" not in texts and "日性性" not in texts and "氢氟酸" in texts, texts[:200])


def test_zh_missing_steps_and_batches():
    steps = [f"Add {i} mL of water to beaker {i} and stir gently for one minute." for i in range(1, 31)]
    base = run("Procedure\n" + "\n".join(f"{i}. {t}" for i, t in enumerate(steps, 1)))

    def answer(p, prompt):
        items = [{"text": "中文步骤" + str(s["n"]), "kind": "original", "n": s["n"], "refs": []} for s in p["steps"] if s["n"] not in (12, 13, 14)]
        return json.dumps({"findings": p["rule_findings"], "title": "T", "steps_zh": {str(s["n"]): "译文" + str(s["n"]) for s in p["steps"]},
                           "revised": {"title": "T", "sections": [{"heading": "Procedure", "numbered": True, "items": items}]}}, ensure_ascii=False)
    out = run_ai(base, answer, "zh")[0]
    ns = [it.get("n") for it in proc_items(out) if it["kind"] != "added"]
    check("P1 steps the AI left out come back (no 11 -> 15 jump)", ns == list(range(1, 31)), ns[:16])
    check("P1 ... in Chinese, from the AI's own step translations", step_text(out, 12) == "译文12", step_text(out, 12))
    calls = []
    old = audit._call_llm

    def fake(cfg, prompt, timeout):
        items = json.loads(prompt[prompt.index("INPUT:") + 6:])
        calls.append(len(items))
        return json.dumps({"items": ["中" + x for x in items]}, ensure_ascii=False)
    audit._call_llm = fake
    try:
        got = audit._translate_texts({"kind": "openai", "key": "x", "glossary": " glossary"}, [f"text {i}" for i in range(60)], 10)
    finally:
        audit._call_llm = old
    check("P1 long translations go in batches (faster, in parallel)", len(calls) == 3 and max(calls) <= audit.TRANSLATE_CHUNK, calls)
    check("P1 ... and come back in order", got == ["中text " + str(i) for i in range(60)])


# ---------------------------------------------------------------- P2
def test_lenient_json():
    ok = [('```json\n{"findings": [{"id": "F1"},], "title": "T"}\n```', {"findings": [{"id": "F1"}], "title": "T"}),
          ('Here it is:\n{"title": "a\nb"} done', {"title": "a\nb"})]
    for raw, want in ok:
        check(f"P2 almost-JSON is read: {raw[:20]!r}", audit._loads_lenient(raw) == want, audit._loads_lenient(raw))
    cut = '{"findings": [{"id": "F1"}, {"id": "F2"}], "revised": {"sections": [{"items": [{"text": "a"}, {"text": "b is cut'
    got = audit._loads_lenient(cut)
    check("P2 a reply cut off at the end keeps what arrived", [f["id"] for f in got["findings"]] == ["F1", "F2"], got)
    try:
        audit._loads_lenient("no json")
        check("P2 text with no JSON is still an error", False)
    except ValueError:
        check("P2 text with no JSON is still an error", True)
    base = run((FIX / "SOP_07.txt").read_text(encoding="utf-8"))

    def answer(p, prompt):
        items = [{"text": s["text"], "kind": "original", "n": s["n"], "refs": []} for s in p["steps"]]
        body = json.dumps({"findings": p["rule_findings"], "title": "T",
                           "revised": {"title": "T", "sections": [{"heading": "Procedure", "numbered": True, "items": items}]}})
        return "```json\n" + body[:-3] + ",]}}\n```"        # trailing comma inside a code fence
    out, engine, note = run_ai(base, answer)
    check("P2 a reply with a trailing comma is used, not dropped for the rule check", engine != "rules", note)


def test_p2_items():
    r = run((FIX / "SOP_19.txt").read_text(encoding="utf-8"))
    hf = [f for f in r["findings"] if f["title"] == "Hydrofluoric acid is used in glassware"]
    check("P2 SOP_19: the HF glassware warning appears once", len(hf) == 1 and hf[0].get("also_steps") == [4], [(f["step"], f.get("also_steps")) for f in hf])
    check("P2 SOP_19: both glass steps are still rewritten", "polypropylene" in step_text(r, 1) and "polypropylene" in step_text(r, 4))
    for noise in ("Determine", "medium", "tetrahedral", "hydrate", "phenols", "acids"):
        check(f"P2 '{noise}' is not a chemical", not audit._looks_like_substance(noise))
    for real in ("phenol", "copper(II) sulfate hydrate", "2-naphthol"):
        check(f"P2 '{real}' is still a chemical", audit._looks_like_substance(real))
    check("P2 KClO3 looks up potassium chlorate", safesop_sds.normalise_name("KClO3") == "potassium chlorate")
    check("P2 KAl(SO4)2 looks up potassium aluminium sulfate", safesop_sds.normalise_name("KAl(SO4)2") == "potassium aluminium sulfate")
    have = {l.strip().lower() for l in (ROOT / "sds_reagents.txt").read_text(encoding="utf-8").splitlines()}
    check("P2 the missing compounds are in sds_reagents.txt for --build",
          {"potassium aluminium sulfate", "iron(iii) oxide", "silver oxide"} <= have)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
            except Exception as e:
                import traceback
                traceback.print_exc()
                check(f"{name} ran without an error", False, repr(e))
    print(f"\n{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)
