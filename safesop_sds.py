"""Safety-data-sheet summaries for the reagents in an audit, from PubChem.

Lookup order for each reagent: the bundled dataset (sds_data.json, built once on a computer with internet by
`python safesop_sds.py --build`), then the local cache (sds_cache/), then PubChem online. Nothing here may stop
an audit: every failure becomes a "not found" record that still carries links to the full SDS.
"""

import http.client
import json
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import safesop_audit as audit
import safesop_names

from pathlib import Path

PUBCHEM = "https://pubchem.ncbi.nlm.nih.gov"
ROOT = Path(__file__).resolve().parent
BUNDLE_PATH = ROOT / "sds_data.json"
CACHE_DIR = ROOT / "sds_cache"
PAUSE_S = 0.25                       # PubChem asks for at most 5 requests a second: minimum gap between requests
REQUEST_TIMEOUT_S = 8
_rate_lock = threading.Lock()
_last_request = [0.0]
PROPERTY_HEADINGS = ("Boiling Point", "Melting Point", "Flash Point", "CAS")
PARSER_VERSION = 3                   # bump when parsing changes: older cached records are fetched again, `--build` refreshes them
SDS_NAMES = {"silica gel": "silicon dioxide", "silica": "silicon dioxide",
             "edta": "edetate disodium", "na2edta": "edetate disodium", "disodium edta": "edetate disodium",
             "al(oh)3": "aluminium hydroxide", "cui": "copper(i) iodide", "nahso3": "sodium bisulfite",
             "sodium bisulphite": "sodium bisulfite", "sodium hydrogen sulfite": "sodium bisulfite",
             "k2c2o4h2o": "potassium oxalate monohydrate", "k2c2o4·h2o": "potassium oxalate monohydrate",
             "k2c2o4.h2o": "potassium oxalate monohydrate", "potassium oxalate": "potassium oxalate monohydrate",
             "ammonia-ammonium ion buffer": "ammonia", "ammonia buffer": "ammonia", "ammonia-ammonium chloride buffer": "ammonia",
             "ammonium buffer": "ammonia",
             "iron filings": "iron", "iron powder": "iron", "zinc dust": "zinc", "zinc powder": "zinc",
             "sodium acetate": "127-09-3",
             # v11: names the 70-sample report could not look up
             "iron(ii) ammonium sulfate": "ammonium iron(ii) sulfate", "ferrous ammonium sulfate": "ammonium iron(ii) sulfate",
             "ammonium ferrous sulfate": "ammonium iron(ii) sulfate", "mohr's salt": "ammonium iron(ii) sulfate",
             "silver(i) oxide": "silver oxide", "manganese(iv) oxide": "manganese dioxide", "aluminum sulfate": "aluminium sulfate"}   # by name PubChem returns a minor record without CAS or GHS data
# mixtures and polymers: PubChem has no single compound for them, so link to supplier SDS by CAS number
MIXTURES = {"starch": "9005-25-8", "petroleum ether": "8032-32-4", "petroleum spirit": "8032-32-4", "ligroin": "8032-32-4",
            "vaseline": "8009-03-8", "petrolatum": "8009-03-8", "petroleum jelly": "8009-03-8",
            "celite": "61790-53-2", "diatomaceous earth": "61790-53-2", "kieselguhr": "61790-53-2",
            "tisab": None, "acetate buffer": None, "buffer": None, "tollens' reagent": None, "piranha solution": None,
            "piranha bath": None, "piranha": None, "aqua regia": None, "nitrating acid": None, "nitrating mixture": None}


class LookupFailed(Exception):
    """Network error, timeout, throttling, HTTP error or unreadable reply: try again later, never cache."""


class NotFound(LookupFailed):
    """PubChem answered that the compound or section does not exist (HTTP 404): a real answer."""


_CONC = r"\d+(?:\.\d+)?\s*(?:%(?!\w)|(?:m|mm|n|mol/l|mol dm-3|g/l|mg/l|ppm|% w/v|% v/v)\b)"
_GRADE_WORDS = r"anhydrous|glacial|concentrated|conc\.?|dilute|dil\.?|aqueous|aq\.?|solid|powdered|absolute|reagent[- ]grade|pure|solution|soln\.?"


def _strip_grade(name):
    n = name or ""
    # brackets that hold a concentration or a state, not chemical brackets like iron(III) or tris(hydroxymethyl)
    n = re.sub(r"\(\s*(?:aq|s|l|g|" + _CONC + r"[^)]*|" + _GRADE_WORDS + r")\s*\)", " ", n, flags=re.I)
    n = re.sub(_CONC, " ", n, flags=re.I)
    n = re.sub(r"(?<![\w-])(?:" + _GRADE_WORDS + r")(?![\w-])", " ", n, flags=re.I)
    n = re.sub(r"^[\s.,;:-]+|[\s.,;:-]+$", "", n)
    return re.sub(r"\s+", " ", n).strip().lower()


_HYDRATE_WORDS = r"(?:mono|di|tri|tetra|penta|hexa|hepta|octa|nona|deca|dodeca)?hydrate|\d*\s*[·•.]\s*\d*\s*h2o"
_OX_STATE = r"\s*\(\s*(?:i{1,3}|iv|v|vi{0,2})\s*\)"


def _variants(n):
    """The name as given, then without a hydrate, then also without 'metal' and an oxidation state, so
    'copper(II) sulfate pentahydrate' and 'sodium metal' find 'copper sulfate' and 'sodium'."""
    out = [n]
    no_hydrate = re.sub(r"\s*(?:" + _HYDRATE_WORDS + r")\b", "", n).strip()
    no_metal = re.sub(r"\s+(?:metal|pieces?|lumps?|granules|turnings|powder|wire|foil|ribbon)$", "", no_hydrate).strip()
    no_ox = re.sub(_OX_STATE, "", no_metal).strip()
    for v in (no_hydrate, no_metal, no_ox):
        if v and v not in out:
            out.append(v)
    return out


_bundle_keys = None


_lower_count = {}
for _f in safesop_names.FORMULAS:
    _lower_count[_f.lower()] = _lower_count.get(_f.lower(), 0) + 1
# lowercase formulas that still name one compound ("co" could be CO or Co, so a formula is used only when unambiguous)
_LOWER_FORMULAS = {f.lower(): v for f, v in safesop_names.FORMULAS.items() if _lower_count[f.lower()] == 1 and len(f) >= 4}

_ION_LIST = (r"hydrogencarbonate|hydrogensulfite|hydrogensulfate|chloride|nitrate|nitrite|sulfate|sulfite|dioxide|oxide|acetate|"
             r"bromide|iodide|hydroxide|carbonate|bicarbonate|hydrogen ?carbonate|fluoride|phosphate|dichromate|chromate|perchlorate|"
             r"chlorate|hypochlorite|cyanide|azide|hydride|sulfide|permanganate|oxalate|thiosulfate|acid")
_ION_WORD = re.compile(r"\b(?:" + _ION_LIST + r")\b")


def _compound_key(n):
    n = re.sub(r"\((?:i{1,3}|iv|v|vi)\)", "", n.lower()).replace("sulph", "sulf").replace("anhydrous ", "")
    return re.sub(r"\s+", " ", n).strip()


_ION_SYNONYMS = [(r"\bbicarbonate\b|\bhydrogen ?carbonate\b", "hydrogencarbonate"), (r"\bbisulfite\b|\bhydrogen ?sulfite\b", "hydrogensulfite"),
                 (r"\bbisulfate\b|\bhydrogen ?sulfate\b", "hydrogensulfate"), (r"\bferrous\b|\bferric\b", "iron"),
                 (r"\bcuprous\b|\bcupric\b", "copper"), (r"\bstannous\b|\bstannic\b", "tin"), (r"\bplumbous\b", "lead")]


def _ion_parts(n):
    k = _compound_key(n)
    for pat, rep in _ION_SYNONYMS:
        k = re.sub(pat, rep, k)
    ions = set(_ION_WORD.findall(k))
    rest = _ION_WORD.sub(" ", k).split()
    return ions, (rest[0] if rest else "")


def _different_compound(a, b):
    """True when two names are different salts or acids ('nickel chloride' and 'nickel nitrate', 'sodium chlorate' and
    'potassium chlorate'), not two spellings or names of one compound ('magnesium sulphate', 'sodium bicarbonate' and
    'sodium hydrogen carbonate', 'caustic soda')."""
    ia, ca = _ion_parts(a)
    ib, cb = _ion_parts(b)
    if not ia or not ib or not ca or not cb:
        return False                 # a trade name, a formula or a bare ion ("dichromate"): use the entry's own name
    return ia != ib or ca != cb


def normalise_name(name):
    """Standard name to search with: built-in aliases (NaCl, DCM) become their full name; grades and
    concentrations ('anhydrous', 'glacial', '95%', '1 M') are dropped. When the name itself is not in the offline
    data, a shorter form that is (no hydrate, no 'metal', no oxidation state) is used instead."""
    global _bundle_keys
    raw = (name or "").strip()
    from_formula = safesop_names.formula_name(raw) or _LOWER_FORMULAS.get(re.sub(r"\s*[·•∙⋅.]\s*\d{0,2}\s*h2o$", "", raw.lower()))
    # v12: "Ni(NO3)2·6H2O" (or "ni(no3)2·6h2o") -> "nickel nitrate"
    n = _strip_grade(from_formula or name)
    chem = audit._ALIASES.get(n) or audit._ALIASES.get((name or "").strip().lower())
    if chem and not _different_compound(n, _strip_grade(chem["names"][0])):
        n = _strip_grade(chem["names"][0])
    # v12: an entry that groups salts with the same hazards ("nickel nitrate", "nickel chloride"; "potassium chlorate",
    # "perchloric acid") must not give one of them the other's SDS
    n = SDS_NAMES.get(n, n)
    if _bundle_keys is None:
        _bundle_keys = set(load_bundle())
    mapped = None
    for v in _variants(n):
        v = SDS_NAMES.get(v, v)
        if v in _bundle_keys or v in MIXTURES:
            return v
        if mapped is None and v != n and any(v == x for x in SDS_NAMES.values()):
            mapped = v                      # "iron(ii) ammonium sulfate hexahydrate" -> look up "ammonium iron(ii) sulfate"
    return mapped or n


def fetch_json(url, timeout=REQUEST_TIMEOUT_S):
    """GET a PubChem JSON URL. Raises NotFound for HTTP 404 and LookupFailed for anything else that goes wrong."""
    with _rate_lock:                     # keep under PubChem's 5 requests a second across threads
        wait = _last_request[0] + PAUSE_S - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_request[0] = time.monotonic()
    req = urllib.request.Request(url, headers={"User-Agent": "SafeSOP-Auditor/1.0 (student project)"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise NotFound(f"HTTP 404 for {url}") from e
        raise LookupFailed(f"HTTP {e.code}") from e
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError, ValueError) as e:
        raise LookupFailed(f"{type(e).__name__}: {e}") from e


def find_cid(name, timeout=REQUEST_TIMEOUT_S):
    """PubChem compound ID for a name, or None if PubChem has no such name. Raises LookupFailed when it cannot ask."""
    url = f"{PUBCHEM}/rest/pug/compound/name/{urllib.parse.quote(name, safe='')}/cids/JSON"
    try:
        cids = fetch_json(url, timeout)["IdentifierList"]["CID"]
        return int(cids[0]) if cids else None
    except NotFound:
        return None
    except (KeyError, IndexError, TypeError, ValueError):
        return None


# --------------------------------------------------------------------------- parsing PubChem PUG View

GHS_TO_HAZARD = {}
for _codes, _hazard in [
    (("H224", "H225", "H226", "H228"), "flammable"),
    (("H220", "H221"), "flammable gas"),
    (("H314",), "corrosive"),
    (("H300", "H310", "H330"), "acutely toxic"),
    (("H301", "H311", "H331", "H302", "H312", "H332", "H370", "H372", "H340", "H341"), "toxic"),
    (("H350", "H351"), "carcinogen"),
    (("H360", "H361"), "reproductive toxin"),
    (("H317", "H334"), "sensitiser"),
    (("H315", "H318", "H319", "H335"), "irritant"),
    (("H270", "H271", "H272"), "oxidiser"),
    (("H260", "H261"), "water-reactive"),
    (("H240", "H241", "H242"), "explosive risk"),
]:
    for _code in _codes:
        GHS_TO_HAZARD[_code] = _hazard


def hazards_from_ghs(codes):
    """The audit's hazard words for a list of GHS H codes, in the order they first appear."""
    out = []
    for code in codes:
        for part in code.split("+"):
            hazard = GHS_TO_HAZARD.get(part[:4])
            if hazard and hazard not in out:
                out.append(hazard)
    return out


def _sections(node, out=None):
    """Every TOCHeading in a PUG View record, with the Information entries directly under it."""
    out = {} if out is None else out
    for sec in node.get("Section", []):
        out.setdefault(sec.get("TOCHeading", ""), []).extend(sec.get("Information", []))
        _sections(sec, out)
    return out


def _text(info):
    value = info.get("Value") or {}
    if value.get("StringWithMarkup"):
        return " ".join(s.get("String", "") for s in value["StringWithMarkup"]).strip()
    if value.get("Number"):
        return f"{value['Number'][0]:g} {value.get('Unit', '')}".strip()
    return ""


def _short(text, limit=300):
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[:limit - 1].rsplit(" ", 1)[0] + "…"


def _texts(sections, headings, limit=4):
    out = []
    for h in headings:
        for info in sections.get(h, []):
            t = _short(_text(info))
            if t and t not in out:
                out.append(t)
    return out[:limit]


_H_STATEMENT = re.compile(r"^(H\d{3}[A-Za-z]*(?:\s*\+\s*H\d{3}[A-Za-z]*)*)\s*(?:\(\s*[<>]?\s*(\d+(?:\.\d+)?)\s*%\s*\))?\s*:\s*(.*?)\s*(?:\[[^\]]*\])?\s*$")


_COMPANIES = re.compile(r"provided by\s+([\d,]+)\s+of\s+([\d,]+)\s+compan", re.I)


_NOT_MEETING = re.compile(r"not meeting GHS hazard criteria (?:per|by)\s+([\d,]+)\s+of\s+([\d,]+)", re.I)
_NOTE_SHARE = re.compile(r"does not meet GHS hazard criteria for\s*[<>]?\s*[\d.]+\s*%\s*\(\s*([\d,]+)\s+of\s+([\d,]+)\s*\)", re.I)


def _num(x):
    return int(x.replace(",", ""))


def _group_hazards(items):
    """H statements of one source group, most widely reported first, and any text that is not an H statement."""
    hazards, shares, note = {}, {}, None
    for info in items:
        if info.get("Name") != "GHS Hazard Statements":
            continue
        share = 1.0                           # old format: percentages count only the companies that gave hazard codes
        for s in (info.get("Value") or {}).get("StringWithMarkup", []):
            text = (s.get("String") or "").strip()
            companies = _COMPANIES.search(text)
            if companies:
                given, total = (_num(x) for x in companies.groups())
                share = given / total if total else 1.0
                continue
            m = _H_STATEMENT.match(text)
            if not m:
                note = note or text
                continue
            code, pct, statement = re.sub(r"\s+", "", m.group(1)), m.group(2), m.group(3)
            effective = (float(pct) if pct is not None else 100.0) * share
            if effective < 10:
                continue
            if code not in hazards or effective > shares[code]:
                hazards[code], shares[code] = {"code": code, "text": statement}, effective
    return [hazards[c] for c in sorted(hazards, key=lambda c: -shares[c])], note


def _not_meeting(items):
    """(not meeting, total) company reports when this group is ECHA's aggregated summary, else None."""
    best = None
    for info in items:
        for s in (info.get("Value") or {}).get("StringWithMarkup", []):
            text = s.get("String") or ""
            m = _NOT_MEETING.search(text) or _NOTE_SHARE.search(text)
            if m:
                found = tuple(_num(x) for x in m.groups())
                if best is None or found[1] > best[1]:
                    best = found
    return best


def _classified(items, hazards):
    pictograms, signal, precautions = [], None, []
    for info in items:
        value = info.get("Value") or {}
        if info.get("Name") == "Pictogram(s)":
            for s in value.get("StringWithMarkup", []):
                for mk in s.get("Markup", []):
                    m = re.search(r"(GHS\d{2})", mk.get("URL", ""))
                    if mk.get("Type") == "Icon" and m and m.group(1) not in [p["code"] for p in pictograms]:
                        pictograms.append({"code": m.group(1), "label": mk.get("Extra", "")})
        elif info.get("Name") == "Signal" and signal is None:
            signal = _text(info) or None
        elif info.get("Name") == "Precautionary Statement Codes":
            precautions = re.findall(r"P\d{3}(?:\+P\d{3})*", _text(info))
    return {"pictograms": pictograms, "signal": signal, "hazards": hazards, "precautions": precautions, "ghs_note": None}


def _ghs(infos):
    """PubChem lists one group per source (EU CLP, ECHA company reports, Japan NITE, Australia HCIS...), and some
    groups are linked to the wrong compound. ECHA's aggregated company reports decide when present: the group
    with the most reports wins, and if most reports say 'not hazardous' the compound is shown as not classified."""
    groups = {}
    for info in infos:
        groups.setdefault(info.get("ReferenceNumber"), []).append(info)
    unclassified = {"pictograms": [], "signal": None, "hazards": [], "precautions": []}
    echa = [(_not_meeting(items), items) for items in groups.values()]
    echa = [(counts, items) for counts, items in echa if counts and counts[1]]
    if echa:
        (no, total), items = max(echa, key=lambda e: e[0][1])
        if no * 2 >= total:
            return {**unclassified, "ghs_note": f"Reported as not meeting GHS hazard criteria per {no} of {total} company reports to ECHA."}
        hazards, _ = _group_hazards(items)
        if hazards:
            return _classified(items, hazards)
    note = None
    for items in groups.values():
        hazards, text = _group_hazards(items)
        if hazards:
            return _classified(items, hazards)
        note = note or text
    return {**unclassified, "ghs_note": note}


def parse_record(cid, safety, props):
    """Turn PubChem's 'Safety and Hazards' record and property records into one SDS summary."""
    record = safety.get("Record", {})
    sections = _sections(record)
    for prop in (props or {}).values():
        for heading, infos in _sections(prop.get("Record", {})).items():
            sections.setdefault(heading, []).extend(infos)
    first = lambda heading: next((t for t in (_text(i) for i in sections.get(heading, [])) if t), None)
    rec = {
        "found": True,
        "name": record.get("RecordTitle") or str(cid),
        "cid": int(cid),
        "cas": first("CAS"),
        "properties": {"boiling_point": first("Boiling Point"), "melting_point": first("Melting Point"),
                       "flash_point": first("Flash Point")},
        "first_aid": _texts(sections, ["First Aid", "Inhalation First Aid", "Skin First Aid", "Eye First Aid", "Ingestion First Aid"]),
        "storage": _texts(sections, ["Storage Conditions", "Safe Storage"]),
        "spill": _texts(sections, ["Spillage Disposal", "Cleanup Methods", "Isolation and Evacuation"]),
        "disposal": _texts(sections, ["Disposal Methods"]),
        "fire": _texts(sections, ["Fire Fighting", "Fire Fighting Procedures"]),
        "source_url": f"{PUBCHEM}/compound/{int(cid)}",
        "v": PARSER_VERSION,
    }
    rec.update(_ghs(sections.get("GHS Classification", [])))
    return rec


# --------------------------------------------------------------------------- lookup: bundle, cache, PubChem

def links(name, cid=None, cas=None):
    """Where to read the full SDS. Supplier searches use the CAS number when known (exact), else the name."""
    q = urllib.parse.quote(cas or name, safe="")
    return {
        "pubchem": f"{PUBCHEM}/compound/{int(cid)}" if cid else f"{PUBCHEM}/#query={urllib.parse.quote(name, safe='')}",
        "sigma": f"https://www.sigmaaldrich.com/US/en/search/{q}?focus=documents&page=1&perpage=30&sort=relevance&term={q}&type=sds",
        "fisher": f"https://www.fishersci.com/us/en/catalog/search/sds?selectLang=EN&store=&msdsKeyword={q}",
    }


REASONS = {
    "not on PubChem": "PubChem has no compound with this name: check the spelling, or it may be a mixture or a trade name.",
    "offline": "PubChem could not be reached (no internet, or PubChem is busy), and this reagent is not in the offline data.",
    "not looked up": "Not in the offline data, and it was not looked up online this time.",
    "time limit": "Skipped to keep the audit fast; it is not in the offline data yet.",
    "error": "PubChem's answer could not be read.",
    "mixture": "A mixture or polymer, so PubChem has no single-compound record; the supplier links search by its CAS number.",
}


_F_TEMP = re.compile(r"(-?\d+(?:\.\d+)?)(?:\s*(?:-|–|to)\s*(-?\d+(?:\.\d+)?))?\s*°\s*F\b")


def _celsius(value):
    """PubChem often gives the US (NTP) value in °F first: show °C, as the course does."""
    if not value or "°F" not in value:
        return value
    if "°C" in value:                                  # both given: keep the Celsius one
        value = re.sub(r"\s*\(\s*-?\d+(?:\.\d+)?\s*°\s*F\s*\)", "", value)
        value = re.sub(r"^\s*-?\d+(?:\.\d+)?\s*°\s*F\s*\(\s*(-?\d+(?:\.\d+)?\s*°\s*C)\s*\)", r"\1", value)
        return value
    m = _F_TEMP.search(value)
    if not m:
        return value
    conv = [round((float(x) - 32) * 5 / 9) for x in m.groups() if x is not None]
    lead = value[:m.start()].strip()                 # "greater than", "Sublimes at"
    return (lead + " " if lead else "") + " to ".join(str(c) for c in conv) + " °C"


def tidy(rec):
    """Make a record fit a Malaysian teaching lab: °C, no US-only emergency text (911, ERG guide excerpts)."""
    if not rec or not rec.get("found"):
        return rec
    rec = dict(rec)
    props = dict(rec.get("properties") or {})
    for k in ("boiling_point", "melting_point", "flash_point"):
        v = props.get(k)
        v = None if v is None or str(v).strip().lower() in ("", "none", "null", "n/a", "nan") else str(v)
        props[k] = _celsius(v)
    rec["properties"] = props
    for k in ("first_aid", "storage", "spill", "disposal", "fire"):
        items = []
        for t in rec.get(k) or []:
            if re.search(r"\bERG Guide\b|\bERG\b", t):
                continue
            t = re.sub(r"Call 911 or emergency medical service\.?", "Call emergency medical services.", t)
            t = re.sub(r"\b(?:call|dial) 911\b", "call emergency services", t, flags=re.I)
            items.append(t)
        rec[k] = items
    return rec


def not_found(name, reason="not on PubChem", cas=None):
    text = REASONS.get(reason, reason)
    if reason in ("offline", "not looked up", "time limit"):
        text += f' To keep it offline, run once with internet: python safesop_sds.py --add "{name}"'
    return {"found": False, "name": name, "reason": reason, "reason_text": text, "cid": None, "cas": cas,
            "signal": None, "pictograms": [], "hazards": [], "precautions": [], "ghs_note": None, "properties": {},
            "first_aid": [], "storage": [], "spill": [], "disposal": [], "fire": [], "source_url": None, "links": links(name, cas=cas)}


def _with_links(rec, name):
    rec = dict(rec)
    rec["links"] = links(rec.get("name") or name, rec.get("cid"), rec.get("cas"))
    return rec


def _remaining(deadline):
    if deadline is None:
        return REQUEST_TIMEOUT_S
    left = deadline - time.monotonic()
    if left <= 0.05:
        raise TimeLimit("time limit")
    return min(REQUEST_TIMEOUT_S, left)


class TimeLimit(LookupFailed):
    """The lookup's time budget ran out."""


def fetch_record(name, deadline=None):
    """Look a reagent up on PubChem. Raises NotFound when PubChem has no such compound, TimeLimit when the
    budget runs out, and LookupFailed for any other failure, so that an incomplete record is never cached."""
    cid = find_cid(name, _remaining(deadline))
    if cid is None:
        raise NotFound(f"no PubChem compound for {name!r}")
    view = f"{PUBCHEM}/rest/pug_view/data/compound/{cid}/JSON?heading="
    try:
        safety = fetch_json(view + urllib.parse.quote("Safety and Hazards"), _remaining(deadline))
    except NotFound:
        safety = {}                  # PubChem has no safety section for it: a real answer
    props = {}
    for heading in PROPERTY_HEADINGS:
        try:
            props[heading] = fetch_json(view + urllib.parse.quote(heading), _remaining(deadline))
        except NotFound:
            pass
    try:
        rec = parse_record(cid, safety, props)
    except Exception as e:           # an unexpected shape must not stop the audit
        raise LookupFailed(f"unreadable PubChem record: {e}") from e
    if not safety.get("Record", {}).get("RecordTitle"):
        rec["name"] = name
    return rec


def _cache_file(cache_dir, key):
    safe = re.sub(r"[^\w ,()+-]", "_", key)[:80]
    return Path(cache_dir) / f"{safe}.json"


def load_bundle(path=BUNDLE_PATH):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def lookup(name, cache_dir=CACHE_DIR, bundle=None, online=True, deadline=None):
    """SDS record for one reagent: bundled data, then the cache, then PubChem. Never raises.
    A record that is not found carries `reason`: "not on PubChem", "offline", "time limit" or "error"."""
    try:
        key = normalise_name(name)
        bundle = load_bundle() if bundle is None else bundle
        if key in bundle:
            return tidy(_with_links(bundle[key], name))
        if key in MIXTURES:
            return not_found(name, "mixture", MIXTURES[key])
        path = _cache_file(cache_dir, key)
        try:
            with open(path, encoding="utf-8") as f:
                cached = json.load(f)
            if cached.get("v") == PARSER_VERSION:
                return tidy(_with_links(cached, name))
        except (OSError, ValueError, AttributeError):
            pass
        if not online:
            return not_found(name, "not looked up" if deadline is None else "time limit")
        try:
            rec = fetch_record(key, deadline)
        except TimeLimit:
            return not_found(name, "time limit")
        except NotFound:
            return not_found(name, "not on PubChem")
        except LookupFailed:
            return not_found(name, "offline")
        try:
            Path(cache_dir).mkdir(parents=True, exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(rec, f, ensure_ascii=False)
        except OSError:
            pass
        return tidy(_with_links(rec, name))
    except Exception:
        return not_found(name, "error")


def lookup_many(names, budget_s=40, cache_dir=CACHE_DIR, bundle=None, workers=4):
    """Records for several reagents, in the given order. Offline and cached data first; online lookups run a few at a
    time, stop at the time budget, and stop altogether after the first sign that PubChem cannot be reached."""
    bundle = load_bundle() if bundle is None else bundle
    out = {name: lookup(name, cache_dir=cache_dir, bundle=bundle, online=False) for name in names}
    todo = [n for n, r in out.items() if not r["found"]]
    for n in todo:
        out[n] = not_found(n, "time limit")
    if not todo or budget_s <= 0:
        return out
    deadline = time.monotonic() + budget_s
    offline = threading.Event()

    def work(name):
        if offline.is_set():
            return name, not_found(name, "offline")
        rec = lookup(name, cache_dir=cache_dir, bundle=bundle, online=True, deadline=deadline)
        if rec.get("reason") == "offline":
            offline.set()
        return name, rec

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = [pool.submit(work, n) for n in todo]
        for fut in futures:
            name, rec = fut.result()
            out[name] = rec
    return out


def build_bundle(names, path=BUNDLE_PATH, log=lambda *a: None, save_every=10):
    """Download SDS data for a list of reagents into the bundled dataset (keeps what is already there).
    Saves as it goes, so an interrupted build keeps what it found."""
    data = load_bundle(path)
    report = {"found": [], "missing": [], "mixtures": []}

    def save():
        tmp = Path(str(path) + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        tmp.replace(path)

    try:
        for i, name in enumerate(names, 1):
            key = normalise_name(name)
            if (key in data and data[key].get("v") == PARSER_VERSION) or key in report["found"] \
                    or key in report["missing"] or key in report["mixtures"]:
                continue
            if key in MIXTURES:
                report["mixtures"].append(key)
                log(f"  mixture  {key}  (no single PubChem compound; the app links to supplier SDS by CAS {MIXTURES[key]})")
                continue
            try:
                data[key] = fetch_record(key)
                report["found"].append(key)
                log(f"  found    {key}  (CID {data[key]['cid']})")
            except NotFound as e:
                report["missing"].append(key)
                log(f"  MISSING  {key}  (not on PubChem)")
            except Exception as e:          # busy, offline, unreadable: not stored, so the next build retries it
                report["missing"].append(key)
                log(f"  FAILED   {key}  ({e}) - run the build again later to retry")
            if i % save_every == 0:
                save()
    finally:
        save()
    return report


def _reagent_list(path=ROOT / "sds_reagents.txt"):
    with open(path, encoding="utf-8-sig") as f:
        return [l.strip() for l in f if l.strip() and not l.startswith("#")]


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="Download PubChem safety data for SafeSOP Auditor.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--build", action="store_true", help="download every reagent in sds_reagents.txt into sds_data.json")
    group.add_argument("--add", nargs="+", metavar="NAME", help="add these reagents to sds_data.json")
    group.add_argument("--show", metavar="NAME", help="print the record SafeSOP would show for one reagent")
    args = parser.parse_args(argv)
    if args.show:
        print(json.dumps(lookup(args.show), ensure_ascii=False, indent=1))
        return 0
    names = _reagent_list() if args.build else args.add
    print(f"Looking up {len(names)} reagents on PubChem (about {len(names) * 1.5 / 60:.0f}–{len(names) * 3 / 60:.0f} minutes)…", flush=True)
    report = build_bundle(names, log=lambda m: print(m, flush=True))
    total = len(load_bundle())
    print(f"\nDone: {len(report['found'])} added, {len(report['missing'])} not found. sds_data.json now holds {total} reagents.")
    if report["missing"]:
        print("Not found (check the spelling, or add the CAS number as the name): " + ", ".join(report["missing"]))
    if report["mixtures"]:
        print("Mixtures/polymers (no PubChem compound; the app links to supplier SDS by CAS): " + ", ".join(report["mixtures"]))
    return 0 if total else 1


if __name__ == "__main__":
    sys.exit(main())
