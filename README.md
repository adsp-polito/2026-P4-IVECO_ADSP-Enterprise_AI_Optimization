<p align="center">
  <img src="docs/readme/hero.svg" alt="Enterprise AI Runtime Optimization: 16 containers, 98 benchmark questions, 5,615 structured elements, facts found from 58% to 84%" width="100%">
</p>

<p align="center">
  <img src="https://img.shields.io/badge/status-checkpoint_2-0F9D9A" alt="Status: checkpoint 2">
  <img src="https://img.shields.io/badge/Python-3.14-1F2933" alt="Python 3.14">
  <img src="https://img.shields.io/badge/search-BM25_%2B_e5--large-0F9D9A" alt="Search: BM25 + e5-large">
  <img src="https://img.shields.io/badge/data-public_or_sample-1F2933" alt="Data: public or sample">
</p>

<p align="center">
  <a href="#the-problem">Problem</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#results">Results</a> ·
  <a href="#known-limits">Limits</a> ·
  <a href="#roadmap">Roadmap</a> ·
  <a href="#run-it">Run it</a>
</p>

Companies build AI assistants on their own documents, but often pick the extraction, indexing and model by guess. With IVECO, we build a test bench that **measures how each choice changes quality, cost and latency**.

> **First result:** with structured extraction and better chunking, the share of facts that search brings back rises from **58% to 84%**. The cheapest good setup finds **2.3× more facts within 1,000 tokens** than the baseline.

## The problem

Plain text indexing works for paragraphs. It fails on the two things engineers ask about most:

| | What goes wrong | What we do |
|---|---|---|
| **Line-up tables** | `500` is indexed without its header, so nobody knows it is the engine power | One record per row: `Motore: XC13 \| Potenza CV: 500 \| Coppia Nm: 2.200` |
| **Engine spec cards** | The numbers sit in JSON inside the page code and never reach the index | Read that JSON first: 20 engine pages give 199 records |

The project covers three processes: **indexing**, **model comparison** and **model migration**. The target is a complete multi-agent answer in under 20 seconds.

## How it works

```mermaid
flowchart LR
    A["<b>Bronze</b><br/>118 documents<br/>web, PDF, Office,<br/>images, audio, video"] --> B["<b>Extraction</b><br/>detect · normalize<br/>parse · clean · enrich"]
    B --> C["<b>Silver</b><br/>5,615 elements<br/>118 tables<br/>889 records"]
    C --> D["<b>Chunking</b><br/>5 methods"]
    D --> E["<b>Search</b><br/>5 methods"]
    E --> F["<b>Answer</b><br/>LLM with sources<br/><i>next step</i>"]
    G["<b>Benchmark</b><br/>98 questions<br/>248 facts"] -. scores .-> E

    classDef dark fill:#1F2933,stroke:#1F2933,color:#FFFFFF
    classDef teal fill:#0B7F7C,stroke:#0B7F7C,color:#FFFFFF
    classDef next fill:#F3F6F6,stroke:#9AA8AE,color:#1F2933,stroke-dasharray:5 4
    class A,C,G dark
    class B,D,E teal
    class F next
```

**Extraction.** Docling reads layout and tables, OCR reads scans in Italian and English, Whisper reads speech, and a vision model reads charts. Values written by a model are kept only if they pass a check against the source. 98% of the benchmark facts are present in the output.

**Benchmark.** 98 questions in 10 types, in Italian and English. Expected answers come from the original pages, never from our extractor, so the test does not grade itself.

<details>
<summary><b>The platform underneath</b></summary>
<br/>

A mock-up of an enterprise AI platform with open components: 16 containers on one small Azure VM (2 vCPU, 8 GB).

```mermaid
flowchart LR
    UI["Web UI"] --> GW["Gateway"] --> H["Agentic harness"] --> LL["LiteLLM<br/>approved models"] --> M["LLM"]
    H -. index comes next .-> Q[("Qdrant<br/>vectors")]
    H --> P[("Postgres<br/>records")]
    H --> R[("Redis<br/>cache")]
    LL -.-> LF["Langfuse<br/>cost and latency"]

    classDef dark fill:#1F2933,stroke:#1F2933,color:#FFFFFF
    classDef teal fill:#0B7F7C,stroke:#0B7F7C,color:#FFFFFF
    classDef store fill:#F3F6F6,stroke:#9AA8AE,color:#1F2933
    class UI,GW,LL,M dark
    class H teal
    class Q,P,R,LF store
```

</details>

## Results

<p align="center"><img src="docs/readme/results.svg" alt="Bar chart. Facts found in the top 5 chunks: raw text with keyword search 58%, raw text with hybrid and reranker 66%, structured rows with hybrid 72%, small-to-big with hybrid 78%, small-to-big with hybrid and reranker 84%" width="85%"></p>

Better search on raw text helps a little. Better data helps more: with raw text, 20% of the facts never reach the index.

### Quality against cost

| Setup | Facts, top 5 | Facts within 1,000 tokens | Tokens sent | Search time* |
|---|:---:|:---:|:---:|:---:|
| Raw text, keyword search (baseline) | 58% | 32% | 2,400 | 0.002 s |
| **Structured rows, hybrid: best balance** | 72% | **74%** | **800** | **0.2 s** |
| Small-to-big, hybrid | 78% | 66% | 1,660 | 0.2 s |
| **Small-to-big, hybrid + reranker: best quality** | **84%** | **78%** | 2,000 | 9 s |

<sub>* Laptop CPU. "Small-to-big" searches single rows and returns the whole section around them.</sub>

### By question type

<p align="center"><img src="docs/readme/categories.svg" alt="Facts found per question type, baseline and best setup. Hidden spec cards rise from 22% to 100%, aggregation from 24% to 72%; questions across two knowledge bases stay at 42 to 43%" width="85%"></p>

<details>
<summary><b>All 25 combinations</b></summary>
<br/>
<p align="center"><img src="docs/readme/heatmap.svg" alt="Heatmap of facts found for five chunking methods and five search methods, from 38% to 84%" width="85%"></p>

Full numbers: [step4/results/results.md](step4/results/results.md)

</details>

## Known limits

- **Retrieval only.** We measure whether the facts reach the model, not yet whether its answer is correct.
- **No held-out questions yet.** Methods were compared on the same 90 answerable questions. The four gains over the baseline are significant (paired bootstrap, 95%), but the ranking still needs a fresh test set.
- **Slow reranker.** It adds 6 to 17 points, but takes 8 to 22 seconds per query on a CPU.
- **Questions across two knowledge bases** stay near 43%: one search rarely finds both the truck and its engine.
- **Icon-only table cells** still lose their meaning, and our score does not notice it.

## Roadmap

<p align="center"><img src="docs/readme/roadmap.svg" alt="Ten steps: platform, benchmark and extraction done; indexing in progress; model choice, agents and latency started; RAG, migration and evaluation next" width="100%"></p>

**Up next:** answers with sources (RAG), the index on the platform, SQL for questions over many rows, and a two-step search for questions across knowledge bases.

## Run it

The indexing comparison runs offline on a laptop, without an LLM or API keys. It needs the extracted data in `vm-copy/`, and the first run downloads the models.

```bash
cd step4
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt    # Linux/macOS: .venv/bin/python

.venv/Scripts/python bench.py --only bm25    # quick check, keyword search only
.venv/Scripts/python bench.py --rerank       # all 25 combinations (slow on CPU)
```

Each run overwrites `step4/results/`. To redraw the figures after a full run:

```bash
step4/.venv/Scripts/python docs/readme/make_figures.py    # from the project folder
```

## Project structure

```text
├── step4/                     Indexing comparison
│   ├── bench.py               5 chunking × 5 search methods, scoring
│   └── results/               Tables and per-question scores
├── vm-copy/iveco-ai-runtime/  Platform, extraction pipeline and benchmark
│   ├── etl/                   Extraction: detect, normalize, parse, clean, enrich
│   ├── eval/ground_truth/     98 questions with facts and evidence
│   └── src/, config/, infra/  Platform services
├── slides/                    Checkpoint 2 deck and its build script
└── docs/readme/               Figures of this page, drawn from the results
```

## Team

**Team T7:** Erfan Moghadasian · Paniz Falahatinezhad · Sina Ghiabi<br>
**Supervisor:** Prof. Giuseppe Rizzo, Politecnico di Torino<br>
**Industry partner:** IVECO

<sub>Applied Data Science Project, Politecnico di Torino, 2026.</sub>
