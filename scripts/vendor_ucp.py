"""Vendor the official UCP schemas we validate against (spike S08).

Crawls the $ref closure of ROOTS from the published, version-pinned ucp.dev site and writes each file
under spec/vendor/ucp/<VERSION>/schemas/, plus SOURCES.json mapping each file to its source URL and sha256.
Run by hand (needs network): uv run python scripts/vendor_ucp.py
"""

import hashlib
import json
import urllib.request
from pathlib import Path
from typing import Any

VERSION = "2026-08-25"
BASE = f"https://ucp.dev/{VERSION}/schemas/"
ROOTS = [
    "payment_handler.json",
    "profile.json",
    "shopping/checkout.json",
    "common/types/payment_instrument.json",
    "common/types/payment_credential.json",
    "common/types/actions.json",
    "common/types/message_error.json",
    "common/types/binding.json",
]
OUT = Path(__file__).resolve().parent.parent / "spec" / "vendor" / "ucp" / VERSION


def refs(node: Any) -> list[str]:
    if isinstance(node, dict):
        found = [node["$ref"]] if isinstance(node.get("$ref"), str) else []
        return found + [r for v in node.values() for r in refs(v)]
    if isinstance(node, list):
        return [r for v in node for r in refs(v)]
    return []


def main() -> None:
    todo, seen, sources = list(ROOTS), set(), {}
    while todo:
        rel = todo.pop()
        if rel in seen:
            continue
        seen.add(rel)
        url = BASE + rel
        with urllib.request.urlopen(url, timeout=30) as resp:  # noqa: S310 (fixed https host)
            body = resp.read()
        doc = json.loads(body)
        assert doc.get("$id") == url, f"{url}: unexpected $id {doc.get('$id')}"
        dest = OUT / "schemas" / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(body)
        sources[f"schemas/{rel}"] = {"url": url, "sha256": hashlib.sha256(body).hexdigest()}
        for ref in refs(doc):
            target = ref.split("#")[0]
            if target.startswith(BASE):
                todo.append(target.removeprefix(BASE))
            elif target:
                # shortcut: only absolute versioned refs are followed; published files use them everywhere.
                raise SystemExit(f"{url}: unhandled $ref {ref}")
    (OUT / "SOURCES.json").write_text(json.dumps(dict(sorted(sources.items())), indent=2) + "\n")
    print(f"vendored {len(sources)} files into {OUT}")


if __name__ == "__main__":
    main()
