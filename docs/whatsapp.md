# WhatsApp: one switch, two implementations

Pharmasense sends purchase-order alerts to a pharmacist's WhatsApp and lets them **approve or reject by replying**
(`approve`, `reject`, `approve all`, or a 👍 / ❌ reaction). Which WhatsApp stack does the sending is a **single setting**:

| `WHATSAPP_PROVIDER` | What it does | Needs |
|---|---|---|
| `mock` (default) | Logs the message, never touches the network. Tests, local dev, offline demos. | nothing |
| `pharmasense` | Pharmasense's **own** Meta WhatsApp Cloud API app + number. Meta calls `POST /api/v1/whatsapp/webhook`. | a Meta app (free test number is enough) |
| `munim` | Delegates to **Munim's** WhatsApp Lambda (`munim-meta-webhook`). Replies are forwarded to `POST /api/v1/whatsapp/relay`. | Munim to expose the contract below (see "Status") |
| `wassap` | **Follows the router's flip switch** at `wassap.munim.online` (reads the SSM parameter it flips: `munim` or `pharmasense`; anything else → `mock`). | the router stack, see [`wassap.md`](wassap.md) |

On AWS the switch is the stack parameter `WhatsAppProvider`; locally it is the `WHATSAPP_PROVIDER` environment variable.
Nothing else in the code changes: orders, approvals and the dashboard only see the provider-agnostic types in `backend/whatsapp/base.py`.

```bash
# flip to Munim (also grants this stack permission to invoke Munim's Lambda; nothing more)
aws cloudformation update-stack --stack-name pharmasense --use-previous-template \
  --capabilities CAPABILITY_IAM \
  --parameters ParameterKey=WhatsAppProvider,ParameterValue=munim \
               ParameterKey=WhatsAppAllowedNumbers,UsePreviousValue=true ... (every other parameter: UsePreviousValue=true)
```

## Status (read this)

* `mock` and `pharmasense` are implemented and tested (`tests/test_whatsapp.py`, 25+ cases, including webhook signatures and the authorisation rules below).
* `pharmasense` is **ready but needs Meta credentials** you create (below). The live AWS deployment runs `mock` until you add them.
* `munim` is implemented **on the Pharmasense side only**. This repo does not modify Munim. Munim's webhook currently answers unknown
  events with HTTP-shaped `405`, so the adapter reports `munim_contract_not_implemented` instead of pretending a message was sent.
  It starts working the day Munim adds the two small hooks in "Munim-side patch".

## Why Pharmasense cannot just add a second webhook to Munim's number

Meta allows **one webhook URL per app**. Whoever owns the app/number owns the inbound channel. Two options exist, and this repo supports both:

1. Pharmasense uses **its own** Meta app (`pharmasense` mode): independent, no coupling to Munim.
2. Pharmasense shares **Munim's** app (`munim` mode): one WhatsApp implementation to maintain, but Munim's webhook has to route Pharmasense replies.

(Munim's older AWS End User Messaging → SNS path was never delivering events, per Munim's own `aws/meta-webhook.md`; its live ingress is the direct Meta webhook Lambda.)

## Security rules (enforced in code, covered by tests)

* **Allow-list, fail closed.** Real providers send only to numbers in `WHATSAPP_ALLOWED_NUMBERS`. Empty list = nothing is sent.
* **Signed inbound, fail closed.** Meta webhook: `X-Hub-Signature-256` HMAC with the app secret; an *empty* secret rejects everything (an empty secret would make signatures forgeable). Relay: `X-Pharmasense-Signature` HMAC with `RELAY_SHARED_SECRET`.
* **A reply can only act on an alert that was sent to the same number.** Knowing an order id or a message id is not enough.
* **Exactly-once.** Meta re-delivers webhooks it did not get a fast 200 for; each inbound message id is recorded and acted on once.
* **Compare-and-set.** A late WhatsApp reply cannot flip an order that was already decided on the dashboard.
* **Prices and names come from the database**, never from the client.
* **24-hour window.** WhatsApp lets a business write first only within 24 h of the person's last message (or with an approved template). Send "hi" to the number before a demo. A refused send is surfaced on the order ("WhatsApp could not deliver… decide here on the dashboard") and the dashboard approval still works.

## Setting up `pharmasense` mode (own Meta app)

1. <https://developers.facebook.com> → create an app → add the **WhatsApp** product. Use the free test number, add your phone as a recipient.
2. Note the **Phone number ID**, a **token**, and the **App secret** (App settings → Basic).
3. Put them in the deployment's secret (never in code, never in stack parameters):
   ```bash
   aws secretsmanager put-secret-value --secret-id pharmasense/app --secret-string '{
     "JWT_SECRET": "<keep existing>", "DEMO_PASSWORD": "<keep existing>", "RELAY_SHARED_SECRET": "<keep existing>",
     "META_VERIFY_TOKEN": "<keep existing>", "META_PHONE_NUMBER_ID": "...", "META_WHATSAPP_TOKEN": "...", "META_APP_SECRET": "..."}'
   ```
   (`get-secret-value` first and edit the JSON; `put-secret-value` replaces the whole document.)
4. Meta console → WhatsApp → Configuration → Webhook: Callback URL = stack output **WebhookUrl**, Verify token = `META_VERIFY_TOKEN`, subscribe to **messages**.
5. Set stack parameters `WhatsAppProvider=pharmasense` and `WhatsAppAllowedNumbers=<your number, digits only>`. Cold-start picks up the new secret (or update any function setting to force it).
6. From your phone send "hi" to the test number, then create an order in **WhatsApp Oversight** mode and reply `approve`.

## The `munim` contract

**Outbound** — Pharmasense invokes the function (IAM, direct invoke, same pattern Munim's other Lambdas use):

```json
{"munim_app_message": {"app": "pharmasense", "to": "919999900001", "text": "…", "ref": "1A2B3C4D"}}
```
expected reply: `{"ok": true, "reason": null, "wamid": "wamid.HBg…"}`; on failure `{"ok": false, "reason": "outside_window" | "undeliverable" | "rate_limited" | "not_registered"}`.

**Inbound** — Munim forwards a Pharmasense reply to `POST <RelayUrl>` with header `X-Pharmasense-Signature: sha256=<hex HMAC-SHA256(body, RELAY_SHARED_SECRET)>`:

```json
{"wamid": "wamid.HBg…", "from": "919999900001", "text": "approve", "reply_to": "<wamid of our alert>"}
{"wamid": "wamid.HBg…", "from": "919999900001", "reaction": {"emoji": "👍", "message_id": "<wamid of our alert>"}}
```

### Munim-side patch (NOT applied; for later)

In `aws/lambdas/meta_webhook/index.py`, additive and off by default:

1. A direct-invoke event next to `munim_nudge` / `munim_agent_message`:
   ```python
   if isinstance(event.get("munim_app_message"), dict):
       return _app_message(event["munim_app_message"])
   ```
   `_app_message` must: send only to numbers registered for that app (Munim's own "fail closed" rule, e.g. a `munim-app-recipients` table), call `_graph_post_messages`, **return the `wamid`** from Graph's response (`_graph_post_messages` currently returns only `(ok, reason)`), and record `wamid → {app, ref}`.
2. A routing branch at the top of `_route_message`, before the conversation/onboarding flow, so a pharmacist's `approve` never starts Munim's language-menu onboarding:
   ```python
   app = _app_for_reply(sender, message)      # context.id or reaction.message_id found in the wamid map, or sender registered for an app
   if app:
       _forward_to_app(app, sender, message_id, message)   # signed POST to the app's relay URL (or async Lambda invoke, like AGENT_BRIDGE_FUNCTION)
       return
   ```
   This is the same shape as Munim's existing month-close approval loop (`_APPROVAL_COMMAND` → `munim-agent-bridge`).
3. Config: `APP_RELAYS = {"pharmasense": {"url": "...", "secret": "..."}}` via environment/Secrets Manager.

Until that lands, `munim` mode is safe to select: it fails visibly and the dashboard approval path keeps working.
