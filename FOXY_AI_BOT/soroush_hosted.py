"""Hosted, password-protected Soroush personal-account UserBot.

The account session is encrypted with a Fernet key from Render Environment and
stored in PostgreSQL. Never log phone numbers, OTPs, passwords or session data.
"""
from __future__ import annotations

import asyncio
import hmac
import logging
import os
import re
import secrets
import sqlite3
import tempfile
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import psycopg
from cryptography.fernet import Fernet, InvalidToken
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from settings import DATABASE_URL, RENDER_EXTERNAL_URL, OWNER_IDS
from storage import record_platform_event
from soroush_userbot import DATA_DIR, SESSION_NAME, build_client, register_handlers

logger = logging.getLogger("foxy.hosted_soroush")
PUBLIC_URL = (RENDER_EXTERNAL_URL or "https://foxy-ai-arzd.onrender.com").rstrip("/")
PUBLIC_HOST = urlparse(PUBLIC_URL).netloc.lower()
COOKIE_NAME = "foxy_userbot_admin"
COOKIE_TTL = 12 * 60 * 60
SESSION_FILE = Path(SESSION_NAME + ".session")

PAGE = r"""<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta name="robots" content="noindex,nofollow">
<meta name="theme-color" content="#070a18">
<title>FOXY AI | مرکز کنترل</title>
<style>
:root{color-scheme:dark;--bg:#060815;--panel:rgba(13,20,43,.78);--panel2:rgba(10,15,32,.92);--line:rgba(135,157,255,.19);--purple:#985dff;--blue:#36c8ff;--mint:#48f2ca;--red:#ff668a;--text:#f4f6ff;--muted:#9ba8c9;--gold:#ffcf77}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;min-height:100vh;background:radial-gradient(ellipse at 82% 0%,#30235f 0,transparent 32%),radial-gradient(ellipse at 5% 80%,#0d3d5b 0,transparent 30%),linear-gradient(145deg,#070918,#080d20 55%,#090a18);color:var(--text);font-family:Tahoma,Arial,sans-serif;padding:26px 18px 48px;overflow-x:hidden}
body:before{content:"";position:fixed;inset:0;pointer-events:none;opacity:.34;background-image:radial-gradient(1px 1px at 8% 12%,#c9eeff 99%,transparent),radial-gradient(1px 1px at 34% 72%,#fff 99%,transparent),radial-gradient(2px 2px at 75% 22%,#b4a1ff 99%,transparent),radial-gradient(1px 1px at 92% 84%,#fff 99%,transparent),radial-gradient(1px 1px at 55% 40%,#8fe7ff 99%,transparent);background-size:230px 190px}
.shell{width:min(1120px,100%);margin:0 auto;position:relative;z-index:1}
.hero{display:flex;align-items:center;justify-content:space-between;gap:18px;margin:0 auto 22px;flex-wrap:wrap}
.brand{display:flex;align-items:center;gap:15px}
.logo-wrap{width:66px;height:66px;display:grid;place-items:center;position:relative;perspective:500px}
.logo-wrap:before,.logo-wrap:after{content:"";position:absolute;inset:0;border:1px solid #6d8dff66;border-radius:20px;transform:rotateX(58deg) rotateZ(45deg);box-shadow:0 0 25px #735dff44,inset 0 0 18px #3bcaff33}
.logo-wrap:after{inset:8px;transform:rotateX(58deg) rotateZ(-45deg);border-color:#35d8ff88}
.logo{font-size:38px;filter:drop-shadow(0 0 13px #67d9ff);transform:translateZ(24px)}
.brand h1{font-size:24px;letter-spacing:1.6px;margin:0 0 6px;font-weight:900}
.brand p{font-size:12px;color:var(--muted);margin:0;letter-spacing:.2px}
.top-state{border:1px solid var(--line);background:#0b1229aa;padding:10px 15px;border-radius:999px;color:var(--muted);font-size:12px;box-shadow:0 8px 30px #0005}
.top-state b{color:var(--mint);font-weight:700}
.glass{background:linear-gradient(145deg,rgba(20,28,58,.89),rgba(8,14,32,.88));border:1px solid var(--line);border-radius:24px;box-shadow:0 28px 80px #0008,inset 0 1px 0 #ffffff0d;backdrop-filter:blur(16px);-webkit-backdrop-filter:blur(16px);position:relative;overflow:hidden}
.glass:before{content:"";position:absolute;top:0;left:8%;right:8%;height:1px;background:linear-gradient(90deg,transparent,#8e8dff,#4bdfff,transparent);opacity:.7}
.login-card{max-width:560px;margin:42px auto;padding:28px}
h2{font-size:18px;margin:0 0 9px}
.hint{font-size:12px;line-height:2;color:var(--muted);margin:0 0 18px}
label{display:block;color:#c5cdec;font-size:12px;margin:16px 0 8px}
input,textarea,select{width:100%;border:1px solid #6574ad44;background:#080e22;color:var(--text);border-radius:13px;padding:13px 15px;outline:0;font:14px/1.8 Tahoma,Arial,sans-serif;transition:border .18s,box-shadow .18s}
input:focus,textarea:focus,select:focus{border-color:var(--blue);box-shadow:0 0 0 3px #36c8ff1c}
textarea{min-height:220px;resize:vertical;font:13px/2 Tahoma,Arial,sans-serif}
button{border:1px solid #a48aff55;border-radius:13px;padding:11px 16px;color:#fff;background:linear-gradient(105deg,#7849d9,#246eaf);font:700 12px Tahoma,Arial,sans-serif;cursor:pointer;transition:transform .18s,filter .18s,box-shadow .18s;box-shadow:0 9px 22px #1e6aca22}
button:hover{filter:brightness(1.13);transform:translateY(-2px);box-shadow:0 12px 30px #248edc33}
button:active{transform:translateY(0)}
button:disabled{opacity:.55;cursor:wait;transform:none}
button.secondary{background:linear-gradient(110deg,#1d2b4a,#17213c);border-color:#6e8cd455}
button.danger{background:linear-gradient(110deg,#8d315a,#572c78);border-color:#f078a866}
button.ghost{background:#121c36;border-color:#6375ad44;box-shadow:none}
.btn-row{display:flex;flex-wrap:wrap;gap:10px;margin-top:12px}
.btn-row button{flex:1}
.status{background:#09142a;border:1px solid var(--line);color:var(--muted);border-radius:14px;padding:12px 14px;min-height:44px;font-size:12px;line-height:1.9;margin-top:15px;overflow-wrap:anywhere}
.status.ok{border-color:#3ae3b455;color:#a8ffe5;background:#0a2527}
.status.err{border-color:#ff668a88;color:#ffc1d0;background:#2a1224}
.status.warn{border-color:#ffcf7777;color:#ffe0a6}
.hidden{display:none!important}
.panel{display:block}
.connection-card{padding:21px 23px;margin-bottom:16px;display:grid;grid-template-columns:1.5fr 1fr;gap:18px;align-items:center}
.connection-main{display:flex;align-items:center;gap:14px;min-width:0}
.orbit{width:64px;height:64px;flex:0 0 auto;border:1px solid #48e1ff66;border-radius:50%;display:grid;place-items:center;position:relative;box-shadow:0 0 26px #36c8ff22,inset 0 0 20px #975dff22}
.orbit:before{content:"";position:absolute;inset:-7px;border:1px dashed #956cff66;border-radius:50%;animation:spin 15s linear infinite}
.orbit span{font-size:28px;filter:drop-shadow(0 0 10px #50dfff)}
@keyframes spin{to{transform:rotate(360deg)}}
.connection-main h2{margin-bottom:5px}
.connection-main p{font-size:11px;color:var(--muted);margin:0;line-height:1.8;overflow-wrap:anywhere}
.connection-actions{display:flex;justify-content:flex-end;gap:8px;flex-wrap:wrap}
.kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin-bottom:16px}
.kpi{padding:16px 18px;min-height:92px;transform:perspective(900px) rotateX(1deg);transition:transform .2s,border .2s}
.kpi:hover{transform:perspective(900px) rotateX(0) translateY(-3px);border-color:#54bdfb55}
.kpi .k-label{color:var(--muted);font-size:11px;margin-bottom:10px}
.kpi strong{font-size:21px;letter-spacing:.3px}
.kpi small{display:block;color:#7888b3;font-size:10px;margin-top:5px}
.tabs{display:flex;gap:9px;overflow:auto;padding:5px 2px 14px;margin:0 0 4px;scrollbar-width:thin}
.tab{white-space:nowrap;min-width:110px;background:#0c1430;border:1px solid var(--line);color:#aab8df;box-shadow:none}
.tab.active{background:linear-gradient(110deg,#713fd2,#1a80b8);border-color:#83d9ff88;color:white;box-shadow:0 8px 24px #357de844}
.section{padding:24px;margin-bottom:16px;min-width:0}
.section-head{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:16px}
.section-head p{font-size:11px;line-height:1.9;color:var(--muted);margin:5px 0 0}
.grid2{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}
.grid3{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}
.subcard{padding:17px;border-radius:17px;border:1px solid #6579b533;background:linear-gradient(145deg,#101a35cc,#0a1229cc);min-width:0}
.subcard h3{margin:0 0 9px;font-size:14px}
.subcard p{font-size:11px;color:var(--muted);line-height:1.9;margin:0}
.pill{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--line);border-radius:999px;background:#0a1830;padding:7px 10px;color:#b9c9ed;font-size:11px}
.pill.good{color:var(--mint);border-color:#48f2ca44}
.pill.bad{color:#ffb6c8;border-color:#ff668a55}
.pill.warn{color:var(--gold);border-color:#ffcf7755}
.row{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}
.meta{border:1px solid var(--line);border-radius:13px;background:#080f23;padding:11px 13px;color:var(--muted);font-size:11px;line-height:1.9;margin-top:12px;overflow-wrap:anywhere}
.actions{display:flex;gap:9px;flex-wrap:wrap;margin-top:12px}
.actions button{min-width:125px}
.file-row{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.file-row input{min-width:220px;flex:1}
.doc-list,.event-list,.memory-list,.suggestion-list{display:grid;gap:10px;margin-top:13px}
.doc-item,.memory-item,.suggestion-item,.event-item{padding:13px;border-radius:14px;border:1px solid #667ab733;background:#090f21}
.doc-item{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.doc-item b{font-size:12px;overflow-wrap:anywhere}
.doc-item small{display:block;color:var(--muted);font-size:10px;margin-top:5px}
.memory-item textarea{min-height:90px;margin:10px 0}
.memory-item .actions button,.suggestion-item .actions button{min-width:95px}
.suggestion-item p{font-size:12px;line-height:1.9;margin:8px 0;white-space:pre-wrap;overflow-wrap:anywhere}
.suggestion-item small{font-size:10px;color:var(--muted)}
.platform-cards{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin-bottom:15px}
.platform-card{padding:16px;border:1px solid var(--line);border-radius:16px;background:#0b142b}
.platform-card h3{font-size:13px;margin:0 0 12px}
.platform-counts{display:flex;gap:9px;flex-wrap:wrap}
.platform-counts span{font-size:10px;color:var(--muted)}
.event-item{display:grid;grid-template-columns:105px 1fr auto;gap:10px;align-items:center}
.event-item.error{border-color:#ff668a66;background:#271322}
.event-item .platform{font-size:11px;color:#9be7ff}
.event-item .event-main{font-size:11px;overflow-wrap:anywhere;line-height:1.8}
.event-item .event-main b{color:#edf4ff}
.event-item time{font-size:10px;color:var(--muted);white-space:nowrap}
.toggle-row{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:14px;border-radius:14px;border:1px solid var(--line);background:#0b142b}
.toggle-row input{width:22px;height:22px;accent-color:#58d4ff}
.loading{display:inline-flex;align-items:center;gap:8px;color:#a8b7dc;font-size:11px}
.spinner{display:inline-block;width:14px;height:14px;border:2px solid #5e82ad66;border-top-color:#69ddff;border-radius:50%;animation:spin .7s linear infinite}
.empty{text-align:center;color:#7181a7;padding:25px;border:1px dashed #667ab744;border-radius:14px;font-size:12px}
.foot{margin:17px 4px 0;text-align:center;color:#7180a3;font-size:10px;line-height:1.9}
@media(max-width:780px){.connection-card{grid-template-columns:1fr}.connection-actions{justify-content:flex-start}.kpis{grid-template-columns:repeat(2,minmax(0,1fr))}.grid3,.platform-cards{grid-template-columns:1fr}.event-item{grid-template-columns:85px 1fr}.event-item time{grid-column:2}}
@media(max-width:540px){body{padding:15px 10px 35px}.login-card,.section{padding:18px}.brand h1{font-size:19px}.kpi{padding:12px}.kpi strong{font-size:18px}.grid2{grid-template-columns:1fr}.actions button{flex:1}.connection-card{padding:17px}}
@media(prefers-reduced-motion:reduce){*,*:before,*:after{animation:none!important;scroll-behavior:auto!important;transition:none!important}}
</style>
</head>
<body>
<div class="shell">
<header class="hero">
  <div class="brand">
    <div class="logo-wrap"><div class="logo">🦊</div></div>
    <div><h1>FOXY AI <span style="color:#58d5ff">CONTROL</span></h1><p>مرکز فرمان چندپیام‌رسان · اتصال زنده · حافظهٔ قابل مدیریت</p></div>
  </div>
  <div class="top-state">NEVROX SYSTEM <b>● ONLINE</b></div>
</header>

<section id="login-card" class="glass login-card">
  <h2>ورود امن به مرکز کنترل</h2>
  <p class="hint">ابتدا رمز مدیریتی پنل را وارد کن. نشست سروش رمزگذاری می‌شود و هیچ کد ورود یا رمز حساب در گزارش‌ها ثبت نمی‌شود.</p>
  <section id="admin-login">
    <label for="admin-password">رمز مدیریتی پنل</label>
    <input id="admin-password" type="password" autocomplete="current-password" maxlength="256" placeholder="رمز مدیر">
    <button id="admin-button">ورود به پنل</button>
  </section>
  <section id="phone-section" class="hidden">
    <label for="phone">شماره همراه با کد کشور</label>
    <input id="phone" type="tel" inputmode="tel" autocomplete="tel" placeholder="+989123456789" maxlength="18">
    <button id="start">ارسال کد ورود سروش</button>
  </section>
  <section id="code-section" class="hidden">
    <label for="code">کد یک‌بارمصرف سروش</label>
    <input id="code" type="password" inputmode="numeric" autocomplete="one-time-code" maxlength="8">
    <button id="send-code">تأیید کد</button>
  </section>
  <section id="password-section" class="hidden">
    <label for="twofa">رمز دومرحله‌ای (در صورت فعال بودن)</label>
    <input id="twofa" type="password" autocomplete="current-password" maxlength="256">
    <button id="send-password">تأیید رمز دومرحله‌ای</button>
  </section>
  <div id="status" class="status" role="status" aria-live="polite">در حال بررسی نشست مدیریتی...</div>
</section>

<section id="panel" class="panel hidden">
  <section class="glass connection-card">
    <div class="connection-main">
      <div class="orbit"><span>🦊</span></div>
      <div><h2>وضعیت اتصال سروش</h2><p id="connection-text">در حال بررسی اتصال...</p><div id="account"></div></div>
    </div>
    <div class="connection-actions">
      <span id="connection-pill" class="pill warn">● در حال بررسی</span>
      <button id="refresh-status" class="secondary">تازه‌سازی وضعیت</button>
      <button id="logout" class="ghost">خروج امن</button>
    </div>
  </section>

  <div class="kpis">
    <div class="glass kpi"><div class="k-label">پیام‌های دریافتی سروش</div><strong id="kpi-received">—</strong><small>از زمان اجرای این نمونه</small></div>
    <div class="glass kpi"><div class="k-label">پردازش موفق</div><strong id="kpi-processed">—</strong><small>پیام‌های پردازش‌شده</small></div>
    <div class="glass kpi"><div class="k-label">خطاهای ثبت‌شده</div><strong id="kpi-failed">—</strong><small>در نشست فعلی</small></div>
    <div class="glass kpi"><div class="k-label">تلاش برای اتصال مجدد</div><strong id="kpi-reconnect">—</strong><small>اتصال خودکار سروش</small></div>
  </div>

  <nav class="tabs" aria-label="بخش‌های پنل">
    <button class="tab active" data-tab="overview">نمای کلی</button>
    <button class="tab" data-tab="learning">یادگیری و حافظه</button>
    <button class="tab" data-tab="logs">فرمان‌ها و خطاها</button>
    <button class="tab" data-tab="broadcast">📣 گذاشتن آپدیت</button>
  </nav>

  <section id="tab-overview" class="glass section">
    <div class="section-head"><div><h2>مرکز وضعیت پیام‌رسان‌ها</h2><p>وضعیت آماده‌به‌کار، اتصال و خطاهای عملیاتی هر ربات را یکجا ببین.</p></div><button id="refresh-diagnostics" class="secondary">به‌روزرسانی گزارش</button></div>
    <div class="grid3">
      <div class="subcard"><div class="row"><h3>🟦 سروش‌پلاس</h3><span id="soroush-badge" class="pill warn">در حال بررسی</span></div><p id="soroush-detail">اتصال حساب شخصی و پایش خودکار</p></div>
      <div class="subcard"><div class="row"><h3>✈️ تلگرام</h3><span id="telegram-badge" class="pill warn">در حال بررسی</span></div><p id="telegram-detail">وضعیت Webhook و پردازش فرمان‌ها</p></div>
      <div class="subcard"><div class="row"><h3>💠 روبیکا</h3><span id="rubika-badge" class="pill warn">در حال بررسی</span></div><p id="rubika-detail">وضعیت Bot API و خطاهای ارسال</p></div>
    </div>
    <div id="last-error" class="meta">آخرین خطای ثبت‌شده: هنوز خطایی گزارش نشده است.</div>
    <div class="meta">اتصال سروش با پایش دوره‌ای و تلاش مجدد خودکار مدیریت می‌شود. در صورت قطع اینترنت یا توقف Render، اتصال بلافاصله پس از در دسترس‌شدن سرویس دوباره برقرار خواهد شد.</div>
  </section>

  <section id="tab-learning" class="glass section hidden">
    <div class="section-head"><div><h2>🧠 آزمایشگاه یادگیری FOXY</h2><p>دستورالعمل، منابع و حافظهٔ مشترک را ویرایش کن؛ تغییرات در PostgreSQL ذخیره می‌شوند.</p></div><button id="refresh-learning" class="secondary">تازه‌سازی همه</button></div>

    <div class="subcard">
      <div class="row"><h3>دستورالعمل اصلی فاکسی</h3><span class="pill good">ذخیرهٔ دائمی</span></div>
      <p>رفتار، لحن و اطلاعات پایهٔ پاسخ‌گویی را اینجا تنظیم کن. دستورالعمل نمی‌تواند قوانین ایمنی یا محرمانگی را لغو کند.</p>
      <label for="training-prompt">متن آموزش اختصاصی</label>
      <textarea id="training-prompt" maxlength="500000" placeholder="دستورالعمل‌های اختصاصی فاکسی را اینجا بنویس..."></textarea>
      <div class="actions">
        <button id="training-save">💾 ذخیرهٔ آموزش</button>
        <button id="training-view" class="secondary">بارگذاری نسخهٔ ذخیره‌شده</button>
        <button id="training-clear" class="danger">پاک‌کردن آموزش</button>
      </div>
      <div id="training-meta" class="meta">وضعیت آموزش هنوز دریافت نشده است.</div>
    </div>

    <div class="subcard" style="margin-top:14px">
      <div class="row"><h3>یادگیری کمکی از پیام‌های کاربران</h3><span class="pill warn">با بررسی مالک</span></div>
      <p>وقتی روشن باشد، جمله‌های تعریف‌مانند و دانستنی‌های کوتاه در گروه‌ها به صف پیشنهادها می‌روند. هیچ‌چیز بدون تأیید تو وارد حافظهٔ اصلی نمی‌شود؛ متن‌های دارای رمز، شماره یا اطلاعات حساس نیز نادیده گرفته می‌شوند.</p>
      <div class="toggle-row" style="margin-top:12px">
        <div><b style="font-size:12px">پیشنهادگیری هوشمند</b><div class="hint" style="margin:5px 0 0">ذخیرهٔ پیشنهادها برای بررسی، نه یادگیری فوری و بدون کنترل</div></div>
        <input id="auto-suggest" type="checkbox" aria-label="روشن یا خاموش کردن پیشنهادگیری هوشمند">
      </div>
      <div id="auto-suggest-meta" class="meta">در حال دریافت وضعیت...</div>
    </div>

    <div class="subcard" style="margin-top:14px">
      <div class="section-head"><div><h3>📚 منابع آموزشی (RAG)</h3><p>فایل متنی، Markdown، CSV، JSON و HTML بارگذاری کن.</p></div></div>
      <div class="file-row"><input id="learning-file" type="file" accept=".txt,.md,.csv,.json,.html,.xml,text/plain,text/markdown,application/json"><button id="learning-upload">بارگذاری منبع</button></div>
      <div id="documents-meta" class="meta">فهرست منابع هنوز دریافت نشده است.</div>
      <div id="documents-list" class="doc-list"></div>
    </div>

    <div class="subcard" style="margin-top:14px">
      <div class="section-head"><div><h3>🧠 حافظهٔ مشترک فاکسی</h3><p>این موارد برای پاسخ‌گویی هوش مصنوعی در سروش، تلگرام و روبیکا استفاده می‌شوند؛ یادداشت‌های خصوصی کاربران در این بخش نمایش داده نمی‌شوند.</p></div><button id="refresh-memory" class="secondary">تازه‌سازی حافظه</button></div>
      <label for="knowledge-new">افزودن مطلب به حافظهٔ مشترک</label>
      <textarea id="knowledge-new" maxlength="1200" placeholder="مثلاً: نام سازندهٔ FOXY AI، مستر فاکسی است."></textarea>
      <div class="actions"><button id="knowledge-add">➕ ثبت در حافظه</button></div>
      <div class="hint">حداکثر ۱۲۰۰ نویسه. پس از ثبت، حافظهٔ مشترک فوراً تازه‌سازی می‌شود و در درخواست‌های بعدی AI در دسترس است.</div>
      <div id="knowledge-list" class="memory-list"><div class="empty">برای دریافت حافظه، دکمهٔ تازه‌سازی را بزن.</div></div>
    </div>

    <div class="subcard" style="margin-top:14px">
      <div class="section-head"><div><h3>📥 پیشنهادهای کاربران برای بررسی</h3><p>تأیید، آن را به حافظهٔ مشترک منتقل می‌کند؛ رد، آن را از صف حذف می‌کند.</p></div><button id="refresh-suggestions" class="secondary">تازه‌سازی پیشنهادها</button></div>
      <div id="suggestions-list" class="suggestion-list"><div class="empty">صف پیشنهادها هنوز بارگیری نشده است.</div></div>
    </div>
  </section>

  <section id="tab-logs" class="glass section hidden">
    <div class="section-head"><div><h2>📡 گزارش فرمان‌ها و خطاها</h2><p>نام فرمان‌های واردشده و کد خطاهای هر پیام‌رسان؛ بدون ذخیرهٔ متن پیام خصوصی.</p></div><button id="refresh-logs" class="secondary">تازه‌سازی گزارش</button></div>
    <div id="platform-cards" class="platform-cards"></div>
    <div class="row" style="margin-bottom:10px">
      <h3 style="font-size:13px">آخرین رویدادها</h3>
      <select id="log-filter" style="width:auto;min-width:130px"><option value="all">همهٔ پیام‌رسان‌ها</option><option value="soroush">سروش‌پلاس</option><option value="telegram">تلگرام</option><option value="rubika">روبیکا</option></select>
    </div>
    <div id="event-list" class="event-list"><div class="empty">هنوز رویدادی بارگیری نشده است.</div></div>
  </section>
  <section id="tab-broadcast" class="glass section hidden">
    <div class="section-head">
      <div><h2>📣 گذاشتن آپدیت</h2><p>متن دلخواهت را بنویس تا با تأیید تو برای گروه‌های ثبت‌شدهٔ سروش، تلگرام و روبیکا ارسال شود.</p></div>
      <button id="refresh-broadcast-targets" class="secondary">تازه‌سازی گروه‌ها</button>
    </div>
    <div class="subcard">
      <div class="row"><h3>پیام اطلاع‌رسانی مدیر</h3><span class="pill warn">فقط مدیر پنل</span></div>
      <p>این پیام خودکار نیست؛ فقط وقتی خودت از این پنل دکمهٔ ارسال را بزنی فرستاده می‌شود. پیام خصوصی کاربران هدف ارسال نیست.</p>
      <label for="broadcast-text">متن آپدیت</label>
      <textarea id="broadcast-text" maxlength="3500" placeholder="متن اطلاعیه یا توضیح قابلیت‌های جدید را اینجا بنویس..."></textarea>
      <div id="broadcast-targets-meta" class="meta">برای شمارش گروه‌های ثبت‌شده، فهرست را تازه‌سازی کن.</div>
      <div class="actions">
        <button id="broadcast-send">📣 ارسال برای تمام گروه‌ها</button>
      </div>
      <div id="broadcast-result" class="status" role="status" aria-live="polite">هنوز پیامی ارسال نشده است.</div>
    </div>
  </section>
  <div id="panel-message" class="status" role="status" aria-live="polite">پنل آماده است.</div>
</section>
<p class="foot">FOXY AI · NEVROX STUDIO · اتصال پایدار با تلاش مجدد خودکار، حافظهٔ قابل ویرایش و گزارش‌های امن عملیاتی</p>
</div>

<script>
const $=id=>document.getElementById(id);
let diagnosticsCache=null;
let learningLoaded=false;
let broadcastTargets=null;
let refreshBusy=false;
function msg(text,kind){const e=$("panel-message");if(!e)return;e.textContent=text;e.className="status "+(kind||"")}
function loginMsg(text,kind){const e=$("status");e.textContent=text;e.className="status "+(kind||"")}
function setBusy(button,busy,label){if(!button)return;if(busy){button.dataset.old=button.textContent;button.disabled=true;button.innerHTML='<span class="loading"><i class="spinner"></i>'+label+'</span>';}else{button.disabled=false;if(button.dataset.old)button.textContent=button.dataset.old;}}
async function apiGet(path){const r=await fetch(path,{cache:"no-store",credentials:"same-origin"});let d={};try{d=await r.json()}catch{}if(!r.ok)throw new Error(d.detail||"دریافت اطلاعات ناموفق بود.");return d}
async function apiPost(path,data){const r=await fetch(path,{method:"POST",headers:{"Content-Type":"application/json"},credentials:"same-origin",body:JSON.stringify(data)});let d={};try{d=await r.json()}catch{}if(!r.ok)throw new Error(d.detail||"ذخیره‌سازی ناموفق بود.");return d}
function setPill(el,text,kind){el.textContent=text;el.className="pill "+(kind||"")}
function setTab(name){document.querySelectorAll(".tab").forEach(b=>b.classList.toggle("active",b.dataset.tab===name));["overview","learning","logs","broadcast"].forEach(n=>$("tab-"+n).classList.toggle("hidden",n!==name));if(name==="learning"&&!learningLoaded){loadLearningAll()}if(name==="logs"){loadDiagnostics()}if(name==="broadcast"){loadBroadcastTargets()}}
document.querySelectorAll(".tab").forEach(b=>b.addEventListener("click",()=>setTab(b.dataset.tab)));

async function refreshStatus(){
 if(refreshBusy)return;
 refreshBusy=true;
 try{
  const r=await fetch("/api/foxy-userbot/status",{cache:"no-store",credentials:"same-origin"});
  if(r.status===401){$("login-card").classList.remove("hidden");$("panel").classList.add("hidden");$("admin-login").classList.remove("hidden");loginMsg("برای ورود، رمز مدیریتی پنل را وارد کن.");return}
  let s={};try{s=await r.json()}catch{}
  if(!r.ok)throw new Error(s.detail||"خواندن وضعیت ناموفق بود.");
  $("panel").classList.remove("hidden");
  const isConnected=!!s.connected;
  setPill($("connection-pill"),isConnected?"● متصل":"● "+(s.status==="reconnecting"?"در حال اتصال مجدد":"قطع یا نیازمند ورود"),isConnected?"good":"warn");
  $("connection-text").textContent=s.message||"وضعیت سرویس دریافت شد.";
  $("account").textContent=s.account_name?"حساب: "+s.account_name:"";
  $("kpi-received").textContent=s.events_received||0;
  $("kpi-processed").textContent=s.events_processed||0;
  $("kpi-failed").textContent=s.events_failed||0;
  $("kpi-reconnect").textContent=s.reconnect_count||0;
  const needsLogin=["login_required","login_starting","error","disconnected","setup_required","storage_unavailable","code_required","password_required"].includes(s.status)&&!isConnected;
  $("login-card").classList.toggle("hidden",!needsLogin);
  $("admin-login").classList.add("hidden");
  $("phone-section").classList.toggle("hidden",!needsLogin||["code_required","password_required"].includes(s.status));
  $("code-section").classList.toggle("hidden",s.status!=="code_required");
  $("password-section").classList.toggle("hidden",s.status!=="password_required");
  if(s.status==="connected"){$("login-card").classList.add("hidden");$("phone-section").classList.add("hidden");$("code-section").classList.add("hidden");$("password-section").classList.add("hidden")}
  if($("soroush-badge"))setPill($("soroush-badge"),isConnected?"متصل":"نیازمند بررسی",isConnected?"good":"warn");
  if($("soroush-detail"))$("soroush-detail").textContent=(s.message||"")+(s.last_error?" · آخرین خطا: "+s.last_error:"");
 }catch(e){if($("panel").classList.contains("hidden"))loginMsg(e.message,"err");else msg(e.message,"err")}
 finally{refreshBusy=false}
}
$("admin-button").onclick=async()=>{const b=$("admin-button");setBusy(b,true,"در حال ورود...");try{await apiPost("/api/foxy-userbot/admin",{password:$("admin-password").value});$("admin-password").value="";await refreshStatus();msg("ورود امن انجام شد.","good")}catch(e){loginMsg(e.message,"err")}finally{setBusy(b,false)}};
$("start").onclick=async()=>{const b=$("start");setBusy(b,true,"در حال اتصال...");try{const d=await apiPost("/api/foxy-userbot/login/start",{phone:$("phone").value.trim()});loginMsg(d.message||"کد ورود درخواست شد.","warn");await refreshStatus()}catch(e){loginMsg(e.message,"err")}finally{setBusy(b,false)}};
$("send-code").onclick=async()=>{const b=$("send-code");setBusy(b,true,"در حال بررسی...");try{await apiPost("/api/foxy-userbot/login/code",{code:$("code").value.trim()});$("code").value="";loginMsg("کد بررسی شد؛ وضعیت اتصال به‌زودی تازه می‌شود.","warn");await refreshStatus()}catch(e){loginMsg(e.message,"err")}finally{setBusy(b,false)}};
$("send-password").onclick=async()=>{const b=$("send-password");setBusy(b,true,"در حال بررسی...");try{await apiPost("/api/foxy-userbot/login/password",{password:$("twofa").value});$("twofa").value="";loginMsg("رمز بررسی شد.","warn");await refreshStatus()}catch(e){loginMsg(e.message,"err")}finally{setBusy(b,false)}};
$("refresh-status").onclick=refreshStatus;
$("logout").onclick=async()=>{if(!confirm("از پنل خارج شوی؟"))return;document.cookie="foxy_userbot_admin=; Max-Age=0; path=/; Secure; SameSite=Strict";$("panel").classList.add("hidden");$("login-card").classList.remove("hidden");$("admin-login").classList.remove("hidden");loginMsg("از پنل خارج شدی.")};

function applyTrainingMeta(m){$("training-meta").textContent=(m.saved?"ذخیره‌شده":"هنوز ذخیره نشده")+" · نسخه "+(m.version||0)+" · "+(m.updated_at||"—")+" · "+(m.length||0)+" نویسه"}
async function loadTraining(){const d=await apiGet("/api/foxy-learning/prompt");$("training-prompt").value=d.prompt||"";applyTrainingMeta(d.meta||{});return d}
async function loadDocuments(){const d=await apiGet("/api/foxy-learning/documents");$("documents-meta").textContent="مصرف: "+(d.used_mb||0)+" از "+(d.quota_mb||500)+" مگابایت";const root=$("documents-list");root.replaceChildren();if(!(d.documents||[]).length){root.innerHTML='<div class="empty">هنوز منبع آموزشی بارگذاری نشده است.</div>';return}for(const item of d.documents){const row=document.createElement("div");row.className="doc-item";const info=document.createElement("div");const title=document.createElement("b");title.textContent=item.filename;const small=document.createElement("small");small.textContent=Math.round((item.size_bytes||0)/1024)+" کیلوبایت · "+(item.chunk_count||0)+" بخش";info.append(title,small);const del=document.createElement("button");del.className="danger";del.textContent="حذف";del.onclick=async()=>{if(!confirm("این منبع حذف شود؟"))return;try{await apiPost("/api/foxy-learning/documents/delete",{id:item.id});await loadDocuments();msg("منبع حذف شد.","good")}catch(e){msg(e.message,"err")}};row.append(info,del);root.appendChild(row)}}
async function loadAutoSuggest(){const d=await apiGet("/api/foxy-learning/auto-suggest");$("auto-suggest").checked=!!d.enabled;$("auto-suggest-meta").textContent=d.enabled?"فعال است؛ پیشنهادهای مناسب پس از بررسی مالک وارد حافظه می‌شوند.":"خاموش است؛ پیام‌های کاربران وارد صف پیشنهادها نمی‌شوند."}
async function loadKnowledge(){const d=await apiGet("/api/foxy-learning/knowledge");const root=$("knowledge-list");root.replaceChildren();if(!(d.items||[]).length){root.innerHTML='<div class="empty">حافظهٔ مشترک هنوز خالی است.</div>';return}for(const item of d.items){const box=document.createElement("div");box.className="memory-item";const head=document.createElement("div");head.className="row";const id=document.createElement("b");id.textContent="حافظه #"+item.id;id.style.fontSize="11px";const label=document.createElement("span");label.className="pill good";label.textContent="تأییدشده";head.append(id,label);const area=document.createElement("textarea");area.maxLength=1200;area.value=item.content||"";const actions=document.createElement("div");actions.className="actions";const save=document.createElement("button");save.textContent="ذخیرهٔ ویرایش";save.onclick=async()=>{setBusy(save,true,"در حال ذخیره...");try{await apiPost("/api/foxy-learning/knowledge/update",{id:item.id,content:area.value});msg("حافظه #"+item.id+" ویرایش شد.","good")}catch(e){msg(e.message,"err")}finally{setBusy(save,false)}};const del=document.createElement("button");del.className="danger";del.textContent="حذف حافظه";del.onclick=async()=>{if(!confirm("این مورد از حافظهٔ اصلی حذف شود؟"))return;try{await apiPost("/api/foxy-learning/knowledge/delete",{id:item.id});await loadKnowledge();msg("مورد حافظه حذف شد.","good")}catch(e){msg(e.message,"err")}};actions.append(save,del);box.append(head,area,actions);root.appendChild(box)}}
$("knowledge-add").onclick=async()=>{const area=$("knowledge-new");const content=area.value.trim();if(!content){msg("متن حافظه را ابتدا بنویس.","err");return}const button=$("knowledge-add");setBusy(button,true,"در حال ثبت...");try{const result=await apiPost("/api/foxy-learning/knowledge/add",{content});area.value="";await loadKnowledge();msg(result.message||"مطلب با موفقیت به حافظهٔ مشترک اضافه شد.","good")}catch(e){msg(e.message,"err")}finally{setBusy(button,false)}};
async function loadSuggestions(){const d=await apiGet("/api/foxy-learning/suggestions");const root=$("suggestions-list");root.replaceChildren();if(!(d.items||[]).length){root.innerHTML='<div class="empty">پیشنهاد در انتظار بررسی وجود ندارد.</div>';return}for(const item of d.items){const box=document.createElement("div");box.className="suggestion-item";const meta=document.createElement("small");meta.textContent="پیشنهاد #"+item.id+" · "+(item.source_platform||"ورودی")+" · "+(item.created_at||"");const body=document.createElement("p");body.textContent=item.content||"";const actions=document.createElement("div");actions.className="actions";const approve=document.createElement("button");approve.textContent="تأیید و یادگیری";approve.onclick=async()=>{setBusy(approve,true,"در حال انتقال...");try{await apiPost("/api/foxy-learning/suggestions/approve",{id:item.id});await Promise.all([loadSuggestions(),loadKnowledge()]);msg("پیشنهاد به حافظهٔ اصلی منتقل شد.","good")}catch(e){msg(e.message,"err")}finally{setBusy(approve,false)}};const reject=document.createElement("button");reject.className="danger";reject.textContent="رد پیشنهاد";reject.onclick=async()=>{try{await apiPost("/api/foxy-learning/suggestions/reject",{id:item.id});await loadSuggestions();msg("پیشنهاد حذف شد.","good")}catch(e){msg(e.message,"err")}};actions.append(approve,reject);box.append(meta,body,actions);root.appendChild(box)}}
async function loadLearningAll(){learningLoaded=true;const tasks=[loadTraining(),loadDocuments(),loadAutoSuggest(),loadKnowledge(),loadSuggestions()];const results=await Promise.allSettled(tasks);const failed=results.filter(x=>x.status==="rejected");if(failed.length)msg("بعضی بخش‌های یادگیری بارگذاری نشدند: "+failed.map(x=>x.reason.message).join(" · "),"err");else msg("همهٔ بخش‌های یادگیری بارگذاری شدند.","good")}
$("refresh-learning").onclick=async()=>{learningLoaded=false;const b=$("refresh-learning");setBusy(b,true,"در حال بارگیری...");try{await loadLearningAll()}finally{setBusy(b,false)}};
$("training-save").onclick=async()=>{const p=$("training-prompt").value;if(!p.trim()){msg("متن آموزش خالی است.","err");return}const b=$("training-save");setBusy(b,true,"در حال ذخیره در پایگاه داده...");try{const d=await apiPost("/api/foxy-learning/prompt",{prompt:p});applyTrainingMeta(d.meta||{});msg(d.message||"آموزش ذخیره شد.","good")}catch(e){msg(e.message,"err")}finally{setBusy(b,false)}};
$("training-view").onclick=async()=>{const b=$("training-view");setBusy(b,true,"در حال دریافت...");try{await loadTraining();msg("نسخهٔ ذخیره‌شده بارگذاری شد.","good")}catch(e){msg(e.message,"err")}finally{setBusy(b,false)}};
$("training-clear").onclick=async()=>{if(!confirm("دستورالعمل اصلی پاک شود؟"))return;const b=$("training-clear");setBusy(b,true,"در حال پاک‌کردن...");try{const d=await apiPost("/api/foxy-learning/clear",{confirm:"CLEAR"});$("training-prompt").value="";applyTrainingMeta(d.meta||{});msg(d.message||"آموزش پاک شد.","good")}catch(e){msg(e.message,"err")}finally{setBusy(b,false)}};
$("learning-upload").onclick=async()=>{const file=$("learning-file").files[0];if(!file){msg("ابتدا فایل را انتخاب کن.","err");return}if(file.size>20*1024*1024){msg("حداکثر حجم فایل ۲۰ مگابایت است.","err");return}const b=$("learning-upload");setBusy(b,true,"در حال ذخیره و قطعه‌بندی...");try{const content=await file.text();await apiPost("/api/foxy-learning/documents",{filename:file.name,content});$("learning-file").value="";await loadDocuments();msg("منبع در پایگاه داده ذخیره شد.","good")}catch(e){msg(e.message,"err")}finally{setBusy(b,false)}};
$("auto-suggest").onchange=async()=>{const input=$("auto-suggest");input.disabled=true;try{const d=await apiPost("/api/foxy-learning/auto-suggest",{enabled:input.checked});$("auto-suggest-meta").textContent=d.message;msg(d.message,"good")}catch(e){input.checked=!input.checked;msg(e.message,"err")}finally{input.disabled=false}};
$("refresh-memory").onclick=async()=>{const b=$("refresh-memory");setBusy(b,true,"در حال دریافت...");try{await Promise.all([loadKnowledge(),loadSuggestions()]);msg("حافظه و صف پیشنهادها تازه شدند.","good")}catch(e){msg(e.message,"err")}finally{setBusy(b,false)}};
$("refresh-suggestions").onclick=loadSuggestions;

const platformNames={soroush:"سروش‌پلاس",telegram:"تلگرام",rubika:"روبیکا"};
function renderDiagnostics(d){diagnosticsCache=d;const counts=d.platforms||{};const root=$("platform-cards");root.replaceChildren();for(const name of ["soroush","telegram","rubika"]){const v=counts[name]||{commands:0,messages:0,errors:0};const box=document.createElement("div");box.className="platform-card";const title=document.createElement("h3");title.textContent=(name==="soroush"?"🟦 ":name==="telegram"?"✈️ ":"💠 ")+platformNames[name];const stats=document.createElement("div");stats.className="platform-counts";for(const pair of [["فرمان",v.commands||0],["رویداد",v.messages||0],["خطا",v.errors||0]]){const s=document.createElement("span");s.textContent=pair[0]+": "+pair[1];stats.appendChild(s)}box.append(title,stats);root.appendChild(box)}
 const events=d.events||[];const filter=$("log-filter").value;const filtered=events.filter(x=>filter==="all"||x.platform===filter);const list=$("event-list");list.replaceChildren();if(!filtered.length){list.innerHTML='<div class="empty">برای این پیام‌رسان هنوز فرمان یا خطایی ثبت نشده است.</div>'}else for(const item of filtered){const row=document.createElement("div");row.className="event-item"+(item.event_type==="error"||item.status==="error"?" error":"");const plat=document.createElement("div");plat.className="platform";plat.textContent=platformNames[item.platform]||item.platform;const main=document.createElement("div");main.className="event-main";const label=item.event_type==="command"?"فرمان واردشده":item.event_type==="error"?"خطا":"وضعیت";const labelNode=document.createElement("b");labelNode.textContent=label;main.appendChild(labelNode);if(item.command){const commandNode=document.createElement("span");commandNode.textContent=" · "+item.command;main.appendChild(commandNode)}if(item.error_code){const codeLabel=document.createElement("span");codeLabel.textContent=" · کد: ";const code=document.createElement("code");code.textContent=item.error_code;main.append(codeLabel,code)}const time=document.createElement("time");time.textContent=item.created_at?new Date(item.created_at).toLocaleString("fa-IR"):"";row.append(plat,main,time);list.appendChild(row)}
 const errors=events.filter(x=>x.event_type==="error"||x.status==="error");$("last-error").textContent=errors.length?"آخرین خطای ثبت‌شده: "+(platformNames[errors[0].platform]||errors[0].platform)+" · "+(errors[0].error_code||"خطای نامشخص")+" · "+(errors[0].created_at||""):"آخرین خطای ثبت‌شده: هنوز خطایی گزارش نشده است.";
 const configuredTelegram=d.telegram_configured; const configuredRubika=d.rubika_configured;
 setPill($("telegram-badge"),configuredTelegram?"پیکربندی شده":"تنظیم نشده",configuredTelegram?"good":"warn");
 setPill($("rubika-badge"),configuredRubika?"پیکربندی شده":"تنظیم نشده",configuredRubika?"good":"warn");
 $("telegram-detail").textContent="فرمان‌ها: "+((counts.telegram||{}).commands||0)+" · خطاها: "+((counts.telegram||{}).errors||0);
 $("rubika-detail").textContent="فرمان‌ها: "+((counts.rubika||{}).commands||0)+" · خطاها: "+((counts.rubika||{}).errors||0);
}
async function loadDiagnostics(){const b=$("refresh-logs");if(b)setBusy(b,true,"در حال دریافت رویدادها...");try{const d=await apiGet("/api/foxy-userbot/diagnostics");renderDiagnostics(d);return d}catch(e){msg(e.message,"err");throw e}finally{if(b)setBusy(b,false)}}
$("refresh-diagnostics").onclick=loadDiagnostics;
$("refresh-logs").onclick=loadDiagnostics;
$("log-filter").onchange=()=>{if(diagnosticsCache)renderDiagnostics(diagnosticsCache)};


const broadcastPlatformNames={soroush:"سروش‌پلاس",telegram:"تلگرام",rubika:"روبیکا"};
async function loadBroadcastTargets(){
 const root=$("broadcast-targets-meta");
 if(root)root.textContent="در حال شمارش گروه‌های ثبت‌شده...";
 try{
  const d=await apiGet("/api/foxy-admin/broadcast/targets");
  broadcastTargets=d;
  const parts=Object.entries(d.platforms||{}).map(([key,item])=>{
   const state=item.available?"آمادهٔ ارسال":"ارسال‌گر در دسترس نیست";
   return (broadcastPlatformNames[key]||key)+": "+(item.groups||0)+" گروه · "+state;
  });
  root.textContent="مجموع گروه‌های ثبت‌شده: "+(d.total_groups||0)+" · "+parts.join(" | ");
 }catch(e){if(root)root.textContent=e.message;msg(e.message,"err")}
}
$("refresh-broadcast-targets").onclick=async()=>{const b=$("refresh-broadcast-targets");setBusy(b,true,"در حال شمارش...");try{await loadBroadcastTargets()}finally{setBusy(b,false)}};
$("broadcast-send").onclick=async()=>{
 const content=$("broadcast-text").value.trim();
 if(!content){msg("متن آپدیت را وارد کن.","err");return}
 if(content.length>3500){msg("متن پیام بیش از حد طولانی است.","err");return}
 if(!broadcastTargets)try{await loadBroadcastTargets()}catch{return}
 const total=Number(broadcastTargets?.total_groups||0);
 if(total<=0){msg("هیچ گروه ثبت‌شده‌ای برای ارسال پیدا نشد.","warn");return}
 if(!confirm("این پیام برای "+total+" گروه ثبت‌شده ارسال شود؟ پیام خصوصی کاربران شامل ارسال نیست."))return;
 const b=$("broadcast-send");setBusy(b,true,"در حال ارسال به گروه‌ها...");
 $("broadcast-result").textContent="ارسال شروع شد؛ نتیجه پس از پایان نمایش داده می‌شود.";
 try{
  const d=await apiPost("/api/foxy-admin/broadcast",{message:content});
  const parts=Object.entries(d.results||{}).map(([key,item])=>{
   const detail=(broadcastPlatformNames[key]||key)+": "+item.sent+"/"+item.targets+" ارسال موفق";
   return detail+(item.failed?"، "+item.failed+" ناموفق":"")+(item.unavailable?"، سرویس در دسترس نیست":"");
  });
  const result="ارسال به پایان رسید. "+parts.join(" | ");
  $("broadcast-result").textContent=result;
  const anyFailure=Object.values(d.results||{}).some(item=>item.failed||item.unavailable);
  msg(result,anyFailure?"warn":"good");
  await loadBroadcastTargets();
 }catch(e){$("broadcast-result").textContent=e.message;msg(e.message,"err")}
 finally{setBusy(b,false)}
};
window.addEventListener("DOMContentLoaded",()=>{refreshStatus();});
setInterval(()=>{if(!$("panel").classList.contains("hidden"))refreshStatus()},20000);
</script>
</body></html>"""


def _check_host(request: Request, require_origin: bool = False) -> None:
    host = request.headers.get("host", "").split(":")[0].lower()
    if host != PUBLIC_HOST:
        raise HTTPException(status_code=403, detail="نشانی پنل معتبر نیست.")
    if require_origin and request.headers.get("origin", "").rstrip("/") != PUBLIC_URL:
        raise HTTPException(status_code=403, detail="درخواست از مبدأ مجاز ارسال نشده است.")


_failed_admin_attempts: deque[float] = deque()
_admin_sessions: dict[str, float] = {}


def _admin_password() -> str:
    password = os.getenv("FOXY_USERBOT_ADMIN_PASSWORD", "")
    if len(password) < 12:
        raise HTTPException(status_code=503, detail="رمز مدیریتی پنل در تنظیمات Render تنظیم نشده یا کمتر از ۱۲ نویسه است.")
    return password


def _require_admin(request: Request) -> str:
    _check_host(request)
    token = request.cookies.get(COOKIE_NAME, "")
    expires = _admin_sessions.get(token, 0)
    if not token or expires < time.monotonic():
        _admin_sessions.pop(token, None)
        raise HTTPException(status_code=401, detail="ابتدا وارد پنل شو.")
    _admin_sessions[token] = time.monotonic() + COOKIE_TTL
    return token


def _fernet() -> Fernet:
    """Load and validate the session encryption key without exposing its value."""
    key = os.getenv("FOXY_USERBOT_SESSION_KEY", "").strip()
    if not key:
        raise RuntimeError("FOXY_USERBOT_SESSION_KEY is not configured")
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise RuntimeError(
            "FOXY_USERBOT_SESSION_KEY is invalid; generate a Fernet key and set it in Render"
        ) from exc


def _connect_db():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not configured")
    return psycopg.connect(DATABASE_URL, connect_timeout=12)


def _ensure_table() -> None:
    with _connect_db() as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS foxy_soroush_userbot_session (
                slot SMALLINT PRIMARY KEY CHECK (slot = 1),
                encrypted_session BYTEA NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )"""
        )


def _read_session() -> bytes | None:
    with _connect_db() as conn:
        row = conn.execute(
            "SELECT encrypted_session FROM foxy_soroush_userbot_session WHERE slot = 1"
        ).fetchone()
        return bytes(row[0]) if row else None


def _restore_session() -> bool:
    encrypted = _read_session()
    if encrypted is None:
        return False
    raw = _fernet().decrypt(encrypted)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    restore_file = SESSION_FILE.with_name(SESSION_FILE.name + ".restore")
    try:
        restore_file.write_bytes(raw)
        with sqlite3.connect(f"file:{restore_file}?mode=ro", uri=True) as db:
            result = db.execute("PRAGMA integrity_check").fetchone()
        if not result or result[0] != "ok":
            raise RuntimeError("Stored Soroush session is corrupt")
        os.chmod(restore_file, 0o600)
        os.replace(restore_file, SESSION_FILE)
    finally:
        restore_file.unlink(missing_ok=True)
    return True


def _store_session() -> None:
    if not SESSION_FILE.exists():
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(prefix="foxy-session-", suffix=".sqlite3")
    os.close(fd)
    try:
        with sqlite3.connect(str(SESSION_FILE), timeout=10) as src:
            with sqlite3.connect(temp_path, timeout=10) as dst:
                src.backup(dst)
        encrypted = _fernet().encrypt(Path(temp_path).read_bytes())
        with _connect_db() as conn:
            conn.execute(
                """INSERT INTO foxy_soroush_userbot_session
                   (slot, encrypted_session, updated_at) VALUES (1, %s, NOW())
                   ON CONFLICT (slot) DO UPDATE SET
                   encrypted_session=EXCLUDED.encrypted_session, updated_at=NOW()""",
                (encrypted,),
            )
    finally:
        try:
            os.unlink(temp_path)
        except OSError:
            pass


class HostedUserBot:
    def __init__(self) -> None:
        self.client = None
        self.login_task: asyncio.Task | None = None
        self.runner_task: asyncio.Task | None = None
        self.sync_task: asyncio.Task | None = None
        self.code_future: asyncio.Future | None = None
        self.password_future: asyncio.Future | None = None
        self.save_lock = asyncio.Lock()
        self.stopping = False
        self.events_received = 0
        self.events_processed = 0
        self.events_failed = 0
        self.last_event_at = ""
        self.last_error = ""
        self.reconnect_count = 0
        self.state: dict[str, Any] = {
            "status": "setup_required",
            "message": "اتصال PostgreSQL و کلید رمزگذاری نشست باید در Render آماده باشند.",
            "account_name": "",
            "account_id": "",
        }

    def is_active(self) -> bool:
        return (
            self.client is not None
            and self.runner_task is not None
            and not self.runner_task.done()
        )

    def is_connected(self) -> bool:
        if not self.is_active():
            return False
        try:
            return bool(self.client._client.is_connected())
        except Exception:
            return False

    def status(self) -> dict[str, Any]:
        return {
            **{
                key: str(self.state.get(key, ""))
                for key in ("status", "message", "account_name", "account_id")
            },
            "connected": self.is_connected(),
            "events_received": self.events_received,
            "events_processed": self.events_processed,
            "events_failed": self.events_failed,
            "last_event_at": self.last_event_at,
            "last_error": self.last_error,
            "reconnect_count": self.reconnect_count,
        }

    def public_status(self) -> dict[str, Any]:
        """A reduced health summary; never expose account IDs or names publicly."""
        return {
            "status": str(self.state.get("status", "unknown")),
            "connected": self.is_connected(),
            "events_received": self.events_received,
            "last_event_at": self.last_event_at,
        }

    def record_event(self, stage: str, error_type: str | None = None) -> None:
        if stage == "received":
            self.events_received += 1
            self.last_event_at = datetime.now(timezone.utc).isoformat()
        elif stage == "processed":
            self.events_processed += 1
        elif stage == "error":
            self.events_failed += 1
            self.last_error = str(error_type or "MessageHandlerError")[:80]
            try:
                asyncio.get_running_loop().create_task(
                    asyncio.to_thread(
                        record_platform_event, "soroush", "error",
                        status="error", error_code=self.last_error,
                    )
                )
            except RuntimeError:
                pass

    async def set_state(self, status: str, message: str, **extra: Any) -> None:
        self.state.update({"status": status, "message": message, **extra})

    async def save_session(self) -> None:
        async with self.save_lock:
            await asyncio.to_thread(_store_session)

    async def _safe_stop(self, client) -> None:
        if client is None:
            return
        try:
            if getattr(client, "_started", False):
                await client.stop()
            else:
                low_level = getattr(client, "_client", None)
                if low_level is not None and low_level.is_connected():
                    await low_level.disconnect()
        except Exception as exc:
            logger.debug("UserBot disconnect cleanup failed (%s)", type(exc).__name__)

    async def startup(self) -> None:
        if not DATABASE_URL:
            await self.set_state("setup_required", "اتصال DATABASE_URL برای ذخیره امن نشست لازم است.")
            return
        try:
            # Validate encryption before trying to restore or accepting a phone/OTP.
            _fernet()
            await asyncio.to_thread(_ensure_table)
            restored = await asyncio.to_thread(_restore_session)
        except InvalidToken:
            logger.warning("Stored UserBot session cannot be decrypted with the configured key")
            await self.set_state(
                "login_required",
                "نشست قبلی با کلید فعلی باز نشد؛ حساب را دوباره از پنل متصل کن.",
            )
            return
        except Exception as exc:
            logger.warning("Hosted UserBot storage setup failed (%s)", type(exc).__name__)
            if "FOXY_USERBOT_SESSION_KEY is invalid" in str(exc):
                await self.set_state(
                    "setup_required",
                    "کلید رمزگذاری نشست معتبر نیست؛ یک Fernet key معتبر در Render تنظیم کن.",
                )
            else:
                await self.set_state(
                    "storage_unavailable",
                    "پایگاه داده یا کلید رمزگذاری در دسترس نیست؛ تنظیمات Render را بررسی کن.",
                )
            return

        if not restored:
            await self.set_state("login_required", "رمز مدیریتی پنل را وارد کن و سپس حساب را متصل کن.")
            return

        client = build_client()
        self.client = client
        try:
            await client._client.connect()
            if not await client._client.is_user_authorized():
                await self._safe_stop(client)
                self.client = None
                await self.set_state("login_required", "نشست قبلی معتبر نیست؛ دوباره وارد شو.")
                return
            client._started = True
            me = await client.get_me()
            if not isinstance(me, dict) or me.get("is_bot") is True:
                raise RuntimeError("Stored identity is not a personal account")
            await self.activate(client, me)
            await self.set_state(
                "connected",
                "نشست ذخیره‌شده بازیابی شد؛ FOXY به حساب شخصی متصل است.",
                account_name=self._name(me),
                account_id=str(me.get("id", "")),
            )
            logger.info("Hosted UserBot session restored and handlers registered")
        except Exception as exc:
            logger.warning("Could not resume hosted UserBot session (%s)", type(exc).__name__)
            await self._safe_stop(client)
            self.client = None
            await self.set_state("login_required", "نشست قبلی بازیابی نشد؛ دوباره وارد شو.")

    @staticmethod
    def _name(me: dict[str, Any]) -> str:
        return " ".join(
            x for x in (str(me.get("first_name") or ""), str(me.get("last_name") or "")) if x
        ).strip() or "حساب شخصی"

    async def activate(self, client, me: dict[str, Any]) -> None:
        # Attach once. The same handlers remain registered across socket reconnects.
        register_handlers(client, int(me["id"]), me, on_event=self.record_event)
        self.client = client
        if self.runner_task is None or self.runner_task.done():
            self.runner_task = asyncio.create_task(
                self._connection_supervisor(client, me),
                name="foxy-soroush-connection-supervisor",
            )
        if self.sync_task is None or self.sync_task.done():
            self.sync_task = asyncio.create_task(
                self._sync_loop(),
                name="foxy-soroush-session-snapshot",
            )

    async def _connection_supervisor(self, client, me: dict[str, Any]) -> None:
        """Watch the Soroush socket and reconnect after transient network failures."""
        low_level = client._client
        attempt = 0
        while not self.stopping and self.client is client:
            watch_task: asyncio.Task | None = None
            try:
                if not low_level.is_connected():
                    await low_level.connect()

                if not await low_level.is_user_authorized():
                    await self.set_state(
                        "login_required",
                        "نشست سروش دیگر مجاز نیست؛ لازم است دوباره وارد حساب شوی.",
                    )
                    await self._safe_stop(client)
                    self.client = None
                    return

                client._started = True
                attempt = 0
                self.last_error = ""
                await self.set_state(
                    "connected",
                    "اتصال سروش برقرار است؛ FOXY پیام‌های این حساب را بررسی می‌کند.",
                    account_name=self._name(me),
                    account_id=str(me.get("id", "")),
                )
                logger.info("Soroush UserBot socket connected; event handler is active")

                # run_until_disconnected is the library's documented event loop.
                # A periodic get_me check detects half-open sockets without reading
                # chat content or collecting messages outside this account.
                watch_task = asyncio.create_task(client.run_until_disconnected())
                while not self.stopping and not watch_task.done():
                    try:
                        await asyncio.wait_for(asyncio.shield(watch_task), timeout=45)
                    except asyncio.TimeoutError:
                        if not low_level.is_connected():
                            break
                        await asyncio.wait_for(client.get_me(), timeout=15)

                if self.stopping:
                    return
                if watch_task.done():
                    # Propagate a socket exception to the reconnect handler.
                    await watch_task
                raise ConnectionError("Soroush connection ended")

            except asyncio.CancelledError:
                if watch_task is not None and not watch_task.done():
                    watch_task.cancel()
                    await asyncio.gather(watch_task, return_exceptions=True)
                raise
            except Exception as exc:
                if watch_task is not None and not watch_task.done():
                    watch_task.cancel()
                    await asyncio.gather(watch_task, return_exceptions=True)
                if self.stopping or self.client is not client:
                    return

                attempt += 1
                self.reconnect_count += 1
                self.last_error = type(exc).__name__
                delay = min(60, 2 ** min(attempt, 6))
                try:
                    await asyncio.to_thread(
                        record_platform_event, "soroush", "error",
                        status="reconnecting", error_code=type(exc).__name__,
                    )
                except Exception:
                    pass
                logger.warning(
                    "Soroush UserBot connection lost; reconnect attempt=%s delay=%ss error=%s",
                    attempt,
                    delay,
                    type(exc).__name__,
                )
                await self.set_state(
                    "reconnecting",
                    f"اتصال سروش قطع شد؛ تلاش مجدد خودکار در {delay} ثانیه انجام می‌شود.",
                    account_name=self._name(me),
                    account_id=str(me.get("id", "")),
                )
                await asyncio.sleep(delay)

    async def _sync_loop(self) -> None:
        while not self.stopping and self.client is not None:
            await asyncio.sleep(90)
            try:
                await self.save_session()
            except Exception as exc:
                self.last_error = type(exc).__name__
                logger.warning("Session snapshot failed (%s)", type(exc).__name__)

    async def begin_login(self, phone: str) -> None:
        if self.login_task and not self.login_task.done():
            raise HTTPException(status_code=409, detail="یک فرایند ورود در حال انجام است.")
        if self.is_active():
            raise HTTPException(status_code=409, detail="حسابی از قبل متصل یا در حال بازیابی است.")
        if self.state["status"] in {"setup_required", "storage_unavailable"}:
            raise HTTPException(status_code=503, detail=self.state["message"])
        if not re.fullmatch(r"\+[1-9]\d{6,14}", phone):
            raise HTTPException(status_code=400, detail="شماره را با کد کشور و علامت + وارد کن.")
        try:
            _fernet()
        except Exception as exc:
            await self.set_state(
                "setup_required",
                "کلید رمزگذاری نشست معتبر نیست؛ در Render یک Fernet key معتبر تنظیم کن.",
            )
            raise HTTPException(
                status_code=503,
                detail="کلید رمزگذاری نشست در Render معتبر نیست؛ ورود را تا اصلاح آن شروع نکن.",
            ) from exc
        self.stopping = False
        await self.set_state(
            "login_starting",
            "در حال آماده‌سازی اتصال به سروش؛ لطفاً صفحه را باز نگه دار.",
        )
        self.login_task = asyncio.create_task(self._authenticate(phone))

    async def _authenticate(self, phone: str) -> None:
        client = None
        self.client = None
        loop = asyncio.get_running_loop()
        self.code_future = loop.create_future()
        self.password_future = loop.create_future()
        stage = "create_client"

        async def get_code() -> str:
            await self.set_state("code_required", "کد ورود ارسال شد؛ آن را فقط در همین پنل وارد کن.")
            if self.code_future is None:
                raise RuntimeError("Login code callback is no longer active")
            return await self.code_future

        async def get_password() -> str:
            await self.set_state("password_required", "رمز دومرحله‌ای را فقط در همین پنل وارد کن.")
            if self.password_future is None:
                raise RuntimeError("Login password callback is no longer active")
            return await self.password_future

        try:
            stage = "create_client"
            client = build_client()
            self.client = client

            stage = "validate_encryption_key"
            _fernet()

            stage = "authenticate_account"
            # SplusLib 2.1.0's wrapper returns is_user_authorized() without
            # awaiting it. Call the underlying documented start coroutine and
            # explicitly await the authorization check to avoid a false-positive
            # "connected" state.
            await client._client.start(
                phone=phone,
                password=get_password,
                code_callback=get_code,
                max_attempts=5,
            )
            if not await client._client.is_user_authorized():
                raise RuntimeError("Soroush did not authorize the personal account")
            client._started = True

            stage = "read_account_identity"
            me = await client.get_me()
            if not isinstance(me, dict) or me.get("is_bot") is True:
                raise RuntimeError("Authenticated identity is not a personal account")
            expected = re.sub(r"\D", "", phone)
            actual = re.sub(r"\D", "", str(me.get("phone") or ""))
            if expected and actual and expected.lstrip("0") != actual.lstrip("0"):
                raise RuntimeError("Authenticated account does not match phone")

            stage = "encrypt_and_save_session"
            if not SESSION_FILE.exists():
                raise RuntimeError("Soroush session file was not created")
            await self.save_session()

            stage = "register_message_handler"
            await self.activate(client, me)
            await self.set_state(
                "connected",
                "ورود موفق بود؛ حساب شخصی متصل شد و دریافت پیام فعال است.",
                account_name=self._name(me),
                account_id=str(me.get("id", "")),
            )
            logger.info("Hosted Soroush UserBot authenticated; handlers registered")
        except Exception as exc:
            logger.warning(
                "Hosted UserBot login failed at stage=%s exception_type=%s",
                stage,
                type(exc).__name__,
            )
            await self._safe_stop(client)
            self.client = None
            self.runner_task = None
            if self.sync_task is not None:
                self.sync_task.cancel()
                await asyncio.gather(self.sync_task, return_exceptions=True)
                self.sync_task = None

            if stage == "encrypt_and_save_session":
                await self.set_state(
                    "storage_unavailable",
                    "ورود انجام شد، اما ذخیره امن نشست در PostgreSQL کامل نشد؛ تنظیمات DATABASE_URL و کلید Fernet را بررسی کن.",
                )
            elif stage == "validate_encryption_key":
                await self.set_state(
                    "setup_required",
                    "کلید رمزگذاری نشست معتبر نیست؛ یک Fernet key معتبر در Render تنظیم کن.",
                )
            else:
                await self.set_state(
                    "error",
                    "اتصال کامل نشد. مرحله خطا در گزارش سرور ثبت شده؛ وضعیت پنل را بررسی کن و دوباره وارد شو.",
                )
        finally:
            self.code_future = None
            self.password_future = None

    async def submit_code(self, code: str) -> None:
        if self.state["status"] != "code_required" or self.code_future is None:
            raise HTTPException(status_code=409, detail="در حال حاضر کد ورود درخواست نشده است.")
        if not re.fullmatch(r"\d{4,8}", code):
            raise HTTPException(status_code=400, detail="کد باید ۴ تا ۸ رقم باشد.")
        if not self.code_future.done():
            self.code_future.set_result(code)

    async def submit_password(self, password: str) -> None:
        if self.state["status"] != "password_required" or self.password_future is None:
            raise HTTPException(status_code=409, detail="در حال حاضر رمز دومرحله‌ای درخواست نشده است.")
        if not password or len(password) > 256:
            raise HTTPException(status_code=400, detail="رمز واردشده معتبر نیست.")
        if not self.password_future.done():
            self.password_future.set_result(password)

    async def shutdown(self) -> None:
        self.stopping = True
        if self.client is not None:
            try:
                await self.save_session()
            except Exception as exc:
                logger.warning("Final session snapshot failed (%s)", type(exc).__name__)
            await self._safe_stop(self.client)

        tasks = [
            task for task in (
                self.sync_task, self.runner_task, self.login_task
            ) if task and not task.done()
        ]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.client = None
        self.runner_task = None
        self.sync_task = None


manager = HostedUserBot()


def install_hosted_userbot(app: FastAPI) -> None:
    @app.get("/soroush-login", response_class=HTMLResponse)
    async def userbot_page(request: Request):
        _check_host(request)
        return HTMLResponse(PAGE, headers={
            "Cache-Control": "no-store",
            "Pragma": "no-cache",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        })

    @app.post("/api/foxy-userbot/admin")
    async def admin_login(request: Request):
        _check_host(request, require_origin=True)
        password = _admin_password()
        now = time.monotonic()
        while _failed_admin_attempts and now - _failed_admin_attempts[0] > 900:
            _failed_admin_attempts.popleft()
        if len(_failed_admin_attempts) >= 8:
            raise HTTPException(status_code=429, detail="تلاش‌های زیاد؛ ۱۵ دقیقه بعد دوباره امتحان کن.")
        body = await request.json()
        supplied = str(body.get("password") or "")
        if len(supplied) > 256 or not hmac.compare_digest(supplied, password):
            _failed_admin_attempts.append(now)
            raise HTTPException(status_code=401, detail="رمز مدیریتی نادرست است.")
        _failed_admin_attempts.clear()
        _admin_sessions.clear()
        token = secrets.token_urlsafe(32)
        _admin_sessions[token] = time.monotonic() + COOKIE_TTL
        response = JSONResponse({"ok": True})
        response.set_cookie(COOKIE_NAME, token, max_age=COOKIE_TTL, httponly=True,
                            secure=True, samesite="strict", path="/")
        return response

    @app.get("/api/foxy-userbot/status")
    async def userbot_status(request: Request):
        _require_admin(request)
        from ai_service import health_status as ai_health_status
        return JSONResponse(
            {**manager.status(), "ai": ai_health_status()},
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/foxy-userbot/login/start")
    async def login_start(request: Request):
        _require_admin(request)
        _check_host(request, require_origin=True)
        body = await request.json()
        await manager.begin_login(str(body.get("phone") or "").strip())
        return {"ok": True, "message": "درخواست ورود ثبت شد؛ در حال آماده‌سازی اتصال به سروش..."}

    @app.post("/api/foxy-userbot/login/code")
    async def login_code(request: Request):
        _require_admin(request)
        _check_host(request, require_origin=True)
        body = await request.json()
        await manager.submit_code(str(body.get("code") or "").strip())
        return {"ok": True}

    @app.post("/api/foxy-userbot/login/password")
    async def login_password(request: Request):
        _require_admin(request)
        _check_host(request, require_origin=True)
        body = await request.json()
        await manager.submit_password(str(body.get("password") or ""))
        return {"ok": True}

    @app.get("/api/foxy-learning/prompt")
    async def learning_prompt_get(request: Request):
        _require_admin(request)
        from storage import get_training_prompt, get_training_prompt_meta
        prompt, meta = await asyncio.gather(
            asyncio.to_thread(get_training_prompt),
            asyncio.to_thread(get_training_prompt_meta),
        )
        return JSONResponse(
            {"prompt": prompt, "meta": meta},
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/foxy-learning/prompt")
    async def learning_prompt_save(request: Request):
        _require_admin(request)
        _check_host(request, require_origin=True)
        from storage import set_training_prompt
        from ai_service import invalidate_training_context_cache
        body = await request.json()
        prompt = str(body.get("prompt") or "")
        try:
            meta = await asyncio.to_thread(set_training_prompt, prompt)
        except ValueError as exc:
            code = str(exc)
            detail = {
                "TRAINING_PROMPT_EMPTY": "متن آموزش نمی‌تواند خالی باشد.",
                "TRAINING_PROMPT_TOO_LARGE": "متن آموزش بیش از سقف مجاز ۵۰۰ هزار نویسه است.",
            }.get(code, "اعتبارسنجی آموزش ناموفق بود.")
            raise HTTPException(status_code=400, detail=detail) from exc
        invalidate_training_context_cache()
        return JSONResponse(
            {"ok": True, "message": "آموزش فاکسی با موفقیت ذخیره شد", "meta": meta},
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/foxy-learning/clear")
    async def learning_prompt_clear(request: Request):
        _require_admin(request)
        _check_host(request, require_origin=True)
        body = await request.json()
        if body.get("confirm") != "CLEAR":
            raise HTTPException(status_code=400, detail="تأیید پاک‌کردن معتبر نیست.")
        from storage import clear_training_prompt
        from ai_service import invalidate_training_context_cache
        meta = await asyncio.to_thread(clear_training_prompt)
        invalidate_training_context_cache()
        return {"ok": True, "message": "آموزش قبلی پاک شد.", "meta": meta}

    @app.get("/api/foxy-learning/documents")
    async def learning_documents_get(request: Request):
        _require_admin(request)
        from storage import list_learning_documents
        data = await asyncio.to_thread(list_learning_documents)
        used = int(data.get("used_bytes", 0))
        quota = int(data.get("quota_bytes", 500 * 1024 * 1024))
        return JSONResponse({
            "documents": data.get("documents", []),
            "used_mb": round(used / (1024 * 1024), 2),
            "quota_mb": round(quota / (1024 * 1024), 2),
        }, headers={"Cache-Control": "no-store"})

    @app.post("/api/foxy-learning/documents")
    async def learning_documents_save(request: Request):
        _require_admin(request)
        _check_host(request, require_origin=True)
        from storage import save_learning_document
        body = await request.json()
        filename = Path(str(body.get("filename") or "document.txt")).name
        suffix = Path(filename).suffix.casefold()
        if suffix not in {".txt", ".md", ".csv", ".json", ".html", ".xml"}:
            raise HTTPException(status_code=415, detail="این نوع فایل پشتیبانی نمی‌شود؛ فایل متنی، MD، CSV، JSON یا HTML انتخاب کن.")
        content = str(body.get("content") or "")
        if len(content.encode("utf-8")) > 20 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="حجم فایل در این پنل حداکثر ۲۰ مگابایت است.")
        try:
            result = await asyncio.to_thread(save_learning_document, filename, content, created_by=0)
        except ValueError as exc:
            code = str(exc)
            detail = {
                "LEARNING_DOCUMENT_EMPTY": "فایل یا متن خالی است.",
                "LEARNING_DOCUMENT_TOO_LARGE": "حجم فایل بیش از حد مجاز است.",
                "LEARNING_STORAGE_QUOTA_EXCEEDED": "سهمیهٔ ذخیره‌سازی آموزشی پر شده است.",
            }.get(code, "ذخیرهٔ منبع آموزشی ناموفق بود.")
            raise HTTPException(status_code=400, detail=detail) from exc
        return JSONResponse({"ok": True, **result}, headers={"Cache-Control": "no-store"})

    @app.post("/api/foxy-learning/documents/delete")
    async def learning_documents_delete(request: Request):
        _require_admin(request)
        _check_host(request, require_origin=True)
        body = await request.json()
        from storage import delete_learning_document
        try:
            document_id = int(body.get("id"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="شناسهٔ منبع معتبر نیست.")
        if not await asyncio.to_thread(delete_learning_document, document_id):
            raise HTTPException(status_code=404, detail="منبع آموزشی پیدا نشد.")
        return {"ok": True}

    @app.get("/api/foxy-userbot/diagnostics")
    async def userbot_diagnostics(request: Request):
        _require_admin(request)
        from storage import list_platform_events, get_platform_event_counts
        events, counts = await asyncio.gather(
            asyncio.to_thread(list_platform_events, 120),
            asyncio.to_thread(get_platform_event_counts),
        )
        return JSONResponse({
            "platforms": counts,
            "soroush": manager.status(),
            "telegram_configured": bool(os.getenv("TELEGRAM_BOT_TOKEN", "").strip()),
            "rubika_configured": bool(os.getenv("RUBIKA_BOT_TOKEN", "").strip()),
            "events": events,
        }, headers={"Cache-Control": "no-store"})

    @app.get("/api/foxy-learning/auto-suggest")
    async def learning_auto_suggest_get(request: Request):
        _require_admin(request)
        from storage import is_auto_suggest_enabled
        enabled = await asyncio.to_thread(is_auto_suggest_enabled)
        return JSONResponse({"enabled": enabled}, headers={"Cache-Control": "no-store"})

    @app.post("/api/foxy-learning/auto-suggest")
    async def learning_auto_suggest_set(request: Request):
        _require_admin(request)
        _check_host(request, require_origin=True)
        from storage import set_auto_suggest_enabled
        body = await request.json()
        enabled = bool(body.get("enabled"))
        await asyncio.to_thread(set_auto_suggest_enabled, enabled)
        return {"ok": True, "enabled": enabled,
                "message": "پیشنهادگیری هوشمند روشن شد؛ موارد ابتدا برای بررسی مالک ذخیره می‌شوند."
                if enabled else "پیشنهادگیری هوشمند خاموش شد."}

    @app.get("/api/foxy-learning/knowledge")
    async def learning_knowledge_get(request: Request):
        _require_admin(request)
        from storage import get_shared_knowledge
        items = await asyncio.to_thread(get_shared_knowledge, 50)
        return JSONResponse({"items": items}, headers={"Cache-Control": "no-store"})

    @app.post("/api/foxy-learning/knowledge/add")
    async def learning_knowledge_add(request: Request):
        _require_admin(request)
        _check_host(request, require_origin=True)
        from storage import add_shared_knowledge
        from ai_service import invalidate_training_context_cache
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="بدنهٔ درخواست معتبر نیست.") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="درخواست معتبر نیست.")
        content = str(body.get("content") or "").strip()
        if not content:
            raise HTTPException(status_code=400, detail="متن حافظه نمی‌تواند خالی باشد.")
        if len(content) > 1200:
            raise HTTPException(status_code=400, detail="هر مورد حافظه حداکثر ۱۲۰۰ نویسه است.")
        owner_id = int(OWNER_IDS[0]) if OWNER_IDS else 0
        item_id = await asyncio.to_thread(add_shared_knowledge, content, owner_id)
        invalidate_training_context_cache()
        return JSONResponse(
            {"ok": True, "id": item_id, "message": "✅ مطلب به حافظهٔ مشترک اضافه شد و از درخواست‌های بعدی AI استفاده می‌شود."},
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/foxy-learning/knowledge/update")
    async def learning_knowledge_update(request: Request):
        _require_admin(request)
        _check_host(request, require_origin=True)
        from storage import update_shared_knowledge
        body = await request.json()
        try:
            item_id = int(body.get("id"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="شناسهٔ حافظه معتبر نیست.")
        content = str(body.get("content") or "").strip()
        try:
            updated = await asyncio.to_thread(update_shared_knowledge, item_id, content)
        except ValueError as exc:
            detail = {
                "SHARED_KNOWLEDGE_EMPTY": "متن حافظه نمی‌تواند خالی باشد.",
                "SHARED_KNOWLEDGE_TOO_LARGE": "هر مورد حافظه حداکثر ۱۲۰۰ نویسه است.",
            }.get(str(exc), "ویرایش حافظه ناموفق بود.")
            raise HTTPException(status_code=400, detail=detail) from exc
        if not updated:
            raise HTTPException(status_code=404, detail="مورد حافظه پیدا نشد.")
        from ai_service import invalidate_training_context_cache
        invalidate_training_context_cache()
        return {"ok": True, "message": "حافظه با موفقیت ویرایش شد."}

    @app.post("/api/foxy-learning/knowledge/delete")
    async def learning_knowledge_delete(request: Request):
        _require_admin(request)
        _check_host(request, require_origin=True)
        from storage import delete_shared_knowledge
        body = await request.json()
        try:
            item_id = int(body.get("id"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="شناسهٔ حافظه معتبر نیست.")
        deleted = await asyncio.to_thread(delete_shared_knowledge, item_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="مورد حافظه پیدا نشد.")
        from ai_service import invalidate_training_context_cache
        invalidate_training_context_cache()
        return {"ok": True}

    @app.get("/api/foxy-learning/suggestions")
    async def learning_suggestions_get(request: Request):
        _require_admin(request)
        from storage import get_knowledge_suggestions
        items = await asyncio.to_thread(get_knowledge_suggestions, 50)
        return JSONResponse({"items": items}, headers={"Cache-Control": "no-store"})

    @app.post("/api/foxy-learning/suggestions/approve")
    async def learning_suggestion_approve(request: Request):
        _require_admin(request)
        _check_host(request, require_origin=True)
        from storage import approve_knowledge_suggestion
        body = await request.json()
        try:
            item_id = int(body.get("id"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="شناسهٔ پیشنهاد معتبر نیست.")
        owner_id = int(OWNER_IDS[0]) if OWNER_IDS else 0
        approved = await asyncio.to_thread(approve_knowledge_suggestion, item_id, owner_id)
        if not approved:
            raise HTTPException(status_code=404, detail="پیشنهاد پیدا نشد یا قبلاً بررسی شده است.")
        return {"ok": True, "message": "پیشنهاد تأیید و به حافظهٔ اصلی منتقل شد."}

    @app.post("/api/foxy-learning/suggestions/reject")
    async def learning_suggestion_reject(request: Request):
        _require_admin(request)
        _check_host(request, require_origin=True)
        from storage import reject_knowledge_suggestion
        body = await request.json()
        try:
            item_id = int(body.get("id"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="شناسهٔ پیشنهاد معتبر نیست.")
        rejected = await asyncio.to_thread(reject_knowledge_suggestion, item_id)
        if not rejected:
            raise HTTPException(status_code=404, detail="پیشنهاد پیدا نشد یا قبلاً بررسی شده است.")
        return {"ok": True}

    @asynccontextmanager
    async def lifespan_with_userbot(application: FastAPI):
        await manager.startup()
        try:
            yield
        finally:
            await manager.shutdown()

    previous = app.router.lifespan_context

    @asynccontextmanager
    async def combined_lifespan(application: FastAPI):
        async with previous(application):
            async with lifespan_with_userbot(application):
                yield

    app.router.lifespan_context = combined_lifespan
