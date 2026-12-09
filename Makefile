# One entry point for humans, agents and CI. `make check` is the gate before every PR.
.PHONY: install check lint fmt typecheck test synth up down secrets sim

UV := uv run --all-packages
# Exact CLI: the MCP Lambda's run.sh exec bit relies on this version's asset zip keeping file modes (spike S5).
CDK := npx --yes aws-cdk@2.1149.0

install:
	uv sync --all-packages --frozen
	lefthook install

lint:
	$(UV) ruff check .
	$(UV) ruff format --check .
	$(UV) python scripts/check_links.py

fmt:
	$(UV) ruff check --fix .
	$(UV) ruff format .

typecheck:
	$(UV) mypy

test:
	$(UV) pytest

synth:
	cd infra && $(CDK) synth --quiet -c stage=dev

secrets:
	gitleaks git --redact --no-banner .

check: lint typecheck test synth

# Local stack: DynamoDB Local + Prism mock of the Pey OpenAPI (no AWS account, no real money).
up:
	docker compose up -d --wait

down:
	docker compose down

# Pey simulator (test double) on :8090, foreground. Set PEY_SIM_WEBHOOK_URL / PEY_SIM_WEBHOOK_SECRET to receive webhooks.
sim:
	$(UV) python -m pey_sim
