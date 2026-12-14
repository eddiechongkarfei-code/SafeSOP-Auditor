"""v9 regression tests: the v7 acceptance report (V7-01 ... V7-15) and the v7 improvement plan (P0 / P1).

Run: python tests/test_report_v9.py     (offline; the AI service is replaced by a fake, nothing is sent anywhere)
"""
import io
import json
import logging
import os
import sys
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
for k in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "SAFESOP_LLM_URL", "SAFESOP_LLM_MODEL", "SAFESOP_LLM_KEY"):
    os.environ.pop(k, None)

import safesop_audit as audit  # noqa: E402
import safesop_names  # noqa: E402
import safesop_sds as sds  # noqa: E402

X = ROOT / "tests" / "fixtures" / "external"
results = []


def check(name, ok, info=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f"  ({info})" if info and not ok else ""))


def offline(names):
    return {n: sds.lookup(n, online=False) for n in names}


def run(name, **kw):
    data = (X / name).read_bytes()
    text, notes = audit.read_upload_with_notes(name, data)
    return audit.analyse(text, lambda t: [], filename=name, notices=notes, sds_lookup=offline, **kw)


def titles(r):
    return [f["title"] for f in r["findings"]]


# ---------------------------------------------------------------- V7-01 outline numbering (4.1 ... 4.6)
def test_v701_outline_numbering():
    r = run("S2_industrial_outline.txt")
    check("V7-01 outline SOP gives the 6 steps 4.1-4.6", [s.get("orig") for s in r["steps"]] == ["4.1", "4.2", "4.3", "4.4", "4.5", "4.6"],
          [s.get("orig") for s in r["steps"]])
    body = " ".join(s["text"] for s in r["steps"])
    check("V7-01 safety clause 2.2 and section 5 stay out of the steps", "Never add water" not in body and "Sampling" not in body)
    check("V7-01 the plating SOP now gets findings (was 0)", len(r["findings"]) >= 1, titles(r))
    check("V7-01 safety section is read as context (goggles found, no eye finding)", "Eye protection is not specified" not in titles(r))
    t = "Procedure\n1. Dissolve 2.5 g of NaCl in water.\n2.5 g of sugar is added next.\n3. Stir for 5 min."
    check("V7-01 '2.5 g' is not read as step 2.5", [s["n"] for s in audit.parse_sop(t)["steps"]] == [1, 3])


# ---------------------------------------------------------------- V7-02 / V7-09 Chinese SOP without an AI key
def test_v702_chinese_without_key():
    r = run("S4_chinese_acetanilide.txt")
    names = [c.get("sds_name") or c["name"] for c in r["chemicals"]]
    check("V7-02 Chinese reagents are recognised without AI", {"aniline", "glacial acetic acid", "zinc"} <= set(names), names)
    check("V7-02 酒精灯 is a burner, not ethanol", "ethanol" not in names)
    for t in ("Open flame near flammable solvents", "Hazardous waste is poured down the sink", "Eye protection is not specified"):
        check(f"V7-02 Chinese rule check finds: {t}", t in titles(r), titles(r))
    check("V7-02 a Chinese SOP gets a warning about rule coverage", any(n.get("kind") == "lang" and n["level"] == "warning" for n in r["notices"]))
    check("V7-02 no false 'reads like safety rules' warning for Chinese steps",
          not any("reads like safety rules" in n["text"] for n in r["notices"]))
    check("V7-09 Chinese title is the experiment title, not the reagent line", r["title"] == "实验三：乙酰苯胺的制备", r["title"])
    zh = "注意事项：穿实验服，戴护目镜和手套，在通风橱中操作。\n实验步骤\n1、量取 10 mL 乙醇。\n2、废液倒入有机废液桶。\n3、如溅到皮肤，用大量水冲洗 15 分钟并就医。"
    t = titles(audit.analyse(zh, lambda x: []))
    check("V7-02 Chinese safety wording counts (no PPE / hood / waste / emergency findings)",
          not any(k in " ".join(t) for k in ("Eye protection", "Gloves", "Lab coat", "fume hood", "waste disposal", "emergency")), t)
    check("V7-02 the Chinese name table loads", len(safesop_names.ZH_NAMES) >= 150, len(safesop_names.ZH_NAMES))


# ---------------------------------------------------------------- V7-03 steps in a Word table
def test_v703_word_table():
    r = run("S8_word_table_steps.docx")
    check("V7-03 table rows become 5 steps", len(r["steps"]) == 5, [s["text"] for s in r["steps"]])
    check("V7-03 header row is not part of step 1", not r["steps"][0]["text"].startswith(("Step", "Operation")), r["steps"][0]["text"])
    check("V7-03 notes stay with their step", "(Note: Releases chlorine)" in r["steps"][1]["text"], r["steps"][1]["text"])
    check("V7-03 'Cool' from the notes is not a chemical", not any(c["name"].lower() == "cool" for c in r["chemicals"]))
    check("V7-03 sink step from the table is found", "Hazardous waste is poured down the sink" in titles(r))


# ---------------------------------------------------------------- V7-04 / V7-05 / V7-06 / V7-12 SDS
def test_sds_names_and_reasons():
    check("V7-05 'sodium metal' finds the offline 'sodium' record", sds.normalise_name("sodium metal") == "sodium", sds.normalise_name("sodium metal"))
    check("V7-05 'copper(II) sulfate pentahydrate' -> copper sulfate", sds.normalise_name("copper(II) sulfate pentahydrate") == "copper sulfate")
    check("V7-05 'nickel(II) nitrate hexahydrate' -> nickel nitrate", sds.normalise_name("nickel(II) nitrate hexahydrate") == "nickel nitrate")
    check("V7-05 offline record found for sodium metal", sds.lookup("sodium metal", online=False)["found"])
    check("V7-06 methyl orange is not looked up as methyl red", sds.normalise_name("methyl orange") == "methyl orange")
    r = audit.analyse("Procedure\n1. Add 2 drops of methyl orange.\n2. Titrate with 0.1 M HCl.", lambda t: [])
    check("V7-06 methyl orange stays methyl orange in the chemicals", any(c["name"] == "methyl orange" for c in r["chemicals"]),
          [c["name"] for c in r["chemicals"]])
    miss = sds.lookup("tert-butyllithium", online=False)
    check("V7-04 an offline miss says 'not looked up', not 'PubChem could not be reached'",
          miss["reason"] == "not looked up" and "could not be reached" not in miss["reason_text"], miss["reason_text"])
    check("V7-04 an offline miss says how to add it", '--add "tert-butyllithium"' in miss["reason_text"])
    check("V7-04 vaseline is a mixture with its CAS link", sds.lookup("Vaseline", online=False)["reason"] == "mixture")
    rec = sds.tidy({"found": True, "properties": {"boiling_point": "62 °C", "flash_point": "None"}})
    check("V7-12 'None' flash point becomes empty", rec["properties"]["flash_point"] is None)
    check("V7-12 Word table shows – for a missing value", audit._prop("None") == "–" and audit._prop(None) == "–")


# ---------------------------------------------------------------- V7-07 Chinese export file name
def test_v707_file_name():
    try:
        import docx  # noqa: F401
    except ImportError:
        check("V7-07 python-docx installed", False); return
    import safesop_web
    app = safesop_web.make_app(lambda t: [])
    res = app.test_client().post("/api/export/docx", json={"revised": {"title": "苯胺 5.0 mL，冰醋酸 7.5 mL (建议修订稿)", "sections": [
        {"heading": "步骤", "numbered": True, "items": [{"text": "加入苯胺。", "kind": "original", "refs": [], "n": 1}]}]}, "lang": "zh"})
    cd = res.headers.get("Content-Disposition", "")
    check("V7-07 plain filename falls back to an English name", 'filename="SOP-safety-reviewed.docx"' in cd, cd)
    check("V7-07 filename* keeps the Chinese title", "filename*=UTF-8''" in cd and "%E8%8B%AF" in cd, cd)
    from docx import Document
    d = Document(io.BytesIO(res.data))
    body = "\n".join(p.text for p in d.paragraphs)
    check("P0 Word export says it is a suggested revision, not an approval", "不是安全批准" in body)
    check("P0 the notice is in the footer of every page", "不是安全批准" in d.sections[0].footer.paragraphs[0].text)


# ---------------------------------------------------------------- V7-08 / V7-10 formulas and noise
def test_v708_formulas_and_noise():
    r = run("S1_paper_NiFe_LDH.txt")
    names = {c.get("sds_name") or c["name"] for c in r["chemicals"]}
    check("V7-08 hydrated nitrates are recognised", {"nickel nitrate", "iron(iii) nitrate"} <= names, names)
    check("V7-08 autoclave heating is flagged", "Heating in a sealed vessel" in titles(r))
    check("V7-10 NiFe is not a substance", not audit._looks_like_substance("NiFe"))
    for w in ("Electrochemical", "Cool", "chemical agents", "carbon", "chloride"):
        check(f"V7-10 '{w}' is not a substance", not audit._looks_like_substance(w))
    check("V7-10 real formulas still are substances", audit._looks_like_substance("KOH") and audit._looks_like_substance("NaCl"))


# ---------------------------------------------------------------- V7-11 caption in a step, full-width numbers
def test_v711_caption_and_fullwidth():
    r = run("S5_fullwidth_caption.txt")
    check("S5 full-width and bracketed numbers give 5 steps", [s["n"] for s in r["steps"]] == [1, 2, 3, 4, 5], [s["n"] for s in r["steps"]])
    check("V7-11 'Figure 2.3. ...' is removed from step 1", "Figure" not in r["steps"][0]["text"], r["steps"][0]["text"])
    t = audit.parse_sop("Procedure\n1. Set up the apparatus shown in Figure 2. Then add 5 mL of water.\n2. Heat.")["steps"][0]["text"]
    check("V7-11 a figure reference inside a sentence is kept", "Then add 5 mL of water" in t, t)


# ---------------------------------------------------------------- V7-14 / V7-15 PDFs
def test_pdf_messages():
    from pypdf import PdfWriter
    w = PdfWriter(); w.add_blank_page(width=200, height=200); buf = io.BytesIO(); w.write(buf)
    try:
        audit.read_upload_with_notes("scan.pdf", buf.getvalue())
        check("V7-15 a scan is refused with a message", False)
    except audit.SOPError as e:
        check("V7-15 scan message says how to get the text", "Snipping Tool" in str(e), str(e))
    check("V7-14 pypdf warnings are silenced", logging.getLogger("pypdf").level == logging.ERROR)


# ---------------------------------------------------------------- P0-2 evidence for every finding
def test_p0_evidence():
    data = (ROOT / "sample_sops" / "SafeSOP test - acid and ether.docx").read_bytes()
    r = audit.analyse(audit.read_upload("t.docx", data), lambda t: [])
    by_n = {s["n"]: s["text"] for s in r["steps"]}
    bad = [f["title"] for f in r["findings"] if f["step"] is not None and not (f.get("quote") and f["quote"].rstrip("…")[:40] in by_n[f["step"]])]
    check("P0 every step finding quotes the words of its step", not bad, bad)
    check("P0 whole-SOP findings have no quote", all(f.get("quote") is None for f in r["findings"] if f["step"] is None))
    check("P0 every rule finding carries a rule_id and origin", all(f.get("rule_id") and f.get("origin") == "rules" for f in r["findings"]))
    sink = next(f for f in r["findings"] if f["title"] == "Hazardous waste is poured down the sink")
    check("P0 the sink finding quotes the sink sentence", "sink" in sink["quote"].lower(), sink["quote"])
    check("P0 revised step keeps the original wording ('was')",
          any(it.get("was") for sec in r["revised"]["sections"] for it in sec["items"] if it["kind"] == "revised"))
    check("P0 the safe SOP is called a suggested revision", r["revised"]["title"].endswith("(suggested revision)"), r["revised"]["title"])
    md = audit.revised_to_markdown(r["revised"])
    check("P0 Markdown export carries the review notice", "not a safety approval" in md)


# ---------------------------------------------------------------- P0-1 long SOPs: reviewed in parts, coverage shown
LONG = "Procedure\n" + "\n".join(
    f"{i}. Weigh 1.0 g of sodium chloride into beaker {i}, add 50 mL of water from the wash bottle and stir with a glass rod "
    f"until it dissolves completely; record the mass to two decimal places and label the beaker clearly with its number. " * 2
    for i in range(1, 25)) + "\n25. Pour the remaining concentrated sulfuric acid solution down the sink."


class FakeLLM:
    """Answers like a model: keeps the rule findings it was sent and copies the steps into the revised SOP."""

    def __init__(self, fail_parts=()):
        self.calls, self.fail_parts = [], set(fail_parts)

    def __call__(self, cfg, prompt, timeout):
        payload = json.loads(prompt[prompt.index("INPUT:") + len("INPUT:"):])
        self.calls.append(payload)
        part = len(self.calls)
        if part in self.fail_parts:
            raise urllib.error.HTTPError("http://x", 503, "busy", {}, None)
        steps = payload["steps"]
        findings = [{**f, "quote": ""} for f in payload["rule_findings"]]
        if part == 1:
            findings.append({"id": "A1", "category": "ppe", "severity": "low", "step": steps[0]["n"], "title": "AI extra",
                             "detail": "d", "fix": "f", "quote": steps[0]["text"][:30]})
        return json.dumps({"findings": findings, "revised": {"title": "T (suggested revision)", "sections": [
            {"heading": "Procedure", "numbered": True,
             "items": [{"text": s["text"], "kind": "original", "n": s["n"], "refs": []} for s in steps]}]}})


def with_fake(fake, fn):
    old_call, old_cfg = audit._call_llm, audit._llm_config
    audit._call_llm = fake
    audit._llm_config = lambda: {"kind": "openai", "key": "sk-test-key-123456", "label": "Gemini review", "url": "https://x/", "model": "fake"}
    try:
        return fn()
    finally:
        audit._call_llm, audit._llm_config = old_call, old_cfg


def test_p0_parts_and_coverage():
    base = audit.analyse(LONG, lambda t: [])
    n_steps = len(base["steps"])
    check("P0 the long SOP is longer than one AI request", sum(len(s["text"]) for s in base["steps"]) > audit.AI_STEP_BUDGET)
    fake = FakeLLM()
    out, engine, note = with_fake(fake, lambda: audit.enhance_with_claude(base, retries=0))
    cov = out["coverage"]
    check("P0 the SOP is sent in more than one part", len(fake.calls) >= 2 and cov["parts"] == len(fake.calls), cov)
    check("P0 every request stays within the step budget",
          all(sum(len(s["text"]) for s in c["steps"]) <= audit.AI_STEP_BUDGET for c in fake.calls))
    check("P0 the AI covered every step, the last included", sorted(cov["ai"]) == list(range(1, n_steps + 1)) and not cov["ai_failed"], cov)
    check("P0 the hazard in the last step is still reported", "Hazardous waste is poured down the sink" in titles(out))
    check("P0 the merged suggested revision has every step once",
          [it["n"] for sec in out["revised"]["sections"] if sec.get("numbered") for it in sec["items"] if it.get("n")] == list(range(1, n_steps + 1)))
    check("P0 AI-added finding gets origin 'ai' and a checked quote",
          any(f["origin"] == "ai" and f.get("quote") for f in out["findings"]), [(f["id"], f.get("origin")) for f in out["findings"]])
    check("P0 the note says the SOP was reviewed in parts", "parts" in note, note)

    fake2 = FakeLLM(fail_parts={2})
    out2, engine2, note2 = with_fake(fake2, lambda: audit.enhance_with_claude(base, retries=0))
    cov2 = out2["coverage"]
    check("P0 a failed part is listed as not reviewed by AI", cov2["ai_failed"] and set(cov2["ai"]).isdisjoint(cov2["ai_failed"]), cov2)
    check("P0 the note says which steps have the rule check only", "not reviewed by the AI" in note2, note2)
    last = max(s["n"] for s in base["steps"])
    sink_rule = any(f["title"] == "Hazardous waste is poured down the sink" and f["step"] == last for f in out2["findings"])
    check("P0 rule findings of the failed part are kept", sink_rule, titles(out2))
    check("P0 steps of the failed part keep the rule-based wording in the revision",
          {it["n"] for sec in out2["revised"]["sections"] if sec.get("numbered") for it in sec["items"] if it.get("n")} >= set(cov2["ai_failed"]))


# ---------------------------------------------------------------- P0-3 data sent to the AI, local-only mode, keys
def test_p0_privacy():
    base = audit.analyse("Procedure\n1. Add 5 mL of acetone.\n2. Pour it down the sink.", lambda t: [], filename="secret-project.txt")
    fake = FakeLLM()
    out, engine, note = with_fake(fake, lambda: audit.enhance_with_claude(base, local_only=True))
    check("P0 local-only sends nothing", not fake.calls and engine == "rules" and "nothing was sent" in note, note)
    with_fake(fake, lambda: audit.enhance_with_claude(base, retries=0))
    sent = json.dumps(fake.calls[0])
    check("P0 the request holds only the documented fields", set(fake.calls[0]) == {"title", "steps", "chemicals", "equipment", "rule_findings"},
          sorted(fake.calls[0]))
    check("P0 the file name is not sent", "secret-project" not in sent)
    os.environ["GEMINI_API_KEY"] = "AIzaSyTESTKEY1234567890"
    try:
        import safesop_web
        status = audit.ai_status()
        check("P0 status names the provider and host before an audit", status["available"] and "Gemini" in status["provider"]
              and status["host"] == "generativelanguage.googleapis.com", status)
        check("P0 status never contains the key", "AIzaSyTESTKEY" not in json.dumps(status))
        check("P0 keys are scrubbed from anything sent to the page",
              safesop_web.scrub({"a": ["error with AIzaSyTESTKEY1234567890"]}) == {"a": ["error with ***"]})
        app = safesop_web.make_app(lambda t: [])
        lines = app.test_client().post("/api/audit", json={"text": "Procedure\n1. Add acetone.\n2. Heat it.", "local_only": True}).data.decode()
        res = json.loads([l for l in lines.splitlines() if '"type": "result"' in l][0])["result"]
        check("P0 /api/audit with local_only uses the rules and says so", res["engine"] == "rules" and res["coverage"]["ai"] == [], res["engine_note"])
    finally:
        os.environ.pop("GEMINI_API_KEY", None)


# ---------------------------------------------------------------- P1 text preview
def test_p1_preview():
    import safesop_web
    app = safesop_web.make_app(lambda t: [])
    c = app.test_client()
    d = c.post("/api/preview", data={"file": (io.BytesIO((X / "S2_industrial_outline.txt").read_bytes()), "S2.txt")},
               content_type="multipart/form-data").get_json()
    check("P1 preview shows the text and the steps before an audit", d["chars"] > 500 and len(d["steps"]) == 6 and "Procedure" in d["text"], d.get("steps"))
    check("P1 preview reports the limits", d["limit"] == audit.MAX_INPUT_CHARS and d["procedure_limit"] == audit.MAX_PROCEDURE_CHARS)
    d = c.post("/api/preview", json={"text": "x" * (audit.MAX_INPUT_CHARS + 5) + "\nProcedure\n1. Add water.\n2. Stir."}).get_json()
    check("P1 preview warns when the text is too long", d["too_long"] is True)
    check("P1 status route answers without a key", c.get("/api/status").get_json()["ai"] == {"available": False})


# ---------------------------------------------------------------- earlier fixtures still parse the same way
def test_teammate_fixtures_unchanged():
    fx = ROOT / "tests" / "fixtures" / "sops"
    counts = [len(audit.parse_sop(p.read_text(encoding="utf-8"))["steps"]) for p in sorted(fx.glob("SOP_*.txt"))]
    check("40 teammate SOPs still give 5 steps each", counts == [5] * 40, counts)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print(f"{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)
