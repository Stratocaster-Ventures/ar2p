"""Agent Skills served over MCP: the `io.modelcontextprotocol/skills` extension (SEP-2640, Final).

Each skill is one `skills/<name>/SKILL.md` exposed as the resource `skill://<name>/SKILL.md`, plus the two
methods the extension requires, `skills/list` and `skills/get`, whose entries carry the frontmatter and a
sha256 manifest of the exact bytes served. Hosts without the extension can still read the URIs named in
the server instructions.
Spike: docs/spikes/S17-mcp-skills.md.
"""

from hashlib import sha256
from importlib.resources import files
from typing import Any

from mcp.server.context import ServerRequestContext
from mcp.server.extension import Extension, MethodBinding, ResourceBinding
from mcp.server.mcpserver.resources import TextResource
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS, PaginatedRequestParams, RequestParams

EXTENSION_ID = "io.modelcontextprotocol/skills"
NAMES = ("comprar-con-codi", "pedir-acceso-a-tienda", "aceptar-pagos-de-agentes")
CACHE = {"ttlMs": 300_000, "cacheScope": "public"}  # same for every caller; changes only with a deploy


def uri(name: str) -> str:
    return f"skill://{name}/SKILL.md"


def frontmatter(text: str) -> dict[str, str]:
    """The `key: value` lines between the leading `---` fences.

    shortcut: only single-line plain scalars, which is all our SKILL.md files use (a test checks them against
    a YAML parser); add a YAML dependency if a skill ever needs lists or nested metadata.
    """
    head = text.split("---\n", 2)[1]
    return dict(line.split(": ", 1) for line in head.splitlines())


class SkillsGetParams(RequestParams):
    uri: str


class Skills(Extension):
    identifier = EXTENSION_ID

    def __init__(self) -> None:
        root = files("ar2p_mcp").joinpath("skills")
        self.texts = {n: root.joinpath(n, "SKILL.md").read_text(encoding="utf-8") for n in NAMES}
        self.entries = {uri(n): self._entry(n, t) for n, t in self.texts.items()}

    @staticmethod
    def _entry(name: str, text: str) -> dict[str, Any]:
        meta = frontmatter(text)
        assert meta["name"] == name, name  # SEP-2640: the last path segment is the skill name
        raw = text.encode()
        files_ = [{"uri": uri(name), "digest": f"sha256:{sha256(raw).hexdigest()}", "size": len(raw)}]
        return {"uri": uri(name), "frontmatter": meta, "resources": files_}

    def resources(self) -> list[ResourceBinding]:
        return [
            ResourceBinding(
                TextResource(
                    uri=e["uri"],
                    name=e["frontmatter"]["name"],
                    description=e["frontmatter"]["description"],
                    mime_type="text/markdown",
                    text=self.texts[e["frontmatter"]["name"]],
                )
            )
            for e in self.entries.values()
        ]

    def methods(self) -> list[MethodBinding]:
        async def list_(_: ServerRequestContext[Any, Any], __: PaginatedRequestParams) -> dict[str, Any]:
            return {"skills": list(self.entries.values()), **CACHE}

        async def get(_: ServerRequestContext[Any, Any], p: SkillsGetParams) -> dict[str, Any]:
            if p.uri not in self.entries:
                raise MCPError(code=INVALID_PARAMS, message="Unknown skill", data=p.uri)
            return {"skill": self.entries[p.uri], **CACHE}

        return [
            MethodBinding("skills/list", PaginatedRequestParams, list_),
            MethodBinding("skills/get", SkillsGetParams, get),
        ]
