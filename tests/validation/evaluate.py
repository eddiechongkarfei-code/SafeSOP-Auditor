"""Score SafeSOP against SOPs labelled by lab-safety staff: recall and precision for each of the five areas,
and every high-severity hazard it missed. See 标注说明.md for how to label.

    python tests/validation/evaluate.py tests/validation/sops tests/validation/labels.csv
    python tests/validation/evaluate.py <folder> <labels.csv> --ai      # include the AI review (needs a key)

A finding matches a label when it is in the same file and area and on the same step (labels with no step match
findings about the whole SOP, or any step). Each label and each finding is matched at most once.
The results are also saved to tests/validation/results/<date>-<version>.json so versions can be compared.
"""
import argparse
import csv
import datetime
import hashlib
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))
import safesop_audit as audit  # noqa: E402
import safesop_sds as sds  # noqa: E402

CATS = list(audit.CATEGORIES)


def version():
    h = hashlib.sha256()
    for name in ("safesop_audit.py", "safesop_names.py", "safesop_sds.py", "sds_data.json"):
        h.update((ROOT / name).read_bytes())
    return h.hexdigest()[:10]


def audit_file(path, ai, ner):
    text, notes = audit.read_upload_with_notes(path.name, path.read_bytes())
    r = audit.analyse(text, ner, filename=path.name, notices=notes,
                      sds_lookup=lambda names: {n: sds.lookup(n, online=False) for n in names})
    if ai:
        r, _, _ = audit.enhance_with_claude(r)
    return r


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", type=Path)
    ap.add_argument("labels", type=Path)
    ap.add_argument("--ai", action="store_true", help="also run the AI review (sends the steps to the AI service)")
    ap.add_argument("--ner", action="store_true", help="load the NER model as the app does (slower)")
    a = ap.parse_args(argv)

    with open(a.labels, encoding="utf-8-sig") as f:
        labels = [r for r in csv.DictReader(f) if r.get("file") and r.get("category")]
    bad = [r for r in labels if r["category"] not in CATS or r.get("severity", "high") not in audit.SEVERITIES]
    if bad:
        sys.exit(f"Unknown category or severity in {len(bad)} label row(s), e.g. {bad[0]}. Categories: {', '.join(CATS)}")
    ner = lambda t: []
    if a.ner:
        from app import ROOT as APP_ROOT, load_ner
        ner = load_ner(APP_ROOT / "safesop_ner" / "safesop_ner_head.safetensors")

    files = sorted({r["file"] for r in labels})
    found, missing = {}, []
    for name in files:
        p = a.folder / name
        if not p.is_file():
            missing.append(name)
            continue
        found[name] = audit_file(p, a.ai, ner)
    if missing:
        print(f"Not found in {a.folder}: {', '.join(missing)}")

    tp, fn, fp = defaultdict(int), defaultdict(int), defaultdict(int)
    by_kind = defaultdict(lambda: [0, 0])          # (language or file type) -> [labels, found]
    high_missed, rows = [], []
    for name, r in found.items():
        mine = [l for l in labels if l["file"] == name]
        unused = list(r["findings"])
        lang = "zh" if audit.is_chinese(" ".join(s["text"] for s in r["steps"])) else "en"
        ftype = Path(name).suffix.lower().lstrip(".")
        for l in mine:
            step = int(l["step"]) if (l.get("step") or "").strip().isdigit() else None
            hit = next((f for f in unused if f["category"] == l["category"] and (step is None or f["step"] == step)), None)
            by_kind["lang:" + lang][0] += 1
            by_kind["file:" + ftype][0] += 1
            if hit:
                unused.remove(hit)
                tp[l["category"]] += 1
                by_kind["lang:" + lang][1] += 1
                by_kind["file:" + ftype][1] += 1
            else:
                fn[l["category"]] += 1
                if (l.get("severity") or "high") == "high":
                    high_missed.append(f"{name} step {l.get('step') or '-'} [{l['category']}]: {l.get('hazard', '')}")
            rows.append({"file": name, "step": step, "category": l["category"], "found": bool(hit), "finding": hit["title"] if hit else None})
        for f in unused:
            fp[f["category"]] += 1
            rows.append({"file": name, "step": f["step"], "category": f["category"], "found": None, "extra_finding": f["title"]})

    pct = lambda a, b: f"{100 * a / b:5.1f}%" if b else "   – "
    print(f"\nSafeSOP {version()}  ·  {len(found)} SOPs, {len(labels)} labelled hazards  ·  engine: {'rules + AI' if a.ai else 'rules'}\n")
    print(f"{'area':<14}{'labels':>7}{'found':>7}{'missed':>8}{'extra':>7}{'recall':>9}{'precision':>11}")
    summary = {}
    for c in CATS:
        n_lab = tp[c] + fn[c]
        print(f"{c:<14}{n_lab:>7}{tp[c]:>7}{fn[c]:>8}{fp[c]:>7}{pct(tp[c], n_lab):>9}{pct(tp[c], tp[c] + fp[c]):>11}")
        summary[c] = {"labels": n_lab, "found": tp[c], "missed": fn[c], "extra": fp[c]}
    T, F, P = sum(tp.values()), sum(fn.values()), sum(fp.values())
    print(f"{'all':<14}{T + F:>7}{T:>7}{F:>8}{P:>7}{pct(T, T + F):>9}{pct(T, T + P):>11}")
    print("\nBy language / file type (recall): " + ", ".join(f"{k} {pct(v[1], v[0]).strip()} of {v[0]}" for k, v in sorted(by_kind.items())))
    print(f"\nHigh-severity hazards missed: {len(high_missed)}")
    for m in high_missed:
        print("  - " + m)
    print("\n'extra' findings are not labelled: check each one; it is either a false alarm or a hazard the labels missed.")

    out = ROOT / "tests" / "validation" / "results"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{datetime.date.today()}-{version()}{'-ai' if a.ai else ''}.json"
    path.write_text(json.dumps({"version": version(), "engine": "rules+ai" if a.ai else "rules", "files": len(found),
                                "summary": summary, "high_missed": high_missed, "rows": rows}, ensure_ascii=False, indent=1),
                    encoding="utf-8")
    print(f"Saved {path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
