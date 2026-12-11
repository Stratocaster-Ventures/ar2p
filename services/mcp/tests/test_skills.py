"""Skills over MCP (`io.modelcontextprotocol/skills`, SEP-2640): listed, retrievable, verifiable (§3a)."""

import re
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal

import pytest
import yaml
from mcp import Client, MCPError
from mcp import types as t
from pydantic import TypeAdapter

from ar2p_mcp.skills import EXTENSION_ID, NAMES, SkillsGetParams, uri
from tests.mcp_world import World

DICT = TypeAdapter(dict[str, Any])
DOC = (Path(__file__).parents[3] / "docs/features/mcp-server.md").read_text(encoding="utf-8")


class ListSkills(t.Request[t.PaginatedRequestParams, Literal["skills/list"]]):
    method: Literal["skills/list"] = "skills/list"
    params: t.PaginatedRequestParams = t.PaginatedRequestParams()


class GetSkill(t.Request[SkillsGetParams, Literal["skills/get"]]):
    method: Literal["skills/get"] = "skills/get"


async def test_server_declares_the_extension_and_resources(world: World) -> None:
    async with Client(world.server) as c:
        caps = c.server_capabilities
    assert caps.extensions is not None and caps.extensions[EXTENSION_ID] == {}  # no directoryRead
    assert caps.resources is not None


async def test_listed_skills_match_the_bytes_served_by_resources_read(world: World) -> None:
    async with Client(world.server) as c:
        listing = await c.session.send_request(ListSkills(), DICT)
        bodies = {u: (await c.read_resource(u)).contents for u in map(uri, NAMES)}
    assert listing["ttlMs"] > 0 and listing["cacheScope"] == "public"
    assert [s["uri"] for s in listing["skills"]] == [uri(n) for n in NAMES]
    for skill in listing["skills"]:
        (content,) = bodies[skill["uri"]]
        assert content.mime_type == "text/markdown"
        raw = content.text.encode()  # type: ignore[union-attr]
        # What a host verifies: full manifest, sha256 + size of the exact bytes, frontmatter field by field.
        assert skill["resources"] == [
            {"uri": skill["uri"], "digest": f"sha256:{sha256(raw).hexdigest()}", "size": len(raw)}
        ]
        assert skill["frontmatter"] == yaml.safe_load(raw.decode().split("---\n")[1])
        name = skill["frontmatter"]["name"]
        assert skill["uri"] == f"skill://{name}/SKILL.md"
        assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name) and len(name) <= 64  # Agent Skills naming
        assert 0 < len(skill["frontmatter"]["description"]) <= 1024


async def test_get_returns_the_listed_entry_and_unknown_is_invalid_params(world: World) -> None:
    async with Client(world.server) as c:
        listing = await c.session.send_request(ListSkills(), DICT)
        got = await c.session.send_request(GetSkill(params=SkillsGetParams(uri=uri(NAMES[0]))), DICT)
        with pytest.raises(MCPError) as e:
            await c.session.send_request(GetSkill(params=SkillsGetParams(uri="skill://nope/SKILL.md")), DICT)
    assert got["skill"] == listing["skills"][0]
    assert e.value.error.code == t.INVALID_PARAMS


async def test_instructions_point_hosts_without_the_extension_at_every_skill(world: World) -> None:
    instructions = world.server.instructions
    assert all(uri(n) in instructions for n in NAMES)
    assert len(instructions) <= 4096  # hosts cut longer instructions


async def test_skills_only_name_real_tools_and_documented_reason_codes(world: World) -> None:
    async with Client(world.server) as c:
        tools = {tool.name for tool in (await c.list_tools()).tools}
        texts = [(await c.read_resource(uri(n))).contents[0].text for n in NAMES]  # type: ignore[union-attr]
    verbs = ("list_", "search_", "create_", "update_", "pay_", "get_", "resend_", "request_")
    for text in texts:
        for word in re.findall(r"`([a-z_]+)`", text):
            assert not word.startswith(verbs) or word in tools, word
        for code in re.findall(r"`([A-Z]+(?:_[A-Z]+)+)`", text):
            assert f"`{code}`" in DOC, code
