# Testing SafeSOP Auditor

## 1. Automated tests (about 2 minutes)

Run from the `SafeSOP-Auditor` folder (on macOS use `.venv/bin/python` and `/` instead of `\`):

```
python tests\test_report_v2.py
python tests\test_report_v3.py
python tests\test_report_v4.py
python tests\test_report_v5.py
python tests\test_report_v6.py
python tests\test_report_v9.py
python tests\test_report_v10.py
python tests\test_report_v11.py
python tests\test_report_v12.py
python tests\test_report_v13.py
python tests\test_sds.py
python tests\test_links.py
python tests\test_gemini_native.py
```

Expected: every file ends with all tests passed (540 tests in total):

| File | Passed |
|---|---|
| test_report_v2 | 18/18 |
| test_report_v3 | 14/14 |
| test_report_v4 | 16/16 |
| test_report_v5 | 15/15 |
| test_report_v6 | 39/39 |
| test_report_v9 | 80/80 |
| test_report_v10 | 118/118 |
| test_report_v11 | 49/49 |
| test_report_v12 | 62/62 |
| test_report_v13 | 68/68 |
| test_sds | 33/33 |
| test_links | 13/13 |
| test_gemini_native | 15/15 |

The tests use the team's test SOPs in `tests/fixtures` (40 SOPs with planted hazards, public web SOPs and external
formats). They do not need an API key or internet.

Optional, on a folder of your own lab handouts (PDF or Word): `python tests\corpus_check.py "C:\path\to\handouts"`.
The last line should read `All checks passed`.

## 2. Try it by hand

1. Start SafeSOP (`SafeSOP.exe`, `start.command`, or `python app.py` and open http://127.0.0.1:8000).
2. Click one of the two examples on the welcome page: a report appears.
3. Upload `sample_sops/SafeSOP test - acid and ether.docx`, a short SOP with planted hazards. Even without an API
   key (rule-based check) the report should include:

| Step | Severity | Issue |
|---|---|---|
| 1 | High | No eye protection / no gloves (Medium: no lab coat) |
| 2 | High | Water is added to concentrated acid |
| 3 | High | No fume hood or ventilation for diethyl ether |
| 4 | High | Separatory funnel is shaken without venting |
| 5 | High | Open flame near flammable solvents; solvent evaporated by direct heating |
| 6 | High | Hazardous waste is poured down the sink |
| Whole SOP | High | No emergency information |

4. Open the **Safe SOP** tab: unsafe sentences are rewritten and marked, and added safety steps are marked too.
   Export it as Word.
5. Click **中文** in the top bar to switch the interface and the report to Chinese (Chinese reports need a
   `GEMINI_API_KEY`, because the Chinese text is written by the AI review).
6. Turn off the internet and audit again: the report shows "Rule-based check" and the high-severity issues are still
   found.

## 3. Common problems

| Message | Fix |
|---|---|
| `No module named ...` | Packages are missing, or were installed into another Python. Run `pip install -r requirements.txt` with the same Python. |
| `Model weights not found` | Check that `safesop_ner/safesop_ner_head.safetensors` exists. |
| `No API key set` | Expected without a key: the rule-based check still runs. Set `GEMINI_API_KEY` for the AI review. |
| Couldn't connect to huggingface.co | The first start without `base_model/` needs internet to download the base model once. |
| "SafeSOP has stopped" banner | The program behind the page was closed. Start it again. |

The team's full Chinese test guide is in `docs/testing_guide_zh.txt`.
