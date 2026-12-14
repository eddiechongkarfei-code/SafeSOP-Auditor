"""Flask routes for the SafeSOP Auditor app. `make_app(ner)` takes the NER function from app.py."""

import json
import os
import re
from urllib.parse import quote
from pathlib import Path

from flask import Flask, Response, jsonify, request, send_file, stream_with_context

import safesop_audit as audit
import safesop_links as safety_links
import safesop_sds

STATIC = Path(__file__).resolve().parent / "static"
MAX_TEXT = audit.MAX_INPUT_CHARS     # /api/extract is the old tagging endpoint; same limit as /api/audit

# Chinese wording for the messages the server writes itself (the report body is written by the AI review)
ZH_ERRORS = [
    (r"^Upload a \.txt", "请上传 .txt、.md、.docx 或 .pdf 文件。"),
    (r"^This \.docx file could not be opened", "这个 .docx 文件打不开。请用 Word 重新保存后再试。"),
    (r"^Reading PDF files needs", "读取 PDF 需要 pypdf 库：请运行 pip install pypdf。"),
    (r"^This PDF could not be read", "这个 PDF 无法读取。如果是扫描件，请直接粘贴文字。"),
    (r"^This PDF has no selectable text", "这个 PDF 里没有可选中的文字（可能是扫描件），请直接粘贴文字。"),
    (r"^The SOP is empty", "SOP 是空的。请粘贴实验步骤，或上传有文字内容的文件。"),
    (r"^This file has ([\d,]+) characters of text\. Keep it under ([\d,]+)",
     "这个文件有 {0} 个字符，请控制在 {1} 个以内，或只粘贴其中一个实验的试剂和实验步骤部分（没有找到“实验一”“Experiment 1”这类标题，无法自动拆分）。"),
    (r"^Experiment (\d+) is not in this file", "文件里没有第 {0} 个实验，请重新选择。"),
    (r"^No procedure steps were found", "没有找到实验步骤。请确认内容是在描述实验室里的操作步骤。"),
]


def zh_error(message):
    for pattern, zh in ZH_ERRORS:
        m = re.search(pattern, message)
        if m:
            return zh.format(*m.groups())
    return message


def stage_detail(lang, key, **v):
    zh = {
        "read": "从 {filename} 读取了 {chars:,} 个字符",
        "steps": "{n} 个步骤（{where}）",
        "identify": "{chem} 种化学品，{equip} 种仪器，{cond} 个反应条件",
        "sds": "查到 {found}/{total} 种",
        "check": "{n} 个问题",
        "draft": "{n} 个部分",
    }
    en = {
        "read": "{chars:,} characters from {filename}",
        "steps": "{n} steps {where}",
        "identify": "{chem} chemicals, {equip} equipment, {cond} conditions",
        "sds": "{found} of {total} found",
        "check": "{n} issues",
        "draft": "{n} sections",
    }
    return (zh if lang == "zh" else en)[key].format(**v)


def scrub(value):
    """Remove API keys from anything sent to the browser or written to a log, wherever they turn up."""
    keys = [os.environ.get(k) for k in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "SAFESOP_LLM_KEY")]
    keys = [k for k in keys if k and len(k) >= 8]
    if not keys:
        return value
    if isinstance(value, str):
        for k in keys:
            value = value.replace(k, "***")
        return value
    if isinstance(value, dict):
        return {a: scrub(b) for a, b in value.items()}
    if isinstance(value, list):
        return [scrub(x) for x in value]
    return value


def make_app(ner):
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024

    @app.get("/")
    def index():
        return send_file(STATIC / "index.html")

    @app.errorhandler(413)
    def too_large(_error):
        return jsonify(error="The file is larger than 10 MB. Upload a smaller file or paste the text. / 文件超过 10 MB，请上传更小的文件或直接粘贴文字。"), 413

    @app.post("/api/audit")
    def run_audit():
        """Streams newline-delimited JSON: stage events, then one result (or error) event."""
        upload = request.files.get("file")
        if upload is not None:
            filename, data, text = upload.filename, upload.read(), None
            lang = request.form.get("lang", "en")
            local_only = request.form.get("local_only") in ("1", "true", "yes")
            section = request.form.get("section")
        else:
            body = request.get_json(silent=True) or {}
            filename, data, text = None, None, body.get("text")
            lang = body.get("lang", "en")
            local_only = body.get("local_only") in (True, 1, "1", "true")
            section = body.get("section")
        lang = "zh" if lang == "zh" else "en"
        try:
            section = int(section) if section not in (None, "") else None
        except (TypeError, ValueError):
            section = None

        def events():
            def send(**event):
                return json.dumps(event, ensure_ascii=False) + "\n"
            try:
                source, notices = text, []
                if filename is not None:
                    yield send(type="stage", stage="read", state="running")
                    source, notices = audit.read_upload_with_notes(filename, data)
                    yield send(type="stage", stage="read", state="done", detail=stage_detail(lang, "read", chars=len(source), filename=filename))
                if not isinstance(source, str) or not source.strip():
                    raise audit.SOPError("The SOP is empty. Paste the procedure or upload a file with text in it.")
                # v12: a whole manual: list its experiments and let the user pick one, instead of refusing it
                experiments = audit.find_experiments(source)
                if section is not None:
                    pick = next((e for e in experiments if e["i"] == section), None)
                    if pick is None:
                        raise audit.SOPError(f"Experiment {section + 1} is not in this file. Choose again.")
                    source = source[pick["start"]:pick["end"]]
                    notices = notices + [{"level": "info", "kind": "section", "text":
                                          (f"只审核了手册中的一个实验：{pick['title']}（共 {len(experiments)} 个）。" if lang == "zh" else
                                           f"Only one experiment of the manual was reviewed: {pick['title']} "
                                           f"(of {len(experiments)}).")}]
                elif audit.needs_experiment_choice(source, experiments):
                    yield send(type="choose", chars=len(source),
                               experiments=[{"i": e["i"], "title": e["title"], "chars": e["chars"]} for e in experiments])
                    return

                yield send(type="stage", stage="steps", state="running")
                parsed = audit.parse_sop(source, filename)
                if lang == "zh":
                    where = "来自“实验步骤”部分" if parsed["found_procedure_heading"] else "来自正文"
                else:
                    where = "from the Procedure section" if parsed["found_procedure_heading"] else "from the main text"
                yield send(type="stage", stage="steps", state="done", detail=stage_detail(lang, "steps", n=len(parsed["steps"]), where=where))

                yield send(type="stage", stage="identify", state="running")
                result = audit.analyse(source, ner, filename=filename, notices=notices)
                n_cond = sum(len(s["conditions"]) for s in result["steps"])
                yield send(type="stage", stage="identify", state="done",
                           detail=stage_detail(lang, "identify", chem=len(result["chemicals"]), equip=len(result["equipment"]), cond=n_cond))

                yield send(type="stage", stage="sds", state="running")
                names = [audit.sds_key(c) for c in result["chemicals"]]
                try:
                    records = safesop_sds.lookup_many(names)
                except Exception:
                    app.logger.exception("SDS lookup failed")
                    records = {}
                result = audit.apply_sds(result, records)
                found = sum(1 for r in result["sds"] if r.get("found"))
                yield send(type="stage", stage="sds", state="done", detail=stage_detail(lang, "sds", found=found, total=len(names)))

                yield send(type="stage", stage="check", state="running")
                result, engine, note = audit.enhance_with_claude(result, lang=lang, local_only=local_only)
                result["engine"] = "rules" if engine == "rules" else "ai"
                result["findings"] = safety_links.attach(
                    [{k: v for k, v in f.items() if k != "rewrite"} for f in result["findings"]])
                if engine == "rules":
                    result["engine_label"] = "规则检查" if lang == "zh" else "Rule-based check"
                else:
                    result["engine_label"] = engine.replace(" review", " 审核") if lang == "zh" else engine
                result["engine_note"] = note
                yield send(type="stage", stage="check", state="done", detail=stage_detail(lang, "check", n=len(result["findings"])))
                yield send(type="stage", stage="draft", state="done", detail=stage_detail(lang, "draft", n=len(result["revised"]["sections"])))
                result.pop("working_text", None)
                yield send(type="result", result=scrub(result))
            except audit.SOPError as e:
                yield send(type="error", message=scrub(zh_error(str(e)) if lang == "zh" else str(e)))
            except Exception as e:  # keep the stream readable for the UI
                app.logger.exception("Audit failed")
                yield send(type="error", message=(f"审核意外中断（{type(e).__name__}）。请查看运行程序的窗口或 safesop.log。" if lang == "zh" else
                                                  f"The audit stopped unexpectedly ({type(e).__name__}). Check the terminal running the app."))

        return Response(stream_with_context(events()), mimetype="application/x-ndjson",
                        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.post("/api/export/docx")
    def export_docx():
        body = request.get_json(silent=True) or {}
        revised = body.get("revised")
        sds = [r for r in (body.get("sds") or []) if isinstance(r, dict)][:60]
        if not isinstance(revised, dict) or not revised.get("sections"):
            return jsonify(error="Nothing to export yet. Run an audit first."), 400
        try:
            data = audit.revised_to_docx(revised, sds, lang="zh" if body.get("lang") == "zh" else "en")
        except ImportError:
            return jsonify(error="Word export needs the python-docx package: run `pip install python-docx`."), 501
        name = audit.file_stem(revised.get("title", "SOP"))
        if not re.search(r"[A-Za-z]{3}|[\u4e00-\u9fff]{2}", name):
            name = "SOP safety-reviewed"
        # Old browsers read only the plain filename: give them a readable English name, not what is left of a Chinese
        # title once its characters are dropped. Others read filename*, which keeps the full title.
        ascii_name = name if name.isascii() else "SOP-safety-reviewed"
        return Response(data, mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        headers={"Content-Disposition": "attachment; filename=\"%s.docx\"; filename*=UTF-8''%s.docx" % (
                            ascii_name, quote(name))})

    @app.get("/api/status")
    def status():
        """Which AI service an audit would use and what it would send (shown next to the audit button)."""
        return jsonify(ai=audit.ai_status())

    @app.post("/api/preview")
    def preview():
        """The text SafeSOP reads from a file, before any audit: so a user can see what was read and what was not."""
        upload = request.files.get("file")
        try:
            if upload is not None:
                filename, data = upload.filename, upload.read()
                text, notices = audit.read_upload_with_notes(filename, data)
                pages = audit.pdf_page_stats(data) if (filename or "").lower().endswith(".pdf") else []
            else:
                body = request.get_json(silent=True) or {}
                filename, text, notices, pages = None, body.get("text") or "", [], []
            parsed = audit.parse_sop(text, filename)
        except audit.SOPError as e:
            return jsonify(error=str(e)), 400
        step_chars = sum(len(s["text"]) for s in parsed["steps"])
        return jsonify(
            text=text[:audit.MAX_INPUT_CHARS], chars=len(text), too_long=len(text) > audit.MAX_INPUT_CHARS,
            limit=audit.MAX_INPUT_CHARS, procedure_limit=audit.MAX_PROCEDURE_CHARS,
            title=parsed["title"], steps=[{"n": s["n"], "text": s["text"]} for s in parsed["steps"]], step_chars=step_chars,
            found_procedure_heading=parsed["found_procedure_heading"],
            pages=[{"page": n, "chars": c} for n, c in pages], low_pages=[n for n, c in pages if c < 80],
            notices=notices + parsed["notices"], ai=audit.ai_status(),
            experiments=[{"i": e["i"], "title": e["title"], "chars": e["chars"]} for e in audit.find_experiments(text)])

    @app.post("/api/extract")
    def extract():
        """The original entity endpoint, kept for compatibility."""
        data = request.get_json(silent=True)
        text = data.get("text") if isinstance(data, dict) else None
        if not isinstance(text, str) or not text.strip():
            return jsonify(error="Enter an English lab procedure first."), 400
        if len(text) > MAX_TEXT:
            return jsonify(error=f"Enter at most {MAX_TEXT} characters."), 400
        return jsonify(entities=[{"text": text[s:e], "label": l, "start": s, "end": e} for s, e, l in ner(text)])

    return app
