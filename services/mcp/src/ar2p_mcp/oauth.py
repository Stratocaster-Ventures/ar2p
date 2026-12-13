"""OAuth 2.1 sign-in for the MCP connector: `/mcp/auth` is `/mcp` behind a bearer token (ADR 011, spike S20).

`/mcp` stays authless (mandate_code in the tool arguments) and never reads a token. On `/mcp/auth` the token's
`subject` is the mandate id, so tools need no code. The authorization server is the SDK's own
(`create_auth_routes`: /authorize, /token, /register, /revoke) over `MandateOAuth`; the only page we write is
`/oauth/login` (oauth_web.py), where the person types the mandate code on our site, never in the chat.

State lives in `OAuthGrants` (`Deps.grants`), keyed by kind and SHA-256 of the secret: a leaked row can't be
replayed. Codes are single use (conditional delete), refresh tokens rotate, and a reused refresh token revokes
its whole family. A revoked mandate turns every token of it into a 401 (`load_access_token`).
"""

import contextvars
import hashlib
import ipaddress
import json
import secrets
import socket
import time
from collections.abc import Callable, Mapping
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

import anyio
import httpx
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    IdentityAssertionParams,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from ar2p_mcp.deps import logger
from ar2p_mcp.service import Service

SCOPE = "mandate"
AUTH_PATH = "/mcp/auth"
CODE_TTL, ACCESS_TTL, REFRESH_TTL, TX_TTL = 300, 3600, 30 * 86400, 600
LOGIN_PER_IP = 10  # POSTs to /oauth/login per IP per 15 min, on top of the per-prefix code lockout
REGISTER_PER_IP = 10  # DCR registrations per IP per hour
CIMD_MAX_BYTES, CIMD_TIMEOUT, CIMD_CACHE = 5120, 3.0, 300
CIMD_DEADLINE = 3.0  # whole fetch, DNS included; the SDK's /authorize, /token and /revoke wait on it
CIMD_PER_IP = 20  # metadata fetches (cache misses) per caller IP per 15 min
CIMD_FAIL_TTL = 60  # a refused document URL is not fetched again for this long (any instance)
CIMD_THREADS = anyio.CapacityLimiter(4)  # hung fetches can't take the threads sync tools run on
CLIENT_TTL, CLIENT_TOUCH = (
    90 * 86400,
    86400,
)  # a DCR client unused for 90 days expires; refreshed daily on use
# IPv6 ranges that carry an IPv4 address (NAT64, IPv4-compatible, IPv4-mapped): `is_global` judges the IPv6
# prefix, not the embedded address, so a private IPv4 behind them would pass. Refused outright.
EMBEDS_V4 = tuple(
    ipaddress.ip_network(n) for n in ("64:ff9b::/96", "64:ff9b:1::/48", "::/96", "::ffff:0:0/96")
)
LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})


def _h(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def redirect_ok(uri: str) -> bool:
    """https anywhere, or http only on loopback (native apps, OAuth 2.1 §8.4.2); no fragment or userinfo."""
    p = urlsplit(uri)
    if p.fragment or p.username or p.password or not p.hostname:
        return False
    return p.scheme == "https" or (p.scheme == "http" and p.hostname in LOOPBACK)


# The caller's IP for this request (set by oauth_web.AuthEndpoint), for limits deep inside the SDK's handlers.
caller_ip = contextvars.ContextVar("caller_ip", default="unknown")


def client_ip(headers: Mapping[str, str], fallback: str) -> str:
    """API Gateway's `requestContext.http.sourceIp`, which Lambda Web Adapter passes as the JSON header
    `x-amzn-request-context`. X-Forwarded-For is never read: the caller can write it. Off Lambda (local,
    tests) the socket peer is the fallback."""
    try:
        ctx = json.loads(headers.get("x-amzn-request-context") or "{}")
        ip = (ctx.get("http") or {}).get("sourceIp") or (ctx.get("identity") or {}).get("sourceIp")
        return str(ipaddress.ip_address(ip)) if ip else fallback
    except (ValueError, TypeError, AttributeError):
        return fallback


# --- Client ID Metadata Documents (CIMD) ---


def _public_ip(host: str) -> str:
    """Resolve `host` and return one address, refusing if ANY answer is not globally routable (SSRF)."""
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError as e:
        raise ValueError("client_id host does not resolve") from e
    ips = [ipaddress.ip_address(str(i[4][0]).split("%")[0]) for i in infos]
    # Every answer is checked, not only the one we connect to: a mixed answer is refused whole.
    if not ips or not all(ip.is_global and not any(ip in n for n in EMBEDS_V4) for ip in ips):
        raise ValueError("client_id host resolves to a private, loopback or link-local address")
    return str(ips[0])


def fetch_cimd(url: str) -> dict[str, Any]:
    """GET a client metadata document: https on 443, no redirects, 3 s, 5 KB of raw bytes, public IPs only.

    The connection goes to the IP we checked (Host header + SNI keep TLS verification on the name), so a DNS
    answer that changes between the check and the connect (rebinding) can't reach an internal address."""
    p = urlsplit(url)
    if p.scheme != "https" or not p.hostname or p.port not in (None, 443) or p.username or p.fragment:
        raise ValueError("client_id must be an https URL on port 443")
    if p.path in ("", "/"):
        raise ValueError("client_id URL must have a path")
    try:
        ipaddress.ip_address(p.hostname)
    except ValueError:
        pass
    else:
        raise ValueError("IP-literal client_id refused")
    ip = _public_ip(p.hostname)
    target = f"https://{f'[{ip}]' if ':' in ip else ip}{p.path}" + (f"?{p.query}" if p.query else "")
    body = b""
    with (
        httpx.Client(timeout=CIMD_TIMEOUT, follow_redirects=False) as c,
        c.stream(
            "GET",
            target,
            headers={"Host": p.hostname, "Accept": "application/json", "Accept-Encoding": "identity"},
            extensions={"sni_hostname": p.hostname},
        ) as r,
    ):
        r.raise_for_status()
        if r.headers.get("content-encoding", "identity").lower() != "identity":
            raise ValueError("compressed client metadata refused")  # a zip bomb would expand past the cap
        for chunk in r.iter_raw():  # raw bytes: the cap counts what came over the wire
            body += chunk
            if len(body) > CIMD_MAX_BYTES:
                raise ValueError("client metadata too large")
    doc = httpx.Response(200, content=body).json()
    if not isinstance(doc, dict):
        raise ValueError("client metadata is not an object")
    return doc


class MandateOAuth:
    """`OAuthAuthorizationServerProvider` for the SDK's AS routes; the OAuth subject is the mandate id.

    Keys in `OAuthGrants`: `client#<id>`, `tx#<h>`, `code#<h>`, `at#<h>`, `rt#<h>`, `fam#<id>`
    (h = SHA-256 of the secret)."""

    def __init__(
        self,
        svc: Service,
        issuer: str,
        cimd: Callable[[str], dict[str, Any]] = fetch_cimd,
        now: Callable[[], float] = time.time,
    ) -> None:
        self.svc, self.g = svc, svc.d.grants
        self.issuer = issuer.rstrip("/")
        self.resource = self.issuer + AUTH_PATH
        self.cimd, self.now = cimd, now
        self._cimd_cache: dict[str, tuple[float, OAuthClientInformationFull]] = {}

    # --- clients: CIMD (preferred since 2026-07-28) and DCR (deprecated, what most hosts do) ---

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        if client_id.startswith("https://"):
            return await self._cimd_client(client_id)
        key, now = f"client#{client_id}", self.now()
        doc = self.g.get(key, now)
        if doc is None:
            return None
        if now - doc.get("touched", 0) > CLIENT_TOUCH:  # sliding 90-day expiry, one write a day at most
            doc["touched"] = int(now)
            self.g.put(key, doc, int(now) + CLIENT_TTL)
        doc.pop("touched", None)
        # Every client is public (PKCE-bound): we never keep a client secret, so the SDK never asks for one.
        return OAuthClientInformationFull.model_validate(doc | {"token_endpoint_auth_method": "none"})

    async def _cimd_client(self, url: str) -> OAuthClientInformationFull | None:
        hit = self._cimd_cache.get(url)
        if hit and hit[0] > self.now():
            return hit[1]
        fail_key = f"cimdfail#{_h(url)}"
        if self.g.get(fail_key, self.now()) is not None:  # refused moments ago, maybe on another instance
            return None
        d = self.svc.d
        now, ip = d.clock(), caller_ip.get()
        if not d.limiter.hit(
            f"oauthcimd#{ip}#{int(now.timestamp()) // 900}", CIMD_PER_IP, timedelta(minutes=15), now
        ):
            logger.warning(
                "cimd rate limited", extra={"event": "oauth.cimd_refused", "reason": "RATE_LIMITED"}
            )
            return None
        try:
            # The deadline covers DNS too (getaddrinfo has no timeout). An abandoned thread finishes on its
            # own, and CIMD_THREADS bounds how many can hang at once.
            with anyio.fail_after(CIMD_DEADLINE):
                doc = await anyio.to_thread.run_sync(
                    self.cimd, url, abandon_on_cancel=True, limiter=CIMD_THREADS
                )
            uris = doc.get("redirect_uris") or []
            if doc.get("client_id") != url or not uris:  # MUST equal the URL exactly
                raise ValueError("client_id mismatch or no redirect_uris")
            if not all(isinstance(u, str) and redirect_ok(u) for u in uris):
                raise ValueError("redirect_uris must be https or loopback http")
            client = OAuthClientInformationFull.model_validate(
                {**doc, "token_endpoint_auth_method": "none", "client_secret": None, "scope": SCOPE}
            )
        except Exception as e:  # any bad document is "unknown client", never a 500
            self.g.put(fail_key, {"refused": True}, int(self.now()) + CIMD_FAIL_TTL)
            logger.warning(
                "client metadata refused",
                # the exception type only: messages from httpx or pydantic can quote the URL or the document
                extra={
                    "event": "oauth.cimd_refused",
                    "client": urlsplit(url).hostname,
                    "error": type(e).__name__,
                },
            )
            return None
        self._cimd_cache[url] = (self.now() + CIMD_CACHE, client)  # per instance; only a fetch cache
        return client

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        uris = [str(u) for u in client_info.redirect_uris or []]
        if not uris or not all(redirect_ok(u) for u in uris):
            raise RegistrationError("invalid_redirect_uri", "redirect_uris must be https or loopback http")
        assert client_info.client_id
        doc = client_info.model_dump(mode="json", exclude_none=True)
        doc.pop("client_secret", None)
        doc["touched"] = int(self.now())
        self.g.put(f"client#{client_info.client_id}", doc, int(self.now()) + CLIENT_TTL)
        logger.info(
            "client registered",
            extra={
                "event": "oauth.client_registered",
                "client": client_info.client_id,
                "redirect_host": sorted({urlsplit(u).hostname or "" for u in uris}),
            },
        )

    # --- authorize: park the request, send the browser to our login page ---

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        # RFC 8707: tokens are only for /mcp/auth. A missing `resource` is bound to it anyway (older hosts).
        if params.resource and params.resource.rstrip("/") != self.resource:
            raise AuthorizeError("invalid_target", "resource must be this MCP server")
        tx = secrets.token_urlsafe(24)
        doc = {"client": client.model_dump(mode="json"), "params": params.model_dump(mode="json")}
        self.g.put(f"tx#{_h(tx)}", doc, int(self.now()) + TX_TTL)
        return f"{self.issuer}/oauth/login?tx={tx}"

    def pending(self, tx: str) -> tuple[OAuthClientInformationFull, AuthorizationParams] | None:
        doc = self.g.get(f"tx#{_h(tx)}", self.now()) if tx else None
        if doc is None:
            return None
        return (
            OAuthClientInformationFull.model_validate(doc["client"]),
            AuthorizationParams.model_validate(doc["params"]),
        )

    def approve(self, tx: str, mandate_id: str) -> str | None:
        """Mint a single-use code bound to the mandate; the client redirect (code, state, iss), or None if the
        request was already used or expired (a double-submitted form gets one code)."""
        doc = self.g.take(f"tx#{_h(tx)}", self.now())
        if doc is None:
            return None
        client = OAuthClientInformationFull.model_validate(doc["client"])
        params = AuthorizationParams.model_validate(doc["params"])
        code = secrets.token_urlsafe(32)  # 256 bits; the SDK asks >= 160
        ac = AuthorizationCode(
            code=_h(code),
            scopes=[SCOPE],
            expires_at=self.now() + CODE_TTL,
            client_id=str(client.client_id),
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=self.resource,
            subject=mandate_id,
        )
        doc = {"code": ac.model_dump(mode="json"), "family": secrets.token_urlsafe(16)}
        self.g.put(f"code#{_h(code)}", doc, int(ac.expires_at))
        return construct_redirect_uri(
            str(params.redirect_uri), code=code, state=params.state, iss=self.issuer
        )

    def deny(self, tx: str) -> str | None:
        """The person clicked "Cancelar": end the request and send the host `access_denied` (state, iss)."""
        doc = self.g.take(f"tx#{_h(tx)}", self.now())
        if doc is None:
            return None
        params = AuthorizationParams.model_validate(doc["params"])
        return construct_redirect_uri(
            str(params.redirect_uri), error="access_denied", state=params.state, iss=self.issuer
        )

    # --- token endpoint ---

    def _family_ok(self, family: str) -> bool:
        return self.g.get(f"fam#{family}", self.now()) is None

    def _revoke_family(self, family: str, why: str) -> None:
        self.g.put(f"fam#{family}", {"revoked": why}, int(self.now()) + REFRESH_TTL)
        logger.warning("token family revoked", extra={"event": "oauth.family_revoked", "reason": why})

    def _mandate_ok(self, mandate_id: str | None) -> bool:
        # A revoked (or deleted) mandate kills its tokens at once; paused and expired ones still read rules,
        # and every money tool refuses them through Service.usable.
        rec = self.svc.d.mandates.get(mandate_id) if mandate_id else None
        return rec is not None and rec.status != "REVOKED"

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        doc = self.g.get(f"code#{_h(authorization_code)}", self.now())
        if doc is None:
            return None
        ac = AuthorizationCode.model_validate(doc["code"])
        return ac if ac.client_id == client.client_id else None

    def _issue(self, client_id: str, subject: str, family: str) -> OAuthToken:
        at, rt = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        now = int(self.now())
        access = AccessToken(
            token=_h(at),
            client_id=client_id,
            scopes=[SCOPE],
            expires_at=now + ACCESS_TTL,
            resource=self.resource,
            subject=subject,
            claims={"iss": self.issuer},
        )
        refresh = RefreshToken(
            token=_h(rt),
            client_id=client_id,
            scopes=[SCOPE],
            expires_at=now + REFRESH_TTL,
            resource=self.resource,
            subject=subject,
        )
        self.g.put(
            f"at#{_h(at)}", {"tok": access.model_dump(mode="json"), "family": family}, now + ACCESS_TTL
        )
        self.g.put(
            f"rt#{_h(rt)}", {"tok": refresh.model_dump(mode="json"), "family": family}, now + REFRESH_TTL
        )
        logger.info("tokens issued", extra={"event": "oauth.tokens_issued", "client": client_id})
        return OAuthToken(
            access_token=at,
            token_type="Bearer",  # noqa: S106 (a token type, not a password)
            expires_in=ACCESS_TTL,
            scope=SCOPE,
            refresh_token=rt,
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        doc = self.g.take(f"code#{authorization_code.code}", self.now())  # .code is already the hash
        if doc is None:  # a concurrent exchange won: one code, one set of tokens
            raise TokenError("invalid_grant", "authorization code already used")
        if not self._mandate_ok(authorization_code.subject):
            raise TokenError("invalid_grant", "the mandate is no longer active")
        assert authorization_code.subject
        return self._issue(authorization_code.client_id, authorization_code.subject, doc["family"])

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        doc = self.g.get(f"rt#{_h(refresh_token)}", self.now())
        if doc is None:
            return None
        rt = RefreshToken.model_validate(doc["tok"])
        if rt.client_id != client.client_id:
            return None
        if doc.get("used"):  # OAuth 2.1 §4.3.1: a replayed refresh token means it leaked
            self._revoke_family(doc["family"], "refresh_reuse")
            return None
        return rt if self._family_ok(doc["family"]) and self._mandate_ok(rt.subject) else None

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        key = f"rt#{refresh_token.token}"
        doc = self.g.get(key, self.now())
        if doc is None:
            raise TokenError("invalid_grant", "refresh token expired")
        if not self.g.mark_used(key, self.now()):  # two concurrent refreshes: both lose
            self._revoke_family(doc["family"], "refresh_reuse")
            raise TokenError("invalid_grant", "refresh token already used")
        assert refresh_token.subject
        return self._issue(refresh_token.client_id, refresh_token.subject, doc["family"])

    async def load_access_token(self, token: str) -> AccessToken | None:
        doc = self.g.get(f"at#{_h(token)}", self.now())
        if doc is None:
            return None
        at = AccessToken.model_validate(doc["tok"])
        return at if self._family_ok(doc["family"]) and self._mandate_ok(at.subject) else None

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        # RFC 7009 §2.1: revoking either token of a grant revokes the grant.
        for kind in ("at", "rt"):
            if doc := self.g.get(f"{kind}#{token.token}", self.now()):
                self._revoke_family(doc["family"], "revoked_by_client")
                return

    async def exchange_identity_assertion(
        self, client: OAuthClientInformationFull, params: IdentityAssertionParams
    ) -> OAuthToken:
        raise TokenError(
            "unsupported_grant_type", "not supported"
        )  # SEP-990 enterprise flow: not for shoppers
