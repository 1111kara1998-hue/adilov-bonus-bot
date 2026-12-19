"""Веб-панель администратора и владельца."""
from __future__ import annotations

import asyncio
import csv
import io
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import selectinload

from app import texts
from app.config import DEFAULT_PROGRAM_SETTINGS
from app.db import SessionLocal
from app.models import (
    AppointmentRequest,
    AuditLog,
    Patient,
    PrivilegeUse,
    Promotion,
    Referral,
    Service,
    SpendRequest,
    Staff,
    Transaction,
    Visit,
)
from app.notify import send_notices
from app.services import loyalty as L
from app.timeutil import fmt_date, fmt_dt, fmt_num, now, today
from app.web.auth import authenticate, current_staff, hash_password, require_owner

router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
_MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
           "сентября", "октября", "ноября", "декабря"]
_WEEKDAYS = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]


def ru_date(d) -> str:
    return f"{d.day} {_MONTHS[d.month - 1]}, {_WEEKDAYS[d.weekday()]}"


def initials(p) -> str:
    parts = [x for x in (getattr(p, "first_name", "") or "", getattr(p, "last_name", "") or "") if x]
    return "".join(x[0] for x in parts).upper()[:2] or "•"


templates.env.filters.update(num=fmt_num, d=fmt_date, dt=fmt_dt, ru_date=ru_date, initials=initials)
templates.env.globals.update(
    LEVEL_NAMES=L.LEVEL_NAMES, KIND_TITLES=texts.KIND_TITLES, clinic=texts.settings.clinic_name
)

SETTING_LABELS = {
    "spend_limit_percent": "Максимум оплаты бонусами, % от чека",
    "bonus_ttl_days": "Срок действия бонусов, дней",
    "expiry_warning_days": "Предупреждать о сгорании за, дней",
    "welcome_bonus": "Приветственный бонус при регистрации (0 — нет)",
    "welcome_bonus_ttl_days": "Срок приветственного бонуса, дней",
    "referral_bonus_inviter": "Бонус пригласившему",
    "referral_bonus_invited": "Бонус приглашённому другу",
    "referral_min_check": "Мин. чек первого визита друга, ₸",
    "referral_code_days": "Ввести код друга можно в течение, дней",
    "level_silver_from": "Silver: начислено за 12 мес. от",
    "level_gold_from": "Gold: начислено за 12 мес. от",
    "level_silver_multiplier_pct": "Множитель бонусов Silver, % (110 = ×1,1)",
    "level_gold_multiplier_pct": "Множитель бонусов Gold, %",
    "admin_manual_limit": "Ручное начисление администратором — максимум за раз",
    "inactive_days": "«Давно не были» — дней без визита",
    "earn_on_bonus_part": "Начислять бонусы на часть чека, оплаченную бонусами (1 — да, 0 — нет)",
    "birthday_bonus_bronze": "Подарок на ДР, Bronze",
    "birthday_bonus_silver": "Подарок на ДР, Silver",
    "birthday_bonus_gold": "Подарок на ДР, Gold",
    "birthday_bonus_ttl_days": "Срок подарка на ДР, дней",
}

PRIVILEGES = {
    "silver": [("free_cleaning", "Бесплатная профчистка (1 раз в год)")],
    "gold": [
        ("free_cleaning", "Бесплатная профчистка (1 раз в год)"),
        ("free_diagnostics", "Бесплатная диагностика (1 раз в год)"),
    ],
}


async def db():
    async with SessionLocal() as s:
        yield s


def flash(request: Request, text: str, kind: str = "ok") -> None:
    # присваиваем заново: сессия Starlette не видит изменений внутри списка
    request.session["flash"] = [*request.session.get("flash", []), [kind, text]]


async def render(request: Request, name: str, staff: Staff | None, **ctx) -> HTMLResponse:
    messages = request.session.pop("flash", [])
    new_appts = 0
    if staff:
        async with SessionLocal() as s:
            new_appts = await s.scalar(
                select(func.count(AppointmentRequest.id)).where(AppointmentRequest.status == "new")
            )
    return templates.TemplateResponse(
        request, name,
        {"staff": staff, "messages": messages, "path": request.url.path, "new_appts": new_appts,
         "now": now(), **ctx},
    )


def back(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def to_int(value: str | None, default: int = 0) -> int:
    try:
        return int(str(value).replace(" ", "").replace("\u00a0", "") or default)
    except ValueError:
        return default


# ---------------------------------------------------------------- вход


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    return await render(request, "login.html", None)


@router.post("/login")
async def login(request: Request, login: str = Form(...), password: str = Form(...), s=Depends(db)):
    staff = await authenticate(s, login, password)
    if not staff:
        flash(request, "Неверный логин или пароль", "error")
        return back("/login")
    request.session.clear()
    request.session["staff_id"] = staff.id
    request.session["login_at"] = now().isoformat()
    s.add(AuditLog(staff_id=staff.id, action="login", details=""))
    await s.commit()
    return back("/")


@router.get("/logout")
async def logout(request: Request):
    request.session.clear()
    return back("/login")


# ---------------------------------------------------------------- главная и поиск


@router.get("/", response_class=HTMLResponse)
async def home(request: Request, s=Depends(db)):
    staff = await current_staff(request, s)
    start = datetime.combine(today(), datetime.min.time())
    stats = {
        "patients": await s.scalar(select(func.count(Patient.id)).where(Patient.telegram_id.is_not(None))),
        "today_reg": await s.scalar(select(func.count(Patient.id)).where(Patient.registered_at >= start)),
        "today_visits": await s.scalar(select(func.count(Visit.id)).where(Visit.created_at >= start)),
    }
    appts = (
        await s.scalars(
            select(AppointmentRequest).options(selectinload(AppointmentRequest.patient))
            .where(AppointmentRequest.status == "new").order_by(AppointmentRequest.created_at.desc())
        )
    ).all()
    return await render(request, "home.html", staff, stats=stats, appts=appts)


@router.get("/patients", response_class=HTMLResponse)
async def patients(request: Request, q: str = "", s=Depends(db)):
    staff = await current_staff(request, s)
    if q.strip():
        found = await L.search_patients(s, q)
        if len(found) == 1 and (q.strip().startswith("ADB-") or (q.strip().isdigit() and len(q.strip()) == 6)):
            return back(f"/patients/{found[0].id}")
        if q.strip().startswith("ADB-") and not found:
            flash(request, "QR-код недействителен или устарел — попросите пациента нажать «Обновить»", "error")
    else:
        found = list(
            (await s.scalars(select(Patient).where(Patient.telegram_id.is_not(None))
                             .order_by(Patient.created_at.desc()).limit(50))).all()
        )
    balances = {p.id: await L.balance(s, p.id) for p in found}
    return await render(request, "patients.html", staff, q=q, found=found, balances=balances)


@router.get("/patients/{pid}", response_class=HTMLResponse)
async def patient_card(request: Request, pid: int, s=Depends(db)):
    staff = await current_staff(request, s)
    p = await s.get(Patient, pid)
    if not p:
        return back("/patients")
    cfg = await L.get_settings(s)
    bal = await L.balance(s, p.id)
    ops = (
        await s.scalars(
            select(Transaction).where(Transaction.patient_id == p.id)
            .order_by(Transaction.created_at.desc(), Transaction.id.desc()).limit(50)
        )
    ).all()
    staff_names = {st.id: st.name for st in (await s.scalars(select(Staff))).all()}
    services = (
        await s.scalars(select(Service).where(Service.active.is_(True)).order_by(Service.sort, Service.id))
    ).all()
    year = today().year
    used = {
        u.privilege
        for u in (await s.scalars(
            select(PrivilegeUse).where(PrivilegeUse.patient_id == p.id, PrivilegeUse.year == year)
        )).all()
    }
    privileges = [(k, title, k in used) for k, title in PRIVILEGES.get(p.level, [])]
    inviter = await s.get(Patient, p.referred_by_id) if p.referred_by_id else None
    referral = await s.scalar(select(Referral).where(Referral.invited_id == p.id))
    invited_count = await s.scalar(select(func.count(Referral.id)).where(Referral.inviter_id == p.id))
    return await render(
        request, "patient.html", staff, p=p, bal=bal, cfg=cfg, ops=ops, services=services,
        staff_names=staff_names, privileges=privileges, inviter=inviter, referral=referral,
        invited_count=invited_count, earned=await L.earned_last_year(s, p.id),
        next_level=await L.points_to_next_level(s, p, cfg),
        max_pct=cfg["spend_limit_percent"],
    )


# ---------------------------------------------------------------- операции с бонусами


@router.post("/patients/{pid}/visit")
async def patient_visit(request: Request, pid: int, s=Depends(db)):
    staff = await current_staff(request, s)
    form = await request.form()
    p = await s.get(Patient, pid)
    items = [
        L.VisitItem(int(k[4:]), to_int(v))
        for k, v in form.items()
        if k.startswith("qty_") and to_int(v) > 0
    ]
    next_stage = form.get("next_stage_date") or None
    try:
        _, txn, notices = await L.record_visit(
            s, p, items, to_int(form.get("check_amount")), staff,
            paid_with_bonus=to_int(form.get("paid_with_bonus")),
            doctor=str(form.get("doctor", ""))[:80],
            next_stage_date=date.fromisoformat(next_stage) if next_stage else None,
        )
        await s.commit()
    except L.LoyaltyError as e:
        await s.rollback()
        flash(request, str(e), "error")
        return back(f"/patients/{pid}")
    flash(request, f"Визит сохранён, начислено {fmt_num(txn.amount if txn else 0)} бонусов")
    asyncio.create_task(send_notices(notices))
    return back(f"/patients/{pid}")


@router.post("/patients/{pid}/spend")
async def patient_spend(
    request: Request, pid: int, check_amount: str = Form(...), amount: str = Form(...), s=Depends(db)
):
    staff = await current_staff(request, s)
    p = await s.get(Patient, pid)
    try:
        req, notices = await L.create_spend_request(s, p, to_int(amount), to_int(check_amount), staff)
        await s.commit()
    except L.LoyaltyError as e:
        await s.rollback()
        flash(request, str(e), "error")
        return back(f"/patients/{pid}")
    await send_notices(notices)
    return back(f"/spend/{req.id}")


@router.get("/spend/{rid}", response_class=HTMLResponse)
async def spend_status(request: Request, rid: int, s=Depends(db)):
    staff = await current_staff(request, s)
    req = await s.get(SpendRequest, rid)
    if req and req.status == "pending" and req.created_at < now() - L.SPEND_REQUEST_TTL:
        req.status = "expired"
        await s.commit()
    p = await s.get(Patient, req.patient_id) if req else None
    bal = await L.balance(s, p.id) if p else 0
    return await render(request, "spend.html", staff, req=req, p=p, bal=bal)


@router.post("/patients/{pid}/manual")
async def patient_manual(
    request: Request, pid: int, amount: str = Form(...), comment: str = Form(""), s=Depends(db)
):
    staff = await current_staff(request, s)
    p = await s.get(Patient, pid)
    try:
        _, notices = await L.manual_accrual(s, p, to_int(amount), comment, staff)
        await s.commit()
    except L.LoyaltyError as e:
        await s.rollback()
        flash(request, str(e), "error")
        return back(f"/patients/{pid}")
    flash(request, f"Начислено {fmt_num(to_int(amount))} бонусов")
    asyncio.create_task(send_notices(notices))
    return back(f"/patients/{pid}")


@router.post("/transactions/{tid}/storno")
async def txn_storno(request: Request, tid: int, reason: str = Form(""), s=Depends(db)):
    staff = await current_staff(request, s)
    txn = await s.get(Transaction, tid)
    pid = txn.patient_id if txn else 0
    try:
        notices = await L.storno(s, tid, staff, reason)
        await s.commit()
    except L.LoyaltyError as e:
        await s.rollback()
        flash(request, str(e), "error")
        return back(f"/patients/{pid}")
    flash(request, "Операция отменена")
    asyncio.create_task(send_notices(notices))
    return back(f"/patients/{pid}")


@router.post("/patients/{pid}/referral")
async def patient_referral(request: Request, pid: int, code: str = Form(""), s=Depends(db)):
    staff = await current_staff(request, s)
    p = await s.get(Patient, pid)
    try:
        notices = await L.apply_referral_code(s, p, code, check_window=False)
        await L.audit(s, staff, "referral_set", f"patient={pid} code={code}")
        await s.commit()
    except L.LoyaltyError as e:
        await s.rollback()
        flash(request, str(e), "error")
        return back(f"/patients/{pid}")
    flash(request, "Код пригласившего сохранён")
    asyncio.create_task(send_notices(notices))
    return back(f"/patients/{pid}")


@router.post("/patients/{pid}/privilege")
async def patient_privilege(request: Request, pid: int, privilege: str = Form(...), s=Depends(db)):
    staff = await current_staff(request, s)
    p = await s.get(Patient, pid)
    allowed = {k for k, _ in PRIVILEGES.get(p.level, [])}
    year = today().year
    if privilege not in allowed:
        flash(request, "Эта привилегия недоступна на уровне пациента", "error")
    elif await s.scalar(select(PrivilegeUse.id).where(
        PrivilegeUse.patient_id == pid, PrivilegeUse.privilege == privilege, PrivilegeUse.year == year
    )):
        flash(request, "В этом году уже использована", "error")
    else:
        s.add(PrivilegeUse(patient_id=pid, privilege=privilege, year=year, staff_id=staff.id))
        await s.commit()
        flash(request, "Отмечено как использованное")
    return back(f"/patients/{pid}")


@router.post("/patients/{pid}/edit")
async def patient_edit(request: Request, pid: int, s=Depends(db)):
    staff = await current_staff(request, s)
    form = await request.form()
    p = await s.get(Patient, pid)
    p.comment = str(form.get("comment", ""))[:2000]
    if staff.role == "owner":
        override = form.get("level_override") or None
        if override != p.level_override:
            await L.audit(s, staff, "level_override", f"patient={pid}: {p.level_override} → {override}")
        p.level_override = override if override in L.LEVELS else None
        p.is_existing = form.get("is_existing") == "1"
        await L.refresh_level(s, p, await L.get_settings(s))
    await s.commit()
    flash(request, "Сохранено")
    return back(f"/patients/{pid}")


# ---------------------------------------------------------------- журнал, записи


@router.get("/operations", response_class=HTMLResponse)
async def operations(request: Request, day: str = "", s=Depends(db)):
    staff = await current_staff(request, s)
    d = date.fromisoformat(day) if day else today()
    start = datetime.combine(d, datetime.min.time())
    q = (
        select(Transaction, Patient)
        .join(Patient, Patient.id == Transaction.patient_id)
        .where(Transaction.created_at >= start, Transaction.created_at < start + timedelta(days=1))
        .order_by(Transaction.created_at.desc())
    )
    if staff.role != "owner":
        q = q.where(Transaction.staff_id == staff.id)
    rows = (await s.execute(q)).all()
    staff_names = {st.id: st.name for st in (await s.scalars(select(Staff))).all()}
    return await render(request, "operations.html", staff, rows=rows, day=d, staff_names=staff_names)


@router.get("/appointments", response_class=HTMLResponse)
async def appointments(request: Request, s=Depends(db)):
    staff = await current_staff(request, s)
    appts = (
        await s.scalars(
            select(AppointmentRequest).options(selectinload(AppointmentRequest.patient))
            .order_by(AppointmentRequest.created_at.desc()).limit(100)
        )
    ).all()
    return await render(request, "appointments.html", staff, appts=appts)


@router.post("/appointments/{aid}/done")
async def appointment_done(request: Request, aid: int, s=Depends(db)):
    await current_staff(request, s)
    a = await s.get(AppointmentRequest, aid)
    if a:
        a.status = "done"
        await s.commit()
    return back(request.headers.get("referer") or "/appointments")


# ---------------------------------------------------------------- владелец: справочники и настройки


@router.get("/services", response_class=HTMLResponse)
async def services_page(request: Request, s=Depends(db)):
    staff = await current_staff(request, s)
    require_owner(staff)
    services = (await s.scalars(select(Service).order_by(Service.sort, Service.id))).all()
    return await render(request, "services.html", staff, services=services)


@router.post("/services")
async def services_save(request: Request, s=Depends(db)):
    staff = await current_staff(request, s)
    require_owner(staff)
    form = await request.form()
    for svc in (await s.scalars(select(Service))).all():
        name = str(form.get(f"name_{svc.id}", svc.name)).strip() or svc.name
        bonus = to_int(form.get(f"bonus_{svc.id}"), svc.bonus)
        active = form.get(f"active_{svc.id}") == "1"
        if (name, bonus, active) != (svc.name, svc.bonus, svc.active):
            await L.audit(s, staff, "service", f"{svc.name}: {svc.bonus} → {name}: {bonus}, active={active}")
        svc.name, svc.bonus, svc.active = name, max(0, bonus), active
        svc.sort = to_int(form.get(f"sort_{svc.id}"), svc.sort)
    new_name = str(form.get("new_name", "")).strip()
    if new_name:
        s.add(Service(name=new_name, bonus=max(0, to_int(form.get("new_bonus"))), sort=100))
        await L.audit(s, staff, "service_add", new_name)
    await s.commit()
    flash(request, "Прайс бонусов сохранён")
    return back("/services")


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request, s=Depends(db)):
    staff = await current_staff(request, s)
    require_owner(staff)
    cfg = await L.get_settings(s)
    return await render(request, "settings.html", staff, cfg=cfg, labels=SETTING_LABELS)


@router.post("/settings")
async def settings_save(request: Request, s=Depends(db)):
    staff = await current_staff(request, s)
    require_owner(staff)
    form = await request.form()
    values = {k: max(0, to_int(form.get(k), v)) for k, v in DEFAULT_PROGRAM_SETTINGS.items() if k in form}
    await L.set_settings(s, values, staff)
    await s.commit()
    flash(request, "Настройки сохранены")
    return back("/settings")


@router.get("/promotions", response_class=HTMLResponse)
async def promotions_page(request: Request, s=Depends(db)):
    staff = await current_staff(request, s)
    require_owner(staff)
    promos = (await s.scalars(select(Promotion).order_by(Promotion.created_at.desc()))).all()
    return await render(request, "promotions.html", staff, promos=promos)


@router.post("/promotions")
async def promotions_add(
    request: Request, title: str = Form(...), text: str = Form(""), valid_until: str = Form(""),
    s=Depends(db),
):
    staff = await current_staff(request, s)
    require_owner(staff)
    s.add(Promotion(
        title=title.strip()[:120], text=text.strip(),
        valid_until=date.fromisoformat(valid_until) if valid_until else None,
    ))
    await s.commit()
    flash(request, "Акция опубликована в боте")
    return back("/promotions")


@router.post("/promotions/{prid}/toggle")
async def promotions_toggle(request: Request, prid: int, s=Depends(db)):
    staff = await current_staff(request, s)
    require_owner(staff)
    pr = await s.get(Promotion, prid)
    if pr:
        pr.active = not pr.active
        await s.commit()
    return back("/promotions")


# ---------------------------------------------------------------- рассылка


def _segment_query(segment: str, cfg):
    q = select(Patient).where(
        Patient.telegram_id.is_not(None), Patient.marketing_opt_out.is_(False),
        Patient.bot_blocked.is_(False),
    )
    if segment in L.LEVELS:
        q = q.where(Patient.level == segment)
    elif segment == "inactive":
        q = q.where(Patient.last_visit_at < now() - timedelta(days=cfg["inactive_days"]))
    elif segment == "never":
        q = q.where(Patient.last_visit_at.is_(None))
    return q


SEGMENTS = {
    "all": "Все подписанные",
    "bronze": "Уровень Bronze",
    "silver": "Уровень Silver",
    "gold": "Уровень Gold",
    "inactive": "Давно не были",
    "never": "Зарегистрировались, но ещё не приходили",
}


@router.get("/broadcast", response_class=HTMLResponse)
async def broadcast_page(request: Request, s=Depends(db)):
    staff = await current_staff(request, s)
    require_owner(staff)
    cfg = await L.get_settings(s)
    counts = {
        k: await s.scalar(select(func.count()).select_from(_segment_query(k, cfg).subquery()))
        for k in SEGMENTS
    }
    return await render(request, "broadcast.html", staff, segments=SEGMENTS, counts=counts)


@router.post("/broadcast")
async def broadcast_send(
    request: Request, segment: str = Form(...), text: str = Form(...), s=Depends(db)
):
    staff = await current_staff(request, s)
    require_owner(staff)
    cfg = await L.get_settings(s)
    patients = (await s.scalars(_segment_query(segment, cfg))).all()
    notices = [L.Notice(p.telegram_id, text.strip()) for p in patients if text.strip()]
    await L.audit(s, staff, "broadcast", f"segment={segment} count={len(notices)}")
    await s.commit()
    asyncio.create_task(send_notices(notices))
    flash(request, f"Рассылка запущена: {len(notices)} получателей")
    return back("/broadcast")


# ---------------------------------------------------------------- отчёты и выгрузки


@router.get("/reports", response_class=HTMLResponse)
async def reports(request: Request, frm: str = "", to: str = "", s=Depends(db)):
    staff = await current_staff(request, s)
    require_owner(staff)
    d_to = date.fromisoformat(to) if to else today()
    d_from = date.fromisoformat(frm) if frm else d_to.replace(day=1)
    a = datetime.combine(d_from, datetime.min.time())
    b = datetime.combine(d_to + timedelta(days=1), datetime.min.time())

    async def tsum(*kinds):
        return int(await s.scalar(
            select(func.coalesce(func.sum(Transaction.amount), 0)).where(
                Transaction.kind.in_(kinds), Transaction.created_at >= a, Transaction.created_at < b
            )
        ))

    sources = (
        await s.execute(
            select(Patient.source, func.count(Patient.id))
            .where(Patient.registered_at >= a, Patient.registered_at < b)
            .group_by(Patient.source).order_by(func.count(Patient.id).desc())
        )
    ).all()
    friends_revenue = int(await s.scalar(
        select(func.coalesce(func.sum(Visit.check_amount), 0))
        .join(Referral, Referral.invited_id == Visit.patient_id)
        .where(Visit.created_at >= a, Visit.created_at < b)
    ))
    r = {
        "registered": await s.scalar(select(func.count(Patient.id)).where(Patient.registered_at >= a, Patient.registered_at < b)),
        "visits": await s.scalar(select(func.count(Visit.id)).where(Visit.created_at >= a, Visit.created_at < b)),
        "revenue": int(await s.scalar(select(func.coalesce(func.sum(Visit.check_amount), 0)).where(Visit.created_at >= a, Visit.created_at < b))),
        "accrued": await tsum("accrual", "referral", "welcome", "gift", "manual", "refund"),
        "spent": -await tsum("spend"),
        "expired": -await tsum("expire"),
        "friends_new": await s.scalar(select(func.count(Referral.id)).where(Referral.created_at >= a, Referral.created_at < b)),
        "friends_came": await s.scalar(select(func.count(Referral.id)).where(Referral.rewarded_at >= a, Referral.rewarded_at < b)),
        "friends_revenue": friends_revenue,
        "liability": int(await s.scalar(select(func.coalesce(func.sum(Transaction.amount), 0)))),
        "total_patients": await s.scalar(select(func.count(Patient.id)).where(Patient.telegram_id.is_not(None))),
        "levels": dict((await s.execute(
            select(Patient.level, func.count(Patient.id)).where(Patient.telegram_id.is_not(None)).group_by(Patient.level)
        )).all()),
    }
    return await render(request, "reports.html", staff, r=r, sources=sources, frm=d_from, to=d_to)


def _csv_response(name: str, header: list[str], rows) -> Response:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(header)
    w.writerows(rows)
    return Response(
        buf.getvalue().encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.get("/export/patients.csv")
async def export_patients(request: Request, s=Depends(db)):
    staff = await current_staff(request, s)
    require_owner(staff)
    bal = dict((await s.execute(
        select(Transaction.patient_id, func.sum(Transaction.amount)).group_by(Transaction.patient_id)
    )).all())
    rows = [
        [p.id, p.last_name, p.first_name, p.phone, fmt_date(p.birth_date), L.LEVEL_NAMES.get(p.level, p.level),
         bal.get(p.id, 0), p.source, p.referral_code or "", fmt_date(p.registered_at), fmt_date(p.last_visit_at)]
        for p in (await s.scalars(select(Patient).order_by(Patient.id))).all()
    ]
    return _csv_response(
        "patients.csv",
        ["ID", "Фамилия", "Имя", "Телефон", "Дата рождения", "Уровень", "Баланс", "Источник",
         "Реф. код", "Регистрация", "Последний визит"],
        rows,
    )


@router.get("/export/operations.csv")
async def export_operations(request: Request, s=Depends(db)):
    staff = await current_staff(request, s)
    require_owner(staff)
    staff_names = {st.id: st.name for st in (await s.scalars(select(Staff))).all()}
    res = await s.execute(
        select(Transaction, Patient).join(Patient, Patient.id == Transaction.patient_id)
        .order_by(Transaction.created_at)
    )
    rows = [
        [t.id, fmt_dt(t.created_at), p.full_name, p.phone, texts.KIND_TITLES.get(t.kind, t.kind), t.amount,
         t.check_amount or "", t.comment, staff_names.get(t.staff_id, ""), "да" if t.cancelled else ""]
        for t, p in res.all()
    ]
    return _csv_response(
        "operations.csv",
        ["ID", "Дата", "Пациент", "Телефон", "Тип", "Бонусы", "Чек ₸", "Комментарий", "Сотрудник", "Отменена"],
        rows,
    )


# ---------------------------------------------------------------- импорт базы


@router.get("/import", response_class=HTMLResponse)
async def import_page(request: Request, s=Depends(db)):
    staff = await current_staff(request, s)
    require_owner(staff)
    return await render(request, "import.html", staff)


def _parse_date(v: str) -> date | None:
    v = (v or "").strip()
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(v, fmt).date()
        except ValueError:
            pass
    return None


@router.post("/import")
async def import_upload(request: Request, file: UploadFile, s=Depends(db)):
    staff = await current_staff(request, s)
    require_owner(staff)
    raw = (await file.read()).decode("utf-8-sig", errors="replace")
    dialect = csv.Sniffer().sniff(raw.splitlines()[0], delimiters=";,\t") if raw.strip() else csv.excel
    reader = csv.DictReader(io.StringIO(raw), dialect=dialect)
    added = updated = skipped = 0
    for row in reader:
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
        try:
            phone = L.normalize_phone(row.get("phone") or row.get("телефон", ""))
        except L.LoyaltyError:
            skipped += 1
            continue
        p = await s.scalar(select(Patient).where(Patient.phone == phone))
        if p is None:
            p = Patient(phone=phone)
            s.add(p)
            added += 1
        else:
            updated += 1
        p.first_name = p.first_name or row.get("first_name") or row.get("имя", "")
        p.last_name = p.last_name or row.get("last_name") or row.get("фамилия", "")
        p.birth_date = p.birth_date or _parse_date(row.get("birth_date") or row.get("дата рождения", ""))
        last_visit = _parse_date(row.get("last_visit") or row.get("последний визит", ""))
        if last_visit:
            p.last_visit_at = datetime.combine(last_visit, datetime.min.time())
        p.crm_id = p.crm_id or row.get("crm_id") or None
        p.is_existing = True
        p.source = p.source or "База клиники"
    await L.audit(s, staff, "import", f"added={added} updated={updated} skipped={skipped}")
    await s.commit()
    flash(request, f"Импорт: добавлено {added}, обновлено {updated}, пропущено {skipped} (неверный телефон)")
    return back("/import")


# ---------------------------------------------------------------- сотрудники


@router.get("/staff", response_class=HTMLResponse)
async def staff_page(request: Request, s=Depends(db)):
    staff = await current_staff(request, s)
    require_owner(staff)
    people = (await s.scalars(select(Staff).order_by(Staff.id))).all()
    log = (await s.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(100))).all()
    names = {st.id: st.name for st in people}
    return await render(request, "staff.html", staff, people=people, log=log, names=names)


@router.post("/staff")
async def staff_add(
    request: Request, name: str = Form(...), login: str = Form(...), password: str = Form(...),
    role: str = Form("admin"), s=Depends(db),
):
    staff = await current_staff(request, s)
    require_owner(staff)
    login = login.strip().lower()
    if len(password) < 8:
        flash(request, "Пароль — минимум 8 символов", "error")
    elif await s.scalar(select(Staff.id).where(Staff.login == login)):
        flash(request, "Такой логин уже есть", "error")
    else:
        s.add(Staff(name=name.strip(), login=login, password_hash=hash_password(password),
                    role="owner" if role == "owner" else "admin"))
        await L.audit(s, staff, "staff_add", login)
        await s.commit()
        flash(request, "Сотрудник добавлен")
    return back("/staff")


@router.post("/staff/{sid}/toggle")
async def staff_toggle(request: Request, sid: int, s=Depends(db)):
    staff = await current_staff(request, s)
    require_owner(staff)
    st = await s.get(Staff, sid)
    if st and st.id != staff.id:
        st.active = not st.active
        await L.audit(s, staff, "staff_toggle", f"{st.login} active={st.active}")
        await s.commit()
    return back("/staff")


@router.post("/staff/{sid}/password")
async def staff_password(request: Request, sid: int, password: str = Form(...), s=Depends(db)):
    staff = await current_staff(request, s)
    if staff.id != sid:
        require_owner(staff)
    st = await s.get(Staff, sid)
    if len(password) < 8:
        flash(request, "Пароль — минимум 8 символов", "error")
    elif st:
        st.password_hash = hash_password(password)
        await L.audit(s, staff, "password", st.login)
        await s.commit()
        flash(request, "Пароль изменён")
    return back("/staff" if staff.role == "owner" else "/")
