"""Loopback-only browser login panel for FOXY's Soroush personal account.

This server binds exclusively to 127.0.0.1. Phone, one-time code and optional
2FA password are sent only to this computer; they are never sent to Render.
"""
from __future__ import annotations

import asyncio
import logging
import re
import threading
import webbrowser
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
import uvicorn

from soroush_userbot import DATA_DIR, SESSION_NAME, build_client, register_handlers
from spluslib import errors
from storage import init_db

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
logger = logging.getLogger("foxy.local_login")

HOST = "127.0.0.1"
PORT = 8765
BASE_URL = f"http://{HOST}:{PORT}"
ALLOWED_HOSTS = {f"{HOST}:{PORT}"}

_state: dict[str, Any] = {
    "status": "waiting",
    "message": "برای اتصال حساب شخصی سروش‌پلاس، شماره‌ات را وارد کن.",
    "account_name": "",
    "account_id": "",
}
_client = None
_login_task: asyncio.Task | None = None
_disconnect_task: asyncio.Task | None = None
_code_queue: asyncio.Queue[str] | None = None
_password_queue: asyncio.Queue[str] | None = None
_state_lock = asyncio.Lock()

PAGE = r"""<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>اتصال حساب شخصی سروش‌پلاس | FOXY AI</title>
<style>
:root{color-scheme:dark;--bg:#090912;--panel:#111322;--line:#282b47;--purple:#8b5cf6;--blue:#36b9ff;--text:#f4f4ff;--muted:#a4a8c4;--ok:#4ade80}
*{box-sizing:border-box}body{margin:0;min-height:100vh;background:radial-gradient(ellipse at 75% 15%,#24204c 0,transparent 35%),radial-gradient(ellipse at 15% 80%,#102b48 0,transparent 32%),var(--bg);color:var(--text);font-family:Tahoma,Arial,sans-serif;display:grid;place-items:center;padding:24px}
.wrap{width:min(100%,520px)}.brand{display:flex;align-items:center;gap:14px;margin-bottom:22px}.logo{height:56px;width:56px;border-radius:17px;background:linear-gradient(145deg,var(--purple),var(--blue));display:grid;place-items:center;font-size:30px;box-shadow:0 10px 35px #5837ab55}.brand h1{font-size:22px;margin:0 0 5px}.brand p{margin:0;color:var(--muted);font-size:13px}
.card{background:linear-gradient(155deg,#171a2c,#101321);border:1px solid var(--line);border-radius:24px;padding:26px;box-shadow:0 24px 80px #0008}
h2{font-size:19px;margin:0 0 9px}.hint{font-size:13px;color:var(--muted);line-height:1.9;margin:0 0 22px}
label{display:block;font-size:13px;margin:15px 0 8px;color:#d9dcf5}input{width:100%;padding:14px 15px;border:1px solid #343957;background:#0b0e1b;color:white;border-radius:13px;outline:none;font-size:16px}input:focus{border-color:var(--blue);box-shadow:0 0 0 3px #36b9ff20}
button{width:100%;border:0;border-radius:13px;padding:14px;margin-top:16px;background:linear-gradient(100deg,var(--purple),#347fda);color:#fff;font-size:15px;font-weight:bold;cursor:pointer}button:disabled{opacity:.5;cursor:wait}.status{border:1px solid var(--line);background:#0b0e1b;border-radius:14px;padding:14px;margin-top:18px;line-height:1.9;font-size:13px;color:var(--muted);min-height:48px}.status.ok{border-color:#22623f;color:#b9f6cc}.status.err{border-color:#743747;color:#ffc2cb}
.hidden{display:none!important}.foot{font-size:11px;color:#898da9;line-height:1.9;margin:17px 4px 0}.pill{display:inline-block;background:#142b2b;color:#9cf4c6;border:1px solid #245c45;border-radius:20px;padding:5px 10px;font-size:11px;margin-bottom:14px}.small{font-size:12px;color:var(--muted);margin-top:8px}
</style>
</head>
<body>
<div class="wrap">
  <div class="brand"><div class="logo">🦊</div><div><h1>FOXY AI</h1><p>اتصال حساب شخصی سروش‌پلاس</p></div></div>
  <main class="card">
    <span class="pill">پنل محلی روی همین دستگاه</span>
    <h2>ورود به حساب سروش‌پلاس</h2>
    <p class="hint">این صفحه روی کامپیوتر خودت اجرا می‌شود. شماره، کد یک‌بارمصرف و رمز دومرحله‌ای به Render یا GitHub ارسال نمی‌شوند.</p>

    <section id="phone-section">
      <label for="phone">شماره همراه با کد کشور</label>
      <input id="phone" type="tel" inputmode="tel" autocomplete="tel" placeholder="+989123456789" maxlength="18">
      <button id="start" type="button">ارسال کد ورود</button>
    </section>

    <section id="code-section" class="hidden">
      <label for="code">کد ورود سروش‌پلاس</label>
      <input id="code" type="password" inputmode="numeric" autocomplete="one-time-code" placeholder="کد دریافتی را وارد کن" maxlength="12">
      <button id="send-code" type="button">تأیید کد</button>
    </section>

    <section id="password-section" class="hidden">
      <label for="password">رمز دومرحله‌ای (در صورت فعال بودن)</label>
      <input id="password" type="password" autocomplete="current-password" placeholder="رمز دومرحله‌ای">
      <button id="send-password" type="button">تأیید رمز</button>
    </section>

    <section id="connected-section" class="hidden">
      <p class="status ok">✅ حساب شخصی متصل شد.</p>
      <div id="account" class="small"></div>
    </section>

    <div id="status" class="status" role="status" aria-live="polite">در انتظار شماره...</div>
  </main>
  <p class="foot">امنیت: این پنل فقط به 127.0.0.1 متصل است. فایل session دسترسی حساب را نگه می‌دارد؛ آن را برای کسی نفرست و داخل GitHub یا سایت عمومی بارگذاری نکن.</p>
</div>
<script>
const $=id=>document.getElementById(id);
let lastStatus="";
function message(text,kind=""){const el=$("status");el.textContent=text;el.className="status "+kind}
async function post(path,data){const r=await fetch(path,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data)});const d=await r.json();if(!r.ok)throw new Error(d.detail||"درخواست انجام نشد");return d}
$("start").onclick=async()=>{const b=$("start");b.disabled=true;try{const d=await post("/api/login/start",{phone:$("phone").value.trim()});message(d.message||"درخواست ورود فرستاده شد.");}catch(e){message(e.message,"err");}finally{b.disabled=false}};
$("send-code").onclick=async()=>{const b=$("send-code");b.disabled=true;try{await post("/api/login/code",{code:$("code").value.trim()});$("code").value="";message("کد ارسال شد؛ در حال بررسی...");}catch(e){message(e.message,"err");}finally{b.disabled=false}};
$("send-password").onclick=async()=>{const b=$("send-password");b.disabled=true;try{await post("/api/login/password",{password:$("password").value});$("password").value="";message("رمز ارسال شد؛ در حال بررسی...");}catch(e){message(e.message,"err");}finally{b.disabled=false}};
async function refresh(){try{const r=await fetch("/api/status",{cache:"no-store"});const s=await r.json();if(s.status!==lastStatus){lastStatus=s.status;$("phone-section").classList.toggle("hidden",!["waiting","error","session_mismatch"].includes(s.status));$("code-section").classList.toggle("hidden",s.status!=="code_required");$("password-section").classList.toggle("hidden",s.status!=="password_required");$("connected-section").classList.toggle("hidden",s.status!=="connected");}
message(s.message||"در حال اجرا...",s.status==="connected"?"ok":s.status==="error"?"err":"");
if(s.status==="connected")$("account").textContent="حساب متصل: "+(s.account_name||"سروش‌پلاس")+" | شناسه: "+(s.account_id||"");
}catch(e){message("اتصال به پنل محلی برقرار نیست. پنجرهٔ اجرای FOXY را بررسی کن.","err")}}
setInterval(refresh,900);refresh();
</script>
</body></html>"""


def _check_local_request(request: Request, *, require_origin: bool = False) -> None:
    peer = request.client.host if request.client else ""
    if peer not in {"127.0.0.1", "::1"}:
        raise HTTPException(status_code=403, detail="این پنل فقط روی همین دستگاه قابل استفاده است.")
    host = request.headers.get("host", "").lower()
    if host not in ALLOWED_HOSTS:
        raise HTTPException(status_code=403, detail="نشانی محلی نامعتبر است.")
    if require_origin and request.headers.get("origin", "").lower() != BASE_URL:
        raise HTTPException(status_code=403, detail="درخواست از مبدأ مجاز ارسال نشده است.")


def _status_payload() -> dict[str, Any]:
    return {
        "status": _state["status"],
        "message": _state["message"],
        "account_name": _state.get("account_name", ""),
        "account_id": _state.get("account_id", ""),
    }


async def _set_state(status: str, message: str, **extra: Any) -> None:
    async with _state_lock:
        _state.update({"status": status, "message": message, **extra})


async def _start_connected_listener(client, account_id: int) -> None:
    global _disconnect_task
    register_handlers(client, account_id)
    _disconnect_task = asyncio.create_task(client.run_until_disconnected())

    def done(task: asyncio.Task) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc:
            logger.warning("Soroush connection ended (%s)", type(exc).__name__)
        asyncio.create_task(_set_state(
            "disconnected",
            "اتصال سروش‌پلاس قطع شد. پنجرهٔ برنامه را بررسی کن.",
        ))

    _disconnect_task.add_done_callback(done)


async def _authenticate(phone: str) -> None:
    global _client, _code_queue, _password_queue
    client = build_client()
    _client = client
    _code_queue = asyncio.Queue()
    _password_queue = asyncio.Queue()

    async def get_login_code() -> str:
        await _set_state("code_required", "کد ورود ارسال شد؛ آن را در همین صفحه وارد کن.")
        return await _code_queue.get()

    async def get_2fa_password() -> str:
        await _set_state("password_required", "حساب رمز دومرحله‌ای دارد؛ رمز را وارد کن.")
        return await _password_queue.get()

    try:
        # SplusLib's low-level start accepts async callbacks for both code and
        # 2FA password. Keep the high-level client for all message operations.
        await client._client.start(
            phone=phone,
            password=get_2fa_password,
            code_callback=get_login_code,
            max_attempts=5,
        )
        client._started = True
        me = await client.get_me()
        if not isinstance(me, dict) or me.get("is_bot") is True:
            raise RuntimeError("نشست واردشده حساب کاربری عادی نیست.")
        expected = re.sub(r"\D", "", phone)
        actual = re.sub(r"\D", "", str(me.get("phone") or ""))
        if expected and actual and expected.lstrip("0") != actual.lstrip("0"):
            raise RuntimeError("شمارهٔ نشست ذخیره‌شده با شمارهٔ واردشده یکسان نیست.")
        account_id = int(me["id"])
        name = " ".join(
            part for part in (str(me.get("first_name") or ""), str(me.get("last_name") or "")) if part
        ).strip() or "حساب شخصی"
        await _start_connected_listener(client, account_id)
        await _set_state(
            "connected",
            "ورود موفق بود؛ FOXY اکنون با حساب شخصی تو متصل است.",
            account_name=name,
            account_id=str(account_id),
        )
        logger.info("Personal Soroush account connected (id=%s).", account_id)
    except Exception as exc:
        logger.info("Local Soroush login failed (%s).", type(exc).__name__)
        try:
            await client.stop()
        except Exception:
            pass
        _client = None
        await _set_state(
            "error",
            "ورود انجام نشد. شماره و کد را بررسی کن و دوباره تلاش کن. "
            f"نوع خطا: {type(exc).__name__}",
        )
    finally:
        _code_queue = None
        _password_queue = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    yield
    if _client is not None:
        try:
            await _client.stop()
        except Exception:
            pass
    try:
        from ai_service import _HTTP_CLIENT
        await _HTTP_CLIENT.aclose()
    except Exception:
        pass


app = FastAPI(title="FOXY local Soroush login", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    return response


@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    _check_local_request(request)
    return HTMLResponse(PAGE)


@app.get("/api/status")
async def status(request: Request):
    _check_local_request(request)
    return JSONResponse(_status_payload())


@app.post("/api/login/start")
async def login_start(request: Request):
    global _login_task
    _check_local_request(request, require_origin=True)
    body = await request.json()
    phone = str(body.get("phone") or "").strip()
    if not re.fullmatch(r"\+[1-9]\d{6,14}", phone):
        raise HTTPException(status_code=400, detail="شماره را با کد کشور و علامت + وارد کن.")
    if _login_task and not _login_task.done():
        raise HTTPException(status_code=409, detail="یک فرایند ورود در حال انجام است.")
    await _set_state("connecting", "در حال اتصال و درخواست کد ورود از سروش‌پلاس...")
    _login_task = asyncio.create_task(_authenticate(phone))
    return {"ok": True, "message": "درخواست ورود آغاز شد."}


@app.post("/api/login/code")
async def login_code(request: Request):
    _check_local_request(request, require_origin=True)
    if _state["status"] != "code_required" or _code_queue is None:
        raise HTTPException(status_code=409, detail="در حال حاضر کد ورود درخواست نشده است.")
    body = await request.json()
    code = str(body.get("code") or "").strip()
    if not re.fullmatch(r"\d{4,8}", code):
        raise HTTPException(status_code=400, detail="کد باید فقط شامل ۴ تا ۸ رقم باشد.")
    await _code_queue.put(code)
    await _set_state("checking_code", "کد دریافت شد؛ در حال بررسی...")
    return {"ok": True}


@app.post("/api/login/password")
async def login_password(request: Request):
    _check_local_request(request, require_origin=True)
    if _state["status"] != "password_required" or _password_queue is None:
        raise HTTPException(status_code=409, detail="در حال حاضر رمز دومرحله‌ای درخواست نشده است.")
    body = await request.json()
    password = str(body.get("password") or "")
    if not password or len(password) > 256:
        raise HTTPException(status_code=400, detail="رمز واردشده معتبر نیست.")
    await _password_queue.put(password)
    await _set_state("checking_password", "رمز دریافت شد؛ در حال بررسی...")
    return {"ok": True}


@app.post("/api/logout")
async def logout(request: Request):
    global _client
    _check_local_request(request, require_origin=True)
    if _login_task and not _login_task.done():
        _login_task.cancel()
    if _client is not None:
        try:
            await _client.stop()
        except Exception:
            pass
    _client = None
    await _set_state("waiting", "اتصال محلی قطع شد. نشست ذخیره‌شده روی این دستگاه باقی می‌ماند.")
    return {"ok": True}


def main() -> None:
    print("\n🦊 FOXY - Local Soroush Login Panel")
    print("این صفحه فقط روی همین کامپیوتر باز می‌شود؛ کد ورود به Render فرستاده نمی‌شود.")
    print(f"آدرس محلی: {BASE_URL}")
    threading.Timer(1.0, lambda: webbrowser.open(BASE_URL)).start()
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
