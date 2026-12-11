"""UI strings of the Telegram area: Uzbek (default), English, Russian.

`tr(key, lang, **args)`; `lang` "" or unknown falls back to Uzbek, a missing translation to English.
"""

from __future__ import annotations

from typing import Any

from ..core.language import resolve_language

STRINGS: dict[str, dict[str, str]] = {
    # --- account / login ---
    "login.account_conflict": {
        "ru": "Этот аккаунт уже подключён или QR отсканирован другим аккаунтом. Выберите нужный аккаунт на телефоне.",
        "en": "This account is already connected or the scan came from another account. Choose the account on your phone.",
        "uz": "Bu akkaunt ulangan yoki QR kod boshqa akkauntdan skanerlangan. Telefonda kerakli akkauntni tanlang.",
    },
    "login.no_api": {
        "uz": "Avval my.telegram.org saytidan olingan api_id va api_hash ni kiriting.",
        "en": "First enter the api_id and api_hash from my.telegram.org.",
        "ru": "Сначала введите api_id и api_hash с my.telegram.org.",
    },
    "login.bad_api": {
        "uz": "api_id son, api_hash esa 32 belgili matn bo'lishi kerak.",
        "en": "api_id must be a number and api_hash a 32-character string.",
        "ru": "api_id должен быть числом, а api_hash — строкой из 32 символов.",
    },
    "login.phone_invalid": {
        "uz": "Telefon raqami noto'g'ri. Xalqaro formatda kiriting, masalan +998901234567.",
        "en": "The phone number isn't valid. Use the international format, e.g. +998901234567.",
        "ru": "Неверный номер телефона. Укажите его в международном формате, например +998901234567.",
    },
    "login.phone_banned": {
        "uz": "Bu raqam Telegram'da bloklangan.",
        "en": "This number is banned in Telegram.",
        "ru": "Этот номер заблокирован в Telegram.",
    },
    "login.code_sent": {
        "uz": "Kod Telegram'ga (yoki SMS orqali) yuborildi. Uni kiriting.",
        "en": "A code was sent to your Telegram (or by SMS). Enter it.",
        "ru": "Код отправлен в Telegram (или по SMS). Введите его.",
    },
    "login.code_invalid": {
        "uz": "Kod noto'g'ri. Qaytadan kiriting.",
        "en": "The code is wrong. Try again.",
        "ru": "Неверный код. Попробуйте ещё раз.",
    },
    "login.code_expired": {
        "uz": "Kodning muddati tugadi. Qaytadan kod so'rang.",
        "en": "The code expired. Ask for a new one.",
        "ru": "Срок действия кода истёк. Запросите новый.",
    },
    "login.password_needed": {
        "uz": "Akkauntda ikki bosqichli tekshiruv yoqilgan. Bulut parolini kiriting.",
        "en": "Two-step verification is on. Enter your cloud password.",
        "ru": "Включена двухэтапная аутентификация. Введите облачный пароль.",
    },
    "login.password_invalid": {
        "uz": "Parol noto'g'ri.",
        "en": "The password is wrong.",
        "ru": "Неверный пароль.",
    },
    "login.flood": {
        "uz": "Telegram juda ko'p urinish bo'lganini aytmoqda. {seconds} soniyadan keyin qayta urinib ko'ring.",
        "en": "Telegram says there were too many attempts. Try again in {seconds} s.",
        "ru": "Telegram сообщает о слишком большом числе попыток. Повторите через {seconds} с.",
    },
    "login.wrong_state": {
        "uz": "Hozir bu qadam emas. Kirishni qaytadan boshlang.",
        "en": "That isn't the current step. Start signing in again.",
        "ru": "Сейчас не этот шаг. Начните вход заново.",
    },
    "login.qr_scan": {
        "uz": "QR kod avtomatik yangilanadi. Hozir ekrandagi kodni skanerlang.",
        "en": "The QR code refreshes automatically. Scan the code currently on screen.",
        "ru": "QR-код обновляется автоматически. Сканируйте код, который сейчас на экране.",
    },
    "login.qr_expired": {
        "uz": "QR kodning muddati tugadi. Yangisini oling.",
        "en": "The QR code expired. Get a new one.",
        "ru": "Срок действия QR-кода истёк. Получите новый.",
    },
    "login.failed": {
        "uz": "Kirib bo'lmadi: {error}",
        "en": "Couldn't sign in: {error}",
        "ru": "Не удалось войти: {error}",
    },
    "login.ready": {
        "uz": "{name} sifatida kirildi.",
        "en": "Signed in as {name}.",
        "ru": "Вход выполнен: {name}.",
    },
    "login.signed_out": {
        "uz": "Telegram akkauntidan chiqildi.",
        "en": "Signed out of Telegram.",
        "ru": "Выход из Telegram выполнен.",
    },
    "login.session_ended": {
        "uz": "Telegram seansi tugagan. Qaytadan kiring.",
        "en": "The Telegram session ended. Sign in again.",
        "ru": "Сеанс Telegram завершён. Войдите снова.",
    },
    "login.reconnecting": {
        "uz": "Telegram'ga ulanib bo'lmadi ({error}). Saqlangan seans o'chirilmadi; {seconds} soniyadan keyin yana "
        "urinib ko'riladi.",
        "en": "Couldn't reach Telegram ({error}). The saved session is kept; trying again in {seconds} s.",
        "ru": "Не удалось подключиться к Telegram ({error}). Сохранённый сеанс сохранён; новая попытка через "
        "{seconds} с.",
    },
    "login.logout_failed": {
        "uz": "Telegram'dagi seansni yopib bo'lmadi ({error}). Hech narsa o'chirilmadi; keyinroq qayta urinib ko'ring "
        "yoki seansni Telegram › Sozlamalar › Qurilmalar bo'limida yoping.",
        "en": "Couldn't end the session at Telegram ({error}). Nothing was removed; try again later, or end it in "
        "Telegram › Settings › Devices.",
        "ru": "Не удалось завершить сеанс в Telegram ({error}). Ничего не удалено; попробуйте позже или завершите "
        "его в Telegram › Настройки › Устройства.",
    },
    # --- approvals ---
    "confirm.title": {
        "uz": "Telegram › {action} — agent ruxsat so'rayapti",
        "en": "Telegram › {action} — the agent asks to do this",
        "ru": "Telegram › {action} — агент просит разрешения",
    },
    "confirm.you_asked": {
        "uz": "Siz so'ragan narsa: «{said}»",
        "en": "What you asked: “{said}”",
        "ru": "Ваш запрос: «{said}»",
    },
    "confirm.tainted": {
        "uz": "Diqqat: agent bundan oldin boshqalarning xabarlarini o'qigan.",
        "en": "Note: the agent read other people's messages before this.",
        "ru": "Внимание: перед этим агент читал чужие сообщения.",
    },
    "confirm.automated": {
        "uz": "Buni avtomatlashtirish ({source}) boshladi, siz emas.",
        "en": "An automation ({source}) started this, not you.",
        "ru": "Это запустила автоматизация ({source}), а не вы.",
    },
    "confirm.bulk": {
        "uz": "Bir vaqtda {count} ta element.",
        "en": "{count} items at once.",
        "ru": "Сразу {count} элементов.",
    },
    "confirm.resolved": {
        "uz": "Chat: «{title}» ({kind}, id {id})",
        "en": "Chat: “{title}” ({kind}, id {id})",
        "ru": "Чат: «{title}» ({kind}, id {id})",
    },
    "confirm.pc_files": {
        "uz": "Kompyuteringizdan olinadigan fayllar ({count}):",
        "en": "Files taken from your PC ({count}):",
        "ru": "Файлы с вашего компьютера ({count}):",
    },
    "confirm.pc_file": {
        "uz": "Fayl kompyuteringizdan olinadi ({size}).",
        "en": "The file is taken from your PC ({size}).",
        "ru": "Файл берётся с вашего компьютера ({size}).",
    },
    # --- big files sent in the background ---
    "upload.done": {
        "uz": "✅ {name} ({size}) yuborildi: {chat}",
        "en": "✅ Sent {name} ({size}) to {chat}",
        "ru": "✅ {name} ({size}) отправлен: {chat}",
    },
    "upload.failed": {
        "uz": "⚠️ {name} yuborilmadi ({chat}): {error}",
        "en": "⚠️ Couldn't send {name} to {chat}: {error}",
        "ru": "⚠️ Не удалось отправить {name} ({chat}): {error}",
    },
    # --- permissions summary ---
    "perm.enabled": {
        "uz": "Agent uchun Telegram amallari: {state}",
        "en": "Telegram actions for the agent: {state}",
        "ru": "Действия агента в Telegram: {state}",
    },
    "perm.on": {"uz": "yoqilgan", "en": "enabled", "ru": "включены"},
    "perm.off": {"uz": "o'chirilgan", "en": "disabled", "ru": "выключены"},
    "perm.full_on": {
        "uz": "To'liq ruxsat: yoqilgan (so'raganingiz so'ramasdan bajariladi, yuborish ham; o'chirish, tahrirlash, "
        "bloklash, chatdan chiqish, maxfiylik va admin o'zgarishlari va jonli joylashuvni ulashish baribir "
        "so'raladi, hook yoki avtomatlashtirish yozadigan hamma narsa ham)",
        "en": "Full access: on (what you ask for runs without asking, sending included; deleting, editing, blocking, "
        "leaving chats, privacy and admin changes and starting a live location share still ask, and so does "
        "anything a hook or an automation writes)",
        "ru": "Полный доступ: включён (то, что вы просите, выполняется без вопросов, включая отправку; удаление, "
        "редактирование, блокировка, выход из чатов, изменения приватности и прав админов и трансляция "
        "геопозиции всё равно спрашиваются, как и всё, что пишет хук или автоматизация)",
    },
    "perm.full_off": {
        "uz": "To'liq ruxsat: o'chirilgan (quyidagi qoidalar)",
        "en": "Full access: off (rules below)",
        "ru": "Полный доступ: выключен (правила ниже)",
    },
    "perm.blocked": {
        "uz": "Bloklangan chatlar: {chats}",
        "en": "Blocked chats: {chats}",
        "ru": "Заблокированные чаты: {chats}",
    },
    "perm.none": {"uz": "yo'q", "en": "none", "ru": "нет"},
    "perm.protected": {
        "uz": "Doim himoyalangan: maxfiy chatlar, Telegram xizmat xabarlari (777000)",
        "en": "Always protected: secret chats, Telegram service notifications (777000)",
        "ru": "Всегда защищены: секретные чаты, служебные уведомления Telegram (777000)",
    },
    "perm.max": {
        "uz": "Bir o'qishda eng ko'p xabar: {n}",
        "en": "Max messages per read: {n}",
        "ru": "Максимум сообщений за одно чтение: {n}",
    },
    "perm.rule.allow": {"uz": "ruxsat", "en": "allow", "ru": "разрешено"},
    "perm.rule.confirm": {"uz": "so'rash", "en": "ask", "ru": "спрашивать"},
    "perm.rule.deny": {"uz": "hech qachon", "en": "never", "ru": "никогда"},
    "perm.changed": {"uz": "Saqlandi.", "en": "Saved.", "ru": "Сохранено."},
    "perm.loosen_title": {
        "uz": "Agentga Telegram'da ko'proq ruxsat berilsinmi?",
        "en": "Give the agent more in Telegram?",
        "ru": "Дать агенту больше прав в Telegram?",
    },
    "perm.loosen_declined": {
        "uz": "O'zgartirilmadi: tasdiqlanmadi.",
        "en": "Not changed: it wasn't approved.",
        "ru": "Не изменено: не подтверждено.",
    },
    "perm.usage": {
        "uz": "Foydalanish: /permissions [<amal> allow|confirm|deny | full on|off | max <1-100> | enable | disable | "
        "reset], /block <chat>, /unblock <chat>",
        "en": "Usage: /permissions [<action> allow|confirm|deny | full on|off | max <1-100> | enable | disable | "
        "reset], /block <chat>, /unblock <chat>",
        "ru": "Использование: /permissions [<действие> allow|confirm|deny | full on|off | max <1-100> | enable | "
        "disable | reset], /block <чат>, /unblock <чат>",
    },
    # --- fast path replies (TelegramFastPath) ---
    "fp.no_unread": {
        "uz": "O'qilmagan xabarlar yo'q.",
        "en": "No unread messages.",
        "ru": "Нет непрочитанных сообщений.",
    },
    "fp.unread_summary": {
        "uz": "{chats} ta chatda {messages} ta o'qilmagan xabar.",
        "en": "{messages} unread messages in {chats} chats.",
        "ru": "Непрочитанных сообщений: {messages} в {chats} чатах.",
    },
    "fp.no_chats": {"uz": "Chatlar topilmadi.", "en": "No chats found.", "ru": "Чаты не найдены."},
    "fp.recent_chats": {
        "uz": "**So'nggi chatlaringiz**\n\n",
        "en": "**Your recent chats**\n\n",
        "ru": "**Ваши недавние чаты**\n\n",
    },
    "fp.footer": {
        "uz": "\n\n__To'g'ridan-to'g'ri Telegram'dan o'qildi. Qisqacha mazmun, qidiruv yoki javob kerak bo'lsa, "
        "so'rang.__",
        "en": "\n\n__Read straight from Telegram. Ask me to summarize, search or answer them.__",
        "ru": "\n\n__Прочитано напрямую из Telegram. Попросите меня пересказать, найти что-нибудь или ответить.__",
    },
    "fp.declined": {
        "uz": "O'qilmadi: siz rad etdingiz.",
        "en": "Not read: you declined it.",
        "ru": "Не прочитано: вы отклонили запрос.",
    },
    "fp.no_messages": {"uz": "Xabarlar yo'q.", "en": "No messages.", "ru": "Нет сообщений."},
    "fp.last_messages": {
        "uz": "**«{title}» dagi so'nggi {n} ta xabar**",
        "en": "**Last {n} messages in “{title}”**",
        "ru": "**Последние сообщения в «{title}»: {n}**",
    },
    "fp.all_there_is": {"uz": " (boshqa yo'q)", "en": " (that's all there is)", "ru": " (это все сообщения)"},
    "fp.of_asked": {
        "uz": " (so'ralgan {wanted} tadan {shown} tasi; qolganini so'rang)",
        "en": " ({shown} of the {wanted} asked; ask me for the rest)",
        "ru": " ({shown} из запрошенных {wanted}; попросите остальные)",
    },
    "fp.nothing_unread": {"uz": "O'qilmagan narsa yo'q. 🎉", "en": "Nothing unread. 🎉", "ru": "Нет непрочитанных. 🎉"},
    "fp.chat_unread": {
        "uz": "**{title}** · {n} ta o'qilmagan",
        "en": "**{title}** · {n} unread",
        "ru": "**{title}** · непрочитано: {n}",
    },
    "fp.unread_heading": {"uz": "**O'qilmaganlar**\n\n", "en": "**Unread**\n\n", "ru": "**Непрочитанное**\n\n"},
    "fp.you": {"uz": "Siz", "en": "You", "ru": "Вы"},
    "fp.someone": {"uz": "Kimdir", "en": "Someone", "ru": "Кто-то"},
    "fp.chat": {"uz": "Chat", "en": "Chat", "ru": "Чат"},
    "fp.media": {"uz": "[media]", "en": "[media]", "ru": "[медиа]"},
    "fp.empty": {"uz": "[bo'sh]", "en": "[empty]", "ru": "[пусто]"},
    "fp.results": {
        "uz": "**«{query}» bo'yicha {n} ta natija{scope}**",
        "en": "**{n} results for “{query}”{scope}**",
        "ru": "**Результаты по «{query}»{scope}: {n}**",
    },
    "fp.in_chat": {"uz": " («{chat}» da)", "en": " in “{chat}”", "ru": " в «{chat}»"},
    "fp.no_unread_in": {
        "uz": "«{title}» da o'qilmagan xabar yo'q.",
        "en": "No unread messages in “{title}”.",
        "ru": "В «{title}» нет непрочитанных сообщений.",
    },
    "fp.unread_in": {
        "uz": "**«{title}»: {n} ta o'qilmagan**",
        "en": "**“{title}”: {n} unread**",
        "ru": "**«{title}»: непрочитано {n}**",
    },
}


def tr(key: str, lang: str | None = None, **args: Any) -> str:
    entry = STRINGS.get(key)
    if entry is None:
        return key
    text = entry.get(lang or "uz") or entry.get("uz") or entry.get("en") or key
    try:
        return text.format(**args) if args else text
    except (KeyError, IndexError):
        return text


def ui_lang(harness: Any) -> str:
    try:
        lang = harness.config.language
    except Exception:
        lang = ""
    return resolve_language(lang)
