<p align="center"><img src="docs/media/header.svg" width="100%" alt="Dictator Agent Desktop для Windows"></p>
<p align="center">
  <a href="#запуск-на-windows"><img src="docs/media/windows.svg" alt="Windows"></a>
  <a href="pyproject.toml"><img src="docs/media/python.svg" alt="Python 3.12"></a>
  <a href="#запуск-на-windows"><img src="docs/media/telegram.svg" alt="Telegram"></a>
  <a href="LICENSE"><img src="docs/media/license.svg" alt="Apache 2.0"></a>
</p>
<p align="center"><a href="#запуск-на-windows"><strong>Запуск на Windows</strong></a> &nbsp;·&nbsp; <a href="#как-выглядит-приложение">Галерея</a> &nbsp;·&nbsp; <a href="PRIVACY.md">Обработка данных</a> &nbsp;·&nbsp; <a href="README.md">English</a></p>

Соберите переписки в проект, надиктуйте черновик или поручите ассистенту следить за Telegram-чатом. Пока он работает, можно развернуть журнал действий и посмотреть результаты наблюдения рядом с перепиской.

![Чат Dictator с историей проекта, агентами и голосовым вводом](docs/screenshots/workspace.png)

## Что можно делать

| Задача | Как это устроено |
| --- | --- |
| Продолжать работу в новом чате | Объединяйте разговоры в проекты. Ассистент может получить контекст соседних бесед, а переключатель рядом с полем ввода позволяет выбрать модель и доступный для неё уровень усилия. |
| Подключить несколько аккаунтов Telegram | Сохраните ключ приложения один раз. Для каждого своего аккаунта отсканируйте отдельный QR-код и подтвердите вход в Telegram. Разрешения определяют, какие действия агент может выполнять. |
| Следить за чатами и ботами | В правой панели видны состояние наблюдения, время проверки и журнал событий. Попросите агента оформить витрину, если хотите видеть результаты в виде собственной HTML-панели. |
| Понимать, чем занят агент | Разверните «Ход работы» под сообщением, чтобы увидеть вызванные инструменты, результат и доступные подробности ошибки. |
| Диктовать и прикреплять файлы | Микрофон в пустом поле ввода превращает речь в редактируемый черновик. Для локальной диктовки нужен установленный движок Whisper. Изображения в переписке открываются из превью. |

## Как выглядит приложение

<table><tr><td width="50%"><a href="docs/screenshots/monitor.png"><img src="docs/screenshots/monitor.png" alt="Журнал наблюдений рядом с чатом"></a></td><td width="50%"><a href="docs/screenshots/permissions.png"><img src="docs/screenshots/permissions.png" alt="Настройки разрешений Telegram в светлой теме"></a></td></tr><tr><td><b>Наблюдения.</b> Чат остаётся открыт рядом со списком проверок.</td><td><b>Разрешения.</b> Действия сгруппированы, для каждого можно выбрать правило.</td></tr></table>

<details>
<summary><strong>Посмотреть, как открывается панель наблюдений</strong></summary>

![Панель выдвигается справа, а переписка подстраивается по ширине](docs/screenshots/monitor-motion.webp)

</details>

<details>
<summary><strong>Посмотреть историю действий агента</strong></summary>

[![Развёрнутый вызов инструмента и результат в окне чата](docs/screenshots/activity.png)](docs/screenshots/activity.png)

</details>

Снимки и запись сделаны в Windows-приложении на демонстрационном профиле. Нажмите на изображение, чтобы открыть его в полном размере.

## Запуск на Windows

Понадобятся Git и [uv](https://docs.astral.sh/uv/getting-started/installation/). В PowerShell выполните следующие команды.

```powershell
git clone https://github.com/sntroop/Dictator-Agent-Desktop.git
cd Dictator-Agent-Desktop
uv sync --locked --extra all --python 3.12
& ".\Dictator Local.cmd"
```

1. В настройках модели выберите провайдера и подключите модель. На главной странице запустите агент и дождитесь готовности.
2. Для работы с личными чатами откройте **Telegram → Аккаунт**. Введите свой `api_id` и `api_hash`, полученные на [my.telegram.org](https://my.telegram.org/), и выберите вход по QR. Подтверждение выполняется на телефоне.
3. В разделе **Разрешения** выберите доступные действия и закройте нужные чаты для агента. Для работы только с файлами и проектами подключение Telegram можно пропустить.

Профиль этой сборки хранится в `%LOCALAPPDATA%\DictatorLocal`. При использовании облачной модели данные, необходимые для ответа, передаются выбранному провайдеру. Обновления из этой ветки устанавливаются через `git pull --ff-only` и повторный `uv sync --locked --extra all --python 3.12`. [Обработка данных](PRIVACY.md)

## Для разработки

[![Проверка сборки Windows](https://github.com/sntroop/Dictator-Agent-Desktop/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/sntroop/Dictator-Agent-Desktop/actions/workflows/ci.yml)

```powershell
uv sync --locked --extra all --extra dev --python 3.12
uv run --frozen ruff check src tests scripts
uv run --frozen pytest -q
```

Приложение написано на Python и PySide6, личные аккаунты Telegram подключаются через Telethon. Интерфейс находится в [src/dictator/app](src/dictator/app), интеграция с Telegram — в [src/dictator/telegram](src/dictator/telegram), наблюдения и расписания — в [src/dictator/automation](src/dictator/automation).

## Происхождение

Независимый форк [Dictator for Windows 0.6.1](https://github.com/sarvarbekabdupattoyev/dictator-win/tree/v0.6.1). Оригинальный ассистент Telegram для macOS разрабатывается в [TelegramMessenger/Dictator](https://github.com/TelegramMessenger/Dictator) и [telegram-macos](https://github.com/TelegramMessenger/telegram-macos). Для запуска заданий используется [Hermes Agent](https://github.com/NousResearch/hermes-agent). Лицензия Windows-проекта — [Apache 2.0](LICENSE).
