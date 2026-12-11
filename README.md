<p align="center">
  <img src="docs/media/header.svg" alt="Dictator Agent Desktop — project chats, live Telegram monitors and local voice input for Windows" width="100%">
</p>
<p align="center">
  <a href="#quick-start"><img src="docs/media/windows.svg" alt="Windows"></a>
  <a href="pyproject.toml"><img src="docs/media/python.svg" alt="Python 3.12"></a>
  <a href="#connect-telegram"><img src="docs/media/telegram.svg" alt="Telegram"></a>
  <a href="LICENSE"><img src="docs/media/license.svg" alt="Apache 2.0"></a>
</p>
<p align="center"><a href="#quick-start"><strong>Quick start</strong></a> &nbsp;·&nbsp; <a href="#gallery">Gallery</a> &nbsp;·&nbsp; <a href="PRIVACY.md">Privacy</a> &nbsp;·&nbsp; <a href="https://github.com/sntroop/Dictator-Agent-Desktop/issues">Issues</a> &nbsp;·&nbsp; <a href="README.ru.md">Русский</a></p>

Give each project its own conversations, dictate a draft and ask the assistant to watch a Telegram chat. While it works, you can open the tool trace or slide the monitor panel into view.

[![The Windows workspace with a project conversation and voice-enabled composer](docs/screenshots/workspace.png)](docs/screenshots/workspace.png)

## Inside the desktop app

| | |
| --- | --- |
| **Project memory** | Start a new chat in a project and pick up details from its earlier conversations. Keep a separate agent for a role such as editing or research. |
| **Telegram accounts** | Save one application key and scan a QR code for each account. Set per-action rules and exclude specific chats. |
| **Live monitors** | Follow a chat or a bot on a schedule. The side panel shows checks and results. Ask the agent to turn those observations into an HTML dashboard. |
| **Voice and files** | Dictate into an editable draft with local Whisper. Preview photos, attach documents and choose a model and its supported reasoning effort beside the composer. |
| **Execution history** | Expand an assistant turn to see tool calls, returned output, durations and errors when available. |

## Gallery

<table>
  <tr>
    <td width="50%"><a href="docs/screenshots/monitor.png"><img src="docs/screenshots/monitor.png" alt="Observations beside the current chat"></a><br><strong>Monitor drawer</strong><br>Keep a conversation open while checking the watch schedule.</td>
    <td width="50%"><a href="docs/screenshots/activity.png"><img src="docs/screenshots/activity.png" alt="An expanded tool call and its output"></a><br><strong>Tool activity</strong><br>Open a step to inspect the tool and its result.</td>
  </tr>
</table>

<details>
<summary><strong>Watch the monitor drawer open and close</strong></summary>

![The monitor drawer slides in as the conversation adjusts to the available space](docs/screenshots/monitor-motion.webp)

</details>

<details>
<summary><strong>See Telegram permissions in the light theme</strong></summary>

[![Telegram permission groups in the Windows light theme](docs/screenshots/permissions.png)](docs/screenshots/permissions.png)

</details>

The four screenshots and the animation were captured from the running Windows app with an English demo profile. Select an image to open it at full size.

## Inside Telegram Desktop

On Windows, open **Dictator** in the Telegram menu to keep the assistant beside your chats. Expand it for projects and settings, then collapse it to return to Telegram with the same draft and attachments.

[Build the integrated Telegram client for Windows](integrations/telegram-desktop/README.md)

## Quick start

Install [Git for Windows](https://git-scm.com/downloads/win) and [uv](https://docs.astral.sh/uv/getting-started/installation/). Then open PowerShell.

```powershell
git clone https://github.com/sntroop/Dictator-Agent-Desktop.git
cd Dictator-Agent-Desktop
uv sync --locked --extra all --python 3.12
& ".\Dictator Local.cmd"
```

Open **Settings → Model**, choose a provider, then start the agent from **Home**. For voice input, install a Whisper model under **Dictation**. To update a source installation, run `git pull --ff-only` and repeat the `uv sync` command.

### Connect Telegram

1. Open **Telegram → Account** and enter the application ID and hash you obtained from [my.telegram.org](https://my.telegram.org/).
2. Select QR sign-in and scan the code with the Telegram account you want to connect. Repeat for each additional account.
3. Review **Telegram → Permissions** before starting a watch. You can set rules for individual actions and block chats entirely.

The local profile lives in `%LOCALAPPDATA%\DictatorLocal`. When you choose a cloud model, the provider receives the context it needs to answer. [Read the data policy](PRIVACY.md).

## Development

[![Windows CI](https://github.com/sntroop/Dictator-Agent-Desktop/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/sntroop/Dictator-Agent-Desktop/actions/workflows/ci.yml)

```powershell
uv sync --locked --extra all --extra dev --python 3.12
uv run --frozen ruff check src tests scripts
uv run --frozen pytest -q
```

[Desktop UI](src/dictator/app) · [Telegram integration](src/dictator/telegram) · [Automation and monitors](src/dictator/automation)

## Credits

An independent fork of [Dictator for Windows 0.6.1](https://github.com/sarvarbekabdupattoyev/dictator-win/tree/v0.6.1), built on [Hermes Agent](https://github.com/NousResearch/hermes-agent). Telegram's original macOS assistant is developed in [Dictator](https://github.com/TelegramMessenger/Dictator) and [Telegram for macOS](https://github.com/TelegramMessenger/telegram-macos). [Apache 2.0 license](LICENSE).
