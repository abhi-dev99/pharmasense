# wassap: one WhatsApp front door, one flip switch

`https://wassap.munim.online` is a tiny router that owns the **single Meta webhook URL** and decides who receives the messages:

```
Meta  ──►  https://wassap.munim.online/webhook ──┬── mode = munim        ──►  Munim's webhook (API Gateway → munim-meta-webhook)
                                                 └── mode = pharmasense  ──►  https://pharma.munim.online/api/v1/whatsapp/webhook
```

Meta allows exactly one webhook URL per app, so a router is the only way to "flip" without editing the Meta console each time.
Neither product is modified: the router forwards the request **byte for byte** (so Meta's `X-Hub-Signature-256` still verifies at the
receiving end) over public HTTPS. It holds **no Meta secret** and no IAM access into either product.

| URL | Who | What |
|---|---|---|
| `GET/POST /webhook` | Meta | forwarded to the active backend. A refusal keeps its **status** (Meta retries on 5xx) but gets one uniform body (`rejected`), so a stranger probing it cannot tell which product is live; a backend that is down gives 502 |
| `GET /` | anyone | a **public landing page** (what the project is + a Google sign-in button). It contains no mode, hostnames, webhook URL, e-mail or timestamps: the control panel is only revealed in the browser after a successful sign-in |
| `GET /health` | anyone | liveness only: `{"status":"ok"}` |
| `GET /api/mode` | signed-in admin | the status (mode, targets, who/when last changed, webhook URL). Anonymous callers get 401, other Google accounts 403, and guessing is rate-limited |
| `POST /api/mode`, `POST /api/probe` | signed-in admin | flip the switch / check both backends without side effects |

## Who may flip it: "Sign in with Google"

There are no separate credentials. The page uses Google Identity Services; the browser sends Google's signed **ID token** and the router
verifies it itself (RS256 signature against Google's published keys, `iss`, `aud` = our OAuth client id, `exp`/`iat`, `email_verified`),
then checks the account is on the allow-list `ADMIN_EMAILS`. Unknown account → 403 and nothing changes. The router needs only the
**public** client id: there is no client secret to store.

* **MFA:** the second factor is your Google account's own 2-Step Verification (use a passkey/authenticator on that account). A Google
  ID token does not tell the router *how* the user authenticated, so the router cannot enforce MFA itself; enforce it on the Google account.
* Failed attempts are rate-limited per source address (8 per 5 minutes → 429). Every change records who and when (`/wassap/mode_changed`).
* The resting mode is `munim` (also the fallback if the parameter is missing or corrupt), so a broken switch never routes to the demo app.

### One-time Google setup (about 3 minutes)

1. Google Cloud Console → *APIs & Services* → *OAuth consent screen* (External is fine; add your Gmail as a **test user** while it is in Testing).
2. *Credentials* → *Create credentials* → *OAuth client ID* → **Web application**.
3. *Authorised JavaScript origins*: `https://wassap.munim.online`. (No redirect URI is needed.)
4. Copy the **Client ID** (`…apps.googleusercontent.com`) and set it on the router stack, together with the allowed account(s):

```bash
aws cloudformation update-stack --stack-name wassap-router --use-previous-template --capabilities CAPABILITY_IAM \
  --parameters ParameterKey=GoogleClientId,ParameterValue=<client-id> ParameterKey=AdminEmails,ParameterValue=you@gmail.com \
               ParameterKey=ArtifactBucket,UsePreviousValue=true ParameterKey=ArtifactKey,UsePreviousValue=true \
               ParameterKey=DomainName,UsePreviousValue=true ParameterKey=CertificateArn,UsePreviousValue=true \
               ParameterKey=MunimWebhookUrl,UsePreviousValue=true ParameterKey=PharmasenseWebhookUrl,UsePreviousValue=true \
               ParameterKey=ModeParameter,UsePreviousValue=true
```

Until both are set the page says so and the switch stays read-only.

## Making Pharmasense follow the switch ("armed")

Set the Pharmasense stack parameter `WhatsAppProvider=wassap` and put the demo phone number(s) in `WhatsAppAllowedNumbers` (digits with country code).
The app then reads the **same** SSM parameter the router flips (`/wassap/mode`, cached 15 s) and uses that provider for sending, for the webhook route
and for the allow-list check, so one flip moves inbound routing and outbound sending together. If the parameter is unreadable or invalid the app falls
back to `mock` (sends nothing). `GET /health` shows both: `whatsapp_provider` (what is live) and `whatsapp_setting` (`wassap`).

* **While the router is on `munim`** (its resting mode) Pharmasense's own WhatsApp alerts are *not* delivered: Munim has not implemented the
  `munim_app_message` contract, so the order is created and the alert is reported as `munim_contract_not_implemented` ("decide here on the dashboard").
  The dashboard approve/reject path works as always. Flip to `pharmasense` for the live WhatsApp demo.
* **Webhook gate:** `GET /api/v1/whatsapp/webhook` (Meta's handshake and the router's liveness probe) is answered whenever the deployment is set to
  `pharmasense` or `wassap`; it only ever echoes a challenge to the right verify token. `POST` (real messages) is processed **only while Pharmasense is
  the active provider**, otherwise 404.
* **Rollback of the arming:** the previous values are stored in SSM `/wassap/pharmasense_before` (`mock`, empty allow-list). To disarm, update the stack
  with `WhatsAppProvider=mock` and `WhatsAppAllowedNumbers=` (every other parameter `UsePreviousValue`). CloudFormation also rolls a failed update back by itself.

Keep `WhatsAppProvider=mock` for an offline demo: the oversight flow then works with no Meta number at all.

## Safety nets in the router (the number is shared with Munim's real traders)

* **Flip guard:** flipping *to Pharmasense* first sends a side-effect-free probe (a GET with a deliberately wrong verify token). Only a 200/403 answer counts as
  "accepting WhatsApp"; a 404 (webhook closed), a timeout or a 5xx refuses the flip with a 409 and nothing changes. Flipping back to Munim is never probed, so it always works.
* **Failover:** while the mode is `pharmasense`, if the request cannot be taken (404, unreachable, 5xx) the router hands the *same bytes and signature* to Munim
  instead of dropping it, and logs `FAILED OVER to munim`. A *refusal* (403, bad signature) is not an outage and is never failed over, so Munim never sees a
  request Pharmasense rejected. The switch itself is untouched; only that request is rescued.
* **Manual rollback** is always one action: the **Route to Munim** button, or `aws ssm put-parameter --name /wassap/mode --value munim --overwrite`.

## Cut-over and rollback (Meta's callback is one global setting, so it must be reversible)

Meta's webhook callback URL is per **app**, not per number. The hosted WhatsApp tooling can set it but cannot read the old value or undo a change, so
this repo ships its own reversible control: the direct-invoke admin task `meta_webhook` on `pharmasense-api` (IAM only, not reachable over HTTP; the app
secret, verify token and token stay inside AWS and are never returned).

```bash
# read the current callback + fields
aws lambda invoke --function-name pharmasense-api --cli-binary-format raw-in-base64-out \
  --payload '{"task":"meta_webhook","op":"get","app_id":"1785123875969436"}' /dev/stdout
# point Meta at the router
... --payload '{"task":"meta_webhook","op":"set","app_id":"1785123875969436","callback_url":"https://wassap.munim.online/webhook"}'
# ROLL BACK to Munim's own webhook (Meta verifies the handshake live before it saves)
... --payload '{"task":"meta_webhook","op":"set","app_id":"1785123875969436","callback_url":"https://a0dsr3hjkb.execute-api.ap-south-1.amazonaws.com/prod/webhook"}'
# what kind of token do we hold (type / expiry / scopes, never the token)
... --payload '{"task":"meta_webhook","op":"token","app_id":"1785123875969436"}'
```

* The pre-swap configuration is stored in SSM as `/wassap/meta_callback_before` (callback + the 10 subscribed fields); `set` without `fields` keeps the current fields.
* The restore path was proven **before** the swap (a no-op `set` to the unchanged callback, accepted by Meta), and the swap was run with an automatic rollback if the post-swap checks failed.
* While the router is in `munim` mode, Munim's webhook receives exactly what Meta sends (same bytes and signature header) via one extra hop. If the router itself ever misbehaves, the rollback above removes it from the path entirely.
* Token: `META_WHATSAPP_TOKEN` is a **system-user** token (never expires, scopes `whatsapp_business_management` + `whatsapp_business_messaging`); the secrets were copied
  from Munim's webhook Lambda environment into Pharmasense's own secret (same Meta app and number), inside AWS.

Checklist: router answers `/api/mode` in `munim` mode, the handshake through it echoes the challenge, "Check both backends" on the control page, then flip and send a test message.

## Operations

* Logs: `/aws/lambda/wassap-router`. Read the mode: `aws ssm get-parameter --name /wassap/mode`. Force the safe mode: `aws ssm put-parameter --name /wassap/mode --value munim --overwrite`.
* Update the router code: `./aws/wassap/package.sh`, upload `aws/build/wassap-router.zip`, `aws lambda update-function-code --function-name wassap-router …`.
* Tests: `tests/test_wassap_router.py` signs real RS256 test tokens with a throw-away key and a fake JWKS (no network, no AWS).
