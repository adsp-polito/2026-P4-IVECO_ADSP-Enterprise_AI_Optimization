# IVECO — Enterprise AI Runtime Optimization

Mock-up of the **IVECO IT AI Platform**, built for the IVECO IT AI Platform & CoE AI. Every component
of IVECO's Platform Architecture is its own container, with the same boundaries, the same call paths
and the same kinds of security controls: gateway, Entra-style tokens, a function key per caller,
Key Vault with a managed identity, and an isolated crawler. Real Azure services are used wherever the
student subscription allows; the others are stand-ins with the same interface. Moving to IVECO's
Azure tenant changes **configuration and replica counts only**: see
[docs/azure_mapping.md](docs/azure_mapping.md).

On this platform the project delivers the three processes IVECO asked for (e-mail of 2 Dec 2026):
extraction and indexing of tables and charts, model selection by cost and quality, and a multi-agent
runtime that answers in under 20 s.

All data is **public, open or synthetic**; no confidential IVECO data is used.
**Security and extensibility are acceptance criteria for every module**, on the same level as cost
and latency: see [docs/security_and_extensibility.md](docs/security_and_extensibility.md).

## Architecture

```
 3rd-party apps --(API key)--+          +-- Web Front End (browser, Entra-style sign-in)
                             v          v
                   Application Gateway  (only entry point: TLS, routing, headers, rate/body limits)
        +---------------+--------------+------------------+--------------------+
        v               v              v                  v
  Core API         UI Backend Auth   UI Backend No Auth   identity (Entra ID stand-in)
  Integration      + UI Backend DB
        |               |                                   Process Orchestration
        |   function key per caller                         ("Indexing", "Business Process")
        v               v                                          |
  +------------------- Core API layer -----------------------+ <---+
  |   Core API         Core Durable         Indexing API     |
  +------+------------------+----------------------+---------+
         v                  v                      v
  LLM Engine Adapter   Service Bus, Table Storage, Blob Storage, Translator,
  -> Gemini, Groq      Key Vault, Application Insights            (real Azure)

  Crawling Orchestration --(Service Bus)--> Crawler Worker --> IVECO / FPT public websites
                                            (isolated network)
```

| IVECO component | Container | Code / configuration |
|---|---|---|
| Application Gateway | `gateway` | `infra/gateway/nginx.conf` |
| Front End (Web) | served by `gateway` | `frontend/` |
| Entra ID + App Registration (stand-in) | `identity` | `src/identity/`, `config/identity.yaml` |
| UI Backend Auth / UI Backend No Auth | `ui-backend-auth`, `ui-backend-noauth` | `src/backend/` |
| UI Backend DB | `postgres`, database `uibackend` | `src/backend/db.py` |
| Core API Integration | `integration-api` | `src/integration/` |
| Process Orchestration (Logic Apps) | `process-orchestration` | `src/orchestration/`, `config/workflows/` |
| Core API: LLM gateway endpoint + Agentic Harness | `core-api` | `src/core/api.py`, `src/core/harness.py`, `config/agents/` |
| Core Durable | `core-durable` | `src/core/durable.py` |
| Indexing API | `indexing-api` | `src/core/indexing_api.py`, `src/ingest/` |
| Container Instance Crawling Orchestration | `crawler-orchestration` | `src/crawl/orchestration.py` |
| Container App Crawler Worker | `crawler-worker` | `src/crawl/worker.py`, `config/sources.yaml` |
| LLM Engine Adapter | `litellm` | `infra/litellm/config.yaml` |
| AI Search | `qdrant` (collections come with the index lab) | |
| Instance DB, cache | `postgres` (database `iveco`), `redis` | `infra/postgres/` |
| Container Registry | `registry` | `Dockerfile`, `requirements.lock` |
| Service Bus, Key Vault, Table Storage, Blob Storage, Translator, Application Insights | Azure | `src/platform/`, `scripts/azure/provision.sh` |
| Nebuly AI (stand-in) | Langfuse Cloud | LiteLLM callback |

Our components share one image. `src/platform/host.py` runs a module as a Function App: HTTP routes
plus Service Bus queue triggers and timer triggers, mapped 1:1 to Azure Functions triggers. Wiring is
configuration: service URLs, queues, tables, projects, roles and allowed callers are in
`config/platform.yaml`.

## Run it (Azure VM, Ubuntu)

```bash
cp .env.example .env && chmod 600 .env   # fill in the keys (read only by provision.sh)
bash scripts/azure/provision.sh   # once: Azure services, queues, tables; secrets into Key Vault
make lock                         # after a dependency change: requirements.lock with hashes
make build                        # image -> Container Registry, tagged with the git commit
make up                           # secrets to tmpfs, network rules, TLS certificate, all containers
make bootstrap                    # once: function keys, UI DB role, LLM keys, identity users
```

Web UI: open an SSH tunnel (`ssh -L 8443:127.0.0.1:8443 iveco-vm`), then go to
https://localhost:8443 (self-signed certificate). `make help` lists every target.

Only the gateway is meant for users (127.0.0.1:8443). The LLM Engine Adapter (4000), Postgres
(5432), Redis (6379), Qdrant (6333) and the registry (5000) listen on 127.0.0.1 for the operator.
The Function Apps publish no port.

## Data
Public pages chosen by IVECO (e-mail of 2 Dec 2026): IVECO Italy and FPT Industrial. Their line-up
tables, model spec cards, datasheets and charts are not indexed correctly by today's text-only
indexing. Sources are configured in `config/sources.yaml` (robots.txt respected, host allowlist,
rate limit, size and type limits).

| Knowledge base | Source | Bronze (crawl of 5 Dec 2026 through the platform, same as on 4 Dec) |
|---|---|---|
| `vehicles` (it) | iveco.com/italy: Daily, eDaily, Eurocargo, S-Way, S-eWay, X-Way, T-Way | 21 pages + 33 images used inside tables (15.2 MB) |
| `engines` (en) | fptindustrial.com on-road engines + On-Road brochure (PDF) | 29 pages + 1 PDF of 39 pages (5.3 MB) |
| `services` (it) | iveco.com/italy: IVECO Services, Missioni | 15 pages (6.7 MB) |

Total: 66 documents, 99 distinct files, 27.3 MB.

## Pipeline
Medallion layout: Bronze raw bytes → Silver elements → Gold chunks → serving index.

1. **Crawl (Bronze).** `make crawl` sends a request to the Crawling Orchestration. It sends discover
   and fetch jobs to the Crawler Worker over Service Bus, then writes `catalog.jsonl` and
   `crawl_log.jsonl`, mirrors the content-addressed blobs to Blob Storage, records the run in Table
   Storage and sends an extraction job to the Indexing API over Service Bus. A new source is one
   entry in `sources.yaml`.
2. **Ingestion lab (Silver, IVECO process 3).** The same documents go through several extraction
   approaches, compared on quality, latency and cost. Each approach is one registered function in
   `src/ingest/approaches.py`:

   | Family | Approaches |
   |---|---|
   | etl | `e1-etl` (`etl/`, `make etl` on the VM host): Detect → Normalize → Docling (layout model, TableFormer, OCR Italian + English, Whisper) → Clean (site template) → Tables (LLM + grounding check, rules as fallback) → Pictures (vision model) → Silver schema `silver/1` (`config/schemas/silver_element.json`). Check: `make etl-check` (benchmark fact recall) |
   | upload | `u0-formats` (PDF, scans, XLSX/CSV, DOCX/PPTX, HTML/MD/TXT/EML) |

   Every file passes the security gate (type from magic bytes, size, page limits). It is then
   parsed in an isolated worker process with a time limit (`src/ingest/sandbox.py`). Users upload
   files through the UI Backend to the Indexing API, which uses the same gate.
3. **Ground truth.** `eval/ground_truth/tech_qa.jsonl` holds 98 questions in 10 categories,
   Italian and English. Reference answers come from independent sources: raw HTML, CMS JSON,
   page renders and screenshots. See [eval/ground_truth/README.md](eval/ground_truth/README.md).

```bash
make crawl                    # Bronze, incremental (ARGS="--refresh" re-checks every page)
make extract                  # Silver: every approach, incremental (manifest: sha256@version)
make runs                     # latest crawl and extraction runs (Table Storage)
make workflow name=indexing   # the same chain as the weekly "Indexing" workflow
make validate-gt              # check every reference answer against Bronze
```

## Operations
- After every VM start: `make up`. The secrets in tmpfs and the Crawler Worker's network rules do
  not survive a reboot; the worker stays down until `make up` has put them back.
- Backups (`scripts/backup/`, Rome time): Postgres/Qdrant dump to Blob every 3 hours from 09:30 to
  21:30 while the VM runs (newest 15 kept); incremental VM disk snapshot at 21:45 and 15 min after
  every boot.
- Monitoring: Application Insights (Application Map with one node per component, logs, audit
  events); LLM usage in Langfuse (`scripts/check_langfuse.sh`).
- Cost: stop (deallocate) the VM when not in use.
