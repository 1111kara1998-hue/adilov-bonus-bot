"""Все тексты, которые видит пациент. Чтобы поменять формулировку — правьте здесь."""
from __future__ import annotations

from datetime import datetime

from app.config import settings
from app.timeutil import fmt_date, fmt_num

CONSENT_VERSION = "2026-12"

LEVEL_TITLES = {"bronze": "🥉 Bronze", "silver": "🥈 Silver", "gold": "🥇 Gold"}

LEVEL_PERKS = {
    "bronze": "стандартные бонусы за лечение",
    "silver": "бесплатная профчистка 1 раз в год, бонусы ×1,1",
    "gold": "приоритетная запись, бесплатная диагностика, подарок на день рождения, бонусы ×1,2",
}

# ---- кнопки главного меню
BTN_BALANCE = "💰 Мой баланс"
BTN_QR = "📱 Мой QR-код"
BTN_HISTORY = "📜 История"
BTN_INVITE = "🎁 Пригласить друга"
BTN_BOOK = "📅 Записаться на приём"
BTN_PROMO = "🔥 Акции месяца"
BTN_BIRTHDAY = "🎂 День рождения"
BTN_CONTACT = "💬 Связаться с администратором"
MAIN_MENU = [
    [BTN_BALANCE, BTN_QR],
    [BTN_HISTORY, BTN_INVITE],
    [BTN_BOOK, BTN_PROMO],
    [BTN_BIRTHDAY, BTN_CONTACT],
]

SOURCES = ["Instagram", "2GIS", "Google", "Друг посоветовал", "Проходил мимо", "Другое"]

# ---- регистрация
WELCOME = (
    f"🦷 <b>{settings.clinic_name} Bonus</b>\n\n"
    "Получайте бонусы за лечение и за друзей, которых приводите в клинику, "
    "и оплачивайте ими до 20% следующих услуг.\n\n"
    "Регистрация займёт 1 минуту."
)
BTN_REGISTER = "Зарегистрироваться"


def consent_text() -> str:
    link = f'\n\n<a href="{settings.privacy_url}">Политика конфиденциальности</a>' if settings.privacy_url else ""
    return (
        "Для участия в программе нам нужно ваше согласие на обработку персональных данных "
        "(имя, телефон, дата рождения) в соответствии с Законом РК "
        "«О персональных данных и их защите».\n\n"
        "Данные используются только для начисления бонусов и уведомлений клиники "
        "и не передаются третьим лицам." + link
    )


BTN_AGREE = "✅ Согласен"
BTN_DISAGREE = "Не согласен"
CONSENT_DECLINED = (
    "Без согласия мы не можем зарегистрировать вас в программе. "
    "Если передумаете — нажмите /start."
)
ASK_NAME = "Как вас зовут? Напишите <b>имя и фамилию</b>, например: Алмас Ахметов"
BAD_NAME = "Пожалуйста, напишите имя и фамилию буквами, например: Алмас Ахметов"
ASK_PHONE = "Нажмите кнопку ниже, чтобы поделиться номером телефона 👇"
BTN_SHARE_PHONE = "📞 Поделиться контактом"
BAD_PHONE = "Нужен ваш собственный номер — нажмите кнопку «📞 Поделиться контактом» ниже."
ASK_BIRTHDAY = "Дата рождения в формате <b>ДД.ММ.ГГГГ</b>, например 15.03.1990"
BAD_BIRTHDAY = "Не получилось распознать дату. Напишите в формате ДД.ММ.ГГГГ, например 15.03.1990"
ASK_SOURCE = "Как вы узнали о клинике?"
PHONE_TAKEN = (
    "Этот номер уже привязан к другому аккаунту Telegram. "
    "Свяжитесь с администратором клиники — мы поможем."
)


def registered(name: str, code: str) -> str:
    return (
        f"🎉 Готово, {name}! Вы участник программы {settings.clinic_name} Bonus.\n\n"
        "Покажите <b>QR-код</b> на ресепшене при каждом визите — и получайте бонусы.\n"
        f"Ваш код для друзей: <code>{code}</code>"
    )


# ---- меню


def balance_screen(p, bal: int, next_level, expiry) -> str:
    lines = [
        f"<b>{p.full_name}</b>",
        f"Баланс: <b>{fmt_num(bal)}</b> бонусов",
        f"Уровень: {LEVEL_TITLES.get(p.level, p.level)}",
        f"<i>{LEVEL_PERKS.get(p.level, '')}</i>",
    ]
    if next_level:
        lvl, need = next_level
        lines.append(f"\nДо уровня {LEVEL_TITLES[lvl]}: {fmt_num(need)} бонусов")
    if expiry:
        amount, when = expiry
        lines.append(f"\n⏳ {fmt_num(amount)} бонусов сгорят {fmt_date(when)}")
    lines.append("\n1 бонус = 1 ₸. Оплатить бонусами можно до 20% стоимости лечения.")
    return "\n".join(lines)


def qr_caption(short_code: str) -> str:
    return (
        "Покажите этот QR-код администратору.\n"
        f"Или назовите код: <b>{short_code[:3]} {short_code[3:]}</b>\n\n"
        "Код действует 10 минут."
    )


BTN_REFRESH_QR = "🔄 Обновить"

KIND_TITLES = {
    "accrual": "Лечение",
    "referral": "Бонус за друга",
    "welcome": "Приветственный бонус",
    "gift": "Подарок",
    "manual": "Начисление",
    "refund": "Возврат",
    "spend": "Оплата бонусами",
    "expire": "Сгорание",
    "storno": "Отмена",
}

HISTORY_EMPTY = "Операций пока нет. Бонусы появятся после первого визита."
BTN_MORE = "Показать ещё"


def history_line(t) -> str:
    sign = "+" if t.amount > 0 else "−"
    title = KIND_TITLES.get(t.kind, t.kind)
    detail = f" · {t.comment}" if t.comment and t.kind in {"accrual", "manual", "gift"} else ""
    return f"{fmt_date(t.created_at)}  {sign}{fmt_num(abs(t.amount))}  {title}{detail}"


def invite_screen(code: str, link: str, cfg, invited: list) -> str:
    lines = [
        "🎁 <b>Приведи друга</b>\n",
        f"Друг получит <b>{fmt_num(cfg['referral_bonus_invited'])}</b> бонусов, "
        f"а вы — <b>{fmt_num(cfg['referral_bonus_inviter'])}</b>, "
        "когда друг придёт на первое лечение"
        + (f" от {fmt_num(cfg['referral_min_check'])} ₸." if cfg["referral_min_check"] else "."),
        f"\nВаш код: <code>{code}</code>",
        f"Ссылка: {link}",
    ]
    if invited:
        status = {"registered": "зарегистрировался", "rewarded": "✅ бонус начислен",
                  "rejected": "не засчитан"}
        lines.append("\n<b>Ваши друзья:</b>")
        for i, r in enumerate(invited, 1):
            lines.append(f"{i}. {r.invited.first_name} — {status.get(r.status, r.status)}")
    return "\n".join(lines)


def share_text(code: str, link: str) -> str:
    return (
        f"Я лечусь в {settings.clinic_name} — рекомендую! "
        f"По моей ссылке получишь бонусы на первое лечение: {link} (код {code})"
    )


BTN_SHARE = "📤 Поделиться"
BTN_ENTER_CODE = "Ввести код пригласившего"
ASK_REF_CODE = "Напишите код друга, который вас пригласил (например, ALMAS123)"
REF_CODE_OK = "✅ Код принят! Бонусы начислятся после вашего первого лечения."
FRIEND_REGISTERED = "👋 По вашей ссылке зарегистрировался друг. Бонусы начислим, когда он придёт на лечение."

BOOK_ASK_SERVICE = "На какую услугу хотите записаться?"
BOOK_OTHER = "Другое / консультация"
BOOK_ASK_TIME = "Когда вам удобно? Напишите день и время, например: «завтра после 15:00»"
BOOK_DONE = "📨 Заявка отправлена! Администратор свяжется с вами, чтобы подтвердить время."
BTN_CALL = "📞 Позвонить"

PROMO_EMPTY = "Сейчас акций нет — загляните позже 🙂"


def birthday_screen(p, cfg) -> str:
    gift = cfg.get(f"birthday_bonus_{p.level}", 0)
    lines = ["🎂 <b>Подарок на день рождения</b>\n"]
    lines.append(
        f"В день рождения мы дарим бонусы: Bronze — {fmt_num(cfg['birthday_bonus_bronze'])}, "
        f"Silver — {fmt_num(cfg['birthday_bonus_silver'])}, Gold — {fmt_num(cfg['birthday_bonus_gold'])}. "
        f"Подарок действует {cfg['birthday_bonus_ttl_days']} дней."
    )
    if p.birth_date:
        lines.append(f"\nВаша дата рождения: {fmt_date(p.birth_date)}")
        lines.append(f"Ваш подарок на уровне {LEVEL_TITLES[p.level]}: {fmt_num(gift)} бонусов")
    return "\n".join(lines)


def contact_screen() -> str:
    lines = [f"🦷 <b>{settings.clinic_name}</b>", f"📞 {settings.clinic_phone}"]
    if settings.clinic_whatsapp:
        lines.append(f"WhatsApp: https://wa.me/{settings.clinic_whatsapp.lstrip('+')}")
    if settings.clinic_address:
        lines.append(f"📍 {settings.clinic_address}")
    if settings.clinic_2gis_url:
        lines.append(f"2GIS: {settings.clinic_2gis_url}")
    lines.append(f"🕘 {settings.clinic_hours}")
    lines.append("\nМожно написать вопрос прямо здесь — нажмите «Написать».")
    return "\n".join(lines)


BTN_WRITE = "✍️ Написать"
ASK_QUESTION = "Напишите ваш вопрос одним сообщением — администратор ответит здесь же."
QUESTION_SENT = "📨 Сообщение отправлено администратору."
ADMIN_REPLY_PREFIX = "💬 <b>Ответ администратора:</b>\n"

NOT_REGISTERED = "Сначала зарегистрируйтесь — нажмите /start"
UNKNOWN = "Выберите действие в меню ниже 👇"

SETTINGS_TEXT = "⚙️ Настройки"
BTN_UNSUBSCRIBE = "🔕 Не присылать акции"
BTN_SUBSCRIBE = "🔔 Присылать акции"
BTN_REVOKE = "Удалить мои данные"
REVOKE_CONFIRM = (
    "Вы отзываете согласие на обработку данных. Ваш профиль будет обезличен, "
    "бонусы сгорят. Продолжить?"
)
REVOKED = "Ваши данные удалены. Спасибо, что были с нами!"

# ---- уведомления


def accrued(p, amount: int, bal: int) -> str:
    return (
        f"{p.first_name}, вам начислено <b>{fmt_num(amount)}</b> бонусов за лечение. "
        f"Ваш баланс <b>{fmt_num(bal)}</b> бонусов."
    )


def accrued_manual(p, amount: int, comment: str, bal: int) -> str:
    return (
        f"{p.first_name}, вам начислено <b>{fmt_num(amount)}</b> бонусов ({comment}). "
        f"Ваш баланс <b>{fmt_num(bal)}</b> бонусов."
    )


def spend_confirm(amount: int, check: int) -> str:
    return (
        f"Списать <b>{fmt_num(amount)}</b> бонусов в счёт лечения на {fmt_num(check)} ₸?\n"
        f"К оплате останется {fmt_num(check - amount)} ₸."
    )


def spent(amount: int, bal: int) -> str:
    return f"✅ Списано {fmt_num(amount)} бонусов. Остаток: <b>{fmt_num(bal)}</b>."


SPEND_DECLINED = "Списание отменено."


def storno(amount: int, reason: str, bal: int) -> str:
    if amount > 0:
        return f"Начисление {fmt_num(amount)} бонусов отменено ({reason}). Баланс: {fmt_num(bal)}."
    return f"Вам возвращено {fmt_num(-amount)} бонусов ({reason}). Баланс: {fmt_num(bal)}."


def level_up(p, level: str, cfg) -> str:
    return (
        f"🎉 Поздравляем, {p.first_name}! Ваш уровень — <b>{LEVEL_TITLES[level]}</b>.\n"
        f"Теперь вам доступно: {LEVEL_PERKS[level]}."
    )


def referral_invited_bonus(amount: int, bal: int) -> str:
    return f"🎁 Вам начислено {fmt_num(amount)} бонусов за первый визит по приглашению друга. Баланс: {fmt_num(bal)}."


def referral_inviter_bonus(amount: int, bal: int) -> str:
    return f"🎁 Ваш друг пришёл на лечение — вам начислено <b>{fmt_num(amount)}</b> бонусов! Баланс: {fmt_num(bal)}."


def expired(amount: int, bal: int) -> str:
    return f"Сгорело {fmt_num(amount)} бонусов — истёк срок действия. Баланс: {fmt_num(bal)}."


def expiry_warning(amount: int, when: datetime) -> str:
    return (
        f"⏳ {fmt_num(amount)} бонусов сгорят {fmt_date(when)}. "
        "Используйте их при следующем визите — оплатить можно до 20% лечения."
    )


def birthday(p, gift: int, ttl: int) -> str:
    text = f"🎂 {p.first_name}, с днём рождения! Команда {settings.clinic_name} желает вам здоровья и красивой улыбки."
    if gift:
        text += f"\n\nНаш подарок — <b>{fmt_num(gift)}</b> бонусов. Они действуют {ttl} дней."
    return text


def inactive(p, bal: int) -> str:
    text = f"{p.first_name}, давно вас не видели! Пора на профилактический осмотр 🦷"
    if bal > 0:
        text += f"\nУ вас {fmt_num(bal)} бонусов — их можно использовать при оплате."
    return text


def next_stage(p) -> str:
    return f"{p.first_name}, напоминаем: пора на следующий этап лечения. Записаться?"
