from datetime import date, timedelta

import pytest
from sqlalchemy import select

from app.models import Patient, Referral, Service, Staff, Transaction
from app.services import loyalty as L
from app.timeutil import now

pytestmark = pytest.mark.asyncio


async def make_staff(s, role="admin"):
    st = Staff(name="Админ", login=f"a{role}", password_hash="x", role=role)
    s.add(st)
    await s.flush()
    return st


async def reg(s, tg, name="Алмас", phone="+77010000001", ref=None):
    p, notices = await L.register_patient(
        s, telegram_id=tg, first_name=name, last_name="Ахметов", phone=phone,
        birth_date=date(1990, 3, 15), source="Instagram", consent_version="t", referral_code=ref,
    )
    return p, notices


async def svc(s, name):
    return await s.scalar(select(Service).where(Service.name.like(f"{name}%")))


async def test_phone_normalization():
    assert L.normalize_phone("8 (701) 123-45-67") == "+77011234567"
    assert L.normalize_phone("+7 701 123 45 67") == "+77011234567"
    assert L.normalize_phone("7011234567") == "+77011234567"
    with pytest.raises(L.LoyaltyError):
        L.normalize_phone("12345")


async def test_registration_creates_code_and_zero_balance(session):
    p, _ = await reg(session, 1)
    assert p.referral_code.startswith("ALMAS")
    assert p.level == "bronze"
    assert await L.balance(session, p.id) == 0


async def test_phone_bound_to_other_telegram(session):
    await reg(session, 1)
    with pytest.raises(L.PhoneTaken):
        await reg(session, 2)


async def test_fixed_bonus_per_service_with_qty(session):
    st = await make_staff(session)
    p, _ = await reg(session, 1)
    filling = await svc(session, "Пломба")
    implant = await svc(session, "Имплантация")
    _, txn, notices = await L.record_visit(
        session, p, [L.VisitItem(filling.id, 3), L.VisitItem(implant.id, 1)], 1_000_000, st
    )
    assert txn.amount == 3 * 1000 + 5000  # а не 5% от 1 000 000
    assert await L.balance(session, p.id) == 8000
    assert "8 000" in notices[0].text


async def test_spend_limit_20_percent_and_confirmation(session):
    st = await make_staff(session)
    p, _ = await reg(session, 1)
    await L.add_lot(session, p, "manual", 50_000, 365)
    with pytest.raises(L.LoyaltyError):
        await L.create_spend_request(session, p, 20_001, 100_000, st)
    req, notices = await L.create_spend_request(session, p, 20_000, 100_000, st)
    assert notices[0].buttons[0][1] == f"spend:ok:{req.id}"
    assert await L.balance(session, p.id) == 50_000  # без подтверждения не списано
    with pytest.raises(L.LoyaltyError):  # чужой telegram не может подтвердить
        await L.resolve_spend_request(session, req.id, 999, True)
    await L.resolve_spend_request(session, req.id, 1, True)
    assert await L.balance(session, p.id) == 30_000
    with pytest.raises(L.LoyaltyError):  # повторно нельзя
        await L.resolve_spend_request(session, req.id, 1, True)


async def test_spend_fifo_oldest_first(session):
    p, _ = await reg(session, 1)
    old = await L.add_lot(session, p, "manual", 1000, 30)
    new = await L.add_lot(session, p, "manual", 1000, 365)
    req, _ = await L.create_spend_request(session, p, 1500, 100_000, None)
    await L.resolve_spend_request(session, req.id, 1, True)
    assert old.remaining == 0 and new.remaining == 500


async def test_expiry(session):
    p, _ = await reg(session, 1)
    lot = await L.add_lot(session, p, "manual", 1200, 365)
    lot.expires_at = now() + timedelta(days=10)
    warn = await L.expiry_warnings(session)
    assert "1 200" in warn[0].text
    assert await L.expiry_warnings(session) == []  # второй раз не предупреждаем
    lot.expires_at = now() - timedelta(seconds=1)
    notices = await L.expire_bonuses(session)
    assert await L.balance(session, p.id) == 0
    assert "Сгорело 1 200" in notices[0].text


async def test_referral_rewarded_after_first_paid_visit(session):
    st = await make_staff(session)
    inviter, _ = await reg(session, 1)
    friend, notices = await reg(session, 2, name="Дана", phone="+77010000002", ref=inviter.referral_code)
    assert notices and notices[0].telegram_id == 1
    cleaning = await svc(session, "Профессиональная")
    # консультация на 5 000 ₸ — ниже порога, бонус за друга не даём
    await L.record_visit(session, friend, [L.VisitItem(cleaning.id, 1)], 5_000, st)
    assert await L.balance(session, inviter.id) == 0
    await L.record_visit(session, friend, [L.VisitItem(cleaning.id, 1)], 20_000, st)
    assert await L.balance(session, inviter.id) == 5000
    assert await L.balance(session, friend.id) == 500 + 500 + 3000
    ref = await session.scalar(select(Referral))
    assert ref.status == "rewarded"
    # третий визит — повторно не начисляем
    await L.record_visit(session, friend, [L.VisitItem(cleaning.id, 1)], 20_000, st)
    assert await L.balance(session, inviter.id) == 5000


async def test_referral_rejected_for_existing_patient_and_self(session):
    st = await make_staff(session)
    inviter, _ = await reg(session, 1)
    with pytest.raises(L.LoyaltyError):
        await L.apply_referral_code(session, inviter, inviter.referral_code)
    old = Patient(phone="+77010000003", first_name="Старый", is_existing=True)
    session.add(old)
    await session.flush()
    p, notices = await reg(session, 3, name="Старый", phone="+77010000003", ref=inviter.referral_code)
    assert notices == []
    assert await session.scalar(select(Referral)) is None


async def test_levels_up_and_multiplier(session):
    st = await make_staff(session)
    p, _ = await reg(session, 1)
    implant = await svc(session, "Имплантация")
    _, _, notices = await L.record_visit(session, p, [L.VisitItem(implant.id, 2)], 800_000, st)
    assert p.level == "silver"
    assert any("Silver" in n.text for n in notices)
    _, txn, _ = await L.record_visit(session, p, [L.VisitItem(implant.id, 1)], 400_000, st)
    assert txn.amount == 5500  # ×1,1 на Silver


async def test_level_counts_earned_not_balance(session):
    st = await make_staff(session)
    p, _ = await reg(session, 1)
    implant = await svc(session, "Имплантация")
    await L.record_visit(session, p, [L.VisitItem(implant.id, 2)], 800_000, st)
    req, _ = await L.create_spend_request(session, p, 10_000, 100_000, st)
    await L.resolve_spend_request(session, req.id, 1, True)
    await L.refresh_level(session, p, await L.get_settings(session))
    assert p.level == "silver"  # потратил бонусы — уровень остался


async def test_no_bonus_on_part_paid_with_bonuses(session):
    st = await make_staff(session)
    p, _ = await reg(session, 1)
    crown = await svc(session, "Коронка")
    _, txn, _ = await L.record_visit(
        session, p, [L.VisitItem(crown.id, 1)], 100_000, st, paid_with_bonus=20_000
    )
    assert txn.amount == 2400


async def test_manual_limit_for_admin(session):
    admin = await make_staff(session)
    owner = await make_staff(session, "owner")
    p, _ = await reg(session, 1)
    with pytest.raises(L.LoyaltyError):
        await L.manual_accrual(session, p, 6000, "компенсация", admin)
    with pytest.raises(L.LoyaltyError):
        await L.manual_accrual(session, p, 100, "", admin)
    await L.manual_accrual(session, p, 6000, "компенсация", owner)
    assert await L.balance(session, p.id) == 6000


async def test_storno(session):
    st = await make_staff(session)
    p, _ = await reg(session, 1)
    filling = await svc(session, "Пломба")
    _, txn, _ = await L.record_visit(session, p, [L.VisitItem(filling.id, 1)], 30_000, st)
    await L.storno(session, txn.id, st, "ошибка")
    assert await L.balance(session, p.id) == 0
    with pytest.raises(L.LoyaltyError):
        await L.storno(session, txn.id, st, "ещё раз")

    lot = await L.add_lot(session, p, "manual", 10_000, 365)
    req, _ = await L.create_spend_request(session, p, 5000, 50_000, st)
    await L.resolve_spend_request(session, req.id, 1, True)
    with pytest.raises(L.LoyaltyError):  # уже потрачено — сторно начисления нельзя
        await L.storno(session, lot.id, st, "x")
    await L.storno(session, req.transaction_id, st, "возврат услуги")
    assert await L.balance(session, p.id) == 10_000


async def test_balance_equals_remaining(session):
    """Инвариант: баланс = сумма остатков всех партий."""
    st = await make_staff(session)
    p, _ = await reg(session, 1)
    await L.add_lot(session, p, "manual", 7000, 365)
    await L.add_lot(session, p, "manual", 3000, 30)
    req, _ = await L.create_spend_request(session, p, 4000, 100_000, st)
    await L.resolve_spend_request(session, req.id, 1, True)
    rem = sum(t.remaining for t in (await session.scalars(select(Transaction))).all())
    assert rem == await L.balance(session, p.id) == 6000


async def test_qr_lookup(session):
    p, _ = await reg(session, 1)
    qr = await L.issue_qr(session, p)
    assert (await L.find_by_qr(session, qr.token)).id == p.id
    assert (await L.find_by_qr(session, qr.short_code)).id == p.id
    qr2 = await L.issue_qr(session, p)  # старый код перестаёт работать
    assert await L.find_by_qr(session, qr.token) is None
    assert (await L.search_patients(session, qr2.short_code))[0].id == p.id
    assert (await L.search_patients(session, "701 000 00 01"))[0].id == p.id
    assert (await L.search_patients(session, "Алмас Ахм"))[0].id == p.id


async def test_birthday_gift_once_per_year(session):
    p, _ = await reg(session, 1)
    today = now().date()
    p.birth_date = date(1990, today.month, today.day) if (today.month, today.day) != (2, 29) else date(1992, 2, 29)
    p.level = "gold"
    notices = await L.birthday_greetings(session)
    assert len(notices) == 1 and "3 000" in notices[0].text
    assert await L.birthday_greetings(session) == []
