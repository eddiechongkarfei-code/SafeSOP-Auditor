"""v11 regression tests: the v6 70-sample acceptance report (P0-P2) and the small issues found in the v9/v10 review.

Run: python tests/test_report_v11.py     (offline; the AI service is replaced by a fake)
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


def spans(*names):
    """A fake NER model that marks each given name wherever it occurs in the step text."""
    def ner(t):
        return [(m.start(), m.end(), "Material") for n in names for m in re.finditer(re.escape(n), t)]
    return ner


def audit_text(text, ner=None):
    return audit.analyse(text, ner or (lambda t: []))


def sop(n):
    return (FIX / f"SOP_{n:02d}.txt").read_text(encoding="utf-8")


def titles(r):
    return [f["title"] for f in r["findings"]]


def proc_items(r):
    return next(s for s in r["revised"]["sections"] if s.get("numbered"))["items"]


def all_revised(r):
    return [it["text"] for s in r["revised"]["sections"] for it in s["items"]]


class FakeAI:
    """A fake Gemini. `answer(payload)` returns (findings, procedure items, extra sections); translations get a （中） prefix."""

    def __init__(self, answer):
        self.answer = answer

    def __call__(self, cfg, prompt, timeout):
        if prompt.startswith("Translate each laboratory SOP sentence"):
            items = json.loads(prompt[prompt.index("INPUT:") + 6:])
            return json.dumps({"items": ["（中）" + x for x in items]}, ensure_ascii=False)
        if prompt.startswith("Translate these laboratory safety findings"):
            items = json.loads(prompt[prompt.index("INPUT:") + 6:])
            return json.dumps({"findings": [{**f, "title": "（中）" + f["title"]} for f in items]}, ensure_ascii=False)
        payload = json.loads(prompt[prompt.index("INPUT:") + 6:])
        fs, items, extra = self.answer(payload)
        sections = [{"heading": "Procedure", "numbered": True, "items": items}] + extra
        return json.dumps({"findings": fs, "title": "（中）标题", "revised": {"title": "T (suggested revision)", "sections": sections}},
                          ensure_ascii=False)


def run_ai(base, answer, lang="en"):
    old_call, old_cfg = audit._call_llm, audit._llm_config
    audit._call_llm = FakeAI(answer)
    audit._llm_config = lambda: {"kind": "openai", "key": "x" * 12, "label": "Gemini review", "url": "https://x/", "model": "fake"}
    try:
        return audit.enhance_with_claude(base, retries=0, lang=lang)[0]
    finally:
        audit._call_llm, audit._llm_config = old_call, old_cfg


def keep_steps(payload):
    return [{"text": s["text"], "kind": "original", "n": s["n"], "refs": []} for s in payload["steps"]]


# ---------------------------------------------------------------- P0 reversed waste wording, misfiled azide waste
def test_p0_negated_sink_kept():
    rw = audit._SINK_RW
    zh = "严禁倾倒至下水道；将含叠氮化物的水层收集在贴有标签的专用废液桶中。"
    check("P0 Chinese: '严禁倾倒至下水道' is not turned into '严禁倾倒至标注的废液桶'",
          "严禁倾倒至标注的废液桶" not in audit._apply_rewrite(zh, rw, zh=True), audit._apply_rewrite(zh, rw, zh=True))
    en = "Never pour the aqueous layer down the sink; collect it in the labelled azide waste container."
    got = audit._apply_rewrite(en, rw)
    check("P0 English: 'Never pour ... down the sink' is kept as a prohibition", "down the sink" in got and "Never pour" in got, got)
    unsafe = "将水层倒入水槽。"
    check("P0 the unsafe Chinese step is still rewritten", "标注的废液桶" in audit._apply_rewrite(unsafe, rw, zh=True))
    check("P0 the unsafe English step is still rewritten",
          "labelled waste container" in audit._apply_rewrite("Pour the aqueous layer down the sink.", rw))


def test_p0_sop36_chinese_ai():
    base = audit_text(sop(36))
    waste_step = max(s["n"] for s in base["steps"])

    def answer(p):
        items = keep_steps(p)
        items[-1] = {"text": "严禁倾倒至下水道；将含叠氮化物的含水层作为卤代有机溶剂废液收集在贴有标签的专用废液桶中。",
                     "kind": "revised", "n": waste_step, "refs": [], "was": p["steps"][-1]["text"]}
        items[2] = {"text": "缓慢加入稀盐酸（请在下方状态栏中明确状态）。", "kind": "revised", "n": items[2]["n"], "refs": []}
        fs = [f for f in p["rule_findings"]]
        return fs, items, []
    out = run_ai(base, answer, lang="zh")
    texts = " ".join(all_revised(out))
    check("P0 SOP_36 zh: no '严禁倾倒至标注的废液桶'", "严禁倾倒至标注的废液桶" not in texts, texts[:300])
    last = next(it["text"] for it in proc_items(out) if it.get("n") == waste_step)
    check("P0 SOP_36 zh: azide waste is not filed as halogenated solvent waste", not re.search(r"作为卤代|收集[^。；]{0,10}卤代", last), last)
    check("P0 SOP_36 zh: azide waste goes to its own labelled container", "叠氮" in last and "专用" in last, last)
    check("P0 SOP_36 zh: the '（请在下方状态栏中明确状态）' note is gone", "状态栏" not in texts)


def test_p0_azide_english():
    base = audit_text(sop(36))
    waste_step = max(s["n"] for s in base["steps"])

    def answer(p):
        items = keep_steps(p)
        items[-1] = {"text": "Collect the azide-containing aqueous layer as halogenated organic waste.", "kind": "revised",
                     "n": waste_step, "refs": []}
        return p["rule_findings"], items, []
    out = run_ai(base, answer)
    last = next(it["text"] for it in proc_items(out) if it.get("n") == waste_step)
    check("P0 SOP_36 en: azide waste is not halogenated waste", not re.search(r"\bas halogenated", last, re.I) and "azide" in last.lower(), last)


# ---------------------------------------------------------------- P2 AI dropping, duplicates, wording, over-reporting
def test_p2_grignard_kept():
    base = audit_text(sop(12))
    g = [f for f in base["findings"] if f["title"].startswith("Grignard")]
    check("P2 SOP_12 rules: Grignard dry/inert finding present", g, titles(base))

    def answer(p):
        return [f for f in p["rule_findings"] if not f["title"].startswith("Grignard")], keep_steps(p), []
    out = run_ai(base, answer)
    check("P2 SOP_12: the AI cannot drop the Grignard dry/inert finding", any(f["title"].startswith("Grignard") for f in out["findings"]),
          titles(out))


def test_p2_duplicates():
    base = audit_text(sop(27))

    def answer(p):
        fs = list(p["rule_findings"])
        waste = next(f for f in fs if f["category"] == "waste")
        em = next(f for f in fs if f["category"] == "emergency")
        fs += [{"id": "A1", "category": "waste", "severity": "high", "step": waste["step"], "title": "Unsafe waste disposal",
                "detail": "Waste handling is not described.", "fix": "Collect waste in a labelled container."},
               {"id": "A2", "category": "emergency", "severity": "medium", "step": em["step"], "title": "Location of emergency equipment",
                "detail": "The SOP does not say where the eyewash and shower are.", "fix": "State where the eyewash station and shower are."}]
        return fs, keep_steps(p), []
    out = run_ai(base, answer)
    w = [f for f in out["findings"] if f["category"] == "waste"]
    e = [f for f in out["findings"] if f["category"] == "emergency"]
    check("P2 SOP_27: waste is reported once (no 'No waste' + 'Unsafe waste')", len(w) == 1, [f["title"] for f in w])
    check("P2 emergency information is reported once", len(e) == 1, [f["title"] for f in e])


def test_p2_vent_duplicate():
    base = audit_text("Procedure\n1. Put 20 mL of diethyl ether and the aqueous solution into a separatory funnel in the fume hood.\n"
                      "2. Stopper the funnel and shake it vigorously for 1 minute.\n3. Drain the lower layer into a beaker.")

    def answer(p):
        fs = list(p["rule_findings"])
        v = next((f for f in fs if re.search(r"vent", f["title"], re.I)), None)
        if v:
            fs.append({**v, "id": "A1", "title": "Separatory funnel not vented", "severity": "medium"})
        return fs, keep_steps(p), []
    out = run_ai(base, answer)
    v = [f for f in out["findings"] if re.search(r"vent", f["title"], re.I)]
    check("P2 separatory-funnel venting is reported once", len(v) == 1, [f["title"] for f in v])


def test_p2_wording():
    base = audit_text(sop(36))

    def answer(p):
        items = keep_steps(p)
        items[1] = {"text": "Venture the separatory funnel often and heat at a state temperature.", "kind": "revised", "n": items[1]["n"],
                    "refs": []}
        return p["rule_findings"], items, []
    out = run_ai(base, answer)
    t = next(it["text"] for it in proc_items(out) if it.get("n") == proc_items(out)[1].get("n"))
    check("P2 'Venture the separatory funnel' becomes 'Vent the separatory funnel'", "Venture" not in t and "Vent the separatory funnel" in t, t)
    check("P2 'at a state temperature' becomes an instructor placeholder", "state temperature" not in t and "[to be specified by the instructor" in t, t)


def test_p2_low_hazard_ai_extras():
    base2 = audit_text(sop(2))
    rule_sev = {f["id"]: f["severity"] for f in base2["findings"]}

    def answer(p):
        fs = [{**f, "severity": "high"} for f in p["rule_findings"]]
        fs += [{"id": "A1", "category": "emergency", "severity": "high", "step": None, "title": "No spill procedure",
                "detail": "x", "fix": "y"},
               {"id": "A2", "category": "ppe", "severity": "medium", "step": 1, "title": "Closed-toe shoes", "detail": "x", "fix": "y"}]
        return fs, keep_steps(p), []
    out = run_ai(base2, answer)
    raised = [f for f in out["findings"] if f["id"] in rule_sev and audit.SEVERITIES.index(f["severity"]) < audit.SEVERITIES.index(rule_sev[f["id"]])]
    check("P2 SOP_02 (salt water): the AI cannot raise the severity of a rule finding", not raised, [(f["id"], f["severity"]) for f in raised])
    check("P2 SOP_02: AI-added findings on a low-hazard SOP are not high", all(f["severity"] != "high" for f in out["findings"]
                                                                              if f.get("origin") == "ai"), [(f["title"], f["severity"]) for f in out["findings"]])

    base6 = audit_text(sop(6))
    check("P2 SOP_06 rules: 0 issues", not base6["findings"], titles(base6))

    def answer6(p):
        return [{"id": "A1", "category": "emergency", "severity": "medium", "step": None, "title": "Emergency contacts and spill response",
                 "detail": "x", "fix": "y"}], keep_steps(p), []
    out6 = run_ai(base6, answer6)
    check("P2 SOP_06 (compliant): an AI medium/low extra on a compliant SOP is not shown", not out6["findings"], titles(out6))


# ---------------------------------------------------------------- P2 NER noise, merges, HF ware, SDS aliases
def test_p2_names():
    r = audit_text(sop(32), ner=spans("manganese dioxide", "MnO2", "Celite", "toluene"))
    names = [c["name"] for c in r["chemicals"]]
    check("P2 SOP_32: MnO2 and manganese dioxide are one chemical", sum(1 for n in names if re.search(r"mno2|manganese dioxide", n, re.I)) == 1, names)
    r = audit_text(sop(7), ner=spans("iron(III) chloride", "FeCl3", "salicylic acid"))
    names = [c["name"] for c in r["chemicals"]]
    check("earlier: SOP_07 FeCl3 and iron(III) chloride are one chemical", sum(1 for n in names if re.search(r"fecl3|iron\(iii\) chloride", n, re.I)) == 1, names)
    for noise in ("chemical agents", "disodium salt", "aluminum salts", "cleaning agent", "borosilicate", "polypropylene"):
        check(f"P2 '{noise}' is not a chemical", not audit._looks_like_substance(noise))
    check("P2 'EDTA disodium salt' as a whole name is still a chemical", audit._looks_like_substance("EDTA disodium salt"))
    r = audit_text("Procedure\n1. Dissolve 0.20 g of the ferrocene/acetylferrocene mixture in 2 mL of hexane.",
                   ner=spans("ferrocene/acetylferrocene", "hexane"))
    names = [c["name"].lower() for c in r["chemicals"]]
    check("P2 'ferrocene/acetylferrocene' is two chemicals", "ferrocene" in names and "acetylferrocene" in names, names)
    r = audit_text("Procedure\n1. Filter through Pd/C.", ner=spans("Pd/C"))
    check("P2 'Pd/C' stays one name", any(c["name"].lower() in ("palladium on carbon", "pd/c") for c in r["chemicals"]), [c["name"] for c in r["chemicals"]])


def test_p2_hf_volumetric():
    r = audit_text(sop(19))
    t = next(it["text"] for it in proc_items(r) if it.get("n") == 4)
    check("P2 SOP_19 step 4: the volumetric flask becomes a plastic (PFA/PP) one", re.search(r"(?:PFA|polypropylene|plastic)[^.]{0,30}volumetric flask", t, re.I), t)
    check("P2 SOP_19: HF glassware finding covers step 4", any(f["title"] == "Hydrofluoric acid is used in glassware" and
                                                            (f["step"] == 4 or 4 in (f.get("also_steps") or []))
                                                            for f in r["findings"]), [(f["title"], f["step"]) for f in r["findings"]])


def test_p2_sds_names():
    check("P2 SDS: 'iron(II) ammonium sulfate hexahydrate' looks up 'ammonium iron(ii) sulfate'",
          safesop_sds.normalise_name("iron(II) ammonium sulfate hexahydrate") == "ammonium iron(ii) sulfate",
          safesop_sds.normalise_name("iron(II) ammonium sulfate hexahydrate"))
    want = {"silver oxide", "ferrocene", "acetylferrocene", "manganese dioxide", "ammonium iron(ii) sulfate", "aluminium sulfate"}
    have = {l.strip().lower() for l in (ROOT / "sds_reagents.txt").read_text(encoding="utf-8").splitlines()}
    check("P2 SDS: the report's missing compounds are in sds_reagents.txt (for --build)", want <= have, sorted(want - have))


# ---------------------------------------------------------------- earlier review: charcoal, title, S4
def test_earlier_charcoal():
    r = audit_text("实验步骤\n1、在烧瓶中加入乙酰苯胺粗品和 100 mL 水，加热至沸腾。\n2、向沸腾的溶液中直接加入活性炭脱色。\n3、趁热过滤。")
    f = [x for x in r["findings"] if x["step"] == 2 and "boil" in x["title"].lower()]
    check("earlier: Chinese 'add charcoal to the boiling solution' is flagged", f, titles(r))
    t = next(it["text"] for it in proc_items(r) if it.get("n") == 2)
    check("earlier: the Chinese step is rewritten (remove from heat first)", "移开热源" in t and "沸腾的溶液中直接" not in t, t)
    r = audit_text("Procedure\n1. Heat the crude product in 50 mL of water to boiling.\n"
                   "2. Add 0.2 g of activated charcoal to the boiling solution.\n3. Filter hot.")
    check("earlier: English 'charcoal to the boiling solution' is flagged", any(x["step"] == 2 and "boil" in x["title"].lower() for x in r["findings"]), titles(r))
    t = next(it["text"] for it in proc_items(r) if it.get("n") == 2)
    check("earlier: the English step is rewritten", "remov" in t.lower() and "to the boiling solution" not in t, t)
    r = audit_text("Procedure\n1. Heat the crude product in 50 mL of water to boiling.\n2. Remove the flask from the heat, let it cool "
                   "slightly and add 0.2 g of activated charcoal.\n3. Filter hot.")
    check("earlier: charcoal added after removing the heat is fine", not any("boil" in x["title"].lower() and x["step"] == 2 for x in r["findings"]), titles(r))
    r = audit_text("Procedure\n1. Add 2 boiling chips to the cold mixture.\n2. Heat to reflux.")
    check("earlier: boiling chips added to a cold mixture are fine", not any("boil" in x["title"].lower() for x in r["findings"]), titles(r))
    r = audit_text("Procedure\n1. Heat the mixture to boiling.\n2. Add boiling chips to the boiling liquid.")
    check("earlier: boiling chips added to a boiling liquid are flagged", any("boil" in x["title"].lower() and x["step"] == 2 for x in r["findings"]), titles(r))


def test_earlier_titles():
    check("earlier: SOP_36 title includes 'Benzyl Azide'", audit_text(sop(36))["title"].endswith("to Synthesize Benzyl Azide"),
          audit_text(sop(36))["title"])
    check("earlier: SOP_19 title includes '(HF)'", audit_text(sop(19))["title"].endswith("Hydrofluoric Acid (HF)"), audit_text(sop(19))["title"])
    check("earlier: SOP_12 title still joined", audit_text(sop(12))["title"].endswith("Anhydrous Diethyl Ether"), audit_text(sop(12))["title"])
    for n in (1, 5, 16, 26):
        t = audit_text(sop(n))["title"]
        check(f"earlier: SOP_{n:02d} title has no source line", "SOP_" not in t and "Source" not in t and "http" not in t, t)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
            except Exception as e:  # a crash counts as a failure, the other tests still run
                import traceback
                traceback.print_exc()
                check(f"{name} ran without an error", False, repr(e))
    print(f"\n{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)
