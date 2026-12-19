"""Настройки приложения. Всё читается из переменных окружения (файл .env)."""
import os
from dataclasses import dataclass, field
from pathlib import Path


def _load_dotenv(path: Path) -> None:
    """Простейший загрузчик .env без внешних зависимостей."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def _int(name: str, default: int) -> int:
    return int(os.getenv(name, default))


@dataclass(frozen=True)
class Settings:
    bot_token: str = os.getenv("BOT_TOKEN", "")
    bot_username: str = os.getenv("BOT_USERNAME", "")
    # Чат (группа) администраторов: сюда приходят заявки на запись и вопросы
    admin_chat_id: int = _int("ADMIN_CHAT_ID", 0)
    database_url: str = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///./data/bonus.db")
    secret_key: str = os.getenv("SECRET_KEY", "change-me")
    timezone: str = os.getenv("TIMEZONE", "Asia/Almaty")
    web_host: str = os.getenv("WEB_HOST", "0.0.0.0")
    web_port: int = _int("WEB_PORT", 8000)

    clinic_name: str = os.getenv("CLINIC_NAME", "Adilov Dental")
    clinic_phone: str = os.getenv("CLINIC_PHONE", "+7 700 000 00 00")
    clinic_whatsapp: str = os.getenv("CLINIC_WHATSAPP", "")
    clinic_address: str = os.getenv("CLINIC_ADDRESS", "")
    clinic_2gis_url: str = os.getenv("CLINIC_2GIS_URL", "")
    clinic_hours: str = os.getenv("CLINIC_HOURS", "Пн–Сб 09:00–20:00")
    privacy_url: str = os.getenv("PRIVACY_URL", "")


settings = Settings()

# Значения программы лояльности по умолчанию. Владелец меняет их в панели
# (раздел «Настройки»); здесь только стартовые значения для новой базы.
DEFAULT_PROGRAM_SETTINGS: dict[str, int] = {
    "spend_limit_percent": 20,          # максимум оплаты бонусами, % от чека
    "bonus_ttl_days": 365,              # срок жизни начисления
    "expiry_warning_days": 14,          # предупреждение до сгорания
    "welcome_bonus": 0,                 # приветственный бонус
    "welcome_bonus_ttl_days": 90,
    "referral_bonus_inviter": 5000,     # пригласившему
    "referral_bonus_invited": 3000,     # новому пациенту
    "referral_min_check": 15000,        # мин. чек первого визита друга, ₸
    "referral_code_days": 7,            # сколько дней можно ввести код после регистрации
    "level_silver_from": 10000,         # начислено за 12 мес.
    "level_gold_from": 50000,
    "level_silver_multiplier_pct": 110,  # ×1,1
    "level_gold_multiplier_pct": 120,    # ×1,2
    "admin_manual_limit": 5000,         # ручное начисление админом за раз
    "inactive_days": 180,               # «давно не были»
    "earn_on_bonus_part": 0,            # 1 = начислять и на часть чека, оплаченную бонусами
    "birthday_bonus_bronze": 0,         # подарок на день рождения, бонусов
    "birthday_bonus_silver": 1000,
    "birthday_bonus_gold": 3000,
    "birthday_bonus_ttl_days": 30,
}

DEFAULT_SERVICES: list[tuple[str, int]] = [
    ("Профессиональная чистка", 500),
    ("Пломба", 1000),
    ("Лечение канала", 1500),
    ("Коронка", 3000),
    ("Имплантация (1 имплант)", 5000),
]
