# Security and extensibility

Both are acceptance criteria for every module, on the same level as cost and latency.
Every control below marked *implemented* is checked by the platform tests of the development
repository (offline and on the running platform).

## Security controls

### Platform

| Layer | Control | Status |
|---|---|---|
| Entry point | One entry point: the Application Gateway on 127.0.0.1:8443, reached through an SSH tunnel. Every other port is bound to 127.0.0.1 or not published; only SSH listens on public interfaces | implemented |
| Gateway | TLS 1.2/1.3 only; HSTS, Content-Security-Policy (`self` only, no inline script), `X-Frame-Options DENY`, `nosniff`, `no-referrer`, Permissions-Policy; rate limits per client IP (API 10/s, sign-in 10/min); 25 MB body limit; static files GET/HEAD only; no server version (`infra/gateway/nginx.conf`) | implemented |
| User identity | Entra-style access tokens: RS256, validated against the JWKS (signature, issuer, audience, expiry; `exp`, `iat`, `iss`, `aud`, `sub` required). Production: Entra ID with the same claims, configuration only | implemented |
| Sign-in (stand-in) | Passwords stored only as scrypt hashes (N=16384, r=8, p=1) in Key Vault; constant-time comparison; the same work for unknown users; 5 failures lock the account for 15 min; new passwords are random and printed once | implemented |
| Authorization | App roles → permissions in `config/platform.yaml`: knowledge bases, upload, admin. Checked by UI Backend Auth on every request; Core API then narrows the knowledge bases to the agent's project, so a caller can never widen the scope | implemented |
| Service to service | One function key per (callee, caller) in Key Vault (`x-functions-key`), constant-time comparison; a callee accepts only the callers listed for it; the caller name goes into the audit record | implemented |
| 3rd-party apps | API keys printed once; only the SHA-256 is stored; scoped to projects; rate limit per key (Redis, shared by replicas); revocation takes effect at once. If Redis is down the limit fails open and an event is logged (availability first) | implemented |
| Model governance | Approved models per project (403 otherwise); input size cap (413), `max_tokens` cap, per-call timeout; one LLM Engine Adapter key per component, limited to its models; the master key is used only by `make bootstrap` and `make test-llm` | implemented |
| Secrets | Only in Key Vault, read with the VM's managed identity. Nothing in images, compose files or git. The third-party containers (LiteLLM, Postgres) and the Crawler Worker get files rendered into `/run/iveco` (tmpfs, mode 700). Scripts never put a secret on a command line (`scripts/lib/kv.sh`). `.env` (chmod 600) is read only by `provision.sh` to fill Key Vault | implemented |
| Containers | Non-root (uid 1000), read-only root filesystem, tmpfs `/tmp`, all Linux capabilities dropped, `no-new-privileges`, memory limits, health checks | implemented |
| Supply chain | One image of ours, built from `requirements.lock` (exact versions + hashes, `pip install --require-hashes`), tagged with the git commit (`-dirty` if uncommitted changes) in the Container Registry; the Python base image and every third-party image pinned by digest (an update is a deliberate change, verified by the tests of the development repository) | implemented |
| Networks | `edge` (gateway, identity, UI Backend, Core API Integration), `core` (Function Apps, adapter, databases), `crawl` (Crawler Worker only). Postgres, Redis, Qdrant and the adapter are not on `edge` | implemented |
| Crawler Worker isolation | It parses untrusted web content, so it is cut off: own network with no route to other containers, the VM, private ranges, the metadata endpoint or the Azure WireServer except DNS (host firewall rules, `scripts/vm/harden_network.sh`); no managed identity, no Key Vault, no Table or Blob access; only two queue-scoped keys (Listen on `crawl-jobs`, Send on `crawl-results`). It is not restarted at boot before the rules are re-applied. The orchestration never parses web content | implemented |
| Databases | UI Backend DB has its own login, owner of its database only; `CONNECT` revoked from PUBLIC on every database; every query is scoped by the user id from the token | implemented |
| Audit | One record per model call (caller app, user, project, model, tokens, cost, latency, status) in Table Storage `auditlog` and Application Insights, written asynchronously | implemented |
| Logs | Request logs hold method, path, status and duration only: no query strings, bodies or tokens | implemented |

### Data pipeline

| Layer | Control | Status |
|---|---|---|
| Crawling | https only; per-source host allowlist; DNS must resolve to public IPs (SSRF guard), re-checked on every redirect hop; no credentials in URLs; content-type allowlist + magic bytes; 25 MB response cap; timeouts; robots.txt honoured (RFC 9309); at most one request every 2 s per host across all worker replicas; identifying User-Agent (`src/crawl/fetcher.py`, `config/sources.yaml`) | implemented |
| File intake | Type allowlist by **magic bytes** (not extension), extension/type agreement, size limit, zip-bomb guard (unpacked size + ratio), encrypted-PDF rejection, page limit (`src/ingest/security.py`). Uploads: upload permission + knowledge-base permission, streamed to disk, stored under their SHA-256 | implemented |
| Parsing | Every parse runs in an isolated worker process with a time limit per document. On timeout the worker is killed and replaced, the document is recorded as failed and the batch goes on. The worker is recycled every 200 documents (`src/ingest/sandbox.py`). E-mail attachments pass the same gate | implemented |
| Data access in RAG | Mandatory retrieval filter by the user's knowledge bases; citations | index lab |
| Personal data | PII detection and masking before indexing | index lab |
| Prompt injection | Prompt Guard on user input and retrieved text; documents wrapped as data; poisoned-document tests | multi-agent task |
| Tools | Per-agent tool allowlist (`capabilities.tools` in the profile); read-only SQL, row limit, timeout | multi-agent task |
| Models | No confidential data to free tiers (the mock-up uses public data only; the ETL checks each document's data class first: `llm.data_classes` in `config/etl.yaml`). Production: Azure OpenAI (no training on data), EU region | model lab |

Configurable limits:
- env: `INGEST_MAX_FILE_MB`, `INGEST_MAX_UNZIPPED_MB`, `INGEST_MAX_ZIP_RATIO`, `INGEST_MAX_PDF_PAGES`,
  `INGEST_PARSE_TIMEOUT_S` (default 300 s), `OCR_MIN_CONFIDENCE`, `VISION_ESCALATION`,
  `CRAWL_IDLE_TIMEOUT_S`
- `config/platform.yaml`: per project `models`, `max_tokens`, `timeout_s`, `max_input_chars`; roles;
  callers
- crawler, in `config/sources.yaml`: `min_interval_s`, `timeout_s`, `max_bytes`, `allowed_types`,
  `respect_robots`, and `allow_hosts` per source

## Data and evaluation integrity

- **Public data only.** The sources are the IVECO Italy and FPT Industrial pages chosen by IVECO.
- **Immutable raw layer.** Bronze files are content-addressed (sha256) and never edited. Every
  extraction result is traceable to the exact bytes it came from (manifest: `sha256@version`).
- **Independent ground truth.** Reference answers were read from the sources (raw HTML, CMS page
  JSON, PDF renders, screenshots), never from an extractor under test. `make validate-gt`
  re-checks every reference value against Bronze. For questions that must not be answerable, it
  checks that the answer is absent from the corpus.

## Extension points

Each extension is configuration or one registered function. Nothing else changes.

| To add | Do |
|---|---|
| Platform component (Function App) | one module with `app = FunctionApp("<name>")` (routes, `@app.queue_trigger`, `@app.timer_trigger`) + one service in `docker-compose.yml` + its allowed callers in `config/platform.yaml` |
| Workflow | one file in `config/workflows/` (actions: `http`, `queue.send`, `table.get`, `until`; optional `recurrence`) |
| Agent | one profile in `config/agents/` (instructions, examples, model, limits, capabilities) |
| Tool for agents | one `Tool(spec, fn)` in `src/core/harness.TOOLS`, enabled per agent in its profile |
| Long-running job | one function with `@orchestration("<name>")` in `src/core/durable.py` |
| Project | one entry under `projects` in `config/platform.yaml` (approved models, knowledge bases, limits) |
| Role | one entry under `roles` (knowledge bases, upload, admin) + the role in `config/identity.yaml` |
| 3rd-party app | `make api-key app=<name>` (revoke: `python -m src.integration.keys revoke`) |
| Model | one entry in `infra/litellm/config.yaml` + the project's `models` list |
| Web source | one entry in `config/sources.yaml` (+ a discovery plugin in `src/crawl/discover.py` only if the site needs one) |
| Extraction approach | one function with `@approach(...)` in `src/ingest/approaches.py`; the runner, the incremental manifest and the comparison pick it up |
| File type (ETL) | a format Docling reads: its file name in `parse.inputs` of `config/etl.yaml`; any other: one function with `@reader(".<ext>")` in `etl/transform/parse/readers.py` |
| Site with `<div>` tables | its CSS selectors under `sources.<id>.div_tables` in `config/etl.yaml` (default: the ARIA roles of the web standard) |
| Pictures read by the vision model | the picture classes in `pictures.classes` of `config/etl.yaml` (Docling's classifier decides) |
| Data class of a source | `sources.<id>.data_class` in `config/etl.yaml`; which classes may go to the models: `llm.data_classes` |
| Silver field or schema change | a new version of `config/schemas/silver_element.json` (`meta.schema`), so Indexing can read old and new files |
| File type (upload path) | one function + `@register("<mime>")` in `src/ingest/formats.py` |
| Benchmark question | one line in `eval/ground_truth/tech_qa.jsonl`, checked by `make validate-gt` |
| Azure service backend | one class behind the same interface in `src/platform/` (queue, tables, secrets, blob), selected by env |
