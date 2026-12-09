"""Fail if a relative link in a tracked Markdown file points at a path that doesn't exist (stdlib only).

    python scripts/check_links.py    # from the repo root; exits 1 and lists each broken link

Checks `[text](path)` targets that aren't URLs or pure anchors; the `#anchor` part is ignored.
"""

import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
LINK = re.compile(r"(?<!\!)\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)|!\[[^\]]*\]\(([^)\s]+)\)")
SKIP = (".claude/worktrees/", "cdk.out/")
FENCE = re.compile(r"^\s*(```|~~~)")


def broken(md: Path) -> list[str]:
    out, in_code = [], False
    for n, line in enumerate(md.read_text(encoding="utf-8").splitlines(), 1):
        if FENCE.match(line):
            in_code = not in_code
        if in_code:
            continue
        for m in LINK.finditer(re.sub(r"`[^`]*`", "", line)):
            target = m.group(1) or m.group(2)
            if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I) or target.startswith("#"):
                continue
            path = unquote(target.split("#", 1)[0])
            if path and not (md.parent / path).exists():
                out.append(f"{md.relative_to(ROOT)}:{n}: {target}")
    return out


def main() -> int:
    files = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard", "*.md"],  # noqa: S607 - git on PATH
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    errors = [e for f in files if not f.startswith(SKIP) for e in broken(ROOT / f)]
    print("\n".join(errors) or "links OK")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
