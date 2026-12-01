#!/bin/bash
# Lambda handler under AWS Lambda Web Adapter: start the ASGI app; the adapter proxies invocations to it.
set -euo pipefail
exec python3 -m uvicorn ar2p_mandate_web.app:app --host 127.0.0.1 --port "${AWS_LWA_PORT:-8080}" --no-access-log
