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
    except urllib.error.HTTPError as e:                     # the backend answered (e.g. 403 bad signature): relay it faithfully
        status, body, ctype = e.code, e.read(), e.headers.get("Content-Type", "text/plain") if e.headers else "text/plain"
    except Exception:
        logger.exception("backend unreachable")
        return _json(502, {"error": "backend unreachable"})  # Meta retries a non-2xx
    return {"statusCode": status, "headers": {"content-type": ctype}, "body": body.decode("utf-8", "replace"), "isBase64Encoded": False}


# ---------------------------------------------------------------------- responses
def _json(status: int, payload: dict) -> dict:
    return {"statusCode": status, "headers": {"content-type": "application/json", "cache-control": "no-store"}, "body": json.dumps(payload), "isBase64Encoded": False}


def _page() -> dict:
    cid = GOOGLE_CLIENT_ID if _CLIENT_ID_OK.match(GOOGLE_CLIENT_ID or "-") and GOOGLE_CLIENT_ID else ""
    html = PAGE.replace("__HOST__", PUBLIC_HOST).replace("__GOOGLE_CLIENT_ID__", cid)
    return {"statusCode": 200, "isBase64Encoded": False, "body": html, "headers": {
        "content-type": "text/html; charset=utf-8", "cache-control": "no-store", "x-frame-options": "DENY", "x-content-type-options": "nosniff",
        "referrer-policy": "no-referrer",
        "content-security-policy": "default-src 'none'; script-src 'unsafe-inline' https://accounts.google.com/gsi/client; "
                                   "style-src 'unsafe-inline' https://accounts.google.com/gsi/style; frame-src https://accounts.google.com/gsi/; "
                                   "connect-src 'self' https://accounts.google.com/gsi/; img-src https://*.googleusercontent.com data:; base-uri 'none'; form-action 'none'"}}


def status_payload() -> dict:
    return {"mode": get_mode(), "modes": list(MODES), "changed": get_changed(), "webhook": f"https://{PUBLIC_HOST}/webhook",
            "auth": "google" if GOOGLE_CLIENT_ID else "not_configured",
            "targets": {k: (v.split("//", 1)[-1].split("/", 1)[0] if v else None) for k, v in TARGETS.items()}}


def probe() -> dict:
    """Side-effect-free reachability check: a deliberately WRONG verify token. A reachable webhook answers 403 (or 404 if closed)."""
    out = {}
    for name, url in TARGETS.items():
        if not url:
            out[name] = {"reachable": False, "detail": "no URL configured"}
            continue
        req = urllib.request.Request(url + "?hub.mode=subscribe&hub.verify_token=wassap-probe&hub.challenge=probe", method="GET")
        try:
            with _urlopen(req, 8) as r:
                code = r.status
        except urllib.error.HTTPError as e:
            code = e.code
        except Exception as exc:
            out[name] = {"reachable": False, "detail": exc.__class__.__name__}
            continue
        out[name] = {"reachable": True, "status": code,
                     "detail": {403: "webhook is up and rejected the wrong verify token (expected)", 404: "reachable, but its WhatsApp webhook is closed"}.get(code, f"HTTP {code}")}
    return out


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
        return res
    if path == "/" and method == "GET":
        return _page()
    if path == "/health" and method == "GET":
        return _json(200, {"status": "ok", "mode": get_mode()})
    if path == "/api/mode" and method == "GET":
        return _json(200, status_payload())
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
        meta = set_mode(wanted, email) if wanted != get_mode() else {"from": wanted, "to": wanted, "at": None, "by": None}
        return _json(200, {**status_payload(), "result": meta})
    if path == "/api/probe" and method == "POST":
        ok, code, msg, _ = _authorised(event, ip)
        return _json(200, {"probe": probe()}) if ok else _json(code, {"error": msg})
    return _json(404, {"error": "not found"})


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>wassap · WhatsApp switch</title>
<style>
:root{--bg:#fafafa;--fg:#111;--mut:#666;--card:#fff;--line:#e5e5e5;--ok:#047857;--warn:#b45309;--accent:#111}
@media (prefers-color-scheme:dark){:root{--bg:#0e0e0e;--fg:#f2f2f2;--mut:#9a9a9a;--card:#171717;--line:#2a2a2a;--ok:#34d399;--warn:#fbbf24;--accent:#f2f2f2}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
main{max-width:640px;margin:0 auto;padding:40px 16px}h1{font-size:22px;margin:0 0 4px}p.sub{color:var(--mut);margin:0 0 24px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:20px;margin-bottom:16px}
.mode{font-size:34px;font-weight:700;letter-spacing:-.02em}.badge{display:inline-block;font-size:12px;padding:2px 10px;border-radius:99px;border:1px solid var(--line);color:var(--mut);margin-left:8px;vertical-align:middle}
.row{display:grid;grid-template-columns:1fr 1fr;gap:12px}button{font:inherit;font-weight:600;border-radius:10px;border:1px solid var(--accent);padding:14px 10px;cursor:pointer;background:var(--accent);color:var(--bg)}
button.alt{background:transparent;color:var(--fg)}button[disabled]{opacity:.45;cursor:default}
input{width:100%;font:inherit;padding:12px;border-radius:10px;border:1px solid var(--line);background:var(--bg);color:var(--fg);margin:8px 0 16px}
code{font-family:ui-monospace,Menlo,monospace;font-size:13px;word-break:break-all}.mut{color:var(--mut);font-size:14px}#msg{min-height:22px;font-size:14px}.ok{color:var(--ok)}.bad{color:#dc2626}
@media(max-width:480px){.row{grid-template-columns:1fr}}
</style></head><body><main>
<h1>wassap</h1><p class="sub">Which product receives WhatsApp messages sent to this number.</p>
<div class="card"><div class="mut">Currently routing to</div><div><span class="mode" id="mode">…</span><span class="badge" id="when"></span></div>
<p class="mut" id="targets"></p></div>
<div class="card"><div class="mut" id="who">Sign in with the Google account that is allowed to change the switch.</div>
<div id="signin" style="margin:12px 0 16px"></div>
<div class="row"><button id="b-munim" disabled>Route to Munim</button><button id="b-pharmasense" class="alt" disabled>Route to Pharmasense</button></div>
<p id="msg"></p><button id="probe" class="alt" style="margin-top:4px;width:100%" disabled>Check both backends</button></div>
<div class="card"><div class="mut">Webhook URL to register in Meta (WhatsApp → Configuration)</div><code>https://__HOST__/webhook</code>
<p class="mut">Messages are forwarded unchanged, so each product still verifies Meta's signature itself.</p></div>
<script src="https://accounts.google.com/gsi/client" async defer onload="initGsi()"></script>
<script>
const CLIENT_ID="__GOOGLE_CLIENT_ID__";
const $=id=>document.getElementById(id);let mode=null,idToken=null;
const name=m=>m==='munim'?'Munim':'Pharmasense';
function claims(t){try{return JSON.parse(atob(t.split('.')[1].replace(/-/g,'+').replace(/_/g,'/')));}catch(e){return null;}}
function paint(s){mode=s.mode;$('mode').textContent=name(s.mode);
 $('when').textContent=s.changed&&s.changed.at?('changed '+s.changed.at.replace('T',' ').replace('Z',' UTC')+(s.changed.by?' by '+s.changed.by:'')):'';
 $('targets').textContent='Munim → '+(s.targets.munim||'not set')+'   ·   Pharmasense → '+(s.targets.pharmasense||'not set');
 for(const m of ['munim','pharmasense'])$('b-'+m).disabled=!idToken||s.mode===m;$('probe').disabled=!idToken;}
async function load(){try{const r=await fetch('/api/mode');paint(await r.json());}catch(e){$('msg').textContent='Could not load status.';$('msg').className='bad';}}
function signedOut(why){idToken=null;$('who').textContent=why||'Sign in with the Google account that is allowed to change the switch.';load();}
async function post(path,body){const r=await fetch(path,{method:'POST',headers:{'content-type':'application/json',authorization:'Bearer '+idToken},body:JSON.stringify(body||{})});
 if(r.status===401){signedOut('Your Google sign-in expired. Please sign in again.');}return r;}
function initGsi(){
 if(!CLIENT_ID){$('signin').textContent='Google sign-in is not configured yet.';$('signin').className='mut';return;}
 google.accounts.id.initialize({client_id:CLIENT_ID,callback:resp=>{idToken=resp.credential;const c=claims(idToken);$('who').textContent='Signed in as '+(c&&c.email?c.email:'(unknown)');$('msg').textContent='';load();}});
 google.accounts.id.renderButton($('signin'),{theme:'outline',size:'large',text:'signin_with',shape:'rectangular'});}
for(const m of ['munim','pharmasense'])$('b-'+m).onclick=async()=>{
 if(!confirm('Route ALL WhatsApp messages to '+name(m)+'?'))return;
 $('msg').textContent='Switching…';$('msg').className='';const r=await post('/api/mode',{mode:m});const j=await r.json();
 if(r.ok){paint(j);$('msg').textContent='Now routing to '+name(m)+'.';$('msg').className='ok';}else{$('msg').textContent=j.error||'Failed';$('msg').className='bad';}};
$('probe').onclick=async()=>{$('msg').textContent='Checking…';$('msg').className='';const r=await post('/api/probe');const j=await r.json();
 if(!r.ok){$('msg').textContent=j.error;$('msg').className='bad';return;}
 $('msg').textContent=Object.entries(j.probe).map(([k,v])=>k+': '+v.detail).join('   |   ');$('msg').className='ok';};
load();setInterval(load,15000);
</script></main></body></html>"""
