# S05: MCP server (`mcp` 2.3) on Lambda behind API Gateway HTTP API

Nov 30, 2026. Synth only: nothing deployed (no AWS account tonight). Measured on a deployed stage Dec 1, 2026 (see the
last update).

## Question

Can the `mcp>=2.3` Streamable HTTP app run as a Python 3.12 arm64 Lambda behind an HTTP API, stateless, with the
Host allowlist, packaged from our uv workspace without Docker? Lambda Web Adapter (LWA) or Mangum?

## What we did

- `services/mcp/` (workspace member `ar2p-mcp`): `MCPServer` with the `docs/features/mcp-server.md` §3 instructions and one stub
  tool, `get_checkout_status`, that returns a fixed fake status.
  `create_app(PLATFORM_HOST)` = `streamable_http_app(stateless_http=True, json_response=True,
  transport_security=TransportSecuritySettings(allowed_hosts=[host, host + ":*"]))`.
- Read the installed SDK source (`.venv/.../mcp/server/`) to check `docs/features/mcp-server.md` §1 (findings below).
- Ran the app under uvicorn and drove it with the official `mcp.Client` (`scripts/mcp_smoke.py`), in both protocol
  eras: `mode="auto"` (2026-07-28, no handshake) and `mode="legacy"` (initialize handshake). Also MCP Inspector
  CLI via `npx @modelcontextprotocol/inspector --cli`.
- Ran the same ASGI app under Mangum with a synthetic HTTP API v2 event, twice (cold, then warm).
- CDK: `AR2PPlatform` got the Lambda + `POST /mcp` and `GET /mcp` routes. The bundle was built by `make synth` with uv
  on the host, then run in `public.ecr.aws/lambda/python:3.12-arm64` (Docker used only for this check) with the
  smoke script inside the container.

## Results

### Lambda Web Adapter vs Mangum

| | Lambda Web Adapter (v1.1.0, layer `LambdaAdapterLayerArm64:30`) | Mangum |
|---|---|---|
| Works with this app | Yes. uvicorn runs the unchanged ASGI app; the lifespan starts once per execution environment. | **No, on warm invocations.** Invocation 1 returns 200. Invocation 2 raises `LifespanFailure`: `StreamableHTTPSessionManager .run() can only be called once per instance`. Mangum runs the ASGI lifespan per invocation, and the SDK's session manager refuses a second start. A workaround means rebuilding the app per request. |
| Same code locally and on Lambda | Yes: `uvicorn ar2p_mcp.server:app` in both. | No: a separate `handler = Mangum(app)` entry point. |
| Cold start / size | Adds one layer (the Rust adapter, a few MB) and starts a uvicorn process. Bundle: 30 MB unzipped (41 MB with `.pyc`), ~10 MB zipped. uvicorn accepting after **0.6–0.7 s** in the Lambda arm64 image (Docker on Apple silicon; real Lambda unmeasured: Q-MCP-COLDSTART). | No extra process, slightly smaller. Moot given the lifespan failure. |
| Streaming / SSE | Buffered by default. `AWS_LWA_INVOKE_MODE=response_stream` needs Lambda response streaming, which an HTTP API integration doesn't give us. We don't need it: `json_response=True` returns one JSON body per POST, and tools return in < 10 s. | Buffered only. Same conclusion. |
| Stateless fit | Good. `stateless_http=True` + 2026-07-28 needs no sessions; any warm or cold instance serves any request. | Same in principle, blocked by the lifespan issue. |
| CDK packaging | Zip asset + layer ARN + `AWS_LAMBDA_EXEC_WRAPPER=/opt/bootstrap` + handler `run.sh`. | Zip asset, handler `module.handler`. |

**Decision: Lambda Web Adapter** (as `docs/features/mcp-server.md` §1 preferred).

### Packaging a uv workspace member without Docker

`infra/ar2p_infra/platform_stack.py` `UvBundling` is a CDK `ILocalBundling`:

1. `uv export --package ar2p-mcp --no-dev --frozen --no-editable --no-hashes`
2. `uv pip install --target <asset> --python-platform aarch64-manylinux2014 --python-version 3.12
   --only-binary :all: --no-binary ar2p-mcp`. That fetches Linux arm64 wheels from the lockfile and builds only our
   own workspace member from source. When `ar2p-mcp` depends on the `ar2p` library, add it to `--no-binary`.
3. `python -m compileall --invalidation-mode unchecked-hash`. `/var/task` is read-only, so without shipped `.pyc`
   every cold start recompiles: measured locally, 2.5–4.0 s import without `.pyc` vs ~1.0 s with. `unchecked-hash`
   because the asset zip resets file mtimes, which invalidates timestamp-based `.pyc`. Bundling asserts the host
   Python is 3.12 (`.pyc` magic must match the runtime).
4. Copy `run.sh` (`exec python3 -m uvicorn ar2p_mcp.server:app --host 127.0.0.1 --port "${AWS_LWA_PORT:-8080}"
   --no-access-log`).

The CDK CLI's asset zip (`aws-cdk` 2.1149.0, pinned in the `Makefile`; `zipDirectory` → `addFiles` in its
`lib/index.js`) keeps each file's `mode` (so `run.sh` stays executable, 755 in the asset dir) and sets every mtime to
1980-01-01, which is why the `.pyc` use `unchecked-hash`.

The asset hash covers `uv.lock`, `services/mcp` (minus tests) and the stack file, so bundling reruns only when one of
those changes. `make synth`: ~9 s with a fresh bundle, ~4.6 s cached (main without the Lambda: ~4.7 s).
The fallback Docker image in `BundlingOptions` is never used: local bundling either succeeds or raises.

### SDK facts (`mcp` 2.3.0, read from the installed source)

- `from mcp.server import MCPServer`: correct. `from mcp.server.apps import Apps` and `client_supports_apps`: exist.
- `MCPServer.streamable_http_app(...)` takes `transport_security`, `stateless_http` (default **False**) and
  `json_response` (default False). We must pass `stateless_http=True` explicitly.
- Protocol versions: `MODERN_PROTOCOL_VERSIONS = ("2026-07-28",)`; handshake-era versions are still served.
- Host allowlist: `TransportSecuritySettings(allowed_hosts=[H, H + ":*"])` works as documented. The 421 comes from the
  SDK auto-enabling a **localhost-only** allowlist when `transport_security` is None (and `host` keeps its default
  `127.0.0.1`), so any real hostname gets `421 Invalid Host header`.
- **Origin:** with protection on, any request carrying an `Origin` not in `allowed_origins` gets **403**. Ours is
  empty, so browser-based clients are refused (Q-MCP-ORIGIN).
- **GET /mcp:** in stateless mode, a handshake-era GET (no `MCP-Protocol-Version: 2026-07-28`) opens an SSE stream
  that never sends anything. On Lambda that holds the invocation until the timeout. `NoStandaloneSSE` middleware
  answers `GET /mcp` with `405 Allow: POST` (spec-legal "no stream offered"); a 2026-07-28 GET already gets 405 from
  the SDK. API Gateway routes `GET /mcp` to the function so clients see 405, not API Gateway's 404.
- Python `ToolAnnotations` uses snake_case kwargs (`read_only_hint=True`); the wire format is camelCase
  (`readOnlyHint`).

## Not verified (needs a deployed URL; S6 with the maintainer)

- Real Lambda Init Duration.
- That API Gateway forwards `Host` = the execute-api domain through LWA (expected; a wrong `PLATFORM_HOST` would show
  up as 421 on every call).
- MCP host custom connectors against the URL (Q-MCP-ORIGIN, Q-MCP-STATELESS-GET).

After `cdk deploy`: `AR2P_SMOKE_ALLOW_REMOTE=1 uv run python scripts/mcp_smoke.py <McpUrl output>`.

**Update (feat/mcp-p0-tools):** the platform tag is now `aarch64-manylinux_2_28`. With the `ar2p` library
(argon2-cffi) in the bundle, `argon2-cffi-bindings` 26.2.0 has no manylinux2014 aarch64 wheel; the python3.12
runtime is Amazon Linux 2023 (glibc 2.34), so 2_28 wheels load. `ar2p` is in `--no-binary` too. The bundle grew to
~80 MB unzipped (boto3, cryptography, argon2); re-measure cold start (Q-MCP-COLDSTART).

**Update (#9):** workspace packages are installed `--no-editable`. The first dev deploy failed at init with
`ModuleNotFoundError: No module named 'ar2p'` because `uv pip install --target` had installed `ar2p` as an editable
`.pth` pointing at the build machine. Synth now fails if the bundle has an editable `.pth` or lacks
`ar2p/__init__.py`.

**Update (Dec 1, 2026, deployed dev):** the MCP function (Python 3.12 arm64, 512 MB, the 10 P0 tools) cold-started
with Init Duration ~1545 ms and used 141 MB at most. `scripts/mcp_smoke.py` against the deployed URL passed (10 tools
listed). That's under the 3 s threshold, so memory stays at 512 MB (Q-MCP-COLDSTART answered).
