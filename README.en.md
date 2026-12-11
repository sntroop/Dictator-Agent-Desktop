# Dictator Agent Desktop

A Windows desktop assistant for project conversations, local voice dictation, and monitoring your own Telegram accounts. [Русский](README.ru.md)

![Project chat in the Windows application](docs/screenshots/workspace.png)

## Start from source

Install Git and [uv](https://docs.astral.sh/uv/getting-started/installation/), then run these commands in PowerShell.

```powershell
git clone https://github.com/sntroop/Dictator-Agent-Desktop.git
cd Dictator-Agent-Desktop
uv sync --locked --extra all --python 3.12
& ".\Dictator Local.cmd"
```

Choose a model provider in Settings and start the agent on the Home page. To connect your Telegram accounts, enter your application credentials once and scan a separate QR code for each account. Use Telegram permissions to control reads, writes, and approvals. The local profile is stored under `%LOCALAPPDATA%\DictatorLocal`.

## Inside the app

- **Projects** group chats and make earlier conversations available as context in a new chat.
- **Monitor panels** show scheduled checks and events next to a conversation. The agent can design an HTML dashboard for the observations.
- **Activity details** show which tools were called and what happened. Expand a step to inspect its output.
- **Voice and attachments** let you dictate into a draft with a local Whisper engine, review the text, or attach an image or document.

[Monitor screenshot](docs/screenshots/monitor.png) · [Permission settings](docs/screenshots/permissions.png) · [Data handling](PRIVACY.md)

An independent fork of [Dictator for Windows](https://github.com/sarvarbekabdupattoyev/dictator-win), built with Python, PySide6, Telethon and [Hermes Agent](https://github.com/NousResearch/hermes-agent). The upstream Telegram assistant for macOS is available from [TelegramMessenger/Dictator](https://github.com/TelegramMessenger/Dictator). [Apache 2.0 license](LICENSE)
