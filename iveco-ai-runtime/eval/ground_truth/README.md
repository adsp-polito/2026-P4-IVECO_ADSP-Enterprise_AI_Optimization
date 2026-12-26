# IVECO technical Q&A benchmark (`tech_qa.jsonl`)

98 questions with reference answers. They are built on the public IVECO Italy and FPT Industrial
pages chosen by IVECO, plus the FPT on-road brochure. The benchmark is used to compare extraction
approaches (process 3), indexing variants, models (process 2) and prompt migrations (process 1)
on the same footing: answer quality, latency and cost.

## Rules

1. **Independent ground truth.** Every reference value was read from the source itself, never
   from the output of an extractor under test:
   - raw HTML tables (`tr`/`td`) and visible text
   - the raw CMS page state (`__JSS_STATE__` JSON) behind the FPT model cards
   - PDF pages rendered at 110-150 dpi
   - Playwright screenshots of the rendered tables

   Facts that exist only visually were checked on images stored in `evidence/`:
   - icons
   - labels positioned above column groups
   - chart bars
   - drawn availability dots
2. **Verifiable.** `python -m src.eval.ground_truth` re-checks every item against Bronze: each
   fact's `raw` string and each `quote` must be found in the cited document (for PDFs, on the
   cited page). Each fact must also appear in the reference answer, and every C10 absence pattern
   must match nowhere in the corpus. The absence patterns were also tested on positive examples,
   so a zero-hit result is meaningful.
3. **Atomic facts.** Answers are scored on `facts` (fact recall: numbers compared as numbers, in
   Italian or English format). An LLM judge is reserved for wording.
4. **Re-verify after a recrawl.** The sites change. `verified_on` records when each item was
   checked; re-run the validator on every new Bronze snapshot.

## Categories

| Cat | Items | What it tests | Why today's text indexing fails |
|---|---|---|---|
| C1 | 10 | fact in running text | baseline: should already work |
| C2 | 12 | simple tables, including the CMS `div` grids of the Missioni pages | the row/column association is lost in flat text |
| C3 | 12 | complex tables: multi-level and transposed headers, spans, PDF spreads, legends, drawn marks | values detach from their headers |
| C4 | 6 | meaning in icons or layout (cab pictograms; TRATTORE/CABINATO labels placed over column groups) | not in the text at all |
| C5 | 14 | FPT model cards rendered by JavaScript from the CMS state, metric and imperial units in one value | absent from the server HTML text |
| C6 | 6 | brochure range charts (power bands, emission standards per family) | the bar↔family link exists only in the layout |
| C7 | 10 | multi-KB: vehicles ↔ engines ↔ services (some need entity resolution by specs) | needs two retrievals and a join |
| C8 | 10 | services text | baseline for the services KB |
| C9 | 10 | aggregation, counting and comparison over many rows or documents | top-k chunks rarely hold all rows |
| C10 | 8 | not answerable from the sources (the system must abstain); each has a plausible distractor | hallucination check |

- **Languages:** 56 questions in Italian, 42 in English. Vehicles and services questions are in
  Italian; engine questions are in English, matching the sources. C7-04 asks in Italian about an
  English source.
- **Difficulty:** recorded per item.

## Item schema (one JSON object per line)

| Field | Meaning |
|---|---|
| `id` | `C<k>-<nn>` |
| `category` | `C1` … `C10` |
| `kb` | knowledge bases needed: `vehicles`, `engines`, `services` |
| `lang` | `it` / `en` |
| `question` | the question |
| `answer` | reference answer (states every fact) |
| `facts[]` | `{value, unit, raw}`: `value` is a number or a string used for scoring; `raw` is the exact surface form in the source |
| `evidence[]` | `{doc_id, url, kind, where, page?, quotes?, image?}`. `kind` is one of `text`, `html_table`, `div_grid`, `cms_state`, `pdf_text`, `pdf_table`, `pdf_chart`, `visual` |
| `answer_type` | `numeric`, `list`, `text`, `boolean`, `abstain` |
| `difficulty` | `easy`, `medium`, `hard` |
| `verified_by`, `verified_on` | how and when the item was checked |
| `notes` | traps, distractors, source quirks |
| `absent_patterns` | C10 only: `{scope, patterns[]}` |

## Validate

```bash
python -m src.eval.ground_truth --catalog data/bronze/web/catalog.jsonl
python -m src.eval.ground_truth --schema-only        # without Bronze data
```

## Errors found in the sources

These are kept as they are in Bronze; the benchmark avoids or documents them.

- **Wrong `<title>` on six FPT pages.** The title names another engine (e.g. the N67 HYTHANE bus
  page says "XCursor 13 Bus Engine"). The CMS page state names the page correctly; extraction
  uses it.
- **Copied text on the FPT CURSOR 9 H2 bus page.** Its description is copied from the XCURSOR 13.
- **Unit conversion errors on FPT model cards:**
  - N45 truck 118 kW: 580 Nm printed as "502 lb-ft" (should be 428).
  - CURSOR 11: 1080 kg printed as "2531 lb" (should be 2381).
  - CURSOR 13: 1132 kg printed as "2639 lb" (should be 2496).

  Questions use only consistent pairs.
- **F1C 152 kW torque speed conflict.** The web card and the brochure's LCV datasheet say
  1,400 rpm; the brochure's bus datasheet (p. 19) says 1,600 rpm (see C5-02 notes).
- **Shifted values in the Missioni range grids:**
  - S-eWAY battery capacity sits in the "Cambio" column.
  - X-Way power (CV) sits in "Tipo di alimentazione".
- **Header typos in the eDaily table:** "Wheelabases", "veichle".
- **Same step, different values on the Daily 4x4 page:** step 4175 appears in both the van and
  the cab angle tables, with different values. The questions use steps that exist in only one of
  them.

## Evidence images (`evidence/`)

| File | Source |
|---|---|
| `sway_cabinato_lineup.png`, `sway_ng_trattore_lineup.png` | rendered line-up tables (iveco.com/italy, S-Way pages) |
| `brochure_p07_diesel_portfolio_chart.png`, `brochure_p08_ng_portfolio_chart.png` | brochure charts (PDF pages 7, 8) |
| `brochure_p11_lcv_datasheet_L.png` / `_R.png` | LCV engine datasheet spread (PDF page 11) |
| `brochure_p27_front_axles.png`, `brochure_p28_rear_axles.png`, `brochure_p28_tag_axles.png` | axle datasheets |
| `brochure_p32_warranty.png` | extended warranty table (PDF page 32) |
