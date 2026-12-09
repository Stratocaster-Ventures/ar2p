"""US-05 + ADR 007 (the code alone narrows, never widens) and US-09/US-10 + ADR 004 (stores by bank approval)."""

import re
from datetime import timedelta
from typing import Any

import pytest
from web_world import PHONE, World, world

from ar2p.jws import verify_compact
from ar2p_mandate_web.repo import Status
from ar2p_mandate_web.rules import Terms, widens
from ar2p_mcp.stores import StoreRequestStatus


def _edit(world: World, mid: str, code: str, **over: Any) -> Any:
    m = world.flows.mandates.get(mid)
    t = Terms.of(m.rules)
    data: dict[str, Any] = {
        **world.form(f"/m/{mid}/edit"),
        "action": "save",
        "code": code,
        "per_purchase": str(t.per_purchase // 100),
        "per_day": str(t.per_day // 100) if t.per_day else "",
        "per_week": "",
        "per_month": str(t.per_month // 100) if t.per_month else "",
        "stores": list(t.stores),
        "expires_on": t.expires_at.date().isoformat(),
    }
    return world.client.post(f"/m/{mid}/edit", data={**data, **over}, follow_redirects=False)


def test_narrowing_applies_at_once_with_the_code_alone(world: World) -> None:
    mid, code = world.active()
    before = world.flows.mandates.get(mid)
    pushes = len(world.sent)
    r = _edit(world, mid, code, per_purchase="500", per_day="1200")
    assert r.status_code == 200 and "Cambios guardados" in r.text
    m = world.flows.mandates.get(mid)
    assert m.rules["limits"]["per_purchase"] == 50000 and m.rules["limits"]["per_day"] == 120000
    assert m.version > before.version and m.jws != before.jws
    assert verify_compact(m.jws, [world.flows.signer.public_jwk()]) == m.rules
    assert len(world.sent) == pushes  # no bank approval needed to narrow


@pytest.mark.parametrize(
    ("change", "what"),
    [
        ({"per_purchase": "1200"}, "per_purchase"),
        ({"per_day": ""}, "per_day"),  # removing a cap
        ({"per_month": "9000"}, "per_month"),
        ({"stores": ["codi_push_tienda_demo", "codi_push_tienda_dos"]}, "stores"),
        ({"per_week": ""}, "none"),  # adding nothing: control row, handled below
        ({"expires_on": "LATER"}, "expires_on"),
    ],
)
def test_the_code_alone_cannot_widen(world: World, change: dict[str, Any], what: str) -> None:
    """The agent holds the code (ADR 004/007): a widening edit changes nothing until the bound phone pays."""
    mid, code = world.active()
    before = world.flows.mandates.get(mid)
    if what == "none":  # a week cap that was absent stays absent: nothing widens, nothing to approve
        assert _edit(world, mid, code, **change).status_code == 200
        return
    if change.get("expires_on") == "LATER":
        change = {"expires_on": (Terms.of(before.rules).expires_at.date() + timedelta(days=5)).isoformat()}
    r = _edit(world, mid, code, **change)
    assert r.status_code == 303, r.text
    if what != "stores":
        assert "Al aprobar, tus reglas quedan así" in world.client.get(r.headers["location"]).text
    assert world.flows.mandates.get(mid).rules == before.rules  # not applied yet
    assert world.sent[-1]["phoneNumber"] == PHONE and world.sent[-1]["concept"] == "Cambio reglas AR2P"
    wait = world.client.get(r.headers["location"])
    assert "Revisa tu celular" in wait.text
    world.clock.advance(minutes=11)  # never paid
    assert "La solicitud expiró" in world.client.get(r.headers["location"]).text
    assert world.flows.mandates.get(mid).rules == before.rules


def test_a_widening_needs_the_creating_browser_not_just_the_code(world: World) -> None:
    """The agent holds the code but not the owner cookie: it can't even start a widening push (ADR 007)."""
    mid, code = world.active()
    sent = len(world.sent)
    world.client.cookies.delete("__Host-ar2p_owner")
    r = _edit(world, mid, code, per_purchase="1200")
    assert r.status_code == 403 and "navegador donde las creaste" in r.text and len(world.sent) == sent
    narrowed = _edit(world, mid, code, per_purchase="500")  # narrowing still works from anywhere
    assert (
        narrowed.status_code == 200 and world.flows.mandates.get(mid).rules["limits"]["per_purchase"] == 50000
    )


def test_widening_applies_when_the_bank_push_is_paid(world: World) -> None:
    mid, code = world.active()
    r = _edit(world, mid, code, per_purchase="1200", per_day="2000")
    world.pay(world.pushes()[-1]["id"])
    m = world.flows.mandates.get(mid)
    assert m.rules["limits"]["per_purchase"] == 120000 and m.rules["limits"]["per_day"] == 200000
    assert "Cambios aplicados" in world.client.get(r.headers["location"]).text
    world.pay(world.pushes()[-1]["id"])  # redelivery: one effect
    assert world.flows.mandates.get(mid).version == m.version


def test_a_widening_paid_after_another_edit_is_not_applied(world: World) -> None:
    mid, code = world.active()
    r = _edit(world, mid, code, per_purchase="1200")
    _edit(world, mid, code, per_purchase="800")  # narrowed meanwhile
    world.pay(world.pushes()[-1]["id"])
    assert world.flows.mandates.get(mid).rules["limits"]["per_purchase"] == 80000
    assert "No aplicamos el cambio" in world.client.get(r.headers["location"]).text


def test_wrong_codes_are_refused_then_locked(world: World) -> None:
    mid, code = world.active()
    for i in range(5):  # a different prefix each time: the per-mandate counter still locks
        r = _edit(world, mid, f"MDT-{'ABCDE'[i]}000-0000", per_purchase="10")
        assert r.status_code == 422 and "no coincide" in r.text
    locked = _edit(world, mid, code, per_purchase="10")  # even the right code waits out the lock
    assert locked.status_code == 429
    assert world.flows.mandates.get(mid).rules["limits"]["per_purchase"] == 100000
    form = world.form(f"/m/{mid}/edit")
    wrong = world.client.post(f"/m/{mid}/edit", data={**form, "action": "revoke", "code": "MDT-ZZZZ-ZZZZ"})
    assert wrong.status_code == 422  # a wrong code still can't revoke
    revoked = world.client.post(f"/m/{mid}/edit", data={**form, "action": "revoke", "code": code})
    assert "Reglas revocadas" in revoked.text  # the lock never stops the owner from revoking


def test_revoke_with_the_code_is_final_and_visible_to_the_mcp_server(world: World) -> None:
    mid, code = world.active()
    form = world.form(f"/m/{mid}/edit")
    r = world.client.post(f"/m/{mid}/edit", data={**form, "action": "revoke", "code": code})
    assert "Reglas revocadas" in r.text
    [rec] = world.flows.mandates.by_prefix(code[4:8])
    assert rec.status == "REVOKED" and rec.mandate().status == "revoked"
    again = world.client.post(f"/m/{mid}/edit", data={**form, "action": "revoke", "code": code})
    assert again.status_code == 200  # idempotent
    assert world.client.get(f"/m/{mid}/edit").status_code == 409  # no more edits


def test_widens_is_exhaustive() -> None:
    from datetime import UTC, datetime, timedelta

    t = datetime(2027, 1, 1, tzinfo=UTC)
    base = Terms(per_purchase=100, per_day=200, per_week=None, per_month=300, stores=("a",), expires_at=t)
    assert widens(base, base) == []
    assert widens(base, base.model_copy(update={"per_week": 1000})) == []  # adding a cap narrows
    assert widens(base, base.model_copy(update={"stores": ()})) == []
    assert widens(base, base.model_copy(update={"expires_at": t + timedelta(days=1)})) == ["expires_on"]
    assert widens(base, base.model_copy(update={"per_day": None, "stores": ("a", "b")})) == [
        "per_day",
        "stores",
    ]


# --- store approval (ADR 004) ---------------------------------------------------------------------------


def test_store_page_shows_store_and_masked_phone_only(world: World) -> None:
    mid, _ = world.active()
    req = world.store_request(mid)
    page = world.client.get(f"/m/{mid}/stores/add?req={req.request_id}")
    assert "Tienda Dos" in page.text and "https://dos.example.com" in page.text and "00******01" in page.text
    assert (
        PHONE not in page.text
        and "Se te cobrará $0.01 para confirmar. Este cobro no se reembolsa." in page.text
    )
    assert world.client.get(f"/m/{mid}/stores/add?req=nope").status_code == 404
    other, _ = world.active()
    assert world.client.get(f"/m/{other}/stores/add?req={req.request_id}").status_code == 404


def test_approve_pushes_to_the_bound_phone_and_adds_the_store_when_paid(world: World) -> None:
    mid, code = world.active()
    req = world.store_request(mid)
    before = world.flows.mandates.get(mid)
    form = {
        **world.form(f"/m/{mid}/stores/add?req={req.request_id}"),
        "req": req.request_id,
        "action": "approve",
    }
    r = world.client.post(f"/m/{mid}/stores/add", data=form, follow_redirects=False)
    again = world.client.post(f"/m/{mid}/stores/add", data=form, follow_redirects=False)  # double tap
    assert r.headers["location"] == again.headers["location"]
    pushes = [s for s in world.sent if s["concept"] == "Agregar tienda AR2P"]
    assert len(pushes) == 1 and pushes[0]["phoneNumber"] == PHONE and str(pushes[0]["amount"]) == "0.01"
    assert world.requests.get(req.request_id).status is StoreRequestStatus.PUSH_SENT
    assert "codi_push_tienda_dos" not in str(world.flows.mandates.get(mid).rules)  # not before payment

    world.pay(world.pushes()[-1]["id"])
    m = world.flows.mandates.get(mid)
    assert [a["id"] for a in m.rules["merchants"]["allow"]] == [
        "codi_push_tienda_demo",
        "codi_push_tienda_dos",
    ]
    assert m.version > before.version and verify_compact(m.jws, [world.flows.signer.public_jwk()]) == m.rules
    assert world.requests.get(req.request_id).status is StoreRequestStatus.APPROVED
    assert "Tienda agregada" in world.client.get(r.headers["location"]).text
    [rec] = world.flows.mandates.by_prefix(code[4:8])
    assert "codi_push_tienda_dos" in {a.id for a in rec.mandate().merchants.allow}


def test_two_pending_store_approvals_both_land(world: World) -> None:
    """Both pushes are sent against the same mandate version; each paid one re-reads and adds its store."""
    mid, _ = world.active()
    dos = world.flows.merchants.get("codi_push_tienda_dos")
    world.flows.merchants.put(dos.model_copy(update={"id": "codi_push_tienda_tres", "name": "Tienda Tres"}))
    r2 = world.store_request(mid)
    r3 = world.store_request(mid, store="codi_push_tienda_tres")
    world.flows.approve_store(mid, r2.request_id, ip="1.1.1.1")
    world.flows.approve_store(mid, r3.request_id, ip="1.1.1.1")
    t2, t3 = world.pushes()[-2:]
    world.pay(t3["id"])
    world.pay(t2["id"])
    allow = {a["id"] for a in world.flows.mandates.get(mid).rules["merchants"]["allow"]}
    assert allow == {"codi_push_tienda_demo", "codi_push_tienda_dos", "codi_push_tienda_tres"}
    assert {world.requests.get(r.request_id).status for r in (r2, r3)} == {StoreRequestStatus.APPROVED}


def test_decline_then_late_payment_does_not_add(world: World) -> None:
    mid, _ = world.active()
    req = world.store_request(mid)
    base = {**world.form(f"/m/{mid}/stores/add?req={req.request_id}"), "req": req.request_id}
    world.client.post(f"/m/{mid}/stores/add", data={**base, "action": "approve"})
    declined = world.client.post(f"/m/{mid}/stores/add", data={**base, "action": "decline"})
    assert "Solicitud rechazada" in declined.text
    world.pay(world.pushes()[-1]["id"])  # paid after Rechazar
    assert world.requests.get(req.request_id).status is StoreRequestStatus.DECLINED
    assert "codi_push_tienda_dos" not in str(world.flows.mandates.get(mid).rules["merchants"])


def test_expired_push_can_be_retried_up_to_three_times(world: World) -> None:
    mid, _ = world.active()
    req = world.store_request(mid)
    base = {
        **world.form(f"/m/{mid}/stores/add?req={req.request_id}"),
        "req": req.request_id,
        "action": "approve",
    }
    for _ in range(3):
        r = world.client.post(f"/m/{mid}/stores/add", data=base, follow_redirects=False)
        assert r.status_code == 303
        world.clock.advance(minutes=11)
        assert "La solicitud expiró" in world.client.get(r.headers["location"]).text
    capped = world.client.post(f"/m/{mid}/stores/add", data=base)
    assert capped.status_code == 429
    page = world.client.get(f"/m/{mid}/stores/add?req={req.request_id}").text  # says why, not a dead button
    assert "Ya usaste tus 3 intentos" in page and 'value="approve"' not in page
    assert len([s for s in world.sent if s["concept"] == "Agregar tienda AR2P"]) == 3


def test_request_past_its_ttl_is_expired_and_cannot_be_approved(world: World) -> None:
    mid, _ = world.active()
    req = world.store_request(mid)
    world.clock.advance(hours=25)
    page = world.client.get(f"/m/{mid}/stores/add?req={req.request_id}")
    assert "Expirada" in page.text and world.requests.get(req.request_id).status is StoreRequestStatus.EXPIRED
    base = {**world.form("/m/new"), "req": req.request_id, "action": "approve"}
    assert world.client.post(f"/m/{mid}/stores/add", data=base).status_code == 409


def test_revoked_mandate_store_payment_changes_nothing(world: World) -> None:
    mid, code = world.active()
    req = world.store_request(mid)
    a = world.flows.approve_store(mid, req.request_id, ip="1.1.1.1")
    world.flows.revoke(mid, code)
    world.pay(world.pushes()[-1]["id"])
    assert world.flows.approvals.get(a.approval_id).note == "mandate_revoked"
    assert world.flows.mandates.get(mid).status is Status.REVOKED


def test_pushes_per_phone_are_rate_limited(world: World) -> None:
    mid, code = world.active()  # 1 push
    sent = len(world.sent)
    for i in range(5):
        _edit(world, mid, code, per_purchase=str(1100 + i))
    r = _edit(world, mid, code, per_purchase="1400")
    assert r.status_code == 429 and len(world.sent) == sent + 5
    assert re.search("Demasiadas solicitudes", r.text)
