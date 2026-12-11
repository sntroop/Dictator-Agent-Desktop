"""Dictation UI strings: Uzbek (default), English, Russian.

`set_language()` is called by the service from the app config (`language`: "" = system, uz, en, ru).
Unknown keys fall back to English, then to the key itself.
"""
from __future__ import annotations

import locale as _locale

LANGUAGES = ("uz", "en", "ru")
_current = "uz"

STRINGS: dict[str, dict[str, str]] = {
    # HUD / notices
    "hud.listening": {"uz": "Tinglayapman…", "en": "Listening…", "ru": "Слушаю…"},
    "hud.transcribing": {"uz": "Matnga aylantirilmoqda…", "en": "Transcribing…", "ru": "Распознаю…"},
    "hud.failed": {"uz": "Diktovka ishlamadi", "en": "Dictation failed", "ru": "Диктовка не удалась"},
    "hud.pasted": {"uz": "Qo‘yildi", "en": "Pasted", "ru": "Вставлено"},
    "paste.copied": {"uz": "Nusxalandi — Ctrl+V bosing", "en": "Copied — press Ctrl+V",
                     "ru": "Скопировано — нажмите Ctrl+V"},
    "paste.secureField": {"uz": "Parol maydoni — qo‘yilmadi", "en": "Password field — not pasted",
                          "ru": "Поле пароля — не вставлено"},
    "paste.keyboardMoved": {"uz": "Boshqa ilova klaviaturani oldi — nusxalandi, Ctrl+V bosing",
                            "en": "Another app took the keyboard — copied, press Ctrl+V",
                            "ru": "Другое приложение перехватило клавиатуру — скопировано, нажмите Ctrl+V"},
    "paste.keyboardMovedTo": {"uz": "{app} klaviaturani oldi — nusxalandi, Ctrl+V bosing",
                              "en": "{app} took the keyboard — copied, press Ctrl+V",
                              "ru": "{app} перехватило клавиатуру — скопировано, нажмите Ctrl+V"},
    "paste.elevated": {"uz": "Administrator oynasi faol — nusxalandi, Ctrl+V bosing",
                       "en": "An administrator window is focused — copied, press Ctrl+V",
                       "ru": "Активно окно администратора — скопировано, нажмите Ctrl+V"},
    "paste.remoteDesktop": {"uz": "Masofaviy ish stoli bufer almashinmaydi — nusxalandi",
                            "en": "The remote desktop doesn't share this PC's clipboard — copied",
                            "ru": "Удалённый рабочий стол не разделяет буфер обмена — скопировано"},
    "paste.focusChanged": {"uz": "Fokus boshqa joyga o‘tdi — nusxalandi, Ctrl+V bosing",
                           "en": "The focus moved — copied, press Ctrl+V",
                           "ru": "Фокус переместился — скопировано, нажмите Ctrl+V"},
    "paste.focusUnknown": {"uz": "Faol ilova javob bermadi — nusxalandi, Ctrl+V bosing",
                           "en": "The focused app didn't answer — copied, press Ctrl+V",
                           "ru": "Активное приложение не ответило — скопировано, нажмите Ctrl+V"},
    "paste.failed": {"uz": "Matnni qo‘yib bo‘lmadi", "en": "Couldn't paste the text", "ru": "Не удалось вставить текст"},
    "paste.clipboardBusy": {"uz": "Bufer band — matn qo‘yilmadi", "en": "The clipboard is busy — not pasted",
                            "ru": "Буфер обмена занят — не вставлено"},
    # status lines (tray / settings)
    "status.ready": {"uz": "Diktovka: gapirish uchun {binding} ni {verb}", "en": "Dictation: {verb} {binding} to talk",
                     "ru": "Диктовка: {verb} {binding}, чтобы говорить"},
    "verb.hold": {"uz": "bosib turing", "en": "hold", "ru": "удерживайте"},
    "verb.tap": {"uz": "bosing", "en": "tap", "ru": "нажмите"},
    "verb.doubleTap": {"uz": "ikki marta bosing", "en": "double-tap", "ru": "дважды нажмите"},
    "status.listening": {"uz": "Diktovka: tinglayapman", "en": "Dictation: listening", "ru": "Диктовка: слушаю"},
    "status.off": {"uz": "Diktovka: o‘chiq", "en": "Dictation: off", "ru": "Диктовка: выключена"},
    "status.needsMicrophone": {"uz": "Diktovka: mikrofonga ruxsat kerak", "en": "Dictation: needs Microphone access",
                               "ru": "Диктовка: нужен доступ к микрофону"},
    "status.needsEngine": {"uz": "Diktovka: nutq modeli kerak", "en": "Dictation: needs a speech engine",
                           "ru": "Диктовка: нужен движок распознавания"},
    "status.hookFailed": {"uz": "Diktovka: tugmalar birikmasi ishga tushmadi", "en": "Dictation: the shortcut didn't start",
                          "ru": "Диктовка: сочетание клавиш не запустилось"},
    "status.elevated": {"uz": "Diktovka: administrator oynasi tugmalarni to‘sib turibdi",
                        "en": "Dictation: an administrator window is blocking the shortcut",
                        "ru": "Диктовка: окно администратора блокирует сочетание клавиш"},
    "status.loadingModel": {"uz": "Diktovka: nutq modeli yuklanmoqda…", "en": "Dictation: loading the speech model…",
                            "ru": "Диктовка: загружается модель речи…"},
    # modes
    "mode.holdOrDoubleTap": {"uz": "Gapirish uchun bosib turing yoki qo‘l bo‘sh gapirish uchun ikki marta bosing",
                             "en": "Hold to talk, or double-tap to talk hands-free",
                             "ru": "Удерживайте, чтобы говорить, или нажмите дважды для режима без рук"},
    "mode.hold": {"uz": "Gapirish uchun bosib turing, qo‘yib yuborsangiz matn qo‘yiladi",
                  "en": "Hold to talk, let go to paste", "ru": "Удерживайте, чтобы говорить, отпустите — вставка"},
    "mode.tap": {"uz": "Qo‘l bo‘sh gapirish uchun bosing, qo‘yish uchun yana bosing",
                 "en": "Tap to talk hands-free, tap again to paste",
                 "ru": "Нажмите, чтобы говорить без рук, нажмите снова — вставка"},
    "mode.doubleTap": {"uz": "Qo‘l bo‘sh gapirish uchun ikki marta bosing, qo‘yish uchun yana bosing",
                       "en": "Double-tap to talk hands-free, tap again to paste",
                       "ru": "Нажмите дважды, чтобы говорить без рук, нажмите снова — вставка"},
    "mode.needsKey": {"uz": "Tugmali birikma kerak, masalan {example}", "en": "Needs a shortcut with a key, like {example}",
                      "ru": "Нужно сочетание с клавишей, например {example}"},
    # shortcut recorder / validation
    "shortcut.unsupported": {"uz": "Bu tugma qo‘llab-quvvatlanmaydi", "en": "Unsupported key",
                             "ru": "Клавиша не поддерживается"},
    "shortcut.addModifier": {"uz": "Ctrl, Alt, Shift yoki Win qo‘shing", "en": "Add a modifier",
                             "ru": "Добавьте модификатор"},
    "shortcut.addKey": {"uz": "Tugma qo‘shing", "en": "Add a key", "ru": "Добавьте клавишу"},
    "shortcut.inUse": {"uz": "Allaqachon band", "en": "Already in use", "ru": "Уже используется"},
    "shortcut.windowsUses": {"uz": "Windows bu birikmadan foydalanadi", "en": "Windows uses this shortcut",
                             "ru": "Windows использует это сочетание"},
    "shortcut.altGr": {"uz": "Ko‘p tartiblarda o‘ng Alt — bu AltGr", "en": "Right Alt is AltGr on many layouts",
                       "ru": "Правый Alt на многих раскладках — это AltGr"},
    # errors
    "error.noSpeech": {"uz": "Dictator hech qanday so‘z eshitmadi.", "en": "Dictator didn't hear any words.",
                       "ru": "Dictator не услышал ни слова."},
    "error.timeout": {"uz": "Matnga aylantirish juda uzoq davom etdi.", "en": "Transcribing took too long.",
                      "ru": "Распознавание заняло слишком много времени."},
    "error.whisperUnavailable": {"uz": "Nutq modeli (Whisper) mavjud emas.", "en": "The Whisper speech model isn't available.",
                                 "ru": "Модель речи Whisper недоступна."},
    "error.externalUnavailable": {"uz": "Zaxira nutq xizmati yo‘q.", "en": "No backup speech service is available.",
                                  "ru": "Резервный сервис распознавания недоступен."},
    "error.tinyNotInstalled": {"uz": "Diktovka sozlamalarida TinyASR modelini yuklang.",
                               "en": "Download TinyASR in dictation settings.", "ru": "Скачайте TinyASR в настройках диктовки."},
    "error.noEngine": {"uz": "Bu kompyuter tilingizni matnga aylantira olmaydi.",
                       "en": "This PC can't transcribe your language.",
                       "ru": "Этот компьютер не может распознать ваш язык."},
    "error.modelLoading": {"uz": "Nutq modeli hali yuklanmoqda.", "en": "The speech model is still loading.",
                           "ru": "Модель речи ещё загружается."},
    "error.microphoneStopped": {"uz": "Mikrofon to‘xtadi.", "en": "The microphone stopped.", "ru": "Микрофон остановился."},
    "error.microphoneUnavailable": {"uz": "Mikrofon mavjud emas.", "en": "The microphone isn't available.",
                                    "ru": "Микрофон недоступен."},
    "error.microphoneFailed": {"uz": "Mikrofon ishlamay qoldi. Ulanganini tekshirib, qayta urinib ko‘ring.",
                               "en": "The microphone stopped working. Check that it's connected, then try again.",
                               "ru": "Микрофон перестал работать. Проверьте подключение и попробуйте снова."},
    "error.tooLong": {"uz": "Diktovka juda uzun.", "en": "The dictation is too long.", "ru": "Диктовка слишком длинная."},
    # onboarding
    "onboarding.micDenied": {"uz": "Windows ish stoli ilovalariga mikrofonni bermayapti. Sozlamalar › Maxfiylik › Mikrofon bo‘limida ruxsat bering.",
                             "en": "Windows isn't letting desktop apps use the microphone. Allow it in Settings › Privacy & security › Microphone.",
                             "ru": "Windows не даёт классическим приложениям доступ к микрофону. Разрешите его в Параметры › Конфиденциальность › Микрофон."},
    "onboarding.micSilent": {"uz": "Mikrofon faqat sukunat beryapti. Maxfiylik sozlamalari yoki mikrofon ovozini tekshiring.",
                             "en": "The microphone delivers only silence. Check the privacy settings or the microphone level.",
                             "ru": "Микрофон передаёт только тишину. Проверьте настройки конфиденциальности или уровень микрофона."},
    "onboarding.micOk": {"uz": "Mikrofon ishlayapti.", "en": "The microphone works.", "ru": "Микрофон работает."},
    "onboarding.noMic": {"uz": "Mikrofon topilmadi.", "en": "No microphone was found.", "ru": "Микрофон не найден."},
    "tryit.discarded": {"uz": "Gapirayotganda tugmani biroz uzoqroq bosib turing.",
                        "en": "Hold the shortcut a little longer while you speak.",
                        "ru": "Удерживайте сочетание чуть дольше, пока говорите."},
    "tryit.silent": {"uz": "Dictator hech qanday so‘z eshitmadi. Biroz balandroq qayta urinib ko‘ring.",
                     "en": "Dictator didn't hear any words. Try again a little louder.",
                     "ru": "Dictator не услышал слов. Попробуйте ещё раз чуть громче."},
    "tryit.failed": {"uz": "Bu ishlamadi. Qayta urinib ko‘ring.", "en": "That didn't work. Try again.",
                     "ru": "Не получилось. Попробуйте ещё раз."},
    "tryit.success": {"uz": "U kursor turgan joyga, istalgan ilovada yozadi.",
                      "en": "It types wherever your cursor is, in any app.",
                      "ru": "Текст появляется там, где курсор, в любом приложении."},
    "demo.title": {"uz": "Dictator diktovka", "en": "Dictator dictation", "ru": "Диктовка Dictator"},
}


def system_language() -> str:
    try:
        import ctypes
        lang_id = ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF   # type: ignore[attr-defined]
        return {0x43: "uz", 0x19: "ru", 0x09: "en"}.get(lang_id, "uz")
    except (AttributeError, OSError):
        code = (_locale.getlocale()[0] or "").lower()
        for lang in LANGUAGES:
            if code.startswith(lang):
                return lang
        return "uz"


def set_language(language: str | None) -> str:
    global _current
    _current = language if language in LANGUAGES else system_language() if not language else "uz"
    return _current


def current() -> str:
    return _current


def tr(key: str, language: str | None = None, **kwargs: object) -> str:
    entry = STRINGS.get(key)
    if entry is None:
        return key
    text = entry.get(language or _current) or entry.get("en") or key
    return text.format(**kwargs) if kwargs else text
