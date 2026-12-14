"""Regression tests for v5: stable AI review (V5-01 ... V5-06) and the Chinese / English switch (V5-07 ... V5-12).
A small fake OpenAI-compatible server stands in for Gemini. Run: python tests/test_report_v5.py"""
import io, json, os, sys, threading, traceback
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import safesop_audit as audit
import safesop_sds as sds

audit.time.sleep = lambda s: None      # no back-off waits in tests

# ---------------------------------------------------------------- fake AI server
REPLIES, REQUESTS = [], []             # queue of reply bodies (str = model text, int = HTTP status); request log


class FakeLLM(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        REQUESTS.append(body)
        reply = REPLIES.pop(0) if REPLIES else "no reply queued"
        if isinstance(reply, int):
            self.send_response(reply); self.end_headers(); return
        out = json.dumps({"choices": [{"message": {"content": reply}}]}).encode()
        self.send_response(200); self.send_header("content-type", "application/json"); self.end_headers()
        self.wfile.write(out)


SERVER = HTTPServer(("127.0.0.1", 0), FakeLLM)
threading.Thread(target=SERVER.serve_forever, daemon=True).start()
AI_ENV = {"SAFESOP_LLM_URL": f"http://127.0.0.1:{SERVER.server_port}/v1", "SAFESOP_LLM_MODEL": "fake", "SAFESOP_LLM_TIMEOUT": "5"}


class env:
    """Set (or with None, clear) the AI environment variables for one test."""
    KEYS = ["ANTHROPIC_API_KEY", "GEMINI_API_KEY", "SAFESOP_LLM_URL", "SAFESOP_LLM_MODEL", "SAFESOP_LLM_KEY", "SAFESOP_LLM_TIMEOUT"]

    def __init__(self, values):
        self.values = values

    def __enter__(self):
        self.saved = {k: os.environ.pop(k, None) for k in self.KEYS}
        os.environ.update(self.values or {})
        REPLIES.clear(); REQUESTS.clear()

    def __exit__(self, *a):
        for k in self.KEYS:
            os.environ.pop(k, None)
            if self.saved[k] is not None:
                os.environ[k] = self.saved[k]


SOP = """Dilution
Procedure
1. Add 50 mL of water to 10 mL of concentrated sulfuric acid.
2. Pour it down the sink."""

REVISED = {"title": "Dilution (safety-reviewed)", "sections": [{"heading": "Procedure", "numbered": True, "items": [
    {"text": "Add the acid slowly to the water.", "kind": "revised", "n": 1, "was": "Add 50 mL of water to 10 mL of concentrated sulfuric acid."},
    {"text": "Collect it in the acid waste container.", "kind": "revised", "n": 2, "was": "Pour it down the sink."}]}]}


def reply(findings, revised=REVISED, **extra):
    return json.dumps({"findings": findings, "revised": revised, **extra}, ensure_ascii=False)


def rule_result(text=SOP):
    return audit.analyse(text)


def high_rule_ids(result):
    return {f["id"] for f in result["findings"] if f["severity"] == "high"}


TESTS = []
def test(fn):
    TESTS.append(fn); return fn


# ---- V5-01: the AI is asked for its most repeatable answer
@test
def test_v501_llm_request_uses_temperature_zero():
    with env(AI_ENV):
        REPLIES.append(reply([]))
        audit.enhance_with_claude(rule_result())
        assert REQUESTS and REQUESTS[0].get("temperature") == 0, REQUESTS[0] if REQUESTS else "no request"


# ---- V5-02: an empty AI answer cannot erase the rule check's high-severity findings
@test
def test_v502_ai_cannot_drop_high_rule_findings():
    with env(AI_ENV):
        base = rule_result()
        assert len(high_rule_ids(base)) >= 2
        REPLIES.append(reply([]))
        r, engine, note = audit.enhance_with_claude(rule_result())
        assert engine != "rules"
        kept_high = [f for f in r["findings"] if f["severity"] == "high"]
        assert {f["title"] for f in kept_high} >= {f["title"] for f in base["findings"] if f["severity"] == "high"}, \
            [f["title"] for f in r["findings"]]
        assert all(f.get("source") == "rules" for f in kept_high)


# ---- V5-03: the AI cannot quietly downgrade a high-severity rule finding it keeps
@test
def test_v503_ai_cannot_downgrade_high_rule_findings():
    with env(AI_ENV):
        base = rule_result()
        f = next(x for x in base["findings"] if x["severity"] == "high")
        REPLIES.append(reply([{**f, "severity": "low", "title": "AI wording"}]))
        r, _, _ = audit.enhance_with_claude(rule_result())
        same = [x for x in r["findings"] if x["id"] == f["id"]]
        assert len(same) == 1 and same[0]["severity"] == "high" and same[0]["title"] == "AI wording", same


# ---- V5-04: the AI may still drop rule findings that are not high severity (false alarms)
@test
def test_v504_ai_may_drop_lower_severity_rule_findings():
    text = SOP + "\nWear goggles and gloves."
    with env(AI_ENV):
        base = rule_result(text)
        lower = [f for f in base["findings"] if f["severity"] != "high"]
        assert lower, [f["title"] for f in base["findings"]]
        REPLIES.append(reply([]))
        r, _, _ = audit.enhance_with_claude(rule_result(text))
        assert not any(f["title"] == lower[0]["title"] for f in r["findings"]), [f["title"] for f in r["findings"]]


# ---- V5-05: an unreadable "revised" part falls back to the rule result instead of crashing
@test
def test_v505_bad_revised_falls_back_without_crashing():
    with env(AI_ENV):
        REPLIES.extend([reply([{"title": "AI finding"}], revised=None)] * 2)
        r, engine, note = audit.enhance_with_claude(rule_result())
        assert engine == "rules" and "could not be read" in note, (engine, note)
        assert r["findings"] == rule_result()["findings"]

@test
def test_v505_first_bad_then_http_error_still_falls_back():
    with env(AI_ENV):
        REPLIES.extend([reply([{"title": "AI finding"}], revised=None), 500])
        r, engine, note = audit.enhance_with_claude(rule_result())
        assert engine == "rules", (engine, note)


# ---- V5-06: say which chemicals had no safety data this time, so a missing hazard is not read as "safe"
@test
def test_v506_sds_timeout_is_named_in_a_warning():
    name = "phenylhydrazine"
    text = f"Synthesis\nProcedure\n1. Dissolve 2 g of {name} in 20 mL of water.\n2. Heat to 60 °C."
    def ner(t):
        i = t.find(name)
        return [(i, i + len(name), "Material")] if i >= 0 else []
    r = audit.analyse(text, ner)
    r = audit.apply_sds(r, {c["as_written"]: sds.not_found(c["as_written"], "time limit") for c in r["chemicals"]})
    warn = [n for n in r["notices"] if n["level"] == "warning" and name in n["text"]]
    assert warn and "audit again" in warn[0]["text"], r["notices"]

@test
def test_v506_no_warning_when_the_chemical_is_simply_not_on_pubchem():
    name = "phenylhydrazine"
    text = f"Synthesis\nProcedure\n1. Dissolve 2 g of {name} in 20 mL of water."
    def ner(t):
        i = t.find(name)
        return [(i, i + len(name), "Material")] if i >= 0 else []
    r = audit.analyse(text, ner)
    r = audit.apply_sds(r, {c["as_written"]: sds.not_found(c["as_written"], "not on PubChem") for c in r["chemicals"]})
    assert not [n for n in r["notices"] if "audit again" in n["text"]], r["notices"]


# ---- V5-07: Chinese output asks the AI for Chinese, and carries the translated steps and notices
ZH_REVISED = {"title": "稀释（安全审核版）", "sections": [{"heading": "步骤", "numbered": True, "items": [
    {"text": "将浓硫酸缓慢加入水中。", "kind": "revised", "n": 1, "was": "向浓硫酸中加水。"},
    {"text": "收集到酸性废液桶。", "kind": "revised", "n": 2, "was": "倒入水槽。"}]}]}

@test
def test_v507_chinese_prompt_and_fields():
    with env(AI_ENV):
        base = rule_result()
        zh = [{**f, "title": "中文标题" + f["id"], "detail": "中文说明", "fix": "中文建议"} for f in base["findings"]]
        REPLIES.append(reply(zh, revised=ZH_REVISED, title="稀释", steps_zh={"1": "向浓硫酸中加入水。", "2": "倒入水槽。"}))
        r, engine, note = audit.enhance_with_claude(rule_result(), lang="zh")
        prompt = REQUESTS[0]["messages"][-1]["content"]
        assert "Simplified Chinese" in prompt, prompt[:300]
        assert r["lang"] == "zh" and r["title"] == "稀释" and r["revised"]["title"].startswith("稀释")
        assert [s.get("text_zh") for s in r["steps"]] == ["向浓硫酸中加入水。", "倒入水槽。"], r["steps"]
        assert all(f["title"].startswith("中文") for f in r["findings"]), [f["title"] for f in r["findings"]]
        assert any("一" <= ch <= "鿿" for ch in note), note


# ---- V5-08: Chinese chosen but no AI key: English rule result, with the reason in Chinese
@test
def test_v508_chinese_without_key_explains_in_chinese():
    with env(None):
        r, engine, note = audit.enhance_with_claude(rule_result(), lang="zh")
        assert engine == "rules" and r.get("lang") == "en"
        assert "GEMINI_API_KEY" in note and any("一" <= ch <= "鿿" for ch in note), note


# ---- V5-09: in Chinese, restored rule findings are translated by a second, small AI call
@test
def test_v509_restored_findings_are_translated_in_chinese():
    with env(AI_ENV):
        base = rule_result()
        highs = [f for f in base["findings"] if f["severity"] == "high"]
        REPLIES.append(reply([], revised=ZH_REVISED, title="稀释"))
        REPLIES.append(json.dumps({"findings": [{"id": f["id"], "title": "译" + f["id"], "detail": "译文", "fix": "译文"} for f in highs]},
                                  ensure_ascii=False))
        r, _, _ = audit.enhance_with_claude(rule_result(), lang="zh")
        restored = [f for f in r["findings"] if f.get("source") == "rules"]
        assert restored and all(f["title"].startswith("译") for f in restored), [f["title"] for f in restored]
        extra = [s for s in r["revised"]["sections"] if any(it.get("refs") for it in s["items"]) and s["heading"] != "步骤"]
        assert extra, r["revised"]["sections"]


# ---- V5-10: the Word export follows the language and sets a Chinese font
@test
def test_v510_docx_export_in_chinese():
    from docx import Document
    data = audit.revised_to_docx(ZH_REVISED, [], lang="zh")
    doc = Document(io.BytesIO(data))
    text = "\n".join(p.text for p in doc.paragraphs)
    assert "[新增]" in text or "[修改]" in text, text
    assert "[Added]" not in text and "[Revised]" not in text, text
    rpr = doc.styles["Normal"].element.rPr
    assert rpr is not None and "eastAsia" in rpr.xml, rpr.xml if rpr is not None else None

@test
def test_v510_docx_export_in_english_is_unchanged():
    from docx import Document
    text = "\n".join(p.text for p in Document(io.BytesIO(audit.revised_to_docx(REVISED, []))).paragraphs)
    assert "[Revised]" in text, text


# ---- V5-11: the web API takes the language for text and for uploads, and answers errors in it
@test
def test_v511_web_api_language():
    from safesop_web import make_app
    with env(None):
        client = make_app(None).test_client()
        events = [json.loads(l) for l in client.post("/api/audit", json={"text": "ss", "lang": "zh"}).data.decode().splitlines() if l]
        err = next(e for e in events if e["type"] == "error")["message"]
        assert any("一" <= ch <= "鿿" for ch in err), err
        steps_done = next(e for e in events if e.get("stage") == "steps" and e.get("state") == "done")["detail"]
        assert any("一" <= ch <= "鿿" for ch in steps_done), steps_done
        data = {"file": (io.BytesIO(SOP.encode()), "sop.txt"), "lang": "zh"}
        events = [json.loads(l) for l in client.post("/api/audit", data=data, content_type="multipart/form-data").data.decode().splitlines() if l]
        res = next(e for e in events if e["type"] == "result")["result"]
        assert any("一" <= ch <= "鿿" for ch in res["engine_note"]), res["engine_note"]
        en = [json.loads(l) for l in client.post("/api/audit", json={"text": "ss"}).data.decode().splitlines() if l]
        assert next(e for e in en if e["type"] == "error")["message"].startswith("No procedure steps"), en


# ---- V5-12: Chinese Word export through the API
@test
def test_v512_web_docx_export_language():
    from safesop_web import make_app
    from docx import Document
    client = make_app(None).test_client()
    res = client.post("/api/export/docx", json={"revised": ZH_REVISED, "sds": [], "lang": "zh"})
    assert res.status_code == 200
    assert "[修改]" in "\n".join(p.text for p in Document(io.BytesIO(res.data)).paragraphs)


if __name__ == "__main__":
    failed = 0
    for t in TESTS:
        try:
            t(); print("PASS", t.__name__)
        except Exception:
            failed += 1; print("FAIL", t.__name__); traceback.print_exc(limit=2)
    print(f"{len(TESTS) - failed}/{len(TESTS)} passed")
    sys.exit(1 if failed else 0)
