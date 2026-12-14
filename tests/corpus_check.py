"""Check SafeSOP against a folder of real handouts (the regression list from the v3 test report).

    python tests/corpus_check.py "C:\\path\\to\\handouts"

Runs the rule engine offline (no NER model, no network) on every PDF/DOCX in the folder and its subfolders,
then checks the assertions below. Exit code 0 = all passed."""
import io, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import safesop_audit as audit
import safesop_sds as sds


def main(folder):
    def offline(*a, **k):
        raise sds.LookupFailed("offline")
    sds.fetch_json = offline
    bundle = sds.load_bundle()
    lookup = lambda names: sds.lookup_many(names, bundle=bundle, cache_dir=Path(folder) / ".no_cache", budget_s=0.01)

    files = sorted(p for p in Path(folder).rglob("*") if p.suffix.lower() in (".pdf", ".docx"))
    results, problems = {}, []
    names, covered = set(), set()
    for p in files:
        t0 = time.time()
        try:
            text, notes = audit.read_upload_with_notes(p.name, p.read_bytes())
            r = audit.analyse(text, filename=p.name, notices=notes, sds_lookup=lookup)
        except Exception as e:                                     # 8. no exceptions
            problems.append(f"{p.name}: {type(e).__name__}: {e}")
            continue
        results[p.name] = r
        nums = {s["n"] for s in r["steps"]}
        for f in r["findings"]:                                    # 7. every finding points at a real step
            if f["step"] is not None and f["step"] not in nums:
                problems.append(f"{p.name}: finding '{f['title']}' points at missing step {f['step']}")
        for c in r["chemicals"]:                                   # 3. no course words as chemicals
            if c["as_written"].lower() in ("guidelines", "guideline", "procedure", "apparatus", "instructor", "objectives"):
                problems.append(f"{p.name}: '{c['as_written']}' listed as a chemical")
        for rec, c in zip(r.get("sds") or [], r["chemicals"]):
            names.add(c["as_written"].lower())
            if rec.get("found") or rec.get("reason") == "mixture":
                covered.add(c["as_written"].lower())
        data = audit.revised_to_docx(r["revised"], r.get("sds"))
        data = data.getvalue() if hasattr(data, "getvalue") else data
        back, _ = audit.read_upload_with_notes("export.docx", data)
        import docx
        d = docx.Document(io.BytesIO(data))
        full = "\n".join([x.text for x in d.paragraphs] + [c.text for t in d.tables for row in t.rows for c in row.cells])
        appendix = full.split("Reagent safety summaries", 1)[1] if "Reagent safety summaries" in full else ""
        if len(appendix) > 0.4 * len(full):                        # 4. the SDS appendix stays short
            problems.append(f"{p.name}: SDS appendix is {100 * len(appendix) // len(full)}% of the export")
        if len(audit.parse_sop(back)["steps"]) != len(r["steps"]):   # 8. Word round trip keeps the steps
            problems.append(f"{p.name}: export read back gives {len(audit.parse_sop(back)['steps'])} steps, not {len(r['steps'])}")
        print(f"{p.name[:55]:55} {len(r['steps']):3} steps  {len(r['chemicals']):2} chemicals  {len(r['findings']):2} issues  "
              f"{time.time() - t0:.1f}s")

    def named(part):
        return next((r for n, r in results.items() if part.lower() in n.lower()), None)

    def notice(r, words):
        return any(words in n["text"] for n in r["notices"])

    r = named("Exp 1 lab manual")                                  # 1.
    if r and len(r["steps"]) < 25:
        problems.append(f"Exp 1 lab manual: {len(r['steps'])} steps, expected at least 25")
    r = named("Experiment 1 (Manual)")                             # 2.
    if r and (len(r["steps"]) <= 2 or not (notice(r, "reads like safety rules") or notice(r, "rather than a procedure"))):
        problems.append("Experiment 1 (Manual): no 'not a procedure' notice, or only 2 steps")
    r = named("Experiment 6 (Manual)")                             # 5.
    if r:
        if any(f["category"] == "ventilation" and f["title"].startswith("No fume hood") for f in r["findings"]):
            problems.append("Experiment 6 (Manual): 'fume chamber' not counted as ventilation")
        if any("oven" in f["title"] and "H2" in f["detail"] for f in r["findings"]):
            problems.append("Experiment 6 (Manual): oven finding blames hydrogen gas")
    r = named("lab safety")                                        # 9. thin text still explained
    if r and not r["notices"]:
        problems.append("lab safety: no notice for a thin or rule-only document")
    if names:                                                      # 6. offline SDS coverage
        share = len(covered) / len(names)
        print(f"\nOffline SDS coverage: {len(covered)}/{len(names)} = {share:.0%}  (missing: {', '.join(sorted(names - covered)) or 'none'})")
        if share < 0.9:
            problems.append(f"offline SDS coverage {share:.0%} is below 90%: run python safesop_sds.py --build")

    print("\n" + ("All checks passed." if not problems else f"{len(problems)} problem(s):\n  " + "\n  ".join(problems)))
    return 0 if not problems else 1


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
