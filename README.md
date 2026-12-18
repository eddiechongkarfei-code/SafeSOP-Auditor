# SafeSOP Auditor

**Group 18:** Eddie Chong Kar Fai, Wu Mengxuan, Zhang Ruoyu, Wang Silin, Xiang Yuchen

Upload or paste a lab SOP. SafeSOP finds the chemicals, equipment and conditions in it, checks each step against
safety rules and Safety Data Sheets, and returns the issues it found plus a safer revised SOP (English or Chinese,
exportable as Word).

## Quick start (about 5 minutes)
1. Install Python 3.10 or newer (Windows: tick "Add python.exe to PATH").
2. Download this repository: green **Code** button → **Download ZIP**, then unzip it.
3. Start it:
   - Windows: double-click `SafeSOP.exe` (or `install.bat` the first time).
   - macOS: double-click `start.command`.
   - Any system: `pip install -r requirements.txt`, then `python app.py`, then open http://127.0.0.1:8000
4. Optional AI review and Chinese output: on Windows, double-click `start_with_gemini.bat` and type your Gemini key
   when asked (the key is not saved). Or: get a free Gemini key (https://aistudio.google.com/apikey), then on Windows
   double-click `start_with_gemini.bat` and paste the key when asked (it is used for that run only and not saved).
   You can also set the environment variable `GEMINI_API_KEY` yourself. Without a key, SafeSOP runs the rule-based
   check only.

The DistilBERT base model (`base_model/`, about 260 MB) is too large for this repository. On the first start the app
downloads it from Hugging Face automatically, so the first start needs internet.

## How it works
DistilBERT named-entity model → rule engine (fixed rules for high-hazard work) → offline SDS data, with PubChem as
backup → AI review (Gemini or Claude), with guardrails so the AI cannot drop or downgrade a high-severity rule
finding → revised SOP with every change marked.

The output is a draft for review by a qualified person, not a replacement for your institution's safety approval.

## Testing
See [TESTING.md](TESTING.md): 525 automated tests, a sample SOP with planted hazards in `sample_sops/`, and the
expected results.

## Details

Upload or paste a lab SOP. The agent splits it into steps, finds chemicals, equipment and reaction
conditions, checks five safety areas (PPE, ventilation, step order, waste, emergency) and drafts a
safer SOP with every change marked. Export as Word, Markdown or print to PDF.

## Files
- `app.py` – loads the trained NER model and starts the server (put it next to `train_safesop_ner.py`)
- `base_model/` – DistilBERT (distilbert/distilbert-base-cased at the pinned revision) shipped with the app, so it starts
  without internet. If the folder is missing, the app falls back to downloading the model from Hugging Face.
- `safesop_audit.py` – reading files, step splitting, hazard list, rule checks, safe-SOP drafting, Claude review
- `safesop_web.py` – Flask routes (`/api/audit` streams progress, `/api/export/docx`)
- `static/index.html` – the app interface
- `desktop.py` / `start.bat` – open the app in its own window instead of a browser (double-click `start.bat`)

## Run
    pip install -r requirements.txt
    python app.py --weights safesop_ner/safesop_ner_head.safetensors
    # Optional AI review (falls back to the rule-based check if offline or out of quota).
    # Free: Gemini key from https://aistudio.google.com/apikey
    #   PowerShell (this window):  $env:GEMINI_API_KEY="your-key"
    #   PowerShell (permanent):    setx GEMINI_API_KEY "your-key"   (then reopen PowerShell)
    #   Model (optional):          SAFESOP_LLM_MODEL, default gemini-3.8-flash
    # Paid alternative: ANTHROPIC_API_KEY for Claude (takes priority if set)
    # Any OpenAI-compatible server (Groq, Ollama): SAFESOP_LLM_URL + SAFESOP_LLM_MODEL (+ SAFESOP_LLM_KEY)
Open http://127.0.0.1:8000

## One-click start
- Windows: double-click `SafeSOP.exe` (installs the packages on first run, then opens the window). `start.bat` still works.
- macOS: double-click `start.command` (first run makes a `.venv` in this folder and installs the packages into it).
  If macOS blocks it, control-click it in Finder and choose Open.

## Hard rules for high-hazard work
Some hazards are checked by fixed rules so they are caught even when the AI review is unavailable: pyrophoric
organolithiums (inert atmosphere, glass syringes, quenching), sodium, sodium hydride and lithium aluminium hydride (water
quench, Class D extinguisher), piranha solution and aqua regia (mixing order, organic residue, never capped), hydrofluoric
acid (no glassware, calcium gluconate), cyanide and azide waste, nitration cooling, Pd/C kept wet, Tollens' reagent never
stored, and peroxide tests before distilling ethers. When a step itself tells the reader to do something unsafe, the safe SOP
rewrites that step (marked Revised) instead of only adding a note, and the same rewrites are applied to the AI's version.
`tests/test_report_v6.py` checks these against the team's 40 test SOPs in `tests/fixtures/sops`.

## Learning links next to each issue
Every issue card shows technique videos and safety guides (MIT Digital Lab Techniques Manual, U.S. Chemical Safety
Board, UC San Diego, UC Berkeley and USC safety videos, university EHS guides). The Chinese interface puts a Bilibili
search first, since YouTube is blocked in some places, and keeps the English originals below it.
The links live in `safety_links.json` (19 topics, checked 2026-12-11): an issue gets up to two topics whose words appear
in its title (else its detail or fix), or its category's fallback topic. Edit the JSON to add links; a broken file
only hides the links. Code: `safesop_links.py`. Tests: `python tests/test_links.py`

## v9: external SOPs, Chinese without a key, review coverage, evidence, privacy
- Outline numbering (4.1, 4.2), steps in Word tables, full-width and bracketed numbers, and captions inside steps are read
  correctly. 234 Chinese reagent names (`safesop_names.py`) and the usual Chinese safety wording feed the rule check, so a
  Chinese SOP is checked without an AI key (findings stay in English; a notice says the coverage is partial).
- Formulas and hydrates (Ni(NO3)2·6H2O) are recognised; SDS names drop hydrates, "metal" and oxidation states when that finds
  the offline record; each indicator is its own substance; a missing record says why (offline data / network / PubChem).
- Long SOPs go to the AI in parts of `AI_STEP_BUDGET` (6,000) characters; `result["coverage"]` and the Overview tab show which
  steps the rules and the AI reviewed, and which the AI could not. Each finding has `quote` (the words of its step), `origin`
  (rules / ai_checked / ai) and `rule_id`; the Issues tab links each quote to its step.
- The safe SOP is now a "suggested revision" that must be reviewed by a lab supervisor (page, Word footer, Markdown).
- Before the first AI review the page says what is sent and where (`/api/status`), with a "Local check only" mode
  (`local_only`); the file name is never sent and API keys are scrubbed from everything sent to the page.
- `/api/preview` shows the text, pages and steps read from a file before an audit.
- `tests/validation/`: label new SOPs independently, then `evaluate.py` gives recall and precision per area and every
  high-severity miss. Tests: `python tests/test_report_v9.py`

## v10: developer fix list (FIX-01 to 08) and the 50 public SOPs blind test
- Parsing: Procedure > Materials/Safety > Part A/B/C handouts, "Experimentals" headings, prose procedures after a short list,
  and Source/URL/Difficulty lines. Rules: metal-fire CO₂ advice, peroxides and metal spatulas, Swern, diazotisation,
  acid-chloride storage and HCl, iodomethane, NO₂ from nitric acid and metals, dry 2,4-DNPH/picric acid, acrylamide, azide waste,
  chromium(VI), aniline, phenol (PEG), heated chlorate, hydrogen evolution vs cylinders, gloves that are only removed.
- AI: JSON mode with a larger reply limit; the revision keeps five sections (missing ones from the rule revision), PPE moves to
  Before you start, notes to the developers are dropped, unsafe wording is replaced; Chinese reports are translated again where
  the AI left English. Word export: added notes take no step number; table rows never split across pages.
- Tests: `python tests/test_report_v10.py` (cases rebuilt from the reports in `tests/fixtures/web`).

## v11: the v6 70-sample acceptance report
- P0: a rewrite never touches a sentence that already forbids the act ("严禁倾倒至下水道", "never pour it down the sink"); azide and
  cyanide waste an AI revision files with halogenated or acid waste is replaced by its own labelled stream; notes such as
  "（请在下方状态栏中明确状态）" are removed.
- P2: Grignard dry/inert finding is high (the AI can no longer drop it); duplicate findings (venting, missing waste, emergency
  information) are merged; with only low-hazard chemicals the AI cannot raise severities and its own findings are at most medium;
  on a SOP the rules find compliant, only the AI's high findings are shown; "Venture" and "a state temperature" are corrected.
  HF: every glass vessel that holds the sample, the volumetric flask included, becomes PFA or polypropylene.
- Names: formulas in brackets after a name (FeCl3), oxides (MnO2, Ag2O), "a/b" mixtures split, class words ("disodium salt",
  "chemical agents") and vessel materials ("borosilicate") dropped, names inside longer names kept (2-methylbenzoic acid).
  SDS aliases for iron(II) ammonium sulfate; ferrocene, acetylferrocene, manganese dioxide added to `sds_reagents.txt`.
- Also: a solid (activated carbon, boiling chips) added to a boiling liquid is flagged and rewritten; wrapped titles whose last
  line is short ("Benzyl Azide", "(HF)") are joined. Tests: `python tests/test_report_v11.py`.

## v12: the v11 test report (V11-01 to V11-11)
- Long manuals (V11-01/02): a file over the limit, or a long file with several experiments, is split at its "Experiment 3",
  "Lab 5", "实验三" headings (a contents page and "cont'd" pages are folded in); the page lists the experiments and the one the
  user picks is audited (`/api/audit` sends a `choose` event; send it again with `section`). `/api/preview` lists them too.
- Step numbers up to 999, with a notice when the numbering jumps (V11-03).
- Revision steps the AI did not review, and high-risk steps whose rewrite did not apply, carry a note on the page, in Word and
  in Markdown (V11-04). Chinese azide rules: metal spoon/spatula, acid added or used to quench, azide waste at the step that
  disposes of it (sink or halogenated bin), all rewritten in Chinese and English; Chinese reports that fall back to the rule
  check get Chinese section headings (V11-05).
- SDS: formulas and hydrates ("Ni(NO3)2·6H2O", lowercase too) are looked up by name (V11-11); salts grouped in one hazard
  entry ("nickel chloride" with "nickel nitrate", "perchloric acid" with "potassium chlorate") no longer get each other's SDS.
  Run `python safesop_sds.py --build` once online to fill sds_data.json (V11-06/07).
- Tests use the system temp folder on Windows (V11-08). Tests: `python tests/test_report_v12.py`.

## v13: the 116-sample test report after v12
- Parsing (P0): steps without numbers after an "Equipment" sub-heading or "Materials and Equipment:" are the procedure, not part
  of the equipment list ("No procedure steps were found"); two or three long paragraphs are split into one step per sentence
  (numbered 1.1, 1.2 …); prose followed by a short numbered Notes list keeps the prose as the procedure; Chinese full stops
  split sentences. Aliases: "dichromate", chromates, chromic acid (Cr(VI)); 2,4-DNPH written with a space, a non-breaking
  hyphen or "2, 4-".
- Chinese (P1): the AI gets a glossary (this report's chemicals and common safety terms) and known mistranslations are
  corrected ("氟化氯 (HF)" -> 氢氟酸, 琉璃蚀刻 -> 玻璃刻蚀); duplicate or English section headings are merged into the five
  standard ones; one "（建议修订稿）" suffix; steps the AI left out are restored; long translations run in parallel batches.
- P2: almost-JSON replies (code fences, trailing commas, cut off at the end) are read instead of falling back to the rules;
  the HF glassware warning is one finding for every glass step (`also_steps`); NER noise words filtered; KClO3, KAl(SO4)2 and
  chromium(VI) formulas mapped. Tests: `python tests/test_report_v13.py`.

## SDS coverage: how to quote it
Coverage depends on which names are counted. `tests/corpus_check.py` counts the reagent names its rule extraction finds in the
handouts (95%, 63/66 on the 29 course handouts after v9: methyl orange, xylenol orange and bromocresol green were wrongly
counted as methyl red before). Counting every substance name the NER model marks across more documents gives a lower offline
figure; online, PubChem fills most of the rest. Quote the number with its basis (which documents, NER or rules, offline or online).

## Chinese / English
The EN / 中文 switch in the top bar changes the interface at once and is remembered. An audit run in Chinese asks the AI
review to write the findings, the whole safe SOP and a translation of each step in Simplified Chinese; Word and Markdown
exports follow the report's language. Without an AI key the report stays in English (the rule check is English-only) and
the app says so. High-severity findings from the rule check are always kept, whatever the AI answers.

## Desktop window (no browser)
    pip install pywebview
    python desktop.py        # or double-click start.bat

## Safety data sheets (SDS tab)
Each reagent the audit finds gets an SDS summary card (GHS pictograms and hazard statements, boiling/flash point,
first aid, storage, spills, disposal) from PubChem, plus links to the full supplier SDS (PubChem, Sigma-Aldrich, Fisher).
The same summaries are appended to the Word and Markdown exports.

Lookup order: `sds_data.json` (offline data shipped with the app) → `sds_cache/` (reagents looked up before) → PubChem online.
If a reagent cannot be found or the computer is offline, the card says so and still shows the links; the audit is never blocked.

Build the offline data once, on a computer with internet (about 5–10 minutes):

    python safesop_sds.py --build              # every reagent in sds_reagents.txt
    python safesop_sds.py --add "zinc chloride" "potassium bromide"
    python safesop_sds.py --show ethanol       # what the app would show

Add your course's reagents to `sds_reagents.txt` (one per line) before building. Ship `sds_data.json` with the app.

Which hazard classification is shown: PubChem lists one group per source (EU CLP, ECHA company reports, Japan NITE,
Australia HCIS…), and some groups are linked to the wrong compound. ECHA's aggregated company reports decide when they
exist; if most reports say the substance does not meet the GHS criteria (e.g. sodium chloride, sodium sulfate), it is
shown as not classified. Otherwise the first source with hazard statements is used.

Mixtures and polymers (starch, petroleum ether) have no single PubChem compound: their cards link to the supplier SDS
by CAS number. Silica gel is looked up as silicon dioxide.

After an update that changes how PubChem data is read, run `python safesop_sds.py --build` again: records made by the
older version are downloaded again (the reagents already up to date are skipped).

Tests: `python tests/test_sds.py`

## Known limits of the rule checks
- Gases from reactions are inferred only for a short list of reagent pairs: reactive metals with acids or alkalis (hydrogen),
  hypochlorite, nitrite, sulfide or cyanide with acids (chlorine, nitrogen oxides, hydrogen sulfide, hydrogen cyanide).
  Other products are not predicted, so read the reaction equation as well.
- Documents that are safety rules or equipment manuals rather than procedures are still reviewed, with a notice saying so.

## Checking against real handouts
    python tests/corpus_check.py "C:\path\to\handouts"
Runs every PDF/DOCX in the folder (and subfolders) offline through the rule engine and checks the regression list from
the v3 test report: no crashes, findings point at real steps, rule handouts get a notice, the Word export keeps its
steps and a short SDS appendix, and at least 90% of the reagents have offline SDS data.

