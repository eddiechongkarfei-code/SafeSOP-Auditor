"""v12 regression tests: the v11 test report (V11-01 to V11-11).

Run: python tests/test_report_v12.py     (offline; the AI service is replaced by a fake)
"""
import io
import json
import os
import re
import sys
import tempfile
import zipfile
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


def proc_items(r):
    return next(s for s in r["revised"]["sections"] if s.get("numbered"))["items"]


def step_text(r, n):
    return next(it["text"] for it in proc_items(r) if it.get("n") == n)


def manual(n_exp=5, pad=90, toc=True, chinese=False):
    """A lab manual of several experiments, long enough to be refused as one SOP."""
    intro = ("Background. This experiment introduces the theory behind the reaction, the expected observations and the "
             "calculations you will need for the report. Read the whole handout before the lab session. ") * pad
    sops = [7, 36, 19, 12, 40, 1, 4, 8]
    out = ["Chemistry Laboratory Manual\n"]
    if toc:
        out.append("Contents\n" + "".join(f"Experiment {i}: Part {i} ........ {i * 12}\n" for i in range(1, n_exp + 1)))
    for i in range(1, n_exp + 1):
        body = (FIX / f"SOP_{sops[(i - 1) % len(sops)]:02d}.txt").read_text(encoding="utf-8")
        head = f"实验{'一二三四五六七八'[i - 1]} 第{i}部分" if chinese else f"Experiment {i}: Part {i}"
        out.append(f"\n{head}\n{intro}\n{body}\nQuestions\n1. Why is the yield below 100%?\n")
    return "".join(out)


# ---------------------------------------------------------------- V11-01/02 long manuals: pick one experiment
def test_find_experiments():
    t = manual()
    exps = audit.find_experiments(t)
    check("V11-01 a 5-experiment manual over 60,000 characters gives 5 experiments", len(t) > audit.MAX_INPUT_CHARS and len(exps) == 5,
          (len(t), [e["title"] for e in exps]))
    check("V11-01 the contents page is not an experiment (each section is long)", all(e["chars"] > 5000 for e in exps), [e["chars"] for e in exps])
    check("V11-01 titles are the headings", [e["title"] for e in exps][:2] == ["Experiment 1: Part 1", "Experiment 2: Part 2"],
          [e["title"] for e in exps])
    check("V11-01 such a manual needs a choice", audit.needs_experiment_choice(t))
    z = manual(3, chinese=True, toc=False)
    check("V11-01 Chinese headings (实验一 …) split too", [e["title"] for e in audit.find_experiments(z)] == ["实验一 第1部分", "实验二 第2部分", "实验三 第3部分"],
          [e["title"] for e in audit.find_experiments(z)])
    t2 = manual(3, toc=False) + "\nExperiment 3 continued\n" + "More notes for the third experiment. " * 40
    check("V11-01 'Experiment 3 continued' is not a separate experiment", len(audit.find_experiments(t2)) == 3,
          [e["title"] for e in audit.find_experiments(t2)])
    one = (FIX / "SOP_36.txt").read_text(encoding="utf-8")
    check("V11-01 a single SOP is never split", audit.find_experiments(one) == [] and not audit.needs_experiment_choice(one))
    prose = "Procedure\n1. Experiment 1 showed that the yield was low.\n2. Lab 2 is next door.\n3. Heat to 50 C."
    check("V11-01 sentences that mention 'Experiment 1' are not headings", audit.find_experiments(prose) == [])
    short = manual(2, pad=3, toc=False)
    check("V11-01 a short two-experiment handout is audited as it is (no choice)", not audit.needs_experiment_choice(short), len(short))


def _client():
    import safesop_web
    app = safesop_web.make_app(no_ner)
    app.testing = True
    return app.test_client()


def _events(resp):
    return [json.loads(l) for l in resp.get_data(as_text=True).splitlines() if l.strip()]


def test_api_choose_and_section():
    c = _client()
    t = manual()
    ev = _events(c.post("/api/audit", json={"text": t, "lang": "en", "local_only": True}))
    choose = [e for e in ev if e["type"] == "choose"]
    check("V11-01 API: a long manual returns a list of experiments, not an error",
          choose and len(choose[0]["experiments"]) == 5 and not any(e["type"] == "error" for e in ev), [e["type"] for e in ev])
    ev = _events(c.post("/api/audit", json={"text": t, "lang": "en", "local_only": True, "section": 1}))
    res = next((e["result"] for e in ev if e["type"] == "result"), None)
    check("V11-01 API: section=1 audits experiment 2 only", res and res["title"].startswith("Experiment 2") and
          any("azide" in c_["name"] for c_ in res["chemicals"]), res and (res["title"], [c_["name"] for c_ in res["chemicals"]]))
    check("V11-01 API: the report says only one experiment was reviewed", res and any(n.get("kind") == "section" for n in res["notices"]))
    ev = _events(c.post("/api/audit", json={"text": t, "lang": "zh", "local_only": True, "section": 9}))
    err = next((e["message"] for e in ev if e["type"] == "error"), "")
    check("V11-01 API: a section that does not exist gives a clear Chinese error", "第 10 个实验" in err, err)
    fd = {"file": (io.BytesIO(t.encode("utf-8")), "manual.txt"), "lang": "en", "local_only": "1", "section": "0"}
    ev = _events(c.post("/api/audit", data=fd, content_type="multipart/form-data"))
    res = next((e["result"] for e in ev if e["type"] == "result"), None)
    check("V11-01 API: an uploaded manual with section=0 audits experiment 1", res and res["title"].startswith("Experiment 1"), res and res["title"])
    pv = c.post("/api/preview", json={"text": t}).get_json()
    check("V11-01 preview lists the experiments", len(pv.get("experiments", [])) == 5)
    long_plain = "Procedure\n" + "\n".join(f"{i}. Add {i} mL of water to the beaker and stir it for one minute." for i in range(1, 2000))
    ev = _events(c.post("/api/audit", json={"text": long_plain, "lang": "en", "local_only": True}))
    err = next((e["message"] for e in ev if e["type"] == "error"), "")
    check("V11-01 a long text with no experiment headings still explains what to paste", "Experiment 1" in err and "60,000" in err, err[:200])


def test_page_has_picker():
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    check("V11-01 page: handles the 'choose' event and sends the chosen section",
          'ev.type === "choose"' in html and "chooseExperiment" in html and 'fd.append("section"' in html)


# ---------------------------------------------------------------- V11-03 step numbers 100+
def test_three_digit_steps():
    t = "Procedure\n" + "\n".join(f"{i}. Pipette {i} mL of water into beaker {i}." for i in range(1, 121))
    r = audit.analyse(t, no_ner)
    check("V11-03 120 numbered steps give 120 steps", len(r["steps"]) == 120 and r["steps"][-1]["n"] == 120, len(r["steps"]))
    check("V11-03 step 99 does not swallow '100'", r["steps"][98]["text"] == "Pipette 99 mL of water into beaker 99.", r["steps"][98]["text"])
    z = "实验步骤\n" + "\n".join(f"{i}. 用移液管取 {i} mL 水。" for i in range(1, 121))
    check("V11-03 Chinese 120 steps", len(audit.analyse(z, no_ner)["steps"]) == 120)
    r = audit.analyse("Procedure\n1. Add water.\n2. Stir.\n4. Heat to 50 C.\n5. Cool.", no_ner)
    check("V11-03 a jump in step numbers gives a notice", any("jump from 2 to 4" in n["text"] for n in r["notices"]), [n["text"] for n in r["notices"]])
    r = audit.analyse("Procedure\n100 mL of water is needed.\n1. Add water.\n2. Stir.", no_ner)
    check("V11-03 '100 mL' at the start of a line is not a step number", all(s["n"] in (1, 2) for s in r["steps"]), [s["n"] for s in r["steps"]])


# ---------------------------------------------------------------- V11-04 unreviewed steps keep their warning in exports
class FailSecondPart:
    def __call__(self, cfg, prompt, timeout):
        if prompt.startswith("Translate"):
            items = json.loads(prompt[prompt.index("INPUT:") + 6:])
            key = "items" if prompt.startswith("Translate each") else "findings"
            return json.dumps({key: ["（中）" + x for x in items] if key == "items" else items}, ensure_ascii=False)
        p = json.loads(prompt[prompt.index("INPUT:") + 6:])
        if max(s["n"] for s in p["steps"]) >= 58:
            raise TimeoutError("no answer within 150 seconds")
        items = [{"text": s["text"], "kind": "original", "n": s["n"], "refs": []} for s in p["steps"]]
        return json.dumps({"findings": p["rule_findings"], "title": "T",
                           "revised": {"title": "T", "sections": [{"heading": "Procedure", "numbered": True, "items": items}]}})


def run_ai(base, lang="en"):
    old = audit._call_llm, audit._llm_config
    audit._call_llm = FailSecondPart()
    audit._llm_config = lambda: {"kind": "openai", "key": "x" * 12, "label": "Gemini review", "url": "https://x/", "model": "fake"}
    try:
        return audit.enhance_with_claude(base, retries=0, lang=lang)[0]
    finally:
        audit._call_llm, audit._llm_config = old


def long_sop():
    steps = [f"Weigh {i / 10:.1f} g of sodium chloride into beaker {i} and dissolve it in 100 mL of deionised water while stirring gently."
             for i in range(1, 60)] + ["Heat the combined solutions on a hot plate at 60 C.", "Pour the waste into the labelled waste container."]
    return audit.analyse("Procedure\n" + "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1)), no_ner)


def test_unreviewed_marked():
    for lang in ("en", "zh"):
        out = run_ai(long_sop(), lang)
        failed = set(out["coverage"]["ai_failed"])
        marked = {it["n"] for it in proc_items(out) if "not_reviewed" in (it.get("notes") or [])}
        check(f"V11-04 {lang}: every step the AI could not review is marked", failed and marked == failed, (sorted(failed)[:3], sorted(marked)[:3]))
        doc = audit.revised_to_docx(out["revised"], lang=lang)
        xml = zipfile.ZipFile(io.BytesIO(doc)).read("word/document.xml").decode("utf-8")
        word = "AI 未复核" if lang == "zh" else "Not reviewed by the AI"
        check(f"V11-04 {lang}: the Word export says which steps the AI did not review", xml.count(word) == len(failed), xml.count(word))
    md = audit.revised_to_markdown(run_ai(long_sop())["revised"])
    check("V11-04 the Markdown export says so too", "Not reviewed by the AI" in md)
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    check("V11-04 page and page Markdown show the note", "step-note" in html and "(it.notes || [])" in html and "AI 未复核" in html)


def test_unchanged_marked():
    rev = {"title": "T", "sections": [{"heading": "Procedure", "numbered": True, "items": [
        {"text": "用钢锉打磨。", "kind": "original", "n": 1, "refs": []}, {"text": "搅拌。", "kind": "original", "n": 2, "refs": []}]}]}
    fs = [{"id": "F1", "severity": "high", "category": "sequence", "step": 1, "title": "x", "rewrite": audit._rw(sub=[("zzz", "y")])},
          {"id": "F2", "severity": "high", "category": "waste", "step": 2, "title": "No waste disposal instructions"}]
    audit._mark_steps(rev, fs)
    items = rev["sections"][0]["items"]
    check("V11-05 a high-risk step whose rewrite did not take is marked 'not rewritten'", items[0].get("notes") == ["unchanged"], items[0])
    check("V11-05 missing information (no rewrite) does not mark the step", not items[1].get("notes"), items[1])
    for p in sorted(FIX.glob("*.txt")):
        r = audit.analyse(p.read_text(encoding="utf-8"), no_ner)
        bad = [it["n"] for it in proc_items(r) if it.get("notes")]
        if bad:
            check(f"V11-05 {p.name}: no step marked without reason", False, bad)
            break
    else:
        check("V11-05 none of the 40 sample SOPs gets a false 'not rewritten' mark", True)


# ---------------------------------------------------------------- V11-05 Chinese azide SOP without AI
ZH_AZIDE = """叠氮化钠溶液配制
实验步骤
1. 在玻璃烧杯中称取 0.5 g 叠氮化钠，加入 50 mL 水溶解。
2. 加入 10 mL 盐酸。
3. 用不锈钢药匙搅拌。
4. 把废液倒入卤代溶剂废液桶。"""
EN_AZIDE = """Sodium azide solution
Procedure
1. Dissolve 0.5 g of sodium azide in 50 mL of water in a glass beaker.
2. Add 10 mL of hydrochloric acid.
3. Use a stainless steel spatula to stir.
4. Pour the waste into the halogenated solvent waste bottle."""


def test_chinese_azide_rules():
    r = audit.analyse(ZH_AZIDE, no_ner)
    check("V11-05 zh: the acid step is rewritten", "不得加入盐酸" in step_text(r, 2), step_text(r, 2))
    check("V11-05 zh: the steel spatula is flagged and rewritten", "塑料或陶瓷药匙" in step_text(r, 3)
          and any(f["title"] == "Sodium azide is handled with a metal spatula" and f["step"] == 3 for f in r["findings"]), step_text(r, 3))
    check("V11-05 zh: azide waste goes to its own container, at the waste step", "叠氮化钠专用废液桶" in step_text(r, 4) and "卤代" not in step_text(r, 4)
          and any(f["title"] == "Sodium azide needs its own waste container" and f["step"] == 4 for f in r["findings"]), step_text(r, 4))
    for w in ("用钢制小勺取样。", "用金属刮刀刮下固体。"):
        rr = audit.analyse("叠氮化钠\n实验步骤\n1. 称取叠氮化钠 0.5 g。\n2. " + w, no_ner)
        check(f"V11-05 zh: '{w}' is a metal tool", "塑料或陶瓷药匙" in step_text(rr, 2), step_text(rr, 2))
    out, engine, note = audit.enhance_with_claude(r, lang="zh")
    check("V11-05 zh without AI: section headings are Chinese", [s["heading"] for s in out["revised"]["sections"]][:3] == ["危害", "开始前", "操作步骤"],
          [s["heading"] for s in out["revised"]["sections"]])
    check("V11-05 zh without AI: the original result keeps English headings (no side effects)", r["revised"]["sections"][0]["heading"] == "Hazards")
    e = audit.analyse(EN_AZIDE, no_ner)
    check("V11-05 en: acid step rewritten", step_text(e, 2).startswith("Do not add hydrochloric acid"), step_text(e, 2))
    check("V11-05 en: azide waste to its own container", "sodium azide waste container" in step_text(e, 4) and "halogenated" not in step_text(e, 4), step_text(e, 4))
    s36 = audit.analyse((FIX / "SOP_36.txt").read_text(encoding="utf-8"), no_ner)
    check("V11-05 SOP_36: 'quench with 1 M HCl' is rewritten (no acid on azide)", "HCl" not in step_text(s36, 3) and "non-acidic" in step_text(s36, 3),
          step_text(s36, 3))
    check("V11-05 SOP_36: the sink step goes to the azide waste container", "sodium azide waste container" in step_text(s36, 5), step_text(s36, 5))
    zq = audit.analyse("叠氮化钠\n实验步骤\n1. 称取叠氮化钠 0.5 g 溶于水。\n2. 用 10 mL 1 M 盐酸淬灭。\n3. 把水层倒入水槽。", no_ner)
    check("V11-05 zh: '用盐酸淬灭' is rewritten", "不得用盐酸" in step_text(zq, 2), step_text(zq, 2))
    check("V11-05 zh: sink -> azide waste container", "叠氮化钠专用废液桶" in step_text(zq, 3), step_text(zq, 3))
    q = audit.analyse("Procedure\n1. Dissolve 0.5 g of sodium azide in 50 mL water in the fume hood.\n2. Add 20 mL of 20% sodium nitrite.\n"
                      "3. Add 2 M sulfuric acid dropwise until acidic.", no_ner)
    check("V11-05 the approved nitrite quench is not rewritten", "sulfuric acid dropwise" in step_text(q, 3), step_text(q, 3))


# ---------------------------------------------------------------- V11-08/09/11 small items
def test_small_items():
    src = (ROOT / "tests" / "test_links.py").read_text(encoding="utf-8")
    check("V11-08 test_links uses the system temp folder (works on Windows)", '"/tmp/' not in src and "tempfile.gettempdir()" in src)
    for n, want in (("Ni(NO3)2·6H2O", "nickel nitrate"), ("ni(no3)2·6h2o", "nickel nitrate"), ("Fe(NO3)3·9H2O", "iron(iii) nitrate"),
                    ("CoCl2·6H2O", "cobalt chloride")):
        check(f"V11-11 SDS name for {n} is {want}", safesop_sds.normalise_name(n) == want, safesop_sds.normalise_name(n))
    for n in ("cobalt chloride", "nickel chloride", "perchloric acid", "lead acetate", "copper nitrate"):
        check(f"v12 SDS: '{n}' is looked up as itself, not as the salt it is grouped with", safesop_sds.normalise_name(n) == n,
              safesop_sds.normalise_name(n))
    for n, want in (("magnesium sulphate", "magnesium sulfate"), ("caustic soda", "sodium hydroxide"), ("NaOH", "sodium hydroxide"),
                    ("sodium bicarbonate", "sodium hydrogen carbonate"), ("anhydrous sodium sulfate", "sodium sulfate")):
        check(f"v12 SDS: spelling and trade names still map ({n})", safesop_sds.normalise_name(n) == want, safesop_sds.normalise_name(n))
    have = {l.strip().lower() for l in (ROOT / "sds_reagents.txt").read_text(encoding="utf-8").splitlines()}
    check("v12 SDS: the separated salts are in sds_reagents.txt for --build", {"cobalt chloride", "nickel chloride", "perchloric acid"} <= have)
    links = json.loads((ROOT / "safety_links.json").read_text(encoding="utf-8"))
    check("V11-09 the CSB Texas Tech link is kept (the page loads; the 500 was temporary)",
          "csb.gov/texas-tech-university-chemistry-lab-explosion" in json.dumps(links))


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
