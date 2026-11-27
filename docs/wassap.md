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
| `GET/POST /webhook` | Meta | forwarded to the active backend; the backend's answer (including a 403 on a bad verify token) is relayed unchanged; a backend that is down gives 502 so Meta retries |
| `GET /` | anyone | control page: current mode, when/who changed it, a Google sign-in button, the two flip buttons |
| `GET /api/mode` | anyone | read-only status (hosts only, never URLs with secrets) |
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

## Making Pharmasense follow the switch

Set the Pharmasense stack parameter `WhatsAppProvider=wassap`. The app then reads the **same** SSM parameter the router flips
(`/wassap/mode`, cached 15 s) and uses that provider for sending, for the webhook route and for the allow-list check, so one flip moves
inbound routing and outbound sending together. If the parameter is unreadable or invalid the app falls back to `mock` (sends nothing).
`GET /health` shows both: `whatsapp_provider` (what is live) and `whatsapp_setting` (`wassap`).

Keep `WhatsAppProvider=mock` for an offline demo: the oversight flow then works with no Meta number at all.

## Cut-over checklist (the router never touches Meta for you)

1. Router deployed, `https://wassap.munim.online/api/mode` answers, mode is `munim`.
2. In Meta → WhatsApp → Configuration → Webhook set the callback to `https://wassap.munim.online/webhook` and the verify token Munim already uses
   (the router forwards the handshake to the active backend, so the active backend's own token is the one that must match).
3. Use "Check both backends" on the control page; flip; send a test message.

Re-pointing Meta's webhook is the one step this repo cannot (and should not) do for you.

## Operations

* Logs: `/aws/lambda/wassap-router`. Read the mode: `aws ssm get-parameter --name /wassap/mode`. Force the safe mode: `aws ssm put-parameter --name /wassap/mode --value munim --overwrite`.
* Update the router code: `./aws/wassap/package.sh`, upload `aws/build/wassap-router.zip`, `aws lambda update-function-code --function-name wassap-router …`.
* Tests: `tests/test_wassap_router.py` signs real RS256 test tokens with a throw-away key and a fake JWKS (no network, no AWS).
