"""Бизнес-логика программы лояльности.

Функции не делают commit — это делает вызывающий код (бот, панель,
планировщик), чтобы одна операция пользователя была одной транзакцией БД.
Функции, после которых нужно что-то написать пациенту, возвращают список
Notice; отправкой занимается app.notify.
"""
from __future__ import annotations

import random
import re
import secrets
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import texts
from app.config import DEFAULT_PROGRAM_SETTINGS, DEFAULT_SERVICES
from app.models import (
    AuditLog,
    BirthdayGift,
    Patient,
    QrToken,
    Referral,
    Service,
    Setting,
    SpendRequest,
    Staff,
    Transaction,
    Visit,
    VisitService,
)
from app.timeutil import now, today

LEVELS = ("bronze", "silver", "gold")
LEVEL_NAMES = {"bronze": "Bronze", "silver": "Silver", "gold": "Gold"}
POSITIVE_KINDS = {"accrual", "referral", "welcome", "gift", "manual", "refund"}
# Эти начисления двигают пациента по уровням; подарки и ручные — нет
LEVEL_KINDS = {"accrual", "referral"}
SPEND_REQUEST_TTL = timedelta(minutes=10)
QR_TTL = timedelta(minutes=10)


class LoyaltyError(Exception):
    """Ошибка бизнес-правила; текст показывается пользователю как есть."""


@dataclass
class Notice:
    telegram_id: int
    text: str
    buttons: list[tuple[str, str]] = field(default_factory=list)  # (текст, callback_data)


def notice_for(patient: Patient, text: str, buttons=None) -> list[Notice]:
    if patient.telegram_id and not patient.bot_blocked:
        return [Notice(patient.telegram_id, text, buttons or [])]
    return []


# ---------------------------------------------------------------- справочники


async def seed_defaults(session: AsyncSession) -> None:
    existing = set((await session.scalars(select(Setting.key))).all())
    for key, value in DEFAULT_PROGRAM_SETTINGS.items():
        if key not in existing:
            session.add(Setting(key=key, value=value))
    if not await session.scalar(select(func.count(Service.id))):
        for i, (name, bonus) in enumerate(DEFAULT_SERVICES):
            session.add(Service(name=name, bonus=bonus, sort=i))
    await session.flush()


async def get_settings(session: AsyncSession) -> dict[str, int]:
    cfg = dict(DEFAULT_PROGRAM_SETTINGS)
    for s in (await session.scalars(select(Setting))).all():
        cfg[s.key] = s.value
    return cfg


async def set_settings(session: AsyncSession, values: dict[str, int], staff: Staff | None) -> None:
    for key, value in values.items():
        if key not in DEFAULT_PROGRAM_SETTINGS:
            continue
        row = await session.get(Setting, key)
        if row is None:
            session.add(Setting(key=key, value=value))
        elif row.value != value:
            await audit(session, staff, "setting", f"{key}: {row.value} → {value}")
            row.value = value
    await session.flush()


async def audit(session: AsyncSession, staff: Staff | None, action: str, details: str) -> None:
    session.add(AuditLog(staff_id=staff.id if staff else None, action=action, details=details))


# ---------------------------------------------------------------- помощники


def normalize_phone(raw: str) -> str:
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 11 and digits[0] in "78":
        digits = "7" + digits[1:]
    elif len(digits) == 10:
        digits = "7" + digits
    if len(digits) != 11:
        raise LoyaltyError("Неверный номер телефона")
    return "+" + digits


_TRANSLIT = dict(
    zip(
        "абвгдеёжзийклмнопрстуфхцчшщъыьэюяәғқңөұүһі",
        ["A", "B", "V", "G", "D", "E", "E", "ZH", "Z", "I", "I", "K", "L", "M", "N", "O",
         "P", "R", "S", "T", "U", "F", "H", "C", "CH", "SH", "SH", "", "Y", "", "E", "YU",
         "YA", "A", "G", "K", "N", "O", "U", "U", "H", "I"],
    )
)


def _code_base(first_name: str) -> str:
    out = []
    for ch in first_name.lower():
        if ch in _TRANSLIT:
            out.append(_TRANSLIT[ch])
        elif ch.isascii() and ch.isalpha():
            out.append(ch.upper())
    base = "".join(out)[:8]
    return base or "DENT"


async def generate_referral_code(session: AsyncSession, first_name: str) -> str:
    base = _code_base(first_name)
    for _ in range(50):
        code = f"{base}{random.randint(100, 999)}"
        if not await session.scalar(select(Patient.id).where(Patient.referral_code == code)):
            return code
    return f"{base}{secrets.randbelow(10**6):06d}"


def max_spend(balance: int, check_amount: int, percent: int) -> int:
    return max(0, min(balance, check_amount * percent // 100))


# ---------------------------------------------------------------- баланс и уровни


async def balance(session: AsyncSession, patient_id: int) -> int:
    return int(
        await session.scalar(
            select(func.coalesce(func.sum(Transaction.amount), 0)).where(
                Transaction.patient_id == patient_id
            )
        )
    )


async def earned_last_year(session: AsyncSession, patient_id: int) -> int:
    since = now() - timedelta(days=365)
    return int(
        await session.scalar(
            select(func.coalesce(func.sum(Transaction.amount), 0)).where(
                Transaction.patient_id == patient_id,
                Transaction.counts_for_level.is_(True),
                Transaction.cancelled.is_(False),
                Transaction.created_at >= since,
            )
        )
    )


def level_for_points(points: int, cfg: dict[str, int]) -> str:
    if points >= cfg["level_gold_from"]:
        return "gold"
    if points >= cfg["level_silver_from"]:
        return "silver"
    return "bronze"


def level_multiplier_pct(level: str, cfg: dict[str, int]) -> int:
    return {
        "silver": cfg["level_silver_multiplier_pct"],
        "gold": cfg["level_gold_multiplier_pct"],
    }.get(level, 100)


async def refresh_level(session: AsyncSession, patient: Patient, cfg: dict[str, int]) -> list[Notice]:
    """Пересчитывает уровень. Повышение — сразу, понижение — не раньше чем
    через 12 месяцев после последнего повышения."""
    if patient.level_override:
        patient.level = patient.level_override
        return []
    target = level_for_points(await earned_last_year(session, patient.id), cfg)
    current = patient.level or "bronze"
    if target == current:
        return []
    if LEVELS.index(target) > LEVELS.index(current):
        patient.level = target
        patient.level_since = now()
        return notice_for(patient, texts.level_up(patient, target, cfg))
    if patient.level_since is None or patient.level_since <= now() - timedelta(days=365):
        patient.level = target
        patient.level_since = now()
    return []


async def points_to_next_level(session: AsyncSession, patient: Patient, cfg) -> tuple[str, int] | None:
    points = await earned_last_year(session, patient.id)
    if patient.level == "bronze":
        return "silver", max(0, cfg["level_silver_from"] - points)
    if patient.level == "silver":
        return "gold", max(0, cfg["level_gold_from"] - points)
    return None


async def nearest_expiry(session: AsyncSession, patient_id: int) -> tuple[int, datetime] | None:
    lot = await session.scalar(
        select(Transaction)
        .where(
            Transaction.patient_id == patient_id,
            Transaction.remaining > 0,
            Transaction.expires_at.is_not(None),
        )
        .order_by(Transaction.expires_at)
        .limit(1)
    )
    if not lot:
        return None
    total = await session.scalar(
        select(func.sum(Transaction.remaining)).where(
            Transaction.patient_id == patient_id,
            Transaction.remaining > 0,
            func.date(Transaction.expires_at) == func.date(lot.expires_at),
        )
    )
    return int(total or 0), lot.expires_at


# ---------------------------------------------------------------- операции


async def add_lot(
    session: AsyncSession,
    patient: Patient,
    kind: str,
    amount: int,
    ttl_days: int,
    *,
    comment: str = "",
    staff: Staff | None = None,
    visit_id: int | None = None,
    check_amount: int | None = None,
) -> Transaction:
    assert kind in POSITIVE_KINDS and amount > 0
    txn = Transaction(
        patient_id=patient.id,
        kind=kind,
        amount=amount,
        remaining=amount,
        expires_at=now() + timedelta(days=ttl_days) if ttl_days > 0 else None,
        counts_for_level=kind in LEVEL_KINDS,
        comment=comment,
        staff_id=staff.id if staff else None,
        visit_id=visit_id,
        check_amount=check_amount,
    )
    session.add(txn)
    await session.flush()
    return txn


async def _consume_fifo(session: AsyncSession, patient_id: int, amount: int) -> None:
    lots = (
        await session.scalars(
            select(Transaction)
            .where(Transaction.patient_id == patient_id, Transaction.remaining > 0)
            .order_by(Transaction.expires_at.is_(None), Transaction.expires_at, Transaction.id)
        )
    ).all()
    left = amount
    for lot in lots:
        if left <= 0:
            break
        take = min(lot.remaining, left)
        lot.remaining -= take
        left -= take
    if left > 0:
        raise LoyaltyError("Недостаточно бонусов на балансе")


# ---------------------------------------------------------------- регистрация


class PhoneTaken(LoyaltyError):
    pass


async def find_by_telegram(session: AsyncSession, telegram_id: int) -> Patient | None:
    return await session.scalar(select(Patient).where(Patient.telegram_id == telegram_id))


async def register_patient(
    session: AsyncSession,
    *,
    telegram_id: int,
    first_name: str,
    last_name: str,
    phone: str,
    birth_date: date | None,
    source: str,
    consent_version: str,
    referral_code: str | None = None,
    language: str = "ru",
) -> tuple[Patient, list[Notice]]:
    phone = normalize_phone(phone)
    cfg = await get_settings(session)
    patient = await session.scalar(select(Patient).where(Patient.phone == phone))
    if patient and patient.telegram_id and patient.telegram_id != telegram_id:
        raise PhoneTaken(texts.PHONE_TAKEN)
    if patient is None:
        patient = Patient(phone=phone)
        session.add(patient)
    patient.telegram_id = telegram_id
    patient.first_name = first_name
    patient.last_name = last_name
    patient.birth_date = birth_date
    patient.source = patient.source or source
    patient.language = language
    patient.consent_at = now()
    patient.consent_version = consent_version
    patient.registered_at = patient.registered_at or now()
    patient.bot_blocked = False
    if not patient.referral_code:
        patient.referral_code = await generate_referral_code(session, first_name)
    await session.flush()

    notices: list[Notice] = []
    if referral_code:
        try:
            notices += await apply_referral_code(session, patient, referral_code, check_window=False)
        except LoyaltyError:
            pass  # неверный код по ссылке не мешает регистрации
    if cfg["welcome_bonus"] > 0 and not await session.scalar(
        select(Transaction.id).where(
            Transaction.patient_id == patient.id, Transaction.kind == "welcome"
        )
    ):
        await add_lot(
            session, patient, "welcome", cfg["welcome_bonus"], cfg["welcome_bonus_ttl_days"],
            comment="Приветственный бонус",
        )
    return patient, notices


async def _is_new_client(session: AsyncSession, patient: Patient) -> bool:
    if patient.is_existing or patient.last_visit_at:
        return False
    return not await session.scalar(select(Visit.id).where(Visit.patient_id == patient.id).limit(1))


async def apply_referral_code(
    session: AsyncSession, patient: Patient, code: str, *, check_window: bool = True
) -> list[Notice]:
    cfg = await get_settings(session)
    code = (code or "").strip().upper()
    inviter = await session.scalar(select(Patient).where(Patient.referral_code == code))
    if inviter is None:
        raise LoyaltyError("Такой код не найден")
    if inviter.id == patient.id:
        raise LoyaltyError("Нельзя ввести собственный код")
    if await session.scalar(select(Referral.id).where(Referral.invited_id == patient.id)):
        raise LoyaltyError("Код пригласившего уже указан")
    if not await _is_new_client(session, patient):
        raise LoyaltyError("Код друга действует только для новых пациентов клиники")
    if (
        check_window
        and patient.registered_at
        and patient.registered_at < now() - timedelta(days=cfg["referral_code_days"])
    ):
        raise LoyaltyError(
            f"Код можно ввести в течение {cfg['referral_code_days']} дней после регистрации"
        )
    session.add(Referral(inviter_id=inviter.id, invited_id=patient.id))
    patient.referred_by_id = inviter.id
    patient.source = "Друг посоветовал"
    await session.flush()
    return notice_for(inviter, texts.FRIEND_REGISTERED)


# ---------------------------------------------------------------- визит и начисление


@dataclass
class VisitItem:
    service_id: int
    qty: int


async def record_visit(
    session: AsyncSession,
    patient: Patient,
    items: list[VisitItem],
    check_amount: int,
    staff: Staff | None,
    *,
    paid_with_bonus: int = 0,
    doctor: str = "",
    next_stage_date: date | None = None,
    comment: str = "",
) -> tuple[Visit, Transaction | None, list[Notice]]:
    cfg = await get_settings(session)
    items = [i for i in items if i.qty > 0]
    if not items:
        raise LoyaltyError("Выберите хотя бы одну услугу")
    if check_amount <= 0:
        raise LoyaltyError("Укажите сумму чека")
    if paid_with_bonus < 0 or paid_with_bonus > check_amount:
        raise LoyaltyError("Неверная сумма, оплаченная бонусами")

    visit = Visit(
        patient_id=patient.id,
        check_amount=check_amount,
        doctor=doctor,
        next_stage_date=next_stage_date,
        staff_id=staff.id if staff else None,
        comment=comment,
    )
    base_bonus = 0
    for item in items:
        svc = await session.get(Service, item.service_id)
        if svc is None:
            raise LoyaltyError("Услуга не найдена")
        visit.services.append(
            VisitService(service_id=svc.id, name=svc.name, qty=item.qty, bonus_per_unit=svc.bonus)
        )
        base_bonus += svc.bonus * item.qty
    session.add(visit)
    await session.flush()

    bonus = base_bonus * level_multiplier_pct(patient.level, cfg) // 100
    if paid_with_bonus and not cfg["earn_on_bonus_part"]:
        bonus = bonus * (check_amount - paid_with_bonus) // check_amount

    notices: list[Notice] = []
    txn = None
    if bonus > 0:
        names = ", ".join(
            f"{s.name}" + (f" ×{s.qty}" if s.qty > 1 else "") for s in visit.services
        )
        txn = await add_lot(
            session, patient, "accrual", bonus, cfg["bonus_ttl_days"],
            comment=names, staff=staff, visit_id=visit.id, check_amount=check_amount,
        )
    patient.last_visit_at = now()
    await session.flush()
    if txn:
        notices += notice_for(
            patient, texts.accrued(patient, bonus, await balance(session, patient.id))
        )
    notices += await refresh_level(session, patient, cfg)
    notices += await _maybe_reward_referral(session, patient, check_amount, cfg)
    return visit, txn, notices


async def _maybe_reward_referral(
    session: AsyncSession, patient: Patient, check_amount: int, cfg
) -> list[Notice]:
    ref = await session.scalar(
        select(Referral).where(Referral.invited_id == patient.id, Referral.status == "registered")
    )
    if ref is None or check_amount < cfg["referral_min_check"]:
        return []
    inviter = await session.get(Patient, ref.inviter_id)
    ref.status = "rewarded"
    ref.rewarded_at = now()
    notices: list[Notice] = []
    ttl = cfg["bonus_ttl_days"]
    if cfg["referral_bonus_invited"] > 0:
        await add_lot(session, patient, "referral", cfg["referral_bonus_invited"], ttl,
                      comment="Бонус за первый визит по приглашению")
        notices += notice_for(
            patient,
            texts.referral_invited_bonus(cfg["referral_bonus_invited"],
                                         await balance(session, patient.id)),
        )
    if inviter and cfg["referral_bonus_inviter"] > 0:
        await add_lot(session, inviter, "referral", cfg["referral_bonus_inviter"], ttl,
                      comment="Бонус за приглашённого друга")
        notices += notice_for(
            inviter,
            texts.referral_inviter_bonus(cfg["referral_bonus_inviter"],
                                         await balance(session, inviter.id)),
        )
        notices += await refresh_level(session, inviter, cfg)
    return notices


async def manual_accrual(
    session: AsyncSession, patient: Patient, amount: int, comment: str, staff: Staff
) -> tuple[Transaction, list[Notice]]:
    cfg = await get_settings(session)
    if amount <= 0:
        raise LoyaltyError("Сумма должна быть больше нуля")
    if not comment.strip():
        raise LoyaltyError("Для ручного начисления нужен комментарий")
    if staff.role != "owner" and amount > cfg["admin_manual_limit"]:
        raise LoyaltyError(
            f"Администратор может начислить вручную не больше {cfg['admin_manual_limit']} за раз"
        )
    txn = await add_lot(session, patient, "manual", amount, cfg["bonus_ttl_days"],
                        comment=comment.strip(), staff=staff)
    await audit(session, staff, "manual_accrual", f"patient={patient.id} amount={amount}")
    return txn, notice_for(
        patient, texts.accrued_manual(patient, amount, comment.strip(),
                                      await balance(session, patient.id))
    )


# ---------------------------------------------------------------- списание


async def create_spend_request(
    session: AsyncSession, patient: Patient, amount: int, check_amount: int, staff: Staff | None
) -> tuple[SpendRequest, list[Notice]]:
    cfg = await get_settings(session)
    if not patient.telegram_id:
        raise LoyaltyError("Пациент не зарегистрирован в боте — подтвердить списание некому")
    if check_amount <= 0:
        raise LoyaltyError("Укажите сумму чека")
    limit = max_spend(await balance(session, patient.id), check_amount, cfg["spend_limit_percent"])
    if amount <= 0:
        raise LoyaltyError("Сумма списания должна быть больше нуля")
    if amount > limit:
        raise LoyaltyError(f"Можно списать не больше {limit} бонусов")
    await session.execute(
        update(SpendRequest)
        .where(SpendRequest.patient_id == patient.id, SpendRequest.status == "pending")
        .values(status="cancelled", resolved_at=now())
    )
    req = SpendRequest(
        patient_id=patient.id, amount=amount, check_amount=check_amount,
        staff_id=staff.id if staff else None,
    )
    session.add(req)
    await session.flush()
    return req, notice_for(
        patient,
        texts.spend_confirm(amount, check_amount),
        [("✅ Да, списать", f"spend:ok:{req.id}"), ("❌ Нет", f"spend:no:{req.id}")],
    )


async def resolve_spend_request(
    session: AsyncSession, request_id: int, telegram_id: int, accept: bool
) -> tuple[SpendRequest, list[Notice]]:
    req = await session.get(SpendRequest, request_id)
    patient = await session.get(Patient, req.patient_id) if req else None
    if req is None or patient is None or patient.telegram_id != telegram_id:
        raise LoyaltyError("Запрос не найден")
    if req.status != "pending":
        raise LoyaltyError("Этот запрос уже обработан")
    if req.created_at < now() - SPEND_REQUEST_TTL:
        req.status = "expired"
        req.resolved_at = now()
        raise LoyaltyError("Время подтверждения истекло. Попросите администратора повторить.")
    req.resolved_at = now()
    if not accept:
        req.status = "declined"
        return req, []
    cfg = await get_settings(session)
    bal = await balance(session, patient.id)
    if req.amount > max_spend(bal, req.check_amount, cfg["spend_limit_percent"]):
        req.status = "failed"
        raise LoyaltyError("Недостаточно бонусов для списания")
    await _consume_fifo(session, patient.id, req.amount)
    txn = Transaction(
        patient_id=patient.id, kind="spend", amount=-req.amount,
        check_amount=req.check_amount, staff_id=req.staff_id,
        comment=f"Оплата лечения на {req.check_amount} ₸",
    )
    session.add(txn)
    await session.flush()
    req.status = "confirmed"
    req.transaction_id = txn.id
    return req, notice_for(patient, texts.spent(req.amount, bal - req.amount))


# ---------------------------------------------------------------- сторно


async def storno(
    session: AsyncSession, txn_id: int, staff: Staff, comment: str
) -> list[Notice]:
    if not comment.strip():
        raise LoyaltyError("Укажите причину отмены")
    txn = await session.get(Transaction, txn_id)
    if txn is None or txn.cancelled or txn.kind in {"storno", "expire"}:
        raise LoyaltyError("Эту операцию нельзя отменить")
    if staff.role != "owner" and txn.staff_id != staff.id:
        raise LoyaltyError("Отменить можно только свою операцию")
    if staff.role != "owner" and txn.created_at < now() - timedelta(days=1):
        raise LoyaltyError("Операции старше суток отменяет только владелец")
    cfg = await get_settings(session)
    patient = await session.get(Patient, txn.patient_id)
    if txn.amount > 0:
        if txn.remaining < txn.amount:
            raise LoyaltyError("Эти бонусы уже частично потрачены — отмена невозможна")
        txn.remaining = 0
        session.add(Transaction(
            patient_id=patient.id, kind="storno", amount=-txn.amount, related_id=txn.id,
            staff_id=staff.id, comment=f"Отмена: {comment.strip()}",
        ))
    else:  # отмена списания — возвращаем бонусы новой партией
        session.add(Transaction(
            patient_id=patient.id, kind="refund", amount=-txn.amount, remaining=-txn.amount,
            expires_at=now() + timedelta(days=cfg["bonus_ttl_days"]), related_id=txn.id,
            staff_id=staff.id, comment=f"Возврат: {comment.strip()}",
        ))
    txn.cancelled = True
    await session.flush()
    await audit(session, staff, "storno", f"txn={txn.id} reason={comment.strip()}")
    notices = notice_for(
        patient, texts.storno(txn.amount, comment.strip(), await balance(session, patient.id))
    )
    await refresh_level(session, patient, cfg)
    return notices


# ---------------------------------------------------------------- регулярные задачи


async def expire_bonuses(session: AsyncSession) -> list[Notice]:
    lots = (
        await session.scalars(
            select(Transaction).where(
                Transaction.remaining > 0,
                Transaction.expires_at.is_not(None),
                Transaction.expires_at <= now(),
            )
        )
    ).all()
    per_patient: dict[int, int] = {}
    for lot in lots:
        session.add(Transaction(
            patient_id=lot.patient_id, kind="expire", amount=-lot.remaining, related_id=lot.id,
            comment="Срок действия бонусов истёк",
        ))
        per_patient[lot.patient_id] = per_patient.get(lot.patient_id, 0) + lot.remaining
        lot.remaining = 0
    await session.flush()
    notices: list[Notice] = []
    for pid, amount in per_patient.items():
        patient = await session.get(Patient, pid)
        notices += notice_for(patient, texts.expired(amount, await balance(session, pid)))
    return notices


async def expiry_warnings(session: AsyncSession) -> list[Notice]:
    cfg = await get_settings(session)
    horizon = now() + timedelta(days=cfg["expiry_warning_days"])
    lots = (
        await session.scalars(
            select(Transaction).where(
                Transaction.remaining > 0,
                Transaction.expiry_warned.is_(False),
                Transaction.expires_at.is_not(None),
                Transaction.expires_at <= horizon,
            )
        )
    ).all()
    grouped: dict[int, list[Transaction]] = {}
    for lot in lots:
        lot.expiry_warned = True
        grouped.setdefault(lot.patient_id, []).append(lot)
    notices: list[Notice] = []
    for pid, group in grouped.items():
        patient = await session.get(Patient, pid)
        amount = sum(l.remaining for l in group)
        first = min(l.expires_at for l in group)
        notices += notice_for(patient, texts.expiry_warning(amount, first))
    return notices


async def birthday_greetings(session: AsyncSession) -> list[Notice]:
    cfg = await get_settings(session)
    d = today()
    patients = (
        await session.scalars(
            select(Patient).where(
                Patient.telegram_id.is_not(None),
                Patient.birth_date.is_not(None),
                Patient.marketing_opt_out.is_(False),
            )
        )
    ).all()
    notices: list[Notice] = []
    for p in patients:
        bd = p.birth_date
        is_today = (bd.month, bd.day) == (d.month, d.day) or (
            (bd.month, bd.day) == (2, 29) and (d.month, d.day) == (2, 28)
            and not _is_leap(d.year)
        )
        if not is_today:
            continue
        if await session.scalar(
            select(BirthdayGift.id).where(BirthdayGift.patient_id == p.id, BirthdayGift.year == d.year)
        ):
            continue
        session.add(BirthdayGift(patient_id=p.id, year=d.year))
        gift = cfg.get(f"birthday_bonus_{p.level}", 0)
        if gift > 0:
            await add_lot(session, p, "gift", gift, cfg["birthday_bonus_ttl_days"],
                          comment="Подарок на день рождения")
        notices += notice_for(p, texts.birthday(p, gift, cfg["birthday_bonus_ttl_days"]))
    await session.flush()
    return notices


def _is_leap(y: int) -> bool:
    return y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)


async def inactive_reminders(session: AsyncSession) -> list[Notice]:
    cfg = await get_settings(session)
    border = now() - timedelta(days=cfg["inactive_days"])
    patients = (
        await session.scalars(
            select(Patient).where(
                Patient.telegram_id.is_not(None),
                Patient.marketing_opt_out.is_(False),
                Patient.last_visit_at.is_not(None),
                Patient.last_visit_at < border,
                or_(
                    Patient.last_inactive_reminder_at.is_(None),
                    Patient.last_inactive_reminder_at < border,
                ),
            )
        )
    ).all()
    notices: list[Notice] = []
    for p in patients:
        p.last_inactive_reminder_at = now()
        notices += notice_for(p, texts.inactive(p, await balance(session, p.id)))
    return notices


async def next_stage_reminders(session: AsyncSession) -> list[Notice]:
    visits = (
        await session.scalars(
            select(Visit).where(
                Visit.next_stage_date.is_not(None),
                Visit.next_stage_date <= today(),
                Visit.next_stage_notified.is_(False),
            )
        )
    ).all()
    notices: list[Notice] = []
    for v in visits:
        v.next_stage_notified = True
        p = await session.get(Patient, v.patient_id)
        notices += notice_for(p, texts.next_stage(p), [("📅 Записаться", "menu:book")])
    return notices


async def revoke_consent(session: AsyncSession, patient: Patient) -> None:
    """Отзыв согласия: обезличиваем профиль, остаток бонусов сгорает."""
    lots = (
        await session.scalars(
            select(Transaction).where(Transaction.patient_id == patient.id, Transaction.remaining > 0)
        )
    ).all()
    for lot in lots:
        session.add(Transaction(
            patient_id=patient.id, kind="expire", amount=-lot.remaining, related_id=lot.id,
            comment="Отзыв согласия на обработку данных",
        ))
        lot.remaining = 0
    patient.telegram_id = None
    patient.first_name = ""
    patient.last_name = "Удалён"
    patient.phone = f"deleted-{patient.id}"
    patient.birth_date = None
    patient.consent_at = None
    patient.crm_id = None
    patient.comment = ""
    patient.marketing_opt_out = True
    await session.flush()


# ---------------------------------------------------------------- QR и поиск


async def issue_qr(session: AsyncSession, patient: Patient) -> QrToken:
    await session.execute(
        update(QrToken).where(QrToken.patient_id == patient.id).values(expires_at=now())
    )
    for _ in range(20):
        code = f"{secrets.randbelow(10**6):06d}"
        clash = await session.scalar(
            select(QrToken.id).where(QrToken.short_code == code, QrToken.expires_at > now())
        )
        if not clash:
            break
    qr = QrToken(
        patient_id=patient.id,
        token="ADB-" + secrets.token_urlsafe(18),
        short_code=code,
        expires_at=now() + QR_TTL,
    )
    session.add(qr)
    await session.flush()
    return qr


async def find_by_qr(session: AsyncSession, value: str) -> Patient | None:
    value = (value or "").strip()
    cond = QrToken.token == value if value.startswith("ADB-") else QrToken.short_code == value
    qr = await session.scalar(select(QrToken).where(cond, QrToken.expires_at > now()))
    return await session.get(Patient, qr.patient_id) if qr else None


async def search_patients(session: AsyncSession, query: str, limit: int = 30) -> list[Patient]:
    q = (query or "").strip()
    if not q:
        return []
    if q.startswith("ADB-") or (q.isdigit() and len(q) == 6):
        p = await find_by_qr(session, q)
        if p:
            return [p]
    digits = re.sub(r"\D", "", q)
    conds = [
        Patient.first_name.ilike(f"%{q}%"),
        Patient.last_name.ilike(f"%{q}%"),
        Patient.referral_code == q.upper(),
    ]
    if len(digits) >= 4:
        conds.append(Patient.phone.like(f"%{digits[-10:]}%"))
    parts = q.split()
    if len(parts) == 2:
        conds.append(
            (Patient.first_name.ilike(f"%{parts[0]}%")) & (Patient.last_name.ilike(f"%{parts[1]}%"))
        )
    return list(
        (await session.scalars(select(Patient).where(or_(*conds)).order_by(Patient.last_name).limit(limit))).all()
    )
