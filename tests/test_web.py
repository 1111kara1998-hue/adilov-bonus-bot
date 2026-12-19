"""Сквозной тест веб-панели на временной базе."""
import re
from datetime import date

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select

from app.db import SessionLocal, init_db
from app.main import app
from app.models import Service, SpendRequest, Staff
from app.services import loyalty as L
from app.web.auth import hash_password

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def setup():
    await init_db()
    async with SessionLocal() as s:
        if not await s.scalar(select(Staff).where(Staff.login == "owner")):
            s.add(Staff(name="Владелец", login="owner", password_hash=hash_password("ownerpass1"), role="owner"))
            s.add(Staff(name="Айгерим", login="admin", password_hash=hash_password("adminpass1"), role="admin"))
        p = await L.find_by_telegram(s, 555)
        if not p:
            p, _ = await L.register_patient(
                s, telegram_id=555, first_name="Алмас", last_name="Ахметов", phone="+77019998877",
                birth_date=date(1990, 1, 1), source="Instagram", consent_version="t",
            )
        await s.commit()
        yield p


async def client(login: str, password: str) -> httpx.AsyncClient:
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    r = await c.post("/login", data={"login": login, "password": password})
    assert r.status_code == 303 and r.headers["location"] == "/"
    return c


async def test_login_required_and_bad_password(setup):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get("/")
        assert r.status_code == 303 and r.headers["location"] == "/login"
        r = await c.post("/login", data={"login": "owner", "password": "wrong"})
        assert r.headers["location"] == "/login"


async def test_reception_flow(setup):
    p = setup
    c = await client("admin", "adminpass1")
    r = await c.get("/patients", params={"q": "8 701 999 88 77"})
    assert "Алмас Ахметов" in r.text

    async with SessionLocal() as s:
        qr = await L.issue_qr(s, p)
        await s.commit()
        implant = await s.scalar(select(Service).where(Service.name.like("Имплантация%")))
        filling = await s.scalar(select(Service).where(Service.name == "Пломба"))
    r = await c.get("/patients", params={"q": qr.token})
    assert r.status_code == 303 and r.headers["location"] == f"/patients/{p.id}"

    r = await c.get(f"/patients/{p.id}")
    assert r.status_code == 200 and "Начислить за визит" in r.text

    r = await c.post(f"/patients/{p.id}/visit", data={
        f"qty_{implant.id}": "1", f"qty_{filling.id}": "2", "check_amount": "450000",
        "paid_with_bonus": "0", "doctor": "Др. Адилов", "next_stage_date": "",
    })
    assert r.status_code == 303
    r = await c.get(f"/patients/{p.id}")
    assert "Визит сохранён, начислено 7 000 бонусов" in r.text

    # больше 20% от чека нельзя
    r = await c.post(f"/patients/{p.id}/spend", data={"check_amount": "10000", "amount": "2001"}, follow_redirects=True)
    assert "Можно списать не больше 2000" in r.text
    r = await c.post(f"/patients/{p.id}/spend", data={"check_amount": "10000", "amount": "2000"})
    rid = int(r.headers["location"].rsplit("/", 1)[1])
    r = await c.get(f"/spend/{rid}")
    assert "Ждём подтверждения" in r.text
    async with SessionLocal() as s:
        await L.resolve_spend_request(s, rid, 555, True)
        await s.commit()
    r = await c.get(f"/spend/{rid}")
    assert "Бонусы списаны" in r.text

    # админ не может зайти в настройки владельца
    r = await c.get("/settings")
    assert r.status_code == 303 and r.headers["location"] == "/"
    # ручное начисление сверх лимита админа
    r = await c.post(f"/patients/{p.id}/manual", data={"amount": "9000", "comment": "x"}, follow_redirects=True)
    flashes = re.findall(r'class="flash[^"]*">(.*?)</div>', r.text, re.S)
    assert any("не больше 5000" in f for f in flashes), flashes
    r = await c.get("/operations")
    assert "Оплата бонусами" in r.text
    await c.aclose()


async def test_owner_pages_render(setup):
    c = await client("owner", "ownerpass1")
    for url in ["/", "/patients", "/operations", "/appointments", "/services", "/settings",
                "/promotions", "/broadcast", "/reports", "/import", "/staff"]:
        r = await c.get(url)
        assert r.status_code == 200, url
    r = await c.post("/settings", data={"spend_limit_percent": "25"}, follow_redirects=True)
    assert 'name="spend_limit_percent" type="number" min="0" value="25"' in r.text
    await c.post("/settings", data={"spend_limit_percent": "20"})
    r = await c.post("/promotions", data={"title": "Чистка −20%", "text": "до конца месяца", "valid_until": ""},
                     follow_redirects=True)
    assert "Чистка −20%" in r.text
    r = await c.get("/export/patients.csv")
    assert r.status_code == 200 and "Ахметов" in r.content.decode("utf-8-sig")
    csv_data = "телефон;имя;фамилия;дата рождения;последний визит\n87015554433;Дана;Сейтова;01.02.1985;10.05.2025\nплохой;x;y;;\n"
    r = await c.post("/import", files={"file": ("base.csv", csv_data.encode("utf-8"), "text/csv")}, follow_redirects=True)
    assert "добавлено 1" in r.text and "пропущено 1" in r.text
    r = await c.post("/broadcast", data={"segment": "all", "text": "Тест"}, follow_redirects=True)
    assert re.search(r"Рассылка запущена: \d+ получател", r.text)
    await c.aclose()
