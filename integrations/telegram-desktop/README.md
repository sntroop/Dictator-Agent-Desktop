# Telegram Desktop integration for Windows

Open **Dictator** from Telegram’s main menu to chat with the assistant beside your Telegram conversations. Expand it to use the full Dictator workspace. Both views share the conversation, draft and attachments.

## Build the matching client

Start in the root of the Dictator Agent Desktop checkout in PowerShell. The patch contains the native integration for [Telegram Desktop 7.5.2](https://github.com/telegramdesktop/tdesktop/commit/1044202c31df95c49a2773fddca6ddb8797b0048).

```powershell
$patch = (Resolve-Path integrations/telegram-desktop/dictator-windows.patch).Path
git clone --branch v7.5.2 --depth 1 https://github.com/telegramdesktop/tdesktop.git telegram-desktop
cd telegram-desktop
git rev-parse HEAD
git apply --check $patch
git apply --index $patch
git submodule update --init --recursive
```

The expected base commit is `1044202c31df95c49a2773fddca6ddb8797b0048`. After applying the patch, `git write-tree` should print `828f18a18aacb11616c5a7e7f4c81ca2967481bd`.

Continue with `docs/dictator-windows.md` in the patched checkout for the Windows build, separate Telegram profile and desktop shortcut. Install and start the Dictator backend using the [desktop quick start](../../README.md#quick-start).

## December 11 update

Opening Telegram’s account menu shows a still frame of the assistant under the dimmed overlay. Closing the menu restores the interactive chat. The compact view skips periodic refreshes of the hidden navigation lists, and Telegram checks the local backend connection off its UI thread. Fast scrolling can still stutter in the Windows debug build.
