"""Gemini through Google's native API (generateContent), which accepts both AIza... and the new AQ.... keys.
The OpenAI-compatible endpoint rejects AQ. keys with HTTP 400, so every AI review fell back to the rules."""
import json, os, sys, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
for k in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "SAFESOP_LLM_URL", "SAFESOP_LLM_MODEL", "SAFESOP_LLM_KEY", "SAFESOP_GEMINI_URL"):
    os.environ.pop(k, None)
import safesop_audit as audit

SEEN, REPLIES = [], []


class FakeGemini(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        SEEN.append({"path": self.path, "key": self.headers.get("x-goog-api-key"),
                     "auth": self.headers.get("authorization"), "body": body})
        status, payload = REPLIES.pop(0)
        out = json.dumps(payload).encode()
        self.send_response(status); self.send_header("content-type", "application/json"); self.end_headers()
        self.wfile.write(out)


SERVER = HTTPServer(("127.0.0.1", 0), FakeGemini)
threading.Thread(target=SERVER.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{SERVER.server_port}/v1beta"

passed = failed = 0


def check(name, cond, detail=""):
    global passed, failed
    if cond:
        passed += 1
    else:
        failed += 1
        print("FAIL", name, detail)


def answer(text):
    return 200, {"candidates": [{"content": {"parts": [{"text": text}]}}]}


AQ_KEY = "AQ.Ab8RNtestkey_0123456789"
os.environ.update(GEMINI_API_KEY=AQ_KEY, SAFESOP_GEMINI_URL=BASE)
try:
    cfg = audit._llm_config()
    check("an AQ. key uses the native Gemini API", cfg["kind"] == "gemini", cfg)
    check("the default model is still gemini-3.8-flash", cfg["model"] == "gemini-3.8-flash", cfg)

    SEEN.clear(); REPLIES[:] = [answer('{"ok": 1}')]
    got = audit._call_llm(cfg, "hello", 5)
    req = SEEN[0]
    check("calls models/<model>:generateContent", req["path"] == "/v1beta/models/gemini-3.8-flash:generateContent", req["path"])
    check("sends the key in x-goog-api-key, not as a Bearer token", req["key"] == AQ_KEY and not req["auth"], req)
    check("the key is not in the URL", AQ_KEY not in req["path"])
    check("the prompt is sent as user text", req["body"]["contents"][0]["parts"][0]["text"] == "hello", req["body"])
    gen = req["body"]["generationConfig"]
    check("temperature 0 and JSON replies", gen["temperature"] == 0 and gen["responseMimeType"] == "application/json", gen)
    check("the reply text is returned", got == '{"ok": 1}', got)

    # a reply in several parts, with a thought part that must be skipped
    SEEN.clear(); REPLIES[:] = [(200, {"candidates": [{"content": {"parts": [
        {"text": "thinking...", "thought": True}, {"text": '{"a": '}, {"text": '2}'}]}}]})]
    check("parts are joined, thoughts skipped", audit._call_llm(cfg, "x", 5) == '{"a": 2}')

    # JSON mode refused: ask again without it
    cfg2 = audit._llm_config()
    SEEN.clear(); REPLIES[:] = [(400, {"error": {"code": 400, "message": "responseMimeType not supported", "status": "INVALID_ARGUMENT"}}),
                                answer('{"b": 3}')]
    got = audit._call_llm(cfg2, "x", 5)
    check("400 without a key problem retries without JSON mode", got == '{"b": 3}' and "responseMimeType" not in SEEN[1]["body"]["generationConfig"], SEEN)

    # a wrong key answers 400 API_KEY_INVALID: report it as a rejected key, not a generic HTTP 400
    cfg3 = audit._llm_config()
    bad = (400, {"error": {"code": 400, "message": "API key not valid. Please pass a valid API key.", "status": "INVALID_ARGUMENT",
                           "details": [{"reason": "API_KEY_INVALID"}]}})
    REPLIES[:] = [bad, bad, bad]
    value, reason = audit._ask_json(cfg3, "x", 5, 0, lambda d: d)
    check("an invalid key is reported as rejected", value is None and reason == "the API key was rejected", reason)

    # blocked reply (no candidates): an error, not a crash
    cfg4 = audit._llm_config()
    REPLIES[:] = [(200, {"promptFeedback": {"blockReason": "SAFETY"}})] * 3
    value, reason = audit._ask_json(cfg4, "x", 5, 0, lambda d: d)
    check("a reply with no candidates is handled", value is None and reason, reason)

    # status shown before an audit
    os.environ.pop("SAFESOP_GEMINI_URL")
    st = audit.ai_status()
    check("status names Gemini on Google's host", "Gemini" in st["provider"] and st["host"] == "generativelanguage.googleapis.com", st)
    check("status never contains the key", AQ_KEY not in json.dumps(st))

    # an explicit OpenAI-compatible URL still wins (Groq, Ollama, the old route)
    os.environ.update(SAFESOP_LLM_URL="http://127.0.0.1:1/v1", SAFESOP_LLM_MODEL="m")
    check("SAFESOP_LLM_URL still selects the OpenAI-compatible route", audit._llm_config()["kind"] == "openai")
finally:
    for k in ("GEMINI_API_KEY", "SAFESOP_GEMINI_URL", "SAFESOP_LLM_URL", "SAFESOP_LLM_MODEL"):
        os.environ.pop(k, None)
    SERVER.shutdown()

print(f"{passed}/{passed + failed} passed")
sys.exit(1 if failed else 0)
