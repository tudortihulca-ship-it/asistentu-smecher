# ACE — Personal AI Assistant for Windows

**Version 0.2.5** (fast, safe file tools)

A desktop assistant: Electron + React UI, Python core, safe computer tools, real
approval prompts and a full audit trail. v0.2.0 added first-class cloud
providers, Windows Credential Manager API keys, a grouped model picker, a
user-installable fallback plugin, neutral onboarding and hover-help throughout
Settings. v0.2.2 added **image input** with a local-extraction-first pipeline.
v0.2.3 makes that pipeline trustworthy: vision models are detected correctly,
screenshot text is no longer corrupted, and a failed vision request degrades to
text instead of killing the answer. v0.2.4 makes document reading correct -
two-column pages keep their reading order and small text is enlarged before OCR -
and cuts turn time by warming the OCR engine, replacing the PowerShell screenshot
path, and no longer stalling on invented tool names. v0.2.5 rebuilds the file
tools: editing is a surgical string replace instead of a whole-file overwrite,
reads are numbered and paged, search has separate name/content/count modes, and
turns need fewer model round trips - which is the only latency ACE actually owns.

## What works in v0.2.5

- Streaming chat with saved sessions (SQLite) and a grouped model picker
- **Image input**: attach, paste, or drag-and-drop images (PNG, JPEG, WebP, BMP,
  GIF, HEIC/HEIF)
  - **Documents and worksheets are read in layout order.** Two-column pages used
    to interleave their columns, which made ACE attach one exercise's instructions
    to another. Reading order is now rebuilt from the detected text boxes, so a
    two-column worksheet reads the left column first, then the right.
  - **Small text is enlarged before reading.** Below roughly 1200px the recogniser
    glues words together ("Ecrislesverbes"), which made ACE paraphrase instead of
    quoting. Small images are upscaled before OCR.
  - `Extract` reads the image locally — local OCR text plus image facts — so
    image bytes never go to the chat model. Works with every model.
  - `Direct` sends a provider-safe copy of the image to a vision-capable model, together
    with the locally extracted text as a cross-check, so exact numbers and codes are read
    from text rather than retyped from sight. Use it for "what is in this photo"
    questions.
  - `Auto` uses the best path available: if the selected model can see images it
    sends the image, otherwise it extracts locally. It never hard-fails.
  - Vision support is detected even on endpoints that publish no capability
    metadata, using connection overrides, per-model overrides and a conservative
    name heuristic. Testing a connection probes the endpoint and reports what it
    found.
  - If a vision request fails (rate limit, upstream error), ACE retries once with
    the extracted text so you still get an answer, and says so.
  - Screenshots and diagrams are sent losslessly (PNG) because JPEG artefacts
    corrupt small text; photos stay JPEG so payloads stay small. Images that are
    already valid and small enough are sent untouched.
  - HEIC/HEIF (iPhone photos) are converted once at upload, since browsers and
    providers cannot use them directly
  - Answers read the image directly: ACE does not comment on image size,
    resolution or how the image was read, and asks what you want done with the
    image when your message does not say
  - In extract mode, questions that need real sight ("what color is this") are
    answered honestly rather than guessed
- **Per-message image choice**: when an image is attached, the composer shows
  `Local | Direct | Auto`. It starts from your Settings default and applies to that
  message only, so a one-off "send this photo to the model" never changes your saved
  privacy setting. Choosing Direct against a model that cannot see images stops with a
  clear message instead of quietly switching to OCR.
- Providers:
  - **Ollama** (local, native API)
  - **OpenAI** and **Anthropic** (native Messages API)
  - **Gemini**, **OpenRouter**, **Groq**, **Mistral**, **GitHub Models**,
    **Cerebras** through their OpenAI-compatible endpoints
  - Any custom OpenAI-compatible endpoint (LM Studio, vLLM, llama.cpp, …)
- Free-tier provider templates: you add your own key; no key is bundled
- API keys stored only in **Windows Credential Manager** — never in SQLite,
  JSON, logs, traces, the UI after saving, or WebSocket traffic
- Neutral onboarding: no default mode and no local-first or cloud-first bias.
  Choose a local model or connect a cloud account; nothing is sent anywhere
  until you do
- Failover via the optional **Fallback LLM** plugin (installed separately):
  - an ordered chain of models you define
  - mid-answer failures continue on the next model with a visible divider
  - pauses instead of switching while a tool call or approval is pending
  - pauses if the next model cannot use tools
  - `auto_continue` can be turned off to pause on any failure
- Plugin manager with declared permissions, explicit enable, and a clear
  trust warning (plugins are trusted in-process Python, not sandboxed)
- Settings hover-help: ~700 ms delay, keyboard focus, tap/click the icon, ARIA
  labels, and descriptions that include defaults and impact
- Agent tools (the same shape as Claude Code's):

  - `fs_read` — numbered lines and paging, so a large file is read in windows
    and the model always knows where it stopped
  - `fs_edit` — change part of a file by replacing one exact block; the rest of
    the file is never touched
  - `search_files` — locate a file by name or `**/*.py` glob; never reads a body
  - `grep` — search inside files with **ripgrep** (measured 30 ms vs 461 ms for
    the previous implementation), returning every matching `path:line: text`
  - `fs_write` / `fs_delete` — create a file; delete moves it to the Recycle Bin
  - **A file must be read before it can be edited or overwritten**, and again if
    it changed on disk in between — so an edit can never clobber an unseen file
  - PowerShell commands
  - screenshots
  - system info
  - model info
- Safety modes (Safe / Balanced / Trusted / Unrestricted) with approval cards
- Protected system folders and folder scopes
- Audit log with an Activity view
- Session usage badge with tokens and estimated cost

Not in v0.2.5: semantic memory (planned next), image/3D generation,
browser control, installer, plugin signing or sandboxing.

## Requirements

- Windows 10/11
- For local models: [Ollama](https://ollama.com) installed (models downloaded
  separately). Cloud-only use needs no Ollama.
- For running from source: Node.js 20+ (this PC has v26) and Python 3.11+
  (this PC has 3.12). The portable exe needs neither.

## Run the exe (easiest)

`release\ACE-0.2.5.exe` is a portable single-file build with the Python backend
bundled (including the local OCR engine). Double-click it — no Python, Node.js
or terminal needed.

- Local models need [Ollama](https://ollama.com); ACE can start it for you.
- Cloud providers need an API key, stored in Windows Credential Manager.
- Data (database, logs, screenshots, installed plugins):
  `%LOCALAPPDATA%\ACE\data`
- Workspace ACE works in: `Documents\ACE Workspace`
- The exe opens two consoles: **ACE - App Console** (startup and backend log)
  and **ACE - AI Console** (model traffic). Both close with ACE.
- The exe is unsigned, so Windows SmartScreen may warn once: *More info* →
  *Run anyway*.

To rebuild the exe:

```powershell
npm run dist
```

This builds the UI, bundles the backend with PyInstaller (install it with
`.venv\Scripts\python.exe -m pip install pyinstaller`) and packages
`release\ACE-0.2.5.exe` with electron-builder.

After building, you can verify the bundled runtime (Pillow, HEIC support, OCR
models, image pipeline, database) without opening the UI:

```powershell
$env:ACE_SELFTEST='1'; .\release\win-unpacked\resources\backend\ace-backend.exe
```

It prints one line per component and exits non-zero if anything is missing.

## Run from source

```powershell
# 1. Python backend
python -m venv .venv
.venv\Scripts\python -m pip install -r backend\requirements.txt

# 2. Node / Electron
npm install

# 3. Run
npm start
```

For development with hot reload:

```powershell
npm run dev
```

### Checks

```powershell
npm run check:backend
npm run test:backend                               # backend unit + adversarial suite
$env:ACE_SMOKE='1'; npx electron .                  # UI screenshot -> data/ui-smoke.png
$env:ACE_SMOKE='1'; $env:ACE_SMOKE_IMAGE='1'; npx electron .  # image upload + preview smoke
$env:ACE_SMOKE='1'; $env:ACE_SMOKE_CHAT='1'; npx electron .   # real chat round-trip
```

The chat smoke needs Ollama running with a model installed. It types a prompt,
sends it and verifies the reply, then saves `data/ui-chat-smoke.png`.

### The two consoles

In development the terminal running `npm start` is the **App console**; the exe
opens an **ACE - App Console** window instead. Both modes open the
**ACE - AI Console**, which shows every model request, streamed token, tool
call, safety decision, approval, timing and tokens/second.

Logs are also written to `data/logs/app.log` and `data/logs/ai-trace.log`
(`%LOCALAPPDATA%\ACE\data\logs` when using the exe). Set
`ACE_NO_APP_CONSOLE=1` or `ACE_NO_AI_CONSOLE=1` before launching to skip either
console.

The Python service binds to `127.0.0.1` on a random free port and requires a
per-launch token generated by Electron.

## First run: choose a provider

Nothing is assumed. Onboarding offers two equal paths:

- **Local with Ollama** — start Ollama, pick an installed model, chat offline.
- **A cloud provider** — pick a preset or a custom OpenAI-compatible endpoint,
  paste an API key, and pick a model. Free-tier presets are templates; ACE
  never ships keys.

For a low-memory PC (8–16 GB RAM), a small tool-capable local model is a good
start:

```powershell
ollama pull qwen2.5:1.5b
```

The app can start Ollama for you if it is not running, and the header shows
live connection status.

## API key storage

Keys are written to Windows Credential Manager under the service name `ACE`,
one entry per connection. The backend looks a key up only when it makes a
request. Keys are:

- never written to SQLite or JSON config
- stripped from logs and traces
- never returned to the UI after saving (only “key saved” is shown)
- never placed in WebSocket messages

Removing a connection clears its credential. Legacy config rows that contain
an `api_key`/`token` field are sanitized on read and update.

## Fallback LLM plugin

The Fallback LLM provider is **not bundled and not auto-installed**. To use it:

1. Build or obtain `FallbackLLM-1.0.0.aceplugin`.
2. In Settings → Plugins, install the file. Read the trust warning.
3. Enable the plugin explicitly.
4. Create a **Fallback chain** connection and add targets in order, choosing a
   connection and model for each step. Optionally turn off auto-continue.

Behavior:

- Before any output, a failure moves to the next target silently (a status
  event is shown).
- After partial output, ACE continues on the next model and inserts a visible
  divider only when `auto_continue` is on and no tool call or approval is in
  progress.
- If a tool call is in progress, or the next model cannot use tools, ACE pauses
  instead of silently dropping the call.
- A chain cannot reference itself or another fallback chain.
- Usage is recorded against the chain connection with the actual active model.

To rebuild the plugin archive:

```powershell
.venv\Scripts\python.exe plugins\build.py
```

## Plugins and trust

Plugins are trusted, in-process Python code. The manager shows declared
permissions and requires an explicit enable step. v0.2.0 does **not** sandbox,
sign, or verify plugins; install only plugins you trust. Provider plugins never
receive API keys — the host resolves keys and passes only connection metadata.
Installs reject unsafe archive paths, mismatched manifest ids, reserved
provider kinds, duplicate provider kinds, and presets containing secrets.

## Safety model

| Tier | Meaning | Balanced default |
|------|---------|------------------|
| T0 | read-only | allowed |
| T1 | safe writes (workspace) | allowed + logged |
| T2 | destructive / shell | approval required |

System folders (Windows, Program Files) and ACE's own data are protected. Those paths stay
blocked in **every** mode, including Unrestricted — Unrestricted means ACE stops asking, not
that it may rewrite Windows.

Changing the safety mode takes effect immediately; it is saved the moment you pick it, and
every decision is written to the Activity log.
