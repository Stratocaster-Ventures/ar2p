# S17: ship usage skills with the MCP server

Date: Dec 11, 2026 · Time box: 2 h · Result: **pass**: MCP has a standard for this (an official extension, not a
core primitive), and `mcp` 2.3.0 can serve it with its generic extension API

## Question

Can an agent that connects to the AR2P MCP server get step-by-step know-how (how to buy within the rules, how to ask
for a new store, how to explain merchant onboarding) from the server itself, with nothing else to install? Is there
a first-class "skills" mechanism in MCP today, and which hosts consume it?

## What we did

1. Read the primary sources (Dec 11, 2026):
   - [SEP-2640: Skills Extension](https://modelcontextprotocol.io/seps/2640-skills-extension): status **Final**,
     Extensions Track, created 2026-04-23.
   - [Skills extension overview](https://modelcontextprotocol.io/extensions/skills/overview) and the spec repo
     [modelcontextprotocol/ext-skills](https://github.com/modelcontextprotocol/ext-skills)
     (`specification/beta/skills.mdx`, written against base protocol **2026-07-28**).
   - [Extension support matrix](https://modelcontextprotocol.io/extensions/client-matrix).
   - One MCP host vendor's docs, "Use skills from MCP servers" (a desktop coding agent; link kept out of the
     public repo by our naming rule, in the maintainer's notes).
2. Read the installed SDK (`mcp` 2.3.0 from `uv.lock`): `mcp/server/extension.py` (`Extension`, `ResourceBinding`,
   `MethodBinding`, SEP-2133 extension negotiation). The SDK has no skills helper (no "skill" anywhere in the
   package), but an extension can add resources and new request methods, and the server advertises its settings
   under `capabilities.extensions`.
3. Built a probe with the in-process `Client`: the session negotiates `2026-07-28`, the capability shows up,
   `skills/list` and `skills/get` answer, an unknown URI gives `-32602`.

## Result

### What is standard (normative)

- **Not a core primitive.** Core MCP still has tools, resources and prompts. Skills are an **official extension**,
  `io.modelcontextprotocol/skills`, maintained by the Skills Over MCP Working Group.
- **Format:** a skill is an [Agent Skills](https://agentskills.io/specification) directory with a `SKILL.md`
  (YAML frontmatter with at least `name` and `description`). The extension does not change the format.
- **Mapping:** each file is a resource. Servers SHOULD use `skill://<skill-path>/<file-path>`; the last
  `<skill-path>` segment MUST equal `name`. `SKILL.md` SHOULD be `text/markdown`, with resource `name`/`description`
  from the frontmatter.
- **Capability:** the server declares `resources` and `capabilities.extensions["io.modelcontextprotocol/skills"]`
  (`{}`, or `{"directoryRead": true}` for the optional `resources/directory/read`).
- **Methods:** declaring the extension commits the server to `skills/list` (entries `{uri, frontmatter,
  resources: [{uri, digest: "sha256:…", size}] | "dynamic"}`, paginated, with `ttlMs`/`cacheScope` on 2026-07-28)
  and `skills/get` `{uri}` → `{skill}`; an unknown skill is `-32602`. Files are read with plain `resources/read`.
- **Integrity:** hosts MUST verify size, digest and frontmatter against the entry and bind user approval to the
  manifest. So the manifest must be computed from the exact bytes served.
- **Fallback in the spec:** a server MAY name skill URIs in its `instructions`; any host can then read them with
  `resources/read` (reading doesn't "activate" a skill, but the text reaches the model).

### Host support (host-specific)

- **A desktop coding agent (one MCP host):** MCP skills are **public beta**, v2.1.331+, shown as `<server>:<skill>` commands and in
  `/skills`; it works for web-assistant connectors, servers you add, and plugin servers. It needs protocol 2026-07-28
  or later. Not supported in cloud sessions, its headless mode, GitHub Actions, its agent SDK, or for connectors in the
  Desktop app; off by default on Team/Enterprise until an admin turns it on; "During the beta, the vendor keeps
  skills off for some connectors". MCP skills can't use `allowed-tools` or `!` commands. Server instructions are cut
  at 4,096 characters.
- **Extension matrix:** lists Skills support only as "Partial" for a few clients and developer tools (MCP Inspector,
  among others). The host columns we target are blank there; we treat that as "not confirmed".
- **Web assistant chat:** we found no primary statement that the web chat loads MCP skills from a custom connector.
  Open: Q-MCP-SKILLS-HOSTS.

### Speculative / not verified

- Whether our deployed server's skills show up in a real host (needs a session in a host with the extension, against the dev URL).
- Third-party blog posts (not used as sources) report hosts not showing skills in some setups; unconfirmed.

## Decision

Implement the standard extension, no prompts, no new tools:

- `ar2p_mcp/skills.py`: a `Skills(Extension)` with identifier `io.modelcontextprotocol/skills`, three
  `skill://<name>/SKILL.md` `TextResource`s, and `MethodBinding`s for `skills/list` and `skills/get` (`ttlMs`
  300000, `cacheScope` `public`). No `directoryRead` (one file per skill).
- Three bilingual skills, every rule taken from the tool descriptions, the server instructions and
  `mcp-server.md`/`mandate.md`/the merchant onboarding doc: `comprar-con-codi`, `pedir-acceso-a-tienda`,
  `aceptar-pagos-de-agentes`.
- One instructions line naming the three URIs, the spec's own fallback for hosts without the extension.
- Rejected: MCP prompts as the carrier (user-invoked templates, not model-loaded guidance, and a second copy to keep
  in sync); bigger server instructions (the 4,096-char cut, and every session pays for them).
- Skills are guidance only. The server keeps enforcing every rule; a host that ignores skills loses nothing.
