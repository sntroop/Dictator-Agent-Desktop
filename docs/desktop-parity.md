# Dictator Desktop feature parity

This inventory follows the 81 user-facing items in the original comparison. It describes the Windows working tree. “Desktop” means there is a route in Dictator for Windows. “Partial” means a specific original behavior is still missing. “Platform” identifies a Telegram-client or Apple integration with a different Windows boundary. “Open” means the feature still needs implementation.

| Original feature | Windows status | Where to find it or what remains |
| --- | --- | --- |
| Assistant in Telegram's chat list | Platform | Dictator has its own conversation browser. The official Telegram client needs a client-side change. |
| Temporary chat | Desktop | Open a temporary chat from the chat menu. Leaving discards its local conversation. |
| Rename a conversation | Desktop | Use the conversation menu. |
| Show selected assistant chat in an account's dialogue list | Desktop | Choose the account in the chat profile. The entry appears in Dictator's account dialogue browser. |
| Clear recents | Desktop | The Recents menu can clear saved conversations after confirmation. |
| Conversation profile and suggested specialists | Desktop | The chat profile ranks existing specialists using the title, recent user messages, agent names and instructions. Select a match to assign it. |
| Assistant for a particular Telegram peer | Desktop | Open Telegram settings, select an account and dialogue, then open its assistant. |
| Recover an interrupted request | Desktop | Review the stored outgoing item before sending again. |
| Persistent composer drafts and attachments | Desktop | The local composer restores text and attachments. |
| Edit an unsent message | Desktop | Open the outgoing queue in the conversation. |
| Reply quoting selected text | Desktop | Select the passage in a message and use its context menu. |
| Forward an object to the assistant | Desktop | In the Telegram dialogue browser, choose a message and move its text and media into the assistant draft. |
| Remove a project | Desktop | Use the project's sidebar menu. |
| New chat with project context | Desktop | Create a conversation from the project's sidebar menu. |
| Create an agent group | Desktop | Choose participants and a lead in the Groups section. |
| Create a participant while creating a group | Desktop | Use New agent inside the group editor. |
| Edit group name, members and discussion mode | Desktop | Open the group's profile. |
| Edit an agent's instructions | Desktop | Open the agent editor in the sidebar. |
| Inspect impact before removing an agent | Desktop | The removal dialog lists related groups and routines. |
| Inspect an agent's routines | Desktop | Use the agent's sidebar menu. |
| Animated agent profile sticker | Partial | Load an animated GIF or WebP, or a static PNG. Telegram's sticker-set picker and TGS format remain open. |
| Per-agent Telegram permission level and folders | Desktop | The agent's Telegram access sheet can restrict operations to a specific account and folder. |
| Approvals in conversation context | Desktop | A request with a resolved peer or known originating conversation can open that conversation from the approval card. |
| Personal prompt shortcut library | Desktop | Open prompt shortcuts from the chat menu. |
| Pin shortcuts above the composer | Desktop | Pin a shortcut and use the visibility control in the chat. |
| Prompt for shortcut variables | Desktop | Use double braces around a field name in the shortcut text. |
| Suggest a shortcut and choose scope | Desktop | Repeated requests in the current conversation appear in the shortcut library. Review the suggestion and choose chat-only or global scope when saving. |
| Always-on-top assistant | Desktop | Toggle the floating chat from the conversation menu. |
| Dock the assistant to a window | Desktop | Drag the handle onto another Windows application to attach the floating chat. |
| Hover before attaching to a target | Desktop | Holding the handle over a window arms it before release. |
| Resize the floating chat | Desktop | Drag a floating window edge. |
| Animated duck companion | Partial | The dictation indicator can show a reactive duck. The full floating companion and its contextual tips remain open. |
| Telegram call note taker | Partial | Explicit recording of the microphone and default Windows playback device. Per-call audio isolation remains open. |
| Live transcript with speakers and language | Partial | Choose the language and read timestamped microphone and playback segments. Individual remote participants are not identified. |
| Resume transcription after interruption | Desktop | Reopen Call notes to process queued audio chunks with local Whisper. |
| Speko call provider | Desktop | Choose Speko or Bland in voice call settings. Status, transcript and hang-up use the provider that placed the call. |
| Interactive plan in a message | Desktop | Ask for a native plan card and tick its steps. |
| Live loop status card | Desktop | Start a loop and use its message card to see progress or stop it. |
| Retry and clear completed tasks | Desktop | Use the task list controls. |
| Completion sound | Desktop | The chat menu includes an optional completion sound. |
| Redesign any screen by prompting | Partial | The monitoring panel and dashboard accept custom designs. Arbitrary Dictator screens and full Loom support remain open. |
| Inspect screen source and shared components | Partial | View dashboard source and reusable card definitions. There is no general component inspector for every screen. |
| Restore and revise a screen design | Partial | Dashboard surfaces and card definitions keep revisions. Other screens lack the same editor. |
| Test and render an add-on using mock data | Partial | Native card designs have validation and a working preview. Original Loom add-on fixture tests remain open. |
| Custom composer, message and context-menu buttons | Partial | Pinned prompts, card buttons and user-defined message context actions are available. Include `{{message}}` to prefill a draft with selected text. General executable Loom extensions remain open. |
| Games and interactive work inside messages | Partial | Play N-in-a-row, keep scores, fill checklists and polls, or post a numeric form. Arbitrary Loom games remain open. |
| Install an add-on with permissions and rollback | Partial | Reusable forms support approved installation and revision rollback. The original action-capable add-on runtime remains open. |
| Edit a local copy of an extension | Partial | Import and export native card definitions, edit the source and preview. Third-party Loom packages use a different format. |
| Generate and edit an image | Desktop | The configured compatible image service returns image bytes to the assistant, which can attach them to the chat. |
| Extract video frames, OCR and timestamps | Desktop | The media tool produces sampled timestamps, Windows OCR and a contact sheet. |
| Text entities and sentiment | Partial | The local text analyzer uses patterns and a sentiment lexicon. Its coverage differs from Apple's NLP models. |
| Local translation | Desktop | Installed Argos language pairs can translate offline. |
| Image OCR and object labels | Desktop | Windows OCR handles text. Object labeling requires an explicitly configured loopback vision model. |
| TinyASR engine | Desktop | Select TinyASR in dictation settings and install the pinned upstream recognizer and English, Russian and Ukrainian model. The chat microphone and global shortcut decode locally on the CPU. |
| Apple Speech | Platform | Windows uses local Whisper. Apple's speech framework is available on Apple platforms. |
| Indicator placement around the system bar | Desktop | The dictation settings include the taskbar and caret positions. |
| Word flight to the insertion point | Desktop | Enable the insertion animation in dictation settings. |
| Lightning dictation effect | Desktop | Select the lightning indicator in dictation settings. |
| Hold-to-dictate, lock and partial preview | Desktop | The existing dictation controls cover these gestures. |
| Telegram date and forwarded-message filters | Desktop | The Telegram search tool accepts date bounds and forwarding filters. |
| Telegram message type, author and audience filters | Desktop | The read tool exposes type, author and audience constraints. |
| Quote, effect and send when online | Desktop | The Telegram send operation exposes all three parameters under account permissions. |
| Learned Telegram phrasebook and fast-model routing | Desktop | Configure a fast model. Simple reads still pass through Telegram permissions. Successful phrasings are reused without saving the prompt text in the phrasebook. |
| Thirty-day navigation history | Windows fork | Opt in under Memory to learn from chat visits and Profile, Settings and Search in Telegram Dictator. The local journal feeds daily memory review and optional Hindsight. Other Telegram installations are outside this integration. |
| Fact extraction, index and tool learning | Desktop | The existing memory and tool-learning services handle these. |
| Mini App preparation, checks and polling recovery | Partial | Generate owner-scoped server files, approve the owner's menu button and restore polling. The guarded Serverless upload proxy remains open. |
| Google Calendar | Desktop | Set up Google Calendar in Settings to list calendars and events, look for free time and approve changes. |
| Native notes, contacts, reminders and calendars | Platform | Windows exposes its system actions. Apple's frameworks and the complete Apple catalog are outside the desktop app. |
| Host Blender render and long-job status | Partial | Submit a packed .blend and poll for a PNG. Blender must be installed. Script-built scenes and GPU selection are still open. |
| Delegate a project to Claude Code | Partial | Approve the local project and task. Monitor editing steps, continue the same session or stop it. The Windows integration uses restricted file tools. Command execution and builds are outside this adapter. |
| Siri and four system shortcuts | Desktop | Windows automation entry points are `agent-harness ask`, `open`, `draft` and `unread`. |
| SSH profile, jump host and remote runtime | Open | Windows currently runs the agent natively or through Docker. |
| Add packages to the clean environment from chat | Desktop | Docker mode can persist reviewed apt and pip packages in the clean image used for new containers and resets. |
| Copy the VM disk and recover a clean system | Partial | Docker reset keeps a before-reset image. It has a different lifecycle from Apple's VM disks. |
| Move a VM to external storage and handle unplugging | Open | The Windows runtime has no managed drive-removal/reinsertion workflow. |
| ChatGPT subscription WebSocket transport | Desktop | Enable WebSocket in model settings for the ChatGPT provider. An unsupported upgrade falls back to SSE before a request is sent. |
| Export and share diagnostics | Desktop | Save a local diagnostic ZIP from About or open the Windows share sheet for it and choose a destination. |
| Prompt to report a crash from the Telegram chat list | Platform | The separate Telegram client has no Dictator crash notification. |
| Signed updates delivered through the Telegram client | Platform | That distribution channel requires Telegram client integration. |
| Live agent evaluations and previous-run comparison | Partial | `agent-harness eval` provides six synthetic cases and local comparisons. The upstream evaluation corpus is larger. |
| Owner-paired bot with albums, voice, files and inline mode | Desktop | The existing paired bot handles these message types. |

## Verification boundaries

The local test suite exercises the desktop code against isolated profiles. Telegram mutations, production Google OAuth, paid calls, live model subscriptions and a personal call recording are separate end-to-end checks. A Blender installation, a running Docker engine, and model packages are required to exercise their corresponding integrations.

The optional TinyASR installer downloads the [upstream recognizer and models at the pinned revision](https://github.com/dkaraush/tinyasr/tree/58079749c5b6b7a42b5fba3a7d14f9e65af2baa1) and checks each file against SHA-256 before placing it in the local cache.

The upstream comparison covers both the standalone assistant and its integration into the macOS client. [Dictator](https://github.com/TelegramMessenger/Dictator) · [Telegram for macOS](https://github.com/TelegramMessenger/telegram-macos)
