"""CRM dashboard (Arabic, right-to-left) served at /crm. Protected by HTTP Basic auth."""

import csv
import hmac
import io
from datetime import datetime, timezone
from html import escape
from urllib.parse import urlencode, urlparse

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from openpyxl import load_workbook
from sqlalchemy import func, or_, select

from app.config import Settings, get_settings
from app.crm import (
    CHANNEL_AR,
    LEAD_STATUS_AR,
    LEAD_STATUSES,
    REQUEST_CATEGORY_AR,
    REQUEST_STATUS_AR,
    REQUEST_STATUSES,
    TYPE_AR,
    lead_messages,
    normalize_phone,
)
from app.database import SessionLocal
from app.models import Lead, Message, Tenant, TenantRequest

router = APIRouter(prefix="/crm")
_basic = HTTPBasic(realm="Bait Al-Minhaj CRM")


def require_user(
    request: Request,
    credentials: HTTPBasicCredentials = Depends(_basic),
    settings: Settings = Depends(get_settings),
) -> str:
    if not settings.crm_password:
        raise HTTPException(status_code=503, detail="CRM is disabled: set CRM_PASSWORD")
    ok_user = hmac.compare_digest(credentials.username.encode(), settings.crm_username.encode())
    ok_pass = hmac.compare_digest(credentials.password.encode(), settings.crm_password.encode())
    if not (ok_user and ok_pass):
        raise HTTPException(status_code=401, detail="Unauthorized", headers={"WWW-Authenticate": "Basic"})
    # Basic same-origin check for form posts (protects against cross-site form submissions).
    if request.method == "POST":
        origin = request.headers.get("origin") or request.headers.get("referer")
        if origin and urlparse(origin).netloc != request.url.netloc:
            raise HTTPException(status_code=403, detail="Cross-site request blocked")
    return credentials.username


# ---------------------------------------------------------------------------
# Layout
# ---------------------------------------------------------------------------
CSS = """
:root{--blue:#0b3fd8;--deep:#0a2c96;--green:#2f9b14;--ink:#0d1b33;--mute:#5b6880;--line:#e7ecf3;--tint:#f5f8ff}
*{box-sizing:border-box}body{margin:0;font:15px/1.6 "IBM Plex Sans Arabic",Tahoma,Arial,sans-serif;color:var(--ink);background:var(--tint)}
a{color:var(--blue);text-decoration:none}a:hover{text-decoration:underline}
header{background:#fff;border-bottom:4px solid;border-image:linear-gradient(270deg,var(--green) 0 30%,var(--blue) 30%) 1;position:sticky;top:0;z-index:5}
.nav{max-width:1280px;margin:auto;display:flex;gap:6px;align-items:center;padding:10px 18px;flex-wrap:wrap}
.nav b{font-size:18px;color:var(--deep);margin-inline-end:auto}
.nav a{padding:8px 14px;border-radius:999px;color:var(--mute);font-weight:600}.nav a.on{background:var(--blue);color:#fff}
main{max-width:1280px;margin:auto;padding:22px 18px 60px}
h1{font-size:24px;margin:0 0 16px}h2{font-size:18px;margin:0 0 12px}
.card{background:#fff;border:1px solid var(--line);border-radius:16px;padding:18px;margin-bottom:16px}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px;margin-bottom:16px}
.stat{background:#fff;border:1px solid var(--line);border-radius:14px;padding:12px 14px}.stat b{display:block;font-size:24px;color:var(--blue)}.stat span{color:var(--mute);font-size:13px}
table{width:100%;border-collapse:collapse;background:#fff}th,td{padding:10px;border-bottom:1px solid var(--line);text-align:right;vertical-align:top}
th{font-size:13px;color:var(--mute);background:#fafcff}tr:hover td{background:#fbfcff}
.tbl{overflow-x:auto;border:1px solid var(--line);border-radius:14px}
.pill{display:inline-block;padding:2px 10px;border-radius:999px;font-size:12px;font-weight:700;background:#eef2ff;color:var(--deep);white-space:nowrap}
.s-new{background:#e8eeff;color:var(--blue)}.s-contacted{background:#fff6e0;color:#9a6700}.s-viewing{background:#f1e8ff;color:#6b2fd1}
.s-rented{background:#e6f6e0;color:var(--green)}.s-lost{background:#f2f2f2;color:#666}
.s-open{background:#ffe9e6;color:#c0341d}.s-in_progress{background:#fff6e0;color:#9a6700}.s-done{background:#e6f6e0;color:var(--green)}
form.inline{display:flex;gap:8px;flex-wrap:wrap;align-items:end}
input,select,textarea{font:inherit;padding:9px 12px;border:1.5px solid var(--line);border-radius:10px;background:#fff;color:var(--ink);min-height:40px}
textarea{width:100%;min-height:90px}label{display:grid;gap:4px;font-size:13px;color:var(--mute)}
button,.btn{font:inherit;font-weight:700;border:0;border-radius:10px;padding:9px 16px;background:var(--blue);color:#fff;cursor:pointer;min-height:40px}
.btn.g{background:#fff;color:var(--ink);border:1.5px solid var(--line)}.btn.r{background:#c0341d}
.grid2{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.3fr);gap:16px}
@media(max-width:900px){.grid2{grid-template-columns:1fr}}
.chat{display:flex;flex-direction:column;gap:8px;max-height:620px;overflow:auto;padding:6px}
.m{max-width:85%;padding:9px 13px;border-radius:14px;white-space:pre-wrap;overflow-wrap:anywhere;font-size:14px}
.m.user{background:#fff;border:1px solid var(--line);align-self:flex-start}.m.assistant{background:#e8eeff;align-self:flex-end}
.m small{display:block;color:var(--mute);font-size:11px;margin-top:4px}
.muted{color:var(--mute)}.kv{display:grid;grid-template-columns:120px 1fr;gap:6px 12px}.kv dt{color:var(--mute)}.kv dd{margin:0}
.flash{background:#e6f6e0;color:#1d6b0a;border-radius:10px;padding:10px 14px;margin-bottom:14px}
"""


def _page(title: str, body: str, active: str = "", flash: str | None = None) -> HTMLResponse:
    nav = [("leads", "/crm", "العملاء المحتملون"), ("questions", "/crm/questions", "أسئلة العملاء"),
           ("tenants", "/crm/tenants", "المستأجرون"), ("requests", "/crm/requests", "طلبات المستأجرين")]
    links = "".join(f'<a href="{h}" class="{"on" if k == active else ""}">{t}</a>' for k, h, t in nav)
    note = f'<div class="flash">{escape(flash)}</div>' if flash else ""
    html = f"""<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(title)} — CRM بيت المنهاج</title>
<style>{CSS}</style></head><body><header><div class="nav"><b>CRM بيت المنهاج</b>{links}</div></header>
<main>{note}{body}</main></body></html>"""
    return HTMLResponse(html, headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY"})


def _dt(value: datetime | None) -> str:
    return value.strftime("%Y-%m-%d %H:%M") if value else "-"


def _e(value) -> str:
    return escape("" if value is None else str(value))


def _status_pill(status: str, labels: dict) -> str:
    return f'<span class="pill s-{_e(status)}">{_e(labels.get(status, status))}</span>'


def _phone_links(phone: str | None) -> str:
    if not phone:
        return '<span class="muted">-</span>'
    return (f'<a href="https://wa.me/{_e(phone)}" target="_blank" rel="noopener" dir="ltr">+{_e(phone)}</a>'
            f' · <a href="tel:+{_e(phone)}">اتصال</a>')


def _interest(lead: Lead) -> str:
    parts = [TYPE_AR.get(lead.interest_type or "", lead.interest_type or ""), lead.interest_building or "",
             lead.interest_unit or "", lead.interest_district or ""]
    text = " · ".join(p for p in parts if p)
    return _e(text) if text else '<span class="muted">-</span>'


def _redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


# ---------------------------------------------------------------------------
# Leads
# ---------------------------------------------------------------------------
@router.get("", response_class=HTMLResponse)
@router.get("/", response_class=HTMLResponse)
def leads_page(request: Request, status: str = "", channel: str = "", q: str = "", user: str = Depends(require_user)):
    db = SessionLocal()
    try:
        counts = dict(db.execute(select(Lead.status, func.count()).group_by(Lead.status)).all())
        ch_counts = dict(db.execute(select(Lead.channel, func.count()).group_by(Lead.channel)).all())
        open_req = db.scalar(select(func.count()).select_from(TenantRequest).where(TenantRequest.status != "done")) or 0
        stmt = select(Lead)
        if status in LEAD_STATUSES:
            stmt = stmt.where(Lead.status == status)
        if channel in CHANNEL_AR:
            stmt = stmt.where(Lead.channel == channel)
        if q.strip():
            like = f"%{q.strip()}%"
            stmt = stmt.where(or_(Lead.name.ilike(like), Lead.phone.ilike(like), Lead.last_question.ilike(like),
                                  Lead.interest_building.ilike(like), Lead.interest_unit.ilike(like), Lead.notes.ilike(like)))
        leads = list(db.scalars(stmt.order_by(Lead.last_contact_at.desc()).limit(500)))
    finally:
        db.close()

    total = sum(counts.values())
    stats = f'<div class="stat"><b>{total}</b><span>إجمالي العملاء</span></div>' + "".join(
        f'<a class="stat" href="/crm?status={s}"><b>{counts.get(s, 0)}</b><span>{LEAD_STATUS_AR[s]}</span></a>' for s in LEAD_STATUSES
    ) + "".join(
        f'<a class="stat" href="/crm?channel={c}"><b>{ch_counts.get(c, 0)}</b><span>{t}</span></a>' for c, t in CHANNEL_AR.items()
    ) + f'<a class="stat" href="/crm/requests"><b>{open_req}</b><span>طلبات مستأجرين مفتوحة</span></a>'

    st_opts = '<option value="">كل الحالات</option>' + "".join(
        f'<option value="{s}" {"selected" if s == status else ""}>{LEAD_STATUS_AR[s]}</option>' for s in LEAD_STATUSES)
    ch_opts = '<option value="">كل القنوات</option>' + "".join(
        f'<option value="{c}" {"selected" if c == channel else ""}>{t}</option>' for c, t in CHANNEL_AR.items())
    filters = f"""<form class="inline card" method="get" action="/crm">
<label>بحث<input name="q" value="{_e(q)}" placeholder="اسم، جوال، مبنى، سؤال…"></label>
<label>الحالة<select name="status">{st_opts}</select></label><label>القناة<select name="channel">{ch_opts}</select></label>
<button>تصفية</button><a class="btn g" href="/crm">مسح</a>
<a class="btn g" href="/crm/export/leads.csv?{urlencode({"status": status, "channel": channel, "q": q})}">تصدير Excel (CSV)</a></form>"""

    rows = "".join(
        f"""<tr><td><a href="/crm/lead/{l.id}"><b>{_e(l.name) or 'بدون اسم'}</b></a></td><td>{_phone_links(l.phone)}</td>
<td>{_e(CHANNEL_AR.get(l.channel, l.channel))}</td><td>{_interest(l)}</td>
<td>{_e((l.last_question or '')[:120])}{' <span class="pill s-open">طلب موظف</span>' if l.escalated else ''}</td>
<td>{_status_pill(l.status, LEAD_STATUS_AR)}</td><td class="muted">{_dt(l.last_contact_at)}</td></tr>"""
        for l in leads
    ) or '<tr><td colspan="7" class="muted">لا يوجد عملاء بعد. ستظهر هنا رسائل واتساب والموقع والمكالمات تلقائياً.</td></tr>'
    body = f"""<h1>العملاء المحتملون</h1><div class="stats">{stats}</div>{filters}
<div class="tbl"><table><thead><tr><th>الاسم</th><th>الجوال</th><th>القناة</th><th>العقار المطلوب</th><th>آخر سؤال</th><th>الحالة</th><th>آخر تواصل</th></tr></thead>
<tbody>{rows}</tbody></table></div>"""
    return _page("العملاء", body, "leads")


def _not_a_question(content: str | None) -> bool:
    """Menu taps ("1", "0"), bare greetings and attachment markers aren't questions."""
    from app.intake import MENU_WORDS, _is_pure_greeting

    t = (content or "").strip()
    if not t or t in {"📎 مرفق", "🎤 رسالة صوتية"}:
        return True
    plain = t.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    if plain.isdigit() and len(plain) <= 2:
        return True
    return t.lower() in MENU_WORDS or _is_pure_greeting(t)


@router.get("/questions", response_class=HTMLResponse)
def questions_page(q: str = "", channel: str = "", user: str = Depends(require_user)):
    db = SessionLocal()
    try:
        stmt = select(Message, Lead).join(Lead, Lead.contact_key == Message.wa_id).where(Message.role == "user")
        if channel in CHANNEL_AR:
            stmt = stmt.where(Lead.channel == channel)
        if q.strip():
            stmt = stmt.where(Message.content.ilike(f"%{q.strip()}%"))
        rows = db.execute(stmt.order_by(Message.created_at.desc(), Message.id.desc()).limit(1500)).all()
    finally:
        db.close()
    items = [(m, l) for m, l in rows if not _not_a_question(m.content)][:500]
    ch_opts = '<option value="">كل القنوات</option>' + "".join(
        f'<option value="{c}" {"selected" if c == channel else ""}>{t}</option>' for c, t in CHANNEL_AR.items())
    filters = f"""<form class="inline card" method="get" action="/crm/questions">
<label>بحث في الأسئلة<input name="q" value="{_e(q)}" placeholder="مثال: مكتب، العليا، سعر…"></label>
<label>القناة<select name="channel">{ch_opts}</select></label><button>تصفية</button><a class="btn g" href="/crm/questions">مسح</a></form>"""
    body_rows = "".join(
        f"""<tr><td class="muted">{_dt(m.created_at)}</td>
<td><a href="/crm/lead/{l.id}"><b>{_e(l.name) or 'بدون اسم'}</b></a><br>{_phone_links(l.phone)}</td>
<td>{_e(CHANNEL_AR.get(l.channel, l.channel))}</td><td style="white-space:pre-wrap">{_e(m.content)}</td>
<td>{_interest(l)}</td><td>{_status_pill(l.status, LEAD_STATUS_AR)}{' <span class="pill s-open">محوَّل للفريق</span>' if l.escalated else ''}</td></tr>"""
        for m, l in items
    ) or '<tr><td colspan="6" class="muted">لا توجد أسئلة بعد. كل ما يسأله الراغبون بالاستئجار على واتساب أو الموقع يظهر هنا.</td></tr>'
    body = f"""<h1>أسئلة العملاء</h1><p class="muted">كل سؤال أو طلب كتبه الراغبون بالاستئجار (واتساب والموقع)، الأحدث أولاً. اضغط على الاسم لرؤية المحادثة كاملة.</p>
{filters}<div class="tbl"><table><thead><tr><th>التاريخ</th><th>العميل</th><th>القناة</th><th>السؤال</th><th>العقار المطلوب</th><th>الحالة</th></tr></thead>
<tbody>{body_rows}</tbody></table></div>"""
    return _page("أسئلة العملاء", body, "questions")


@router.get("/lead/{lead_id}", response_class=HTMLResponse)
def lead_page(lead_id: int, saved: int = 0, user: str = Depends(require_user)):
    db = SessionLocal()
    try:
        lead = db.get(Lead, lead_id)
        if not lead:
            raise HTTPException(404)
        msgs = lead_messages(db, lead)
    finally:
        db.close()
    st_opts = "".join(f'<option value="{s}" {"selected" if s == lead.status else ""}>{LEAD_STATUS_AR[s]}</option>' for s in LEAD_STATUSES)
    chat = "".join(
        f'<div class="m {"assistant" if m.role == "assistant" else "user"}">{_e(m.content)}<small>{"المساعد" if m.role == "assistant" else "العميل"} · {_dt(m.created_at)}</small></div>'
        for m in msgs
    ) or '<p class="muted">لا توجد رسائل محفوظة.</p>'
    body = f"""<p><a href="/crm">→ كل العملاء</a></p><h1>{_e(lead.name) or 'عميل بدون اسم'}</h1>
<div class="grid2"><div>
<div class="card"><h2>بيانات العميل</h2><dl class="kv">
<dt>الجوال</dt><dd>{_phone_links(lead.phone)}</dd><dt>القناة</dt><dd>{_e(CHANNEL_AR.get(lead.channel, lead.channel))}</dd>
<dt>العقار المطلوب</dt><dd>{_interest(lead)}</dd><dt>عدد الأسئلة</dt><dd>{lead.question_count}</dd>
<dt>آخر سؤال</dt><dd>{_e(lead.last_question) or '-'}</dd><dt>أول تواصل</dt><dd>{_dt(lead.created_at)}</dd>
<dt>آخر تواصل</dt><dd>{_dt(lead.last_contact_at)}</dd><dt>طلب موظف</dt><dd>{'نعم' if lead.escalated else 'لا'}</dd></dl></div>
<form class="card" method="post" action="/crm/lead/{lead.id}"><h2>تحديث</h2>
<div class="inline" style="display:flex;gap:8px;flex-wrap:wrap"><label>الاسم<input name="name" value="{_e(lead.name)}"></label>
<label>الجوال<input name="phone" value="{_e(lead.phone)}" dir="ltr"></label><label>الحالة<select name="status">{st_opts}</select></label></div>
<label style="margin-top:10px">ملاحظات<textarea name="notes">{_e(lead.notes)}</textarea></label>
<p><button>حفظ</button></p></form></div>
<div class="card"><h2>المحادثة</h2><div class="chat">{chat}</div></div></div>"""
    return _page(lead.name or "عميل", body, "leads", "تم الحفظ" if saved else None)


@router.post("/lead/{lead_id}")
def lead_update(lead_id: int, status: str = Form("new"), name: str = Form(""), phone: str = Form(""),
                notes: str = Form(""), user: str = Depends(require_user)):
    db = SessionLocal()
    try:
        lead = db.get(Lead, lead_id)
        if not lead:
            raise HTTPException(404)
        if status in LEAD_STATUSES:
            lead.status = status
        lead.name = name.strip() or None
        lead.phone = normalize_phone(phone) or None
        lead.notes = notes.strip() or None
        db.commit()
    finally:
        db.close()
    return _redirect(f"/crm/lead/{lead_id}?saved=1")


@router.get("/export/leads.csv")
def export_leads(status: str = "", channel: str = "", q: str = "", user: str = Depends(require_user)):
    db = SessionLocal()
    try:
        stmt = select(Lead)
        if status in LEAD_STATUSES:
            stmt = stmt.where(Lead.status == status)
        if channel in CHANNEL_AR:
            stmt = stmt.where(Lead.channel == channel)
        if q.strip():
            like = f"%{q.strip()}%"
            stmt = stmt.where(or_(Lead.name.ilike(like), Lead.phone.ilike(like), Lead.last_question.ilike(like)))
        leads = list(db.scalars(stmt.order_by(Lead.last_contact_at.desc())))
    finally:
        db.close()
    buf = io.StringIO()
    buf.write("﻿")  # Excel-friendly UTF-8
    w = csv.writer(buf)
    w.writerow(["الاسم", "الجوال", "القناة", "النوع", "المبنى", "الوحدة", "الحي", "آخر سؤال", "عدد الأسئلة", "الحالة", "ملاحظات", "أول تواصل", "آخر تواصل"])
    for l in leads:
        w.writerow([l.name or "", l.phone or "", CHANNEL_AR.get(l.channel, l.channel), TYPE_AR.get(l.interest_type or "", l.interest_type or ""),
                    l.interest_building or "", l.interest_unit or "", l.interest_district or "", l.last_question or "",
                    l.question_count, LEAD_STATUS_AR.get(l.status, l.status), l.notes or "", _dt(l.created_at), _dt(l.last_contact_at)])
    buf.seek(0)
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": 'attachment; filename="leads.csv"'})


# ---------------------------------------------------------------------------
# Tenants
# ---------------------------------------------------------------------------
_HEADER_MAP = {
    "name": ["name", "tenant", "tenant name", "الاسم", "اسم المستأجر", "المستأجر", "العميل"],
    "phone": ["phone", "mobile", "phone number", "whatsapp", "الجوال", "رقم الجوال", "الهاتف", "رقم الهاتف", "الواتساب", "جوال"],
    "building": ["building", "property", "المبنى", "العقار", "اسم المبنى"],
    "unit": ["unit", "unit no", "unit number", "الوحدة", "رقم الوحدة"],
    "lease_start": ["lease start", "start", "start date", "lease_start", "بداية العقد", "تاريخ البداية", "تاريخ بداية العقد"],
    "lease_end": ["lease end", "end", "end date", "lease_end", "نهاية العقد", "تاريخ النهاية", "تاريخ نهاية العقد"],
    "annual_rent": ["rent", "annual rent", "annual_rent", "الإيجار", "الايجار", "الإيجار السنوي", "الايجار السنوي", "قيمة الإيجار", "قيمة الايجار"],
    "notes": ["notes", "ملاحظات"],
}


def _norm_header(value) -> str:
    return str(value or "").strip().lower().replace("_", " ")


def _cell_str(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    text = str(value).strip()
    return text or None


@router.get("/tenants", response_class=HTMLResponse)
def tenants_page(q: str = "", msg: str = "", user: str = Depends(require_user)):
    db = SessionLocal()
    try:
        stmt = select(Tenant)
        if q.strip():
            like = f"%{q.strip()}%"
            stmt = stmt.where(or_(Tenant.name.ilike(like), Tenant.phone.ilike(like), Tenant.building.ilike(like), Tenant.unit.ilike(like)))
        tenants = list(db.scalars(stmt.order_by(Tenant.building, Tenant.unit)))
        open_by_tenant = dict(db.execute(
            select(TenantRequest.tenant_id, func.count()).where(TenantRequest.status != "done").group_by(TenantRequest.tenant_id)).all())
    finally:
        db.close()
    today = datetime.now(timezone.utc).replace(tzinfo=None).strftime("%Y-%m-%d")
    rows = "".join(
        f"""<tr><td><a href="/crm/tenant/{t.id}"><b>{_e(t.name)}</b></a></td><td>{_phone_links(t.phone)}</td><td>{_e(t.building)}</td>
<td>{_e(t.unit)}</td><td>{_e(t.lease_start)}</td><td>{_e(t.lease_end)}{' <span class="pill s-open">منتهي</span>' if t.lease_end and t.lease_end < today else ''}</td>
<td>{f"{t.annual_rent:,.0f}" if t.annual_rent else "-"}</td><td>{open_by_tenant.get(t.id, 0) or ''}</td></tr>"""
        for t in tenants
    ) or '<tr><td colspan="8" class="muted">لا يوجد مستأجرون بعد. أضفهم يدوياً أو ارفع ملف Excel.</td></tr>'
    body = f"""<h1>المستأجرون</h1>
<div class="grid2"><form class="card" method="post" action="/crm/tenants/import" enctype="multipart/form-data">
<h2>استيراد من Excel</h2><p class="muted">أعمدة مقترحة: الاسم، الجوال، المبنى، الوحدة، بداية العقد، نهاية العقد، الإيجار السنوي، ملاحظات. يتم تحديث المستأجر إذا كان رقم جواله موجوداً.</p>
<input type="file" name="file" accept=".xlsx" required> <button>رفع</button></form>
<form class="card" method="post" action="/crm/tenants"><h2>إضافة مستأجر</h2>
<div style="display:flex;gap:8px;flex-wrap:wrap"><label>الاسم<input name="name" required></label><label>الجوال<input name="phone" dir="ltr" placeholder="05xxxxxxxx"></label>
<label>المبنى<input name="building"></label><label>الوحدة<input name="unit"></label>
<label>بداية العقد<input type="date" name="lease_start"></label><label>نهاية العقد<input type="date" name="lease_end"></label>
<label>الإيجار السنوي<input name="annual_rent" inputmode="numeric"></label></div><p><button>إضافة</button></p></form></div>
<form class="inline card" method="get"><label>بحث<input name="q" value="{_e(q)}"></label><button>بحث</button></form>
<div class="tbl"><table><thead><tr><th>الاسم</th><th>الجوال</th><th>المبنى</th><th>الوحدة</th><th>بداية العقد</th><th>نهاية العقد</th><th>الإيجار</th><th>طلبات مفتوحة</th></tr></thead><tbody>{rows}</tbody></table></div>"""
    return _page("المستأجرون", body, "tenants", msg or None)


def _rent(value: str) -> float | None:
    try:
        return float(str(value).replace(",", "").strip()) if str(value).strip() else None
    except ValueError:
        return None


@router.post("/tenants")
def tenant_add(name: str = Form(...), phone: str = Form(""), building: str = Form(""), unit: str = Form(""),
               lease_start: str = Form(""), lease_end: str = Form(""), annual_rent: str = Form(""),
               user: str = Depends(require_user)):
    db = SessionLocal()
    try:
        db.add(Tenant(name=name.strip(), phone=normalize_phone(phone), building=building.strip() or None, unit=unit.strip() or None,
                      lease_start=lease_start or None, lease_end=lease_end or None, annual_rent=_rent(annual_rent)))
        db.commit()
    finally:
        db.close()
    return _redirect("/crm/tenants?" + urlencode({"msg": "تمت إضافة المستأجر"}))


@router.post("/tenants/import")
async def tenant_import(file: UploadFile = File(...), user: str = Depends(require_user)):
    data = await file.read()
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        return _redirect("/crm/tenants?" + urlencode({"msg": "تعذر قراءة الملف. ارفع ملف ‎.xlsx"}))
    ws = wb.worksheets[0]
    rows = ws.iter_rows(values_only=True)
    header = None
    for row in rows:
        if any(_norm_header(c) for c in row):
            header = [_norm_header(c) for c in row]
            break
    if not header:
        return _redirect("/crm/tenants?" + urlencode({"msg": "الملف فارغ"}))
    colmap = {}
    for field, names in _HEADER_MAP.items():
        for i, h in enumerate(header):
            if h in names and field not in colmap:
                colmap[field] = i
    if "name" not in colmap:
        return _redirect("/crm/tenants?" + urlencode({"msg": "لم أجد عمود الاسم. أضف عموداً بعنوان «الاسم»"}))
    added = updated = 0
    db = SessionLocal()
    try:
        for row in rows:
            get = lambda f: _cell_str(row[colmap[f]]) if f in colmap and colmap[f] < len(row) else None  # noqa: E731
            name = get("name")
            if not name:
                continue
            phone = normalize_phone(get("phone"))
            tenant = db.scalar(select(Tenant).where(Tenant.phone == phone)) if phone else None
            if tenant is None:
                tenant = Tenant(name=name)
                db.add(tenant)
                added += 1
            else:
                updated += 1
            tenant.name = name
            tenant.phone = phone
            for f in ("building", "unit", "lease_start", "lease_end", "notes"):
                if get(f):
                    setattr(tenant, f, get(f))
            if get("annual_rent"):
                tenant.annual_rent = _rent(get("annual_rent"))
        db.commit()
    finally:
        db.close()
    return _redirect("/crm/tenants?" + urlencode({"msg": f"تم استيراد {added} مستأجر جديد وتحديث {updated}"}))


@router.get("/tenant/{tenant_id}", response_class=HTMLResponse)
def tenant_page(tenant_id: int, saved: int = 0, user: str = Depends(require_user)):
    db = SessionLocal()
    try:
        t = db.get(Tenant, tenant_id)
        if not t:
            raise HTTPException(404)
        reqs = list(db.scalars(select(TenantRequest).where(TenantRequest.tenant_id == t.id).order_by(TenantRequest.created_at.desc())))
        msgs = list(db.scalars(select(Message).where(Message.wa_id == (t.phone or "-")).order_by(Message.created_at.asc()).limit(200)))
    finally:
        db.close()
    req_rows = "".join(
        f"<tr><td>{_dt(r.created_at)}</td><td>{_e(REQUEST_CATEGORY_AR.get(r.category, r.category))}</td><td>{_e(r.text)}{_photos(r)}</td><td>{_status_pill(r.status, REQUEST_STATUS_AR)}</td></tr>"
        for r in reqs) or '<tr><td colspan="4" class="muted">لا توجد طلبات.</td></tr>'
    chat = "".join(
        f'<div class="m {"assistant" if m.role == "assistant" else "user"}">{_e(m.content)}<small>{_dt(m.created_at)}</small></div>'
        for m in msgs) or '<p class="muted">لا توجد محادثات بعد.</p>'
    v = lambda x: _e(x)  # noqa: E731
    body = f"""<p><a href="/crm/tenants">→ كل المستأجرين</a></p><h1>{_e(t.name)}</h1>
<div class="grid2"><div><form class="card" method="post" action="/crm/tenant/{t.id}"><h2>بيانات المستأجر</h2>
<div style="display:flex;gap:8px;flex-wrap:wrap"><label>الاسم<input name="name" value="{v(t.name)}" required></label>
<label>الجوال<input name="phone" value="{v(t.phone)}" dir="ltr"></label><label>المبنى<input name="building" value="{v(t.building)}"></label>
<label>الوحدة<input name="unit" value="{v(t.unit)}"></label><label>بداية العقد<input name="lease_start" value="{v(t.lease_start)}"></label>
<label>نهاية العقد<input name="lease_end" value="{v(t.lease_end)}"></label>
<label>الإيجار السنوي<input name="annual_rent" value="{f'{t.annual_rent:.0f}' if t.annual_rent else ''}"></label></div>
<label style="margin-top:10px">ملاحظات<textarea name="notes">{v(t.notes)}</textarea></label><p><button>حفظ</button> {_phone_links(t.phone)}</p></form>
<form method="post" action="/crm/tenant/{t.id}/delete" onsubmit="return confirm('حذف المستأجر نهائياً؟')"><button class="btn r">حذف المستأجر</button></form>
<div class="card" style="margin-top:16px"><h2>الطلبات</h2><div class="tbl"><table><thead><tr><th>التاريخ</th><th>النوع</th><th>الطلب</th><th>الحالة</th></tr></thead><tbody>{req_rows}</tbody></table></div></div></div>
<div class="card"><h2>محادثات واتساب</h2><div class="chat">{chat}</div></div></div>"""
    return _page(t.name, body, "tenants", "تم الحفظ" if saved else None)


@router.post("/tenant/{tenant_id}")
def tenant_update(tenant_id: int, name: str = Form(...), phone: str = Form(""), building: str = Form(""), unit: str = Form(""),
                  lease_start: str = Form(""), lease_end: str = Form(""), annual_rent: str = Form(""), notes: str = Form(""),
                  user: str = Depends(require_user)):
    db = SessionLocal()
    try:
        t = db.get(Tenant, tenant_id)
        if not t:
            raise HTTPException(404)
        t.name, t.phone = name.strip(), normalize_phone(phone)
        t.building, t.unit = building.strip() or None, unit.strip() or None
        t.lease_start, t.lease_end = lease_start.strip() or None, lease_end.strip() or None
        t.annual_rent, t.notes = _rent(annual_rent), notes.strip() or None
        db.commit()
    finally:
        db.close()
    return _redirect(f"/crm/tenant/{tenant_id}?saved=1")


@router.post("/tenant/{tenant_id}/delete")
def tenant_delete(tenant_id: int, user: str = Depends(require_user)):
    db = SessionLocal()
    try:
        t = db.get(Tenant, tenant_id)
        if t:
            db.delete(t)
            db.commit()
    finally:
        db.close()
    return _redirect("/crm/tenants?" + urlencode({"msg": "تم حذف المستأجر"}))


# ---------------------------------------------------------------------------
# Tenant requests
# ---------------------------------------------------------------------------
def _photos(r: TenantRequest) -> str:
    ids = [i for i in (r.media_ids or "").split(",") if i]
    if not ids:
        return ""
    links = " ".join(f'<a href="/crm/media/{_e(i)}" target="_blank" rel="noopener">📷 صورة {n}</a>' for n, i in enumerate(ids, 1))
    return f'<div style="margin-top:6px">{links}</div>'


@router.get("/media/{media_id}")
async def media(media_id: str, user: str = Depends(require_user), settings: Settings = Depends(get_settings)):
    """Show a photo a tenant sent on WhatsApp (fetched from Meta with the bot's token)."""
    from fastapi.responses import Response
    from app.whatsapp import download_media

    if not media_id.isdigit():
        raise HTTPException(404)
    try:
        data, mime = await download_media(settings, media_id)
    except Exception:
        return HTMLResponse("<p dir='rtl' style='font-family:sans-serif'>تعذر تحميل الصورة (روابط صور واتساب تنتهي بعد فترة).</p>", status_code=404)
    return Response(data, media_type=mime, headers={"Cache-Control": "private, max-age=3600"})
@router.get("/requests", response_class=HTMLResponse)
def requests_page(status: str = "", user: str = Depends(require_user)):
    db = SessionLocal()
    try:
        stmt = select(TenantRequest, Tenant).join(Tenant, Tenant.id == TenantRequest.tenant_id, isouter=True)
        if status in REQUEST_STATUSES:
            stmt = stmt.where(TenantRequest.status == status)
        items = db.execute(stmt.order_by(TenantRequest.status != "open", TenantRequest.created_at.desc()).limit(500)).all()
    finally:
        db.close()

    def row(r: TenantRequest, t: Tenant | None) -> str:
        opts = "".join(f'<option value="{s}" {"selected" if s == r.status else ""}>{REQUEST_STATUS_AR[s]}</option>' for s in REQUEST_STATUSES)
        who = (f'<a href="/crm/tenant/{t.id}">{_e(t.name)}</a><br><span class="muted">{_e(t.building)} · {_e(t.unit)}</span>' if t
               else f'{_e(r.tenant_note) or "مستأجر غير مسجل"}<br><span class="muted">غير مسجل في قائمة المستأجرين</span>')
        who += f'<br>{_phone_links(r.phone)}'
        return (f"<tr><td>{_dt(r.created_at)}</td><td>{who}</td><td>{_e(REQUEST_CATEGORY_AR.get(r.category, r.category))}</td>"
                f"<td>{_e(r.text)}{_photos(r)}</td><td>{_status_pill(r.status, REQUEST_STATUS_AR)}</td>"
                f'<td><form class="inline" method="post" action="/crm/request/{r.id}"><select name="status">{opts}</select><button>تحديث</button></form></td></tr>')

    rows = "".join(row(r, t) for r, t in items) or '<tr><td colspan="6" class="muted">لا توجد طلبات.</td></tr>'
    tabs = " ".join(f'<a class="btn {"" if s == status else "g"}" href="/crm/requests?status={s}">{REQUEST_STATUS_AR[s]}</a>' for s in REQUEST_STATUSES)
    body = f"""<h1>طلبات المستأجرين</h1><p><a class="btn {"" if not status else "g"}" href="/crm/requests">الكل</a> {tabs}</p>
<div class="tbl"><table><thead><tr><th>التاريخ</th><th>المستأجر</th><th>النوع</th><th>الطلب</th><th>الحالة</th><th></th></tr></thead><tbody>{rows}</tbody></table></div>"""
    return _page("طلبات المستأجرين", body, "requests")


@router.post("/request/{request_id}")
def request_update(request_id: int, status: str = Form(...), user: str = Depends(require_user)):
    db = SessionLocal()
    try:
        r = db.get(TenantRequest, request_id)
        if r and status in REQUEST_STATUSES:
            r.status = status
            db.commit()
    finally:
        db.close()
    return _redirect("/crm/requests")
