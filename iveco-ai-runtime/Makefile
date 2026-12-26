# IVECO IT AI Platform mock-up. `make help` lists the targets.
.PHONY: help lock build up down ps logs secrets harden certs dirs bootstrap \
        crawl extract runs workflow validate-gt upload-bronze crawl-local extract-local \
        api-key identity-user test-llm etl etl-check boot-service

PY = .venv/bin/python
COMPOSE = docker compose
TOOLS = $(COMPOSE) run --rm tools
# `make build` tags the image with the git commit ("-dirty" with uncommitted changes) and writes that
# tag to .image-tag; every other target runs the last built image, so a new commit without a new
# build does not break `make up` (there is no image with the new commit's tag yet)
BUILD_TAG := $(shell git describe --always --dirty 2>/dev/null || echo latest)
export IMAGE_TAG ?= $(shell cat .image-tag 2>/dev/null || echo latest)

help:          ## list the targets
	@grep -E '^[a-z-]+: .*##' Makefile | sed -E 's/:.*##/\t/'

# ------------------------------------------------------------------ platform lifecycle
lock:          ## exact dependency versions with hashes -> requirements.lock (commit it)
	bash scripts/platform/lock_requirements.sh

build:         ## build the image, push it to the Container Registry (tag = git commit) and as latest
	$(COMPOSE) up -d registry
	docker build -t localhost:5000/iveco/runtime:$(BUILD_TAG) .
	docker tag localhost:5000/iveco/runtime:$(BUILD_TAG) localhost:5000/iveco/runtime:latest
	docker push -q localhost:5000/iveco/runtime:$(BUILD_TAG)
	docker push -q localhost:5000/iveco/runtime:latest
	echo $(BUILD_TAG) > .image-tag

dirs:
	mkdir -p data/durable data/tmp data/bronze/web/blobs data/bronze/uploads data/silver data/silver-uploads

secrets:       ## Key Vault -> /run/iveco (tmpfs) for LiteLLM, Postgres and the Crawler Worker
	bash scripts/secrets/render.sh

harden:        ## network rules: Crawler Worker without metadata endpoint, private networks or host
	bash scripts/vm/harden_network.sh

certs:         ## self-signed TLS certificate of the Application Gateway (once)
	bash scripts/gateway/make_cert.sh

up: dirs secrets harden certs  ## start the whole platform
	$(COMPOSE) up -d --remove-orphans

down:          ## stop the platform (data and volumes kept)
	$(COMPOSE) down

ps:            ## containers, health and memory
	@$(COMPOSE) ps --format 'table {{.Service}}\t{{.Status}}'
	@docker stats --no-stream --format 'table {{.Name}}\t{{.MemUsage}}\t{{.CPUPerc}}'

logs:          ## follow the logs (make logs s=core-api)
	$(COMPOSE) logs -f --tail=100 $(s)

bootstrap:     ## one-time setup after provision.sh: function keys, UI DB, LLM keys, identity (idempotent)
	$(TOOLS) python -m src.platform.bootstrap

# ------------------------------------------------------------------ data pipeline (platform layout)
crawl:         ## Bronze: request -> Crawling Orchestration -> Crawler Worker (make crawl ARGS="--refresh")
	$(TOOLS) python -m src.crawl.orchestration --request $(ARGS)

extract:       ## Silver: extraction run on the Indexing API (make extract ARGS="--force")
	$(TOOLS) python -m src.platform.cli extract $(ARGS)

runs:          ## latest crawl and extraction runs (Table Storage)
	$(TOOLS) python -m src.platform.cli runs

workflow:      ## start a workflow: make workflow name=indexing | business-process
	$(TOOLS) python -m src.platform.cli workflow $(name)

validate-gt:   ## ground truth: check eval/ground_truth/tech_qa.jsonl against Bronze
	$(TOOLS) python -m src.eval.ground_truth

upload-bronze: ## mirror data/bronze to Azure Blob (prefix bronze/)
	bash scripts/data/upload_bronze.sh

# ------------------------------------------------------------------ single process (laptop, no platform)
crawl-local:   ## crawl in one process
	$(PY) -m src.crawl.run_crawl

extract-local: ## extraction in one process
	$(PY) -m src.ingest.run_approaches

etl:           ## ETL on the VM host (Docling needs the host venv): every stage, incremental, then Silver (e1-etl)
	$(PY) -m etl.pipeline $(ARGS)

etl-check:     ## ETL fact recall on Silver vs the saved baseline (exit 1 if a fact is lost)
	$(PY) -m src.eval.etl_recall $(ARGS)

# ------------------------------------------------------------------ administration
boot-service:  ## start the platform at every VM boot (systemd runs `make up`: secrets in tmpfs + network rules)
	sudo install -m 644 infra/systemd/iveco-platform.service /etc/systemd/system/iveco-platform.service
	sudo systemctl daemon-reload
	sudo systemctl enable iveco-platform.service
	systemctl is-enabled iveco-platform.service

api-key:       ## key for a 3rd-party app, printed once: make api-key app=<name>
	$(TOOLS) python -m src.integration.keys create $(app) --project tech-qa

identity-user: ## new random password for a user, printed once: make identity-user name=demo.engineer
	$(TOOLS) python -m src.identity.admin set-password $(name)

test-llm:      ## one call per tier through the LLM Engine Adapter (master key from Key Vault, operator only)
	@bash -c '. scripts/lib/kv.sh; KEY=$$(kv_get litellm-master-key) || exit 1; for m in tier-small tier-mid; do echo "== $$m"; \
	  printf "Authorization: Bearer %s\n" "$$KEY" | curl -s http://localhost:4000/v1/chat/completions -H @- \
	    -H "Content-Type: application/json" \
	    -d "{\"model\":\"$$m\",\"messages\":[{\"role\":\"user\",\"content\":\"Reply with: OK\"}]}" \
	  | python3 -c "import sys,json; r=json.load(sys.stdin); print(r.get(\"choices\",[{}])[0].get(\"message\",{}).get(\"content\", r))"; done'
