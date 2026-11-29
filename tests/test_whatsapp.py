"""WhatsApp: provider switch, approval authorisation, webhook/relay security. No network is ever touched."""
import hashlib
import hmac
import json

import pytest

from backend import repo
from backend.services.approvals import process_inbound
from backend.whatsapp import InboundMessage, get_provider, mock_provider
from backend.whatsapp.providers import MockProvider, MunimProvider, PharmasenseProvider
from tests.conftest import login

PHONE = "+919999900001"
PEER = "919999900001"
_counter = iter(range(10_000))


def _wamid():
    return f"wamid.IN{next(_counter)}"


def _inventory(client, headers, hid):
    return client.get(f"/api/v1/hospitals/{hid}/inventory", headers=headers).json()["inventory"]


def make_order(client, headers, hid, *, mode="oversight", phone=PHONE, drug_index=0):
    drug = _inventory(client, headers, hid)[drug_index]["drugs"]
    r = client.post("/api/v1/orders/create", headers=headers,
                    json={"hospital_id": hid, "drug_id": drug["id"], "quantity": 100, "reason": "test", "mode": mode, "phone_number": phone})
    assert r.status_code == 200, r.text
    return r.json()["order"]


def msg(text=None, *, sender=PEER, reply_to=None, kind="text", emoji=None, reaction_to=None):
    return InboundMessage(wamid=_wamid(), sender=sender, kind=kind, text=text, reply_to=reply_to, reaction_emoji=emoji,
                          reaction_to=reaction_to, provider="test")


def status(order_id):
    return repo.get_order(order_id)["status"]


# ---------------------------------------------------------------- outbound + approvals
def test_oversight_sends_alert_and_records_wamid(client, rajiv):
    headers, user = rajiv
    order = make_order(client, headers, user["hospital_id"])
    assert order["status"] == "PENDING_APPROVAL" and order["wa_message_id"].startswith("mock.")
    out = mock_provider().outbox[-1]
    assert out["to"] == PEER and order["id"] in out["text"] and "approve" in out["text"].lower()
    assert repo.find_wa_message(order["wa_message_id"])["ref_id"] == order["id"]


def test_price_comes_from_the_database_not_the_client(client, rajiv):
    headers, user = rajiv
    drug = _inventory(client, headers, user["hospital_id"])[1]["drugs"]
    r = client.post("/api/v1/orders/create", headers=headers, json={
        "hospital_id": user["hospital_id"], "drug_id": drug["id"], "quantity": 10, "mode": "manual", "unit_cost_inr": 0.01, "drug_name": "FREE"})
    o = r.json()["order"]
    assert o["unit_cost_inr"] == drug["price_inr"] and o["drug_name"] == drug["name"] and o["status"] == "DRAFT"


def test_reply_approve_applies_once_and_ignores_redelivery(client, rajiv):
    headers, user = rajiv
    order = make_order(client, headers, user["hospital_id"])
    m = msg("approve", reply_to=order["wa_message_id"])
    assert process_inbound(m)["handled"] is True and status(order["id"]) == "APPROVED"
    n_out = len(mock_provider().outbox)
    again = process_inbound(m)                                      # Meta re-delivers the same webhook
    assert again == {"handled": False, "reason": "duplicate"} and len(mock_provider().outbox) == n_out


def test_other_number_cannot_act_on_someone_elses_alert(client, rajiv):
    headers, user = rajiv
    order = make_order(client, headers, user["hospital_id"])
    r = process_inbound(msg("approve", sender="919888800002", reply_to=order["wa_message_id"]))
    assert r["handled"] is False and status(order["id"]) == "PENDING_APPROVAL"
    r = process_inbound(msg(f"APPROVE {order['id']}", sender="919888800002"))      # knowing the id is not enough either
    assert r["handled"] is False and status(order["id"]) == "PENDING_APPROVAL"
    assert process_inbound(msg(f"approve #{order['id']}"))["handled"] is True      # the right number + explicit id works
    assert status(order["id"]) == "APPROVED"


def test_reactions_approve_and_reject(client, rajiv):
    headers, user = rajiv
    a = make_order(client, headers, user["hospital_id"], drug_index=2)
    b = make_order(client, headers, user["hospital_id"], drug_index=3)
    process_inbound(msg(kind="reaction", emoji="👍", reaction_to=a["wa_message_id"]))
    process_inbound(msg(kind="reaction", emoji="❌", reaction_to=b["wa_message_id"]))
    assert status(a["id"]) == "APPROVED" and status(b["id"]) == "REJECTED"
    c = make_order(client, headers, user["hospital_id"], drug_index=4)
    process_inbound(msg(kind="reaction", emoji="😂", reaction_to=c["wa_message_id"]))    # not a decision
    assert status(c["id"]) == "PENDING_APPROVAL"


def test_bare_approve_targets_only_the_latest_open_alert_and_all_approves_every_one(client, rajiv):
    headers, user = rajiv
    first = make_order(client, headers, user["hospital_id"], drug_index=5, phone="+919777700003")
    second = make_order(client, headers, user["hospital_id"], drug_index=6, phone="+919777700003")
    process_inbound(msg("yes", sender="919777700003"))
    assert status(second["id"]) == "APPROVED" and status(first["id"]) == "PENDING_APPROVAL"
    third = make_order(client, headers, user["hospital_id"], drug_index=7, phone="+919777700003")
    r = process_inbound(msg("approve all", sender="919777700003"))
    assert r["count"] == 2 and status(first["id"]) == "APPROVED" and status(third["id"]) == "APPROVED"


def test_decided_orders_cannot_be_flipped(client, rajiv):
    headers, user = rajiv
    order = make_order(client, headers, user["hospital_id"], drug_index=8)
    assert client.patch(f"/api/v1/orders/{order['id']}/approve", headers=headers, json={"approved": False}).json()["status"] == "REJECTED"
    process_inbound(msg("approve", reply_to=order["wa_message_id"]))
    assert status(order["id"]) == "REJECTED"                         # compare-and-set: a late WhatsApp reply changes nothing
    assert "already rejected" in mock_provider().outbox[-1]["text"]
    assert client.patch(f"/api/v1/orders/{order['id']}/approve", headers=headers, json={"approved": True}).status_code == 409


def test_chatter_is_ignored_without_replying(client, rajiv):
    n = len(mock_provider().outbox)
    assert process_inbound(msg("hello, who is this?"))["reason"] == "not_a_decision"
    assert len(mock_provider().outbox) == n


def test_dashboard_scope_and_validation(client, rajiv):
    headers, user = rajiv
    other_headers, other = login(client, "kem.mumbai@pharmasense.in")
    order = make_order(client, headers, user["hospital_id"], mode="manual")
    assert client.patch(f"/api/v1/orders/{order['id']}/approve", headers=other_headers, json={"approved": True}).status_code == 403
    assert client.get(f"/api/v1/orders/hospital/{user['hospital_id']}", headers=other_headers).status_code == 403
    drug = _inventory(client, headers, user["hospital_id"])[0]["drugs"]
    bad = {"hospital_id": user["hospital_id"], "drug_id": drug["id"], "mode": "manual"}
    assert client.post("/api/v1/orders/create", headers=headers, json={**bad, "quantity": 0}).status_code == 422
    assert client.post("/api/v1/orders/create", headers=headers, json={**bad, "quantity": 5, "mode": "chaos"}).status_code == 422
    assert client.post("/api/v1/orders/create", headers=headers, json={**bad, "drug_id": "nope", "quantity": 5}).status_code == 404
    assert client.post("/api/v1/orders/create", headers=headers, json={**bad, "quantity": 5, "mode": "oversight"}).status_code == 400


# ---------------------------------------------------------------- the switch
def test_provider_switch_is_one_setting(cfg):
    cfg(whatsapp_provider="mock"); assert isinstance(get_provider(), MockProvider)
    cfg(whatsapp_provider="pharmasense"); assert isinstance(get_provider(), PharmasenseProvider)
    cfg(whatsapp_provider="munim"); assert isinstance(get_provider(), MunimProvider)
    cfg(whatsapp_provider="MUNIM"); assert get_provider().name == "munim"                 # case-insensitive
    cfg(whatsapp_provider="twilio")
    with pytest.raises(ValueError, match="pharmasense | munim | mock"):
        get_provider()


def test_real_providers_fail_closed_on_the_allow_list(cfg):
    cfg(whatsapp_provider="pharmasense", whatsapp_allowed_numbers="", meta_phone_number_id="1", meta_whatsapp_token="t")
    assert get_provider().send_text(PHONE, "x").reason == "not_allowed"                   # empty list = nothing is sent
    cfg(whatsapp_provider="pharmasense", whatsapp_allowed_numbers="+91 99999 00001")
    assert get_provider().send_text("+910000000000", "x").reason == "not_allowed"
    assert get_provider().send_text("", "x").reason == "undeliverable"
    cfg(whatsapp_provider="pharmasense", whatsapp_allowed_numbers=PEER, meta_phone_number_id="", meta_whatsapp_token="")
    assert get_provider().send_text(PHONE, "x").reason == "not_configured"                # allowed but unconfigured: no network


class FakeLambda:
    def __init__(self, body=None, exc=None):
        self.body, self.exc, self.calls = body, exc, []

    def invoke(self, **kw):
        if self.exc:
            raise self.exc
        self.calls.append(kw)
        import io
        return {"Payload": io.BytesIO(json.dumps(self.body).encode())}


def test_munim_adapter_contract(cfg):
    cfg(whatsapp_provider="munim", whatsapp_allowed_numbers=PEER)
    s = __import__("backend.config", fromlist=["get_settings"]).get_settings()
    ok = FakeLambda({"ok": True, "reason": None, "wamid": "wamid.XYZ"})
    r = MunimProvider(s, client=ok).send_text("+91 99999-00001", "hi", ref_type="order", ref_id="ABCD1234")
    assert (r.ok, r.wamid) == (True, "wamid.XYZ")
    call = ok.calls[0]
    assert call["FunctionName"] == "munim-meta-webhook"
    assert json.loads(call["Payload"]) == {"munim_app_message": {"app": "pharmasense", "to": PEER, "text": "hi", "ref": "ABCD1234"}}
    window = MunimProvider(s, client=FakeLambda({"ok": False, "reason": "outside_window"})).send_text(PHONE, "x")
    assert (window.ok, window.reason) == (False, "outside_window")
    # Munim today answers unknown events with an HTTP-shaped 405: never reported as sent
    legacy = MunimProvider(s, client=FakeLambda({"statusCode": 405, "body": "Method not allowed"})).send_text(PHONE, "x")
    assert (legacy.ok, legacy.reason) == (False, "munim_contract_not_implemented")
    down = MunimProvider(s, client=FakeLambda(exc=RuntimeError("AccessDenied"))).send_text(PHONE, "x")
    assert down.reason == "munim_unreachable"
    blocked = FakeLambda({"ok": True})
    assert MunimProvider(s, client=blocked).send_text("+910000000000", "x").reason == "not_allowed" and not blocked.calls


def test_oversight_failure_leaves_a_usable_order_with_an_explanation(client, rajiv, cfg):
    headers, user = rajiv
    cfg(whatsapp_provider="munim", whatsapp_allowed_numbers=PEER)
    order = make_order(client, headers, user["hospital_id"], drug_index=9)                  # munim isn't wired in tests -> unreachable
    assert order["status"] == "PENDING_APPROVAL" and "WhatsApp" in order["note"] and not order.get("wa_message_id")
    assert client.patch(f"/api/v1/orders/{order['id']}/approve", headers=headers, json={"approved": True}).status_code == 200
    cfg(whatsapp_provider="pharmasense", whatsapp_allowed_numbers="")
    drug = _inventory(client, headers, user["hospital_id"])[0]["drugs"]
    r = client.post("/api/v1/orders/create", headers=headers, json={"hospital_id": user["hospital_id"], "drug_id": drug["id"], "quantity": 5, "mode": "oversight", "phone_number": PHONE})
    assert r.status_code == 400 and "allow-list" in r.json()["detail"]


# ---------------------------------------------------------------- webhook + relay
def _sig(secret, raw):
    return "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()


def _payload(wamid, text, reply_to=None):
    m = {"id": wamid, "from": PEER, "type": "text", "text": {"body": text}}
    if reply_to:
        m["context"] = {"id": reply_to}
    return json.dumps({"entry": [{"changes": [{"value": {"messages": [m]}}]}]}).encode()


def test_webhook_only_exists_when_we_own_the_meta_app(client, cfg):
    cfg(whatsapp_provider="mock")
    assert client.get("/api/v1/whatsapp/webhook").status_code == 404
    cfg(whatsapp_provider="munim")
    assert client.post("/api/v1/whatsapp/webhook", content=b"{}").status_code == 404


def test_webhook_handshake_and_signature_fail_closed(client, cfg):
    cfg(whatsapp_provider="pharmasense", meta_verify_token="vt-123", meta_app_secret="appsecret")
    ok = client.get("/api/v1/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "vt-123", "hub.challenge": "CHAL"})
    assert ok.status_code == 200 and ok.text == "CHAL"
    assert client.get("/api/v1/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "bad", "hub.challenge": "C"}).status_code == 403
    body = _payload(_wamid(), "approve")
    assert client.post("/api/v1/whatsapp/webhook", content=body).status_code == 403                        # no signature
    assert client.post("/api/v1/whatsapp/webhook", content=body, headers={"x-hub-signature-256": _sig("wrong", body)}).status_code == 403
    cfg(whatsapp_provider="pharmasense", meta_app_secret="", meta_verify_token="")
    forged = {"x-hub-signature-256": _sig("", body)}                                                         # empty secret => forgeable => refused
    assert client.post("/api/v1/whatsapp/webhook", content=body, headers=forged).status_code == 403
    assert client.get("/api/v1/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "", "hub.challenge": "C"}).status_code == 403


def test_signed_webhook_reply_approves_the_order_end_to_end(client, rajiv, cfg):
    headers, user = rajiv
    order = make_order(client, headers, user["hospital_id"], drug_index=10)
    cfg(whatsapp_provider="pharmasense", meta_app_secret="appsecret")
    body = _payload(_wamid(), "Approve", reply_to=order["wa_message_id"])
    r = client.post("/api/v1/whatsapp/webhook", content=body, headers={"x-hub-signature-256": _sig("appsecret", body)})
    assert r.status_code == 200 and status(order["id"]) == "APPROVED"


def test_munim_relay_is_hmac_protected_and_uses_the_same_decision_path(client, rajiv, cfg):
    headers, user = rajiv
    order = make_order(client, headers, user["hospital_id"], drug_index=11)
    payload = json.dumps({"wamid": _wamid(), "from": "+91 99999 00001", "text": "reject", "reply_to": order["wa_message_id"]}).encode()
    cfg(relay_shared_secret="")
    assert client.post("/api/v1/whatsapp/relay", content=payload, headers={"x-pharmasense-signature": _sig("", payload)}).status_code == 403
    cfg(relay_shared_secret="relay-secret")
    assert client.post("/api/v1/whatsapp/relay", content=payload, headers={"x-pharmasense-signature": _sig("nope", payload)}).status_code == 403
    assert status(order["id"]) == "PENDING_APPROVAL"
    r = client.post("/api/v1/whatsapp/relay", content=payload, headers={"x-pharmasense-signature": _sig("relay-secret", payload)})
    assert r.status_code == 200 and r.json()["approved"] is False and status(order["id"]) == "REJECTED"
    assert client.post("/api/v1/whatsapp/relay", content=b"{}", headers={"x-pharmasense-signature": _sig("relay-secret", b"{}")}).status_code == 400


# ---------------------------------------------------------------- following the wassap router's switch
class _FakeSSM:
    def __init__(self, value=None, fail=False):
        self.value, self.fail, self.calls = value, fail, 0

    def get_parameter(self, Name):
        self.calls += 1
        if self.fail or self.value is None:
            raise RuntimeError("ParameterNotFound / AccessDenied")
        return {"Parameter": {"Value": self.value}}


@pytest.fixture
def follow(cfg, monkeypatch):
    """Provider 'wassap' with a fake SSM; call follow(value) to set what the router's parameter holds."""
    from backend.whatsapp import switch

    def _set(value=None, fail=False):
        switch.reset_cache()
        fake = _FakeSSM(value, fail)
        monkeypatch.setattr(switch, "_client", fake)
        return fake

    cfg(whatsapp_provider="wassap", wassap_mode_param="/wassap/mode")
    yield _set
    switch.reset_cache()


def test_wassap_provider_follows_the_routers_mode(follow):
    from backend.whatsapp import effective_provider_name

    follow("pharmasense"); assert effective_provider_name() == "pharmasense" and isinstance(get_provider(), PharmasenseProvider)
    follow("munim"); assert effective_provider_name() == "munim" and isinstance(get_provider(), MunimProvider)
    follow(" Munim\n"); assert effective_provider_name() == "munim"                      # tolerant of whitespace/case


@pytest.mark.parametrize("value, fail", [("twilio", False), ("", False), (None, False), ("munim", True)])
def test_wassap_fails_closed_to_mock_when_the_switch_is_unreadable_or_invalid(follow, value, fail):
    from backend.whatsapp import effective_provider_name

    follow(value, fail)
    assert effective_provider_name() == "mock" and isinstance(get_provider(), MockProvider)


def test_wassap_without_a_parameter_name_is_mock(cfg):
    from backend.whatsapp import effective_provider_name

    cfg(whatsapp_provider="wassap", wassap_mode_param="")
    assert effective_provider_name() == "mock"


def test_the_switch_is_cached_briefly_and_a_flip_is_seen_after_the_ttl(monkeypatch):
    from backend.whatsapp import switch

    switch.reset_cache()
    fake = _FakeSSM("munim")
    assert switch.read_mode("/p", client=fake, ttl=15, now=1000) == "munim"
    fake.value = "pharmasense"
    assert switch.read_mode("/p", client=fake, ttl=15, now=1010) == "munim" and fake.calls == 1      # still cached
    assert switch.read_mode("/p", client=fake, ttl=15, now=1016) == "pharmasense" and fake.calls == 2  # the flip is picked up
    switch.reset_cache()


def test_the_webhook_and_health_follow_the_switch(client, follow, cfg):
    cfg(whatsapp_provider="wassap", wassap_mode_param="/wassap/mode", meta_verify_token="vt", meta_app_secret="appsecret")
    follow("munim")
    assert client.post("/api/v1/whatsapp/webhook", content=b"{}").status_code == 404        # messages are not ours while routed to Munim
    assert client.get("/api/v1/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "wassap-probe", "hub.challenge": "C"}).status_code == 403
    #   ^ but the handshake/probe answers (403 = armed, wrong token), so the router can confirm we are reachable BEFORE it flips traffic to us
    h = client.get("/health").json()
    assert h["whatsapp_provider"] == "munim" and h["whatsapp_setting"] == "wassap"
    follow("pharmasense")
    ok = client.get("/api/v1/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "vt", "hub.challenge": "CHAL"})
    assert ok.status_code == 200 and ok.text == "CHAL"                                     # ours the moment the router says so
    assert client.get("/health").json()["whatsapp_provider"] == "pharmasense"


def test_orders_use_the_allow_list_whenever_the_effective_provider_is_real(client, rajiv, follow):
    headers, user = rajiv
    drug = _inventory(client, headers, user["hospital_id"])[0]["drugs"]
    body = {"hospital_id": user["hospital_id"], "drug_id": drug["id"], "quantity": 5, "mode": "oversight", "phone_number": PHONE}
    follow(None)                                                                           # unreadable switch -> mock -> demo works
    assert client.post("/api/v1/orders/create", headers=headers, json=body).status_code == 200
    follow("pharmasense")                                                                  # real provider and the number is not allowed
    assert client.post("/api/v1/orders/create", headers=headers, json=body).status_code == 400


def test_following_the_router_the_handshake_is_answered_but_messages_are_not_until_the_switch_says_so(client, follow, cfg):
    cfg(whatsapp_provider="wassap", wassap_mode_param="/wassap/mode", meta_verify_token="vt", meta_app_secret="appsecret")
    follow("munim")
    good = {"hub.mode": "subscribe", "hub.verify_token": "vt", "hub.challenge": "CHAL"}
    assert client.get("/api/v1/whatsapp/webhook", params=good).text == "CHAL"                     # handshake only: echoes a challenge, nothing else
    body = _payload(_wamid(), "approve")
    signed = {"x-hub-signature-256": _sig("appsecret", body)}
    assert client.post("/api/v1/whatsapp/webhook", content=body, headers=signed).status_code == 404   # a validly signed message is still refused: not active
    follow("pharmasense")
    assert client.post("/api/v1/whatsapp/webhook", content=body, headers=signed).status_code == 200   # active: processed


def test_a_deployment_on_mock_or_munim_answers_neither(client, cfg):
    for setting in ("mock", "munim"):
        cfg(whatsapp_provider=setting)
        assert client.get("/api/v1/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "x", "hub.challenge": "C"}).status_code == 404
        assert client.post("/api/v1/whatsapp/webhook", content=b"{}").status_code == 404
