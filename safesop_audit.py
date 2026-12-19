"""SafeSOP audit pipeline: read an SOP, find its procedure, split it into steps, find chemicals,
equipment and conditions, check five safety areas and draft a safer SOP.

The NER model (passed in as `ner`) marks materials, operations and equipment. Everything
else here is rule-based, so the audit also works offline. When an API key is set,
`enhance_with_claude` asks an AI model (Claude, or free Gemini via GEMINI_API_KEY) to review the
rule-based draft and returns its version, falling back to the rules if anything goes wrong.

A course handout is more than its procedure: an introduction, a materials list, questions and a
data sheet. Only the procedure becomes steps; the materials and safety sections are read for
chemicals and precautions; the introduction and questions are ignored, so a chemical named in
the theory or a "boiling point" in the data table does not count as something the student does.
"""

import io
import json
import logging
import os
import re
from collections import Counter
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from xml.etree import ElementTree

import safesop_names

MAX_INPUT_CHARS = 60000        # whole file or paste
MAX_PROCEDURE_CHARS = 15000    # the part that becomes steps
NER_CHUNK = 1800
LOW_TEXT_PER_PAGE = 500        # a PDF page with less readable text than this may be images

CATEGORIES = {
    "ppe": "Protective equipment",
    "ventilation": "Ventilation",
    "sequence": "Step order",
    "waste": "Waste disposal",
    "emergency": "Emergency information",
}
SEVERITIES = ("high", "medium", "low")


# --------------------------------------------------------------------------- reading files

class SOPError(ValueError):
    """A problem the user can fix (bad file, empty text)."""


def read_upload(filename, data):
    return read_upload_with_notes(filename, data)[0]


def read_upload_with_notes(filename, data):
    """Return (text, notices) for an uploaded file."""
    name = (filename or "").lower()
    if name.endswith((".txt", ".md", ".markdown")):
        for enc in ("utf-8-sig", "gb18030", "latin-1"):
            try:
                return data.decode(enc), []
            except UnicodeDecodeError:
                continue
    if name.endswith(".docx"):
        return _read_docx(data), []
    if name.endswith(".pdf"):
        return _read_pdf(data)
    raise SOPError("Upload a .txt, .md, .docx or .pdf file.")


def _read_docx(data):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            xml = z.read("word/document.xml")
    except (zipfile.BadZipFile, KeyError):
        raise SOPError("This .docx file could not be opened. Save it again from Word and retry.")
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    root = ElementTree.fromstring(xml)
    body = root.find(ns + "body")
    lines = []

    def para(p):
        text = "".join(t.text or "" for t in p.iter(ns + "t"))
        style = p.find(f"{ns}pPr/{ns}pStyle")
        style_name = (style.get(f"{ns}val") or "") if style is not None else ""
        numbered = p.find(f"{ns}pPr/{ns}numPr") is not None or "list" in style_name.lower()
        if text.strip():
            lines.append(("- " if numbered else "") + text.strip())

    # Paragraphs and tables in document order, so a table of steps stays where it is and its rows are not mixed up.
    for child in (body if body is not None else root.iter(ns + "p")):
        if child.tag == ns + "p":
            para(child)
        elif child.tag == ns + "tbl":
            lines += _docx_table_lines(child, ns)
        elif child.tag == ns + "sdt":                       # content controls wrap ordinary paragraphs
            for p in child.iter(ns + "p"):
                para(p)
    return "\n".join(lines)


_STEP_HEADER = re.compile(r"^(?:step|no\.?|#|序号|步骤|编号)$", re.I)
_OPERATION_HEADER = re.compile(r"^(?:operation|procedure|action|instruction|description|method|操作|内容|操作步骤|实验步骤|步骤内容)s?$", re.I)
_NOTE_HEADER = re.compile(r"^(?:notes?|remarks?|comments?|hazards?|safety(?: notes?)?|precautions?|cautions?|备注|注意(?:事项)?|说明|安全提示)$", re.I)


def _docx_table_lines(tbl, ns):
    """Lines for a Word table. A table of steps (a Step / Operation / Notes header, or numbers in the first column)
    becomes numbered lines with the notes in brackets; any other table becomes one line per row."""
    rows = []
    for tr in tbl.iter(ns + "tr"):
        cells = []
        for tc in tr.findall(ns + "tc"):
            texts = ["".join(t.text or "" for t in p.iter(ns + "t")).strip() for p in tc.iter(ns + "p")]
            cells.append(" ".join(t for t in texts if t))
        if any(cells):
            rows.append(cells)
    if not rows:
        return []
    header = [c.strip().rstrip(":：") for c in rows[0]]
    step_col = next((i for i, h in enumerate(header) if _STEP_HEADER.match(h)), None)
    op_col = next((i for i, h in enumerate(header) if _OPERATION_HEADER.match(h)), None)
    note_cols = [i for i, h in enumerate(header) if _NOTE_HEADER.match(h)]
    has_header = step_col is not None or op_col is not None
    data = rows[1:] if has_header else rows
    first_numeric = sum(bool(re.fullmatch(r"\(?\d{1,2}[.)]?\)?", (r[0] if r else "").strip())) for r in data)
    if not has_header and first_numeric >= max(2, len(data) * 0.6):
        step_col, op_col = 0, 1 if max(len(r) for r in data) > 1 else 0
        note_cols = list(range(2, max(len(r) for r in data)))
    if op_col is None and step_col is not None:
        op_col = step_col + 1
    if op_col is None:                                       # not a table of steps: keep each row together
        return [" | ".join(c for c in r if c) for r in rows]
    out = []
    for i, r in enumerate(data, 1):
        cell = lambda k: r[k].strip() if k is not None and k < len(r) else ""
        op = cell(op_col)
        if not op:
            continue
        num = re.sub(r"\D", "", cell(step_col)) if step_col is not None else ""
        notes = "; ".join(cell(k) for k in note_cols if cell(k))
        line = f"{num or i}. {op}"
        if notes:
            line = line.rstrip() + ("" if line.rstrip().endswith((".", "。")) else ".") + f" (Note: {notes})"
        out.append(line)
    return out


_PAGE_NUMBER = re.compile(r"^\s*(?:page\s*)?\d{1,3}(?:\s*(?:of|/)\s*\d{1,3})?\s*$|^\s*-\s*\d{1,3}\s*-\s*$", re.I)


def _read_pdf(data):
    try:
        from pypdf import PdfReader
    except ImportError:
        raise SOPError("Reading PDF files needs the pypdf package: run `pip install pypdf`.")
    logging.getLogger("pypdf").setLevel(logging.ERROR)      # "incorrect startxref pointer" and the like are not the user's concern
    try:
        reader = PdfReader(io.BytesIO(data))
        pages = [(page.extract_text() or "") for page in reader.pages]
    except Exception:
        raise SOPError("This PDF could not be read. If it is a scanned image, paste the text instead.")
    if not "".join(pages).strip():
        raise SOPError("This PDF has no selectable text (it may be a scan). Paste the text instead: on Windows, open the page "
                       "as a picture and use the Snipping Tool's “Text actions” (or Microsoft Lens on a phone) to copy its text.")
    raw_chars = [len(p.strip()) for p in pages]
    pages = _strip_running_heads(pages)
    text = "\n".join(pages)
    notices = []
    per_page = len(text.strip()) / max(1, len(pages))
    low = [i + 1 for i, n in enumerate(raw_chars) if n < 80]
    if per_page < LOW_TEXT_PER_PAGE:
        notices.append({"level": "warning", "text":
                        f"Only about {int(per_page)} characters per page could be read from this PDF. Parts of it may be "
                        "pictures or slides, so text can be missing: compare the steps with the original, or paste the text."})
    elif low and len(low) < len(pages):
        notices.append({"level": "warning", "text":
                        f"Page{'s' if len(low) > 1 else ''} {_ranges(low)} of this PDF had little or no readable text "
                        "(perhaps scanned pictures), so anything printed there was not reviewed."})
    return text, notices


def _ranges(nums):
    """[1, 2, 3, 5] -> '1–3, 5'."""
    out, start = [], None
    nums = sorted(set(nums))
    for i, n in enumerate(nums):
        if start is None:
            start = n
        if i + 1 == len(nums) or nums[i + 1] != n + 1:
            out.append(str(start) if start == n else f"{start}–{n}")
            start = None
    return ", ".join(out)


def pdf_page_stats(data):
    """[(page number, characters of text)] for a PDF, for the text preview. Empty when it cannot be read."""
    try:
        from pypdf import PdfReader
        logging.getLogger("pypdf").setLevel(logging.ERROR)
        return [(i + 1, len((p.extract_text() or "").strip())) for i, p in enumerate(PdfReader(io.BytesIO(data)).pages)]
    except Exception:
        return []


def _strip_running_heads(pages):
    """Drop page numbers and lines repeated at the top or bottom of most pages (running headers and footers)."""
    edges = {}
    for page in pages:
        lines = [l.strip() for l in page.splitlines() if l.strip()]
        for l in set(lines[:3] + lines[-3:]):
            edges[l] = edges.get(l, 0) + 1
    repeated = {l for l, n in edges.items() if len(pages) >= 2 and n >= max(2, len(pages) * 0.5)}
    out = []
    for page in pages:
        lines = [l for l in page.splitlines()]
        kept = []
        nonblank = [i for i, l in enumerate(lines) if l.strip()]
        edge_idx = set(nonblank[:2] + nonblank[-2:])
        for i, l in enumerate(lines):
            if l.strip() in repeated:
                continue
            if i in edge_idx and _PAGE_NUMBER.match(l):
                continue
            kept.append(l)
        out.append("\n".join(kept))
    return out


# --------------------------------------------------------------------------- finding the procedure

_HEAD_PREFIX = (r"^\s*(?:(?:part|section)\s+[a-z0-9]{1,3}\s*[:.\-–]?\s*|[ivx]{1,4}[.)]\s*|[a-h][.)]\s+|\d{1,2}(?:\.\d{1,2})*[.)]?\s+|"
                r"[一二三四五六七八九十]{1,3}\s*[、.．]\s*|[（(]\s*[一二三四五六七八九十\d]{1,3}\s*[)）]\s*|\d{1,2}\s*、\s*)?")
_HEADING_KINDS = [
    ("intro", r"introductions?|background|theory|theoretical background|principles?|objectives?|aims?|purpose|"
              r"overview|learning outcomes?|pre-?lab(?: reading| notes)?|summary|abstract|scope|purpose and scope|scope and purpose|"
              r"responsibilit(?:y|ies)|definitions?|实验目的(?:(?:与|和|及)要求)?|目的|实验原理|原理|引言|背景|前言"),
    ("materials", r"materials?(?: and (?:methods|apparatus|equipment|reagents|chemicals))?|reagents?(?: and (?:apparatus|equipment|materials|solutions))?|"
                  r"chemicals?(?: (?:required|needed|used))?|apparatus(?: and (?:materials|reagents|chemicals|equipment))?|"
                  r"equipment(?: and (?:materials|reagents|chemicals))?|requirements|glassware|solutions? (?:required|needed)|"
                  r"reagents?,? (?:materials )?and equipment|实验试剂|实验仪器|主要试剂|试剂(?:与|和|及)仪器|仪器(?:与|和|及)试剂|"
                  r"仪器(?:与|和|及)?药品|试剂|仪器|药品|实验材料|材料|实验用品"),
    ("procedure", r"(?:experimental |general |detailed |lab(?:oratory)? )?procedures?|methods?|methodology|experimentals?(?: section| part| work| details)?|"
                  r"steps|instructions|protocol|operating procedure|work instructions?|实验步骤|操作步骤|实验内容|实验方法|实验过程|"
                  r"操作方法|操作规程|步骤"),
    ("safety", r"safety(?: notes?| precautions?| information| considerations?| and hazards| first)?|precautions?|hazards?(?: and (?:precautions|safety))?|"
               r"cautions?|warnings?|risk assessment|health and safety|emergenc(?:y|ies)(?: procedures?| response| actions?| measures)?|"
               r"first aid|spills?(?: response)?|personal protective equipment|ppe|注意事项|安全(?:须知|注意事项|提示|措施)?|实验安全|"
               r"应急(?:处理|措施)?|急救"),
    ("waste", r"waste(?: disposal| management| handling)?|disposal|clean[- ]?up|废液处理|废弃物(?:处理)?|废物处理|三废处理|废液回收"),
    ("after", r"(?:post[- ]?lab |pre[- ]?lab |discussion |review |study |additional )?questions?|data(?: sheets?| tables?| and results| analysis|"
              r" treatment| collection| recording)?|results?(?: and discussion| and calculations)?|discussion|calculations?|report(?: sheet| form)?|"
              r"references?|bibliography|appendix|observations?(?: and results)?|conclusions?|treatment of data|lab report|assignments?|exercises?|"
              r"sampling(?: and analysis)?|quality control|records?|思考题|数据处理|数据记录|实验结果|结果(?:与|和)讨论|讨论|参考文献|实验记录|实验报告"),
]
_HEADINGS = [(kind, re.compile(_HEAD_PREFIX + r"(?:" + words + r")\s*[:.\-–：]?\s*$", re.I)) for kind, words in _HEADING_KINDS]
_INLINE_HEADINGS = [(kind, re.compile(r"^\s*(?:" + words + r")\s*(?::\s+|：\s*)(\S.*)$", re.I)) for kind, words in _HEADING_KINDS]

# A number that starts a step: "3.", "3)", "(3)", "3、", "第3步", and outline numbers "4.1" / "4.1.2" (not "2.5 g").
_NOT_A_UNIT = (r"(?!(?:[mµu]?[lLgM]|mg|kg|mol|mmol|ml|%|°|℃|cm|mm|nm|h|hrs?|hours?|min|mins|minutes?|s|sec|seconds?|days?|equiv|"
               r"times|parts?|drops?|x)\b)")
_NUMBERED = re.compile(r"^\s*(?:step\s*)?(\d{1,3})\s*[.)、:．）](?:\s+(?=\S)|(?=[A-Z(\[\u4e00-\u9fff]))"     # v12: steps 100+
                       r"|^\s*[(（]\s*(\d{1,3})\s*[)）]\s*(?=\S)"
                       r"|^\s*(?:step\s*)?(\d{1,2}\.\d{1,2}(?:\.\d{1,2})?)\.?\s+" + _NOT_A_UNIT + r"(?=[^\d\s])"
                       r"|^\s*第\s*(\d{1,3})\s*步\s*[:：、.．]?\s*", re.I)
_NUMBERED_MULTI = re.compile(r"^\s*(?:step\s*)?\d{1,2}\.\d{1,2}(?:\.\d{1,2})?\.?\s+" + _NOT_A_UNIT + r"(?=[^\d\s])", re.I)
_BARE_NUMBER = re.compile(r"^\s*(\d{1,3})\s+(?=[A-Z\u4e00-\u9fff])")       # "4 Heat the mixture" in a numbered list
_FULLWIDTH = str.maketrans("０１２３４５６７８９．", "0123456789.")


def _num_label(m):
    """'3', '4.1' or '4.1.2' from a _NUMBERED match."""
    return next(g for g in m.groups() if g)


# Section titles of outline-numbered SOPs ("5. Sampling and analysis"), by the words they contain
_KEYWORD_KINDS = [
    ("safety", re.compile(r"emergenc|first aid|spill|safety|hazard|precaution|\bppe\b|protective|安全|应急|急救|注意", re.I)),
    ("waste", re.compile(r"waste|disposal|废", re.I)),
    ("procedure", re.compile(r"procedure|method|operation|instructions?|protocol|步骤|操作|方法", re.I)),
    ("materials", re.compile(r"reagent|material|chemical|equipment|apparatus|试剂|仪器|药品|材料", re.I)),
    ("intro", re.compile(r"purpose|scope|objective|introduction|background|responsibilit|definition|目的|原理|范围", re.I)),
    ("after", re.compile(r"sampling|analys|result|record|calculation|reference|question|quality|数据|结果|记录|讨论", re.I)),
]


def _outline_heading(line, tops):
    """In an outline-numbered SOP, a short '5. Sampling and analysis' line is a section title, not a step.
    `tops` holds the numbers that have x.y lines under them."""
    m = re.match(r"^\s*(\d{1,2})\s*[.)、．]?\s+(\S.{0,58})$", line)
    if not m or _NUMBERED_MULTI.match(line):
        return None
    text = m.group(2).strip()
    if text.endswith((".", "。", ";", "；", ":")) or len(text.split()) > 8:
        return None
    kind = next((k for k, pat in _KEYWORD_KINDS if pat.search(text)), None)
    if kind or int(m.group(1)) in tops:
        return kind or "other"
    return None
_BULLET = re.compile(r"^\s*(?:[-*•·▪◦●○■□➢►\uf0b7\uf0a7\uf0d8\uf076\uf0fc]|[a-h][.)]|\([a-h]\)|[ivx]{1,4}[.)])\s+", re.I)
_PART = re.compile(r"^\s*(?:part|section|stage)\s+[a-z0-9]{1,3}\b", re.I)
_SUBHEAD = re.compile(r"^\s*[IVX]{1,4}[.)]\s+[^.;]{1,50}$")          # "II. Volumetric flask"
_SENTENCE_END = re.compile(r"(?<=[.!?;])\s+(?=[A-Z(])|(?<=[。！？；])\s*(?=\S)")      # v13: Chinese full stops too
_BLANK_FORM = re.compile(r"_{3,}|\.{5,}")
_EXPERIMENT_TITLE = re.compile(r"^(?:experiment|expt?\.?|lab(?:oratory)?(?: exercise| session)?|practical|activity)\s*(?:no\.?\s*)?[\dIVX]+\b", re.I)


def _heading_kind(line):
    for kind, pat in _HEADINGS:
        if len(line) <= 70 and pat.match(line):
            return kind, None
    if not _NUMBERED.match(line):
        for kind, pat in _INLINE_HEADINGS:
            m = pat.match(line)
            if m:
                return kind, m.group(1)
    return None, None


# Lines web pages and exported handouts add before the text: "Source: https://...", "Difficulty: Low", a bare URL
_META_LINE = re.compile(r"^\s*(?:source|url|link|difficulty|level|retrieved(?: from)?|accessed(?: on)?|licen[cs]e|author|authors|"
                        r"contributors?|attribution|downloaded)\s*[:：]|^\s*(?:https?://|www\.)\S+\s*$", re.I)
_CAPTION = re.compile(r"^(?:figure|fig\.|table|scheme)\s*\d+(?:\.\d+)*\s*[.:]\s+\S.{0,90}$", re.I)
# A caption sentence inside a step: "... into the flask. Figure 2.3. Extraction apparatus used in this experiment. Add ..."
_INLINE_CAPTION = re.compile(r"(?:(?<=^)|(?<=[.!?。]))\s*(?:figure|fig\.|scheme|图)\s*\d+(?:[.\-]\d+)*\s*[.:：]\s+[A-Z\u4e00-\u9fff][^.!?。]{0,120}[.。]?(?=\s|$)", re.I)


def _join_wrapped(lines):
    """Undo PDF hyphenation: 'evapo-' + 'rate' -> 'evaporate'. Drop figure and table captions printed on a line of their own."""
    out = []
    for line in lines:
        if _CAPTION.match(line) and not line.rstrip().endswith((".", "!", "?")) and len(line.split()) <= 12:
            continue
        if out and out[-1].endswith("-") and line[:1].islower() and not out[-1].endswith(" -"):
            out[-1] = out[-1][:-1] + line
        else:
            out.append(line)
    return out


_ELEMENTS = r"(?:[A-Z][a-z]?\d*)"
_SPLIT_SUBSCRIPT = re.compile(r"\b(" + _ELEMENTS + r"+)\s+(\d{1,2})(?=" + _ELEMENTS + r"+\b)")      # "Na 2CO3" -> "Na2CO3"
_UNIT_AFTER = r"\s*(?:[mµu]?[lLgM]\b|mol|mmol|%|°|ppm|cm|mm|nm|min|s\b|h\b|x\b|times|drops?|hours?|minutes?|seconds?|parts?|equiv)"
_TRAILING_SUBSCRIPT = re.compile(r"\b(" + _ELEMENTS + r"+O)\s+(\d)\b(?![.,]\d)(?!" + _UNIT_AFTER + r")")   # "KMnO 4" -> "KMnO4"


_COMMON_LAB_WORDS = set("""concentration determination preparation solution solutions titration standardisation standardization
precipitate precipitation temperature procedure experiment measurement absorbance calibration dilution dissolution
evaporation filtration distillation extraction crystallisation crystallization recrystallisation recrystallization
indicator equivalence endpoint volumetric gravimetric analytical relative atomic molecular reaction reactions
apparatus approximately accurately conical graduated cylinder burette pipette thermometer hydrochloride
""".split())


_SHORT_WORDS = set("""a an in on at to of is it as be by or if no so up we us he me my do go am the and for are can all any may not
per set use add one two its our out off own was has had but nor yet you how way part long cool dry wet hot ice end top""".split())


def _repair_line(line, vocab=None):
    """Undo PDF text-layer damage: subscripts split off formulas (Na 2CO3, KMnO 4) and chemical words cut in two
    (sul phuric)."""
    line = _SPLIT_SUBSCRIPT.sub(r"\1\2", line)
    line = _TRAILING_SUBSCRIPT.sub(r"\1\2", line)

    def join(m):
        a, b = m.group(1), m.group(2)
        whole = (a + b).lower()
        if (whole in _KB_WORDS or whole in _COMMON_LAB_WORDS) and a.lower() not in _KB_WORDS and b.lower() not in _KB_WORDS \
                and a.lower() not in _COMMON_LAB_WORDS and b.lower() not in _COMMON_LAB_WORDS:
            return a + b
        # "Mos t", "D iscard", "a nd": the joined word is used elsewhere in the document and one half is not a word
        if vocab and len(a) <= 4 and vocab.get(whole, 0) >= 1:
            def word(x):
                return x.lower() in _SHORT_WORDS or vocab.get(x.lower(), 0) >= 2
            if not (word(a) and word(b)):
                return a + b
        return m.group(0)
    # pairs overlap ("Measure concentr ation"), so walk the words one at a time
    parts = re.split(r"(\s+)", line)
    i = 0
    while i + 2 < len(parts):
        a, b = parts[i], parts[i + 2]
        if re.fullmatch(r"[A-Za-z]{1,}", a) and re.fullmatch(r"[a-z]{1,}", b) and len(a) + len(b) >= 3:
            joined = join(re.match(r"([A-Za-z]+) ([a-z]+)", a + " " + b))
            if joined != a + " " + b:
                parts[i:i + 3] = [joined]
                continue
        i += 2
    return "".join(parts)


_IMPERATIVE = re.compile(
    r"^(?:[-•*·▪●◦]\s*)?(?:then\s+|next,?\s+|first,?\s+|carefully\s+|slowly\s+)?(?:add|place|pipette|pour|weigh|dissolve|heat|cool|stir|mix|"
    r"titrate|transfer|filter|rinse|wash|record|measure|fill|dilute|boil|evaporate|collect|combine|prepare|remove|set up|attach|"
    r"turn|allow|let|repeat|label|dispose|discard|clean|dry|shake|warm|insert|clamp|connect|take|use|put|obtain|open|close|"
    r"adjust|calibrate|centrifuge|decant|extract|separate|grind|crush|reflux|distil|distill|neutrali[sz]e|quench|wait|swirl|"
    r"rotate|immerse|dip|spray|scrape|seal|invert|bring|keep|leave|continue|check)\b"
    r"|^(?:[-•*·▪●◦]\s*)?(?:先|再|然后|接着)?(?:加入|称取|量取|移取|倒入|溶解|加热|冷却|搅拌|过滤|洗涤|滴定|转移|记录|取|将|把|用|在)", re.I)


def _instruction_line(line):
    """A line that tells the reader to do something ("Add 5 mL of ...", "- Heat to 60 C"), not a list item ("250 mL beaker")."""
    l = line.strip()
    return bool(_IMPERATIVE.match(l)) and (len(l) >= 25 or bool(re.search(r"\d", l))) and not l.endswith(":")


def parse_sop(text, filename=None):
    """Split a handout into its sections. Returns a dict:
    title, steps [{n, text}], context (materials, safety and waste text), notices."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\f", "\n").translate(_FULLWIDTH)
    vocab = Counter(w.lower() for w in re.findall(r"[A-Za-z]+", text))
    lines = [_repair_line(l, vocab) for l in _join_wrapped([l.strip() for l in text.split("\n") if l.strip() and not _META_LINE.match(l)])]
    notices = []

    # Outline-numbered SOPs (1. Purpose / 4. Procedure / 4.1 ... 4.6 / 5. Sampling): plain numbers are section titles.
    multi = [l for l in lines if _NUMBERED_MULTI.match(l)]
    tops = {int(re.match(r"\s*(?:step\s*)?(\d{1,2})", l, re.I).group(1)) for l in multi} if len(multi) >= 2 else set()

    sections = []            # [(kind, [lines])]
    kind = "lead"
    sections.append([kind, []])
    seen_procedure = False
    for line in lines:
        k, rest = _heading_kind(line)
        if not k and tops:
            k = _outline_heading(line, tops)
        # "Procedure / Materials and Equipment / Safety / Part A: ..." (LibreTexts and most course handouts): the
        # materials and safety notes are sub-sections, and "Part A" starts the steps again
        if not k and seen_procedure and sections[-1][0] in ("materials", "safety") and _PART.match(line):
            k = "procedure"
        if k == "procedure":
            seen_procedure = True
        if k:
            sections.append([k, [rest] if rest else []])
        else:
            sections[-1][1].append(line)

    lead = sections[0][1]
    title = find_title(lead or lines[:8], filename)
    if title is None:
        title = find_title(lines[:8], filename)

    # A Procedure heading followed only by its Materials / Safety sub-sections: the numbered steps under them are the procedure
    if seen_procedure and sum(bool(_NUMBERED.match(l)) for k, ls in sections if k == "procedure" for l in ls) < 2:
        first = next(i for i, (k, _) in enumerate(sections) if k == "procedure")
        for sec in sections[first + 1:]:
            if sec[0] not in ("materials", "safety"):
                if sec[0] in ("after", "intro"):
                    break
                continue
            at = next((i for i, l in enumerate(sec[1]) if _NUMBERED.match(l) or _PART.match(l)), None)
            if at is not None and sum(bool(_NUMBERED.match(l)) for l in sec[1][at:]) >= 2:
                sections.append(["procedure", sec[1][at:]])
                sec[1] = sec[1][:at]
    # v13: "Procedure / Equipment / <steps without numbers>" and "Materials and Equipment: / <steps>": the steps were read as
    # part of the equipment list, leaving no procedure ("No procedure steps were found")
    proc_text = sum(len(l) for k, ls in sections if k == "procedure" for l in ls)
    proc_numbered = sum(bool(_NUMBERED.match(l)) for k, ls in sections if k == "procedure" for l in ls)
    if proc_numbered < 2 and proc_text < 120:
        for idx, sec in enumerate(list(sections)):
            if sec[0] != "materials":
                continue
            at = next((i for i, l in enumerate(sec[1]) if _instruction_line(l)
                       and sum(_instruction_line(x) for x in sec[1][i:]) >= min(2, len(sec[1]) - i)
                       and (sum(_instruction_line(x) for x in sec[1][i:]) >= 2 or len(_SENTENCE_END.split(l)) >= 3)), None)
            if at is not None:
                moved = sec[1][at:]
                sec[1] = sec[1][:at]
                sections.insert(sections.index(sec) + 1, ["procedure", moved])
                seen_procedure = True
                break
    procedure = [l for k, ls in sections if k == "procedure" for l in ls]
    context = [l for k, ls in sections if k in ("materials", "safety", "waste") for l in ls]
    has_headings = len(sections) > 1

    if not procedure:
        # No "Procedure" heading: take what is not introduction, questions or data.
        body = [l for k, ls in sections if k in ("lead",) for l in ls]
        numbered_at = next((i for i, l in enumerate(body) if _NUMBERED.match(l)), None)
        if numbered_at is None:
            # Manuals with numbered points under "Introduction", or whose whole text sits under "Introduction"
            intro = [l for k, ls in sections if k == "intro" for l in ls]
            lead_text = sum(len(l) for l in body if l != title)
            numbered_intro = [l for l in intro if _NUMBERED.match(l)]
            looks_like_steps = len(numbered_intro) >= 3 and sum(map(len, numbered_intro)) / len(numbered_intro) > 40
            if looks_like_steps or sum(len(l) for l in intro) > 2 * lead_text:
                body = body + intro
                numbered_at = next((i for i, l in enumerate(body) if _NUMBERED.match(l)), None)
        if numbered_at is not None:
            context += body[:numbered_at]          # title, course name, an introduction paragraph
            procedure = body[numbered_at:]
        else:
            procedure = [l for l in body if l != title]
        if has_headings and not procedure:
            procedure = [l for k, ls in sections if k not in ("intro", "after") for l in ls]
        notices.append({"level": "info", "text":
                        "No “Procedure” heading was found, so the steps were taken from the main text. "
                        "Check that step 1 really is the first thing students do."})

    procedure = [l for l in procedure if not _BLANK_FORM.search(l) and not _PAGE_NUMBER.match(l) and l != title]
    steps, preamble = _split_steps(procedure)
    context += preamble
    total_chars = sum(len(l) for l in lines)
    used = sum(len(s["text"]) for s in steps)
    longest = max((len(s["text"]) for s in steps), default=0)
    if (total_chars > 5000 and len(steps) <= 2) or (longest > 1200 and longest > 0.3 * total_chars):
        notices.append({"level": "warning", "text":
                        "This looks like a handout or a safety chapter rather than a procedure: the steps below may not be "
                        "instructions. Upload the experiment's procedure, or check each step before relying on the review."})
    if total_chars > 2000 and used < (0.5 if notices else 0.1) * total_chars:
        notices.append({"level": "warning", "text":
                        f"Only {100 * used // total_chars}% of the text was read as procedure steps; the rest looked like "
                        "introduction, questions or appendices. Check that no instructions were left out."})

    nums = [s["n"] for s in steps]
    if steps and not any("orig" in s for s in steps):
        gaps = [(a, b) for a, b in zip(nums, nums[1:]) if b - a > 1]
        if gaps:
            a, b = gaps[0]
            notices.append({"level": "warning", "text":
                            f"The step numbers jump from {a} to {b}"
                            + (f" ({len(gaps)} places)" if len(gaps) > 1 else "")
                            + ". Check that no step was lost, or that the missing steps are not instructions."})
    total = 0
    for i, s in enumerate(steps):
        total += len(s["text"])
        if total > MAX_PROCEDURE_CHARS:
            notices.append({"level": "warning", "text":
                            f"The procedure is longer than {MAX_PROCEDURE_CHARS:,} characters, so only steps up to step "
                            f"{steps[i - 1]['n'] if i else steps[0]['n']} were reviewed. Audit the rest separately."})
            steps = steps[:max(1, i)]
            break
    return {"title": title, "steps": steps, "context": "\n".join(context), "notices": notices,
            "found_procedure_heading": any(k == "procedure" for k, _ in sections)}


def _split_steps(lines):
    """Return (steps, preamble). Numbered lines start steps; wrapped lines, sub-bullets and notes join them."""
    numbered = [(_NUMBERED.match(l), l) for l in lines]
    labels = [_num_label(m) for m, _ in numbered if m]
    outline = sum("." in lab for lab in labels) >= 2
    if outline:            # 4.1, 4.2 ...: those are the steps; a plain "4." line is a sub-heading
        numbered = [(m if m and "." in _num_label(m) else None, l) for m, l in numbered]
        labels = [lab for lab in labels if "." in lab]
    else:                  # a lone "0.2 ..." line is text that starts with a number, not an outline step
        numbered = [(m if m and "." not in _num_label(m) else None, l) for m, l in numbered]
        labels = [lab for lab in labels if "." not in lab]
    bullets = sum(bool(_BULLET.match(l)) for l in lines)
    steps, preamble = [], []
    # v13: prose instructions followed by a short numbered list ("1. Wear goggles. 2. Work in the hood."): the prose holds
    # the steps; the list was taken as the procedure and the prose was dropped
    first_num = next((i for i, (m, _) in enumerate(numbered) if m), None)
    if first_num is not None and len(labels) >= 2:
        before = [l for l in lines[:first_num] if not _PART.match(l) and not (len(l) <= 60 and l.rstrip().endswith(":"))
                  and not (len(l.strip()) <= 25 and not re.search(r"[.。!?]$", l.strip()))]      # "Notes", "Safety"
        listed = [l for m, l in numbered if m]
        before_text = " ".join(before)
        if len(before_text) > max(300, 3 * sum(len(l) for l in listed)) and len(listed) <= 4 \
                and len([x for x in _SENTENCE_END.split(before_text) if x.strip()]) >= 3:
            sentences = [x.strip() for x in _SENTENCE_END.split(before_text) if x.strip()]
            steps = [{"n": i, "text": t} for i, t in enumerate(sentences, 1)]
            preamble += [l for l in lines if l not in before]
            labels = []
    if steps:
        pass
    elif len(labels) >= 2 and not (len(labels) <= 3 and bullets > 3 * len(labels)):
        for m, line in numbered:
            bare = _BARE_NUMBER.match(line) if not m and steps and not outline else None
            if bare and str(int(bare.group(1))) == str(steps[-1]["n"] + 1):
                steps.append({"n": int(bare.group(1)), "text": line[bare.end():].strip()})     # "4 Heat ..." with no full stop
            elif m:
                lab = _num_label(m)
                steps.append({"n": len(steps) + 1 if outline else int(lab), "text": line[m.end():].strip(), "label": lab})
            elif not steps:
                preamble.append(line)
            elif _PART.match(line) or _SUBHEAD.match(line) or (outline and _NUMBERED.match(line)):
                preamble.append(line)      # "Part B: Recrystallisation" is a sub-heading, not an action
            else:
                steps[-1]["text"] += " " + _BULLET.sub("", line)
        numbers = [s["n"] for s in steps]
        keep_original = not outline and numbers == sorted(set(numbers))
        if outline:
            for s in steps:
                s["orig"] = s["label"]
        elif not keep_original:        # numbering restarts in each part: number them in order instead
            for i, s in enumerate(steps, 1):
                s["orig"] = s["n"]
                s["n"] = i
        for s in steps:
            s.pop("label", None)
    elif 2 <= bullets <= 8 and sum(len(l) for l in lines if _BULLET.match(l)) / bullets < 50 \
            and sum(len(l) for l in lines if not _BULLET.match(l)) > max(300, 2 * sum(len(l) for l in lines if _BULLET.match(l))) \
            and re.search(r"[.!?]\s+[A-Z]", " ".join(l for l in lines if not _BULLET.match(l))):
        # a short list (reagents) and then the procedure in prose: the prose holds the steps
        prose = [l for l in lines if not _BULLET.match(l) and not (len(l) <= 60 and l.rstrip().endswith(":")) and not _PART.match(l)]
        preamble += [l for l in lines if l not in prose]
        sentences = [x.strip() for x in _SENTENCE_END.split(" ".join(prose)) if x.strip()]
        steps = [{"n": i, "text": s} for i, s in enumerate(sentences, 1)]
    elif bullets >= 2:
        closed = False                 # the last bullet ended with a full sentence and new prose began
        for line in lines:
            if _BULLET.match(line) and not _NUMBERED.match(line):
                steps.append({"text": _BULLET.sub("", line)})
                closed = False
            elif not steps or closed or (len(line) <= 60 and line.rstrip().endswith(":")):
                preamble.append(line)      # text before the list, "Dress code in the laboratory:", prose after it
                closed = closed or bool(steps)
            elif re.search(r"[.!?]\s*$", steps[-1]["text"]) and line[:1].isupper():
                preamble.append(line)
                closed = True
            else:
                steps[-1]["text"] += " " + line
        for i, s in enumerate(steps, 1):
            s["n"] = i
    elif len(lines) >= 4 and sum(not l.rstrip().endswith((".", ";", ":", ",")) and len(l) < 80 for l in lines) > 0.6 * len(lines) \
            and sum(l[:1].isupper() for l in lines) > 0.6 * len(lines):
        # Slides and posters: one short line per point, no full stops.
        steps = [{"n": i, "text": l} for i, l in enumerate((l for l in lines if not _PART.match(l)), 1)]
    else:
        paragraph = " ".join(l for l in lines if not _PART.match(l))
        sentences = [x.strip() for x in _SENTENCE_END.split(paragraph) if x.strip()]
        steps = [{"n": i, "text": t} for i, t in enumerate(sentences, 1)]
    for s in steps:
        s["text"] = re.sub(r"\s+", " ", _INLINE_CAPTION.sub(" ", s["text"])).strip()
    steps = [s for s in steps if len(s["text"].strip()) > 2]
    steps = _split_paragraph_steps(steps)
    return steps, preamble


def _split_paragraph_steps(steps):
    """v13: two or three long paragraphs ("1. Place … Add … Heat …  2. Remove … Cool … Filter …") are split into one step
    per sentence, keeping the paragraph number as 1.1, 1.2 … so the findings point at single actions."""
    if not 1 < len(steps) <= 3:
        return steps
    parts = [[x.strip() for x in _SENTENCE_END.split(s["text"]) if x.strip()] for s in steps]
    if sum(len(s["text"]) for s in steps) < 300 or sum(len(p) for p in parts) < 2 * len(steps) + 2 \
            or min(len(p) for p in parts) < 2:
        return steps
    out = []
    for s, sentences in zip(steps, parts):
        label = s.get("orig", s["n"])
        for k, t in enumerate(sentences, 1):
            out.append({"n": len(out) + 1, "text": t, "orig": f"{label}.{k}"})
    return out


# v12 (V11-01/02): a whole lab manual is too long to audit at once; it is split at its experiment headings and the user
# picks one experiment. "Experiment 3: Aspirin", "EXPERIMENT IV", "Lab 5 - Titration", "实验三 乙酰苯胺的制备".
_EXPERIMENT_HEAD = re.compile(
    r"^\s*(?:experiment|expt\.?|lab(?:oratory)?(?:\s+(?:exercise|session|activity))?|exercise|practical)\s*(?:no\.?\s*|#\s*)?"
    r"(\d{1,3}[A-Za-z]?|[IVXLC]{1,6})\b(?![.,]\d)\s*[:.\-–—)]?\s*(.{0,100})$"
    r"|^\s*实验\s*([一二三四五六七八九十百零〇\d]{1,4})\s*[、:：.．\s]?\s*(.{0,40})$", re.I)
_CONTINUED = re.compile(r"con'?t'?d|continued|\(cont\.?\)|（续）|\(续\)|续", re.I)
_TOC_TAIL = re.compile(r"(?:\s*\.){3,}\s*\d+\s*$|\s{2,}\d{1,3}\s*$")
MIN_EXPERIMENT_CHARS = 600


def find_experiments(text):
    """The experiments in a lab manual: [{"i", "title", "start", "end", "chars"}], in order. A table of contents (the same
    experiment number again, with little text after it) and "Experiment 11 cont'd" pages are folded in. Fewer than two
    experiments gives []."""
    heads, pos = [], 0
    for line in (text or "").splitlines(keepends=True):
        stripped = line.strip()
        m = _EXPERIMENT_HEAD.match(stripped) if 3 <= len(stripped) <= 110 else None
        if m:
            num = (m.group(1) or m.group(3) or "").upper()
            rest = (m.group(2) or m.group(4) or "").strip()
            sentence = rest.endswith(".") and len(rest.split()) > 8 or re.match(r"(?:showed|shows|was|is|will|uses|used|and|in|of)\b", rest, re.I)
            if not sentence:
                heads.append({"num": num, "title": _TOC_TAIL.sub("", stripped).strip(), "start": pos,
                              "cont": bool(_CONTINUED.search(rest)), "toc": bool(_TOC_TAIL.search(stripped))})
        pos += len(line)
    heads = [h for h in heads if not h["toc"]]
    for i, h in enumerate(heads):
        h["end"] = heads[i + 1]["start"] if i + 1 < len(heads) else len(text)
    best = {}                                  # one place per experiment number: the longest (a contents line is short)
    for h in heads:
        if h["cont"]:
            continue
        if h["num"] not in best or h["end"] - h["start"] > best[h["num"]]["end"] - best[h["num"]]["start"]:
            best[h["num"]] = h
    kept = sorted(best.values(), key=lambda h: h["start"])
    out = []
    for i, h in enumerate(kept):
        end = kept[i + 1]["start"] if i + 1 < len(kept) else len(text)
        if end - h["start"] < MIN_EXPERIMENT_CHARS:
            continue
        out.append({"title": h["title"][:120], "start": h["start"], "end": end})
    for i, e in enumerate(out):
        e["i"], e["chars"] = i, e["end"] - e["start"]
    return out if len(out) >= 2 else []


def needs_experiment_choice(text, experiments=None):
    """True when the text is a manual of several experiments too long to review well in one go."""
    exps = find_experiments(text) if experiments is None else experiments
    return len(exps) >= 2 and (len(text) > MAX_INPUT_CHARS or len(text) > 2 * MAX_PROCEDURE_CHARS)


def split_steps(text, filename=None):
    """Return (title, steps), kept for callers that only need these two."""
    parsed = parse_sop(text, filename)
    return parsed["title"], parsed["steps"]


_QUANTITY = re.compile(r"\d+(?:\.\d+)?\s*(?:mL|ml|L|g|mg|kg|mol|mmol|M)\b")


def _zh_titleish(line):
    """A Chinese title line: mostly Chinese characters, short, not a sentence, list of reagents or heading."""
    l = line.strip()
    cjk = len(re.findall(r"[\u4e00-\u9fff]", l))
    if not (4 <= len(l) <= 50) or cjk < 4 or cjk < 0.5 * len(re.sub(r"\s", "", l)) or l.endswith(("。", "；", "，", "：", ":")):
        return False
    if len(_QUANTITY.findall(l)) >= 2 or "，" in l and len(l) > 25:
        return False
    if _NUMBERED.match(l) or _BULLET.match(l) or _heading_kind(l)[0]:
        return False
    return True


def _titleish(line):
    l = line.strip()
    if not (8 <= len(l) <= 120) or _PAGE_NUMBER.match(l) or l.endswith((".", ";", ",")):
        return False
    if len(_QUANTITY.findall(l)) >= 2:
        return False                      # "苯胺 5.0 mL，冰醋酸 7.5 mL" is a reagent list, not a title
    if _NUMBERED.match(l) or _BULLET.match(l) or _heading_kind(l)[0]:
        return False
    if re.search(r"https?://|www\.|@|doi\b|©|copyright|\bpage\s*\d", l, re.I):
        return False
    return len(re.findall(r"[A-Za-z]", l)) >= 6


def _title_tail(line):
    """A short last line of a wrapped title: 'Benzyl Azide', '(HF)', 'Diethyl Ether' (Title Case, no sentence)."""
    l = line.strip()
    words = l.split()
    if not (1 <= len(words) <= 5) or len(l) > 40 or l.endswith((".", ":", ";", ",")) or _NUMBERED.match(l) or _BULLET.match(l):
        return False
    if _heading_kind(l)[0] or re.match(r"(?:SOP[_ ]?\d|source\b|https?:|page\b|\d)", l, re.I):
        return False
    return all(w[:1].isupper() or w[:1] in "([" or w.lower() in ("of", "and", "the", "in", "with", "to", "for", "a", "an", "by", "on")
               for w in words)


_ZH_EXPERIMENT_TITLE = re.compile(r"^(?:实验\s*[\d一二三四五六七八九十]+\s*[:：、.．]?\s*|实验\s*[:：]\s*)(\S.{1,40})$")


def find_title(lines, filename=None):
    head = [l.strip() for l in lines[:10] if l.strip()]
    for l in head:                                        # 实验三：乙酰苯胺的制备 / 乙酰苯胺的制备
        m = _ZH_EXPERIMENT_TITLE.match(l)
        if m and not _heading_kind(l)[0]:
            return l.strip(" ：:")[:80]
    zh = next((l for l in head if _zh_titleish(l)), None)
    if zh and sum(len(re.findall(r"[\u4e00-\u9fff]", l)) for l in head) > sum(len(re.findall(r"[A-Za-z]", l)) for l in head):
        return zh[:80]
    for i, l in enumerate(head):
        if _EXPERIMENT_TITLE.match(l):
            t = l.strip(" :.-–")
            if re.fullmatch(_EXPERIMENT_TITLE.pattern + r"\s*[:.\-–]?", l.strip(), re.I) and i + 1 < len(head) and _titleish(head[i + 1]):
                t += ": " + head[i + 1].strip()
            else:
                j = i + 1                                  # title wrapped onto the next lines
                while j < len(head) and j <= i + 2 and len(head[j]) <= 80 and not _NUMBERED.match(head[j]) \
                        and not _BULLET.match(head[j]) and not head[j].rstrip().endswith((".", ":")) \
                        and (re.search(r"(?:,|\b(?:of|and|the|in|for|to|a|an|with|by|on|from|using))$", t, re.I)
                             or (head[j].rstrip().endswith(",") and not _heading_kind(head[j])[0])):
                    t = t.rstrip(" ,") + (", " if t.rstrip().endswith(",") else " ") + head[j].strip(" :.-–")
                    j += 1
                t = t.rstrip(" ,")
            return t[:160]
    for i, l in enumerate(head):
        if _titleish(l):
            t = l.strip()
            # wrapped onto the next line: "... tert-Butyllithium (t-" + "BuLi) at -78 C", "... Waste, and" + "Emergency Controls"
            if i + 1 < len(head) and (t.count("(") > t.count(")") or re.search(r"(?:,|\b(?:of|and|the|in|for|to|a|an|with|by|on|from|using|over|at))$", t, re.I)) \
                    and len(head[i + 1]) <= 80 and not _NUMBERED.match(head[i + 1]) and not _heading_kind(head[i + 1])[0] \
                    and not re.match(r"(?:SOP[_ ]?\d|source\b|https?:)", head[i + 1], re.I):
                t = t + ("" if t.endswith("-") and t.count("(") > t.count(")") else " ") + head[i + 1].strip()
            elif i + 2 < len(head) and _title_tail(head[i + 1]) and \
                    (re.match(r"(?:SOP[_ ]?\d|source\b|https?:)", head[i + 2], re.I) or _heading_kind(head[i + 2])[0]):
                t = t + " " + head[i + 1].strip()        # v11: "... to Synthesize" + "Benzyl Azide", "... Acid" + "(HF)"
            return t[:160]
    if filename:
        stem = re.sub(r"[_\s]+", " ", os.path.splitext(os.path.basename(filename))[0]).strip()
        if len(re.findall(r"[A-Za-z]", stem)) >= 3:
            return stem[:120]
    return None


# --------------------------------------------------------------------------- conditions

_CONDITIONS = [
    ("temperature", r"(?:(?<=\bat )|(?<=\bto )|(?<=below )|(?<=above )|(?<=under )|(?<=\bover )|(?<=about )|(?<=around )|"
                    r"(?<=\bnear )|(?<=\()|(?<=between )|(?<=exceed )|(?<=reach ))[-−]?\d{1,4}(?:\.\d+)?(?:\s*(?:-|–|to|and)\s*\d{1,4}(?:\.\d+)?)?"
                    r"\s?C\b(?![\w/’'])|(?<![\w/.%-])\d{1,4}\s*[-–]\s*\d{1,4}\s?C\b(?![\w/’'])|(?<![\w/.])[-−]\d{1,3}(?:\.\d+)?\s?C\b(?![\w/’'])|"
                    r"\d+(?:\.\d+)?\s*(?:-|–|~|to)\s*\d+(?:\.\d+)?\s*(?:°\s*[CF]|℃)|(?<![\d.])(?<![\d.] )[-−]?\d+(?:\.\d+)?\s*(?:°\s*[CF]|℃|K\b)|"
                    r"room temperature|\bRT\b|ice[- ]bath|reflux(?:ing)?"),
    ("time", r"\d+(?:\.\d+)?\s*(?:-|–|to)?\s*\d*\s*(?:h|hr|hrs|hours?|min|mins|minutes?|s|sec|seconds?|days?)\b|overnight"),
    ("pressure", r"\d+(?:\.\d+)?\s*(?:bar|atm|psi|MPa|kPa|Pa|Torr|mbar|mmHg)\b|vacuum|reduced pressure|autoclave"),
    ("atmosphere", r"under\s+(?:an?\s+)?(?:N2|N₂|nitrogen|argon|Ar|inert)(?:\s+atmosphere)?|in\s+air\b"),
    ("pH", r"\bpH\s*(?:of\s*)?\d+(?:\.\d+)?"),
    ("speed", r"\d+\s*rpm\b"),
    ("heater setting", r"\b\d{2,3}\s*V\b|\bsetting\s*\d+\b|\bdial\s*(?:at|to)?\s*\d+\b"),
]
_CONDITIONS = [(k, re.compile(p, re.I)) for k, p in _CONDITIONS]


def find_conditions(text):
    found, taken = [], []
    for kind, pattern in _CONDITIONS:
        for m in pattern.finditer(text):
            if any(m.start() < e and s < m.end() for s, e in taken):
                continue
            taken.append((m.start(), m.end()))
            found.append({"kind": kind, "text": m.group(0), "start": m.start(), "end": m.end()})
    return sorted(found, key=lambda c: c["start"])


# --------------------------------------------------------------------------- hazard knowledge

def _c(names, hazards, waste, note=None, not_before=None, not_after=None, not_near=None):
    return {"names": names, "hazards": hazards, "waste": waste, "note": note,
            "not_before": re.compile(not_before + r"$", re.I) if not_before else None,
            "not_after": re.compile(r"^" + not_after, re.I) if not_after else None,
            "not_near": re.compile(not_near, re.I) if not_near else None}

ACID_WASTE = "Collect in the labelled acid waste container. Do not mix with bases, cyanides or organics."
BASE_WASTE = "Collect in the labelled alkaline (base) waste container; neutralise only if your lab's procedure allows."
ORGANIC_WASTE = "Collect in the non-halogenated organic solvent waste container, away from oxidisers."
HALO_WASTE = "Collect in the halogenated organic solvent waste container, kept separate from other solvents."
METAL_WASTE = "Collect in the labelled heavy-metal waste container. Never pour down the drain."
OXIDISER_WASTE = "Collect separately as oxidiser waste; keep away from organic waste and reducing agents."
SOLID_WASTE = "Collect in the labelled solid chemical waste container."
MILD_WASTE = "Low hazard: follow your lab's rule for dilute aqueous or solid waste; do not assume the sink is allowed."
ORGANIC_SOLID_WASTE = "Collect in the labelled solid organic waste container."
PYRO_WASTE = ("Quench residues under supervision (dilute, cool and add isopropanol slowly under nitrogen) before collecting; "
              "never put them in water, sinks or bins.")
OXIDISING_MIX_WASTE = ("Let it cool in an open, labelled container in the fume hood and dispose of it the same day "
                       "as your lab's procedure says; never cap or store it, and keep it away from organic waste.")

_ION_AFTER = r"\s*(?:ions?|carbonate|phosphate|sulfate|sulphate|sulfite|peroxide|bonds?|bonding|atoms?|chloride|bromide|iodide|cyanide|sulfide|tartrate|phthalate|phtalate|acceptor|donor)\b"
_SALT_AFTER = r"\s*(?:\(\s*(?:i{1,3}|iv)\s*\)\s*)?(?:[a-z]+(?:ide|ate|ite)s?|ions?|salts?|compounds?|complex(?:es)?|alum|sulphate|sulfate)\b"
_SALT_BEFORE = r"(?:sodium|potassium|ammonium|calcium|magnesium|lithium|di|mono|tri)[\s-]*"

CHEMICALS = [
    _c(["sodium hydroxide", "naoh", "caustic soda"], ["corrosive"], BASE_WASTE),
    _c(["potassium hydroxide", "koh"], ["corrosive"], BASE_WASTE),
    _c(["ammonia", "ammonium hydroxide", "aqueous ammonia", "nh3", "nh4oh"], ["corrosive", "volatile", "irritant"], BASE_WASTE),
    _c(["hydrochloric acid", "hcl"], ["corrosive", "volatile"], ACID_WASTE,
       not_near=r"\blamps?\b|cathode"),           # HCL = hollow cathode lamp in atomic absorption
    _c(["sulfuric acid", "sulphuric acid", "h2so4"], ["corrosive"], ACID_WASTE,
       "Always add acid slowly to water, never water to acid."),
    _c(["nitric acid", "hno3"], ["corrosive", "oxidiser", "volatile"], ACID_WASTE),
    _c(["hydrofluoric acid", "hf"], ["corrosive", "acutely toxic"], "Collect in a labelled plastic (not glass) HF waste container.",
       "Calcium gluconate gel must be at hand before work starts."),
    _c(["glacial acetic acid", "acetic acid", "ethanoic acid", "hc2h3o2", "ch3cooh"], ["corrosive", "flammable"], ACID_WASTE),
    _c(["phosphoric acid", "h3po4"], ["corrosive"], ACID_WASTE),
    _c(["oxalic acid", "ethanedioic acid", "1,2-ethanedioic acid", "h2c2o4"], ["toxic", "corrosive"], ACID_WASTE),
    _c(["hydrogen peroxide", "h2o2"], ["oxidiser", "corrosive"], OXIDISER_WASTE),
    _c(["potassium permanganate", "kmno4"], ["oxidiser", "toxic"], OXIDISER_WASTE),
    _c(["potassium dichromate", "sodium dichromate", "chromium trioxide", "k2cr2o7", "dichromate", "ammonium dichromate",
        "na2cr2o7", "chromic acid", "cro3", "potassium chromate", "sodium chromate", "k2cro4", "chromium(vi) oxide"],
       ["oxidiser", "carcinogen", "toxic"], METAL_WASTE),       # v13: "dichromate" alone and chromates are chromium(VI) too
    _c(["potassium iodate", "kio3"], ["oxidiser", "irritant"], OXIDISER_WASTE),
    _c(["ethanol", "etoh", "ethyl alcohol"], ["flammable", "volatile"], ORGANIC_WASTE),
    _c(["methanol", "meoh", "methyl alcohol"], ["flammable", "toxic", "volatile"], ORGANIC_WASTE),
    _c(["isopropanol", "2-propanol", "isopropyl alcohol", "ipa"], ["flammable", "volatile"], ORGANIC_WASTE),
    _c(["isopentyl alcohol", "isoamyl alcohol", "3-methyl-1-butanol", "3-methylbutan-1-ol"], ["flammable", "irritant", "volatile"], ORGANIC_WASTE),
    _c(["isopentyl acetate", "isoamyl acetate"], ["flammable", "volatile"], ORGANIC_WASTE),
    _c(["benzyl alcohol"], ["toxic", "irritant"], ORGANIC_WASTE),
    _c(["acetone", "propanone"], ["flammable", "volatile"], ORGANIC_WASTE),
    _c(["acetonitrile", "acn", "mecn", "ch3cn"], ["flammable", "toxic", "volatile"], ORGANIC_WASTE,
       "Harmful if swallowed, inhaled or in contact with skin."),
    _c(["petroleum ether", "light petroleum", "petroleum spirit"], ["flammable", "volatile", "toxic"], ORGANIC_WASTE),
    _c(["hexane", "n-hexane", "hexanes"], ["flammable", "toxic", "volatile"], ORGANIC_WASTE),
    _c(["cyclohexane"], ["flammable", "volatile"], ORGANIC_WASTE),
    _c(["toluene"], ["flammable", "toxic", "volatile"], ORGANIC_WASTE),
    _c(["ethylbenzene", "ethyl benzene"], ["flammable", "toxic", "volatile"], ORGANIC_WASTE),
    _c(["ethyl acetate", "etoac"], ["flammable", "volatile"], ORGANIC_WASTE),
    _c(["diethyl ether", "ethyl ether", "ether"], ["flammable", "volatile", "peroxide former"], ORGANIC_WASTE,
       not_before=r"(?:petroleum|crown|methyl|butyl|tert-butyl|diphenyl|dimethyl|vinyl|glycol|ethylene)\s*"),
    _c(["tetrahydrofuran", "thf"], ["flammable", "volatile", "peroxide former"], ORGANIC_WASTE),
    _c(["dimethylformamide", "dmf", "n,n-dimethylformamide"], ["toxic", "reproductive toxin"], ORGANIC_WASTE),
    _c(["dichloromethane", "dcm", "methylene chloride", "ch2cl2"], ["toxic", "volatile", "carcinogen", "halogenated"], HALO_WASTE),
    _c(["chloroform", "chcl3", "trichloromethane"], ["toxic", "volatile", "carcinogen", "halogenated"], HALO_WASTE),
    _c(["carbon tetrachloride", "ccl4"], ["toxic", "volatile", "carcinogen", "halogenated"], HALO_WASTE),
    _c(["benzene"], ["flammable", "carcinogen", "volatile"], ORGANIC_WASTE,
       not_before=r"(?:ethyl|methyl|chloro|nitro|bromo|amino|hydroxy|dimethyl|trimethyl|vinyl|alkyl|iso\w*)[\s-]*",
       not_after=r"[\s-]*(?:\([^)]{0,20}\)\s*)?(?:rings?|nucleus|derivatives?|-like)\b"),
    _c(["naphthalene"], ["flammable", "carcinogen", "toxic", "volatile"], ORGANIC_SOLID_WASTE, "Sublimes: vapour forms on warming."),
    _c(["acetanilide"], ["toxic"], ORGANIC_SOLID_WASTE),
    _c(["benzoic acid"], ["irritant", "toxic"], ORGANIC_SOLID_WASTE),
    _c(["vanillin"], ["irritant"], ORGANIC_SOLID_WASTE),
    _c(["glutaric acid"], ["irritant"], ORGANIC_SOLID_WASTE),
    _c(["caffeine"], ["toxic"], ORGANIC_SOLID_WASTE, "Toxic if swallowed in the amounts handled as a pure solid."),
    _c(["cinnamaldehyde"], ["irritant", "sensitiser"], ORGANIC_WASTE),
    _c(["eugenol"], ["irritant", "sensitiser"], ORGANIC_WASTE),
    _c(["urea"], ["low hazard"], MILD_WASTE),
    _c(["diphenylamine"], ["toxic"], ORGANIC_SOLID_WASTE),
    _c(["phenolphthalein"], ["carcinogen"], MILD_WASTE, "Suspected carcinogen as a solid; dilute indicator solution is low hazard."),
    _c(["methylene blue"], ["toxic", "irritant"], "Collect dye solutions in the labelled aqueous waste container; they stain.",
       "Harmful if swallowed."),
    _c(["methyl red"], ["irritant"], MILD_WASTE),          # each indicator is its own substance: methyl orange is not methyl red
    _c(["methyl orange"], ["irritant"], MILD_WASTE),
    _c(["xylenol orange"], ["irritant"], MILD_WASTE),
    _c(["bromothymol blue"], ["irritant"], MILD_WASTE),
    _c(["bromocresol green"], ["irritant"], MILD_WASTE),
    _c(["eriochrome black t", "ebt"], ["irritant"], MILD_WASTE),
    _c(["edta", "disodium edta", "na2edta", "ethylenediaminetetraacetic acid", "disodium ethylenediaminetetraacetate"], ["irritant"], MILD_WASTE,
       "Harmful if inhaled as a dust."),
    _c(["sodium bisulfite", "sodium bisulphite", "sodium hydrogen sulfite", "sodium hydrogensulfite", "nahso3",
        "sodium metabisulfite", "sodium metabisulphite", "na2s2o5"], ["irritant"], MILD_WASTE,
       "Releases sulfur dioxide with acids; harmful if swallowed and can damage eyes."),
    _c(["sodium thiosulfate", "sodium thiosulphate", "na2s2o3"], ["low hazard"], MILD_WASTE, "Releases sulfur dioxide with acids."),
    _c(["potassium iodide", "ki"], ["irritant"], MILD_WASTE),
    _c(["sodium hydrogen carbonate", "sodium bicarbonate", "nahco3"], ["low hazard"], MILD_WASTE, "Releases CO₂ with acids: vent closed vessels."),
    _c(["sodium carbonate", "na2co3"], ["irritant"], MILD_WASTE, "Releases CO₂ with acids: vent separatory funnels often."),
    _c(["calcium carbonate", "caco3"], ["low hazard"], MILD_WASTE),
    _c(["calcium chloride", "cacl2"], ["irritant"], MILD_WASTE),
    _c(["ammonium chloride", "nh4cl"], ["irritant"], MILD_WASTE),
    _c(["magnesium sulfate", "magnesium sulphate", "mgso4"], ["low hazard"], SOLID_WASTE),
    _c(["anhydrous sodium sulfate", "sodium sulfate", "sodium sulphate", "na2so4"], ["low hazard"], SOLID_WASTE),
    _c(["sodium chloride", "nacl", "brine"], ["low hazard"], MILD_WASTE),
    _c(["sodium acetate"], ["low hazard"], MILD_WASTE),
    _c(["magnesium", "magnesium ribbon", "magnesium turnings", "magnesium powder"], ["flammable"], SOLID_WASTE,
       "Burns with a very bright flame; gives hydrogen with acids.", not_after=_SALT_AFTER),
    _c(["zinc", "zinc granules", "zinc powder", "zinc dust"], ["low hazard"], SOLID_WASTE,
       "Zinc powder is flammable; zinc gives hydrogen with acids.", not_after=_SALT_AFTER),
    _c(["aluminium", "aluminum", "aluminium foil", "aluminum foil", "aluminium powder"], ["low hazard"], SOLID_WASTE,
       "Gives hydrogen with acids and with alkalis.", not_after=_SALT_AFTER, not_before=r"(?:potassium|sodium|ammonium|lithium)\s*"),
    _c(["iron filings", "iron powder", "iron wool", "steel wool"], ["low hazard"], SOLID_WASTE, "Gives hydrogen with acids."),
    _c(["sodium hypochlorite", "hypochlorite", "household bleach", "bleach solution", "naocl"], ["corrosive", "oxidiser"], OXIDISER_WASTE,
       "Gives toxic chlorine gas with acids."),
    _c(["sodium nitrite", "potassium nitrite", "nano2"], ["oxidiser", "toxic"], OXIDISER_WASTE, "Gives toxic nitrogen oxides with acids."),
    _c(["sodium sulfide", "sodium sulphide", "iron(ii) sulfide", "iron sulfide", "iron sulphide", "na2s", "fes"], ["toxic", "corrosive"],
       SOLID_WASTE, "Gives toxic hydrogen sulfide with acids."),
    _c(["tisab", "total ionic strength adjustment buffer", "total ionic strength adjusting buffer"], ["irritant"], MILD_WASTE,
       "Usually contains acetic acid, sodium chloride and CDTA: check the recipe your lab uses."),
    _c(["sodium citrate", "trisodium citrate", "sodium citrate dihydrate"], ["low hazard"], MILD_WASTE),
    _c(["citric acid"], ["irritant"], MILD_WASTE),
    _c(["acetate buffer", "sodium acetate buffer", "acetic acid-acetate buffer"], ["irritant"], MILD_WASTE),
    _c(["ammonium acetate"], ["low hazard"], MILD_WASTE),
    _c(["zinc sulfate", "zinc sulphate", "znso4"], ["corrosive", "toxic"], METAL_WASTE, "Causes serious eye damage; toxic to aquatic life."),
    _c(["sodium fluoride", "naf"], ["toxic"], "Collect fluoride solutions in a labelled container; never mix with acids.",
       "Contact with acids releases hydrogen fluoride."),
    _c(["potassium hydrogen phthalate", "potassium hydrogen phtalate", "potassium biphthalate", "khp"], ["low hazard"], MILD_WASTE),
    _c(["ascorbic acid", "vitamin c"], ["low hazard"], MILD_WASTE),
    _c(["starch"], ["low hazard"], MILD_WASTE),
    _c(["silica gel", "silica"], ["irritant"], SOLID_WASTE, "Fine dust irritates the lungs: weigh and pour it in the fume hood."),
    _c(["alumina", "aluminium oxide", "aluminum oxide", "al2o3"], ["irritant"], SOLID_WASTE, "Fine dust irritates the lungs."),
    _c(["activated carbon", "activated charcoal", "decolourising charcoal", "decolorizing charcoal", "charcoal"], ["low hazard"], SOLID_WASTE,
       "Fine dust; never add it to a boiling solution (it boils over)."),
    _c(["formaldehyde", "formalin"], ["toxic", "carcinogen", "volatile"], "Collect as formaldehyde waste in a sealed, labelled container."),
    _c(["hydrazine"], ["toxic", "carcinogen", "flammable"], "Collect separately as hydrazine waste; never mix with oxidisers."),
    _c(["sodium borohydride", "nabh4"], ["water-reactive", "toxic"], "Quench slowly as instructed by your supervisor before collecting as aqueous waste.",
       "Releases hydrogen gas with water or acid."),
    _c(["lithium aluminium hydride", "lithium aluminum hydride", "lialh4"], ["water-reactive", "flammable"],
       "Quench under supervision before disposal.", "Reacts violently with water."),
    _c(["sodium metal", "metallic sodium"], ["water-reactive", "flammable"], "Quench residues under supervision; never put in water or bins."),
    _c(["acetylene", "ethyne", "c2h2"], ["flammable gas"], "Close the cylinder valve after use.", "Extremely flammable; keep the cylinder upright and secured."),
    _c(["hydrogen gas", "hydrogen", "h2", "h₂"], ["flammable gas"], "Vent cylinders and lines as your lab's gas procedure requires.",
       "Check for leaks and keep ignition sources away.", not_before=_SALT_BEFORE, not_after=_ION_AFTER),
    _c(["nickel nitrate", "nickel(ii) nitrate", "nickel chloride", "nickel sulfate", "nickel acetate"],
       ["carcinogen", "sensitiser", "toxic", "oxidiser"], METAL_WASTE),
    _c(["cobalt nitrate", "cobalt chloride"], ["carcinogen", "sensitiser", "toxic"], METAL_WASTE),
    _c(["copper sulfate", "copper(ii) sulfate", "copper sulphate", "copper nitrate", "copper chloride", "cuso4"], ["toxic", "irritant"], METAL_WASTE),
    _c(["silver nitrate", "agno3"], ["corrosive", "oxidiser"], METAL_WASTE),
    _c(["lead nitrate", "lead acetate"], ["toxic", "reproductive toxin"], METAL_WASTE),
    _c(["mercury"], ["toxic", "volatile"], "Collect in a sealed mercury waste container; report any spill at once."),
    _c(["sodium cyanide", "potassium cyanide", "nacn", "kcn", "cyanide"], ["acutely toxic"], "Collect as cyanide waste at pH > 10; never mix with acids.",
       "Contact with acids releases hydrogen cyanide gas."),
    _c(["ammonium nitrate", "sodium nitrate", "potassium nitrate"], ["oxidiser"], OXIDISER_WASTE),
    _c(["potassium chlorate", "sodium chlorate", "perchloric acid", "sodium perchlorate"], ["oxidiser", "explosive risk"], OXIDISER_WASTE),
    _c(["iodine"], ["toxic", "irritant"], "Collect in the labelled halogen waste container.",
       not_after=r"\s*(?:value|number|clock|test)\b"),
    _c(["bromine"], ["corrosive", "acutely toxic", "volatile"], HALO_WASTE),
    _c(["phenol"], ["corrosive", "toxic"], "Collect as phenol waste in a sealed container.", not_after=r"\s*(?:red|phthalein)\b"),
    _c(["acrylamide"], ["acutely toxic", "carcinogen"], "Collect as acrylamide waste; polymerise residues before disposal if allowed.",
       "A neurotoxin absorbed through the skin and a suspected carcinogen; the powder is the most dangerous form."),
    # v6: reagents from the team's 40-SOP evaluation
    _c(["n-butyllithium", "n-buli", "nbuli", "n-butyl lithium", "butyllithium", "buli"], ["pyrophoric", "water-reactive", "corrosive", "flammable"],
       PYRO_WASTE, "Catches fire in air: handle only under nitrogen or argon with an oven-dried glass syringe or a cannula."),
    _c(["tert-butyllithium", "t-buli", "tbuli", "t-butyllithium", "tert-butyl lithium"], ["pyrophoric", "water-reactive", "corrosive", "flammable"],
       PYRO_WASTE, "Ignites instantly in air: handle only under nitrogen or argon with an oven-dried glass syringe or a cannula."),
    _c(["sec-butyllithium", "s-buli", "sec-buli"], ["pyrophoric", "water-reactive", "corrosive", "flammable"], PYRO_WASTE,
       "Catches fire in air: handle only under nitrogen or argon."),
    _c(["sodium hydride", "nah"], ["water-reactive", "flammable"], PYRO_WASTE,
       "Gives flammable hydrogen with water or alcohols; the mineral-oil dispersion is safer than the dry powder."),
    _c(["palladium on carbon", "palladium on charcoal", "pd/c"], ["pyrophoric", "flammable"],
       "Keep spent catalyst wet with water in a labelled container; never let it dry or put it in a bin.",
       "Dry catalyst, above all after a hydrogenation, can ignite solvent vapour or catch fire in air."),
    _c(["sodium azide", "nan3"], ["acutely toxic", "explosive risk"],
       "Collect as azide waste; never pour down drains (explosive metal azides form in pipes) and never mix with acids or heavy metals.",
       "Gives toxic, explosive hydrazoic acid with acids, and explosive azides with metals and with dichloromethane."),
    _c(["thionyl chloride", "socl2"], ["corrosive", "water-reactive", "acutely toxic"],
       "Quench excess slowly into cold sodium bicarbonate solution in the fume hood before collecting.",
       "Reacts violently with water, giving hydrogen chloride and sulfur dioxide."),
    _c(["acetic anhydride"], ["corrosive", "flammable"], ORGANIC_WASTE, "Reacts exothermically with water; its vapour irritates the eyes."),
    _c(["benzyl chloride"], ["toxic", "carcinogen", "corrosive"], HALO_WASTE, "Strong lachrymator: handle only in a fume hood."),
    _c(["benzyl bromide"], ["toxic", "corrosive"], HALO_WASTE, "Strong lachrymator: handle only in a fume hood."),
    _c(["bromobenzene"], ["flammable", "irritant"], HALO_WASTE),
    _c(["benzaldehyde"], ["irritant"], ORGANIC_WASTE),
    _c(["cyclohexanol"], ["irritant"], ORGANIC_WASTE),
    _c(["cyclohexene"], ["flammable", "volatile"], ORGANIC_WASTE),
    _c(["cyclohexanone"], ["flammable", "irritant"], ORGANIC_WASTE),
    _c(["1-butanol", "n-butanol", "butan-1-ol"], ["flammable", "irritant"], ORGANIC_WASTE),
    _c(["p-toluenesulfonic acid", "p-tsoh", "ptsa", "tosic acid"], ["corrosive"], ACID_WASTE),
    _c(["dimethyl sulfoxide", "dmso"], ["irritant"], ORGANIC_WASTE, "Carries other chemicals through the skin."),
    # v10: reagents from the 50 public SOPs blind test
    _c(["copper turnings", "copper wire", "copper foil", "copper metal", "copper powder", "brass turnings", "brass", "copper"],
       ["low hazard"], SOLID_WASTE,
       not_after=r"\s*(?:\(|[-–]?\s*(?:ii|i)\b|sulf|sulph|nitrat|chlorid|oxid|ions?\b|salts?\b|complex|carbonat|hydroxid|acetat|compound|"
                 r"solution|content|in\b|determination|\d)"),
    _c(["aniline", "phenylamine", "aminobenzene"], ["acutely toxic", "carcinogen"], ORGANIC_WASTE,
       "Absorbed through the skin, causing methaemoglobinaemia (blue lips, headache); a suspected carcinogen."),
    _c(["4-aminophenol", "p-aminophenol", "p-amino-phenol", "para-aminophenol"], ["toxic", "irritant"], ORGANIC_SOLID_WASTE),
    _c(["2,4-dinitrophenylhydrazine", "2,4-dnph", "2,4-dnp", "dnph", "brady's reagent", "2,4-dinitrophenyl hydrazine",
        "dinitrophenylhydrazine", "2,4-dinitrophenylhydrazine reagent"], ["explosive risk", "toxic", "flammable"], SOLID_WASTE,
       "Shock- and friction-sensitive explosive when dry: it is supplied and kept wetted with water."),
    _c(["picric acid", "2,4,6-trinitrophenol"], ["explosive risk", "toxic"], SOLID_WASTE,
       "Shock-sensitive explosive when dry; forms more sensitive metal picrates."),
    _c(["sebacoyl chloride", "decanedioyl dichloride", "adipoyl chloride", "hexanedioyl dichloride"], ["corrosive", "water-reactive"], PYRO_WASTE,
       "Reacts with water and moist air giving hydrogen chloride."),
    _c(["hexamethylenediamine", "1,6-diaminohexane", "1,6-hexanediamine"], ["corrosive", "toxic"], BASE_WASTE),
    _c(["tert-butanol", "tert-butyl alcohol", "t-butanol", "t-butyl alcohol", "2-methyl-2-propanol"], ["flammable", "irritant"], ORGANIC_WASTE),
    _c(["8-hydroxyquinoline", "oxine", "8-quinolinol"], ["toxic", "reproductive toxin"], ORGANIC_SOLID_WASTE),
    _c(["potassium periodate", "kio4", "sodium periodate", "naio4"], ["oxidiser", "irritant"], OXIDISER_WASTE),
    # v10: reagents from the organic-chemistry test set (FIX-02, FIX-07)
    _c(["iodomethane", "methyl iodide", "mei", "ch3i"], ["toxic", "carcinogen", "volatile", "halogenated"], HALO_WASTE,
       "Very toxic alkylating agent, suspected carcinogen; volatile, so handle only in the fume hood."),
    _c(["oxalyl chloride", "(cocl)2"], ["corrosive", "water-reactive", "acutely toxic"], PYRO_WASTE,
       "Reacts with water and DMSO giving HCl, carbon monoxide and carbon dioxide."),
    _c(["phosphoryl chloride", "phosphorus oxychloride", "pocl3"], ["corrosive", "water-reactive", "acutely toxic"], PYRO_WASTE,
       "Reacts violently with water giving HCl and phosphoric acid."),
    _c(["acetyl chloride"], ["corrosive", "flammable", "water-reactive"], PYRO_WASTE, "Reacts violently with water and alcohols giving HCl."),
    _c(["benzoyl chloride"], ["corrosive", "water-reactive", "toxic"], PYRO_WASTE),
    _c(["3-chloroperoxybenzoic acid", "m-chloroperoxybenzoic acid", "meta-chloroperoxybenzoic acid", "mcpba", "m-cpba"],
       ["oxidiser", "explosive risk", "irritant"], OXIDISER_WASTE,
       "An organic peroxide: shock- and friction-sensitive when dry and pure; never scrape, grind or use a metal spatula."),
    _c(["lithium diisopropylamide", "lda"], ["flammable", "water-reactive", "corrosive"], PYRO_WASTE,
       "Usually supplied in THF/hexanes; reacts violently with water."),
    _c(["triethylamine", "et3n", "net3"], ["flammable", "corrosive", "toxic", "volatile"], ORGANIC_WASTE),
    _c(["4-dimethylaminopyridine", "dmap"], ["acutely toxic"], ORGANIC_SOLID_WASTE, "Very toxic by skin contact."),
    _c(["pyridinium chlorochromate", "pcc"], ["oxidiser", "carcinogen", "toxic"], METAL_WASTE, "Chromium(VI): collect as heavy-metal waste."),
    _c(["xylene", "xylenes", "o-xylene", "m-xylene", "p-xylene"], ["flammable", "volatile"], ORGANIC_WASTE),
    _c(["palladium(ii) acetate", "palladium acetate", "pd(oac)2"], ["irritant"], METAL_WASTE),
    _c(["pentane", "n-pentane"], ["flammable", "volatile"], ORGANIC_WASTE),
    _c(["piranha solution", "piranha bath", "piranha"], ["oxidiser", "corrosive", "explosive risk"], OXIDISING_MIX_WASTE,
       "Hot and violently reactive with organic material; it keeps giving off gas, so it must never be capped."),
    _c(["aqua regia"], ["oxidiser", "corrosive", "acutely toxic"], OXIDISING_MIX_WASTE,
       "Gives off toxic chlorine and nitrogen oxides and keeps producing gas, so it must never be capped."),
    _c(["tollens' reagent", "tollens’ reagent", "tollens reagent", "tollens's reagent"], ["explosive risk", "corrosive"],
       "Destroy leftovers at once with dilute nitric acid; never store.",
       "On standing it forms explosive silver compounds, so it is made fresh and used at once."),
]
for _chem in CHEMICALS:
    _names_sorted = sorted(_chem["names"], key=len, reverse=True)
    # Formula aliases (with digits or two capitals) match only as written in capitals, so "ki" or "ACN" in a word does not.
    _chem["pattern"] = re.compile(r"(?<![\w-])(" + "|".join(re.escape(n) for n in _names_sorted) + r")(?![\w-])", re.I)
_ALIASES = {n: c for c in CHEMICALS for n in c["names"]}


_KB_WORDS = {w for c in CHEMICALS for n in c["names"] for w in re.findall(r"[a-z]{7,}", n)}
_EXACT_ABBREVIATIONS = {"lda": {"LDA"}, "pcc": {"PCC"}, "mei": {"MeI"}, "dmap": {"DMAP"}, "mcpba": {"mCPBA", "MCPBA"},
                        "m-cpba": {"m-CPBA"}, "et3n": {"Et3N"}, "net3": {"NEt3"}}


def _kb_matches(text):
    """Yield (chemical, match) for each mention of a built-in chemical, skipping look-alikes (hydrogen ion, ethyl benzene, HCL lamp)."""
    taken = []
    for chem in sorted(CHEMICALS, key=lambda c: -max(len(n) for n in c["names"])):
        for m in chem["pattern"].finditer(text):
            if any(m.start() < e and s < m.end() for s, e in taken):
                continue
            word = m.group(0)
            if len(word) <= 3 and not word.isupper() and word.lower() in ("ki", "ipa", "acn", "dcm", "thf", "dmf", "ebt", "khp", "naf", "hf"):
                continue    # short abbreviations only count in capitals
            if word.lower() in _EXACT_ABBREVIATIONS and word not in _EXACT_ABBREVIATIONS[word.lower()]:
                continue    # "lda", "pcc", "mei" in ordinary words or names: only LDA, PCC, MeI count
            before, after = text[max(0, m.start() - 30):m.start()], text[m.end():m.end() + 30]
            if chem["not_before"] and chem["not_before"].search(before):
                continue
            if chem["not_after"] and chem["not_after"].search(after):
                continue
            if chem["not_near"] and chem["not_near"].search(text[max(0, m.start() - 60):m.end() + 60]):
                continue
            taken.append((m.start(), m.end()))
            yield chem, m


EQUIPMENT_WORDS = [
    "fume hood", "fume cupboard", "glovebox", "glove box", "beaker", "round-bottom flask", "round bottom flask", "flask", "conical flask",
    "erlenmeyer flask", "volumetric flask", "filter flask", "buchner flask", "test tube", "burette", "buret", "pipette", "pipet",
    "measuring cylinder", "graduated cylinder", "funnel", "separatory funnel", "separating funnel", "buchner funnel", "condenser",
    "reflux condenser", "liebig condenser", "fractionating column", "distillation head", "still head", "receiving flask",
    "magnetic stirrer", "stirrer", "hot plate", "hotplate", "heating mantle", "oil bath", "water bath", "sand bath", "ice bath", "oven",
    "muffle furnace", "furnace", "tube furnace", "autoclave", "centrifuge", "ultrasonic bath", "sonicator", "crucible", "mortar",
    "desiccator", "rotary evaporator", "rotavap", "vacuum pump", "water aspirator", "schlenk line", "bunsen burner", "balance",
    "analytical balance", "ph meter", "thermometer", "spatula", "petri dish", "watch glass", "evaporating dish", "evaporating basin",
    "teflon-lined autoclave", "pressure vessel", "gas cylinder", "soxhlet extractor", "soxhlet", "melting point apparatus",
    "capillary tube", "tlc plate", "developing chamber", "spectrophotometer", "uv-vis spectrophotometer", "cuvette", "colorimeter",
    "atomic absorption spectrometer", "atomic absorption spectrophotometer", "hollow cathode lamp", "nebulizer", "gas chromatograph",
    "hplc", "chromatography column", "ion-selective electrode", "ion selective electrode", "ph electrode", "electrode", "conductivity meter",
    "vacuum filtration", "filter paper", "glass rod", "stirring rod", "clamp", "retort stand", "tongs", "syringe", "vial",
]
_EQUIP_PATTERN = re.compile(r"(?<![\w-])(" + "|".join(re.escape(w) for w in sorted(EQUIPMENT_WORDS, key=len, reverse=True)) + r")s?(?![\w-])", re.I)
_EQUIP_NOUN = re.compile(r"\b(?:flasks?|beakers?|funnels?|condensers?|columns?|plates?|mantles?|baths?|ovens?|furnaces?|tubes?|pipettes?|pipets?|"
                         r"burettes?|cylinders?|balances?|meters?|spectro\w*|photometers?|chromatograph\w*|electrodes?|cells?|lamps?|burners?|"
                         r"stirrers?|evaporators?|pumps?|centrifuges?|crucibles?|desiccators?|thermometers?|apparatus|heads?|adapters?|clamps?|"
                         r"stands?|dish(?:es)?|glass(?:es)?|vials?|bottles?|syringes?|cuvettes?|capillar\w*|chambers?|detectors?|injectors?|"
                         r"instruments?|hoods?|extractors?|soxhlet|filters?|rods?|traps?|tongs|spatulas?|gauze|heaters?|chillers?|sonicators?|"
                         r"autoclaves?|mortars?|pestles?|nebuli[sz]ers?|hplc|rotavap|cupboard|glovebox|vessels?|reactors?|tubing|stoppers?|"
                         r"septa|septum|needles?|aspirators?|lines?|cartridges?|loops?|chips)\b", re.I)

# distilling, not distilled water
_DISTIL = r"distil(?:l|ls|ling|lation|led(?!\s+(?:or\s+de-?ioni[sz]ed\s+)?(?:water|H2O)))?"
_HEAT = re.compile(r"\b(heat(?:ed|ing)?|reflux(?:ed|ing)?|boil(?:ed|ing)?|calcin(?:e|ed|ing|ation)|anneal(?:ed|ing)?|evaporat(?:e|ed|ing)|" + _DISTIL + r"|furnace|oven|hot ?plate|\d{2,3}\s*°\s*C)\b", re.I)
_FLAME = re.compile(r"bunsen|open flame|naked flame|明火|酒精灯|本生灯|煤气灯", re.I)
_SEALED = re.compile(r"\b(sealed|closed vessel|autoclave|pressure vessel|teflon-lined)\b|(密闭|高压釜|反应釜|水热釜)", re.I)
_ZH_HEAT = re.compile(r"加热|回流|煮沸|沸腾|蒸馏|蒸发|蒸干|煅烧|烘箱|马弗炉|电热套|电炉")
_DILUTE_WRONG = re.compile(r"\b(?:add|pour|run|tip|transfer)(?:s|ed|ing)?\b[^.;]{0,40}\bwater\b[^.;]{0,30}\b(?:to|into|onto)\b[^.;]{0,30}"
                           r"\b(sulfuric|sulphuric|concentrated|conc\.?|(?:the )?acid)\b|"
                           r"(?:将|把|向)?水[^。；，]{0,8}(?:加入|倒入|注入|加到|倒进)[^。；]{0,10}浓(?:硫酸|硝酸|盐酸|酸)|"
                           r"向[^。；]{0,8}浓(?:硫酸|硝酸)[^。；]{0,8}中(?:加入|倒入|加)[^。；]{0,4}水", re.I)
_CONC_ACID = re.compile(r"\b(?:concentrated|conc\.?|fuming|glacial)\s+(?:sulfuric|sulphuric|nitric|hydrochloric|acetic|phosphoric|H2SO4|HNO3|HCl|H3PO4)\b|\b(?:1[2-9]|[2-9]\d)\s*M\s+(?:H2SO4|HNO3|HCl)|"
                        r"浓(?:硫酸|硝酸|盐酸|磷酸)|发烟硝酸|9[5-8]\s*%\s*(?:硫酸|sulfuric|H2SO4)", re.I)
# Words that turn a hazard mention into a warning ("keep away from open flame", "never add water to acid").
_NEGATION = re.compile(r"\b(?:away from|avoid\w*|never|no|not|without|free (?:of|from)|prohibit\w*|instead of|don't|keep\b[^.;:]{0,40}\bfrom)\b|"
                       r"不要|不能|不得|切勿|禁止|严禁|避免|远离|勿|不可|无需|代替", re.I)
_PRECAUTION = re.compile(r"^\s*(?:注意|警告|小心|切勿|严禁|禁止)|^\s*(?:caution|warning|note|important|safety)\b|^\s*(?:keep|avoid|never|do not|don't|ensure|make sure|wear|perform|work|carry out)\b[^.]*\b(?:ventilat|fume hood|away from|flame|ignition|goggles|gloves|protect)", re.I)

# Heating that the student does: "Heat the mixture...", "...and heat gently". Not "heating mantle", "remove the heat source",
# "boiling chips", "boiling point", "when the water boils".
_NOT_HEATING = r"(?!\s+(?:source|sources|mantles?|rate|rates|gun|chips?|stones?|points?|range|capacity|of\b|transfer|flow|resistant|sensitive|block))"
_HEAT_ACTION_START = re.compile(r"^[\W\d]*(?:(?:then|now|next|first|finally|gently|carefully|slowly|continue to|begin to|start to|and|please)\s+)*"
                                r"(heat|warm|boil|reflux)\b" + _NOT_HEATING, re.I)
_HEAT_ACTION_MID = re.compile(r"(?:[,;]\s*|\band\s+|\bthen\s+)(?:then\s+)?(heat|warm|boil|reflux)\s+(?:the|it|them|this|gently|slowly|carefully|to|until|on|in|at|for|over|under|with|using|by)\b", re.I)
_STOP_HEAT = re.compile(r"\b(?:remove|stop|turn(?:ed)? off|switch(?:ed)? off|discontinue|reduce|lower|decrease|take away|cease)\b[^.;]{0,30}\b(?:heat|heating|mantle|hot ?plate|burner)", re.I)
_HEAT_TARGET = re.compile(r"\bto\s+(?:a\s+)?(?:gentle\s+|rolling\s+|vigorous\s+)?boil|\buntil\s+(?:it\s+|the\s+\w+\s+)?(?:just\s+)?boils?\b|\bto\s+boiling\b|"
                          r"\bat\s+(?:its\s+)?boiling\b|\breflux|\bsimmer|\bsteam bath|\bboiling water bath|\bwater bath\b", re.I)
_VOLTAGE = re.compile(r"\b\d{2,3}\s*V\b")

_EVAPORATE = re.compile(r"\b(?:evaporat\w*|boil(?:ed|ing)? off|boil(?:ed|ing)? away|remove the solvent|to dryness|until (?:it is |the \w+ is )?dry|dryness)\b|蒸干|蒸发|浓缩|除去溶剂", re.I)
_OPEN_HEAT = re.compile(r"\bhot ?plates?\b|\bheat(?:ing|ed)?\b|\bmantle|\bburner|(?<![-−–\d])\d{2,3}\s*(?:°\s*C|℃)|电热板|电炉|明火|酒精灯|直接加热", re.I)
_SEP_FUNNEL = re.compile(r"separatory funnel|separating funnel|sep(?:\.|arating)? funnel|分液漏斗", re.I)
_SHAKE = re.compile(r"\b(?:shake|shaken|shaking|invert\w*|mix(?:ed|ing)? (?:well|thoroughly|vigorously))\b|振摇|振荡|摇动|摇匀|倒置", re.I)
_VENTED = re.compile(r"\bvent\w*\b|release (?:the )?(?:pressure|gas)|open(?:ing)? the stopcock|pressure|放气|泄压", re.I)
_NO_VENT = re.compile(r"\b(?:do not|don't|never|without)\s+(?:\w+\s+){0,2}vent|(?:不要|不用|无需|不必|不需要?|没有)放气", re.I)
_GAS_CYLINDER = re.compile(r"gas cylinders?|compressed gas|acetylene|carrier gas|nitrous oxide|cylinder of|\bgas supply|hydrogen gas|fuel gas", re.I)
# "turn off the power and gas supply before leaving" is a shut-down instruction, not gas use
_GAS_OFF = re.compile(r"\b(?:turn|switch|shut)\w*\s+off\b[^.;]{0,80}?\bgas(?:es)?(?:\s+(?:supply|supplies|taps?|valves?))?"
                      r"|\bclose\w*\b[^.;]{0,40}?\bgas\s+(?:supply|taps?|valves?)", re.I)
_CYLINDER_CHECKS = re.compile(r"secur\w*|chain\w*|strap\w*|leak\w*|regulator|upright", re.I)
_STEP_REF = re.compile(r"\b(?:from|in|of|see|at|to|repeat|as in|after|before)\s+(?:step|steps)\s*#?\s*(\d{1,2})\b|\(\s*(?:step\s*)?#\s*(\d{1,2})\s*\)|"
                       r"\bstep\s*#\s*(\d{1,2})\b|\bproceed (?:to|with) step\s*#?\s*(\d{1,2})\b", re.I)


_GAS_EVOLVED = re.compile(r"\bevol\w*|\bbubbl\w*|given off|gives off|\breleas\w*|\bproduc\w*|\bformed\b|\bforms\b|"
                          r"\bgenerat\w*|effervesc\w*|产生|放出|逸出", re.I)
_GAS_SOURCE = re.compile(r"cylinder|\btank\b|regulator|balloon|lecture bottle|gas supply|gas line|\bline\b|钢瓶|气瓶", re.I)


def _cylinder_used(text):
    """A sentence that uses gas from a cylinder; not one where a reaction gives off hydrogen (FIX-08)."""
    for sent in _sentences_any(_GAS_OFF.sub(" ", text or "")):
        if _GAS_CYLINDER.search(sent) and not (_GAS_EVOLVED.search(sent) and not _GAS_SOURCE.search(sent)):
            return True
    return False


_OLD_PEROXIDE = re.compile(r"expired|\bold\b[^.;]{0,25}\b(?:bottle|can|stock|ether|thf)|previously opened|half-empty|"
                           r"\d+\s*years?\s*(?:old|ago)|crystals?\b[^.;]{0,30}\b(?:cap|neck|lid|rim)|过期|陈旧", re.I)


# words that tell steps apart in a step reference, though they are not chemical names
_REF_WORDS = {"basic", "acidic", "neutral", "alkaline", "cool", "cold", "warm", "hot", "residual", "concentrated", "collect", "boil",
              "filtrates", "carbon", "chloride", "nitrate", "sulfate", "oxide"}


def _gloves_named(text):
    """Gloves are named as protection: not 'glove box', 'without gloves' or 'remove your gloves before ...'."""
    for m in _PPE_GLOVES.finditer(text):
        before, after = text[max(0, m.start() - 40):m.start()], text[m.end():m.end() + 6]
        if re.match(r"\s*box", after, re.I) or re.search(r"(?:remove|take off|without|no|bare|discard|dispose of)\W+(?:\w+\W+){0,2}$", before, re.I):
            continue
        return True
    return False


def _used(pattern, text):
    """True when the pattern appears as something the SOP does, not as a warning against it."""
    for m in pattern.finditer(text):
        clause = re.split(r"[.;:,。；：，]", text[max(0, m.start() - 60):m.start()])[-1]
        if not _NEGATION.search(clause):
            return True
    return False


# --------------------------------------------------------------------------- cleaning what the NER model marks

_WORD_CHAR = re.compile(r"[\w\-₀-₉]")
STOPWORDS = {
    "stones", "stone", "boiling stones", "boiling stone", "boiling chips", "chips", "metal", "metals", "stirred", "residue", "residues",
    "the", "this", "that", "these", "those", "it", "its", "a", "an", "and", "or", "of", "to", "in", "on", "with", "for", "from", "by",
    "use", "used", "using", "turn", "push", "press", "swirl", "mark", "discard", "drain", "plug", "plug in", "set", "set up", "up",
    "allow", "will", "not", "only", "repeat", "prepare", "justify", "careful", "carefully", "percent", "note", "add", "record",
    "instructor", "system", "receiving", "solvent", "solvents", "spot", "spots", "button", "buttons", "kimwipe", "kimwipes",
    "chemical", "chemicals", "compound", "compounds", "component", "components", "substance", "substances", "reagent", "reagents",
    "miscible", "immiscible", "latter", "former", "soluble", "insoluble", "vapor", "vapors", "vapour", "vapours", "distillate",
    "liquid", "liquids", "meniscus", "food", "foods", "drink", "drinks", "youtube", "video", "instant", "chromatography",
    "essential", "oil", "oils", "essential oil", "essential oils", "particulars", "layer", "layers", "aqueous layer", "organic layer",
    "phase", "phases", "fraction", "fractions", "crude", "unknown", "standard", "standards", "blank", "stock", "sample", "samples",
    "solution", "solutions", "mixture", "mixtures", "precipitate", "product", "products", "residue", "filtrate", "powder", "solid",
    "solids", "suspension", "slurry", "gel", "reaction mixture", "supernatant", "crystals", "crystal", "catalyst", "water",
    "distilled water", "deionized water", "deionised water", "tap water", "ice", "air", "area", "room", "place", "bench", "surface",
    "lab", "laboratory", "hood", "time", "temperature", "heat", "flame", "fire", "waste", "drain", "sink", "paper", "tea leaves",
    "leaves", "material", "materials", "matter", "ions", "ion", "complex", "salt", "salts", "acid", "base", "buffer", "indicator",
    "titrant", "analyte", "eluent", "mobile phase", "stationary phase", "environment", "water-soluble", "boiling chips", "chips",
    "ester", "esters", "alcohol", "alcohols", "aldehyde", "ketone", "amine", "alkene", "alkane", "wool", "glass wool", "cotton wool",
    "cotton", "combine", "red", "blue", "green", "orange", "yellow", "black", "violet", "purple", "pink", "colourless", "colorless",
    "titrate", "titrated", "measure", "dissolve", "heat", "weigh", "filter", "brown", "white", "grey", "gray", "colour", "color",
    "guideline", "guidelines", "procedure", "procedures", "apparatus", "instructor", "instructors", "objective", "objectives",
    "chapter", "manual", "note", "notes", "introduction", "theory", "regulation", "regulations", "rules", "demonstrator",
    "experiment", "experiments", "laboratory", "lab", "report", "results", "discussion", "questions", "reference", "references",
    "cool", "cold", "warm", "hot", "electrochemical", "electrochemistry", "chemical agents", "agent", "agents", "carbon",
    "chloride", "chlorides", "nitrate", "nitrates", "sulfate", "sulfates", "sulphate", "oxide", "oxides", "metal salts",
    "aluminum salts", "aluminium salts", "metal ions", "precursor", "precursors", "electrolyte", "substrate", "nanosheets",
    "boil", "collect", "concentrate", "concentrated", "residual", "filtrates", "alkaline", "ammoniacal", "acidic", "basic", "neutral",
    "one", "ones", "mole", "moles", "bidentate", "membrane", "membranes", "chain", "chains", "radical end", "radical", "neutrals",
    "acids", "bases", "precipitates", "protein", "proteins", "halide", "halides", "amide", "amides", "amines", "ketones",
    "aldehydes", "carboxylic acid", "carboxylic acids", "alcohols", "esters", "cellulose", "polymer", "polymers", "monomer",
    "monomers", "antacid", "antacid tablet", "tablet", "tablets", "unknown sample", "sample solution",
}
_COLOUR = re.compile(r"^(?:(?:pale|dark|light|deep|bright|red|brown|orange|yellow|green|blue|violet|purple|pink|black|white|grey|gray|"
                     r"colou?rless)[\s-]*)+$", re.I)
_SAMPLE_LABEL = re.compile(r"^(?:std|standard|sample|soln|sol|blank|unknown|tube|flask|beaker)\s*[-#]?\s*\d+[a-z]?$", re.I)
_ION = re.compile(r"^[A-Z][a-z]?\d*(?:[A-Z][a-z]?\d*)*\s*\d*[+\-−¯]+$|¯|\(aq|\(l\)|\(s\)|\(g\)|-{3,}|—{2,}")
_FORMULA = re.compile(r"^(?:\d*[A-Z][a-z]?\d*(?:\([A-Z][a-z]?\d*\)\d*)*)+$")
_SUBSTANCE_HINT = re.compile(r"(?:ide|ate|ite|ol|ole|one|ane|ene|yne|ine|in|al|ose|ium|yde|ether|ester|acid|oxide|salt|gel|carbon|charcoal|"
                             r"alumina|silica|starch|urea|caffeine|iodine|mercury|petroleum|oil|wax|resin)s?\b|"
                             r"\b(?:red|orange|blue|black|violet|green|yellow)\b", re.I)
# locants and prefixes in front of a name: 2-naphthol, 9-fluorenone, n-butanol, tert-butyl, trans-stilbene
_LOCANT = re.compile(r"^(?:\d+(?:,\d+)*-|[nopmst]-|sec-|tert-|cis-|trans-|iso-|neo-)", re.I)
_NOT_A_NAME = re.compile(r"-(?:containing|based|free|rich|treated|coated|soaked|wet|like|derived|bearing|laden)$", re.I)


_CLASS_WORD = re.compile(r"^(?:(?:mono|di|tri|tetra)?(?:sodium|potassium|ammonium|calcium|lithium|magnesium)\s+salts?|"
                         r"(?:\w+\s+)?salts|(?:chemical|cleaning|drying|oxidi[sz]ing|reducing|chelating|complexing|dehydrating|"
                         r"de-?icing|foaming|wetting)\s+agents?|(?:chemical\s+)?agents?)$", re.I)


# v13: words the NER model marks that are not chemicals ("Determine", "medium", "tetrahedral", "hydrate", "phenols")
_NOT_A_CHEMICAL = re.compile(r"^(?:determine[sd]?|medium|media|tetrahedral|octahedral|trigonal(?: planar| bipyramidal)?|square planar|"
                             r"linear|bent|hydrates?|anhydrous|crystals?|precipitates?|residue|filtrate|supernatant|"
                             r"(?:phenol|alcohol|aldehyde|ketone|ester|amine|amide|acid|base|metal|halide|oxide|solvent|reagent|"
                             r"indicator|catalyst|electrolyte|alkane|alkene|alkyne|arene|carbohydrate|protein|lipid)s)$", re.I)
_VESSEL_MATERIAL = re.compile(r"^(?:borosilicate|pyrex|quartz|teflon|ptfe|pfa|polypropylene|polyethylene|nitrile|neoprene|latex|"
                              r"stainless steel)(?:\s+glass)?$", re.I)


def _looks_like_substance(name):
    n = name.strip()
    low = n.lower()
    if re.search(r"\b(?:of|and|with|in|to|for|the|from|by)$", low):
        return False                       # "disodium salt of": a piece of a longer phrase
    if "/" in n and any(part.strip().lower() in STOPWORDS for part in n.split("/")):
        return False                       # "chemical/CO2"; Pd/C and NaOH/HCl stay
    if _CLASS_WORD.match(n) or _VESSEL_MATERIAL.match(n) or _NOT_A_CHEMICAL.match(n):
        return False                       # v11: "disodium salt", "chemical agents", "aluminum salts" name no single compound
    if not n or low in STOPWORDS or len(re.findall(r"[A-Za-z]", n)) < 3 or len(n) > 40 or _NOT_A_NAME.search(n):
        return False
    core = _LOCANT.sub("", n)
    if _ION.search(n) or re.match(r"^[\d\W]", core) or _COLOUR.match(n) or _SAMPLE_LABEL.match(n):
        return False
    if low in _ALIASES:
        return True
    if _EQUIP_NOUN.fullmatch(n) or _EQUIP_PATTERN.fullmatch(n):
        return False                       # vials, lines, plate
    if _FORMULA.match(n.replace(" ", "")) and len(n) >= 3 and re.search(r"\d|[a-z][A-Z]|[A-Z][a-z]", n):
        # an alloy or catalyst label such as NiFe or CoMn names no compound: a formula needs a non-metal in it
        return bool(re.search(r"\d", n) or re.search(r"(?:H|B|C|N|O|F|P|S|Cl|Br|I|Se)(?![a-z])", n))
    if n.isupper() and not re.search(r"\d", n):
        return False                       # NOT, ONLY, CAREFUL
    words = [w for w in re.findall(r"[A-Za-z]+", low) if w not in STOPWORDS]
    return bool(words) and bool(_SUBSTANCE_HINT.search(core.lower()))


def _looks_like_equipment(name):
    n = name.strip()
    if not n or n.lower() in STOPWORDS or len(n) > 40 or len(re.findall(r"[A-Za-z]", n)) < 3:
        return False
    if re.search(r"\bbuttons?\b|kimwipe", n, re.I):
        return False
    return bool(_EQUIP_NOUN.search(n) or _EQUIP_PATTERN.fullmatch(n))


def _split_joined(text, start, end):
    """Split one mark that the model ran across two names: 'dichloromethane, anhydrous sodium sulfate', 'hot plate Boiling chips'."""
    parts, s = [], start
    for m in re.finditer(r",\s+|;\s+|\s+and\s+|\s+(?=[A-Z][a-z])", text[start:end]):
        cut = start + m.start()
        if m.group(0).strip() == "" and not text[s:cut].strip()[-1:].islower():
            continue
        parts.append((s, cut))
        s = start + m.end()
    parts.append((s, end))
    return [(a, b) for a, b in parts if text[a:b].strip()]


def clean_entities(text, ents):
    """Stretch marks that stop mid-word to the whole word, split marks that run over two names, merge overlaps,
    and drop marks that are not substances or apparatus (the, Turn, food, half an equation)."""
    out = []
    for e in sorted(ents, key=lambda e: e["start"]):
        start, end = e["start"], e["end"]
        while start > 0 and _WORD_CHAR.match(text[start - 1]):
            start -= 1
        while end < len(text) and _WORD_CHAR.match(text[end]):
            end += 1
        # a mark cut at a bracket: "II) sulfate pentahydrate" of copper(II) sulfate, "chromium(VI", "sodium (Na"
        if text[start:end].count(")") > text[start:end].count("("):
            j = text.rfind("(", max(0, start - 12), start)
            if j >= 0:
                start = j
                while start > 0 and _WORD_CHAR.match(text[start - 1]):
                    start -= 1
        # the inside of a formula's bracket: "OAc" of Pd(OAc)2, "NO3" of Ni(NO3)2 -> the whole formula
        if start > 1 and text[start - 1] == "(" and end < len(text) and text[end] == ")" and re.match(r"[A-Z][a-z]?$", text[max(0, start - 3):start - 1][-2:]):
            start -= 1
            while start > 0 and re.match(r"[A-Za-z]", text[start - 1]):
                start -= 1
            end += 1
            while end < len(text) and text[end].isdigit():
                end += 1
        if text[start:end].count("(") > text[start:end].count(")"):
            k = text.find(")", end, end + 12)
            if k >= 0:
                end = k + 1
                while end < len(text) and _WORD_CHAR.match(text[end]):
                    end += 1
        nl = text.find("\n", start, end)
        if nl >= 0:
            end = nl if nl > start else end
        caps = re.search(r"\s+(?:[A-Z]{2,}\s+)+[A-Z]{2,}\b", text[start:end])
        if caps and caps.start() > 0 and text[start:start + caps.start()].strip():
            end = start + caps.start()
        pieces = _split_joined(text, start, end) if e["label"] != "Operation" else [(start, end)]
        for a, b in pieces:
            word = text[a:b].strip()
            a = a + (len(text[a:b]) - len(text[a:b].lstrip()))
            b = a + len(word)
            if e["label"] == "Material" and not _looks_like_substance(word):
                continue
            if e["label"] == "Synthesis-Apparatus" and not _looks_like_equipment(word):
                continue
            if e["label"] == "Operation" and (word.lower() in {"the", "a", "an", "and", "will", "not"} or len(word) < 3):
                continue
            if out and a < out[-1]["end"]:
                continue
            out.append({"text": word, "label": e["label"], "start": a, "end": b})
    return out


_COOL = re.compile(r"\bcool(?:ed|ing)?\b|room temperature", re.I)

_PPE_EYES = re.compile(r"goggles|safety glasses|safety spectacles|face shield|eye protection|protective eyewear|"
                       r"护目镜|防护眼镜|安全眼镜|防护面罩|面罩|眼罩", re.I)
_PPE_GLOVES = re.compile(r"\bgloves?\b|(?<![a-z])nitrile\b|\bneoprene\b|手套", re.I)      # not acetonitrile, benzonitrile
_PPE_COAT = re.compile(r"lab(?:oratory)? coats?|apron|protective clothing|实验服|白大褂|防护服|工作服|围裙", re.I)
_VENT = re.compile(r"fume ?(?:hoods?|cupboards?|chambers?|cabinets?)|exhaust hoods?|ventilat\w*|extraction arm|local exhaust|glove ?box|"
                   r"通风橱|通风柜|通风|排风|手套箱", re.I)
# Waste counts as handled only where a destination is named, not where a step just says "discard".
_WASTE_DEST = re.compile(
    r"waste (?:container|bottle|jar|beaker|bin|can|drum|vessel|receptacle)s?|"
    r"\b(?:collect|pour|place|put|transfer|dispose|discard|empty|deposit)\w*\b[^.;]{0,60}\b(?:waste|containers?|bottles?|bins?|jars?|labell?ed|designated|provided)\b|"
    r"halogenated (?:waste|solvent|organic)|recovery (?:bottle|container)|recover(?:ed)? solvent|"
    r"return (?:it |them |the \w+ )?to the (?:instructor|technician|bottle|stock)|recycl\w*|chemical waste|waste disposal|"
    r"(?:sink|drain)\b[^.;]{0,40}\b(?:with (?:plenty of|running) water|is allowed|permitted)|"
    r"废液(?:桶|缸|瓶|收集|回收)|回收(?:瓶|桶|容器)|倒入[^。；]{0,10}(?:回收|废液)|(?:分类)?收集[^。；]{0,10}(?:废液|容器)|固体废物(?:桶|箱)", re.I)
_DISCARD_STEP = re.compile(r"\b(?:discard\w*|dispos\w*|throw away|pour (?:it |them |this )?(?:off|away)|drain off|wash (?:it )?down)\b|"
                           r"弃去|倒掉|丢弃", re.I)
_EMERG = re.compile(r"emergenc\w*|spill\w*|eyewash|eye wash|safety shower|first aid|\bsds\b|\bmsds\b|safety data sheets?|fire extinguisher|fire blanket|"
                    r"\b(?:in case of|if there is|on|after)\b[^.;]{0,30}\b(?:skin|eye)\s+contact|\brinse\b[^.;]{0,50}\bfor (?:at least )?\d+\s*min|"
                    r"seek medical|medical (?:help|attention|advice)|洗眼|喷淋|急救|灭火器|灭火毯|泄漏|紧急|就医|应急|"
                    r"冲洗[^。；]{0,8}\d+\s*分钟", re.I)
# V4-04: disposal routes that are wrong for hazardous material
_SINK = re.compile(r"\b(?:down|into|in|to) the (?:sink|drain)s?\b|\bdown the drain\b|\bwash (?:it |them )?down\b|"
                   r"(?:倒|冲|排)(?:入|进|到)?[^。；，]{0,4}(?:水槽|水池|下水道)|直接倒掉", re.I)
_GENERAL_BIN = re.compile(r"\b(?:normal|general|ordinary|regular|household|domestic|rubbish|trash)\s+(?:lab(?:oratory)?\s+)?(?:waste\s+)?"
                          r"(?:bins?|waste|rubbish|trash)\b|\b(?:waste ?paper|dust) ?bins?\b|\bin(?:to)? the trash\b|\btrash (?:can|bin)\b|"
                          r"(?:普通|生活)?垃圾(?:桶|箱)", re.I)


def _context_ok(chem, text, word):
    """False when every mention of `word` in the text is a look-alike the built-in rules exclude."""
    seen = False
    for m in re.finditer(r"(?<![\w-])" + re.escape(word) + r"(?![\w-])", text, re.I):
        seen = True
        before, after = text[max(0, m.start() - 30):m.start()], text[m.end():m.end() + 30]
        if chem["not_before"] and chem["not_before"].search(before):
            continue
        if chem["not_after"] and chem["not_after"].search(after):
            continue
        if chem["not_near"] and chem["not_near"].search(text[max(0, m.start() - 60):m.end() + 60]):
            continue
        return True
    return not seen


def _same_substance(a, b):
    """Spelling variants of one substance: aluminum/aluminium, sulph/sulf, oxidation states and hydrates."""
    def norm(x):
        x = (x or "").lower().replace("aluminum", "aluminium").replace("sulph", "sulf")
        x = re.sub(r"(?<=[a-z])-(?=[a-z])", "", x)                       # p-amino-phenol = p-aminophenol
        x = re.sub(r"^(?:t|tert)-?butyl alcohol$|^(?:t|tert)-?butanol$", "tert-butanol", x)
        x = re.sub(r"\s*\(\s*(?:i{1,3}|iv|v|vi)\s*\)", "", x)
        x = re.sub(r"\s*(?:mono|di|tri|tetra|penta|hexa|hepta|octa|nona|deca)?hydrate\b|\banhydrous\s+", "", x)
        return re.sub(r"\s+", " ", x).strip()
    return bool(a and b) and norm(a) == norm(b)


def _within(part, whole):
    """`part` is a whole-word piece of `whole` ("sodium" in "sodium chloride"), not a piece of a word ("ferrocene" in
    "acetylferrocene")."""
    return bool(part) and re.search(r"(?<![a-z0-9])" + re.escape(part) + r"(?![a-z0-9])", whole) is not None


def find_chemicals(text, ner_materials):
    """Chemicals from the built-in list, Chinese names and formulas (safesop_names), plus any other substance
    the NER model marked. `mentions` holds every way the text writes it, so each step that uses it can be found;
    `sds_name` is the English name to look the safety data up by, where it differs from `as_written`."""
    found = {}

    def add(en, written, mention, sds_name=None):
        chem = _ALIASES.get(en)
        key = chem["names"][0] if chem else en
        if key in found:
            if mention not in found[key]["mentions"]:
                found[key]["mentions"].append(mention)
            return
        entry = ({"name": key, "as_written": written, "hazards": chem["hazards"], "waste": chem["waste"], "note": chem["note"],
                  "known": True, "steps": [], "mentions": [mention]} if chem else
                 {"name": en, "as_written": written, "hazards": [], "waste": None, "note": None, "known": False, "steps": [],
                  "mentions": [mention]})
        if sds_name and sds_name.lower() != written.lower():
            entry["sds_name"] = sds_name
        found[key] = entry

    for chem, m in _kb_matches(text):
        add(chem["names"][0], m.group(0), m.group(0))
    for m in safesop_names.FORMULA_PATTERN.finditer(text):          # Ni(NO3)2·6H2O, CuSO4·5H2O
        en = safesop_names.formula_name(m.group(0))
        if en:
            add(en, m.group(0), m.group(0), en)
    for m in safesop_names.ZH_PATTERN.finditer(text):               # 浓硫酸, 苯胺, 乙醚
        en = safesop_names.ZH_NAMES[m.group(0)]
        add(en, f"{m.group(0)} ({en})", m.group(0), en)
    for f in found.values():
        f["mentions"] = sorted(set(f["mentions"]), key=len, reverse=True)
    split = []
    for mat in ner_materials:                       # v11: "ferrocene/acetylferrocene" is two chemicals; Pd/C, NaOH/HCl stay
        parts = [x.strip() for x in mat.split("/")]
        if len(parts) == 2 and all(len(re.findall(r"[A-Za-z]", x)) >= 5 and _looks_like_substance(x) for x in parts):
            split += parts
        else:
            split.append(mat)
    for mat in split:
        mat = mat.strip()
        # "sodium (Na)", "sodium cyanide (NaCN)": use whichever half is a known name, else the name before the bracket
        par = re.fullmatch(r"(.+?)\s*\(\s*([^()]{1,15}?)\s*\)", mat)
        if par and not re.fullmatch(r"[ivxIVX]+", par.group(2)):
            main, inner = par.group(1).strip(), par.group(2).strip()
            mat = inner if inner.lower() in _ALIASES and main.lower() not in _ALIASES else main
        key = re.sub(r"\s+", " ", mat.lower())
        compact = key.replace(" ", "")
        if not _looks_like_substance(mat):
            continue
        # a piece of a longer name already found ("Benzene" from "Ethyl Benzene", "sodium" from "sodium chloride")
        if any(m.lower() != key and re.search(r"(?<![\w-])" + re.escape(key) + r"(?![\w-])", m.lower())
               for f in found.values() for m in [f["as_written"]] + f.get("mentions", [])):
            continue
        if any(_same_substance(key, f.get("sds_name") or f["name"]) for f in found.values()):
            continue                                # "aluminum(III) chloride" when AlCl3 was found
        if key not in _ALIASES and compact in _ALIASES:
            key = compact                       # "Na 2CO3"
        if key in _ALIASES and not _context_ok(_ALIASES[key], text, mat.strip()):
            continue
        if key in _ALIASES:
            chem = _ALIASES[key]
            found.setdefault(chem["names"][0], {"name": chem["names"][0], "as_written": mat.strip(), "hazards": chem["hazards"],
                                                "waste": chem["waste"], "note": chem["note"], "known": True, "steps": [],
                                                "mentions": [mat.strip()]})
            continue
        if any(_within(key, f["name"].lower()) or _within(key, f["as_written"].lower()) or _within(f["as_written"].lower(), key)
               or compact == re.sub(r"\s+", "", f["name"].lower()) or compact == re.sub(r"\s+", "", f["as_written"].lower())
               for f in found.values()):
            continue
        found.setdefault(key, {"name": mat.strip(), "as_written": mat.strip(), "hazards": [], "waste": None,
                               "note": None, "known": False, "steps": [], "mentions": [mat.strip()]})
    return list(found.values())


# --------------------------------------------------------------------------- analysis

_DASHES = {0x2010: "-", 0x2011: "-", 0x2012: "-", 0x2013: "-", 0x2212: "-", 0x00A0: " ", 0x202F: " ", 0x2009: " "}


def _normalise_dashes(text):
    """v13: web pages write "2,4‑dinitrophenylhydrazine" with a non-breaking hyphen, "2, 4-DNPH" with a space, and en dashes
    in names; all are matched as the plain spelling. En dashes between numbers ("5–10 mL") become plain hyphens too."""
    text = text.translate(_DASHES)
    return re.sub(r"(?<![\d.])(\d),\s+(\d)(?=\s*-\s*[A-Za-z])", r"\1,\2", re.sub(r"(\d,\d)\s+-\s*(?=[a-z])", r"\1-", text))


def analyse(text, ner=None, filename=None, notices=None, sds_lookup=None):
    """Run the rule-based audit. `ner(text)` returns [(start, end, label), ...]."""
    text = (text or "").strip()
    if not text:
        raise SOPError("The SOP is empty. Paste the procedure or upload a file with text in it.")
    if len(text) > MAX_INPUT_CHARS:
        raise SOPError(f"This file has {len(text):,} characters of text. Keep it under {MAX_INPUT_CHARS:,}, "
                       "or paste only the Materials and Procedure sections of one experiment (no 'Experiment 1' or '实验一' "
                       "headings were found to split it by).")

    text = _normalise_dashes(text.translate(_FULLWIDTH))
    parsed = parse_sop(text, filename)
    steps, context = parsed["steps"], parsed["context"]
    notices = list(notices or []) + parsed["notices"]
    if is_chinese(text):
        notices.append({"level": "warning", "kind": "lang", "text":
                        f"This SOP is written mainly in Chinese. Without an AI review, the rule check recognises about "
                        f"{len(safesop_names.ZH_NAMES)} common reagent names and common safety wording in Chinese, but its findings are "
                        "written in English and it can miss hazards described in other words. Turn on an AI review for a full Chinese audit."})
    if not steps:
        raise SOPError("No procedure steps were found. Check that the text describes what to do in the lab.")

    def run_ner(t):
        ents = []
        if ner is not None and t.strip():
            for start, end, label in ner(t[:NER_CHUNK]):
                ents.append({"text": t[start:end], "label": label, "start": start, "end": end})
        return clean_entities(t, ents)

    ner_materials, ner_equipment = [], []
    for step in steps:
        step["entities"] = run_ner(step["text"])
        step["conditions"] = find_conditions(step["text"])
        ner_materials += [e["text"] for e in step["entities"] if e["label"] == "Material"]
        ner_equipment += [e["text"] for e in step["entities"] if e["label"] == "Synthesis-Apparatus"]
    context_ents = run_ner(context) if context else []
    ner_materials += [e["text"] for e in context_ents if e["label"] == "Material"]

    steps_text = "\n".join(s["text"] for s in steps)
    working_text = steps_text + "\n" + context           # what students do and the safety notes, not the theory or questions
    chemicals = find_chemicals(working_text, ner_materials)
    for chem in chemicals:
        names = {chem["as_written"].lower()} | set(next((c["names"] for c in CHEMICALS if c["names"][0] == chem["name"]), []))
        mentions = [m.lower() for m in chem.get("mentions", []) if m]
        chem["steps"] = [s["n"] for s in steps
                         if any(n in names for n in (m.group(0).lower() for _, m in _kb_matches(s["text"])))
                         or chem["as_written"].lower() in s["text"].lower()
                         or any(m in s["text"].lower() for m in mentions)]

    equipment = {}
    for name in ner_equipment + [m.group(1) for m in _EQUIP_PATTERN.finditer(working_text)]:
        if _looks_like_equipment(name):
            equipment.setdefault(name.strip().lower(), name.strip())
    names = sorted(equipment.values(), key=str.lower)
    stem = lambda x: re.sub(r"(?:es|s)$", "", x.lower())
    equipment = [e for e in names if not any(stem(e) != stem(o) and stem(o).endswith(" " + stem(e)) for o in names)]
    equipment = list({stem(e): e for e in equipment}.values())

    result = {
        "title": parsed["title"] or "Untitled procedure",
        "source_chars": len(text),
        "steps": steps,
        "chemicals": chemicals,
        "equipment": equipment,
        "notices": notices,
        "sds": [],
        "working_text": working_text,
        "doc_title": parsed["title"],
        # a title made from the file name is not sent to an AI service (the data notice promises the file name stays here)
        "title_from_file": bool(filename and parsed["title"] and parsed["title"] == find_title([], filename)),
    }
    _finish(result)
    if sds_lookup is not None:
        try:
            records = sds_lookup([sds_key(c) for c in chemicals])
        except Exception:
            records = {}
        result = apply_sds(result, records)
    return result


def _finish(result):
    """Findings, notices about the review itself, and the safe SOP, from the steps and chemicals."""
    findings = add_evidence(_check(result["working_text"], result["steps"], result["chemicals"]), result["steps"], result["chemicals"])
    for f in findings:
        f["origin"] = "rules"
    result["findings"] = findings
    result["notices"] = [n for n in result["notices"] if n.get("kind") != "shape"] + \
        [dict(n, kind="shape") for n in _shape_notices(result["steps"], result["chemicals"], findings)]
    result["revised"] = _mark_steps(build_revised(result["doc_title"], result["steps"], result["chemicals"], findings), findings)
    return result


def sds_key(chem):
    """The name a chemical's safety data is looked up by: its English name for Chinese names and formulas."""
    return chem.get("sds_name") or chem["as_written"]


def apply_sds(result, records):
    """Attach SDS records (name -> record, from safesop_sds.lookup_many) and let PubChem's GHS hazards stand in
    for chemicals the built-in list does not know. Built-in hazards are never replaced."""
    import safesop_sds
    sds, missed = [], []
    for chem in result["chemicals"]:
        rec = safesop_sds.tidy((records or {}).get(sds_key(chem)) or safesop_sds.not_found(sds_key(chem)))
        written, pubchem = chem["as_written"], rec.get("name") if rec.get("found") else None
        rec["label"] = f"{written} (PubChem: {pubchem})" if pubchem and pubchem.lower() != written.lower() else written
        sds.append(rec)
        if not chem["known"] and rec.get("reason") in ("time limit", "offline", "error", "not looked up"):
            missed.append(written)
        if chem["known"] or not rec.get("found"):
            continue
        words = safesop_sds.hazards_from_ghs([h["code"] for h in rec.get("hazards", [])])
        if words:
            chem.update(hazards=words, known=True, known_from="PubChem")
        elif (rec.get("ghs_note") or "").lower().startswith("reported as not meeting"):
            chem.update(hazards=["low hazard"], known=True, known_from="PubChem")
    result["sds"] = sds
    result["notices"] = [n for n in result["notices"] if n.get("kind") != "sds"]
    if missed:
        result["notices"].append({"level": "warning", "kind": "sds", "text":
            f"Safety data for {_names([{'as_written': m} for m in missed], 4)} could not be fetched this time "
            "(no internet connection, or the lookup ran out of time), so "
            + ("its hazards were" if len(missed) == 1 else "their hazards were")
            + " not checked. Run the audit again with an internet connection to include them."})
    return _finish(result)


_RULE_WORDS = re.compile(r"\b(?:must|shall|should|not allowed|prohibited|never|do not|don't|always|strictly|compulsory|"
                         r"avoid|report|permission)\b", re.I)


def _shape_notices(steps, chemicals, findings):
    """Say plainly when the review has nothing to go on, so 'no issues' is never read as 'safe'."""
    out = []
    avg = sum(len(s["text"]) for s in steps) / max(1, len(steps))
    if steps and all(is_chinese(s["text"]) for s in steps):
        avg *= 3                                  # a Chinese character carries about as much as an English word
    rules = sum(bool(re.match(r"^\W*(?:no|never|do not|don't|always|must|report|keep|wear|eating|drinking|smoking)\b", s["text"], re.I))
                for s in steps)
    actions = sum(bool(re.search(r"\b(?:add|dissolve|heat|stir|mix|pour|transfer|filter|weigh|measure|titrate|pipette|dilute|"
                                 r"evaporate|distil|extract|wash|dry|record|cool|place|prepare|rinse|fill|shake|separate|collect|scan|read|draw|plot|"
                                 r"calculate|determine|predict|label|calibrate|zero|clean|wipe|inject|insert|load|run|turn|switch|"
                                 r"set|open|close|invert|swirl|warm|boil|reflux|decant|centrifuge|sonicate|grind|crush|develop|elute|"
                                 r"spot|blank|adjust|connect|attach|clamp|assemble|immerse|equilibrate|analy[sz]e|compare)\w*\b|"
                                 r"加入|加热|倒入|搅拌|回流|冷却|过滤|抽滤|洗涤|干燥|称取|量取|溶解|滴加|蒸馏|萃取|分液|静置|转移|收集|"
                                 r"记录|调节|研磨|振摇|煮沸|析出|脱色|配制|稀释|滴定|移取|放入|取出",
                                 s["text"], re.I)) for s in steps)
    # rule wording anywhere in a step: "Students must…", "…is strictly prohibited" (0.40-0.62 in rule handouts, ≤ 0.29 in procedures)
    modal = sum(bool(_RULE_WORDS.search(s["text"])) for s in steps)
    if len(steps) >= 4 and (avg < 30 or rules > 0.4 * len(steps) or actions < 0.3 * len(steps) or modal >= 0.45 * len(steps)):
        out.append({"level": "warning", "text":
                    "This text reads like safety rules, slides or notes rather than step-by-step lab instructions, "
                    "so the review may not fit it. Upload the experiment's procedure instead."})
    if not chemicals:
        out.append({"level": "warning", "text":
                    "No chemicals were recognised, so only basic protection (eye protection and a lab coat) was checked; "
                    "ventilation, waste and chemical hazards were not. "
                    + ("Finding no issues does not mean this procedure is safe: check" if not findings else "Check")
                    + " the reagents against their SDS and your lab's rules yourself."})
    elif not any(c["known"] for c in chemicals):
        out.append({"level": "warning", "text":
                    "None of the chemicals is in the built-in hazard list. Protective equipment was still checked, "
                    "but hazards, ventilation and waste advice need checking against each SDS."})
    return out


def _hz(chemicals, *kinds):
    return [c for c in chemicals if any(k in c["hazards"] for k in kinds)]


def _first_step(chems, steps):
    nums = [n for c in chems for n in c["steps"]]
    return min(nums) if nums else (steps[0]["n"] if steps else None)


def _names(chems, limit=4):
    names = [c["as_written"] for c in chems][:limit]
    return ", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1 else (names[0] if names else "")


def _sentences(text):
    return [x for x in re.split(r"(?<=[.!?;])\s+", text) if x.strip()]


def _heats(step_text, needs_target=False):
    """True when a sentence of the step tells the student to heat something.
    With needs_target, only heating whose end point is not implied ("boil", "reflux" name their own temperature)."""
    for sent in _sentences(step_text):
        if _STOP_HEAT.search(sent):
            continue
        m = _HEAT_ACTION_START.search(sent) or _HEAT_ACTION_MID.search(sent)
        if m and not (needs_target and m.group(1).lower() in ("boil", "reflux")):
            return True
    return False


_GLASS_OR_HEAT = re.compile(r"\b(?:flasks?|beakers?|pipettes?|burettes?|test tubes?|cylinders?|pycnometers?|hot ?plates?|bunsen|burners?|"
                            r"thermometers?|glassware|crucibles?|water baths?)\b", re.I)
_ACIDS = {"hydrochloric acid", "sulfuric acid", "acetic acid", "phosphoric acid", "nitric acid", "citric acid", "oxalic acid"}
_STRONG_BASES = {"sodium hydroxide", "potassium hydroxide"}
_METALS = {"magnesium", "zinc", "aluminium", "iron filings", "sodium metal", "calcium"}
_GASES = [
    # (first reagents, second reagents, gas, how the handout might already mention it, severity, detail, fix)
    ({"copper turnings", "copper", "copper metal", "brass", "zinc", "magnesium", "iron filings", "aluminium", "tin"}, {"nitric acid"},
     "nitrogen dioxide", r"\bNO\s?2\b|NO₂|nitrogen (?:di)?oxides?|nitrous fumes|brown fumes|NOx|二氧化氮",
     "high", "{a} dissolves in {b} giving nitrogen dioxide, a very toxic brown gas, but the procedure does not say so.",
     "Do the dissolution in a working fume hood with the sash lowered, add the acid slowly, and never breathe the brown fumes."),
    (_METALS, _ACIDS - {"nitric acid"}, "hydrogen", r"\bH\s?2\b(?!\s?O|\s?S)|H₂(?!O|S)|hydrogen(?!\s*(?:peroxide|ions?|chloride|carbonate|phosphate|ph[t]?h?alate|sulfate|tartrate))",
     "medium", "{a} and {b} react to give hydrogen, a flammable gas, but the procedure does not say so.",
     "Hydrogen is given off: work in a fume hood or well-ventilated area, keep flames and hot plates away, "
     "and never stopper the vessel."),
    ({"aluminium", "zinc"}, _STRONG_BASES, "hydrogen", r"\bH\s?2\b(?!\s?O|\s?S)|H₂(?!O|S)|hydrogen(?!\s*(?:peroxide|ions?|carbonate|phosphate))",
     "medium", "{a} dissolves in {b} giving hydrogen, a flammable gas, and heat, but the procedure does not say so.",
     "Add the alkali slowly, in a fume hood, away from flames, and leave the vessel open so the hydrogen can escape."),
    ({"sodium hypochlorite"}, _ACIDS, "chlorine gas", r"\bchlorine\b|\bCl\s?2\b|Cl₂",
     "high", "{a} and {b} react to give toxic chlorine gas.",
     "Avoid mixing them if possible; otherwise mix only small amounts in a working fume hood and add the acid slowly."),
    ({"potassium permanganate"}, {"hydrochloric acid"}, "chlorine gas", r"\bchlorine\b|\bCl\s?2\b|Cl₂",
     "high", "{a} oxidises {b} to toxic chlorine gas; any permanganate left when the acid is added will release it.",
     "Make sure all permanganate is destroyed (no purple or brown colour) before adding the acid, and add the acid in a fume hood."),
    ({"sodium nitrite"}, _ACIDS, "nitrogen oxides", r"nitrogen (?:di)?oxides?|\bNO\s?x\b|\bNO\s?2\b|brown fumes",
     "high", "{a} and {b} react to give toxic nitrogen oxides (brown fumes).",
     "Mix them only in a working fume hood, keep the solution cold and add the acid slowly."),
    ({"sodium sulfide"}, _ACIDS, "hydrogen sulfide", r"hydrogen sul(?:ph|f)ide|\bH\s?2\s?S\b|H₂S|rotten egg",
     "high", "{a} and {b} react to give toxic hydrogen sulfide.",
     "Mix them only in a working fume hood; hydrogen sulfide deadens the sense of smell, so do not rely on the odour."),
    ({"sodium azide"}, _ACIDS, "hydrazoic acid", r"hydrazoic|\bHN3\b|HN₃",
     "high", "{a} and {b} react to give hydrazoic acid, which is very toxic and explosive.",
     "Never acidify azide solutions; destroy excess azide only by your lab's approved procedure, in a fume hood."),
    ({"sodium cyanide"}, _ACIDS, "hydrogen cyanide", r"hydrogen cyanide|\bHCN\b",
     "high", "{a} and {b} react to give hydrogen cyanide, which is deadly.",
     "Never let cyanide meet acid; keep cyanide solutions above pH 10 and work only in a fume hood under supervision."),
]


_ZH_METAL_TOOL = r"(?:不锈钢|钢制|金属制?|铁制?|钢)的?小?(?:药匙|刮刀|勺子?|铲子?|匙)"
_WASTE_STEP = re.compile(r"\bwaste\b|\bdispos|\bdiscard|\b(?:sink|drain)\b|废液|废物|废弃|水槽|下水道", re.I)

def _gas_warnings(chemicals, steps, text):
    """Gases that two reagents in the procedure give off together, when the handout does not mention them."""
    by_name = {c["name"]: c for c in chemicals}
    out, said = [], set()
    for first, second, gas, mentioned, severity, detail, fix in _GASES:
        a = [by_name[n] for n in first if n in by_name]
        b = [by_name[n] for n in second if n in by_name]
        if not a or not b or gas in said or re.search(mentioned, text, re.I):
            continue
        firsts = [min(c["steps"]) for c in a + b if c["steps"]]
        step = max(min(c["steps"]) for c in a if c["steps"]) if all(c["steps"] for c in a) else None
        step_b = min((min(c["steps"]) for c in b if c["steps"]), default=None)
        step = max(x for x in (step, step_b) if x is not None) if (step or step_b) else (steps[0]["n"] if steps else None)
        out.append({"gas": gas, "severity": "high" if severity == "high" or _FLAME.search(text) else severity, "step": step,
                    "detail": detail.format(a=_cap(_names(a, 2)), b=_names(b, 2)), "fix": fix})
        said.add(gas)
    return out


_DILUTE_NEAR = re.compile(r"(?:\b(?:0?\.\d+|[0-2](?:\.\d+)?)\s*(?:M|mol\s*/?\s*(?:L|dm-?3|dm³))\b|\bdilute\b|\b(?:[1-9]|10)\s*%)\s*(?:\w+\s+){0,1}$", re.I)


def _only_dilute(chem, text):
    """True when every mention of the chemical is a dilute solution ("0.1 M HCl", "dilute hydrochloric acid")."""
    names = {chem["as_written"]} | set(next((c["names"] for c in CHEMICALS if c["names"][0] == chem["name"]), []))
    found = False
    for name in names:
        for m in re.finditer(r"(?<![\w])" + re.escape(name) + r"(?![\w])", text, re.I):
            found = True
            if not _DILUTE_NEAR.search(text[max(0, m.start() - 25):m.start()]):
                return False
    return found


def _only_drops(chem, steps):
    """True when the chemical is only added a few drops at a time, as an indicator."""
    used = [s for s in steps if s["n"] in chem["steps"]]
    return bool(used) and all(re.search(r"\bdrops?\b|\bindicator\b", s["text"], re.I) for s in used)


def is_chinese(text):
    """True when a text is written mainly in Chinese."""
    return len(re.findall(r"[\u4e00-\u9fff]", text or "")) > len(re.findall(r"[A-Za-z]", text or "")) / 2


def _rw(match=None, sub=(), text=None, match_zh=None, sub_zh=(), text_zh=None):
    """How the safe SOP rewrites a step that itself tells the reader to do something unsafe.
    `sub` are (pattern, replacement) pairs; `text` replaces the whole step when `match` is found. The *_zh versions are used on
    Chinese text from the AI review."""
    return {"match": match, "sub": [list(x) for x in sub], "text": text,
            "match_zh": match_zh, "sub_zh": [list(x) for x in sub_zh], "text_zh": text_zh}


# v11 P0: a sentence that already forbids the unsafe act ("严禁倾倒至下水道", "never pour it down the sink") must stay as it is;
# rewriting its words turned it into "严禁倾倒至标注的废液桶" (never pour it into the labelled waste container).
_FORBIDDEN_BEFORE = re.compile(r"(?:\b(?:never|do not|don't|must not|should not|not|no|avoid|without)\b(?:\s+(?!and\b|then\b|but\b)[\w'-]+){0,6}\s*|"
                               r"(?:严禁|禁止|切勿|不要|不得|不能|不可|勿|避免|切忌|不准)[^。；，;,]{0,12})$", re.I)


def _keep_if_forbidden(m, repl):
    before = m.string[max(0, m.start() - 60):m.start()]
    before = re.split(r"[.;:!?。；：！？]", before)[-1]
    if _FORBIDDEN_BEFORE.search(before):
        return m.group(0)
    return m.expand(repl)


def _apply_rewrite(text, rw, zh=False):
    if not rw:
        return text
    full, trig = (rw["text_zh"], rw["match_zh"]) if zh else (rw["text"], rw["match"])
    if full and trig and re.search(trig, text, re.I):
        return full
    new = text
    for pat, repl in (rw["sub_zh"] if zh else rw["sub"]):
        new = re.sub(pat, lambda m, repl=repl: _keep_if_forbidden(m, repl), new, flags=re.I)
    if new != text and text[:1].isupper() and new[:1].islower():
        new = new[0].upper() + new[1:]
    return new


_SINK_RW = _rw(sub=[(r"\bleave\b(?=[^.;]*\bin the sink)", "put"),
                    (r"\s*\b(?:down|into|in|to) the (?:sink|drain)s?\b(?:\s+with (?:plenty of |running )?(?:tap )?water)?", " into the labelled waste container")],
               sub_zh=[(r"(?:倒|冲|排|放|丢)(?:入|进|到)(?:水槽|下水道)(?:中|里)?", "倒入标注的废液桶"), (r"(?:水槽|下水道)", "标注的废液桶")])
# v12: the step that adds acid to an azide solution is rewritten, not only reported (not an approved nitrite quench)
_AZIDE_ACID_RW = _rw(
    sub=[(r"\b(?:slowly |carefully )?add\w*\s+(?:[\d.]+\s*(?:mL|ml|L)\s+(?:of\s+)?)?(?:(?:concentrated|conc\.?|dilute|\d+\s*M)\s+)?"
          r"(hydrochloric acid|sulfuric acid|sulphuric acid|nitric acid|acetic acid|HCl|H2SO4|HNO3)\b",
          r"do not add \1 (it gives toxic, explosive hydrazoic acid); adjust the pH only by the method your instructor approves"),
         (r"\b(quench\w*|acidif\w*|neutrali[sz]\w*)\b([^.;]{0,40}?)\s+with\s+(?:[\d.]+\s*(?:mL|ml|L)\s+(?:of\s+)?)?"
          r"(?:(?:concentrated|conc\.?|dilute|\d+(?:\.\d+)?\s*M)\s+)?(?:hydrochloric acid|sulfuric acid|sulphuric acid|nitric acid|acetic acid|HCl|H2SO4|HNO3)\b",
          r"\1\2 with [to be specified by the instructor: an approved non-acidic quench] (never acid: it gives toxic, explosive hydrazoic acid)")],
    sub_zh=[(r"(?:缓慢|慢慢|逐滴)?(?:滴)?加入\s*[\d.]*\s*(?:mL|ml|毫升)?\s*(?:浓|稀)?(盐酸|硫酸|硝酸|醋酸|乙酸)",
             r"不得加入\1（会生成剧毒、易爆的叠氮酸）；如需调节 pH，只能按指导教师批准的方法进行"),
            (r"用\s*[\d.]*\s*(?:mL|ml|毫升)?\s*(?:[\d.]+\s*(?:M|mol/L))?\s*(?:浓|稀)?(盐酸|硫酸|硝酸|醋酸)(淬灭|中和|酸化)",
             r"用[由指导教师补充：经批准的非酸性方法]\2（不得用\1，会生成剧毒、易爆的叠氮酸）")])


_BIN = (r"\b(?:the |a )?(?:normal|general|ordinary|regular|household|domestic)\s+(?:lab(?:oratory)?\s+)?(?:waste\s+)?(?:bins?|waste|rubbish|trash)"
        r"(?:\s+(?:bin|can))?\b|\bthe trash(?:\s+(?:bin|can))?\b|\b(?:a |the )?(?:trash|rubbish) (?:bin|can)\b")
_BIN_RW = _rw(sub=[(_BIN, "the labelled solid chemical waste container")], sub_zh=[(r"(?:普通|一般|生活)?垃圾(?:桶|箱)", "标注的固体化学废物桶")])
_BIN_WET_RW = _rw(sub=[(_BIN, "a labelled waste container (keep the spent catalyst wet with water)")],
                  sub_zh=[(r"(?:普通|一般|生活)?垃圾(?:桶|箱)", "标注的废物容器（催化剂保持用水润湿）")])
_FLAME_RW = _rw(sub=[(r"\b(?:an? )?(?:bunsen burner|open flame|naked flame)\b", "a heating mantle (no open flames)")],
                sub_zh=[(r"(?:本生灯|酒精灯|明火)", "加热套（禁止明火）")])
_NOVENT_RW = _rw(sub=[(r"\b(?:and )?(?:do not|don't|never) vent(?: the funnel)?\b", "venting frequently with the stem pointed away from people")],
                 sub_zh=[(r"(?:不要|不|切勿)放气", "并频繁放气（漏斗颈朝向无人处）")])
_EVAP_RW = _rw(sub=[(r"\bon a hot ?plate\b", "on a rotary evaporator or a warm water bath in the fume hood")],
               sub_zh=[(r"(?:在)?(?:电热板|加热板)上", "用旋转蒸发仪或通风橱内的温水浴")])
_CLOSED = r"(?:in)?to an? (?:tightly\s+)?(?:capped|sealed|closed|stoppered)\b[^.;]*?(?:bottle|container|jar)(?:\s+for storage)?(?:\s+until (?:the )?next use)?"
_CLOSED_RW = _rw(sub=[(_CLOSED, "into an open, labelled container in the fume hood to cool, and dispose of it the same day (never cap or store it)")],
                 sub_zh=[(r"(?:装入|倒入|转移到|放入)?[^。，]{0,4}(?:拧紧|盖紧|密封|塞紧)[^。，]{0,10}(?:瓶|容器)(?:中|里)?(?:保存|储存|存放)?(?:以备下次使用)?",
                          "倒入敞口的标注容器，在通风橱内冷却后当天处理（不要盖紧或存放）")])
_INERT = re.compile(r"\b(?:under|with|in)\s+(?:an?\s+)?(?:dry\s+)?(?:nitrogen|argon|N2|N₂|inert)\b|\binert (?:gas|atmosphere)\b|schlenk|glove ?box|"
                    r"(?:nitrogen|argon) (?:line|balloon|atmosphere|inlet)", re.I)
_QUENCH_WATER = re.compile(r"\bquench\w*\b[^.;]{0,60}?\b(?:by\s+)?(?:pour\w*|add\w*|tip\w*)\b[^.;]{0,25}?\bwater\b|"
                           r"\bquench\w*\b[^.;]{0,25}?\bwith\s+(?:cold\s+|ice[- ]?)?water\b|"
                           r"\bpour\w*\s+(?:it|them|the (?:reaction )?mixture)?\s*directly into\b[^.;]{0,25}\bwater\b|"
                           r"\brinse\w*\s+(?:the\s+)?(?:syringe|needle)s?\s+with\s+water", re.I)


def _reorder(t, first, second, second_name):
    """'Pour X into the beaker, then add Y' -> 'Pour Y into the beaker, then slowly add X to the Y', for mixtures where X must
    go into Y. Returns (new text, matched text) or (None, None)."""
    m = re.search(r"\b(?P<verb>pour|add|place|measure|put)\s+(?P<x>[^,;]*?\b(?:" + first + r"))(?P<mid>[^;]*?)\bthen\s+(?:slowly\s+)?add\s+"
                  r"(?P<y>[^,;]*?\b(?:" + second + r"))\b", t, re.I)
    if not m:
        return None, None
    new = (t[:m.start()] + f"{m.group('verb')} {m.group('y')}{m.group('mid')}then slowly add {m.group('x')} to the {second_name}"
           + t[m.end():])
    return new, m.group(0)


_SOLID_TO_BOILING = re.compile(
    r"\badd\w*\b(?:[^.;]|\.(?=\d)){0,60}\b(?:charcoal|activated carbon|decolou?ri[sz]ing carbon|norit|boiling (?:chips|stones)|anti-?bumping granules)\b"
    r"[^.;]{0,30}\b(?:to|into)\s+the\s+(?:boiling|refluxing)\s+(?:solution|liquid|mixture)|"
    r"向(?:正在)?(?:沸腾|滚烫)的?(?:溶液|液体|混合物|反应液)中[^。；]{0,6}加入[^。；]{0,6}(?:活性炭|沸石|碎瓷片)", re.I)
_OFF_HEAT = re.compile(r"\bremov\w*\b[^.;]{0,25}\bfrom (?:the )?heat|\boff the heat|\bcool\w*\b[^.;]{0,20}\bbelow\b|"
                       r"移开热源|离开热源|撤去热源|稍冷|冷却后", re.I)


def _check(text, steps, chemicals):
    out = []

    def add(category, severity, step, title, detail, fix, rewrite=None):
        f = {"id": f"F{len(out) + 1}", "category": category, "severity": severity, "step": step,
             "title": title, "detail": detail, "fix": fix}
        if rewrite:
            f["rewrite"] = rewrite
        out.append(f)

    real = [c for c in chemicals if not ("low hazard" in c["hazards"] and len(c["hazards"]) == 1)]
    hazardous = [c for c in chemicals if c["hazards"] and c["hazards"] != ["low hazard"]]
    unknown = [c for c in chemicals if not c["known"]]
    corrosive = _hz(chemicals, "corrosive", "acutely toxic")
    toxic = _hz(chemicals, "toxic", "carcinogen", "acutely toxic", "sensitiser", "reproductive toxin")
    volatile = _hz(chemicals, "volatile", "flammable", "flammable gas")
    flammable = _hz(chemicals, "flammable", "flammable gas")
    halogenated = _hz(chemicals, "halogenated")
    heat_steps = [s["n"] for s in steps if _heats(s["text"]) or re.search(
        r"\b(?:reflux(?!\s+(?:apparatus|condenser|set-?up|column|ring))|" + _DISTIL + r"\b(?!\s+(?:apparatus|set-?up))|calcin|evaporat)",
        s["text"], re.I) or _used(_ZH_HEAT, s["text"])]
    reactive_hz = _hz(chemicals, "pyrophoric", "water-reactive", "explosive risk")
    # an old or previously opened bottle of a peroxide former may hold explosive peroxides: treat it as an explosive hazard
    if _hz(chemicals, "peroxide former") and _OLD_PEROXIDE.search(text):
        reactive_hz = reactive_hz + [c for c in _hz(chemicals, "peroxide former") if c not in reactive_hz]
    unknown_note = f" {_names(unknown, 3)} {'is' if len(unknown) == 1 else 'are'} not in the built-in hazard list, so check the SDS." if unknown else ""

    # PPE: any chemical work needs eye protection and gloves, known hazard or not.
    if chemicals and not _PPE_EYES.search(text):
        sev = "high" if (corrosive or reactive_hz) else "medium"
        add("ppe", sev, _first_step(hazardous or real or chemicals, steps), "Eye protection is not specified",
            f"The procedure handles {_names(hazardous or real or chemicals)} but never says to wear eye protection.{unknown_note}",
            "Wear chemical splash goggles for the whole procedure" + (" and add a face shield when pouring corrosives." if corrosive else "."))
    if (hazardous or unknown) and not _gloves_named(text):
        hf = any(c["name"] == "hydrofluoric acid" for c in chemicals)
        add("ppe", "high" if (corrosive or toxic or reactive_hz) else "medium", _first_step(hazardous or real or chemicals, steps), "Gloves are not specified",
            f"Skin contact with {_names(corrosive or toxic or hazardous or real or chemicals)} is possible, but no gloves are named.",
            "Wear heavy neoprene or nitrile gloves rated for HF over nitrile gloves." if hf else
            "Wear nitrile gloves; change them at once if they are splashed, and check the SDS for breakthrough times.")
    if (chemicals or heat_steps or _GLASS_OR_HEAT.search(text)) and not _PPE_COAT.search(text):
        add("ppe", "medium" if hazardous else "low", steps[0]["n"], "Lab coat is not mentioned",
            "No body protection is listed for this procedure.",
            "Wear a buttoned lab coat (flame-resistant if flammable solvents are heated), long trousers and closed shoes.")

    if not chemicals and not _PPE_EYES.search(text) and (heat_steps or _GLASS_OR_HEAT.search(text)):
        add("ppe", "medium", steps[0]["n"] if steps else None, "Eye protection is not specified",
            "No chemicals were recognised, but the procedure uses glassware or heating: broken glass and hot liquid can still injure eyes.",
            "Wear safety glasses or goggles for the whole procedure.")

    # Gases the reaction gives off that the handout does not mention
    for gas in _gas_warnings(chemicals, steps, text):
        rw = None
        if gas["gas"] == "hydrazoic acid" and not re.search(r"nitrite|亚硝酸", text, re.I):
            rw = _AZIDE_ACID_RW
        add("ventilation", gas["severity"], gas["step"], f"The reaction gives off {gas['gas']}", gas["detail"], gas["fix"], rw)

    # Ventilation
    if not _VENT.search(text):
        reasons, step, sev = [], None, "medium"
        steps_text = "\n".join(s["text"] for s in steps)
        strong = [c for c in volatile if not _only_dilute(c, steps_text) or
                  re.search(r"\b(?:concentrated|conc\.?|fuming|glacial)\s+" + re.escape(c["as_written"]), text, re.I)]
        inhaled = [c for c in _hz(chemicals, "carcinogen", "acutely toxic") if not _only_drops(c, steps)]
        if strong:
            reasons.append(f"{_names(strong)} {'gives' if len(strong) == 1 else 'give'} off vapour")
            step, sev = _first_step(strong, steps), "high"
        if inhaled:
            reasons.append(f"{_names(inhaled)} must not be inhaled")
            step, sev = step or _first_step(inhaled, steps), "high"
        heated = [c for c in (hazardous or unknown) if heat_steps and c["steps"] and min(c["steps"]) <= heat_steps[0]]
        if heated:
            reasons.append(f"step {heat_steps[0]} heats {_names(heated, 2)}")
            step = step or heat_steps[0]
        if reasons:
            add("ventilation", sev, step, "No fume hood or ventilation is specified",
                "; ".join(reasons)[0].upper() + "; ".join(reasons)[1:] + ", but the SOP does not say where the work is done.",
                "Carry out the weighing, transfers and heating steps in a working fume hood with the sash lowered.")

    # Step order and conditions
    for s in steps:
        t = s["text"]
        precaution = bool(_PRECAUTION.search(t))
        dilute_m = next((m for m in _DILUTE_WRONG.finditer(t) if _used(_DILUTE_WRONG, m.group(0))), None)
        if dilute_m and ("acid" not in (dilute_m.group(1) or "concentrated").lower() or _CONC_ACID.search(text)):
            add("sequence", "high", s["n"], "Water is added to concentrated acid",
                "Adding water to concentrated acid can boil and spray acid out of the vessel.",
                "Reverse the order: add the acid slowly to the water while stirring and cooling.",
                _rw(match=_DILUTE_WRONG.pattern,
                    text="Add the concentrated acid slowly to the water while stirring and cooling, using the same quantities. "
                         "Never add water to the acid.",
                    match_zh=r"(?:将|把)?水[^。；]{0,8}(?:加入|倒入|加到)[^。；]{0,10}浓(?:硫酸|硝酸|盐酸|酸)",
                    text_zh="将浓酸缓慢加入水中，边加边搅拌并冷却，用量不变。切勿把水加入浓酸。"))
        if _used(_FLAME, t) and flammable and not precaution:
            add("sequence", "high", s["n"], "Open flame near flammable solvents",
                f"An open flame is used in a procedure with {_names(flammable)}.",
                "Replace the burner with a hot plate, heating mantle or water bath and remove ignition sources.", _FLAME_RW)
        if _used(_SEALED, t) and (_used(_HEAT, t) or _used(_ZH_HEAT, t)) and not precaution:
            add("sequence", "high", s["n"], "Heating in a sealed vessel",
                "Pressure builds when a closed vessel is heated; the fill level and pressure limit are not given.",
                "State the maximum fill (normally no more than two-thirds), the vessel's rated temperature and pressure, and use a blast shield.")
        if not precaution and _heats(t, needs_target=True) and not _HEAT_TARGET.search(t):
            temps = [c for c in s["conditions"] if c["kind"] == "temperature"]
            if not temps and _VOLTAGE.search(t):
                add("sequence", "low", s["n"], "Heater setting given in volts only",
                    f"The step sets the heater to {_VOLTAGE.search(t).group(0)} but not the temperature it should reach.",
                    "Add the expected temperature (or what students should see, such as gentle boiling) for this setting.")
            elif not temps:
                add("sequence", "low", s["n"], "Heating temperature is not stated",
                    "The step heats the mixture without giving a temperature, so students may overheat it.",
                    "Give the target temperature and how it is controlled (hot plate setting or thermometer).")
        if _used(re.compile(r"\breflux|回流", re.I), t) and not re.search(r"condenser|冷凝", text, re.I):
            add("sequence", "medium", s["n"], "Reflux without a condenser",
                "Refluxing needs a condenser with cooling water running, but none is listed.",
                "Fit a reflux condenser, start the cooling water before heating and check the hoses are secured.")
        wet_with = [c for c in flammable if "flammable gas" not in c["hazards"] and any(s["n"] - 3 <= n <= s["n"] for n in c["steps"])]
        if not precaution and wet_with and _used(re.compile(r"\boven\b", re.I), t):
            add("sequence", "medium", s["n"], "Solvent-wet material may go into an oven",
                f"Material that held {_names(wet_with)} may still release flammable vapour in a lab oven.",
                "Let the solvent evaporate in the fume hood first, or use a vacuum oven rated for solvents.")
        # Solvent boiled off on a hot plate (hexane at 90 °C, dichloromethane to dryness)
        solvents_here = [c for c in (flammable + halogenated + _hz(chemicals, "volatile")) if s["n"] in c["steps"]] or \
                        ([c for c in flammable + halogenated] if re.search(r"\bsolvent|extract|filtrate|organic layer|fractions|eluent|eluate", t, re.I) else [])
        solvents_here = list({c["name"]: c for c in solvents_here}.values())
        if not precaution and solvents_here and _EVAPORATE.search(t) and _OPEN_HEAT.search(t) \
                and not re.search(r"rotary evaporator|rotavap|fume ?hood|steam bath|water bath", t, re.I):
            add("sequence", "high", s["n"], "Solvent is evaporated by direct heating",
                f"{_cap(_names(solvents_here, 2))} {'is' if len(solvents_here) == 1 else 'are'} boiled off on a hot plate or open heat: "
                "the vapour can catch fire on the hot surface or be breathed in, and heating to dryness can scorch the residue.",
                "Evaporate in the fume hood on a water or steam bath, or with a rotary evaporator, kept below the solvent's boiling point "
                "and well away from ignition sources; do not heat to complete dryness unattended.", _EVAP_RW)
        prev = next((x for x in reversed(steps) if x["n"] < s["n"]), None)
        funnel_here = _SEP_FUNNEL.search(t) or (prev and _SEP_FUNNEL.search(prev["text"]) and re.search(r"\bfunnel\b|^\s*shake", t, re.I))
        vented = lambda x: bool(_VENTED.search(x)) and not _NO_VENT.search(x)
        if funnel_here and _SHAKE.search(t) and not vented(t):
            nxt = next((x for x in steps if x["n"] > s["n"]), None)
            if _NO_VENT.search(t) or not (nxt and vented(nxt["text"])):
                add("sequence", "high" if _NO_VENT.search(t) else "medium", s["n"], "Separatory funnel is shaken without venting",
                    ("The step tells students not to vent. " if _NO_VENT.search(t) else "") +
                    "Shaking a volatile solvent or a carbonate wash builds pressure; without venting the stopper can blow out and spray the mixture.",
                    "Invert the funnel with the stopper held, point the stem away from people into the fume hood and open the stopcock "
                    "to release pressure after the first shake and every few shakes after.", _NOVENT_RW)

    # v11: a solid (activated carbon, boiling chips) dropped into a liquid that is boiling: it froths over and scalds
    for s in steps:
        t = s["text"]
        if _SOLID_TO_BOILING.search(t) and not _OFF_HEAT.search(t):
            add("sequence", "medium", s["n"], "Solid added to a boiling liquid",
                "Activated carbon or boiling chips dropped into a liquid at its boiling point set off sudden violent boiling: the "
                "hot liquid can froth out of the flask and scald.",
                "Take the flask off the heat and let it cool slightly below boiling, then add the carbon (or boiling chips) in small "
                "portions and reheat gently.",
                _rw(sub=[(r"\b(?:directly )?(to|into) the (?:boiling|hot|refluxing) (solution|liquid|mixture)\b",
                          r"\1 the \2 after removing it from the heat and letting it cool slightly below boiling")],
                    sub_zh=[(r"向(?:正在)?(?:沸腾|热|滚烫)的?(溶液|液体|混合物|反应液)中(?:直接)?加入",
                             r"先移开热源，稍冷至不再沸腾后，向\1中分批加入")]))

    # Water-reactive metals put into water (sodium, potassium, lithium, calcium)
    reactive = _hz(chemicals, "water-reactive")
    for s in steps:
        here = [c for c in reactive if c["steps"] and min(c["steps"]) <= s["n"] <= max(c["steps"]) + 2]
        if here and _used(re.compile(r"\b(?:drop|put|place|add|throw|lower|immerse|tip)\w*\b[^.;]{0,40}\b(?:in|into|to)\b[^.;]{0,25}\bwater\b", re.I), s["text"]) \
                and not _PRECAUTION.search(s["text"]):
            add("sequence", "high", s["n"], "A water-reactive metal is put into water",
                f"{_cap(_names(here))} reacts violently with water, giving flammable hydrogen and heat; larger pieces can ignite or explode.",
                "Use only a rice-grain-sized piece, behind a safety screen in a fume hood, in a large trough of water with no flames nearby; "
                "store and cut the metal under oil and never return scraps to water or the bin.")
            break

    # Mercury thermometers
    for s in steps:
        if _used(re.compile(r"mercury(?:-in-glass)? thermometers?", re.I), s["text"]):
            add("sequence", "medium", s["n"], "A mercury thermometer is used",
                "A broken mercury thermometer releases toxic mercury vapour, and the beads are hard to clean up.",
                "Use an alcohol or digital thermometer; if mercury must be used, keep a mercury spill kit at hand and report breakages at once.")
            break

    hot = [s for s in steps if re.search(r"furnace|calcin|anneal|\b[3-9]\d\d\s*°\s*C", s["text"], re.I)]
    if hot and not any(_COOL.search(s["text"]) for s in steps if s["n"] > hot[0]["n"]):
        add("sequence", "medium", hot[0]["n"], "No cooling step after high-temperature heating",
            "The procedure does not say to let the sample cool before it is handled.",
            "Add a step to cool the sample to room temperature (in a desiccator if needed) and use crucible tongs and heat-resistant gloves.")

    gas_step = next((s for s in steps if _cylinder_used(s["text"])), None)
    if (gas_step or _cylinder_used(text)) and not _CYLINDER_CHECKS.search(text):
        add("sequence", "medium", gas_step["n"] if gas_step else None, "Compressed gas used without cylinder checks",
            "The procedure uses gas from a cylinder but does not say to check it is secured or leak-free.",
            "Check the cylinder is chained upright, the regulator is fitted and leak-tested, open the valve only as instructed, "
            "and close it at the end. Acetylene and hydrogen are extremely flammable.")

    # Step numbers that the text refers to (a renumbered or mis-numbered handout sends students to the wrong step)
    numbers = {s["n"] for s in steps}
    by_n = {s["n"]: s for s in steps}
    for s in steps:
        for m in _STEP_REF.finditer(s["text"]):
            ref = int(next(g for g in m.groups() if g))
            if ref == s["n"]:
                continue
            if ref not in numbers:
                add("sequence", "low", s["n"], f"Step {s['n']} refers to step {ref}, which does not exist",
                    f"Students following “{m.group(0).strip()}” will not find that step.",
                    "Correct the step number in the reference.")
                continue
            window = s["text"][max(0, m.start() - 45):m.start()]
            if m.start() > 45:
                window = re.sub(r"^\S*\s", "", window)          # not the tail of a word cut by the window ("ined" of "drained")
            words = {w.lower() for w in re.findall(r"[A-Za-z]{4,}", window)} - (STOPWORDS - _REF_WORDS) \
                - {"from", "with", "into", "that", "this", "then", "were", "have", "each", "step", "steps", "after", "before", "same"}
            if not words:
                continue
            target = by_n[ref]["text"].lower()
            if not any(w in target for w in words):
                near = [x for x in (ref - 1, ref + 1) if x in by_n and any(w in by_n[x]["text"].lower() for w in words)]
                if near:
                    add("sequence", "low", s["n"], f"Step {s['n']} may refer to the wrong step",
                        f"It mentions “{m.group(0).strip()}”, but step {ref} does not mention {', '.join(sorted(words))[:60]}; step {near[0]} does.",
                        f"Check whether the reference should be step {near[0]}.")

    # ---- v6: high-hazard reagents and mixtures. Deterministic, so they hold when the AI review is unavailable.
    wrong_route = False
    names = {c["name"]: c for c in chemicals}
    by_step = lambda n: next(x for x in steps if x["n"] == n)
    lithium = [names[n] for n in ("n-butyllithium", "tert-butyllithium", "sec-butyllithium") if n in names]
    metal_fire = [names[n] for n in ("n-butyllithium", "tert-butyllithium", "sec-butyllithium", "sodium hydride", "sodium metal",
                                     "potassium metal", "lithium metal", "lithium aluminium hydride", "lithium diisopropylamide") if n in names]

    if lithium and not _INERT.search(text):
        add("sequence", "high", _first_step(lithium, steps), "Pyrophoric reagent used without an inert atmosphere",
            f"{_cap(_names(lithium))} catches fire in air, but the SOP never says to work under nitrogen or argon.",
            "Assemble oven-dried glassware under nitrogen or argon (Schlenk line or balloon) before the reagent is opened, "
            "and keep the reaction under inert gas until it has been quenched.")
    for st in steps:
        if lithium and _used(re.compile(r"plastic (?:disposable )?syringe", re.I), st["text"]):
            add("sequence", "high", st["n"], "A plastic syringe is used for a pyrophoric reagent",
                f"{_cap(_names(lithium))} can swell or attack plastic syringes; a sticking or leaking plunger sprays the reagent, which catches fire.",
                "Use an oven-dried glass gas-tight syringe with a Luer lock, flushed with nitrogen, and a cannula for more than about 20 mL.",
                _rw(sub=[(r"\b(?:a |an )?plastic (?:disposable )?syringe\b", "an oven-dried glass gas-tight syringe (or a cannula) flushed with nitrogen")],
                    sub_zh=[(r"塑料(?:一次性)?注射器", "烘干并用氮气置换过的玻璃气密注射器（或双头针）")]))
            break

    quenchable = [c for c in _hz(chemicals, "water-reactive") if c["name"] not in ("sodium borohydride", "thionyl chloride")]
    for st in steps:
        here = [c for c in quenchable if c["steps"] and min(c["steps"]) <= st["n"]]
        if not here or not _used(_QUENCH_WATER, st["text"]):
            continue
        if "lithium aluminium hydride" in {c["name"] for c in here} and re.search(r"NaOH|sodium hydroxide", st["text"]) \
                and not re.search(r"\bpour\w*|directly", st["text"], re.I):
            if not re.search(r"dropwise|slowly|\bice\b|\b0\s*°?\s*C\b", st["text"], re.I):   # the standard water / NaOH / water work-up
                add("sequence", "medium", st["n"], "Hydride quench needs slow addition and cooling",
                    "Each addition of water to lithium aluminium hydride gives hydrogen and heat; added quickly it can foam over or ignite.",
                    "Cool the flask in an ice bath under nitrogen and add each portion dropwise with stirring, waiting for the fizzing to stop.")
            continue
        add("sequence", "high", st["n"], "Water-reactive reagent quenched with water",
            f"Residual {_names(here)} reacts violently with water, giving hydrogen and heat that can ignite the solvent or burst the flask.",
            "Cool the flask, keep it under nitrogen and quench slowly: isopropanol first, then ethanol, then water, each dropwise; "
            "for organolithiums add saturated ammonium chloride dropwise at low temperature. Never pour water in or the mixture into water.",
            _rw(sub=[(r"\bby pouring water directly into the flask\b", "by slowly adding isopropanol under nitrogen with cooling, then ethanol, and only then water"),
                     (r"\bby pouring (?:it|them|the (?:reaction )?mixture) directly into (?:\d+(?:\.\d+)?\s*mL of )?water\b",
                      "by adding saturated aqueous ammonium chloride dropwise at -78 °C, then letting it warm slowly"),
                     (r"\bquench(?:ed|ing)? with (?:cold |ice[- ]?)?water\b", "quench by adding isopropanol dropwise at 0 °C, then water"),
                     (r"\brinse\w* the syringe with water(?: in the sink)?\b", "rinse the syringe with dry hexane into a quench flask under nitrogen")],
                sub_zh=[(r"直接(?:倒|加)(?:入)?水|(?:倒|加)入水中淬灭|用水淬灭", "在氮气保护和冷却下先逐滴加入异丙醇，再加乙醇，最后加水淬灭"),
                        (r"用水(?:冲洗|清洗)注射器", "用干燥正己烷冲洗注射器并收集到淬灭瓶中")]))
    # v10 blind test: substance-specific hazards the generic checks do not say
    if "2,4-dinitrophenylhydrazine" in names or "picric acid" in names:
        dry = [names[n] for n in ("2,4-dinitrophenylhydrazine", "picric acid") if n in names]
        if not re.search(r"\bwet(?:ted)?\b|moist|damp|\bsolution\b|reagent|brady", text, re.I) or \
                re.search(r"\bdry\b[^.;]{0,20}\b(?:solid|powder)|grind|crush|scrap", text, re.I):
            add("sequence", "high", _first_step(dry, steps), "Shock-sensitive solid may be handled dry",
                f"{_cap(_names(dry))} is a shock- and friction-sensitive explosive when dry.",
                "Use it only as the wetted solid or the prepared reagent solution; never let it dry out, grind it or scrape dried "
                "residue, and keep it away from metal spatulas and heat.")
    if "acrylamide" in names:
        acr = names["acrylamide"]
        if not _VENT.search(text) or re.search(r"\bpowder|\bweigh|\bsolid\b", text, re.I):
            add("ppe", "high", _first_step([acr], steps), "Acrylamide is a neurotoxin and suspected carcinogen",
                "Acrylamide is absorbed through the skin and inhaled as dust; it damages nerves and may cause cancer.",
                "Weigh the powder in the fume hood (or use a ready-made solution), wear nitrile gloves (double if handling the "
                "powder) and change them at once if contaminated; polymerise leftovers before disposal.")
    if "sodium azide" in names and not re.search(r"azide waste|azide (?:container|bottle)|叠氮(?:化钠)?(?:专用)?废液", text, re.I):
        # v12: point at the step that disposes of the waste and rewrite its container ("卤代溶剂废液桶" -> azide waste)
        waste_step = next((st["n"] for st in reversed(steps) if _WASTE_STEP.search(st["text"])), None)
        add("waste", "high", waste_step or _first_step([names["sodium azide"]], steps), "Sodium azide needs its own waste container",
            "Azide waste poured into drains forms explosive lead and copper azides in the pipes, and with acid it gives toxic hydrazoic acid.",
            "Collect all azide-containing solutions in a labelled azide waste container, never with acids or heavy metals, and never down the drain.",
            _rw(sub=[(r"\s*\b(?:down|into|in|to) the (?:sink|drain)s?\b(?:\s+with (?:plenty of |running )?(?:tap )?water)?",
                      " into a separate, labelled sodium azide waste container"),
                     (r"\b(?:the |an? )?(?:(?:halogenated|chlorinated|organic|acid(?:ic)?|general|aqueous|solvent|labell?ed)\s+)*waste\s+"
                      r"(?:bottle|container|carboy|drum|jar|bin)\b(?<!sodium azide waste container)", "a separate, labelled sodium azide waste container")],
                sub_zh=[(r"(?:倒|冲|排)(?:入|进|到)(?:水槽|下水道)(?:中|里)?", "倒入单独标注的叠氮化钠专用废液桶"),
                        (r"(?<!叠氮化钠专用)(?:卤代|含卤|有机|酸性|普通|标注的)?(?:溶剂)?废液(?:桶|瓶|容器)", "单独标注的叠氮化钠专用废液桶")]) if waste_step else None)
    cr6 = [names[n] for n in ("potassium dichromate", "pyridinium chlorochromate") if n in names]
    if cr6:
        if not re.search(r"chrom\w* waste|heavy[- ]metal waste|Cr\s?\(?VI\)? waste|铬", text, re.I):
            add("waste", "high", _first_step(cr6, steps), "Chromium(VI) waste is not collected separately",
                f"{_cap(_names(cr6))} is a chromium(VI) compound: a carcinogen that must not reach drains or mixed waste.",
                "Collect every solution and residue containing chromium in the labelled heavy-metal (chromium) waste container.")
        if not _VENT.search(text):
            add("ventilation", "high", _first_step(cr6, steps), "Chromium(VI) is handled outside a fume hood",
                "Chromium(VI) dust and mist cause cancer when inhaled.",
                "Weigh the solid and heat or boil its solutions only in a working fume hood.")
    if "aniline" in names and not re.search(r"absorb\w*[^.;]{0,30}skin|skin[^.;]{0,30}absorb|methaemoglobin|methemoglobin|经皮", text, re.I):
        add("ppe", "high", _first_step([names["aniline"]], steps), "Aniline is absorbed through the skin",
            "Aniline passes through skin and some glove materials and causes methaemoglobinaemia (blue lips, headache, collapse).",
            "Wear nitrile gloves and change them at once if splashed, handle aniline in the fume hood, and wash any skin contact at once "
            "with plenty of water and get medical help.")
    if "phenol" in names and not re.search(r"\bPEG\b|polyethylene glycol|PEG[- ]?(?:300|400)|聚乙二醇", text, re.I):
        add("emergency", "high", None, "No PEG 300/400 at hand for phenol skin exposure",
            "Phenol burns are numbing and it is absorbed through the skin fast enough to poison; water alone removes it slowly.",
            "Keep polyethylene glycol (PEG 300 or 400) and gauze at hand: wipe the skin repeatedly with PEG (or flush with plenty of "
            "water if none is available) and get medical help at once.")
    acyl = [names[n] for n in ("benzoyl chloride", "acetyl chloride", "sebacoyl chloride", "oxalyl chloride", "thionyl chloride", "phosphoryl chloride")
            if n in names]
    if acyl and not _VENT.search(text) and not re.search(r"hydrogen chloride|\bHCl\b[^.;]{0,20}(?:gas|fumes|vapou?r)|fumes", text, re.I):
        add("ventilation", "high", _first_step(acyl, steps), "Acid chloride gives off hydrogen chloride",
            f"{_cap(_names(acyl))} reacts with water and moist air giving hydrogen chloride fumes; benzoyl chloride is also a strong lachrymator.",
            "Measure and add it only in a working fume hood, keep the bottle closed between uses and keep water away from it.")
    chlorate = [c for c in chemicals if c["name"] == "potassium chlorate"]
    if chlorate and heat_steps and min((n for c in chlorate for n in c["steps"]), default=0) <= max(heat_steps):
        if not re.search(r"free (?:of|from) organic|no organic|clean,? dry|safety screen|blast shield", text, re.I):
            add("sequence", "high", heat_steps[0], "Potassium chlorate is heated without precautions",
                "Hot potassium chlorate explodes in contact with organic matter (paper, rubber, grease, sugar) or sulfur.",
                "Use a clean, dry, organic-free test tube behind a safety screen, heat gently, keep paper, rubber stoppers and grease "
                "away, and never heat it with sulfur, carbon or reducing agents.")

    # FIX-02: peroxides and organic peroxides scraped or handled with a metal spatula
    peroxy = [c for c in chemicals if c["name"] == "3-chloroperoxybenzoic acid"] + \
             ([c for c in _hz(chemicals, "peroxide former")] if _OLD_PEROXIDE.search(text) else [])
    for st in steps:
        here = [c for c in peroxy if not c["steps"] or min(c["steps"]) <= st["n"]]
        if here and _used(re.compile(r"\bmetal(?:lic)? spatula|\bscrap\w*\b[^.;]{0,40}\b(?:residue|crystals?|solid|deposit)|"
                                     r"\bgrind\w*\b|金属药匙|刮", re.I), st["text"]):
            add("sequence", "high", st["n"], "Peroxide-containing solid is scraped or handled with a metal spatula",
                f"{_cap(_names(here))} can hold shock- and friction-sensitive peroxides; scraping, grinding or a metal spatula can set them off.",
                "Use a plastic or ceramic spatula and never scrape, grind or chip dry residue. Do not open or scrape an old bottle with "
                "crystals or dry residue: leave it and call the safety officer.",
                _rw(sub=[(r"\bwith a metal(?:lic)? spatula\b", "with a plastic or ceramic spatula"),
                         (r"\bscrap(?:e|ing)\b([^.;]{0,40}\b(?:residue|crystals?|solid|deposit))", r"do not scrape\1; call the safety officer about it")],
                    sub_zh=[(r"金属药匙", "塑料或陶瓷药匙")]))
            break

    # FIX-02: Swern oxidation (oxalyl chloride + DMSO) gives carbon monoxide and must be kept at -78 °C
    if "oxalyl chloride" in names and "dimethyl sulfoxide" in names:
        st = _first_step([names["oxalyl chloride"], names["dimethyl sulfoxide"]], steps)
        if not _VENT.search(text):
            add("ventilation", "high", st, "Swern oxidation gives off carbon monoxide",
                "Oxalyl chloride and DMSO react to give carbon monoxide (toxic, odourless), carbon dioxide and HCl, and the work-up gives "
                "foul dimethyl sulfide; the SOP does not say to work in a fume hood.",
                "Run the whole reaction and work-up in a working fume hood with the sash lowered.")
        if not re.search(r"[-−–]\s?78|dry ice|干冰", text) or not re.search(r"dropwise|slowly|逐滴|缓慢", text, re.I):
            add("sequence", "high", st, "Swern oxidation is not kept cold or added slowly",
                "Oxalyl chloride and DMSO react violently above about -60 °C, with fast gas release.",
                "Keep the flask at -78 °C (dry ice/acetone) under nitrogen and add the DMSO dropwise, then the alcohol and the base, "
                "letting the gas escape through a bubbler.")

    # FIX-02: diazotisation (aromatic amine + nitrite + acid) must be kept at 0-5 °C
    amine = re.search(r"\b(?:aniline|anilines|toluidine|nitroaniline|sulfanilic acid|anthranilic acid|aminobenzoic acid|aromatic amine|"
                      r"naphthylamine)\b|苯胺", text, re.I)
    nitrite = names.get("sodium nitrite") or (re.search(r"\bNaNO2\b|nitrite|亚硝酸钠", text, re.I) and {"steps": []})
    if amine and nitrite and _hz(chemicals, "corrosive"):
        st = next((s for s in steps if re.search(r"nitrite|NaNO2|亚硝酸", s["text"], re.I)), None)
        cold = re.search(r"\b0\s*[-–~]\s*5\s*°?\s*C|ice[- ]?(?:salt )?bath|ice[- ]water|below 5\s*°?\s*C|\b0\s*°\s*C|冰浴|冰水|0\s*[-~～]\s*5\s*℃", text, re.I)
        warm = st and re.search(r"room temperature|\bwarm|\bheat|室温|加热", st["text"], re.I)
        if st and (not cold or warm):
            add("sequence", "high", st["n"], "Diazotisation is not kept at 0–5 °C",
                "Diazonium salts decompose above about 5 °C, giving nitrogen gas and phenols; the solid salts can explode when dry.",
                "Cool the amine solution in an ice-salt bath, add the nitrite solution dropwise keeping the mixture at 0–5 °C, use the "
                "diazonium salt at once in solution and never let it dry out.",
                _rw(sub=[(r"\bat room temperature\b", "at 0–5 °C in an ice-salt bath")], sub_zh=[(r"(?:在)?室温(?:下)?", "在0–5 ℃冰盐浴中")]))

    # FIX-02: acid chlorides stored tightly closed while they can still react with moisture
    acid_cl = [names[n] for n in ("thionyl chloride", "phosphoryl chloride", "acetyl chloride", "oxalyl chloride", "benzoyl chloride") if n in names]
    for st in steps:
        if acid_cl and _used(re.compile(r"tightly (?:capped|closed|sealed|stoppered)|\bsealed (?:bottle|container|flask|vial)|"
                                        r"\bcap\w* (?:it |the \w+ )?tightly|\bstopper\w* (?:it |the \w+ )?tightly|拧紧|密封保存|盖紧", re.I), st["text"]):
            add("sequence", "high", st["n"], "Acid chloride residue is stored in a tightly closed container",
                f"{_cap(_names(acid_cl))} keeps reacting with moisture, giving HCl (and SO2 or CO); a tightly closed bottle of residue or "
                "a partly quenched mixture can build pressure and burst.",
                "Quench residues completely in the fume hood before collecting them; store only the original reagent bottle, dry, under "
                "nitrogen, and use a vented cap on any waste container that may still give off gas.",
                _rw(sub=[(r"\b(?:in(?:to)? )?(?:a |the )?tightly (?:capped|closed|sealed|stoppered)\b", "into a vented, labelled")],
                    sub_zh=[(r"拧紧|盖紧", "使用透气盖")]))
            break

    if metal_fire and not re.search(r"class d|dry sand|met-l-x|lith-x", text, re.I):
        add("emergency", "high", None, "No Class D extinguisher or dry sand for a reactive-metal fire",
            f"Fires of {_names(metal_fire)} cannot be put out with water or CO₂, which make them worse.",
            "Keep a Class D extinguisher or a bucket of dry sand within reach and know how to use it; never use water or CO₂ on a metal or hydride fire.")

    alkali = [c for c in chemicals if c["name"] in ("sodium metal", "potassium metal", "lithium metal")]
    for st in steps:
        if alkali and _used(re.compile(r"\bon (?:a |some )?(?:paper towels?|paper tissues?|tissue paper|filter paper)\b", re.I), st["text"]):
            add("sequence", "high", st["n"], "Reactive metal is cut on a paper towel",
                f"Paper holds moisture that reacts with {_names(alkali)} and the paper itself burns if the metal ignites.",
                "Cut the metal under mineral oil on a dry glass or ceramic dish with a clean dry knife, and keep scraps under oil until quenched.",
                _rw(sub=[(r"\bon (?:a |some )?(?:paper towels?|paper tissues?|tissue paper|filter paper)\b", "under mineral oil on a dry glass dish")],
                    sub_zh=[(r"(?:在)?(?:纸巾|滤纸|擦手纸)上", "在干燥玻璃皿中的矿物油下")]))
            break

    perox = _hz(chemicals, "peroxide former")
    if perox and not re.search(r"peroxide (?:test|strip)|test\w*\b[^.;]{0,30}\bperoxides?|peroxide-free|free of peroxides|freshly opened|inhibit", text, re.I):
        risky = re.compile(r"\bstill\b|\b" + _DISTIL + r"|half-empty|\bold\b[^.;]{0,20}\bbottle|expired|previously opened", re.I)
        st = next((x for x in steps if risky.search(x["text"]) and any(c["steps"] and min(c["steps"]) <= x["n"] for c in perox)), None)
        if st:
            add("sequence", "high", st["n"], "Peroxide-forming solvent is distilled without a peroxide test",
                f"{_cap(_names(perox))} forms explosive peroxides on storage, above all in old or opened bottles; distilling or boiling it down concentrates them.",
                "Test the solvent with peroxide test strips first, never distil an old or opened bottle that has not been tested, and never distil to dryness.")

    conc_sulfuric = "sulfuric acid" in names and _CONC_ACID.search(text)
    mixes = []
    if "piranha solution" in names or ("hydrogen peroxide" in names and conc_sulfuric):
        mixes.append(("piranha solution", r"H2O2|hydrogen peroxide|peroxide", r"H2SO4|sulfuric acid|sulphuric acid", "acid",
                      "Piranha solution: sulfuric acid is added to the peroxide",
                      r"(?:过氧化氢|双氧水)[^。]{0,40}(?:再|然后)[^。]{0,6}(?:加入|倒入)[^。]{0,15}浓?硫酸",
                      "在通风橱中先将浓硫酸倒入容器，再将过氧化氢缓慢加入硫酸中（切勿反过来），用量不变。"))
    if "aqua regia" in names or ("nitric acid" in names and "hydrochloric acid" in names and re.search(r"concentrated\s+(?:HNO3|nitric)", text, re.I)
                                 and re.search(r"concentrated\s+(?:HCl|hydrochloric)", text, re.I)):
        mixes.append(("aqua regia", r"HNO3|nitric acid", r"HCl|hydrochloric acid", "hydrochloric acid",
                      "Aqua regia: hydrochloric acid is added to the nitric acid",
                      r"硝酸[^。]{0,40}(?:再|然后)[^。]{0,6}(?:加入|倒入)[^。]{0,15}盐酸",
                      "在通风橱中先将浓盐酸倒入容器，再将浓硝酸缓慢加入盐酸中，用量不变。"))
    for mix, first, second, second_name, order_title, order_zh, order_text_zh in mixes:
        for st in steps:
            new, old = _reorder(st["text"], first, second, second_name)
            if new:
                add("sequence", "high" if mix == "piranha solution" else "medium", st["n"], order_title,
                    f"For {mix} the {'peroxide' if mix == 'piranha solution' else 'nitric acid'} goes slowly into the "
                    f"{'sulfuric acid' if mix == 'piranha solution' else 'hydrochloric acid'}; mixing the other way round heats unevenly "
                    "and can boil over or erupt.",
                    f"Put the {'concentrated sulfuric acid' if mix == 'piranha solution' else 'hydrochloric acid'} in the vessel first, in the fume hood, "
                    f"then add the {'hydrogen peroxide' if mix == 'piranha solution' else 'nitric acid'} slowly; never the reverse.",
                    _rw(match=re.escape(old), text=new, match_zh=order_zh, text_zh=order_text_zh))
                break
        dip = next((x for x in steps if re.search(r"\b(?:immerse|place|put|soak|dip)\w*\b[^.;]{0,60}\b(?:in|into)\b", x["text"], re.I)
                    and (re.search(mix.split()[0], x["text"], re.I) or re.search(r"solution|bath", x["text"], re.I))
                    and x["n"] > 1), None)
        if dip:
            organic = next((x for x in steps if x["n"] < dip["n"] and re.search(
                r"\b(?:rinse|wash|clean|wipe)\w*\b[^.;]*\b(?:acetone|isopropanol|IPA|ethanol|methanol|organic solvents?)\b", x["text"], re.I)), None)
            dried = organic and any(organic["n"] < x["n"] < dip["n"] and re.search(r"\bwater\b[^.;]*\bdr(?:y|ied)\b|\bdry\w* (?:completely|thoroughly)",
                                                                                 x["text"], re.I) for x in steps)
            if organic and not dried:
                add("sequence", "high", dip["n"], f"Organic solvent residue meets {mix}",
                    f"Step {organic['n']} leaves acetone or alcohol on the items, and {mix} reacts violently, even explosively, with organic solvents.",
                    f"Rinse off all solvent with water and dry the items completely before they go into the {mix}; never add organic solvents to it.")
        for st in steps:
            if _used(re.compile(r"\b(?:tightly\s+)?(?:capped|sealed|closed|stoppered)\b[^.;]{0,30}\b(?:bottle|container|jar|flask)", re.I), st["text"]) \
                    and re.search(r"\bstor\w*|\bkeep\b|\bsave\b|\bwaste\b|\btransfer\w*|\bpour\w*", st["text"], re.I) \
                    and (re.search(mix.split()[0], st["text"], re.I) or st["n"] == steps[-1]["n"]):
                add("waste", "high", st["n"], f"{_cap(mix)} is kept in a closed container",
                    f"{_cap(mix)} keeps giving off gas; in a capped bottle the pressure builds until the bottle bursts.",
                    OXIDISING_MIX_WASTE, _CLOSED_RW)
                wrong_route = True
                break

    tollens = "tollens' reagent" in names or ("silver nitrate" in names and "ammonia" in names)
    if tollens:
        st = next((x for x in steps if re.search(r"\bstor\w*|\bkeep\w* (?:it |them )?for\b|\bsave\b|for (?:next|later|future)", x["text"], re.I)), None)
        if st:
            add("waste", "high", st["n"], "Tollens' reagent is stored",
                "Ammoniacal silver solution forms explosive silver compounds on standing, so it must never be kept.",
                "Make only the amount needed, use it at once, and destroy any leftover straight away with dilute nitric acid.",
                _rw(match=r"\bstor\w*|\bkeep\w* (?:it |them )?for\b|\bsave\b|for (?:next|later|future)",
                    text="Make only the Tollens' reagent you need, use it at once, and destroy any leftover immediately with dilute nitric acid; "
                         "never store it (it forms explosive silver compounds).",
                    match_zh=r"保存|储存|存放|留到|下周|下次",
                    text_zh="只配制需要的量并立即使用，剩余的托伦试剂立即用稀硝酸销毁；切勿储存（会生成易爆的银化合物）。"))
            wrong_route = True

    if "nitric acid" in names and "sulfuric acid" in names and re.search(r"nitrat", text, re.I) and _CONC_ACID.search(text):
        st = next((x for x in steps if re.search(r"\badd\w*\b[^.;]*\b(?:nitrating|mixed)\b", x["text"], re.I)), None) or \
            next((x for x in steps if re.search(r"HNO3|nitric", x["text"], re.I) and re.search(r"H2SO4|sulfuric", x["text"], re.I)), None)
        upto = "\n".join(x["text"] for x in steps if st and x["n"] <= st["n"])
        if st and not re.search(r"\bice\b|ice[- ]water|ice[- ]bath|\b0\s*(?:-|–|to)\s*\d{1,2}\s*°?\s*C|below\s+\d{1,2}\s*°?\s*C|"
                                r"\bcool(?:ed|ing)?\b[^.;]{0,20}\b(?:in|to|with)\b", upto, re.I):
            add("sequence", "high", st["n"], "Nitration is not cooled",
                "Mixing concentrated nitric and sulfuric acids with an organic compound is strongly exothermic; without cooling the "
                "temperature can run away, giving toxic fumes, over-nitration or an explosion.",
                "Cool the substrate solution and the nitrating acid in an ice-water bath and add the acid dropwise, keeping the mixture "
                "at 0–10 °C with a thermometer in it.")

    hf = names.get("hydrofluoric acid")
    if hf and hf["steps"]:
        # v11: every glass vessel that holds the HF sample, up to the waste step: the residue still holds fluoride, so the
        # volumetric flask it is made up in must be plastic too (SOP_19 step 4)
        glass = re.compile(r"\b(?:borosilicate|pyrex)\b|\bglass(?:ware)?\b(?!\s+(?:rod|wool))|(?<!PFA or polypropylene )\bvolumetric flasks?\b", re.I)
        first_hf = min(hf["steps"])
        glass_steps = [st["n"] for st in steps if (st["n"] <= max(hf["steps"]) + 1 or st["n"] > first_hf) and _used(glass, st["text"])
                       and not re.search(r"\b(?:PTFE|teflon|PFA|polypropylene|polyethylene|plastic)\b", st["text"], re.I)]
        # v13: one finding for every glass step (it was reported once per step); each of them is rewritten
        for st in [x for x in steps if glass_steps and x["n"] == glass_steps[0]]:
                add("sequence", "high", st["n"], "Hydrofluoric acid is used in glassware",
                    "HF dissolves glass, so the vessel can weaken and fail, releasing hot acid, and the sample picks up silicon.",
                    "Use PTFE (Teflon), polypropylene or other HF-resistant plastic ware for every step that holds HF.",
                    _rw(sub=[(r"\b(?:borosilicate |pyrex )?glass (beaker|flask|vessel|container|dish)", r"PTFE (Teflon) or polypropylene \1"),
                             (r"(?<!PFA or polypropylene )\bvolumetric flask", "PFA or polypropylene volumetric flask")],
                        sub_zh=[(r"(?:硼硅)?玻璃(烧杯|烧瓶|容器|皿)", r"PTFE（特氟龙）或聚丙烯\1"), (r"(?<!聚丙烯)容量瓶", "PFA或聚丙烯容量瓶")]))
                if len(glass_steps) > 1:
                    out[-1]["also_steps"] = glass_steps[1:]
                    out[-1]["detail"] += f" (Steps {', '.join(map(str, glass_steps))}.)"
        if not re.search(r"calcium gluconate", text, re.I):
            add("emergency", "high", None, "No calcium gluconate gel for HF exposure",
                "Hydrofluoric acid burns may not hurt at first but go deep and can stop the heart; calcium gluconate gel is the first aid.",
                "Keep unexpired calcium gluconate gel at the bench; after any contact rinse for 5 minutes, apply the gel, and call emergency services.")

    cy = names.get("sodium cyanide")
    if cy and cy["steps"]:
        for st in steps:
            if st["n"] >= min(cy["steps"]) and _used(re.compile(r"\bacid(?:ic)? waste\b", re.I), st["text"]):
                add("waste", "high", st["n"], "Cyanide waste goes into an acid waste container",
                    "Cyanide meeting the acid in that container releases deadly hydrogen cyanide gas.",
                    "Collect all cyanide-containing layers and rinses in a separate, labelled cyanide waste container kept alkaline (pH above 10).",
                    _rw(sub=[(r"\b(?:the |an? )?acid(?:ic)? waste (?:carboy|container|bottle|drum|jar)\b",
                              "a separate, labelled cyanide waste container kept alkaline (pH above 10)")],
                        sub_zh=[(r"酸性?废液(?:桶|瓶|容器)", "单独标注、保持碱性（pH > 10）的含氰废液桶")]))
                wrong_route = True
                break

    az = names.get("sodium azide")
    if az:
        for st in steps:
            if _used(re.compile(r"\b(?:stainless[- ]steel|steel|metal)\s+(?:spatula|scoop|spoon)|" + _ZH_METAL_TOOL, re.I), st["text"]):
                add("sequence", "high", st["n"], "Sodium azide is handled with a metal spatula",
                    "Azide forms shock-sensitive heavy-metal azides on metal surfaces.",
                    "Use a plastic or ceramic spatula, and keep azide away from metal tools, drains and heavy-metal salts.",
                    _rw(sub=[(r"\b(?:stainless[- ]steel|steel|metal)\s+(spatula|scoop|spoon)", r"plastic or ceramic \1")],
                        sub_zh=[(_ZH_METAL_TOOL, "塑料或陶瓷药匙")]))
                break
        halo = [c for c in halogenated if c["steps"]]
        if halo:
            add("sequence", "high", _first_step(halo, steps), f"Sodium azide is used with {halo[0]['name']}",
                f"Azide and {_names(halo)} form diazidomethane and related compounds, which can explode.",
                "Never let azide meet dichloromethane or chloroform: extract with ethyl acetate or ether instead, and keep halogenated "
                "solvents out of azide waste.")

    pd = names.get("palladium on carbon")
    if pd and pd["steps"]:
        for st in steps:
            if st["n"] >= min(pd["steps"]) and _used(re.compile(r"completely dry|(?:cake|catalyst|solid) (?:is |becomes )?dry\b|suck\w* (?:it )?dry|"
                                                               r"pull\w* air through[^.;]*dry", re.I), st["text"]):
                add("sequence", "high", st["n"], "Palladium on carbon is allowed to dry",
                    "Spent Pd/C holds hydrogen and solvent; once it dries in air it can glow and ignite the filter paper and solvent vapour.",
                    "Keep the filter cake wet with solvent or water at all times, never pull air through it to dryness, and move it straight into "
                    "a labelled container under water.",
                    _rw(sub=[(r",?\s*\buntil the filter cake is completely dry\b", ", keeping the filter cake wet with solvent at all times (never let it dry)"),
                             (r"\bcompletely dry\b", "still wet (never let the catalyst dry)")],
                        sub_zh=[(r"(?:完全)?(?:抽干|干燥|晾干)", "保持湿润（绝不能让催化剂变干）")]))
                break

    carbonate = [c for c in chemicals if c["name"] in ("sodium hydrogen carbonate", "sodium carbonate")]
    if any(_VENTED.search(x["text"]) for x in steps if any(x["n"] in c["steps"] for c in carbonate)):
        carbonate = []                         # the SOP already warns about the pressure at the first carbonate wash
    for st in steps:
        prev = next((x for x in reversed(steps) if x["n"] < st["n"]), None)
        nxt = next((x for x in steps if x["n"] > st["n"]), None)
        funnel = _SEP_FUNNEL.search(st["text"]) or (prev and _SEP_FUNNEL.search(prev["text"]) and re.search(r"\bwash|\bextract", st["text"], re.I))
        said = any(f["step"] == st["n"] and "without venting" in f["title"] for f in out)
        if carbonate and funnel and any(st["n"] in c["steps"] for c in carbonate) and not said \
                and not (_VENTED.search(st["text"]) or (nxt and _VENTED.search(nxt["text"]))):
            add("sequence", "medium", st["n"], "Carbonate wash in a separatory funnel needs venting",
                "Carbonate neutralising acid gives carbon dioxide, which builds pressure in a stoppered funnel and can blow out the stopper.",
                "Swirl first without the stopper until fizzing slows, then stopper, invert and open the stopcock after every shake, "
                "stem pointed away from people in the fume hood.")
            break

    bh = names.get("sodium borohydride")
    for st in steps:
        if bh and _used(re.compile(r"\bin (?:one|a single) portion\b|\ball at once\b", re.I), st["text"]):
            add("sequence", "medium", st["n"], "Sodium borohydride is added in one portion",
                "Borohydride in methanol or water gives hydrogen and heat; added all at once it can foam over.",
                "Add it in small portions with stirring and ice cooling in the fume hood, away from flames.",
                _rw(sub=[(r"\bin (?:one|a single) portion\b|\ball at once\b", "in small portions with ice cooling")],
                    sub_zh=[(r"一次性(?:全部)?加入", "分批少量加入并用冰浴冷却")]))
            break

    socl = names.get("thionyl chloride")
    if socl and socl["steps"]:
        for st in steps:
            if st["n"] > min(socl["steps"]) and _used(re.compile(r"\b(?:wash|rinse)\w*\b[^.;]{0,40}\bwith (?:tap |cold )?water\b", re.I), st["text"]):
                add("sequence", "high", st["n"], "Thionyl chloride residue is washed with water",
                    "Thionyl chloride left on the glassware reacts violently with water, spraying hydrogen chloride and sulfur dioxide.",
                    "In the fume hood, rinse the glassware first with a little dry solvent into a beaker of cold sodium bicarbonate solution, "
                    "then wash it with water.",
                    _rw(sub=[(r"\b(?:wash|rinse)\w* the glassware immediately with tap water in the sink\b",
                              "rinse the glassware in the fume hood with a little dry dichloromethane into a beaker of cold sodium bicarbonate "
                              "solution, then wash it with water")],
                        sub_zh=[(r"(?:立即)?用自来水(?:在水槽中|在水槽里)?(?:冲洗|清洗)",
                                 "先在通风橱中用少量干燥二氯甲烷冲洗到冷的碳酸氢钠溶液中，再用水清洗")]))
                break

    mg = names.get("magnesium")
    if mg and mg["steps"] and (re.search(r"grignard", text, re.I) or "bromobenzene" in names) and perox \
            and not _INERT.search(text) and not re.search(r"drying tube|guard tube|CaCl2 tube", text, re.I):
        add("sequence", "high", min(mg["steps"]), "Grignard reaction without dry, inert conditions",   # v11: high, so the AI keeps it
            "Grignard reagents are destroyed by moisture and air, and the ether solvent is extremely flammable; the SOP does not say how "
            "water and air are kept out.",
            "Use oven- or flame-dried glassware assembled while hot, protect it with a drying tube or a nitrogen line, and keep all flames "
            "away once the ether is out.")

    sil = names.get("silica gel")
    for st in steps:
        if sil and _used(re.compile(r"\b(?:dry )?silica(?: gel)? powder\b|\bdry silica\b", re.I), st["text"]) \
                and (re.search(r"open (?:lab )?bench|on the bench", st["text"], re.I) or not _VENT.search(text)):
            add("ventilation", "medium", st["n"], "Silica gel dust is handled on the open bench",
                "Fine silica dust is easily breathed in and irritates the lungs.",
                "Weigh, pour and slurry dry silica gel in the fume hood.",
                _rw(sub=[(r"\bon the open (?:lab )?bench\b", "in the fume hood")], sub_zh=[(r"(?:在)?开放(?:的)?实验台(?:上)?", "在通风橱内")]))
            break

    for st in steps:
        if _used(re.compile(r"\bUV lamp|ultraviolet lamp|\b(?:254|365)\s?nm\b", re.I), st["text"]) \
                and not re.search(r"UV[- ](?:protective|blocking|safety|rated)|face shield|UV goggles", text, re.I):
            add("ppe", "medium", st["n"], "UV lamp used without UV eye protection",
                "Short-wave UV light (254 nm) can burn the eyes and skin within minutes.",
                "View plates only through the lamp's UV-blocking window or wear UV-rated safety glasses, and never look at the lamp directly.")
            break

    # Waste sent the wrong way: hazardous liquids down the sink, contaminated solids in the general bin
    serious = _hz(chemicals, "corrosive", "toxic", "carcinogen", "acutely toxic", "flammable", "halogenated", "oxidiser", "pyrophoric")
    for s in steps:
        t = s["text"]
        before = [c for c in serious if c["steps"] and min(c["steps"]) <= s["n"]]
        if not before:
            continue
        if _used(_SINK, t) and not re.search(r"neutrali[sz]|\bwater\b[^.;]{0,15}\bonly\b|rinse water", t, re.I):
            add("waste", "high", s["n"], "Hazardous waste is poured down the sink",
                f"The solution still holds {_names(before)}; pouring it down the sink can damage the drains and is not allowed for chemical waste.",
                " ".join(sorted({c["waste"] for c in before if c["waste"]})) or "Collect it in the labelled chemical waste container.", _SINK_RW)
            wrong_route = True
        if _used(_GENERAL_BIN, t):
            pyro = [c for c in before if "pyrophoric" in c["hazards"]]
            add("waste", "high" if pyro else "medium", s["n"], "Contaminated material goes into the general bin",
                (f"Spent {_names(pyro)} can dry out and ignite the bin. " if pyro else "")
                + f"Filter paper, gloves or solids that held {_names(before)} carry chemical residue and must not go into the general bin.",
                ("Keep the spent catalyst wet with water in a labelled container and hand it in as catalyst waste." if pyro else
                 "Put contaminated solids in the labelled solid chemical waste container."), _BIN_WET_RW if pyro else _BIN_RW)
            wrong_route = True

    # Waste: a destination must be named; "Discard the aqueous layer" alone is not enough.
    if wrong_route:
        pass
    elif not (chemicals or any(_DISCARD_STEP.search(s["text"]) for s in steps)):
        pass                                   # nothing to dispose of that the review knows about (see the notices)
    elif chemicals and not (hazardous or unknown):
        pass                                   # only low-hazard chemicals such as table salt
    elif not _WASTE_DEST.search(text):
        streams = sorted({c["waste"] for c in hazardous if c["waste"]})
        discard = next((s for s in steps if _DISCARD_STEP.search(s["text"])), None)
        what = f"Step {discard['n']} says “{_DISCARD_STEP.search(discard['text']).group(0)}” but not where. " if discard else ""
        add("waste", "high" if (hazardous or halogenated) else "medium", discard["n"] if discard else steps[-1]["n"],
            "No waste disposal instructions",
            what + "The SOP does not name a container for the residues, layers, filtrates and rinses.",
            " ".join(streams) if streams else "Name the waste container for each residue and rinse, following your lab's waste rules.")
    elif halogenated and not re.search(r"(?<!non-)(?<!non )(?<!非)(?<!不含)halogen|(?<!非)(?<!不含)卤代", text, re.I):
        add("waste", "medium", _first_step(halogenated, steps), "Halogenated waste is not kept separate",
            f"{_cap(_names(halogenated))} must go in the halogenated solvent waste, but the SOP does not say so.", HALO_WASTE)

    # Emergency
    if ((hazardous or unknown) or (heat_steps and not chemicals)) and not _EMERG.search(text):
        bits = ["Read the SDS for each chemical before starting.", "Know where the eyewash, safety shower, spill kit and fire extinguisher are."]
        if corrosive:
            bits.append("For skin or eye contact, rinse with running water for at least 15 minutes and get medical help.")
        if any(c["name"] == "hydrofluoric acid" for c in chemicals):
            bits.append("Apply calcium gluconate gel after rinsing and call emergency services.")
        if metal_fire:
            bits.append("For a fire involving the metal or hydride use a Class D extinguisher or dry sand, never water or CO₂; leave if it spreads.")
        elif flammable:
            bits.append("For a small solvent fire, switch off the heat and use a CO₂ extinguisher; leave if it spreads.")
        add("emergency", "high" if (corrosive or toxic or reactive_hz) else "medium", None, "No emergency information",
            "The SOP gives no spill, exposure or fire response.", " ".join(bits))
    return out


# --------------------------------------------------------------------------- safe SOP

def _cap(s):
    return s[:1].upper() + s[1:]


def _item(text, kind="original", refs=None):
    return {"text": text, "kind": kind, "refs": refs or []}


_TO_AUTHOR = re.compile(r"^(?:give|state|specify|add the expected|add (?:the|a) (?:target|expected)|name the|check whether|"
                        r"tell students|include|mention|say how)\b", re.I)


def _for_reader(fix):
    """FIX-04: a fix written to the SOP's author ("Give the target temperature ...") is a gap to fill before use, so the
    revision shows it as such instead of as an instruction to the student."""
    return f"[To complete before use: {fix[0].lower() + fix[1:]}]" if _TO_AUTHOR.match(fix or "") else fix


def _mark_steps(revised, findings, not_reviewed=()):
    """v12: mark procedure steps whose warning must survive export: steps the AI did not review (a part that failed or was
    skipped) and steps with a high-risk sequence or waste issue that the revision left as written."""
    proc = next((sec for sec in revised["sections"] if sec.get("numbered")), None)
    if not proc:
        return revised
    # a high finding that says how to rewrite its step (the step itself is unsafe), whose rewrite did not take
    risky = {n for f in findings if f.get("severity") == "high" and f.get("rewrite") and f.get("step") is not None
             for n in [f["step"]] + list(f.get("also_steps") or [])}
    items = proc["items"]
    for i, it in enumerate(items):
        if it.get("n") is None or it.get("kind") == "added":
            continue
        notes = [c for c in it.get("notes") or [] if c not in ("not_reviewed", "unchanged")]
        if it["n"] in set(not_reviewed):
            notes.append("not_reviewed")
        if it["n"] in risky and it["kind"] == "original":
            notes.append("unchanged")
        if notes:
            it["notes"] = notes
        else:
            it.pop("notes", None)
    return revised


def build_revised(title, steps, chemicals, findings):
    kinds = set()
    if any("peroxide former" in c["hazards"] or c["name"] == "3-chloroperoxybenzoic acid" for c in chemicals):
        kinds.add("peroxide")
    if any(c["name"] == "sodium azide" or "azide" in c["name"] for c in chemicals):
        kinds.add("azide")
    if any("cyanide" in c["name"] for c in chemicals):
        kinds.add("cyanide")
    by_cat = {}
    for f in findings:
        by_cat.setdefault(f["category"], []).append(f)
    hazardous = [c for c in chemicals if c["hazards"]]
    sections = []

    hazard_items = [_item(f"{_cap(c['as_written'])}: {', '.join(h for h in c['hazards'] if h != 'halogenated')}"
                          + (" (GHS classification from PubChem)." if c.get("known_from") == "PubChem" else ".")
                          + (f" {c['note']}" if c["note"] else ""), "added") for c in hazardous]
    unknown = [c["as_written"] for c in chemicals if not c["known"]]
    if unknown:
        hazard_items.append(_item(f"Check the SDS for {', '.join(unknown)}: "
                                  + ("it is" if len(unknown) == 1 else "they are") + " not in the built-in hazard list.", "added"))
    if hazard_items:
        sections.append({"heading": "Hazards", "items": hazard_items})

    before = [_item(f["fix"], "added", [f["id"]]) for f in by_cat.get("ppe", []) + by_cat.get("ventilation", [])]
    gas = [f for f in by_cat.get("sequence", []) if f["step"] is None]
    before += [_item(f["fix"], "added", [f["id"]]) for f in gas]
    if before:
        sections.append({"heading": "Before you start", "items": before})

    proc = []
    for s in steps:
        step_findings = [f for f in by_cat.get("sequence", []) if f["step"] == s["n"]]
        text, rewrote = s["text"], []
        for f in (x for x in findings if (x["step"] == s["n"] or s["n"] in (x.get("also_steps") or ())) and x.get("rewrite")):
            new = _apply_rewrite(text, f["rewrite"], zh=is_chinese(text))
            if new != text:
                text, rewrote = new, rewrote + [f["id"]]
        if any(x["step"] == s["n"] for x in findings):
            safer = _defuse(text, kinds, is_chinese(text))         # FIX-05: no unsafe wording left in a flagged step
            if safer != text:
                text, rewrote = safer, rewrote + [next(x["id"] for x in findings if x["step"] == s["n"])]
        if rewrote:
            item = _item(text, "revised", rewrote)
            item["was"] = s["text"]
        else:
            item = _item(s["text"])
        item["n"] = s["n"]
        proc.append(item)
        for f in step_findings:
            if f["id"] not in rewrote:
                proc.append(_item(_for_reader(f["fix"]), "added", [f["id"]]))
        waste_here = [f for f in by_cat.get("waste", []) if f["step"] == s["n"] and "Step" in f["detail"][:6]]
        for f in waste_here:
            proc.append(_item("Put this into the labelled waste container named under Waste disposal, not the sink.", "added", [f["id"]]))
    sections.append({"heading": "Procedure", "items": proc, "numbered": True})

    if by_cat.get("waste"):
        f = by_cat["waste"][0]
        streams = sorted({f"{c['as_written']}: {c['waste']}" for c in hazardous if c["waste"]})
        items = [_item(s, "added", [f["id"]]) for s in streams] or [_item(f["fix"], "added", [f["id"]])]
        items.append(_item("Label every waste container with its contents and date; never pour chemicals down the sink.", "added", [f["id"]]))
        sections.append({"heading": "Waste disposal", "items": items})

    if by_cat.get("emergency"):
        items = [_item(x.strip(), "added", [f["id"]]) for f in by_cat["emergency"]
                 for x in re.split(r"(?<=\.)\s+", f["fix"]) if x.strip()]
        sections.append({"heading": "Emergency response", "items": items})

    base = re.sub(r"\s*\((?:safety-reviewed|suggested revision)\)\s*$", "", title or "Lab procedure")
    return {"title": base + " (suggested revision)", "sections": sections}


def revised_to_markdown(revised):
    lines = [f"# {revised['title']}", "", f"> {REVIEW_NOTICE['en']}", "",
             "_Additions from the SafeSOP review are marked **[Added]**; changed steps are marked **[Revised]**._", ""]
    for sec in revised["sections"]:
        lines += [f"## {sec['heading']}", ""]
        n = 0
        for item in sec["items"]:
            tag = {"added": "**[Added]** ", "revised": "**[Revised]** "}.get(item["kind"], "")
            if sec.get("numbered") and item["kind"] == "added":
                lines.append(f"   - {tag}{item['text']}" if n else f"- {tag}{item['text']}")
                continue
            n = item.get("n") or n + 1
            bullet = f"{n}." if sec.get("numbered") else "-"
            lines.append(f"{bullet} {tag}{item['text']}")
            if item.get("was"):
                lines.append(f"   _Original: ~~{item['was']}~~_")
            for code in item.get("notes") or []:
                if code in DOCX_TEXT["en"]:
                    lines.append(f"   _{DOCX_TEXT['en'][code].strip()}_")
        lines.append("")
    return "\n".join(lines)


REVIEW_NOTICE = {
    "en": "Suggested revision for review: a lab supervisor or safety officer must check it against the real reagents, "
          "concentrations, equipment and local rules before use. It is not a safety approval.",
    "zh": "建议修订稿，需由实验室负责人或安全员结合实际试剂、浓度、设备和本地规程复核后才能使用；不是安全批准。",
}

DOCX_TEXT = {
    "en": {"note": "Text added by the SafeSOP review is green and marked [Added]; changed steps are amber and marked [Revised]. "
                   "Check every change against the SDS and your lab's rules before use.",
           "review": REVIEW_NOTICE["en"],
           "added": "[Added] ", "revised": "[Revised] ", "original": "  (Original: {})",
           "not_reviewed": "  (Not reviewed by the AI: rule check only.)",
           "unchanged": "  (Not rewritten: this step still has a high-risk issue. Change it as the issue list says before use.)",
           "sds_title": "Reagent safety summaries (from PubChem)",
           "sds_note": "Summary of public PubChem data. Read the supplier's SDS for the exact product you use.",
           "cols": ("Reagent", "Signal and main hazards", "b.p. / flash point", "Full SDS"),
           "not_found": "No safety data found for this name.", "more": "; +{} more",
           "not_hazardous": "Not classified as hazardous", "no_ghs": "No GHS classification on PubChem"},
    "zh": {"note": "SafeSOP 审核新增的内容为绿色并标记 [新增]；修改过的步骤为橙色并标记 [修改]。使用前请对照 SDS 和本实验室的规定逐条核对。",
           "review": REVIEW_NOTICE["zh"],
           "added": "[新增] ", "revised": "[修改] ", "original": "  （原文：{}）",
           "not_reviewed": "  （AI 未复核，仅规则检查）",
           "unchanged": "  （本步骤未改写，仍有高风险问题，使用前须按问题清单修改）",
           "sds_title": "试剂安全信息摘要（来自 PubChem）",
           "sds_note": "根据 PubChem 公开数据整理。请以所用产品供应商提供的 SDS 为准。",
           "cols": ("试剂", "信号词和主要危害", "沸点 / 闪点", "完整 SDS"),
           "not_found": "没有找到这个名称的安全数据。", "more": "；另有 {} 条",
           "not_hazardous": "未归类为危险品", "no_ghs": "PubChem 上没有 GHS 分类"},
}
CJK_FONT = "Microsoft YaHei"


def _set_east_asian_font(doc, name=CJK_FONT):
    """Word picks the font for Chinese characters from w:eastAsia; without it, Chinese text falls back to whatever
    the reader's Word chooses, which often looks wrong."""
    from docx.oxml.ns import qn
    for style_name in ("Normal", "Title", "Heading 1", "Heading 2", "List Bullet", "List Bullet 2", "Table Grid"):
        try:
            style = doc.styles[style_name]
        except KeyError:
            continue
        rpr = style.element.get_or_add_rPr()
        fonts = rpr.find(qn("w:rFonts"))
        if fonts is None:
            fonts = rpr.makeelement(qn("w:rFonts"), {})
            rpr.insert(0, fonts)
        fonts.set(qn("w:eastAsia"), name)


def file_stem(title, limit=80):
    """A file name from a title: letters, digits, spaces, - and _ only, cut at a word boundary (no "safety-reviewe")."""
    name = re.sub(r"\s+", " ", "".join(ch if ch.isalnum() or ch in " -_" else " " for ch in title or "")).strip()
    if len(name) > limit:
        cut = name[:limit]
        name = cut[:cut.rfind(" ")] if " " in cut[limit // 2:] else cut
    return name.strip() or "SOP"


def revised_to_docx(revised, sds=None, lang="en"):
    from docx import Document
    from docx.shared import Pt, RGBColor

    words = DOCX_TEXT["zh" if lang == "zh" else "en"]
    doc = Document()
    doc.styles["Normal"].font.size = Pt(11)
    if lang == "zh":
        _set_east_asian_font(doc)
    doc.add_heading(revised["title"], level=1)
    foot = doc.sections[0].footer.paragraphs[0]           # on every page, so a printed page is never mistaken for an approval
    fr = foot.add_run(words["review"])
    fr.font.size = Pt(8)
    review = doc.add_paragraph()
    rr = review.add_run(words["review"])
    rr.bold = True
    rr.font.color.rgb = RGBColor(0xB3, 0x26, 0x1E)
    note = doc.add_paragraph()
    run = note.add_run(words["note"])
    run.italic = True
    colours = {"added": RGBColor(0x1B, 0x62, 0x39), "revised": RGBColor(0x8A, 0x55, 0x00)}
    for sec in revised["sections"]:
        doc.add_heading(sec["heading"], level=2)
        started, n = False, 0
        for item in sec["items"]:
            if sec.get("numbered") and item["kind"] == "added":
                # an added note never takes a step number (no second "1." before the first step)
                p = doc.add_paragraph(style="List Bullet 2" if started else "List Bullet")
            elif sec.get("numbered"):
                started = True
                n = item.get("n") or n + 1          # keep the handout's own step numbers
                p = doc.add_paragraph()
                p.paragraph_format.left_indent = Pt(18)
                p.paragraph_format.first_line_indent = Pt(-18)
                p.add_run(f"{n}. ")
            else:
                p = doc.add_paragraph(style="List Bullet")
            if item["kind"] in colours:
                tag = p.add_run(words["added"] if item["kind"] == "added" else words["revised"])
                tag.bold = True
                tag.font.color.rgb = colours[item["kind"]]
                body = p.add_run(item["text"])
                body.font.color.rgb = colours[item["kind"]]
            else:
                p.add_run(item["text"])
            if item.get("was"):
                old = p.add_run(words["original"].format(item["was"]))
                old.font.strike = True
                old.font.color.rgb = RGBColor(0x6B, 0x75, 0x70)
            for code in item.get("notes") or []:          # v12: unreviewed / still-unsafe steps keep their warning in Word
                if code in words:
                    w = p.add_run(words[code])
                    w.italic = True
                    w.font.color.rgb = RGBColor(0xB4, 0x23, 0x18) if code == "unchanged" else RGBColor(0x6B, 0x75, 0x70)
    if sds:
        _sds_appendix(doc, sds, words)
    _keep_table_rows_whole(doc)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


SDS_LABELS = [("first_aid", "First aid"), ("storage", "Storage"), ("spill", "Spills"), ("disposal", "Disposal"),
              ("fire", "Fire fighting")]


def _add_hyperlink(paragraph, url, text):
    """A clickable link in a python-docx paragraph."""
    from docx.oxml.shared import OxmlElement, qn
    from docx.opc.constants import RELATIONSHIP_TYPE
    r_id = paragraph.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), r_id)
    run = OxmlElement("w:r")
    props = OxmlElement("w:rPr")
    for tag, val in (("w:color", "1F5FAD"), ("w:u", "single")):
        el = OxmlElement(tag)
        el.set(qn("w:val"), val)
        props.append(el)
    run.append(props)
    t = OxmlElement("w:t")
    t.text = text
    run.append(t)
    link.append(run)
    paragraph._p.append(link)


def _prop(value):
    """A property for a table cell: '–' for a missing value (never 'None')."""
    v = "" if value is None else str(value).strip()
    return "–" if v.lower() in ("", "none", "null", "n/a", "nan") else v


def _keep_table_rows_whole(doc):
    """Every table row stays on one page (w:cantSplit) and the first row repeats as a header on each page (w:tblHeader)."""
    from docx.oxml.shared import OxmlElement, qn
    for table in doc.tables:
        for i, row in enumerate(table.rows):
            tr_pr = row._tr.get_or_add_trPr()
            if tr_pr.find(qn("w:cantSplit")) is None:
                tr_pr.append(OxmlElement("w:cantSplit"))
            if i == 0 and tr_pr.find(qn("w:tblHeader")) is None:
                tr_pr.append(OxmlElement("w:tblHeader"))


def _sds_appendix(doc, records, words=None):
    """One compact table: what the hazard is and where the full SDS is. The full sheets stay one click away."""
    from docx.shared import Pt, RGBColor
    words = words or DOCX_TEXT["en"]
    doc.add_heading(words["sds_title"], level=1)
    note = doc.add_paragraph().add_run(words["sds_note"])
    note.italic = True
    note.font.size = Pt(9)
    table = doc.add_table(rows=1, cols=4)
    table.style = "Table Grid"
    for cell, text in zip(table.rows[0].cells, words["cols"]):
        cell.text = ""
        run = cell.paragraphs[0].add_run(text)
        run.bold = True
        run.font.size = Pt(9)
    for rec in records:
        row = table.add_row().cells
        name = row[0].paragraphs[0]
        name.add_run(rec.get("label") or rec.get("name") or "Reagent").bold = True
        if rec.get("cas"):
            name.add_run(f"\nCAS {rec['cas']}")
        hz = row[1].paragraphs[0]
        if not rec.get("found"):
            hz.add_run(rec.get("reason_text") or words["not_found"])
        else:
            if rec.get("signal"):
                r = hz.add_run(rec["signal"] + " ")
                r.bold = True
                r.font.color.rgb = RGBColor(0xB3, 0x26, 0x1E) if rec["signal"].lower() == "danger" else RGBColor(0x8A, 0x55, 0x00)
            hazards = [h for h in rec.get("hazards") or [] if "+" not in h["code"]]
            if hazards:
                hz.add_run("; ".join(f"{h['code']} {h['text']}" for h in hazards[:3])
                           + (words["more"].format(len(hazards) - 3) if len(hazards) > 3 else ""))
            else:
                hz.add_run(words["not_hazardous"] if (rec.get("ghs_note") or "").lower().startswith("reported as not meeting")
                           else words["no_ghs"])
        props = rec.get("properties") or {}
        row[2].paragraphs[0].add_run(" / ".join(re.sub(r"\s*\(.*?\)", "", _prop(props.get(k))).strip()
                                                for k in ("boiling_point", "flash_point")))
        links = rec.get("links") or {}
        lp = row[3].paragraphs[0]
        for i, (label, key) in enumerate((("PubChem", "pubchem"), ("Sigma", "sigma"), ("Fisher", "fisher"))):
            if links.get(key):
                if i:
                    lp.add_run(" · ")
                _add_hyperlink(lp, links[key], label)
        for cell in row:
            for para in cell.paragraphs:
                for run in para.runs:
                    run.font.size = Pt(9)


# --------------------------------------------------------------------------- Claude review

CLAUDE_MODEL = os.environ.get("SAFESOP_CLAUDE_MODEL", "claude-sonnet-5-5")

_PROMPT = """You are a university laboratory safety officer reviewing a student SOP.
Below are the SOP steps, the chemicals, equipment and conditions found in it, and findings from an automatic rule check.
Review the SOP yourself. Keep correct rule findings, drop wrong ones and add anything they missed in five areas:
ppe, ventilation, sequence (step order, conditions, pressure, heating), waste, emergency.
Each rule finding has an id (F1, F2 ...). When you keep one, keep its id, even if you reword it; give findings you add
the ids A1, A2 .... Never drop or downgrade a rule finding whose severity is "high": keep it with severity "high".
If a rule finding that is not "high" is wrong, leave it out and list its id in "drop_rule_ids"; never write notes to us
(such as "remove this finding" or "not applicable") in any title, detail or fix.
Then write a safer version of the SOP for the person doing the experiment. Keep every original step's wording and number
("n") unless you change it; mark text you add as "added" and steps you change as "revised". Rewrite any step that itself
tells the reader to do something unsafe (for example pouring chemicals down the sink, not venting a separatory funnel, an
open flame near flammable solvents) as "revised", instead of leaving it as it is: delete or replace the unsafe words
themselves (such as "on the open bench", "without boiling chips", "nearly to dryness", "with a metal spatula", "do not
vent"); never keep them and add a correction after them. The revised SOP must have these sections in this order:
Hazards; Before you start (all protective equipment, ventilation and preparation); Procedure; Waste disposal; Emergency
response. Never put protective equipment or "before starting" items into the Procedure or after its last step. Where a
value the SOP needs is missing, write "[to be specified by the instructor: ...]" in the step instead of telling the reader
to state or specify it. Things worth checking that rules miss: solvents evaporated on a
hot plate, separatory funnels that need venting, gas cylinders, step numbers that the text refers to. Do not invent
quantities or conditions the SOP does not give. Before you add a finding, check the
SOP text: do not report a gap the SOP already states (protective equipment, fume hood, quantities, temperatures, venting,
waste containers, emergency equipment). Do not report the same problem twice in other words. For a low-hazard SOP (salt,
sugar or water only) or one where the rule check found nothing, add a finding only for a clearly unsafe step. Mixing orders: acid into water; hydrogen peroxide slowly into sulfuric acid for
piranha solution; nitric acid slowly into hydrochloric acid for aqua regia; never the reverse. {language}

Return ONLY a JSON object with this shape:
{{"findings": [{{"id": "F1", "category": "ppe|ventilation|sequence|waste|emergency", "severity": "high|medium|low",
  "step": <step number or null>, "title": "<short>", "detail": "<what is wrong and why>", "fix": "<what to do>",
  "quote": "<the exact words of that step the finding is about, copied from the input; empty for whole-SOP findings>"}}],
 "drop_rule_ids": ["<ids of wrong rule findings that are not high>"],
 "revised": {{"title": "<title> (suggested revision)", "sections": [{{"heading": "<heading>", "numbered": <true for the procedure>,
  "items": [{{"text": "<sentence>", "kind": "original|added|revised", "n": <step number for original or revised steps>, "refs": ["F1"], "was": "<original wording, only for revised>"}}]}}]}}{extra_shape}}}

INPUT:
"""

_LANG_EN = "Write in English."
_LANG_ZH = ("Write every title, detail, fix, heading and SOP sentence in Simplified Chinese (简体中文). Translate the original "
            "steps into Chinese too: an unchanged step keeps kind \"original\" and its number, only its text is translated, and "
            "\"was\" holds the original English wording of a revised step. Copy numbers, units, temperatures, times and chemical "
            "formulas exactly. Write chemical names in Chinese with the English name in brackets the first time, for example "
            "浓硫酸 (concentrated sulfuric acid). Use the usual Chinese laboratory terms (通风橱, 护目镜, 分液漏斗, 废液桶).")
_EXTRA_ZH = (',\n "title": "<the SOP title in Chinese>", "steps_zh": {"<step number>": "<the original step translated into Chinese>"},'
             '\n "notices_zh": ["<each input notice translated into Chinese, same order>"]')

_TRANSLATE_PROMPT = """Translate these laboratory safety findings into Simplified Chinese (简体中文). Keep each id. Copy numbers,
units and chemical formulas exactly; write chemical names in Chinese with the English name in brackets.
Return ONLY a JSON object: {"findings": [{"id": "F1", "title": "...", "detail": "...", "fix": "..."}]}

INPUT:
"""

_ZH_SECTION_TITLES = {"Hazards": "危害", "Before you start": "开始前", "Procedure": "操作步骤", "Waste disposal": "废弃物处理",
                      "Emergency response": "应急处理"}


def _zh_frame(result):
    """v12: a Chinese report that falls back to the rule check gets Chinese section headings, so the revision is not half
    English headings and half Chinese steps; the rule wording inside stays English (only the AI translates)."""
    rev = result.get("revised")
    if not rev:
        return result
    sections = [{**sec, "heading": _ZH_SECTION_TITLES.get(sec["heading"], sec["heading"])} for sec in rev["sections"]]
    return {**result, "revised": {**rev, "sections": sections}}


ZH_NOTES = {
    "no_key": "中文报告需要 AI 审核：请先设置 GEMINI_API_KEY（免费额度即可），再重新审核。本次显示的是英文的规则检查结果。",
    "unavailable": "{label} 暂时不可用（{reason}），本次显示英文的规则检查结果；中文报告需要 AI 审核，请稍后再试。",
    "reviewed": "由 {model} 在规则检查的基础上审核，并用中文生成。规则检查发现的高风险问题都会保留。",
}
_ZH_REASONS = {"the API key was rejected": "API key 无效", "the model name was not found": "找不到这个模型名",
               "the free quota is used up for now": "免费额度暂时用完了", "its reply could not be read": "AI 的回复格式无法读取",
               "the service could not be reached; check the internet connection": "连不上 AI 服务，请检查网络",
               "the service is busy (HTTP 503)": "AI 服务繁忙（HTTP 503）", "the service is busy (HTTP 500)": "AI 服务出错（HTTP 500）",
               "the service is busy (HTTP 502)": "AI 服务繁忙（HTTP 502）", "the service is busy (HTTP 504)": "AI 服务超时（HTTP 504）"}


def _llm_config():
    """Pick the AI reviewer from environment variables, or None for rules only."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        return {"kind": "claude", "key": os.environ["ANTHROPIC_API_KEY"], "model": CLAUDE_MODEL, "label": "Claude review"}
    if os.environ.get("GEMINI_API_KEY") and os.environ.get("SAFESOP_LLM_URL"):
        return {"kind": "openai", "key": os.environ["GEMINI_API_KEY"], "label": "Gemini review",
                "url": os.environ["SAFESOP_LLM_URL"], "model": os.environ.get("SAFESOP_LLM_MODEL", "gemini-3.8-flash")}
    if os.environ.get("GEMINI_API_KEY"):
        # Google's own API: it accepts the old AIza... keys and the new AQ.... keys (the OpenAI-compatible route
        # answers HTTP 400 to AQ. keys, which AI Studio now issues by default)
        return {"kind": "gemini", "key": os.environ["GEMINI_API_KEY"], "label": "Gemini review",
                "url": os.environ.get("SAFESOP_GEMINI_URL", "https://generativelanguage.googleapis.com/v1beta"),
                "model": os.environ.get("SAFESOP_LLM_MODEL", "gemini-3.8-flash")}
    if os.environ.get("SAFESOP_LLM_URL") and os.environ.get("SAFESOP_LLM_MODEL"):
        return {"kind": "openai", "key": os.environ.get("SAFESOP_LLM_KEY", "none"), "label": "AI review",
                "url": os.environ["SAFESOP_LLM_URL"], "model": os.environ["SAFESOP_LLM_MODEL"]}
    return None


def _call_llm(cfg, prompt, timeout):
    """One request; temperature 0 so the same SOP gets the same review as far as the model allows."""
    if cfg["kind"] == "claude":
        url = "https://api.anthropic.com/v1/messages"
        headers = {"content-type": "application/json", "x-api-key": cfg["key"], "anthropic-version": "2023-06-01"}
        body = {"model": cfg["model"], "max_tokens": 12000, "temperature": 0, "messages": [{"role": "user", "content": prompt}]}
    elif cfg["kind"] == "gemini":
        url = cfg["url"].rstrip("/") + "/models/" + urllib.parse.quote(cfg["model"]) + ":generateContent"
        headers = {"content-type": "application/json", "x-goog-api-key": cfg["key"]}
        gen = {"temperature": 0, "maxOutputTokens": 16000}
        if not cfg.get("no_json_mode"):
            gen["responseMimeType"] = "application/json"
        body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}], "generationConfig": gen}
    else:
        url = cfg["url"].rstrip("/") + "/chat/completions"
        headers = {"content-type": "application/json", "authorization": f"Bearer {cfg['key']}"}
        body = {"model": cfg["model"], "temperature": 0, "messages": [{"role": "user", "content": prompt}], "max_tokens": 16000}
        if not cfg.get("no_json_mode"):
            # JSON mode: the reply is one JSON object, never cut text or prose around it (long SOPs used to fail here)
            body["response_format"] = {"type": "json_object"}
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        if e.code == 400 and cfg["kind"] == "gemini":
            try:
                detail = e.read().decode("utf-8", "replace")
            except Exception:
                detail = ""
            if "API_KEY_INVALID" in detail or "API key not valid" in detail or "UNAUTHENTICATED" in detail:
                # Gemini answers a wrong key with 400: report it as a rejected key
                raise urllib.error.HTTPError(e.url, 401, "API key not valid", e.headers, None) from None
        if e.code == 400 and cfg["kind"] != "claude" and not cfg.get("no_json_mode"):
            cfg["no_json_mode"] = True                  # a server without JSON mode or max_tokens: ask again without them
            return _call_llm(cfg, prompt, timeout)
        raise
    if cfg["kind"] == "claude":
        return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
    if cfg["kind"] == "gemini":
        candidates = data.get("candidates") or []
        if not candidates:
            return ""                                   # blocked or empty: _ask_json reports it as unreadable and retries
        parts = (candidates[0].get("content") or {}).get("parts") or []
        return "".join(p.get("text", "") for p in parts if not p.get("thought"))
    return data["choices"][0]["message"]["content"] or ""


def _close_truncated(text):
    """A JSON reply cut off part-way (the model ran out of room): keep it up to the last complete value and close the open
    brackets, so the findings and steps that did arrive can be used."""
    stack, in_str, esc, last_ok = [], False, False, None
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]":
            if stack:
                stack.pop()
            last_ok = (i + 1, list(stack))
        elif ch == ",":
            last_ok = (i, list(stack))
    if not last_ok:
        raise ValueError("no complete value")
    cut, open_ = last_ok
    return text[:cut].rstrip().rstrip(",") + "".join(reversed(open_))


def _loads_lenient(text):
    """v13 P2: parse a model's JSON reply that is almost JSON: code fences, text around it, raw newlines in strings,
    trailing commas, or a reply cut off at the end."""
    text = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text or "")
    start = text.index("{")
    body = text[start:]
    end = body.rfind("}")
    candidates = [body[:end + 1]] if end >= 0 else []
    candidates.append(body)
    last = None
    for cand in candidates:
        for fix in (lambda t: t, lambda t: re.sub(r",\s*([}\]])", r"\1", t), lambda t: re.sub(r",\s*([}\]])", r"\1", _close_truncated(t))):
            try:
                value = json.loads(fix(cand), strict=False)
                if isinstance(value, dict):
                    return value
            except (ValueError, IndexError) as e:
                last = e
    raise ValueError(f"not JSON: {last}")


def _ask_json(cfg, prompt, timeout, retries, parse):
    """Call the model and parse its JSON reply with `parse`. Returns (value, None) or (None, reason)."""
    reason = "unknown error"
    for attempt in range(retries + 1):
        try:
            text = _call_llm(cfg, prompt, timeout)
        except urllib.error.HTTPError as e:
            reason = {401: "the API key was rejected", 403: "the API key was rejected", 404: "the model name was not found",
                      429: "the free quota is used up for now"}.get(
                e.code, f"the service is busy (HTTP {e.code})" if e.code in (500, 502, 503, 504) else f"the service answered HTTP {e.code}")
            if e.code in (401, 403, 404, 429):
                return None, reason
        except (socket.timeout, TimeoutError):
            reason = f"no answer within {int(timeout)} seconds"
        except urllib.error.URLError as e:
            reason = (f"no answer within {int(timeout)} seconds" if isinstance(getattr(e, "reason", None), (socket.timeout, TimeoutError))
                      else "the service could not be reached; check the internet connection")
        else:
            try:
                return parse(_loads_lenient(text)), None
            except (ValueError, KeyError, TypeError, AttributeError):
                reason = "its reply could not be read"
        if attempt < retries:
            time.sleep(2 * (attempt + 1))
    return None, reason


def _guard_rule_findings(rule_findings, ai_findings):
    """The AI may reword or drop rule findings, but a high-severity rule finding always stays, and stays high.
    Returns (findings, restored) where `restored` are the rule findings put back."""
    by_id = {f["id"]: f for f in ai_findings}
    restored = []
    for rf in rule_findings:
        if rf["severity"] != "high":
            continue
        kept = by_id.get(rf["id"])
        if kept is None:
            kept = next((f for f in ai_findings if f["category"] == rf["category"] and f["step"] == rf["step"]
                         and f["severity"] == "high"), None)
        if kept is not None:
            kept["severity"] = "high"
        else:
            restored.append({**rf, "source": "rules"})
    return ai_findings + restored, restored


AI_STEP_BUDGET = 6000     # characters of step text per AI request; longer SOPs are reviewed in parts
AI_MAX_PARTS = 4


def ai_status():
    """Which AI service an audit would use, and what it would send, for the notice shown before an audit."""
    cfg = _llm_config()
    if cfg is None:
        return {"available": False}
    host = "api.anthropic.com" if cfg["kind"] == "claude" else urllib.parse.urlparse(cfg["url"]).netloc
    provider = {"claude": "Claude (Anthropic)"}.get(cfg["kind"]) or ("Gemini (Google)" if "googleapis" in host else host)
    return {"available": True, "label": cfg["label"], "provider": provider, "model": cfg["model"], "host": host,
            "budget": AI_STEP_BUDGET,
            "sends": ["title", "steps", "conditions", "chemicals", "equipment", "rule_findings"],
            "not_sent": ["file", "file_name", "other_sections", "api_key_in_report"]}


def _parts(steps, budget=AI_STEP_BUDGET, max_parts=AI_MAX_PARTS):
    """Split the steps into parts of at most `budget` characters, keeping each step whole and in order.
    Returns (parts, cut): `cut` lists steps longer than the budget, which are sent shortened."""
    parts, cur, size, cut = [], [], 0, []
    for s in steps:
        n = len(s["text"])
        if n > budget:
            cut.append(s["n"])
            n = budget
        if cur and size + n > budget:
            parts.append(cur)
            cur, size = [], 0
        cur.append(s)
        size += n
    if cur:
        parts.append(cur)
    return parts[:max_parts], parts[max_parts:], cut


def _quote_ok(quote, text):
    norm = lambda x: re.sub(r"\s+", " ", (x or "")).strip().lower()
    return bool(quote) and len(norm(quote)) >= 4 and norm(quote) in norm(text)


def _sentences_any(text):
    """Sentences in English or Chinese text; '5.0 g' and 'Fig. 2' do not end one."""
    return [x.strip() for x in re.split(r"(?<=[.!?;])\s+(?=[A-Z(\u4e00-\u9fff])|(?<=[。！？；])", text or "") if x.strip()]


def add_evidence(findings, steps, chemicals):
    """Give each finding the words of the SOP it rests on: `quote` (a short excerpt of its step) and `rule_id`.
    A finding about the whole SOP (nothing said about waste, emergency...) has no quote: the gap is the evidence."""
    by_n = {s["n"]: s for s in steps}
    for f in findings:
        f.setdefault("rule_id", re.sub(r"[^a-z0-9]+", "-", re.sub(r"\d+", "n", f["title"].lower())).strip("-")[:48]
                     if f.get("origin", "rules") == "rules" else None)
        s = by_n.get(f.get("step"))
        if not s:
            f["quote"] = None
            continue
        text = s["text"]
        if f.get("quote") and _quote_ok(f["quote"], text):
            continue
        span = None
        rw = f.get("rewrite") or {}
        for pat in [rw.get("match")] + [x[0] for x in rw.get("sub", [])] + [rw.get("match_zh")] + [x[0] for x in rw.get("sub_zh", [])]:
            m = re.search(pat, text, re.I) if pat else None
            if m and m.group(0).strip():
                span = m
                break
        sentences = _sentences_any(text)
        if span:
            quote = next((x for x in sentences if span.group(0).strip()[:20] in x), span.group(0))
        else:
            named = [m for c in chemicals if (c["as_written"] in f.get("detail", "") or c["as_written"] in f.get("title", ""))
                     for m in [c["as_written"]] + c.get("mentions", [])]
            quote = next((x for x in sentences if any(m.lower() in x.lower() for m in named)), None) or (sentences[0] if sentences else text)
        quote = quote.strip()
        f["quote"] = quote if len(quote) <= 180 else quote[:177].rstrip() + "…"
    return findings


def _restore_missing_steps(revised, rule_revised, all_ns, steps_zh):
    """v13: every step of the SOP stays in the revision. A step the AI left out (88 steps: 11 then 15) comes back from the
    rule-based revision, in Chinese when the AI translated it; the Chinese gate translates what is still English."""
    proc = next((s for s in revised["sections"] if s.get("numbered")), None)
    rule_proc = next((s for s in rule_revised["sections"] if s.get("numbered")), None)
    if not proc or not rule_proc:
        return revised
    present = {it.get("n") for it in proc["items"] if it.get("kind") != "added"}
    missing = [n for n in all_ns if n not in present]
    if not missing:
        return revised
    rule_by_n = {it["n"]: it for it in rule_proc["items"] if it.get("n") is not None}
    items = list(proc["items"])
    for n in missing:
        it = dict(rule_by_n.get(n) or {})
        if not it:
            continue
        if steps_zh.get(str(n)) and it.get("kind") == "original":
            it["text"] = steps_zh[str(n)]
        at = next((i for i, x in enumerate(items) if (x.get("n") or 0) > n and x.get("kind") != "added"), len(items))
        while at > 0 and items[at - 1].get("kind") == "added" and items[at - 1].get("n") is None and at == len(items):
            at -= 1
        items.insert(at, it)
    sections = [{**s, "items": items} if s is proc else s for s in revised["sections"]]
    return {**revised, "sections": sections}


def _merge_sections(parts_revised, rule_revised, failed_steps):
    """One safe SOP from the parts the AI reviewed, with the rule-based wording for steps it did not review."""
    out, by_head, proc = [], {}, None
    rule_proc = next((s for s in rule_revised["sections"] if s.get("numbered")), {"items": []})

    def rule_items(ns):
        items, keep = [], False
        for it in rule_proc["items"]:
            if it.get("n") is not None:
                keep = it["n"] in ns
            if keep:
                items.append(it)
        return items

    for rev, ns in parts_revised:
        if rev is None:
            items = rule_items(set(ns))
            if proc is None:
                proc = {"heading": rule_proc.get("heading", "Procedure"), "numbered": True, "items": []}
                out.append(proc)
            proc["items"] += items
            continue
        for sec in rev["sections"]:
            if sec.get("numbered"):
                if proc is None:
                    proc = {**sec, "items": list(sec["items"])}
                    out.append(proc)
                else:
                    proc["items"] += sec["items"]
                continue
            key = re.sub(r"\W+", "", sec["heading"].lower())
            if key in by_head:
                seen = {it["text"] for it in by_head[key]["items"]}
                by_head[key]["items"] += [it for it in sec["items"] if it["text"] not in seen]
            else:
                by_head[key] = {**sec, "items": list(sec["items"])}
                out.append(by_head[key])
    return out


def enhance_with_claude(result, timeout=None, retries=2, lang="en", local_only=False):
    """Return (result, engine, note). An AI model reviews the rule result when a key is set; otherwise rules only.

    ANTHROPIC_API_KEY -> Claude. GEMINI_API_KEY -> Gemini (free tier works).
    SAFESOP_LLM_URL + SAFESOP_LLM_MODEL (+ SAFESOP_LLM_KEY) -> any OpenAI-compatible server, e.g. Groq or Ollama.
    lang="zh" asks the model to write the whole report and the safe SOP in Simplified Chinese; without a model the
    rule result stays in English and the note says why. local_only=True sends nothing anywhere.

    Steps are sent in parts of at most AI_STEP_BUDGET characters, so a long SOP is reviewed to its end; the result's
    `coverage` says which steps the rules checked, which the AI reviewed and which it could not.
    """
    zh = lang == "zh"
    all_ns = [s["n"] for s in result["steps"]]
    result = {**result, "lang": "en", "coverage": {"rules": all_ns, "ai": [], "ai_failed": [], "ai_skipped": [], "parts": 0, "cut": []}}
    for f in result["findings"]:
        f.setdefault("origin", "rules")
    cfg = None if local_only else _llm_config()
    if cfg is not None and zh:
        cfg = {**cfg, "glossary": _zh_glossary(result["chemicals"])}     # v13: used by every translation call
    if cfg is None:
        if local_only:
            return (_zh_frame(result) if zh else result), "rules", ("仅本地检查：没有向任何 AI 服务发送内容，结果来自规则检查。" if zh else
                                     "Local check only: nothing was sent to an AI service; this is the rule-based check.")
        return (_zh_frame(result) if zh else result), "rules", (ZH_NOTES["no_key"] if zh else
                                 "Rule-based check (set GEMINI_API_KEY or ANTHROPIC_API_KEY to add an AI review).")
    timeout = timeout or float(os.environ.get("SAFESOP_LLM_TIMEOUT", "120"))
    parts, skipped, cut = _parts(result["steps"])
    n_parts = len(parts)

    def ask(i, part):
        ns = {s["n"] for s in part}
        steps = [{"n": s["n"], "text": s["text"][:AI_STEP_BUDGET], "conditions": [c["text"] for c in s["conditions"]]} for s in part]
        payload = {
            "title": "" if result.get("title_from_file") else result["title"],
            "steps": steps,
            "chemicals": [{"name": c["as_written"], "hazards": c["hazards"], "steps": c["steps"]} for c in result["chemicals"]],
            "equipment": result["equipment"],
            "rule_findings": [{k: v for k, v in f.items() if k not in ("rewrite", "quote", "rule_id", "origin")}
                              for f in result["findings"] if f["step"] in ns or (i == 0 and f["step"] is None)],
        }
        if zh and i == 0:
            payload["notices"] = [n["text"] for n in result.get("notices", [])]
        language = (_LANG_ZH + _zh_glossary(result["chemicals"])) if zh else _LANG_EN
        if n_parts > 1:
            language += (f" This is part {i + 1} of {n_parts} of a longer SOP: review and rewrite only the steps given here; the "
                         "other parts are reviewed separately."
                         + (" Put findings about the whole SOP (step null) here." if i == 0 else
                            " Do not add findings about the whole SOP (step null), and write only the procedure section."))
        prompt = _PROMPT.format(language=language, extra_shape=_EXTRA_ZH if zh else "") + json.dumps(payload, ensure_ascii=False)

        def parse(reviewed):
            items = reviewed["findings"]
            fs = _clean_findings(items, ns)
            for f, raw in zip(fs, [x for x in items if isinstance(x, dict) and x.get("title")]):
                q = raw.get("quote")
                if isinstance(q, str) and q.strip():
                    f["quote"] = q.strip()[:300]
            # FIX-04: a finding whose text is a note to us ("Remove this finding ...") is a request to drop it
            meta = [f for f in fs if any(_META_NOTE.search(f[k]) for k in ("title", "detail", "fix"))]
            fs = [f for f in fs if f not in meta]
            return fs, _clean_revised(reviewed["revised"], result["revised"]["title"]), reviewed
        return _ask_json(cfg, prompt, timeout, retries, parse)

    if n_parts == 1:
        answers = [ask(0, parts[0])]
    else:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(3, n_parts)) as pool:
            answers = list(pool.map(lambda ip: ask(*ip), enumerate(parts)))

    ok = [i for i, (got, _) in enumerate(answers) if got is not None]
    reasons = [r for got, r in answers if got is None]
    failed_ns = [s["n"] for i, part in enumerate(parts) if i not in ok for s in part]
    skipped_ns = [s["n"] for part in skipped for s in part]
    ai_ns = [s["n"] for i in ok for s in parts[i]]
    result["coverage"].update(ai=ai_ns, ai_failed=failed_ns, ai_skipped=skipped_ns, parts=n_parts, cut=cut)
    if not ok:
        reason = reasons[0] if reasons else "unknown error"
        if zh:
            return _zh_frame(result), "rules", ZH_NOTES["unavailable"].format(label=cfg["label"], reason=_ZH_REASONS.get(reason, reason))
        return result, "rules", f"{cfg['label']} unavailable ({reason}); showing the rule-based check."

    # Merge the parts: AI findings from the parts it reviewed, rule findings for the parts it could not.
    covered = set(ai_ns)
    findings, revised_parts, reviewed0, k = [], [], None, 0
    for i, part in enumerate(parts):
        ns = [s["n"] for s in part]
        if i not in ok:
            findings += [{**f} for f in result["findings"] if f["step"] in ns or (i == 0 and f["step"] is None)]
            revised_parts.append((None, ns))
            continue
        fs, rev, reviewed = answers[i][0]
        reviewed0 = reviewed0 or reviewed
        rename = {}
        for f in fs:
            if not f["id"].startswith("F"):
                k += 1
                rename[f["id"]] = f"A{k}"
                f["id"] = f"A{k}"
            f["origin"] = "ai_checked" if f["id"].startswith("F") else "ai"
        for sec in rev["sections"]:
            for it in sec["items"]:
                it["refs"] = [rename.get(r, r) for r in it.get("refs", [])]
        findings += fs
        revised_parts.append((rev, ns))
    rule_in_ai = [f for f in result["findings"] if f["step"] in covered or (0 in ok and f["step"] is None)]
    ai_only = [f for f in findings if f.get("origin") != "rules"]
    ai_only, restored = _guard_rule_findings(rule_in_ai, ai_only)
    for f in restored:
        f["origin"] = "rules"
    findings = ai_only + [f for f in findings if f.get("origin") == "rules" and f not in ai_only]
    seen_ids, unique = set(), []
    for f in findings:
        if f["id"] not in seen_ids:
            seen_ids.add(f["id"])
            unique.append(f)
    findings = _calibrate(_dedupe_findings(unique), result["findings"], result["chemicals"])
    sections = _merge_sections(revised_parts, result["revised"], failed_ns)
    first_rev = next(rev for rev, _ in revised_parts if rev is not None)
    revised = _lint_revised({**first_rev, "sections": sections}, result["findings"], findings, zh, result["chemicals"])
    revised = _mark_steps(revised, findings, set(failed_ns) | set(skipped_ns))
    out = {**result, "findings": findings, "revised": revised}
    out["notices"] = [n for n in out.get("notices", []) if n.get("kind") != "lang"]
    if zh:
        out["lang"] = "zh"
        if isinstance(reviewed0.get("title"), str) and reviewed0["title"].strip():
            out["title"] = reviewed0["title"].strip()[:200]
        steps_zh = {}
        for i in ok:
            got = answers[i][0][2].get("steps_zh")
            if isinstance(got, dict):
                steps_zh.update({str(a): b for a, b in got.items()})
        out["steps"] = [{**s, "text_zh": str(steps_zh[str(s["n"])])} if steps_zh.get(str(s["n"])) else s for s in result["steps"]]
        notices_zh = answers[0][0][2].get("notices_zh") if 0 in ok and isinstance(answers[0][0][2].get("notices_zh"), list) else []
        kept_notices = [n for n in result.get("notices", []) if n.get("kind") != "lang"]
        if notices_zh and len(notices_zh) == len(result.get("notices", [])):
            out["notices"] = [{**n, "text": str(t)} for n, t in zip(result["notices"], notices_zh) if n.get("kind") != "lang"]
        else:
            out["notices"] = kept_notices
        if restored:
            restored_zh = _translate_findings(cfg, restored, timeout)
            out["findings"] = [f for f in findings if f not in restored] + restored_zh
            restored = restored_zh
    if restored:
        out["revised"] = {**out["revised"], "sections": out["revised"]["sections"] + [{
            "heading": "规则检查补充的安全要求" if zh else "Also required (from the rule check)",
            "numbered": False,
            "items": [{"text": f["fix"], "kind": "added", "refs": [f["id"]]} for f in restored]}]}
    # FIX-03: keep the five sections; done after the rule findings are translated, so their wording is used
    out["revised"] = {**out["revised"], "sections": _complete_sections(out["revised"]["sections"], result["revised"]["sections"],
                                                                     zh, cfg, timeout)}
    out["revised"] = _lint_revised(out["revised"], result["findings"], out["findings"], zh, result["chemicals"])
    out["revised"] = _restore_missing_steps(out["revised"], result["revised"], [s["n"] for s in result["steps"]],
                                            {str(s["n"]): s.get("text_zh") for s in out["steps"]} if zh else {})
    if zh:
        out = _chinese_gate(out, cfg, timeout)
    add_evidence(out["findings"], result["steps"], result["chemicals"])
    if _metal_fire(result["chemicals"]):                     # FIX-01: no CO₂ advice anywhere when a metal or hydride can burn
        for f in out["findings"]:
            for k in ("detail", "fix"):
                f[k] = _no_co2(f[k], zh)
        for sec in out["revised"]["sections"]:
            for it in sec["items"]:
                it["text"] = _no_co2(it["text"], zh)
    if failed_ns or skipped_ns:
        missing = sorted(failed_ns + skipped_ns)
        reason = reasons[0] if reasons else "too long"
        note = (f"{cfg['model']} 复核了第 {_ranges(ai_ns)} 步；第 {_ranges(missing)} 步 AI 没有复核"
                f"（{_ZH_REASONS.get(reason, reason)}），只有规则检查结果。" if zh else
                f"{cfg['model']} reviewed steps {_ranges(ai_ns)}; steps {_ranges(missing)} were not reviewed by the AI "
                f"({reason}) and have the rule-based check only.")
    else:
        note = (ZH_NOTES["reviewed"].format(model=cfg["model"]) if zh else
                f"Reviewed by {cfg['model']} on top of the rule-based check; its high-severity findings are always kept.")
        if n_parts > 1:
            note += (f"（长 SOP 分 {n_parts} 段送审，全部 {len(ai_ns)} 步都经过 AI 复核。）" if zh else
                     f" The SOP was long, so it was reviewed in {n_parts} parts; all {len(ai_ns)} steps were covered.")
    return out, cfg["label"], note


# v11: the same problem reported twice (a rule finding and the AI's own version of it). (topic, title pattern, same step needed)
_TOPICS = [
    ("vent", re.compile(r"\bvent|放气", re.I), True),
    ("waste", re.compile(r"\b(?:no|missing|unsafe|unclear|improper|inadequate)\b[^.]{0,20}\bwaste\b|\bwaste (?:disposal|handling|instructions)?\s*"
                         r"(?:is |are )?(?:not|missing|unsafe|unclear)|废(?:液|弃物)[^。]{0,6}(?:未|没有|缺少|不明确|不当)|(?:未|没有|缺少)[^。]{0,6}废(?:液|弃物)", re.I), False),
    ("emergency", re.compile(r"emergency (?:information|equipment|contacts?|procedures?|response|plan)|location of (?:the )?(?:emergency|eyewash|safety shower)|"
                             r"\bno emergency\b|eyewash|eye wash|safety shower|spill (?:procedure|response|kit)|应急(?:信息|设备|处理|措施)|洗眼器|紧急淋浴", re.I), False),
    ("eyes", re.compile(r"\beye protection|goggles|safety glasses|护目镜", re.I), True),
    ("gloves", re.compile(r"\bgloves?\b|手套", re.I), True),
    ("coat", re.compile(r"lab ?coat|实验服", re.I), True),
    ("hood", re.compile(r"fume hood|ventilation|通风", re.I), True),
]
_SPECIFIC = re.compile(r"calcium gluconate|class d|dry sand|PEG|polyethylene glycol|antidote|葡萄糖酸钙|D类|干沙", re.I)


def _topic(f):
    if _SPECIFIC.search(f["title"]):
        return None
    for name, pat, _ in _TOPICS:
        if pat.search(f["title"]):
            return name
    return None


def _dedupe_findings(findings):
    """Keep one finding per topic and step (for waste and emergency information, one per topic): the rule-backed one when
    there is one, with the higher of the two severities."""
    out, by_key = [], {}
    order = {s: i for i, s in enumerate(SEVERITIES)}
    for f in findings:
        t = _topic(f)
        same_step = next((x[2] for x in _TOPICS if x[0] == t), True)
        key = (f["category"], t, f["step"] if same_step else None) if t else None
        if key is None or key not in by_key:
            if key is not None:
                by_key[key] = f
            out.append(f)
            continue
        kept = by_key[key]
        best = min(kept["severity"], f["severity"], key=order.get)
        if not kept["id"].startswith("F") and f["id"].startswith("F"):
            out[out.index(kept)] = f
            by_key[key] = kept = f
        kept["severity"] = best
    return out


def _calibrate(findings, rule_findings, chemicals):
    """v11 P2: an AI review must not inflate a low-hazard or compliant SOP. With only low-hazard chemicals the AI keeps the
    rule severities and its own findings are at most medium; when the rule check found nothing, the AI's own findings
    are shown only if they are high."""
    rule_sev = {f["id"]: f["severity"] for f in rule_findings}
    low_hazard = bool(chemicals) and all(set(c["hazards"]) <= {"low hazard"} for c in chemicals)
    out = []
    for f in findings:
        own = not f["id"].startswith("F") and f.get("origin") != "rules"
        if low_hazard:
            if f["id"] in rule_sev:
                f["severity"] = rule_sev[f["id"]]
            elif own and f["severity"] == "high":
                f["severity"] = "medium"
        if not rule_findings and own and f["severity"] != "high":
            continue
        out.append(f)
    return out


# Mixing orders an AI answer can get backwards. (English pattern, Chinese pattern, correct English, correct Chinese)
_WRONG_ORDER = [
    (r"\badd\w*\b[^.(]{0,40}\b(?:H2SO4|sulfuric acid|sulphuric acid)\b[^.(]{0,30}\b(?:to|into)\b[^.(]{0,15}\b(?:H2O2|hydrogen peroxide|peroxide)\b",
     r"浓?硫酸[^。；，(（]{0,12}(?:缓慢|慢慢)?(?:加入|倒入|加到|倒到)[^。；，(（]{0,8}(?:过氧化氢|双氧水)",
     "Add the hydrogen peroxide slowly to the concentrated sulfuric acid, never the reverse.",
     "将过氧化氢缓慢加入浓硫酸中，切勿反过来。"),
    (r"\badd\w*\b[^.(]{0,20}\bwater\b[^.(]{0,20}\b(?:to|into)\b[^.(]{0,20}\b(?:concentrated|conc\.?)\s+(?:acid|H2SO4|sulfuric|sulphuric|nitric|HNO3)",
     r"(?:将|把)水[^。；，]{0,6}(?:加入|倒入|加到)[^。；，]{0,6}浓(?:硫酸|硝酸|酸)",
     "Add the concentrated acid slowly to the water, never water to the acid.",
     "将浓酸缓慢加入水中，切勿把水加入浓酸。"),
]
_NEG_BEFORE = re.compile(r"(?:never|not|don't|do not|avoid)\W+(?:\w+\W+){0,2}$|(?:切勿|不要|严禁|禁止|不能|不可)$", re.I)


def _fix_order(text):
    """Replace a sentence that states a reversed mixing order with the correct one; None if there is none."""
    for en, zh, good_en, good_zh in _WRONG_ORDER:
        for pat, good in ((en, good_en), (zh, good_zh)):
            for m in re.finditer(pat, text, re.I):
                if not _NEG_BEFORE.search(text[max(0, m.start() - 20):m.start()]):
                    return good
    return None


_META_NOTE = re.compile(r"\b(?:remove|delete|drop|ignore|discard|disregard) this (?:finding|issue|item|rule)|"
                        r"this (?:finding|issue|rule) (?:is|should be|can be) (?:removed|dropped|ignored|wrong|incorrect|not applicable)|"
                        r"\bfalse (?:positive|alarm)\b|删除(?:这|此)(?:条|个)|此条(?:可|应)删除|误报", re.I)
_METAL_FIRE = ("n-butyllithium", "tert-butyllithium", "sec-butyllithium", "sodium hydride", "sodium metal", "potassium metal",
               "lithium metal", "lithium aluminium hydride", "lithium diisopropylamide")


def _metal_fire(chemicals):
    return any(c["name"] in _METAL_FIRE for c in chemicals)


def _no_co2(text, zh=False):
    """Replace CO₂-extinguisher advice where a metal or hydride fire is possible (FIX-01)."""
    if not text:
        return text
    text = re.sub(r"(?:switch off the heat and )?use (?:a |an )?CO(?:2|₂)(?: fire)? extinguisher",
                  "use a Class D extinguisher or dry sand (never water or CO₂)", text, flags=re.I)
    return re.sub(r"(?:使用|用)(?:二氧化碳|CO2|CO₂)灭火器", "使用D类灭火器或干沙（切勿用水或二氧化碳）", text)


_BEFORE_ITEM = re.compile(r"\b(?:wear|put on)\b|goggles|safety glasses|\bgloves\b|lab coat|face shield|before (?:starting|you start|beginning)|"
                          r"\b(?:read|review)\b[^.]{0,30}\bSDS|fume hood is (?:on|working)|护目镜|手套|实验服|开始(?:实验)?前|阅读[^。]{0,10}SDS", re.I)
_SECTION_KINDS = [("hazards", re.compile(r"hazard|危害|危险", re.I)),
                  ("before", re.compile(r"before you start|before starting|preparation|protective|ppe|开始前|准备|防护", re.I)),
                  ("waste", re.compile(r"waste|disposal|废", re.I)),
                  ("emergency", re.compile(r"emergenc|first aid|应急|急救", re.I))]
_ZH_HEADINGS = {"hazards": "危害", "before": "开始前", "waste": "废弃物处理", "emergency": "应急处理"}


def _section_kind(sec):
    if sec.get("numbered"):
        return "procedure"
    return next((k for k, pat in _SECTION_KINDS if pat.search(sec.get("heading", ""))), None)


def _dedupe_brackets(text):
    """'浓硫酸 (concentrated sulfuric acid) (concentrated sulfuric acid)' -> one bracket; full-width brackets too."""
    return re.sub(r"([（(]\s*([^()（）]{2,80}?)\s*[)）])(?:\s*[（(]\s*\2\s*[)）])+", r"\1", text or "")


# v13 P1: terms the AI translated wrongly ("48% hydrofluoric acid (HF)" -> "48% 氟化氯 (HF)", "glass etching" -> "琉璃蚀刻").
_ZH_TERMS = {"glass etching": "玻璃刻蚀", "etching": "刻蚀", "acute toxicity": "急性毒性", "fume hood": "通风橱",
             "safety goggles": "护目镜", "splash goggles": "护目镜", "face shield": "面罩", "calcium gluconate gel": "葡萄糖酸钙凝胶",
             "separatory funnel": "分液漏斗", "waste container": "废液桶", "corrosive": "腐蚀性", "flammable": "易燃",
             "carcinogen": "致癌物", "oxidiser": "氧化剂", "lab coat": "实验服", "eyewash station": "洗眼器", "safety shower": "紧急淋浴"}
_ZH_GARBLES = {"日性性毒性": "急性毒性", "日性毒性": "急性毒性", "琉璃蚀刻": "玻璃刻蚀", "琉璃刻蚀": "玻璃刻蚀", "玻璃蚀刻": "玻璃刻蚀",
               "氟化氯": "氢氟酸"}
_ZH_LEAD = set("加入将用取向在于把的和与及或中至到倒滴称量移溶以经并再后先")
_ZH_CHEM_END = re.compile(r"[酸碱氯氟溴碘钠钾铵钙镁铁铜锌银铅汞镍钴锰铬醇醚酮醛酯烷烯炔苯胺腈肼盐氢物]$")


def _en_to_zh():
    import safesop_names
    inv = {}
    for z, e in safesop_names.ZH_NAMES.items():
        inv.setdefault(e, []).append(z)
    return inv


_EN_ZH = None


def _chem_terms(chemicals):
    """[(Chinese names that are right, [English names and formulas])] for the chemicals in a report."""
    global _EN_ZH
    import safesop_names
    if _EN_ZH is None:
        _EN_ZH = _en_to_zh()
    out = []
    for c in chemicals or []:
        zh = _EN_ZH.get(c["name"])
        if not zh:
            continue
        idents = {c["name"], c.get("as_written") or c["name"]} | {f for f, v in safesop_names.FORMULAS.items() if v == c["name"]}
        out.append((sorted(zh, key=len), sorted((i for i in idents if i), key=len, reverse=True)))
    return out


def _zh_glossary(chemicals):
    """A glossary for the AI: the Chinese names to use for this report's chemicals and the usual safety terms."""
    pairs = [f"{idents[0]} = {zh[0]}" for zh, idents in _chem_terms(chemicals)]
    pairs += [f"{en} = {zh}" for en, zh in _ZH_TERMS.items()]
    return " Use exactly these Chinese terms (glossary): " + "; ".join(pairs[:60]) + "."


def _fix_zh_terms(text, chemicals):
    """Correct known mistranslations: a wrong Chinese name written before a chemical's English name or formula in brackets
    becomes the right one, and a few garbled terms are replaced."""
    if not text:
        return text
    for bad, good in _ZH_GARBLES.items():
        if good == "氢氟酸" and not re.search(r"\bHF\b|hydrofluoric", text, re.I):
            continue                        # "氟化氯" is only fixed where the text says HF
        text = text.replace(bad, good)
    for zh, idents in _chem_terms(chemicals):
        for ident in idents:
            pat = re.compile(r"([\u4e00-\u9fff]{2,10})(\s*[（(]\s*" + re.escape(ident) + r"\s*[)）])", re.I)

            def repl(m, zh=zh):
                name = m.group(1)
                while name and name[0] in _ZH_LEAD and len(name) > 2:
                    name = name[1:]
                lead = m.group(1)[:len(m.group(1)) - len(name)]
                if any(name.endswith(z) for z in zh) or not _ZH_CHEM_END.search(name):
                    return m.group(0)
                return lead + zh[0] + m.group(2)
            text = pat.sub(repl, text)
    return text


def _zh_kind(sec):
    kind = _section_kind(sec)
    if kind is None and re.search(r"开始之前|使用前|实验前", sec.get("heading", "")):
        kind = "before"
    return kind


def _merge_zh_sections(sections):
    """One section per kind with the standard Chinese heading: "开始前" + "开始之前", "危害" + "危险性", and English headings
    the AI left ("Hazards", "Before you start", "Procedure")."""
    out, by_kind = [], {}
    names = {**_ZH_HEADINGS, "procedure": "操作步骤"}
    for sec in sections:
        kind = _zh_kind(sec)
        if kind is None:
            out.append(sec)
            continue
        if kind in by_kind:
            have = by_kind[kind]
            seen = {it["text"] for it in have["items"]}
            have["items"] += [it for it in sec["items"] if it["text"] not in seen]
            continue
        sec = {**sec, "heading": names[kind], "items": list(sec["items"])}
        by_kind[kind] = sec
        out.append(sec)
    return out


_ZH_TITLE_SUFFIX = re.compile(r"\s*[（(](?:safety-reviewed|suggested revision|建议修订版|建议修订稿|建议修订|安全版|修订版|修订稿|安全修订版)[)）]\s*$", re.I)


def _chinese_gate(out, cfg, timeout):
    """A Chinese report must be Chinese: steps the AI left in English are translated again, the English title suffix is
    replaced, and repeated bilingual brackets are removed. What still cannot be translated is said in a notice."""
    title = out["revised"]["title"]
    while _ZH_TITLE_SUFFIX.search(title):                  # v13: never "（建议修订版）（建议修订稿）"
        title = _ZH_TITLE_SUFFIX.sub("", title)
    chems = out.get("chemicals") or []
    title = _fix_zh_terms(title.rstrip(), chems) + "（建议修订稿）"
    out = {**out, "revised": {**out["revised"], "sections": _merge_zh_sections(out["revised"]["sections"])}}
    english = []
    for sec in out["revised"]["sections"]:
        for it in sec["items"]:
            it["text"] = _dedupe_brackets(it["text"])
            if len(re.findall(r"[A-Za-z]", it["text"])) > 20 and not is_chinese(it["text"]):
                english.append(it)
    for f in out["findings"]:
        for k in ("title", "detail", "fix"):
            f[k] = _dedupe_brackets(f[k])
    notices = list(out.get("notices", []))
    if english:
        got = _translate_texts(cfg, [it["text"] for it in english], timeout) if cfg else None
        left = 0
        for it, zh_text in zip(english, got or [None] * len(english)):
            if zh_text:
                it["text"] = _dedupe_brackets(zh_text)
            else:
                left += 1
        if left:
            notices.append({"level": "warning", "kind": "translation",
                            "text": f"有 {left} 条修订稿内容 AI 没有翻译成中文，保留了英文原文，请对照阅读。"})
    for sec in out["revised"]["sections"]:
        for it in sec["items"]:
            it["text"] = _fix_zh_terms(it["text"], chems)
    for f in out["findings"]:
        for k in ("title", "detail", "fix"):
            f[k] = _fix_zh_terms(f[k], chems)
    if out.get("title"):
        out["title"] = _fix_zh_terms(out["title"], chems)
    out["steps"] = [{**st, "text_zh": _fix_zh_terms(st["text_zh"], chems)} if st.get("text_zh") else st for st in out.get("steps", [])]
    return {**out, "revised": {**out["revised"], "title": title}, "notices": notices}


def _complete_sections(sections, rule_sections, zh=False, cfg=None, timeout=None):
    """FIX-03: the AI's revision must keep Hazards / Before you start / Procedure / Waste disposal / Emergency response.
    Protective-equipment items it put into (or after the end of) the procedure move to Before you start; sections it left
    out are filled in from the rule-based revision, translated for a Chinese report."""
    sections = [dict(s, items=list(s["items"])) for s in sections]
    proc = next((s for s in sections if s.get("numbered")), None)
    moved = []
    if proc:
        last_n = max((it.get("n") or 0 for it in proc["items"] if it["kind"] != "added"), default=0)
        keep, after_last = [], False
        for it in proc["items"]:
            if it["kind"] != "added" and (it.get("n") or 0) >= last_n:
                after_last = True
            stray = it["kind"] == "added" and _BEFORE_ITEM.search(it["text"]) and (after_last or (it.get("n") or 0) > last_n)
            if stray and not re.search(r"\bthis step\b|while|during|此步", it["text"], re.I):
                moved.append({k: v for k, v in it.items() if k != "n"})
            else:
                keep.append(it)
        proc["items"] = keep
    have = {_section_kind(s) for s in sections}
    by_kind = {_section_kind(s): s for s in rule_sections}
    missing = [k for k in ("hazards", "before", "waste", "emergency") if k not in have and k in by_kind]
    texts = [it["text"] for k in missing for it in by_kind[k]["items"]]
    if zh and texts and cfg is not None:
        got = _translate_texts(cfg, texts, timeout) or [None] * len(texts)
        texts = [g or t for g, t in zip(got, texts)]
    new, i = {}, 0
    for k in missing:
        items = []
        for it in by_kind[k]["items"]:
            items.append({**it, "text": texts[i]})
            i += 1
        new[k] = {"heading": _ZH_HEADINGS[k] if zh else by_kind[k]["heading"], "numbered": False, "items": items}
    if moved:
        before = next((s for s in sections if _section_kind(s) == "before"), None) or new.get("before")
        if before is None:
            before = new["before"] = {"heading": _ZH_HEADINGS["before"] if zh else "Before you start", "numbered": False, "items": []}
        seen = {it["text"] for it in before["items"]}
        before["items"] += [it for it in moved if it["text"] not in seen]
    out = []
    for k in ("hazards", "before"):
        if k in new:
            out.append(new[k])
    rest = [s for s in sections]
    order = {"hazards": 0, "before": 1, "procedure": 2, None: 3, "waste": 4, "emergency": 5}
    rest.sort(key=lambda s: order.get(_section_kind(s), 3))
    out = [s for s in rest if order.get(_section_kind(s), 3) < 2] + out + [s for s in rest if order.get(_section_kind(s), 3) >= 2]
    for k in ("waste", "emergency"):
        if k in new:
            out.append(new[k])
    out.sort(key=lambda s: order.get(_section_kind(s), 3))
    return out


_TRANSLATE_TEXTS = """Translate each laboratory SOP sentence into Simplified Chinese (简体中文). Copy numbers, units and formulas exactly; write
chemical names in Chinese with the English name in brackets. Return ONLY a JSON object: {"items": ["...", "..."]} in the same order.

INPUT:
"""


TRANSLATE_CHUNK = 25


def _translate_texts(cfg, texts, timeout):
    """Chinese for each text, in order; None for a text whose batch failed (None for all when every batch failed).
    v13: long documents are translated in batches of TRANSLATE_CHUNK, three at a time (one call took over two minutes)."""
    glossary = cfg.get("glossary", "") if isinstance(cfg, dict) else ""

    def one(batch):
        def parse(data):
            items = data["items"]
            if len(items) != len(batch):
                raise ValueError("count")
            return [str(x) for x in items]
        prompt = _TRANSLATE_TEXTS.replace("INPUT:", glossary.strip() + "\n\nINPUT:") if glossary else _TRANSLATE_TEXTS
        got, _ = _ask_json(cfg, prompt + json.dumps(batch, ensure_ascii=False), timeout or 60, 1, parse)
        return got or [None] * len(batch)
    batches = [texts[i:i + TRANSLATE_CHUNK] for i in range(0, len(texts), TRANSLATE_CHUNK)]
    if len(batches) <= 1:
        got = [x for b in batches for x in one(b)]
    else:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(3, len(batches))) as pool:
            got = [x for part in pool.map(one, batches) for x in part]
    return got if any(got) else None


# FIX-05: unsafe wording an AI revision (or a rule rewrite) may leave in a step. (pattern, English replacement, Chinese
# pattern, Chinese replacement, applies when)
_DANGER_PHRASES = [
    (r"\s*\bon (?:the|an) open (?:lab(?:oratory)? )?bench\b(?=[^.]*\bfume hood)", "", r"(?:在)?开放(?:的)?实验台(?:上)?(?=[^。]*通风橱)", "", "always"),
    (r"\bon (?:the|an) open (?:lab(?:oratory)? )?bench\b", "in the fume hood", r"(?:在)?开放(?:的)?实验台(?:上)?", "在通风橱内", "always"),
    (r"\bwithout (?:adding )?(?:any )?(?:boiling chips|boiling stones|anti-?bumping granules)\b", "with boiling chips added before heating",
     r"不加沸石|没有加(?:入)?沸石", "加入沸石后", "always"),
    (r"\b(?:nearly |almost )?to (?:complete )?dryness\b(?:\s+without letting it go completely dry)?",
     "leaving at least 10–20% of the liquid in the flask (never to dryness)", r"(?:几乎)?蒸干", "保留至少10–20%的液体（切勿蒸干）", "peroxide"),
    (r"\bwith a metal(?:lic)? spatula\b", "with a plastic or ceramic spatula", r"金属药匙", "塑料或陶瓷药匙", "peroxide_or_azide"),
    (r"\(?\b(?:state|specify|stating|specifying|indicate) (?:the )?exact ([^.;)]{3,40})\)?", r"[to be specified by the instructor: \1]",
     r"[（(]?(?:注明|写明|说明)(?:具体|确切)的?([^。；）)]{1,20})[)）]?", r"[由指导教师补充：\1]", "always"),
    # v11: notes the AI wrote for a form ("（请在下方状态栏中明确状态）"), and "a state temperature" for "(state the temperature)"
    (r"\s*\((?:please )?(?:fill in|state|specify|indicate)[^)]{0,30}\b(?:below|above|status bar|field|box)\b[^)]{0,20}\)", "",
     r"[（(]请?(?:在|于)?[^）)]{0,12}(?:状态栏|下方|上方|此处|表格|栏)[^）)]{0,12}(?:明确|注明|填写|说明)[^）)]{0,12}[)）]", "", "always"),
    (r"\b(?:at |to )?(?:a|the) (?:state|specify) (temperature|time|volume|amount|concentration|rate|speed|pressure)\b",
     r"at [to be specified by the instructor: \1]", r"(?!x)x", "", "always"),
    (r"\bventure (the |it\b)", r"vent \1", r"(?!x)x", "", "always"),
]


# v11 P0: special wastes an AI revision can put into the wrong stream. (kind, sentence pattern, wrong-stream pattern, English, Chinese)
_SPECIAL_WASTE = [
    ("azide", r"azide|叠氮", r"halogenated|chlorinated|organic solvent waste|acid(?:ic)? waste|卤代|含卤|有机溶剂废液|酸性废液|废酸",
     "Collect all azide-containing waste (including the aqueous layer) separately in a labelled \"sodium azide waste\" container; "
     "never pour it down the sink or mix it with acids, metals or halogenated solvent waste.",
     "将所有含叠氮化物的废液（包括水层）单独收集在标注“叠氮化钠废液”的专用废液桶中；严禁倒入下水道，严禁与酸、金属或卤代溶剂废液混合。"),
    ("cyanide", r"cyanide|氰", r"acid(?:ic)? waste|acid waste container|酸性废液|废酸",
     "Collect cyanide waste separately in a labelled, alkaline (pH above 10) cyanide waste container; never mix it with acid waste.",
     "将含氰废液单独收集在标注“含氰废液”、保持碱性（pH 大于 10）的专用废液桶中；严禁与酸性废液混合。"),
]
_SENT_SPLIT = re.compile(r"(?<=[.;。；])\s*")


def _fix_special_waste(text, kinds, zh):
    """A sentence that files azide or cyanide waste with halogenated solvent or acid waste is replaced by the right stream."""
    parts, changed = _SENT_SPLIT.split(text), False
    for i, part in enumerate(parts):
        for kind, what, wrong, en, zh_text in _SPECIAL_WASTE:
            if kind in kinds and re.search(what, part, re.I) and re.search(wrong, part, re.I) \
                    and re.search(r"waste|collect|dispos|废|收集|处理", part, re.I):
                good = zh_text if (zh or is_chinese(part)) else en
                if good not in parts:
                    parts[i], changed = good, True
                else:
                    parts[i], changed = "", True
                break
    return re.sub(r"\s{2,}", " ", " ".join(p for p in parts if p).replace("。 ", "。").replace("； ", "；")).strip() if changed else text


def _defuse(text, kinds, zh=False):
    original = text
    text = _fix_special_waste(text, kinds, zh)
    for pat, repl, pat_zh, repl_zh, when in _DANGER_PHRASES:
        if when != "always" and when not in kinds and not (when == "peroxide_or_azide" and kinds & {"peroxide", "azide"}):
            continue
        text = re.sub(pat, repl, text, flags=re.I)
        text = re.sub(pat_zh, repl_zh, text)
    text = re.sub(r"\bTell (?:the )?students (?:that )?", "", text)
    out = re.sub(r"\s{2,}", " ", text).replace(" ,", ",").replace(" .", ".")
    return out[0].upper() + out[1:] if out[:1].islower() and original[:1].isupper() else out


def _lint_revised(revised, rule_findings, ai_findings, zh, chemicals=()):
    """The AI's safe SOP may keep a step that tells the reader to do something unsafe, or state a mixing order backwards.
    Apply the rule check's rewrites to those steps (in English and Chinese) and correct reversed orders."""
    kinds = set()
    if any("peroxide former" in c["hazards"] or c["name"] == "3-chloroperoxybenzoic acid" for c in chemicals):
        kinds.add("peroxide")
    if any(c["name"] == "sodium azide" or "azide" in c["name"] for c in chemicals):
        kinds.add("azide")
    if any("cyanide" in c["name"] for c in chemicals):
        kinds.add("cyanide")
    rewrites = {}
    for f in rule_findings:
        if f.get("rewrite") and f["step"] is not None:
            for n in [f["step"]] + list(f.get("also_steps") or []):
                rewrites.setdefault(n, []).append(f)
    sections = []
    for sec in revised["sections"]:
        items = []
        for it in sec["items"]:
            it = dict(it)
            text, refs = it["text"], list(it.get("refs") or [])
            if it["kind"] != "added":
                for f in rewrites.get(it.get("n"), []):
                    new = _apply_rewrite(text, f["rewrite"], zh=True) if zh else text
                    new = _apply_rewrite(new, f["rewrite"])
                    if new != text:
                        text, refs = new, refs + [f["id"]]
            good = _fix_order(text)
            if good:
                text = good
            if it["kind"] != "added" or sec.get("numbered"):
                text = _defuse(text, kinds, zh)
            if text != it["text"]:
                if it["kind"] == "original" or not it.get("was"):
                    it["was"] = it["text"] if it["kind"] == "original" else it.get("was") or it["text"]
                if it["kind"] != "added":
                    it["kind"] = "revised"
                it["text"], it["refs"] = text, refs
            items.append(it)
        sections.append({**sec, "items": items})
    for f in ai_findings:
        for key in ("fix", "detail"):
            good = _fix_order(f[key])
            if good:
                f[key] = good
    return {**revised, "sections": sections}


def _translate_findings(cfg, findings, timeout):
    """Chinese wording for rule findings the AI review left out. Keeps the English on any failure."""
    def parse(data):
        return {str(f["id"]): f for f in data["findings"] if isinstance(f, dict) and f.get("id")}
    items = [{"id": f["id"], "title": f["title"], "detail": f["detail"], "fix": f["fix"]} for f in findings]
    prompt = _TRANSLATE_PROMPT.replace("INPUT:", cfg.get("glossary", "").strip() + "\n\nINPUT:") if cfg.get("glossary") else _TRANSLATE_PROMPT
    got, _ = _ask_json(cfg, prompt + json.dumps(items, ensure_ascii=False), timeout, 0, parse)
    out = []
    for f in findings:
        t = (got or {}).get(f["id"]) or {}
        out.append({**f, **{k: str(t[k])[:800] for k in ("title", "detail", "fix") if t.get(k)}})
    return out


def _clean_findings(items, step_numbers):
    out = []
    for i, f in enumerate(items, 1):
        if not isinstance(f, dict) or not f.get("title"):
            continue
        step = f.get("step")
        out.append({
            "id": str(f.get("id") or f"F{i}"),
            "category": f.get("category") if f.get("category") in CATEGORIES else "sequence",
            "severity": f.get("severity") if f.get("severity") in SEVERITIES else "medium",
            "step": step if step in step_numbers else None,
            "title": str(f["title"])[:160], "detail": str(f.get("detail", ""))[:800], "fix": str(f.get("fix", ""))[:800],
        })
    return out


def _clean_revised(rev, fallback_title):
    sections = []
    for sec in rev.get("sections", []):
        items = [{"text": str(it.get("text", "")), "kind": it.get("kind") if it.get("kind") in ("original", "added", "revised") else "added",
                  "refs": [str(r) for r in it.get("refs", []) if isinstance(r, (str, int))],
                  **({"was": str(it["was"])} if it.get("kind") == "revised" and it.get("was") else {}),
                  **({"n": it["n"]} if isinstance(it.get("n"), int) else {})}
                 for it in sec.get("items", []) if isinstance(it, dict) and it.get("text")]
        if items:
            sections.append({"heading": str(sec.get("heading", "Section")), "numbered": bool(sec.get("numbered")), "items": items})
    if not sections:
        raise ValueError("empty revision")
    return {"title": str(rev.get("title") or fallback_title), "sections": sections}
