# Privacy policy

Dictator for Windows runs on your PC. It has no account with its developers, no telemetry and no analytics: the
developers receive nothing from it.

## What stays on your PC

Settings, chats, memory, logs and downloaded models live in `%LOCALAPPDATA%\DictatorLocal` (or the folder you chose in
Setup). API keys, the ChatGPT and Telegram sign-ins and other secrets are encrypted there with Windows DPAPI, so only
your Windows account can read them. Uninstalling asks whether to delete this folder.

Unsent desktop drafts and their attached files are saved in the local profile so they can be restored after a restart. The desktop composer clears the saved draft when you send it, remove its contents, or delete the chat.

## What leaves your PC, and only when you set it up

Dictator sends data only to the services you configure or turn on in it, and only what those services need to work:

| What you use | Where the data goes | What is sent |
|---|---|---|
| An AI model | the provider you choose: [OpenAI / ChatGPT](https://openai.com/policies/privacy-policy/), [Anthropic](https://www.anthropic.com/legal/privacy), [OpenRouter](https://openrouter.ai/privacy), [xAI](https://x.ai/legal/privacy-policy), [Ollama Cloud](https://ollama.com/privacy), or a local server (Ollama, LM Studio) that stays on your PC | your messages, the agent's context and tool results |
| Telegram (account or bot) | [Telegram](https://telegram.org/privacy) | the actions you allow the agent to take |
| Web search and pages | the search engine or site requested ([DuckDuckGo](https://duckduckgo.com/privacy), [Bing](https://privacy.microsoft.com/privacystatement)) | the search query or page address |
| Gmail and other connected tools | the service you connect ([Google](https://policies.google.com/privacy), and others you add) | what the tool call needs |
| Voice dictation | nowhere: speech is recognised on your PC (Whisper) | nothing |

You can see what the agent did in Dictator's Activity log, and stop or change any of these in Settings.

When Deep Memory is enabled, the memory database and graph are stored on your PC. If you use a cloud model, Hindsight can send excerpts from eligible agent conversations to the configured provider to extract facts.

## Automatic connections

- **Updates.** Every few hours Dictator asks [GitHub](https://docs.github.com/site-policy/privacy-policies/github-general-privacy-statement)
  (`api.github.com`) for the newest release of this project, sending only its own version in the request. GitHub
  sees your IP address, as with any web request. When you choose to update, the installer is downloaded from GitHub.
  Turn the checks off in Settings → About → Updates.
- **Installation.** Setup downloads its components from their official sources: uv and Python (GitHub), the Python
  libraries ([PyPI](https://policies.python.org/pypi.org/Privacy-Notice/)), the Visual C++ runtime
  ([Microsoft](https://privacy.microsoft.com/privacystatement)), the Hermes agent (GitHub), the speech model
  ([Hugging Face](https://huggingface.co/privacy)) and, if you choose them, Ollama and Docker Desktop.

## Claude Code

The Model page can show Claude Code's models, limits and token use. It reads only Claude Code's files on your PC
(never its sign-in), and sends nothing anywhere.

## Contact

Questions: [GitHub issues](https://github.com/sarvarbekabdupattoyev/dictator-win/issues).
