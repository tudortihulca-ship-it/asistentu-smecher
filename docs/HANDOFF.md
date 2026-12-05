# ACE Handoff

> Last updated: 2026-12-05
> Current version: `0.2.5` — the tool layer was rebuilt around speed and safety.
> Working tree: dirty. Everything below is uncommitted.

## v0.2.5 - Claude Code's tool shape, a real grep, and file edits that cannot lose data (2026-12-05)

The user asked for Claude Code's tools specifically, because they are efficient.
The valuable part of that design is not the surface area — it is four contracts
that make a tool loop reliable, plus the fact that `Grep` is backed by ripgrep.
Those are now implemented. `WebFetch`, subagents, todo lists and git tools are
deliberately not.

### The tool set after this change (12 tools)

| Tool | Purpose |
|---|---|
| `fs_list` | list a folder |
| `fs_read` | numbered lines, `offset`/`limit`, paging footer |
| `search_files` | locate a file by name or glob. Never reads a body |
| `grep` | search text inside files, backed by **ripgrep** |
| `fs_write` | create a file, or replace one that was read |
| `fs_edit` | exact `old_string`→`new_string` replace |
| `fs_delete` | move to Recycle Bin |
| `shell_run` | PowerShell |
| `screen_capture` | screenshot |
| `image_read` | local OCR text |
| `model_info` / `system_info` | introspection |

`search_files` and `grep` are **separate tools**, as in Claude Code, because
locating a file and searching text inside files are different questions. The
single merged tool answered both badly (see the defect table below).

### grep is backed by ripgrep, and that is the main speed win

ripgrep ships as a Windows wheel (`ripgrep==15.1.0`), so `pip install` places
`rg.exe` in `.venv\Scripts`. `packaging\build-backend.ps1` **requires** it and
copies it beside the frozen backend; a build without it fails loudly rather than
shipping a slow fallback.

Measured on this repo:

| Engine | Time |
|---|---|
| ripgrep | **30 ms** |
| previous pure-Python walk | 461 ms |

It also honours `.gitignore`, so searches no longer wade through
`node_modules`, `.venv` or `dist`. A pure-Python `_grep_python` fallback still
exists for the case where the binary is somehow lost, and a test asserts the two
produce identical matches.

### Read-before-edit: the data-loss hole is closed

This was the missing fourth contract. It was verified live before being fixed: a
10 KB file could be replaced with `"oops"` by a model that had never opened it,
because `fs_write(overwrite=true)` only asked "are you sure?" — and the refusal
message itself said *"Set overwrite=true to replace it"*, which is exactly the
advice that emptied a file earlier in this project.

Now a per-turn `ReadLedger` records which files the model has read and at what
`mtime_ns`:

* `fs_edit` and `fs_write(overwrite=true)` **refuse** a file that was not read
  this turn, and say to read it first.
* They also refuse if the file changed on disk **after** it was read, so the
  model's copy cannot be silently stale.
* A successful write records the new version, so a second edit in the same turn
  needs no redundant read.
* The ledger is created per turn in `Agent.run()` and is **not** shared between
  sessions. A module global would have let a read in one chat authorise a
  destructive write in another.

`fs_write`'s refusal message was rewritten to stop coaching the destructive path
and to point at `fs_edit` instead.

### CRLF bug found by the new tests

The ledger tests exposed a silent corruption: `_fs_edit` read the file with
universal newlines and wrote it back the same way, so **editing one line of a
Windows file converted every line ending in it from CRLF to LF** and reported
success. Both directions are now handled: the edit is applied with
`newline=""` (preserving the file's own endings), and `old_string` copied out of
`fs_read` (which normalises to LF for display) is translated to the file's
convention before matching.

### Failed-edit diagnostics

A failed `old_string` used to say only "does not appear", leaving the model to
guess — and each guess is a full 20–90 s round trip. It now diagnoses the four
common causes: copied `fs_read` line numbers, a CRLF/LF mismatch, whitespace
differences, and a typo (it shows the closest real line via `difflib`). An
unrelated string still gets no false lead, which is asserted by a test.

### Latency findings (recorded because they change the design)

| Measurement | Result |
|---|---|
| Bare "Say OK", 106-char payload, raw HTTP | 4.1 s – 47.5 s, identical requests |
| Same call three times in a row | 23.4 s → 32.6 s → 38.7 s |
| Relay "streaming" a 20-item answer | 8 events, 3 in a 0.22 s burst after 19 s |
| A real turn with one tool call, before | 87 s (3 round trips) |
| The same question, after | **21 s (1 round trip)** |

**The relay buffers and does not stream.** User-visible time is full generation
time regardless. Prompt size barely predicts latency (a 26-token payload took
20 s), so shaving the system prompt is inside the noise. **The only lever ACE
owns is the number of round trips per turn**, which is why the tool layer — not
token count — was the target.

### Measured result on the real relay

| Task | Before | After |
|---|---|---|
| "Where is SYSTEM_PROMPT defined?" | 87.2 s / 3 calls | **37.3 s / 1 call** |
| List `.py` files in a folder | 76.7 s / 3 calls | **61.2 s / 1 call** |
| Single fact | 19.6 s | 5–21 s (0 calls, relay variance) |

One sample each; the relay's variance is larger than the difference between
some of these. The call counts are exact and are the number that matters.

### UI: an honest wait indicator

The relay is silent for 15–30 s and then answers at once, which reads as a
frozen app. The thinking indicator now shows `waiting for model · 14s`, or
`running tool` while a tool executes. It is a counter, not a fake progress bar.

### Two further round trips removed

* **`fs_read` on a folder now lists it** instead of failing with "That is a
  folder". The model then had to call `fs_list`, then search anyway: 3 calls /
  76.7 s became 2 calls / 17.7 s.
* **A glob without a `mode` is inferred as a file search.** `fs_search("*.py")`
  used to run a *text* search for the literal string and return 3 unrelated hits.

### Verification

- `npm run test:backend`: **192 tests** (was 143 at the start of this work).
  New: `test_file_edit.py` (file-edit contract, read ledger, CRLF preservation,
  diagnostics), `test_search_performance.py` (split search contracts, ripgrep vs
  fallback agreement).
- `check:backend`, `tsc --noEmit`, `build:ui` clean.
- Frozen `ACE_SELFTEST=1`: **PASSED**, including `grep-engine` confirming ripgrep
  is present in the bundle and actually used.
- Packaged `ACE_SMOKE=1` `ACE_SMOKE_IMAGE=1`: startup and image pipeline OK.
- Live relay: `grep` and `search_files` each answered in one call; read-before-edit
  refused an unread edit through the agent's real unrestricted-mode path.
- `release\ACE-0.2.5.exe` rebuilt (188.7 MB). Older builds deleted at the user's
  request — only the current one is kept.

### Decisions worth keeping

- **ripgrep is a build requirement, not an optimisation.** A missing binary must
  fail the build; grep silently degrading to Python is a 15x slowdown nobody
  would notice until they blamed the app.
- **Read-before-edit is per turn and per agent.** Not a module global, not
  persisted between turns. Cheap to re-read, expensive to corrupt.
- **The relay buffers; do not design around token counts.** Measured, not assumed.
- **`fs_edit` is separate from `fs_write` and always will be.** Conflating them
  produced actual data loss.
- **Search is two tools, not one mode switch.** The merged version returned a
  filename when asked where a function was defined.



## Purpose

This document is the resume point for future sessions. It captures:

- current repo state and in-flight work
- recommended next implementation order
- versioned implementation plans in the usual `v#.#.#` pattern
- the decided image-seeing design (Option 4 hybrid) so it does not get re-litigated

## Current State (as found)

### Shipped / baseline

- `v0.2.0`: Electron + React desktop app, FastAPI backend, SQLite sessions/messages/audit/usage, Ollama/local + cloud providers, secure key storage in Windows Credential Manager, plugin manager, fallback LLM plugin, approvals/safety modes, audit/activity, streaming chat.
- README explicitly says not in v0.2.0: semantic memory (planned for v0.2.1), image/3D generation, browser control, installer, plugin signing/sandboxing.

### In-flight uncommitted work (do not discard)

The worktree currently has modifications/untracked files:

- `backend/app/agent.py` - passes `model_cost` through agent resolution.
- `backend/app/connections.py` - model tier/cost classification, auto model selection, cost-aware resolve.
- `backend/app/server.py` - websocket passes `model_cost`.
- `backend/app/settings.py` - adds `default_model_cost` (`free|paid|any`), validation/defaults.
- `package.json` - `test:backend` script added.
- `ui/src/App.tsx` - model cost state, auto-model-capable selection flow.
- `ui/src/components/ConnectionEditor.tsx` - related connection/model picker adjustments.
- `ui/src/components/Header.tsx` - model button/picker integration, cost-aware labels.
- `ui/src/components/SettingsView.tsx` - model picker/default model-cost wiring.
- `ui/src/styles.css` - model picker styles.
- `ui/src/types.ts` - `ModelCost` and settings/type additions.
- `backend/tests/__init__.py`, `backend/tests/test_model_selection.py` - new deterministic model-selection/settings tests.
- `ui/src/components/ModelPicker.tsx` - **untracked** new component.

**Before starting new feature work:** inspect these diffs, run tests, decide whether to commit them as the next patch/release, or continue them. Do not overwrite them blindly.

### Known gaps relevant to upcoming work

- No image attachment/input pipeline exists in chat. `ChatView` has text-only composer; websocket `chat` payload carries `content`, `connection_id`, `model`, `model_cost`.
- `screen_capture` tool exists, but it saves a screenshot file; there is no image-understanding/read-image tool and no multimodal message support.
- Providers declare `supports_vision`, but chat streaming does not send image content blocks/parts.
- OCR/vision extraction dependencies are not present in backend requirements; `Pillow`/OCR libs not installed in `.venv`.
- Master plan is high-level and partially stale relative to shipped v0.2.0; this handoff is the practical execution order.

## Recommended Next Order

The order below optimizes for reliability, user value, and low rework. It deliberately puts **image reading before image generation**.

| Order | Version | Why now | Depends on |
|---:|---|---|---|
| 1 | **v0.2.1** | Stabilize in-flight model picker/cost work; make current mainline trustworthy. | Current dirty worktree |
| 2 | **v0.2.2** | Image reading/seeing (Option 4 hybrid). Directly solves the 8-image chat-model limit; high daily value. | v0.2.1 |
| 3 | **v0.2.3** | Semantic memory v1 (already promised in README). Improves assistant continuity after input/UX is solid. | v0.2.2 preferred, not strict |
| 4 | **v0.3.0** | PC mastery + browser + undo engine (master-plan Phase 2). Bigger trust/safety surface. | v0.2.x stable |
| 5 | **v0.4.0** | Coding + creative output: image generation, 3D, hologram, richer coding flows (master-plan Phase 3). | v0.3.0 |

### Why this order

- **v0.2.1 first** because shipping features on an uncommitted/untested UI+settings change risks regressions and makes debugging harder.
- **v0.2.2 before memory** because image reading is a bounded, high-impact capability and addresses a real product constraint (limited image budget). It also establishes multimodal/message-attachment plumbing that later features can reuse.
- **Memory before browser/PC mastery** is optional; if PC automation becomes the priority, swap v0.2.3 and v0.3.0. Do not do browser automation before the approval/audit/undo story is ready.
- **Image generation stays later** (v0.4.0): it is creative output, different from image understanding/input, and has larger dependency/GPU/UX cost.

## Versioned Implementation Plan

## v0.2.1 - Stabilize Model Picker / Cost Selection

**Goal:** Finish and ship the in-flight model-selection work as a clean, tested patch.

### Scope

- Review and commit the existing dirty model picker/cost-selection changes.
- Ensure backend/frontend types agree: `default_model_cost`, `model_cost`, `ModelCost`.
- Confirm Auto model resolution respects explicit model choice, saved default, connection default, and cost preference.
- Add/adjust tests for:
  - settings validation/default/repair for `default_model_cost`
  - cost-aware `resolve_model`
  - auto selection for free/paid/any
  - websocket/server payload carrying `model_cost`
  - UI smoke/manual check for picker open/select/auto/specific
- Update README/changelog notes if needed.

### Acceptance criteria

- `python -m unittest discover -s backend/tests -t backend -v` passes.
- `npm run build:ui` passes.
- `npm run check:backend` passes.
- No regression in chat send, model selection, onboarding, settings save.

### Likely files

- `backend/app/settings.py`
- `backend/app/connections.py`
- `backend/app/agent.py`
- `backend/app/server.py`
- `backend/tests/test_model_selection.py`
- `ui/src/types.ts`
- `ui/src/api.ts` (only if needed)
- `ui/src/App.tsx`
- `ui/src/components/Header.tsx`
- `ui/src/components/ModelPicker.tsx`
- `ui/src/components/SettingsView.tsx`
- `ui/src/styles.css`

---

## v0.2.2 - Image Reading / Seeing (Option 4 Hybrid, Decided)

**Goal:** Let ACE understand images without consuming the main chat model's image budget by default, while keeping direct vision available for high-limit users.

### Decision (locked for this feature)

Use **Option 4: Hybrid pipeline** with explicit mode selection:

- `extract` - default for limited models. Do **not** send image bytes to the main chat model. Extract text/description locally and inject structured context.
- `direct` - send image to the selected chat model as multimodal input. Only when model supports vision and user selects/allows it.
- `auto` - **use the best path available.** If the selected model genuinely supports vision, send the image so it can actually see it; otherwise extract locally. Auto never hard-fails.

### Implementation status (2026-12-01, built and smoke-tested)

Completed in this pass:
- Added image settings/config: `image_input_mode`, `image_extract_ocr`, `image_direct_max_images`, `image_extract_max_chars`.
- Added `backend/app/image_reading.py` (Pillow + `rapidocr-onnxruntime` optional runtime, hash cache, OCR extraction, downscaled direct payloads, context builder).
- Added `backend/app/attachments.py` managed upload/storage under `DATA_DIR/uploads`.
- Added `/api/attachments/image` upload and `/api/attachments/file` preview endpoint; token middleware allows query token only for attachment file reads.
- Extended WS chat payload to accept `attachments`; agent stores attachment meta and transient direct payloads for current request only.
- Added `image_read` T0 tool and agent/system prompt guidance for extracted evidence.
- Added multimodal content handling in Ollama/OpenAI-compatible/Anthropic providers.
- Added UI composer attach/paste/**drag-and-drop**/preview/remove, message attachment rendering, and "extracted"/"sent direct" indicator.
- Added Settings UI for image reading controls.
- **HEIC/HEIF support**: `pillow-heif==1.9.0` added; iPhone photos are decoded and transcoded to JPEG/PNG at upload so preview and direct vision work.
- **Packaging fixed**: `packaging/build-backend.ps1` now collects `rapidocr_onnxruntime` submodules/data, `onnxruntime`, and `pillow_heif`. Previously the portable exe shipped without the OCR models, so image reading would have been broken in the shipped build while working from source.
- **`ACE_SELFTEST=1`** added to `packaging/backend_entry.py`: verifies Pillow, pillow-heif, OCR engine (real OCR read), image pipeline, and database inside the frozen exe; exits non-zero on failure.
- Version bumped to `0.2.2` (`package.json`, `backend/app/config.py`); README and plugin trust text updated.

Verification (2026-12-01):
- `.\.venv\Scripts\python.exe -m unittest discover -s backend\tests -t backend -v` ✅ **63 tests OK**
- `npm run check:backend` ✅; `npx tsc --noEmit` ✅; `npm run build:ui` ✅
- Frozen bundle selftest ✅ (`pillow 13.0.0`, `pillow-heif 1.9.0`, `ocr-engine: Bundled OCR 12345`, `image-pipeline: 300x120 image/png`, `database ok`)
- `ACE_SMOKE_IMAGE=1` in **both** dev and packaged app ✅ — paste-upload renders a thumbnail, and a preview loaded from `http://127.0.0.1:<port>/api/attachments/file` decodes in the renderer.
- Packaged backend (`release/win-unpacked/resources/backend/ace-backend.exe`) against a **3024x4032 JPEG**: upload 0.1s, 396 KB stored, preview served correctly.
- Packaged backend adversarial inputs: truncated PNG → 400 clean; JPEG-spoofed-as-PNG → accepted as `image/jpeg`; 81 MP PNG → 400 bomb guard; BMP → accepted; empty upload → 400 clean.
- Portable `release/ACE-0.2.2.exe` built (187.6 MB) and launched: `ACE v0.2.2 starting (packaged=true)`, backend ready. `release/ACE-0.1.0.exe` deleted.

Still open for v0.2.2 sign-off:
- Real **Direct-mode** E2E against a live vision model (blocked here: no Ollama at `127.0.0.1:11434`, no cloud vision credentials).
- Manual click-through in the packaged app: attach/paste/drag, extract answer, history reload.
- Decide/document auto-mode UX (currently conservative: always extract unless the user picks Direct).
- Consider explicit per-message override and extraction confidence display.
- Commit boundaries: split pre-existing model-picker/cost work from v0.2.2 image work.

## v0.2.4 - Correct Image Reading Order + Faster Turns (2026-12-03)

**Why this release exists:** the user gave ACE a French grammar worksheet (a two-column
scanned page) and got back answers built on the wrong sentences. The same turn also felt
very slow. Both were real, and both had specific causes.

### 1) Wrong sentences: OCR text was in detection order, not reading order

`_run_ocr()` joined `rapidocr` detections in whatever order the detector emitted them. On a
two-column page that interleaves the columns, so the text the model received looked like:

```
Exercice 3            <- left column header
Exercice 6            <- right column header, immediately after
1. Il finis l'exercice aux maths pour demain.   <- right column item 1
1. Vous (finir) les lecons a huit heures du soir.  <- left column item 1
```

The model then attached the right column's "Corrige les éventuelles fautes" instruction to
**Exercice 3** and produced nine exercises with mismatched numbering and instructions.

**Fix: recursive XY-cut reading order** (`image_reading.order_ocr_text`).
- Find the widest vertical gap no box crosses; if it is a real gutter (>=3% of page width,
  both halves >=20% of the boxes, >=3 boxes each side), split there and recurse.
- At a leaf, group boxes into visual lines and read each line left to right.
- Line grouping scales tolerance by the *shorter* of the two boxes' heights and joins the
  nearest compatible line. Scaling by the taller box pulled a short wrapped word
  ("maisons.") into the following sentence.

Verified on the real worksheet: page 12 now reads fully before page 13, and
`Exercice 6` is correctly reported as the "Corrige les éventuelles fautes" exercise.

### 2) Glued words: small text was too small for the recogniser

At the native 921px width the recogniser returned `Ecrislesverbes` instead of
`Ecris les verbes`. The model cannot quote a sentence it never saw with word boundaries, so
it paraphrased — another source of "wrong sentences".

**Fix: upscale small images before OCR** (`_upscale_for_ocr`). Short edge is raised to
`OCR_MIN_SHORT_EDGE = 1200`, capped at `OCR_MAX_UPSCALE = 2.2x` and never above the
existing `OCR_MAX_DIM`. Measured on the real worksheet: 0/6 probe phrases had correct word
spacing at 1x, 5/6 at the upscaled size.

Note: this OCR model is the Chinese/English PP-OCRv4 model, which has no French accented
characters in its character set. The text therefore comes back unaccented
(`franceza`, `reussir`). The model restores accents when it answers, which is acceptable;
a Latin-script recogniser is the proper long-term fix and is listed as future work.

### 3) Slow: three separate causes, all fixed

| Cause | Before | After |
|---|---|---|
| OCR engine cold start (ONNX graph opt + thread pools) on the first image | 6.4-8.2s | 3.8s (warmed at backend start) |
| `screen_capture` spawned PowerShell and compiled two .NET assemblies per call | 4.2s | 0.24s (Pillow `ImageGrab`, PowerShell kept as fallback) |
| Model invented tool names (`read`) and each unknown call raised a 300s approval prompt | up to 300s each, 9 in the log | denied instantly with the valid tool list |

- `image_reading.warm_up_ocr()` runs on a background task at startup (never blocks boot,
  failures ignored).
- `_screen_capture` tries `ImageGrab.grab(all_screens=True)` first and only falls back to
  PowerShell if Pillow is unavailable or the grab fails. Verified both paths.
- Tool-name aliases: `tools.resolve_tool_name()` maps ~60 common invented names (`read`,
  `ls`, `bash`, `rm`, `grep`, …) onto real tools, tolerates case and `ns.tool` / `tool:v2`
  decoration, and never guesses (`delete_everything` stays unknown).
- `permissions.decide()` now **denies** an unknown tool instead of asking. Asking the user
  to approve a tool that does not exist is never actionable and cost minutes of waiting.
- The agent resolves the alias *before* the permission check, so `read` is judged as T0
  read-only rather than as an unknown T2 action.
- Tool schemas now state "This is the only file-reading tool; there is no 'read' or 'cat'"
  to discourage the invented names in the first place.

**Measured turn time on the real worksheet:** 43s before, 17s after, with a correct answer.

### Rejected: parallel tool execution

Running independent tool calls concurrently was implemented, measured, and **reverted**.
File tools take ~7ms each (28.6ms -> 24.1ms, no real win), while OCR is deliberately
serialized behind `_OCR_LOCK` because `rapidocr` holds shared engine state: two concurrent
image reads took **11.3s versus 3.8s for one**. The dominant cost is the model round trip
per step (~22s to first token on the user's relay), which tool concurrency cannot touch.
This is recorded in `docs/HANDOFF.md` so it is not "optimised" back in later.

### Verification (2026-12-03)

- `npm run test:backend` ✅ **143 tests** (was 119): new `test_reading_order.py` (8),
  `test_tool_names.py` (10), `test_tool_execution.py` (6).
- `npm run check:backend` ✅, `tsc --noEmit` ✅, `build:ui` ✅.
- Real worksheet, live relay: correct exercise identification; 17.2s turn.
- Reading order verified line by line against the source image.
- OCR cache version bumped `v2 -> v3` so previously scrambled text is never reused.

## v0.2.3 - Vision Detection + Read Accuracy (2026-12-02)

**Why this release exists:** v0.2.2 shipped an image pipeline that *worked*, but real
day-to-day use exposed three defects that made it feel broken:

1. **Vision models were silently treated as text-only.** The user's endpoint
   (`100milionseek.top`) serves `deepseek-v4.1-flash-free`, which *does* accept images
   (verified: it read a test image correctly), but its `/v1/models` response carries no
   capability metadata. ACE read that silence as `supports_vision=False` and downgraded
   every image to OCR — even in Direct mode, and even in `auto`.
2. **A vision request that failed killed the whole turn.** A 429 "service is busy" from
   the relay surfaced as a hard error, even though ACE had already computed the extracted
   text for the same image and could have answered from it.
3. **Screenshot text was being corrupted by re-encoding.** Every direct payload was
   re-encoded to JPEG q88. JPEG ringing around glyph edges made the model misread
   `$4,820.00` as `,820.00`. Screenshots are flat, hard-edged, text-dense images — the
   worst case for JPEG.

### What changed

**Vision capability detection (`providers/openai_compat.py`, `connections.py`, `providers/base.py`)**
- New resolution order: provider metadata → connection override (`supports_vision`) →
  per-model map (`vision_models`) → conservative name heuristic → else false.
- New `_name_looks_vision_capable()` for known vision families (`*-vl`, `llava`, `gpt-4o`,
  `claude-3/4`, `gemini-2`, `pixtral`, `glm-4v`, `deepseek-v4`, …). Deliberately
  conservative: a false negative costs an OCR fallback; a false positive sends image
  bytes to a text-only model and earns a 400.
- New `Provider.probe_vision()` protocol method + `OpenAICompatibleProvider.probe_vision()`:
  sends a 1×1 PNG with `max_tokens: 1` and treats only a clear capability rejection as
  "no". Timeout is 90 s because image requests on relays are far slower than text.
- `connections.test_connection()` now reports `vision_models` and `vision_probe`, so ACE
  can learn vision support automatically instead of relying on the user to guess.

**Auto mode now means "best available path" (`agent.py`)**
- `auto` → `direct` when the model supports vision, `extract` otherwise.
- Direct still falls back to extract when the model lacks vision or the image cap is hit.

**Vision failure degrades instead of failing (`agent.py`)**
- If a turn carrying direct image payloads fails and nothing has been emitted yet, ACE
  strips the image parts from the conversation and retries once with the extracted text,
  emitting a `fallback_switch` event so the UI explains what happened.
- New `Agent._strip_direct_payloads()` does the rewrite (also merges extract context).

**Codec selection protects legibility (`image_reading.py`)**
- New `_looks_flat()` heuristic (distinct-color count on a 256px downsample) classifies
  screenshots/diagrams/UI vs photos.
- Flat images encode to **lossless PNG** first; JPEG only if PNG cannot fit the payload
  budget. Photos stay JPEG at quality 92 (was 88), stepping down only as needed.
- New `_needs_reencode()`: bytes already in a provider-safe format and already within
  size limits are passed through **untouched**. Re-encoding a good JPEG cannot recover
  detail it never had, and re-encoding a screenshot lossily is exactly how small text
  gets corrupted.

**Visual questions are answered honestly (`agent.py`, `image_reading.py`)**
- New `_looks_like_visual_question()` ("what is in this", "what color", "describe this",
  …). In extract mode, context now tells the model to say plainly that it can read the
  text but cannot see the picture, and to point at Direct mode — instead of guessing.

**Direct mode now cross-checks vision against OCR (`image_reading.py`, `agent.py`)**
- `build_extract_context()` takes a `direct` flag. In direct mode the header no longer
  claims "the raw image was NOT sent to you" (it was), and the guidance tells the model to
  prefer the extracted text for exact values — numbers, prices, codes, IDs, dates — copying
  them verbatim including currency symbols, and to use vision for layout/colour/position.
- This was a real accuracy bug: on a genuine app screenshot the model read `$4,820.00` as
  `$4,828.88` from the picture, while the local OCR had it right. With the cross-check the
  same image answers `$4,820.00` exactly in both direct and extract modes.

**Per-message image mode (`ChatView.tsx`, `App.tsx`, `agent.py`, `server.py`)**
- When an image is attached, the composer shows `Read image: [Local] [Direct] [Auto]`.
  It starts from the saved Settings value and applies to that one message only — it
  never writes back to the setting.
- The per-message choice is sent as `image_mode` on the WS chat payload and overrides
  the saved setting inside `_prepare_attachments(..., override_mode=...)`.
- **An explicit Direct choice is never silently downgraded.** If the model cannot see,
  ACE stops before doing anything, sends `code: "vision_unsupported"` with a concrete
  hint, and the UI explains it. The Direct button is also disabled with a tooltip when
  the selected model has no vision.
- A downgrade of the *saved* setting is still allowed (an answer beats an error), but it
  is now visible: meta carries `image_downgraded` + `image_downgrade_reason`, and the
  message badge reads "read locally — model can't see images".

**Test hygiene (`backend/tests/`)**
- New modules set `ACE_DATA_DIR`/`ACE_SECRET_STORE` before importing `app.config`, so
  test order cannot freeze paths or auth token for other modules.
- `test_image_endpoints` now pins `config.TOKEN` in `setUp`/`tearDown` instead of relying
  on import order.

### Verification (2026-12-02)

- `npm run test:backend` ✅ **119 tests OK** (111 at the first v0.2.3 build, 74 at v0.2.2);
  stable across three `PYTHONHASHSEED` values.
- `npm run check:backend` ✅, `npx tsc -p ui/tsconfig.json --noEmit` ✅, `npm run build:ui` ✅.
- **Real E2E against the live relay** (`deepseek-v4.1-flash-free`), auto mode, direct path:
  - 2560×1440 Excel-style screenshot → "**8 regions** say REVIEW" (correct; extract mode
    answered 7 — vision is measurably more accurate here).
  - 900×500 invoice → read `$4,820.00` **correctly** after the PNG fix (was `,820.00`).
  - Bare image with no text → describes it briefly, then asks what the user wants done.
  - Codec check: screenshot → `image/png` 56 KB; photo → `image/jpeg` 474 KB.
  - **Real 1659×974 app screenshot** (real UI, small text): model misread `$4,820.00` as
    `$4,828.88` from vision alone while local OCR was exact. After the direct-mode OCR
    cross-check, both `auto`/`direct` and `extract` answer `$4,820.00` exactly.
  - **Per-message override verified live** with the saved setting pinned to `extract`:
    `image_mode=extract|direct|auto` all honoured, and an empty override falls back to the
    saved setting. All four answered `$4,820.00` correctly.
  - **Refusal path verified live** by forcing `supports_vision=False`: explicit
    `image_mode=direct` stops with `vision_unsupported` and the hint text; the same
    request with no override degrades to local extraction and still answers.
- **The 429 path was reproduced and fixed**: the same big-screenshot request that failed
  with "service is busy" now completes in 22.1 s.
- Frozen bundle selftest ✅ and packaged `ACE_SMOKE_IMAGE` ✅ (screenshot captured: v0.2.3,
  attachment preview, `SENT DIRECT` badge, `$4,820.00` correct).

### Safety mode fix (2026-12-02, found after the first v0.2.3 build)

Reported: *"I set safety to Unrestricted and ACE still asked for permission."*

**The backend was never the problem.** `permissions.decide()` honours the mode
correctly, and `PATCH /api/settings` persists it correctly — verified directly against
the API and against the stored database row. The real cause was two UI traps:

1. **The Settings dropdown only saved via the "Save changes" button**, which lives at the
   top of a long page. Changing the dropdown and leaving the page discarded the choice,
   while the dropdown itself kept showing the new value until the next reload. The user's
   database still read `safety_mode: "balanced"`, so every delete and shell command asked.
2. **The sidebar `Safety: balanced` chip looked like a control but was a plain `<div>`.**
   Clicking it did nothing, which read as "the switch is broken".

Fixes (`SettingsView.tsx`, `Sidebar.tsx`, `styles.css`):
- `changeSafetyMode()` saves the moment the dropdown changes, with optimistic update and
  rollback + error message if the request fails. A security setting can no longer be
  silently unsaved.
- The section now says "Saved immediately — no need to press Save changes."
- The sidebar chip is a `<button>` that opens Settings, with a tooltip.
- The tier note now states plainly that protected Windows/ACE paths stay blocked even in
  Unrestricted (that is real and intended, and was a second source of "it didn't work").

New `backend/tests/test_safety_mode.py` (8 tests) locks the behaviour: persistence through
the API, rejection of unknown modes, `unrestricted` never asking for write/delete/shell,
`unrestricted` still denying protected folders, and each lower tier still asking where it
should. **119/119 backend tests pass.**

### Still open for v0.2.3 sign-off

- Manual click-through in the packaged app by the user: attach/paste/drag a **full
  screenshot**, confirm no size complaints, confirm ACE asks what to do, confirm
  "where is this file?" is fast, confirm history reload shows attachments.
- Decide whether Settings should expose `supports_vision` / `vision_models` so users can
  override detection by hand (currently only reachable via connection config JSON).
- Commit boundaries: three logical groups now exist — model-picker/cost work, v0.2.2
  image pipeline, v0.2.3 vision detection/accuracy.

Bug found and fixed during packaging verification (2026-12-01):
- **CSP blocked image previews in the packaged app.** `ui/index.html` allowed `img-src 'self' data: blob:` but attachment previews load from `http://127.0.0.1:<port>/api/attachments/file`. Uploads worked, but thumbnails in message history could not render. Fixed by adding `http://127.0.0.1:* http://localhost:*` to `img-src`.
- **Drag-and-drop was never implemented** even though the composer hint advertised it. Added `onDragOver/onDragLeave/onDrop` plus a drop overlay and `.drop-overlay` styles.
- **New automated guard**: `ACE_SMOKE_IMAGE=1` (`npx electron .`) uploads a generated PNG through the real composer paste flow *and* loads a preview from the HTTP attachment URL inside the renderer. It fails on CSP/URL regressions; verified it fails with the old CSP and passes with the fix.

Feedback fixes (2026-12-02):

Three real defects were reported: ACE complained about image size, did not ask what to do with the image, and was slow at "where is this file?".

1. **ACE complained about its own image pipeline (root cause found).**
   `image_reading.build_extract_context()` was pasting the internal warning
   `"Image was downscaled to 2400px for OCR; small text may be less accurate."`
   plus `OCR confidence` straight into the model's context. The model then
   repeated that back as a user-facing apology about the screenshot. Internal
   diagnostics now never reach the model:
   - the downscale warning is `ocr_downscaled_2400px` (machine-readable only)
   - `no_text_detected` replaces the long "use vision mode" warning
   - confidence and warnings are no longer rendered into the context
   - the context now states plainly: report what you see, do not comment on the
     image or how it was read
   - `SYSTEM_PROMPT` was also rewritten; the old line literally invited the
     model to "mention uncertainty when the extraction is insufficient"

2. **It now asks what to do with the image.** The context instructs: if the
   attachment has no instruction, or the message is vague/just names something
   from the image, answer what you can then ask what they want done with it
   (copy text, save it, find the file, explain it).

3. **"Where is this file?" was slow because search read every file.**
   `_fs_search` read the full contents of every file *even when matching a
   filename*, so a single lookup read thousands of files. Rewritten as two
   passes:
   - pass 1 matches filenames with a directory walk only (no file reads)
   - pass 2 reads contents **only** if pass 1 found nothing
   - binary extensions (`BINARY_EXT`) and files over `MAX_SEARCH_BYTES` (512 KB)
     are skipped instead of read
   - new `search_content` argument (default true) lets the model ask for a
     filename-only lookup; the tool description says so explicitly
   - result now reports `files_considered`, `content_scanned`, `content_skipped`,
     and `truncated` is only true when a hard cap actually cut results off

   Measured on this repo: `agent.py` lookup **0.02s, 0 files read** (was ~3s
   reading everything on a synthetic 4800-file tree).

4. **Images were decoded twice per message.** `_prepare_attachments` called
   `attachment_public()` (full decode) and then `extract_image_path()` (another
   full decode). It now extracts once and reuses the dimensions/mime, falling
   back to `attachment_public()` only if extraction fails. Verified: one decode
   per image.

5. **Direct mode corrupted the stored MIME type.** `entry["mime"]` was
   overwritten with the transcoded payload type (e.g. `image/jpeg` for a PNG).
   The original type is kept and the payload type is now `direct_mime`.

6. **The model saw hash-prefixed storage names** (`052e1c5c7df4fe8f-full-shot.png`).
   It now sees the user's original filename.

Verification (2026-12-02):
- `npm run test:backend` ✅ **74 tests OK** (11 new search-performance tests, 1 new context-leak test)
- `npm run check:backend` ✅; `npx tsc --noEmit` ✅; `npm run build:ui` ✅
- Frozen bundle selftest ✅ after rebuild
- `ACE_SMOKE_IMAGE=1` in the **packaged** app ✅
- Real pipeline check on a 1912x1080 screenshot: OCR confidence 0.99, 1 image decode, correct stored dimensions, context free of size caveats

### v0.2.2 implementation shape

#### 1) Data model / settings

Add settings (names TBD, keep simple):

- `image_input_mode`: `auto | extract | direct` (default `auto`)
- `image_extract_ocr`: bool, default `true`
- `image_extract_caption`: bool, default `false` in v0.2.2 unless a lightweight local captioner is bundled/available
- `image_direct_max_images`: int, default `8` or user-configurable cap
- `image_extract_max_pixels` / size guardrails

Persist per-message attachment metadata in message meta, not as fake user text. Do not store raw base64 image blobs in SQLite message content; store file path, hash, mime, size, extraction summary, and errors.

#### 2) Attachment ingestion

- UI composer: add image attach button, paste/drop support, previews, remove before send.
- Accept common types: PNG/JPEG/WebP/BMP/GIF first frame/static.
- Save uploads to a managed data folder (e.g. `data/uploads/images/` or session-scoped folder), with size/type validation.
- WebSocket payload should include attachments metadata/references, not only plain content. Keep backward compatibility for old clients.

#### 3) Extraction service (v0.2.2 baseline)

Implement a local extraction service/module, e.g. `backend/app/image_reading.py`:

- Load image safely with `Pillow`.
- Normalize orientation, convert mode, resize large images for OCR/caption.
- Compute content hash for cache/dedup.
- OCR via `rapidocr-onnxruntime` (preferred; pip-installable, no system Tesseract dependency). If unavailable, degrade gracefully with clear error.
- Produce structured output:
  - `ok`, `source_path`, `mime`, `width`, `height`, `hash`
  - `ocr_text`, `ocr_blocks/lines`, `ocr_confidence`
  - `image_kind` heuristic: `screenshot/document/ui`, `photo`, `diagram`, `unknown`
  - `caption` (optional, empty in v0.2.2 unless implemented)
  - `warnings`, `timings`
- Cache by hash + extraction options.

#### 4) Agent integration

- Before provider call, resolve effective image mode per request.
- For `extract`/fallback extraction:
  - run extractor for attachments
  - inject a compact structured block into the model context, clearly labeled as extracted image evidence
  - include source filename, dimensions, OCR confidence, warnings, and truncation notes
  - never claim the raw image was directly seen by the chat model
- For `direct`:
  - only for vision-capable resolved model
  - convert image to provider-specific multimodal content
  - enforce image count/size caps
- For `auto`:
  - choose direct when allowed and supported; else extract

#### 5) Provider multimodal support

Extend provider interface to accept normalized multimodal message content:

- OpenAI-compatible/Ollama/Anthropic adapters must map normalized image parts to their API formats.
- Keep text-only path unchanged.
- If provider/model lacks vision, fail early with a clear error before upload/stream.

#### 6) Tooling

Add `image_read` (or `vision_read`) tool:

- Input: `path`, optional `mode` (`extract|direct` not needed; tool is extraction), optional `max_bytes`/page/frame options later.
- Output: structured extraction result.
- Safety: path must pass existing allowed-path checks. Default to workspace/uploads/screenshots; ask/deny outside scope per safety mode.
- Audit log must record sanitized args and compact result.

Also make `screen_capture` + `image_read` compose naturally: capture -> read.

#### 7) UI/UX

- Composer attachment chips/previews with file name and remove button.
- Message bubbles render image attachment thumbnails (from local file URL via safe backend/static route or Electron file protocol bridge; do not leak arbitrary filesystem access).
- Show an indicator when image was "Extracted for model" vs "Sent directly to vision model".
- Settings: Image Input section with mode, caps, OCR toggle, and clear help text.
- Errors should be actionable: "Selected model has no vision support; switch to Extract mode or pick a vision model."

### Acceptance criteria

- A user can attach an image and ask a question in extract mode with a non-vision model; no image bytes are sent to that chat model.
- OCR text from a screenshot is visible in tool/extraction result and used by the answer.
- Direct mode works for a vision-capable model and is blocked with a clear message for non-vision models.
- Image caps prevent accidental overuse; default cap aligns with current 8-image concern.
- Repeated same image+options uses cache.
- No raw API keys/secrets/image blobs leak into logs/audit beyond intended metadata.

### Suggested tests

- Unit: image hash/cache, OCR extraction wrapper (mocked), mode resolution, provider content mapping, attachment validation.
- Integration: websocket chat with attachment metadata, extract fallback when direct unsupported.
- Manual: screenshot OCR, photo caption/fallback, non-vision model, vision model direct mode, large image rejection.

### Dependencies / packaging notes

- Add `Pillow` and `rapidocr-onnxruntime` (or chosen OCR stack) to backend requirements/build.
- Keep install size in mind; OCR runtime adds weight. If too heavy, make OCR optional with clear "Install image reading dependencies" UX, but prefer a working default.
- Update PyInstaller/backend build to include OCR model/runtime files if required.

### Risks

- OCR quality on low-res/compressed images.
- Large-image memory/CPU spikes.
- Provider-specific multimodal schema differences.
- Electron/file-path security when rendering local attachment previews.

### Non-goals for v0.2.2

- No image generation/editing.
- No full semantic image memory/indexing.
- No video understanding beyond maybe first frame later.
- No cloud OCR unless explicitly added as opt-in.

---

## v0.2.3 - Semantic Memory v1

**Goal:** Deliver the README-promised memory layer safely and transparently.

### Scope

- Define memory types: profile/preference, fact, project/context, conversation summary.
- SQLite schema for memories + embeddings metadata.
- Embedding provider abstraction: local-first option, optional cloud embedding.
- Retrieval: hybrid recent + semantic + keyword; cite memory sources internally/auditably.
- Memory UI: view/add/edit/delete/disable memories; "what ACE remembers" screen.
- Privacy: explicit user control, no silent sensitive-memory capture, easy wipe.

### Acceptance criteria

- User can ask "what do you remember about X?" and get grounded answer.
- Memories can be inspected and deleted.
- Retrieval improves follow-up context without polluting unrelated chats.

---

## v0.3.0 - PC Mastery + Browser + Undo

**Goal:** Expand from safe file/shell assistant to controlled PC/browser automation.

### Scope

- Browser control with explicit permissions and visible audit trail.
- Stronger undo/snapshot strategy for file/shell/browser actions.
- App/window awareness and richer desktop automation primitives.
- Approval UX for multi-step plans.

### Guardrails

- No silent background automation.
- Every high-impact action auditable and reversible where possible.
- Strict domain/path/app allowlists.

---

## v0.4.0 - Coding + Creative Output

**Goal:** Add creation workflows, including image generation (output), 3D/hologram, stronger coding loops.

### Scope

- Image generation/editing providers and asset gallery.
- 3D generation/export/viewer as planned.
- Coding workflows: diffs, tests, git-aware actions, safer patch apply.
- Reuse image attachment/asset plumbing from v0.2.2.

## Image Feature Disambiguation

There are two different "image" capabilities; keep them separate:

- **Image reading/seeing (input)** - v0.2.2, Option 4 hybrid. Understand user-provided images.
- **Image generation/editing (output)** - v0.4.0. Create new images/assets.

Do not merge them into one vague "image support" milestone.

## Session Resume Checklist

1. `git status --short` - confirm dirty worktree.
2. Read this file and `README.md`.
3. Inspect in-flight model-picker/cost diffs before editing.
4. Run:
   - `.venv\Scripts\python.exe -m unittest discover -s backend\tests -t backend -v`
   - `npm run check:backend`
   - `npm run build:ui`
   - `$env:ACE_SMOKE='1'; $env:ACE_SMOKE_IMAGE='1'; npx electron .` (catches image preview/CSP regressions)
5. If working on v0.2.2, confirm dependency decision (`Pillow` + OCR stack) before coding provider/UI paths.
6. Update this handoff when a version is started/completed or a decision changes.

## Decisions Log

| Date | Decision | Rationale |
|---|---|---|
| 2026-11-30 | Image seeing will use **Option 4 Hybrid pipeline** | Best practical accuracy/reliability; saves main-model image budget; keeps direct vision for high-limit users. |
| 2026-11-30 | Image reading is scheduled before image generation | Input understanding solves current 8-image limit; generation is a larger creative/output feature. |
| 2026-11-30 | v0.2.1 should stabilize current dirty model-picker/cost work before new feature scope | Reduces regression risk and gives a clean baseline. |
| 2026-12-01 | v0.2.2 ships a portable exe with OCR **and** HEIC support bundled | A shipped build that silently lacks OCR is worse than no feature; `ACE_SELFTEST=1` now proves the bundle at build time. |
| 2026-12-01 | `pillow-heif` accepted as a backend dependency | iPhone photos are the most common real-world image source; failing on them would make image input feel broken. |
| 2026-12-02 | Missing vision metadata is **not** evidence of a text-only model | The user's relay serves a vision model with no capability metadata in `/v1/models`. Treating silence as "no vision" silently downgraded every image to OCR. Detection now falls back to overrides, per-model maps, and a name heuristic. |
| 2026-12-02 | `auto` means "use the best available path", not "always extract" | If the model can see, hiding the image behind OCR wastes the user's paid capability and produces worse answers. Extract remains the fallback, not the ceiling. |
| 2026-12-02 | A failed vision request degrades to extracted text instead of failing the turn | ACE already has the text for the same image. A relay hiccup should cost accuracy, not the entire answer. |
| 2026-12-02 | Flat images (screenshots) encode to lossless PNG; photos stay JPEG | JPEG ringing corrupted `$4,820.00` into `,820.00`. Screenshot legibility matters more than payload size; photos keep JPEG so payloads stay small. |
| 2026-12-02 | Already-valid image bytes pass through untouched when no resize is needed | Re-encoding cannot recover lost detail and only risks new corruption. |
| 2026-12-02 | Direct mode sends the image **and** the local OCR text as a cross-check | A vision model misread `$4,820.00` as `$4,828.88` on a real screenshot where OCR was exact. Exact values are better read from text; vision is for layout/colour/position. |
| 2026-12-02 | An **explicit** Direct choice is refused, not downgraded, when the model cannot see | The user's call: a deliberate choice must never be silently overridden. ACE stops with a `vision_unsupported` error and an actionable hint instead of quietly answering from OCR. |
| 2026-12-02 | The **saved** setting may still downgrade, but must say so | Refusing every time would make a stale connection setting unusable; the downgrade is allowed and surfaced via `image_downgraded` and a badge. |
| 2026-12-02 | Per-message image mode is transient, never written to settings | A one-off "send this one photo" should not silently change the user's privacy default. |
| 2026-12-02 | Safety mode saves the instant it is changed, not on "Save changes" | It is a security control. The reported "Unrestricted still asks" bug was purely this: the dropdown showed Unrestricted while the database still said Balanced. A control that can look applied but not be applied is a defect, not a UX preference. |
| 2026-12-02 | Protected system/ACE paths stay denied in **every** mode, including Unrestricted | "Unrestricted" means "stop asking me", not "let a model rewrite `C:\Windows`". The setting text now says so explicitly so the block is never mistaken for the old bug. |
| 2026-12-02 | The sidebar safety chip is a button that opens Settings | A display-only chip shaped like a control reads as a broken switch — exactly how the unrestricted report was triggered. |
| 2026-12-03 | OCR text is ordered by layout (recursive XY-cut), never by detection order | Detection order interleaves columns, which made the model attach one exercise's instructions to another. Correct text in the wrong order is still wrong. |
| 2026-12-03 | Small images are upscaled before OCR (short edge to 1200px, max 2.2x) | Below that size the recogniser glues words together ("Ecrislesverbes"). A model cannot quote a sentence it never saw with word boundaries, so it paraphrases. |
| 2026-12-03 | The OCR models are warmed at backend start | The first OCR call paid a 3s one-off penalty (ONNX graph optimisation, thread pools) that the user felt as "this is slow". Warming is backgrounded so it never delays boot. |
| 2026-12-03 | `screen_capture` uses Pillow `ImageGrab` with PowerShell as fallback | PowerShell startup plus two `Add-Type` compilations cost 4.2s per screenshot; Pillow does the same work in 0.24s. |
| 2026-12-03 | Unknown tool names are **denied**, not sent for approval | The model invented `read` 11 times; each unknown name defaulted to tier T2 and raised an approval card that waited 300s. A tool that does not exist is never a user decision. |
| 2026-12-03 | Common invented tool names are resolved to the real tool before the permission check | `read` must be judged as read-only, not as an unknown risky action. Resolution is exact-match only (plus case/namespace decoration); fuzzy matching would be dangerous on a delete. |
| 2026-12-03 | Tool calls stay **sequential**; parallel execution was measured and rejected | File tools take ~7ms, so concurrency wins nothing, and OCR is serialized behind a lock: two concurrent image reads took 11.3s versus 3.8s for one. The real cost is the model round trip, not the tools. |
