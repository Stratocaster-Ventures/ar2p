"""US-04: create a mandate, verify the phone with a $0.01 push, show the code once. Plus the page guards."""

import json
import logging
import re
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012
from web_world import PHONE, World, world

from ar2p.jws import verify_compact
from ar2p.mandate import verify_code
from ar2p_mandate_web.repo import AStatus, Status
from ar2p_mcp.stores import LocalPhoneCipher

SPEC = Path(__file__).resolve().parents[3] / "spec"


def _schema_errors(doc: dict[str, Any]) -> list[str]:
    files = [SPEC / "mandate" / "schema.json", *(SPEC / "vendor").rglob("*.json")]
    docs = [json.loads(p.read_text()) for p in files]
    reg: Registry = Registry().with_resources(  # type: ignore[type-arg]
        (d["$id"], Resource.from_contents(d, DRAFT202012)) for d in docs if isinstance(d, dict) and "$id" in d
    )
    v = Draft202012Validator({"$ref": "https://ar2p.dev/mandate/schema.json"}, registry=reg)
    return [e.message for e in v.iter_errors(doc)]


def test_create_sends_one_verification_push_and_activates_when_paid(world: World) -> None:
    r = world.create(" +52 00 0000 0001 ")  # pasted with country code and spaces: normalized
    assert r.status_code == 303
    mid, aid = r.headers["location"].split("/")[2], r.headers["location"].split("/")[4]
    [push] = world.pushes()
    [sent] = world.sent
    assert (
        sent["phoneNumber"] == PHONE
        and str(sent["amount"]) == "0.01"
        and sent["concept"] == "Verificacion AR2P"
    )
    assert sent["metadata"]["chargeId"] == aid and sent["numRef"]
    m = world.flows.mandates.get(mid)
    assert m.status is Status.PENDING_VERIFICATION and m.jws is None
    assert world.flows.mandates.by_prefix(m.code_prefix or "XXXX") == []  # MCP can't see it

    wait = world.client.get(r.headers["location"])
    assert "Revisa tu celular" in wait.text and "00******01" in wait.text and PHONE not in wait.text
    assert world.client.get(f"/m/{mid}/a/{aid}/status").json() == {"status": "SENT", "done": False}

    world.pay(push["id"], webhook=False)  # no webhook: the poll finds it
    assert world.client.get(f"/m/{mid}/a/{aid}/status").json()["status"] == "PAID"
    m = world.flows.mandates.get(mid)
    assert m.status is Status.ACTIVE and m.rules["status"] == "active" and m.rules["payer"]["verified_at"]
    claims = verify_compact(m.jws, [world.flows.signer.public_jwk()])
    assert claims == m.rules and _schema_errors(m.rules) == []
    assert LocalPhoneCipher().decrypt(mid, m.phone_enc) == PHONE

    page = world.client.get(f"/m/{mid}/a/{aid}")
    assert "Ver mi código" in page.text
    shown = world.client.post(f"/m/{mid}/code", data=world.form(f"/m/{mid}/a/{aid}"))
    code = re.search(r"MDT-[0-9A-Z]{4}-[0-9A-Z]{4}", shown.text).group(0)  # type: ignore[union-attr]
    assert f"Mi código de ar2p es {code}" in shown.text and shown.headers["cache-control"] == "no-store"
    [rec] = world.flows.mandates.by_prefix(code[4:8])  # the MCP server's lookup now finds it
    assert rec.status == "ACTIVE" and verify_code(code, rec.code_hash) and rec.mandate().id == mid

    again = world.client.post(f"/m/{mid}/code", data=world.form("/m/new"))
    assert again.status_code == 410 and code not in again.text


def test_double_submit_is_one_mandate_and_one_push(world: World) -> None:
    form = world.form("/m/new")
    base = {"phone": PHONE, "per_purchase": "500", "stores": ["codi_push_tienda_demo"], "consent": "yes"}
    base["expires_on"] = re.search(
        r'name="expires_on"[^>]*value="([^"]+)"', world.client.get("/m/new").text
    ).group(1)  # type: ignore[union-attr]
    first = world.client.post("/m/new", data={**form, **base}, follow_redirects=False)
    second = world.client.post("/m/new", data={**form, **base}, follow_redirects=False)
    assert first.status_code == second.status_code == 303
    assert first.headers["location"] == second.headers["location"]
    assert len(world.pushes()) == 1


def test_paid_webhook_twice_applies_once(world: World) -> None:
    r = world.create()
    mid = r.headers["location"].split("/")[2]
    txn = world.pushes()[0]["id"]
    first = world.pay(txn)
    assert first is not None and first.text == "processed"
    v = world.flows.mandates.get(mid).version
    redelivered = world.deliver(
        world.sim._event(world.sim.store.get(txn), "codi.pn.payment_received"), "msg_" + txn
    )
    assert redelivered.text == "duplicate"
    other_id = world.deliver(
        world.sim._event(world.sim.store.get(txn), "codi.pn.payment_received"), "msg_other"
    )
    assert other_id.status_code == 200  # a different webhook-id for the same payment is still one effect
    assert world.flows.mandates.get(mid).version == v


def test_webhook_with_bad_signature_or_wrong_amount_changes_nothing(world: World) -> None:
    r = world.create()
    mid = r.headers["location"].split("/")[2]
    txn = world.sim.store.get(world.pushes()[0]["id"])
    event = world.sim._event(txn, "codi.pn.payment_received")
    body = json.dumps(event).encode()
    bad = world.client.post(
        "/webhooks/pey/platform",
        content=body,
        headers={**world.sim.sign("msg_x", body), "webhook-signature": "v1,AAAA"},
    )
    assert bad.status_code == 400
    world.deliver({**event, "amount": 1.0}, "msg_amount")  # signed, but not our $0.01
    assert world.flows.mandates.get(mid).status is Status.PENDING_VERIFICATION


def test_webhook_arriving_before_the_transaction_id_is_stored_still_settles(world: World) -> None:
    """Pey's webhook can beat the create response (simulator knob 0007): chargeId alone identifies the push."""
    r = world.create()
    mid, aid = r.headers["location"].split("/")[2], r.headers["location"].split("/")[4]
    a = world.flows.approvals.get(aid)
    world.flows.approvals.save(a.model_copy(update={"status": AStatus.CLAIMED, "txn_id": None}))
    assert world.pay(world.pushes()[0]["id"]).text == "processed"  # type: ignore[union-attr]
    assert world.flows.mandates.get(mid).status is Status.ACTIVE
    assert world.flows.approvals.get(aid).status is AStatus.PAID


def test_consent_is_required_before_any_push(world: World) -> None:
    r = world.create(consent="")
    assert r.status_code == 422 and "Se te cobrará $0.01 para verificar tu número" in r.text
    assert world.pushes() == []


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("phone", "12345", "10 dígitos"),
        ("per_purchase", "", "límite por compra"),
        ("per_purchase", "10.005", "en pesos"),
        ("per_day", "100", "no puede ser menor"),
        ("expires_on", "2099-01-01", "90 días"),
        ("stores", [], "al menos una tienda"),
        ("stores", ["tienda_inventada"], "tiendas de la lista"),
    ],
)
def test_bad_input_is_shown_back_and_sends_nothing(
    world: World, field: str, value: Any, message: str
) -> None:
    r = world.create(**{field: value})
    assert r.status_code == 422 and message in r.text and 'aria-invalid="true"' in r.text
    assert world.pushes() == []


def test_the_guard_refuses_any_phone_but_the_test_phone(world: World) -> None:
    """Outside prod the Pey client only pushes to CODI_TEST_PHONE; the page says so and nothing is sent."""
    r = world.create("0000000009")
    # Dec 12 live run: the guard's refusal blamed the number; it must say why and that nothing was charged.
    assert r.status_code == 502 and "número de prueba autorizado" in r.text and "No se cobró nada" in r.text
    assert "Revísalo" not in r.text
    assert world.pushes() == []


def test_csrf_is_checked_on_every_post(world: World) -> None:
    form = world.form("/m/new")
    no_token = world.client.post("/m/new", data={"phone": PHONE})
    assert no_token.status_code == 403
    bad_origin = world.client.post("/m/new", data=form, headers={"origin": "https://evil.example"})
    assert bad_origin.status_code == 403
    world.client.cookies.clear()
    stale = world.client.post("/m/new", data=form)
    assert stale.status_code == 403
    assert world.pushes() == []


def test_creates_are_rate_limited_per_ip(world: World) -> None:
    codes = [world.create(per_purchase=str(100 + i)).status_code for i in range(6)]
    assert codes[:5] == [303] * 5 and codes[5] == 429


def test_only_the_creating_browser_can_reveal_the_code(world: World) -> None:
    r = world.create()
    mid = r.headers["location"].split("/")[2]
    world.pay(world.pushes()[0]["id"])
    world.client.cookies.delete("__Host-ar2p_owner")
    world.client.get("/m/new")  # a new browser: new owner cookie
    page = world.client.post(f"/m/{mid}/code", data=world.form(f"/m/{mid}"))
    assert page.status_code == 403 and "MDT-" not in page.text


def test_security_headers_and_no_phone_in_urls_or_logs(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    r = world.create()
    assert PHONE not in r.headers["location"]
    page = world.client.get(r.headers["location"])
    h = page.headers
    assert (
        "default-src 'none'" in h["content-security-policy"]
        and "script-src 'self'" in h["content-security-policy"]
    )
    assert h["x-frame-options"] == "DENY" and h["referrer-policy"] == "no-referrer"
    assert h["x-content-type-options"] == "nosniff" and h["cache-control"] == "no-store"
    assert '<script src="/static/app.js"' in page.text and "<script>" not in page.text  # no inline JS
    cookies = r.headers.get_list("set-cookie") + world.client.get("/m/new").headers.get_list("set-cookie")
    assert all("Secure" in c and "HttpOnly" in c and "SameSite=strict" in c for c in cookies)
    logs = " ".join(rec.getMessage() + json.dumps(rec.__dict__, default=str) for rec in caplog.records)
    assert PHONE not in logs and "00******01" in logs


def test_resend_after_expiry_is_capped(world: World) -> None:
    r = world.create()
    mid = r.headers["location"].split("/")[2]
    for i in range(2):
        world.clock.advance(minutes=11)
        world.client.get(r.headers["location"])  # poll: expired
        r = world.client.post(f"/m/{mid}/resend", data=world.form(f"/m/{mid}"), follow_redirects=False)
        assert r.status_code == 303, (i, r.text)
    world.clock.advance(minutes=11)
    world.client.get(r.headers["location"])
    capped = world.client.post(f"/m/{mid}/resend", data=world.form(f"/m/{mid}"))
    assert capped.status_code == 429 and len(world.pushes()) == 3


def test_a_pey_refusal_logs_why_without_pey_s_message(
    world: World, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Dec 4, dev: Pey refused with INVALID_STATE and the log only said "PeyInvalidState".
    from ar2p.pey import PeyInvalidState

    def refuse(**_: Any) -> None:
        raise PeyInvalidState(400, "INVALID_STATE", "echo 0000000001", "req-123")

    monkeypatch.setattr(world.flows.pey, "create_push", refuse)
    caplog.set_level(logging.INFO)
    r = world.create()
    assert r.status_code == 502 and "Revísalo" in r.text  # a real Pey refusal keeps the number hint
    (rec,) = [r for r in caplog.records if getattr(r, "event", "") == "push.failed"]
    assert (rec.peyType, rec.peyStatus, rec.requestId) == ("INVALID_STATE", 400, "req-123")  # type: ignore[attr-defined]
    # What CloudWatch gets is the formatter's output, which keeps only whitelisted keys.
    from ar2p_mandate_web.web import WebJson

    line = json.loads(WebJson().format(rec))
    assert (line["peyType"], line["peyStatus"], line["requestId"]) == ("INVALID_STATE", 400, "req-123")
    logs = " ".join(r.getMessage() + json.dumps(r.__dict__, default=str) for r in caplog.records)
    assert "echo" not in logs and PHONE not in logs


def test_pey_mode_says_double_or_off_and_nothing_else(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    from ar2p_mandate_web.deps import NoPey

    r = world.client.get("/m/pey-mode")
    assert r.status_code == 200 and r.json() == {"pey": "double"}  # the in-process simulator
    monkeypatch.setattr(world.flows, "pey", NoPey())
    assert world.client.get("/m/pey-mode").json() == {"pey": "off"}


def test_privacy_notice_is_public_linked_everywhere_and_names_the_contact(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    dev = world.client.get("/m/privacidad").text  # nothing configured: a neutral line, never a blank
    assert "El operador de esta instancia" in dev and "mailto:" not in dev
    monkeypatch.setenv("PRIVACY_RESPONSIBLE", "Operador de prueba")
    monkeypatch.setenv("PRIVACY_CONTACT", "privacidad@example.test")
    monkeypatch.setenv("PRIVACY_ADDRESS", "Calle 1, CDMX")
    r = world.client.get("/m/privacidad")
    assert r.status_code == 200 and "con domicilio en Calle 1, CDMX" in r.text
    for must in (
        "Aviso de privacidad",
        "Operador de prueba",
        "mailto:privacidad@example.test",
        "ARCO",
        "pey",
    ):
        assert must in r.text
    assert 'href="/m/privacidad"' in world.client.get("/m/new").text  # every page's footer links it


def test_library_push_events_reach_the_json_log(capsys: pytest.CaptureFixture[str]) -> None:
    # pey.create.outcome_unknown is what an operator reconciles an uncertain push with (runbook).
    from ar2p_mandate_web.web import configure_logging

    lib = logging.getLogger("ar2p.pey")
    touched = [logging.getLogger(n) for n in ("ar2p.web", "ar2p.pey", "ar2p.webhooks")]
    before = [(list(log.handlers), log.level, log.propagate) for log in touched]  # restored for later tests
    try:
        configure_logging()
        capsys.readouterr()
        event = {"event": "pey.create.outcome_unknown", "chargeId": "c1", "path": "/codi/pn"}
        lib.warning("x", extra=event)
        line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
        assert {k: line[k] for k in event} == event
        assert lib.propagate  # caplog in other tests still sees library records
    finally:
        for log, (handlers, level, propagate) in zip(touched, before, strict=True):
            log.handlers[:] = handlers
            log.setLevel(level)
            log.propagate = propagate
