"""Checks for the learning links shown next to each issue (safety_links.json, safesop_links.py).

Run: python tests/test_links.py
"""
import json
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import safesop_audit as audit  # noqa: E402
import safesop_links as links  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "sops"
results = []


def check(name, ok, info=""):
    results.append(ok)
    print(("PASS " if ok else "FAIL ") + name + (f"  ({info})" if info and not ok else ""))


def test_json_is_valid():
    data = json.loads((ROOT / "safety_links.json").read_text(encoding="utf-8"))
    ids = [t["id"] for t in data["topics"]]
    check("json: topic ids are unique", len(ids) == len(set(ids)))
    check("json: every category has a fallback topic", all(data["fallback"].get(c) in ids for c in audit.CATEGORIES))
    bad = [l["url"] for t in data["topics"] for l in t["links"] if not re.match(r"https://", l["url"])]
    check("json: every link is https", not bad, bad)
    missing = [t["id"] for t in data["topics"] if not t["links"] or not t.get("bilibili")]
    check("json: every topic has links and a Bilibili search", not missing, missing)
    for t in data["topics"]:
        for l in t["links"]:
            if not all(l.get(k) for k in ("title", "title_zh", "source", "kind", "url")) or l["kind"] not in ("video", "guide"):
                check(f"json: link fields in {t['id']}", False, l)
                return
    check("json: every link has title, Chinese title, source, kind and url", True)


def topics(title, category="sequence", detail="", fix=""):
    return links.links_for({"title": title, "category": category, "detail": detail, "fix": fix})["topics"]


def test_rule_titles_match_the_right_topic():
    cases = {
        "Separatory funnel is shaken without venting": "sep_funnel",
        "A plastic syringe is used for a pyrophoric reagent": "pyrophoric",
        "Pyrophoric reagent used without an inert atmosphere": "pyrophoric",
        "Water-reactive reagent quenched with water": "reactive_metal",
        "Hydrofluoric acid is used in glassware": "hf",
        "No calcium gluconate gel for HF exposure": "hf",
        "Peroxide-forming solvent is distilled without a peroxide test": "peroxide",
        "Reflux without a condenser": "reflux",
        "Solvent is evaporated by direct heating": "evaporation",
        "Open flame near flammable solvents": "flame",
        "Water is added to concentrated acid": "acid",
        "Hazardous waste is poured down the sink": "waste",
        "A mercury thermometer is used": "mercury",
        "Compressed gas used without cylinder checks": "gas_cylinder",
        "Heating in a sealed vessel": "runaway",
        "No fume hood or ventilation is specified": "fume_hood",
        "Eye protection is not specified": "ppe",
        "No emergency information": "emergency",
    }
    wrong = {t: topics(t)[0] for t, want in cases.items() if topics(t)[0] != want}
    check(f"rules: {len(cases)} rule titles get the right first topic", not wrong, wrong)


def test_chinese_ai_titles():
    cases = {"分液漏斗振摇时没有放气": "sep_funnel", "未注明佩戴护目镜": "ppe", "废液直接倒入水槽": "waste",
             "缺少洗眼器和紧急喷淋信息": "emergency", "乙醚操作没有在通风橱中进行": "fume_hood"}
    wrong = {t: topics(t, "ppe")[0] for t, want in cases.items() if topics(t, "ppe")[0] != want}
    check("zh: Chinese AI titles get the right topic", not wrong, wrong)


def test_fallback_and_limits():
    check("fallback: an unmatched sequence issue gets the general topic", topics("Heater setting given in volts only") == ["general"])
    check("fallback: an unmatched waste issue gets the waste topic", topics("Label the bottle", "waste") == ["waste"])
    r = links.links_for({"title": "Pyrophoric syringe and sodium hydride quench", "category": "sequence"})
    check("limits: at most 2 topics and 3 links", len(r["topics"]) <= 2 and len(r["items"]) <= 3)
    check("bilibili: search link is a bilibili search URL", r["bilibili"].startswith("https://search.bilibili.com/all?keyword="))


def test_broken_file_gives_no_links(tmp=None):
    tmp = tmp or Path(tempfile.gettempdir()) / "safesop_bad_links.json"     # v12: works on Windows too
    tmp.write_text("{not json", encoding="utf-8")
    links.load(tmp)
    ok = links.links_for({"title": "Eye protection is not specified", "category": "ppe"}) is None
    links.load()
    check("robust: a broken safety_links.json gives no links instead of an error", ok)


def test_every_finding_on_the_40_sops_gets_links():
    if not FIXTURES.is_dir():
        check("corpus: fixtures present", False, str(FIXTURES)); return
    no_links, total = [], 0
    for path in sorted(FIXTURES.glob("SOP_*.txt")):
        result = audit.analyse(path.read_text(encoding="utf-8"), lambda text: [], filename=path.name)
        for f in links.attach(result["findings"]):
            total += 1
            if not f.get("links") or not f["links"]["items"]:
                no_links.append((path.name, f["title"]))
    check(f"corpus: all {total} findings on the 40 test SOPs have at least one link", not no_links, no_links[:5])


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print(f"{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)
