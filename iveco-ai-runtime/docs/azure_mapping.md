# Mock-up ↔ IVECO IT AI Platform

The mock-up mirrors the layers and component boundaries of IVECO's *IT AI Platform — Architecture and
Integration Guide* (Platform Architecture, Agentic Harness, Foundry Agents LLM Flow): one container
per component, the same call paths, and the same security model (gateway, Entra ID tokens, a function
key per caller, Key Vault with a managed identity). Code and images are the same in both; only
configuration and replica counts change.

Status:
- **Azure**: the real Azure service, in the student subscription.
- **local**: implemented in this repository, running in its own container.
- **stand-in**: a free substitute with the same interface.
- **not deployed**: not possible on a zero budget; the integration point is named.

## Component map

| IVECO layer / component | Mock-up | Status |
|---|---|---|
| 3rd Parties Clients (App) | any HTTP client with an API key, through Core API Integration | local |
| Front End: Web interfaces | static web app (`frontend/`) served by the gateway: sign-in, chat, documents, workflows, status | local |
| Front End: Teams Custom App, IVECO Welcome Portal | not deployed: need a Microsoft 365 tenant; they would call UI Backend Auth like the web app | not deployed |
| Application Gateway | `gateway` (nginx): TLS 1.2/1.3, routing, security headers, rate and body limits | stand-in |
| Core API Integration | `integration-api`: OpenAI-compatible endpoint for 3rd-party apps (API key, per-key rate limit) | local |
| UI Backend Auth | `ui-backend-auth`: validates Entra-style tokens; conversations, uploads, admin workflows | local |
| UI Backend No Auth | `ui-backend-noauth`: public configuration and component status | local |
| UI Backend DB | Postgres database `uibackend`, own role, rows scoped by user | local |
| Process Orchestration: "Indexing" and "Business Process" (Logic Apps) | `process-orchestration`: workflows in `config/workflows/*.yaml` (HTTP, Service Bus send, Table read, Until, Recurrence); run history in Table Storage | stand-in |
| Core API | `core-api`: LLM gateway endpoint with governance (approved models per project, caps, audit) and the 6-step Agentic Harness | local |
| Core Durable | `core-durable`: orchestrations started over Service Bus; instance state in Table Storage; resumes after a restart without repeating finished calls | local |
| Indexing API | `indexing-api`: upload through the security gate, extraction runs (queue trigger), Translator | local |
| LLM Engine Adapter | `litellm`: model tiers and fallbacks (10 s per attempt; after a timeout or a server error straight to the fallback, so an agent stays within its 20 s budget), cache, cost; one virtual key per component, limited to its models | local |
| Azure OpenAI, AI Foundry multi-instance, AWS Bedrock | Gemini and Groq free tiers behind the LLM Engine Adapter | stand-in |
| AWS Lambda | not deployed: its role (short background jobs) is covered by Core Durable | not deployed |
| AI Search multi-instance | `qdrant` (running; collections per knowledge base come with the index lab) | stand-in |
| Service Bus | Service Bus Basic, 6 queues (`crawl-requests`, `crawl-jobs`, `crawl-results`, `ingest-jobs`, `durable-jobs`, `eval-jobs`) | Azure |
| Key Vault (shared and dedicated) | one Key Vault; access with the VM's managed identity | Azure |
| Log Analytics, Application Insights, Azure Monitor | Application Insights on Log Analytics (daily cap); OpenTelemetry in every component, one Application Map node per component; `/health` reports where telemetry goes | Azure |
| Nebuly AI (integration Function) | Langfuse Cloud, fed by the LLM Engine Adapter callback with project, user and session | stand-in |
| Grounding with Bing | not deployed (paid): would be one tool in the Agentic Harness registry | not deployed |
| Container Registry | `registry` (Docker registry 2.8): one image of ours, tagged with the git commit | stand-in |
| AI (Document) Intelligence | blocked on Azure for Students (`SpecialFeatureOrQuotaIdRequired`): local extractors (PyMuPDF, Tesseract OCR, vision model fallback) | stand-in |
| Translator | Translator F0, called by the Indexing API | Azure |
| Blob Storage | container `iveco-raw`: Bronze blobs, catalogs, crawl logs, uploads; `backups` | Azure |
| Instance-specific SQL DB | Postgres database `iveco`: empty until the index lab stores the extracted tables there | local |
| Table Storage | `pipelineruns`, `durableinstances`, `workflowruns`, `auditlog`, `apikeys`, `modelhealth` | Azure |
| Container Instance Crawling Orchestration | `crawler-orchestration`: plans the run, sends jobs, collects results, writes the catalog, starts the extraction; never parses web content | local |
| Container App Crawler Worker | `crawler-worker`: discovers and fetches; isolated network, queue-scoped keys only | local |
| External Systems: Internet | IVECO Italy and FPT Industrial public websites (robots.txt respected) | local |
| External Systems: SharePoint Online | not deployed: needs a tenant; would be one discovery plugin (Microsoft Graph) + one source entry | not deployed |
| Entra ID, App Registration | `identity`: OpenID discovery, JWKS, RS256 tokens with Entra claims (`iss`, `aud`, `oid`, `tid`, `roles`), app roles from `config/identity.yaml` | stand-in |
| Hosting | IVECO-VM (Azure, Spain Central, 2 vCPU, 8 GB) + Docker Compose | Azure |

## Call paths

| From | To | Authentication |
|---|---|---|
| Browser | gateway → `identity` | user name + password → access token (password grant; production: authorization code + PKCE) |
| Browser | gateway → `ui-backend-auth` | `Authorization: Bearer <token>`, validated against the JWKS |
| 3rd-party app | gateway → `integration-api` | `x-api-key` (only its SHA-256 is stored) |
| `ui-backend-auth`, `integration-api`, `core-durable`, `process-orchestration` | `core-api`, `core-durable`, `indexing-api`, `process-orchestration` | `x-functions-key`: one key per (callee, caller), allowed callers in `config/platform.yaml` |
| `core-api`, `indexing-api` | `litellm` | virtual key per component (`llm-key-core-api`, `llm-key-indexing`) |
| Function Apps | Key Vault, Service Bus, Table Storage, Blob, Translator, Application Insights | VM managed identity → Key Vault → service keys |
| `crawler-orchestration` | `crawler-worker` | Service Bus only: the worker has Listen on `crawl-jobs` and Send on `crawl-results`, nothing else |

## How IVECO runs the same code

| Component | Mock-up | IVECO production | Change |
|---|---|---|---|
| Function Apps | one container each (`src/platform/host.py`: FastAPI routes, queue triggers, timer triggers) | Azure Functions, Python v2 model: `AsgiFunctionApp` for the routes, `service_bus_queue_trigger`, `timer_trigger`; or Container Apps | handlers unchanged; a thin `function_app.py` per app |
| Core Durable | Service Bus + instance state in Table Storage | Durable Functions (orchestrator + activities) | each orchestration step becomes an activity |
| Process Orchestration | YAML workflows | Logic Apps Standard with the same actions (HTTP, Service Bus, Table, Until, Recurrence) | one Logic App per workflow file |
| Function keys | Key Vault secrets `fnkey-<app>--<caller>` | Function host keys, one named key per caller | same `x-functions-key` header |
| Identity | `identity` stand-in | Entra ID + App Registration; app roles assigned to groups | `OIDC_ISSUER`, `OIDC_AUDIENCE`, `OIDC_JWKS_URL` |
| Gateway | nginx | Application Gateway WAF_v2 (certificate from Key Vault) | same routes |
| Registry | Docker registry on 127.0.0.1:5000 | Azure Container Registry | `REGISTRY=<name>.azurecr.io` |
| Model engines | Gemini, Groq | Azure OpenAI and AI Foundry models; Bedrock Anthropic | one entry per model in `infra/litellm/config.yaml`; tier names unchanged |
| Vector search | Qdrant | Azure AI Search multi-instance (hybrid + semantic ranker) | search adapter + env |
| Databases | Postgres container | Azure SQL / PostgreSQL Flexible Server | `UI_DB_HOST`, connection settings |
| Cache, rate limits | Redis container | Azure Cache for Redis | `REDIS_URL` |
| LLM analytics | Langfuse | Nebuly AI | callback in the adapter config |
| Network isolation | Docker networks `edge`, `core`, `crawl` + host firewall rules | VNet with subnets, NSGs, private endpoints | infrastructure template |
| Crawling | public websites (`config/sources.yaml`) | the same + SharePoint Online through Microsoft Graph | one discovery plugin + one source entry |
| Front End | static web app | Teams Custom App and web | none in the backend |
| Secrets | Key Vault + VM managed identity | Key Vault + Function App managed identities | none |

Every backend is chosen by environment variable (`SECRETS_BACKEND`, `QUEUE_BACKEND`, `TABLE_BACKEND`,
`BLOB_BACKEND`, `TELEMETRY_BACKEND`). The offline tests run every component in memory.

## Agentic Harness integration

The Core API runs IVECO's six steps. Behaviour comes from the agent profile (`config/agents/*.yaml`),
not from code.

| IVECO step | Implemented now | Added by the IVECO tasks |
|---|---|---|
| 1 Initialize execution | model, generation settings, round / time / token limits from the profile | cache, engine and tier choice, budgets |
| 2 Prepare model input | instructions, multi-shot examples, history within a token budget | intent gate, decomposition, semantic routing; only the selected skills; RAG context |
| 3 Request model response | through the Core API checks (approved model, caps, audit) and the LLM Engine Adapter | smallest sufficient tier, schema output, streaming |
| 4 Select continuation path | final answer, tool calls, or stop at the round or time limit | validator; escalate the tier only on failure |
| 5 Execute actions | registered tools run concurrently; a failing tool is reported to the model | skills and sub-agents with their own profile |
| 6 Return outcome | answer + tokens, cost, latency, rounds, warnings; audit record | aggregation without an LLM, streaming |

## Capacity planning
Capacity per replica is measured with a load test (LLM mocked, so the architecture is measured
independently of free-tier limits). Results and the scaling formula go to `docs/capacity_planning.md`.
