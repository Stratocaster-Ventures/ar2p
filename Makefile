# One entry point for humans, agents and CI. `make check` is the gate before every PR.
.PHONY: install check lint fmt typecheck test synth up down secrets sim
.PHONY: help demo e2e
.DEFAULT_GOAL := help

UV := uv run --all-packages
# Exact CLI: the MCP Lambda's run.sh exec bit relies on this version's asset zip keeping file modes (spike S5).
CDK := npx --yes aws-cdk@2.1149.0

help: ## List the targets
	@grep -hE '^[a-z0-9-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-10s %s\n", $$1, $$2}'

install: ## uv sync + lefthook git hooks
	uv sync --all-packages --frozen
	lefthook install

lint: ## ruff check + format check
	$(UV) ruff check .
	$(UV) ruff format --check .
	$(UV) python scripts/check_links.py

fmt: ## ruff fix + format
	$(UV) ruff check --fix .
	$(UV) ruff format .

typecheck: ## mypy --strict
	$(UV) mypy

test: ## pytest (never the network, never real money)
	$(UV) pytest

synth: ## cdk synth for stage dev (no AWS credentials)
	cd infra && $(CDK) synth --quiet -c stage=dev

secrets: ## gitleaks over the git history
	gitleaks git --redact --no-banner .

check: lint typecheck test synth ## lint + typecheck + test + synth: the gate before every PR

# Local stack: DynamoDB Local + Prism mock of the Pey OpenAPI (no AWS account, no real money).
up: ## DynamoDB Local :8000 + Pey mock (Prism) :4010; needs Docker
	docker compose up -d --wait

down: ## stop the local stack
	docker compose down

# Pey simulator (test double) on :8090, foreground. Set PEY_SIM_WEBHOOK_URL / PEY_SIM_WEBHOOK_SECRET to receive webhooks.
sim: ## Pey simulator (test double) on :8090, foreground
	$(UV) python -m pey_sim

e2e: ## Offline mandate-web end to end vs the Pey simulator; needs `make up` (Docker), never AWS or Pey
	$(UV) python scripts/mandate_web_e2e.py

# sim_demo.py is NOT offline: it tunnels two simulators to a deployed stage (ADR 009). Pass its flags in ARGS.
demo: ## Simulators for a deployed-stage demo; needs AWS credentials, a deployed stage and cloudflared (ARGS=...)
	$(UV) python scripts/sim_demo.py $(ARGS)
