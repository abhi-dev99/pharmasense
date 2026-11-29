"""
wassap router - ONE public WhatsApp front door with a flip switch.

    GET|POST /webhook   Meta's webhook for the shared WhatsApp app. Forwarded BYTE FOR BYTE (so the HMAC Meta computed still
                        verifies at the backend) to whichever backend the switch selects.
    GET  /              control page
    GET  /api/mode      current mode (public, read-only)
    POST /api/mode      {"mode": "munim" | "pharmasense"}      Authorization: Bearer <Google ID token>
    POST /api/probe     are both backends reachable?           Authorization: Bearer <Google ID token>
    GET  /health

Design choices:
  * Plain HTTPS forwarding to each backend's public webhook URL. No IAM access into either product: Munim's Lambda is not
    touched, and a compromised router cannot invoke anything of Munim's.
  * The mode lives in ONE SSM parameter (default "munim": exactly today's behaviour). Pharmasense can follow the same parameter
    (WHATSAPP_PROVIDER=wassap), so a single flip moves inbound routing AND Pharmasense's own sending together.
  * Reading the mode is public; changing it needs "Sign in with Google": the router verifies the Google ID token itself (RS256
    signature against Google's published keys, issuer, audience = our client id, expiry, verified email) and the account must be on
    the ADMIN_EMAILS allow-list. No separate credentials exist. Google's own 2-Step Verification is the second factor.
  * Any unexpected state (missing/corrupt parameter) falls back to "munim", the existing production behaviour.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import time
import urllib.error
import urllib.request
from collections import defaultdict, deque

logger = logging.getLogger()
logger.setLevel(logging.INFO)

MODES = ("munim", "pharmasense")
DEFAULT_MODE = "munim"
MODE_PARAM = os.environ.get("MODE_PARAM", "/wassap/mode")
CHANGED_PARAM = os.environ.get("CHANGED_PARAM", "/wassap/mode_changed")
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
ADMIN_EMAILS = {e.strip().lower() for e in os.environ.get("ADMIN_EMAILS", "").split(",") if e.strip()}
GOOGLE_ISSUERS = ("https://accounts.google.com", "accounts.google.com")
GOOGLE_JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
JWKS_TTL = 3600.0
CLOCK_SKEW = 60
_CLIENT_ID_OK = re.compile(r"^[A-Za-z0-9._-]+$")
PUBLIC_HOST = os.environ.get("PUBLIC_HOST", "wassap.munim.online")
TARGETS = {
    "munim": os.environ.get("MUNIM_WEBHOOK_URL", ""),
    "pharmasense": os.environ.get("PHARMASENSE_WEBHOOK_URL", ""),
}
FORWARD_TIMEOUT = float(os.environ.get("FORWARD_TIMEOUT", "20"))
FORWARDED_HEADERS = ("content-type", "x-hub-signature-256", "x-hub-signature", "user-agent")
MODE_TTL = 10.0
MAX_FAILURES, LOCKOUT_SECONDS = 8, 300

_clients: dict = {}
_cache: dict = {"mode": None, "at": 0.0, "jwks": None, "jwks_at": 0.0}
_failures: dict[str, deque] = defaultdict(deque)


# ---------------------------------------------------------------------- AWS plumbing (injectable for tests)
def _ssm():
    if "ssm" not in _clients:
        import boto3
        _clients["ssm"] = boto3.client("ssm")
    return _clients["ssm"]


def configure(*, ssm=None) -> None:
    """Inject clients and reset caches (tests)."""
    _clients.clear()
    if ssm is not None:
        _clients["ssm"] = ssm
    _cache.update(mode=None, at=0.0, jwks=None, jwks_at=0.0)
    _failures.clear()


def _urlopen(req, timeout):                       # indirection so tests can capture outbound requests
    return urllib.request.urlopen(req, timeout=timeout)


# ---------------------------------------------------------------------- the switch
def get_mode() -> str:
    now = time.time()
    if _cache["mode"] and now - _cache["at"] < MODE_TTL:
        return _cache["mode"]
    mode = DEFAULT_MODE
    try:
        value = _ssm().get_parameter(Name=MODE_PARAM)["Parameter"]["Value"]
        mode = value if value in MODES else DEFAULT_MODE          # corrupt value -> existing behaviour
    except Exception as exc:
        if exc.__class__.__name__ == "ParameterNotFound":
            try:                                                   # first run: create it with the safe default
                _ssm().put_parameter(Name=MODE_PARAM, Value=DEFAULT_MODE, Type="String", Overwrite=False,
                                     Description="wassap router: which backend receives WhatsApp (munim | pharmasense)")
            except Exception:
                logger.exception("could not create the mode parameter")
        else:
            logger.exception("could not read the mode parameter; using the default")
    _cache.update(mode=mode, at=now)
    return mode


def get_changed() -> dict | None:
    try:
        return json.loads(_ssm().get_parameter(Name=CHANGED_PARAM)["Parameter"]["Value"])
    except Exception:
        return None


def set_mode(new_mode: str, who: str) -> dict:
    old = get_mode()
    _ssm().put_parameter(Name=MODE_PARAM, Value=new_mode, Type="String", Overwrite=True)
    meta = {"from": old, "to": new_mode, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "by": who}
    try:
        _ssm().put_parameter(Name=CHANGED_PARAM, Value=json.dumps(meta), Type="String", Overwrite=True)
    except Exception:
        logger.exception("could not record the change metadata")
    _cache.update(mode=new_mode, at=time.time())
    logger.warning("MODE FLIPPED %s -> %s by %s", old, new_mode, who)          # audit trail in CloudWatch
    return meta


# ---------------------------------------------------------------------- auth: Sign in with Google
_SHA256_DIGESTINFO = bytes.fromhex("3031300d060960864801650304020105000420")


def _b64d(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _rs256_valid(signing_input: bytes, signature: bytes, n_b64: str, e_b64: str) -> bool:
    """RSASSA-PKCS1-v1_5 / SHA-256 verification with the standard library (a public-key check: no secret is involved)."""
    n, e = int.from_bytes(_b64d(n_b64), "big"), int.from_bytes(_b64d(e_b64), "big")
    k = (n.bit_length() + 7) // 8
    t = _SHA256_DIGESTINFO + hashlib.sha256(signing_input).digest()
    if len(signature) != k or k < len(t) + 11:
        return False
    recovered = pow(int.from_bytes(signature, "big"), e, n).to_bytes(k, "big")
    expected = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    return hmac.compare_digest(recovered, expected)


def _google_keys(force: bool = False) -> dict:
    now = time.time()
    if force or not _cache["jwks"] or now - _cache["jwks_at"] > JWKS_TTL:
        with _urlopen(urllib.request.Request(GOOGLE_JWKS_URL), 8) as r:
            _cache["jwks"] = {k["kid"]: k for k in json.loads(r.read())["keys"] if k.get("kty") == "RSA"}
        _cache["jwks_at"] = now
    return _cache["jwks"]


def verify_google_token(token: str) -> dict | None:
    """Claims of a valid Google ID token for OUR client id, else None. Only RS256 is accepted (no alg confusion, no 'none')."""
    if not (GOOGLE_CLIENT_ID and _CLIENT_ID_OK.match(GOOGLE_CLIENT_ID)):
        return None
    try:
        head_b64, body_b64, sig_b64 = token.split(".")
        head = json.loads(_b64d(head_b64))
        if head.get("alg") != "RS256" or not head.get("kid"):
            return None
        key = _google_keys().get(head["kid"]) or _google_keys(force=True).get(head["kid"])     # keys rotate: refresh once on a miss
        if not key or not _rs256_valid(f"{head_b64}.{body_b64}".encode(), _b64d(sig_b64), key["n"], key["e"]):
            return None
        claims = json.loads(_b64d(body_b64))
        now = time.time()
        if claims.get("iss") not in GOOGLE_ISSUERS or claims.get("aud") != GOOGLE_CLIENT_ID:
            return None
        if int(claims.get("exp", 0)) < now - CLOCK_SKEW or int(claims.get("iat", 0)) > now + CLOCK_SKEW:
            return None
        if claims.get("email_verified") not in (True, "true") or not claims.get("email"):
            return None
        return claims
    except Exception:
        logger.warning("could not verify a Google token", exc_info=True)
        return None


def _authorised(event: dict, ip: str) -> tuple[bool, int, str, str | None]:
    """(ok, http status, message, email). 401 = not a valid Google sign-in; 403 = valid Google account that is not allowed."""
    q, now = _failures[ip], time.time()
    while q and now - q[0] > LOCKOUT_SECONDS:
        q.popleft()
    if not GOOGLE_CLIENT_ID:
        return False, 503, "Google sign-in is not configured for this deployment yet.", None
    if len(q) >= MAX_FAILURES:
        return False, 429, "Too many failed attempts. Try again in a few minutes.", None
    header = (event.get("headers") or {}).get("authorization", "")
    claims = verify_google_token(header[7:]) if header.lower().startswith("bearer ") else None
    if claims is None:
        q.append(now)
        return False, 401, "Sign in with Google to use the switch.", None
    email = claims["email"].lower()
    if email not in ADMIN_EMAILS:
        q.append(now)
        logger.warning("refused: %s is not an allowed admin", email)
        return False, 403, f"{email} is not allowed to change the switch.", email
    q.clear()
    return True, 200, "", email


# ---------------------------------------------------------------------- forwarding
def _raw_body(event: dict) -> bytes:
    body = event.get("body") or ""
    return base64.b64decode(body) if event.get("isBase64Encoded") else body.encode("utf-8")


def forward(event: dict, target_url: str, method: str) -> dict:
    """Send the request to the backend unchanged (method, query string, raw body, signature headers) and relay its answer."""
    headers = {k: v for k, v in (event.get("headers") or {}).items() if k.lower() in FORWARDED_HEADERS}
    qs = event.get("rawQueryString") or ""
    url = target_url + ("?" + qs if qs else "")
    data = _raw_body(event) if method == "POST" else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _urlopen(req, FORWARD_TIMEOUT) as r:
            status, body, ctype = r.status, r.read(), r.headers.get("Content-Type", "text/plain")
    except urllib.error.HTTPError as e:
        # The backend refused (e.g. 403 bad verify token / signature). Relay the STATUS faithfully (Meta retries on 5xx), but with one uniform
        # body: each product words its refusal differently, so relaying it would tell a stranger which product is currently live.
        return {"statusCode": e.code, "headers": {"content-type": "text/plain", "cache-control": "no-store"}, "body": "rejected", "isBase64Encoded": False}
    except Exception:
        logger.exception("backend unreachable")
        return _json(502, {"error": "backend unreachable"})  # Meta retries a non-2xx
    if status >= 400:                                         # a 4xx/5xx that urllib did not raise (rare): same uniform wording
        return {"statusCode": status, "headers": {"content-type": "text/plain", "cache-control": "no-store"}, "body": "rejected", "isBase64Encoded": False}
    return {"statusCode": status, "headers": {"content-type": ctype}, "body": body.decode("utf-8", "replace"), "isBase64Encoded": False}


# ---------------------------------------------------------------------- responses
def _json(status: int, payload: dict) -> dict:
    return {"statusCode": status, "headers": {"content-type": "application/json", "cache-control": "no-store"}, "body": json.dumps(payload), "isBase64Encoded": False}


def _page() -> dict:
    cid = GOOGLE_CLIENT_ID if _CLIENT_ID_OK.match(GOOGLE_CLIENT_ID or "-") and GOOGLE_CLIENT_ID else ""
    html = PAGE.replace("__GOOGLE_CLIENT_ID__", cid)
    return {"statusCode": 200, "isBase64Encoded": False, "body": html, "headers": {
        "content-type": "text/html; charset=utf-8", "cache-control": "no-store", "x-frame-options": "DENY", "x-content-type-options": "nosniff",
        "referrer-policy": "no-referrer",
        "content-security-policy": "default-src 'none'; script-src 'unsafe-inline' https://accounts.google.com/gsi/client; "
                                   "style-src 'unsafe-inline' https://accounts.google.com/gsi/style; frame-src https://accounts.google.com/gsi/; "
                                   "connect-src 'self' https://accounts.google.com/gsi/; img-src https://*.googleusercontent.com data:; base-uri 'none'; form-action 'none'"}}


def name_of(mode: str) -> str:
    return "Munim" if mode == "munim" else "Pharmasense"


def status_payload() -> dict:
    return {"mode": get_mode(), "modes": list(MODES), "changed": get_changed(), "webhook": f"https://{PUBLIC_HOST}/webhook",
            "auth": "google" if GOOGLE_CLIENT_ID else "not_configured",
            "targets": {k: (v.split("//", 1)[-1].split("/", 1)[0] if v else None) for k, v in TARGETS.items()}}


def _probe_one(url: str) -> dict:
    """Side-effect-free reachability check: a GET with a deliberately WRONG verify token. An open webhook answers 403; 404 = its webhook is closed."""
    if not url:
        return {"reachable": False, "open": False, "detail": "no URL configured"}
    req = urllib.request.Request(url + "?hub.mode=subscribe&hub.verify_token=wassap-probe&hub.challenge=probe", method="GET")
    try:
        with _urlopen(req, 8) as r:
            code = r.status
    except urllib.error.HTTPError as e:
        code = e.code
    except Exception as exc:
        return {"reachable": False, "open": False, "detail": exc.__class__.__name__}
    return {"reachable": True, "status": code, "open": code in (200, 403),
            "detail": {403: "webhook is up and rejected the wrong verify token (expected)", 404: "reachable, but its WhatsApp webhook is closed"}.get(code, f"HTTP {code}")}


def probe() -> dict:
    return {name: _probe_one(url) for name, url in TARGETS.items()}


def _unavailable(res: dict) -> bool:
    """A backend that cannot take the message at all (closed webhook, unreachable, erroring), as opposed to one that refused it (403)."""
    return res["statusCode"] == 404 or res["statusCode"] >= 500


# ---------------------------------------------------------------------- entry point
def handler(event, context):
    http = (event.get("requestContext") or {}).get("http") or {}
    method = (http.get("method") or "GET").upper()
    path = (event.get("rawPath") or http.get("path") or "/").rstrip("/") or "/"
    ip = http.get("sourceIp") or "?"

    if path == "/webhook":
        if method not in ("GET", "POST"):
            return _json(405, {"error": "method not allowed"})
        mode = get_mode()
        target = TARGETS.get(mode)
        if not target:
            return _json(503, {"error": f"no webhook URL configured for {mode}"})
        res = forward(event, target, method)
        logger.info("webhook %s -> %s: %s", method, mode, res["statusCode"])           # shape only, never content
        if mode != "munim" and _unavailable(res) and TARGETS.get("munim"):
            # FAIL SAFE: the shared number also serves Munim's real traders. If the demo backend is down, closed or erroring, hand the same
            # request to Munim (the resting default) instead of dropping it. The switch itself stays where it is; flipping back is one click.
            res = forward(event, TARGETS["munim"], method)
            logger.warning("webhook %s -> %s unavailable; FAILED OVER to munim: %s", method, mode, res["statusCode"])
        return res
    if path == "/" and method == "GET":
        return _page()
    if path == "/health" and method == "GET":
        return _json(200, {"status": "ok"})                                     # liveness only: never the mode or the targets
    if path == "/api/mode" and method == "GET":
        ok, code, msg, _ = _authorised(event, ip)                                # the status (mode, targets, who/when) is for the admin only
        return _json(200, status_payload()) if ok else _json(code, {"error": msg})
    if path == "/api/mode" and method == "POST":
        ok, code, msg, email = _authorised(event, ip)
        if not ok:
            return _json(code, {"error": msg})
        try:
            wanted = json.loads(_raw_body(event) or b"{}").get("mode")
        except (ValueError, AttributeError):
            wanted = None
        if wanted not in MODES:
            return _json(400, {"error": f"mode must be one of {', '.join(MODES)}"})
        if wanted != "munim" and wanted != get_mode():
            live = _probe_one(TARGETS.get(wanted, ""))                       # never switch the shared number to a backend that cannot take it
            if not live["open"]:
                return _json(409, {"error": f"{name_of(wanted)} is not accepting WhatsApp right now ({live['detail']}). Nothing was changed."})
        meta = set_mode(wanted, email) if wanted != get_mode() else {"from": wanted, "to": wanted, "at": None, "by": None}
        return _json(200, {**status_payload(), "result": meta})
    if path == "/api/probe" and method == "POST":
        ok, code, msg, _ = _authorised(event, ip)
        return _json(200, {"probe": probe()}) if ok else _json(code, {"error": msg})
    return _json(404, {"error": "not found"})


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>wassap</title><meta name="robots" content="noindex,nofollow">
<style>
:root{--bg:#fafaf9;--fg:#141414;--mut:#6b6b6b;--card:#fff;--line:#e7e5e4;--ok:#047857;--accent:#141414;--tint:#f0efed}
@media (prefers-color-scheme:dark){:root{--bg:#0d0d0d;--fg:#f3f3f2;--mut:#9b9b9b;--card:#171717;--line:#272727;--ok:#34d399;--accent:#f3f3f2;--tint:#1e1e1e}}
[hidden]{display:none!important}*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.55 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
main{max-width:440px;margin:0 auto;padding:96px 20px 40px}
.logo{display:inline-flex;align-items:center;gap:10px;font-weight:700;font-size:20px;letter-spacing:-.01em}
.dot{width:12px;height:12px;border-radius:50%;background:var(--ok);box-shadow:0 0 0 5px var(--tint)}
p.lead{color:var(--mut);margin:14px 0 28px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px}
.mode{font-size:34px;font-weight:700;letter-spacing:-.02em}.badge{display:inline-block;font-size:12px;padding:2px 10px;border-radius:99px;border:1px solid var(--line);color:var(--mut);margin-left:8px;vertical-align:middle}
.row{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:14px}
button{font:inherit;font-weight:600;border-radius:10px;border:1px solid var(--accent);padding:13px 10px;cursor:pointer;background:var(--accent);color:var(--bg)}
button.alt{background:transparent;color:var(--fg)}button[disabled]{opacity:.45;cursor:default}
code{font-family:ui-monospace,Menlo,monospace;font-size:13px;word-break:break-all}.mut{color:var(--mut);font-size:14px}
#msg,#gate-msg{min-height:22px;font-size:14px;margin:10px 0 0}.ok{color:var(--ok)}.bad{color:#dc2626}
.top{display:flex;justify-content:space-between;align-items:center;gap:12px}.link{background:none;border:0;color:var(--mut);padding:4px 0;font-weight:500;text-decoration:underline}
footer{margin-top:36px;color:var(--mut);font-size:13px}
@media(max-width:560px){.row{grid-template-columns:1fr}}
</style></head><body><main>
<div class="logo"><span class="dot"></span>wassap</div>
<p class="lead">WhatsApp routing for Munim and Pharmasense.</p>

<section class="card" id="gate">
<div id="signin"></div><p id="gate-msg" class="mut"></p>
</section>

<section class="card" id="panel" hidden>
<div class="top"><div class="mut" id="who"></div><button class="link" id="signout">Sign out</button></div>
<div class="mut" style="margin-top:14px">Currently routing to</div>
<div><span class="mode" id="mode">…</span><span class="badge" id="when"></span></div>
<p class="mut" id="targets" style="margin:6px 0 0"></p>
<div class="row"><button id="b-munim" disabled>Route to Munim</button><button id="b-pharmasense" class="alt" disabled>Route to Pharmasense</button></div>
<p id="msg"></p><button id="probe" class="alt" style="width:100%">Check both backends</button>
<div class="mut" style="margin-top:18px">Webhook URL registered with Meta</div><code id="hook"></code>
</section>
<footer>Owner access only.</footer>

<script src="https://accounts.google.com/gsi/client" async defer onload="initGsi()"></script>
<script>
const CLIENT_ID="__GOOGLE_CLIENT_ID__";
const $=id=>document.getElementById(id);let idToken=null,timer=null;
const name=m=>m==='munim'?'Munim':'Pharmasense';
const msg=(t,c)=>{$('msg').textContent=t||'';$('msg').className=c||'';};
function claims(t){try{return JSON.parse(atob(t.split('.')[1].replace(/-/g,'+').replace(/_/g,'/')));}catch(e){return null;}}
function view(authed){$('gate').hidden=authed;$('panel').hidden=!authed;}
function paint(s){$('mode').textContent=name(s.mode);$('hook').textContent=s.webhook||'';
 $('when').textContent=s.changed&&s.changed.at?('changed '+s.changed.at.replace('T',' ').replace('Z',' UTC')+(s.changed.by?' by '+s.changed.by:'')):'';
 $('targets').textContent='Munim → '+(s.targets.munim||'not set')+'   ·   Pharmasense → '+(s.targets.pharmasense||'not set');
 for(const m of ['munim','pharmasense'])$('b-'+m).disabled=s.mode===m;}
function signOut(why){idToken=null;clearInterval(timer);timer=null;view(false);$('gate-msg').textContent=why||'';$('gate-msg').className=why?'bad':'mut';
 $('mode').textContent='…';$('targets').textContent='';$('hook').textContent='';$('when').textContent='';msg('');
 try{google.accounts.id.disableAutoSelect();}catch(e){}}
async function api(path,opts){const r=await fetch(path,{...(opts||{}),headers:{...((opts&&opts.headers)||{}),authorization:'Bearer '+idToken}});
 if(r.status===401)signOut('Your Google sign-in expired. Please sign in again.');return r;}
async function load(){if(!idToken)return;
 try{const r=await api('/api/mode');
  if(r.status===401)return;
  if(!r.ok){const j=await r.json().catch(()=>({}));signOut(j.error||'Could not open the control panel.');return;}
  paint(await r.json());view(true);}catch(e){msg('Could not load status.','bad');}}
function initGsi(){
 if(!CLIENT_ID){$('signin').textContent='Owner sign-in is not set up yet.';$('signin').className='mut';return;}
 google.accounts.id.initialize({client_id:CLIENT_ID,callback:async resp=>{idToken=resp.credential;const c=claims(idToken);$('who').textContent=c&&c.email?'Signed in as '+c.email:'';
  $('gate-msg').textContent='';await load();if(idToken&&!timer)timer=setInterval(load,15000);}});
 google.accounts.id.renderButton($('signin'),{theme:'outline',size:'large',text:'signin_with',shape:'rectangular'});}
$('signout').onclick=()=>signOut('');
for(const m of ['munim','pharmasense'])$('b-'+m).onclick=async()=>{
 if(!confirm('Route ALL WhatsApp messages to '+name(m)+'?'))return;
 msg('Switching…');const r=await api('/api/mode',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({mode:m})});
 if(r.status===401)return;const j=await r.json();
 if(r.ok){paint(j);msg('Now routing to '+name(m)+'.','ok');}else{msg(j.error||'Failed','bad');}};
$('probe').onclick=async()=>{msg('Checking…');const r=await api('/api/probe',{method:'POST'});if(r.status===401)return;const j=await r.json();
 if(!r.ok){msg(j.error,'bad');return;}
 msg(Object.entries(j.probe).map(([k,v])=>k+': '+v.detail).join('   |   '),'ok');};
</script></main></body></html>"""
