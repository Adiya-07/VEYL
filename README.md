# VEYL — Local AI Desktop Assistant

**File changes in the terminal and desktop app run immediately inside permitted folders.**
This includes creating, copying, moving, renaming, converting, archiving and exporting edits.
Edits default to separate copies. Existing targets remain protected. Deletion, replacing
originals, access changes and sensitive reads still require approval. Model proposals
and workflows still require review. To restore routine prompts before starting VEYL,
run `$env:VEYL_CONFIRM_FILES = "1"` in PowerShell. Embedded library calls retain
explicit approval by default. Older examples showing a routine confirmation describe
this opt-in mode.

Ask `Can you access my Downloads?` to check the configured rules for the standard
home folder without changing them. This does not verify OS permissions or redirected folders.

Phase 4.4 | Native Windows accessibility control inspection — development candidate

Latest published release: [v0.1.0 — Foundation Release](https://github.com/Adiya-07/VEYL/releases/tag/v0.1.0)

VEYL is a local, natural-language computer assistant. It combines filesystem control, PDF and media editing, format conversion, ZIP archives and limited Windows application control. The user describes an operation in ordinary language and VEYL resolves the request into a restricted Python action.

No arbitrary shell execution, paid API key or cloud inference is required for the default local setup.

## Architecture

```mermaid
flowchart TD
    A[User request] --> B[Direct commands and session context]
    B --> C{Explicit fast-path request?}
    C -->|Yes| D[Python parser]
    C -->|No| E[Local Qwen via Ollama]
    E --> F[Structured intent validation and file resolution]
    D --> G[Shared executor]
    F --> G
    G --> H[Argument validation and path policy]
    H --> I[Risk-based user confirmation]
    I --> J[Whitelisted Python operation]
    J --> K[Result, history and undo journal]
    K --> L[Verified session context]
```

The model proposes an intent, not arbitrary executable code. Python validates the intent and resolves filenames within approved locations. Ambiguous matches require clarification rather than automatic fuzzy selection.

## Capabilities

- Search and list accessible files and directories.
- Create empty files and folders; rename, move and copy files.
- Recoverable file deletion with configurable retention.
- Persistent access rules, protected paths and risk-based confirmations.
- Deterministic fast path for simple requests and structured local AI inference for informal language.
- One verified file reference or a bounded selection of up to 100 search results in session memory.
- File location queries and undo of supported file operations.

### Phase 2 desktop capabilities

| Area | Supported operations |
|---|---|
| PDF | Create, count, insert, rotate, remove, extract, merge, split (Windows), rearrange, add/correct supported text, lossless compression |
| Images | PNG/JPEG/WebP/BMP/TIFF conversion, images to PDF, resize, crop, rotate, flip, compression |
| Documents | CSV to/from XLSX, TXT to/from DOCX, PDF text extraction |
| Media | Video format conversion (MP4, MKV, AVI, WebM, MOV), audio conversion (MP3, WAV, FLAC, M4A), extraction, trimming and video compression |
| Archives | ZIP creation, listing and extraction on supported Windows/Linux systems |
| Applications | Fixed Windows allowlist: Notepad, Calculator, Paint, File Explorer; launch and request graceful close of supported owned processes (not Explorer) |

Start the desktop interface with `python -m veyl.window` or **VEYL.cmd** on Windows. The terminal and desktop command box share deterministic handlers and selected local-model intent classifiers. These classifiers are constrained by Python validation and cannot execute arbitrary shell commands.

## Phase 3 application and desktop context

Available in the terminal and graphical command box on Windows:

| Request | Behaviour |
|---|---|
| list installed apps | Read registry inventory; discovery is not permission to launch |
| register app "NAME" at "ABSOLUTE EXE PATH" | Explicitly approve an executable registration; its fingerprint is checked before launching |
| list registered apps / revoke app "NAME" | Inspect or revoke registrations |
| list running windows | Read visible, titled windows |
| what app is active? | Read foreground window |
| inspect window NAME | Read window state and bounds |
| focus window NAME / minimize window NAME / maximize window NAME / restore window NAME | Confirm one unambiguous window state change |
| list monitors / describe desktop | Read display geometry or aggregate desktop context |
| remember window NAME | Keep a unique window reference in memory for two minutes |
| inspect that window / minimize that window / restore that window | Recheck the remembered target; request fresh approval for state changes |
| forget that window / clear context | Clear the window reference |

Window references are not persistent and do not authorize writes. State changes recheck the target around approval and reject an expired remembered reference. Windows can still change concurrently between validation and native API execution; the checks are not an OS security boundary. Window titles may change, causing a conservative refusal. Coordinates may be DPI-dependent; an accepted native request is not proof of a completed state change. These Phase 3 desktop metadata commands do not capture screenshots or OCR; Phase 4.1 adds a separate consented screen reader. No background tracking is enabled. The new Windows-specific native features need manual interactive desktop smoke testing even when automated regression tests pass.

## Setup

Install Python 3.12 (the CI-tested version) and [Ollama](https://ollama.com/download), then run:

```bash
ollama pull qwen2.5:3b
python -m venv venv
```

Activate the environment (Windows PowerShell):

```powershell
.\venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m veyl.main
```

On Linux/macOS, activate using `source venv/bin/activate`.

The default model is Qwen2.5:3B. Set the VEYL_MODEL environment variable to choose another locally installed model. The legacy NEXUS_MODEL variable remains a fallback.

## Example workflow

Use disposable files in the approved workspace. Approve each forward write when prompted.

```text
create a file called demo.txt
rename it to study.txt
move it to backup
where is it now?
undo
recycle bin
```

Grounded conversational commands run entirely in Python, even when Ollama is unavailable. Other supported formulations may use the local model; unsupported requests are clarified. The CLI reports elapsed time, which may include user confirmation and model loading.

Explicit empty-file creation in an existing named folder can use `create test.txt in backup`, or `yo create test.txt in nexus_test folder` when that is the configured workspace. The deterministic parser accepts the current workspace name, a simple direct child name, or an absolute folder path (quote spaces). It does not search for or guess folders. Shorthand creation requires a filename with an extension. When a standalone command such as `create a file called notes` or `create a file called notes in backup` does not specify an extension, VEYL asks for TXT, PDF (one blank page), DOCX (blank Word document), XLSX (blank Excel workbook), ZIP (empty archive), or an intentionally extensionless empty file. Reply with the type or cancel; the choice expires after three minutes, and a new request abandons it. Selecting a type is not approval: the common executor still checks the final path and requests fresh confirmation. Explicit extensions (such as `notes.pdf`) bypass the type choice. Workflows still show literal planned filenames in their review; specify the extension in a multi-step request.

### Command help and valid blank documents

Type `help` or `what can you do?` in either frontend to see topics.
For example, `help files`, `help pdf`, `help conversion`, `help recovery`,
`help permissions`, `help apps`, `help screen`, `help workflows`, and
`help memory`. Conversion help lists the actual registered format pairs.
Help never invokes the model or executes an operation. It cancels pending
choices or plans but preserves the verified current file reference.

Requests such as `create a Word document called report`, `create an Excel
spreadsheet called budget`, `make a ZIP archive called empty`, and
`create a text file called notes in Backup` resolve an explicit type
and filename without AI. Conflicting extensions are refused rather than
silently replaced. Creating DOCX, XLSX or ZIP produces a genuine,
reopened-and-verified blank file, not a zero-byte placeholder. Known
unsupported binary formats, such as PNG, MP4 and PPTX, refuse creation
before approvals. Other ordinary extensions still create empty files;
this does not imply their application format is valid.

## Conversational command understanding

Common conversational commands use a deterministic local parser before the general model fallback:

| Request | Behavior |
| --- | --- |
| `yo change demo.txt name to study.txt pls` | Rename the exact file inside approved folders. |
| `could you put that file into backup real quick` | Move the verified current file inside approved folders. |
| `bro make a copy of demo.txt in backup` | Copy the exact file inside approved folders. |
| `get rid of demo.txt` | Move the file to recovery only after the destructive confirmation. |
| `show me all PDFs` | Search the approved workspace for PDF files, ignoring extension case. |
| `where is "my notes.txt"?` | Find an exact filename and remember it only if there is one verified match. |
| `I need demo.txt moved to backup` | Local passive-request interpretation; exact action and argument roles are grounded. |

Names of existing files do not need an extension. VEYL searches the approved workspace for exact case-insensitive names or stems, including subfolders. For example, `rename report to final` resolves `report.pdf` if it is the only match and preserves the original extension as `final.pdf`. If there is also a `report.txt`, VEYL lists the matches and waits for a reply such as `PDF`, `the txt one`, a numbered choice, or an exact path. Two PDFs with the same name still require a number or exact path. Choices expire after three minutes; cancel or a new command abandons the old selection. A selection never replaces the separate confirmation for a write or destructive operation. Typographical suggestions never execute automatically.

Polite wrappers, passive requests (e.g. `I need report moved to backup`), and extra spaces outside quotes are accepted. Unquoted multiword names are accepted for common file operations when grammatical roles are clear, e.g. `rename annual report to final report`. Quote names containing delimiters, conjunctions or operation words, and quote names with spaces in specialized document/media commands. Ambiguous, conditional, negated, and informational mutation requests are refused; supported compound requests use the workflow planner described below. The model cannot substitute a different action, swap source and destination, or invent paths. PDF model proposals also require matching page numbers and rotation direction. Unsupported wording asks for clarification; multi-input PDF merges require exact paths if any input is ambiguous. Model-assisted commands use the same permission and confirmation gates.

## High-level language understanding

The terminal and desktop GUI use the same router. Clear, grounded commands
still take the fast local path without starting Ollama. If a command is
not understood locally, VEYL asks the local model to interpret meaning into
one of the supported semantic operations. The model returns structured JSON
with an action, supporting words from the request, and literal arguments.
It does not produce executable commands or choose files from the disk.

* An interpretation must have relevant action evidence, allowed fields, and
  exact arguments copied from the request. Explicitly framed implied goals can
  be reviewed even without a standard action verb; destructive actions still
  need an independent action cue. Incorrect JSON, invented paths,
  contradictory actions, omitted explicit numbers or quoted filenames, and
  unsupported conditions/compound actions are rejected.
* Missing required information is requested one field at a time. A concise
  answer such as `to backup please` or `call it final` fills the pending field.
  Cancel, context clearing, starting another command, or expiry after three
  minutes ends the pending dialogue.
* When an interpretation is complete, review the displayed command and reply
  `accept plan`. This does **not** replace permission checks, safe path
  resolution, file identity validation or the normal action confirmation.
  Ambiguous filename stems still trigger the extension/number/path dialogue.
* The semantic catalogue covers file management, format search and conversion,
  PDF page operations, image editing, compression, archives, media trims and
  audio extraction, allowlisted apps, and window controls. Existing explicit
  commands remain supported.

Example conversation:

```text
You: report needs a new name
VEYL: What exact name should I use?
You: call it final
VEYL: I understood this as one action:
      rename "report" to "final"
      Reply 'accept plan' to continue, or cancel.
You: accept plan
VEYL: [resolve the file and request normal action confirmation]
```

This layer improves paraphrase recognition and bounded conversational context;
it is not an unrestricted autonomous planning agent. It does not infer missing
destinations, authorize actions, execute shell commands, or run arbitrary
multi-step instructions. The bounded workflow engine below can combine
supported single operations. The actual interpretation quality depends on the
local Ollama model; automated tests use controlled model responses to verify
the schema, dialogue, and execution boundaries.

## Phase 4.4 — Native Windows control inspection

VEYL can enumerate selected interactive controls exposed by the Windows UI
Automation (UIA) accessibility provider, without OCR or an Ollama inference.
Install/update the regular requirements once; `comtypes` is a Windows-only
lightweight COM binding used only in the short-lived accessibility worker.

```text
controls status
list controls in window Notepad
list buttons in Notepad window
list checkboxes in window "Settings"
find button "Save as" in window Notepad
find control Settings in window Notepad
where is menu item "File" in Notepad window?
where is the Save as button in Notepad window?
what buttons are in Notepad window?
list edit fields in window Notepad
```

The title must resolve to one visible window completely on the primary
display. Keep VEYL alongside it; covered windows are conservatively refused.
Quote multiword window titles and action-like control labels (e.g. "Cancel").
Every inspection asks for fresh consent. The selected window's handle,
process, thread, title, bounds and overlap are checked before and after the
worker inspection. The worker independently revalidates the selected area.
Only same-process UIA control-view descendants reported on-screen and with
physical rectangles inside the approved area are eligible.

The worker caches a small set of geometry, type, process, visibility and
enabled properties to reduce cross-process calls. It reads names selectively
for supported interactive roles, never uses value/text patterns, skips
reported password and off-screen branches, and does not read edit field
names or values. Document containers may be traversed to discover interactive
descendants; their document text is not requested. Provider-supplied names
can still contain private text. Results show names, types, enabled state
and approximate screen rectangles, not executable click targets.
Exact case-insensitive label matching is used for search. No click, focus,
typing, scroll, keyboard or control invocation is implemented.

Traversal is capped at 400 nodes, depth 12 and 60 displayed controls. A
12-second subprocess timeout bounds slow/unresponsive provider calls.
The worker uses a fixed Python module and strict JSON, not shell commands;
unrelated results and changed/ambiguous windows are refused. No screenshot,
UI content cache, memory entry or model call is made; displayed labels may
remain in the session scrollback. Some applications, embedded foreign-process
content, elevated windows, and custom-drawn or unexposed controls may be
missing. A partial or empty result is not proof that the target is absent.
UIA providers can report inaccurate metadata, and windows can change between
checks. A separate direct OCR request (e.g. `find Save as in Notepad window`)
is available when appropriate; it asks for its own screen-capture consent.

Windows CI checks COM library initialization without accessing the desktop;
synthetic providers exercise traversal, bounds, privacy filters and routing.
Live application accessibility and DPI behavior still require interactive
Windows tests.

## Phase 4.3 — Window-area OCR, faster searches and diagnostics

Examples:

```text
read window Notepad
read window "Report - Notepad"
find Save as in Notepad window
find "Save as" and "Settings" on screen
where is Save as on my screen?
is Settings visible on the right half of screen?
screen performance
screen performance reset
```

Window-area reading uses the existing top-level window inventory and physical
DWM frame geometry. Resolve a unique visible title first; before and after the
one approved primary-display capture, recheck identity, geometry, monitor
dimensions and higher windows that overlap the rectangle. Hidden, minimized,
cloaked, partly off-primary-display and known covered windows are refused.
Keep VEYL and the confirmation dialogue out of the target window's area
(e.g. place the windows side by side). VEYL does not activate or click the app.
The selected rectangle is cropped from the visible primary display; OCR is
not an app-internal accessibility read or a capture of hidden pixels.
Transparent/rounded windows, unreported overlays and changes between native
checks may affect visible pixels. These checks are conservative, not an OS
security boundary. The primary display is briefly captured in memory even
for a window or region; only the selected crop is encoded.

The improved local parser accepts natural multiword searches and question
forms. Quote ambiguous literal phrases and multiword window titles. Up to
five quoted search phrases can share **one consent, one capture, one OCR
subprocess and one word-table parse**. Duplicates are merged; each distinct
phrase gets up to 20 matches or an explicit no-match result. Screen-specific
unsupported requests are refused rather than passed to general file/model
routing. No new Ollama request or runtime dependency is required.

Both plain-text and location OCR now use one OpenMP thread by default
(configurable to 1–4 with `VEYL_OCR_THREADS`). Generated-image benchmarks favored one thread for the sampled region, but
full-screen timings varied between runs. The single-thread default limits CPU
contention with Ollama; benchmark on your own laptop to choose the best value.
Exactly uniform grayscale images skip encoding and the OCR subprocess.
No fuzzy blank-detection heuristic or cached screen pixels are used.

`screen performance` reports bounded, in-process aggregate capture,
preparation and OCR/matching timings for the last 128 completed reads,
excluding approval wait. It retains no pixels, recognized text, query or
window identity. `screen performance reset` clears these timings.
For a reproducible synthetic benchmark on your Windows laptop with optional
Tesseract installed, run:

```powershell
python -m veyl.screen_benchmark --rounds 3
```

The benchmark compares one versus two threads on generated full and cropped
images, includes encoding, OCR and phrase matching, and never captures the
desktop. This is not a live GUI latency or OCR-accuracy guarantee.

## Phase 4.2 — Targeted screen reading and text location (Windows)

Use the same optional Tesseract setup described below. Examples:

```text
read left half of my screen
scan center of screen
read screen region 100,200,500,300
find Settings on screen
locate "Save as" on the right half of screen
find "Search" on screen region 100,200,500,300
```

Named regions include the top, bottom, left and right halves, and the center
(the middle half of each dimension). Custom regions use x, y, width, height in
primary screenshot pixels; out-of-bounds rectangles are refused, not clipped.
Every request needs fresh consent. VEYL briefly captures the primary display
in memory, then crops to the requested region **before** grayscale conversion,
resizing and encoding. Only that crop is passed to OCR. No additional Ollama
call or new dependency is required; smaller regions reduce OCR input work.

Text location uses Tesseract's word boxes, matching contiguous recognized
words on the same line, case-insensitively and ignoring punctuation at word
edges. Quote ambiguous searches (ordinary multiword phrases are supported). Results give only matching locations and
their lowest word OCR score (0–100), with up to 20 matches displayed. Positions
are approximate captured-image pixel boxes, not DPI-aware desktop click
coordinates. A missing match is not proof that the text is absent. No clicks,
background monitoring, arbitrary visual reasoning, or model-triggered screen
capture are enabled. Nothing from the screen is saved or sent to a model by
this feature; displayed text and the requested phrase remain in scrollback.

## Phase 4.1 — On-demand screen text recognition (Windows)

VEYL can read the visible text on the primary Windows display using local
Tesseract OCR. This is a separate direct user command, not a model tool or
workflow operation. It does not attempt general visual reasoning, identify
objects, click screen coordinates, read hidden windows, or monitor the desktop.

In the terminal or desktop command box:

```text
screen status
read screen
what text is on my screen?
```

Status checks setup without capturing anything. Every screen read requires a
new privacy confirmation. Arrange the intended window on the primary display
before approving (keep the VEYL window from covering it). VEYL captures once
after approval, uses the existing Pillow dependency to prepare an in-memory
image, runs Tesseract through fixed stdin/stdout arguments, and displays
recognized text. OCR is best-effort; small text, protected content, layered
windows and unusual layouts may not be recognized accurately.

The capture is restricted to the primary display, with a 16-megapixel limit
checked after capture. OCR input is downscaled to at most 4 megapixels and 3000
pixels on its longest side, converted to grayscale, and encoded in memory.
The OCR process has a 15-second timeout and a configurable OpenMP thread limit
(default one). Output
is checked for size and capped at 12,000 characters and 200 lines for display.
The image is closed after encoding; VEYL does not save screenshots, record OCR
text in a workflow or memory database, or send the pixels or text to Ollama.
The displayed OCR text **remains in your terminal scrollback or desktop results
panel** and may contain private information. It is data, never an instruction
to the executor. No screen-read permission is persisted.

### Optional OCR setup

Install [Tesseract locally](https://tesseract-ocr.github.io/tessdoc/Installation)
from a trusted Windows installer, including English language data. VEYL looks
for the conventional `Tesseract-OCR\tesseract.exe` location in Program Files,
or an explicit, absolute path supplied by the user. It never downloads an
executable or searches the current directory or PATH.

For a nonstandard installation, set in PowerShell before starting VEYL:

```powershell
$env:VEYL_TESSERACT_PATH = "C:\Program Files\Tesseract-OCR\tesseract.exe"
python -m veyl.main
```

English (`eng`) is the default. To read both English and Tamil, install the
corresponding traineddata files and set
`$env:VEYL_OCR_LANGUAGE = "eng+tam"` before startup. Up to three simple
three-letter language codes are supported. Invalid setup is refused without
taking a screenshot. The configured executable identity is checked again
after approval and before OCR.

Automated tests validate consent, refusal, direct-only routing, output limits,
fixed local OCR arguments, timeouts, and executable changes. Where Tesseract
and English data are installed, an optional integration test OCRs a synthetic
image without reading the desktop. Actual interactive Windows capture still
requires a manual smoke test: open a non-sensitive Notepad document, position
VEYL out of the way, decline one request, then approve one and inspect the OCR
result. The normal local file/app commands continue working without Tesseract.

## Phase 3.5.5 — Performance and diagnostics

VEYL still uses the same local model and security/confirmation layers. The fast
file resolver scans fresh directory entries for every request, checks access
before returning any match or suggestion, and never stops before detecting
duplicate names. It only performs fuzzy matching when no exact result exists.
Typed discovery uses a cheap type filter before access checks and computes
folder/topic tokens once per scope. No persistent filename or content index
is created, and the existing search bounds still apply.

The default semantic prompt uses a compact catalog preserving every operation
and argument, with the same grounded decoder. The previous full prompt is
available for comparison or if a model interprets the compact version less
accurately. Tool schemas are only constructed if the older tool-call interface
is used. No model is loaded on startup just to support ordinary local commands.

In the terminal or desktop command entry:

```text
performance status
warm up model
performance reset
```

The first command shows session-only aggregate timing and counters: local vs
model-assisted routing, cache hits/misses, inference wall time, load/prompt/
generation time and token counts when Ollama returns those metrics. Route time
includes confirmation waits and excludes context-only commands. It stores
at most 128 recent timing samples per category, not request text or paths.
Reset clears metrics only. Warm-up explicitly loads the configured Ollama model
without asking it to execute anything; it is never initiated automatically.

Configuration is read when VEYL starts. The defaults keep the context at 4096
tokens, let Ollama choose CPU threads, and retain the model for 10 minutes.
Longer retention can reduce repeat load delays but keeps model memory occupied.

| Environment variable | Default | Alternatives |
| --- | --- | --- |
| `VEYL_OLLAMA_KEEP_ALIVE` | `10m` | `0` (unload), `1m`, `5m`, up to `1h` |
| `VEYL_OLLAMA_CONTEXT` | `4096` | 4096–8192 tokens; larger context costs memory |
| `VEYL_OLLAMA_THREADS` | Ollama default | 1–64, only tune after measurement |
| `VEYL_OLLAMA_PROMPT` | `compact` | `full` for previous prompt |
| `VEYL_OLLAMA_TIMEOUT` | `180` seconds | 15–600 seconds per HTTP inactivity period |

Invalid values use defaults with a warning in performance status.
Example PowerShell setting for a lower-residency session:

```powershell
$env:VEYL_OLLAMA_KEEP_ALIVE = "1m"
python -m veyl.main
```

Run the reproducible benchmark from the repository root:

```bash
python -m veyl.benchmark
python -m veyl.benchmark --files 1000 --rounds 5
python -m veyl.benchmark --live
```

Default benchmark creates and cleans a disposable synthetic workspace; it never
reads existing user files or calls Ollama. The optional live run sends eight
synthetic requests, compares grounded interpretations against expected intents
and literal arguments, times exact repeats, and reports the configured model's
resident size/VRAM when available. It never executes proposed actions. Run
again with the full prompt profile to compare local-model interpretation
quality. The first call is not guaranteed cold, and the model's reported
residency is not total system memory or total Ollama process RSS. Python peak
working set is reported separately.

A five-round benchmark in the development environment (1001 synthetic files)
compared the same benchmark against Phase 3.5.4:

| Operation | Median before | Median after |
| --- | ---: | ---: |
| Exact filename lookup | 956.1 ms | 19.3 ms |
| Fuzzy filename suggestions | 931.5 ms | 28.6 ms |
| Typed discovery | 1000.7 ms | 186.7 ms |
| Semantic prompt length | 3905 characters | 2646 characters |

These are measurements for the synthetic fixture, not laptop-wide latency or
live model speed. Exact times vary with OS, filesystem, data distribution and
hardware. Real Ollama inference speed and compact-prompt quality must be
measured using the live benchmark on the target machine.

## Phase 3.5.4 — Verified workflow recovery

Accepted workflows with writes create a local recovery journal under VEYL's
protected state directory. A journal records the planned operations, verified
outputs and their identities, and any interrupted step. It does not store file
contents or send the journal to Ollama. Read-only workflows do not create a
journal. This safety history is separate from optional long-term file memory.

```text
workflow history
rollback last workflow
confirm rollback
```

Use `rollback workflow <ID>` to review a specific recorded workflow instead.
The preview never changes files. `confirm rollback` is required within three
minutes; a different request or `cancel` discards the review. Rollback runs in
reverse order, rechecking current permissions, file identity and contents, and
individual undo records. A created or copied file (including a new PDF export)
goes to the recycle bin with its normal retention policy; a move or rename
returns to its original unoccupied path; a created folder is removed only
when empty. Read-only steps need no reversal. The original copy source must
still match its recorded identity and content.

Completed workflows and verified prefixes of explicitly declined or safely
stopped workflows are eligible. Recovery is **not transactional**: a conflict
stops at the affected step, and earlier reversals may already have completed.
Review again after resolving a conflict. An interrupted write or rollback
with uncertain effects requires manual inspection; VEYL never guesses whether
a pending action completed. In-flight writes, individual undo and rollback
records are kept consistent conservatively; a process crash may require manual
inspection of both records. Cross-volume rollback and overwriting an existing
file are refused.

History displays at most the latest 20 journals without hashing files.
Journaling reuses existing verified fingerprints rather than rereading file
contents, and rollback rejects stale metadata before performing SHA-256
verification. All of these commands use local Python without Ollama calls.
The journal uses durable writes around mutations, which add a small local disk
cost. It is a recovery history, not a backup of file contents. Older journal
IDs can still be reviewed explicitly.

## Phase 3.5.3 — Persistent file memory and faster repeated interpretation

Memory is **off by default**. The CLI and desktop share the local state store;
only explicit commands enable or manage it. Enable it once, work with a
disposable file, and restart VEYL to test recall:

```text
memory on
find report.pdf
remember it as college report
recall college report
where is it now?
```

| Command | Behavior |
| --- | --- |
| `memory on` / `memory status` | Opt in to future verified file observations; inspect the setting and counts |
| `remember it as college report` | Save the current unambiguous file under a user-chosen label |
| `remember report.pdf as college report` | Resolve an exact name or unique stem and save its label; quote filenames containing delimiters |
| `recall college report` | Check policy and file identity; explicitly select the remembered file |
| `recall last file` / `recall last output` | Recall the most recent verified observation or file output |
| `show memory` / `memory recent` | List verified labels or recent observations without selecting a file |
| `forget memory college report` | Remove one named label (not the actual file or separate recent observation) |
| `clear memory` | Erase saved entries and clear active file context; keep the opt-in setting |
| `memory off` | Erase saved entries and disable future tracking |
| `clear context` | Clear session context and the in-process NLP cache, not saved memory |

The local SQLite database lives in VEYL's existing state directory. It
holds at most 32 named labels, 20 recent observations and one last output.
Recent observations and the last output expire after 30 days; explicit labels
remain until forgotten. The database is bounded and uses parameterized
queries, transactional updates, and secure-delete mode. It stores paths,
labels, timestamps and metadata identities, not documents, extracted text,
conversation history or model prompts. It is not encrypted or a forensic
erasure guarantee; account-level filesystem access and backups still matter.
If the database is corrupt or unrecognized, VEYL refuses memory operations
rather than replacing it automatically. Existing execution history,
permissions and undo records are independent of this optional store.

Recall never automatically carries a previous session's active selection
into a new process. Explicit recall rechecks current permissions, the original
path and file metadata; moved, changed, deleted or blocked items are refused,
with no fallback to a different file. Direct write actions retain existing
confirmation and validation. Labels do not track renames automatically; forget
and rebind a stale label. Ranked results and multiple-file search results are
not automatically persisted as selected files.

### Performance

- Ordinary local commands and explicit memory commands need **zero Ollama
  inference calls**. Recall uses an indexed lookup and metadata checks, not
  whole-file hashing or filesystem-wide discovery. The optional store is
  not created merely by running VEYL; an absent/disabled store takes a cheap
  fast path. Memory write failures do not fail an otherwise successful file
  action.
- The local model interpreter caches up to 32 **complete and grounded**
  responses in process memory for up to 120 seconds. Only the exact same
  request and model can reuse a result. Every use still revalidates the
  interpretation, presents its review, resolves the file and checks current
  permissions. Cached responses never authorize actions or store tool
  results; invalid, incomplete and clarification responses are not cached.
- No memory contents are injected into the local model prompt. Existing
  Ollama keep-alive and deterministic routing remain in place. New or
  uncached semantic clauses still require inference. Actual Qwen latency
  and model accuracy on the target laptop require manual benchmarking.

## Phase 3.5.2 — Reviewable multi-step workflows

A single request can contain two to twelve ordered steps, separated by `then`,
`and then`, `after that`, or `and` before another action. The local parser
handles clear clauses without Ollama; less common supported clauses may use
the existing grounded semantic interpreter. Review the **resolved paths and
ordered steps** before execution.

```text
create a folder called Backup, then copy report into it, then rename it to final
accept workflow
```

VEYL resolves each explicit filename or extensionless stem, simulates planned
outputs and checks for collisions and missing dependencies before any write.
For ambiguous inputs, choose a numbered match when offered. Otherwise use an exact path. The preview expires in three minutes. Cancel or enter a different request
to discard it. `accept workflow` starts the plan but **does not approve any
individual writes** that need separate approval. Routine changes may run immediately.

Examples for disposable files in an approved workspace:

| Workflow | Result |
| --- | --- |
| `create a file called draft.txt then rename it to final` | Creates and renames one empty file |
| `find report then copy it to Backup then rename it to final` | Locates one unique report, copies it, then renames the copy |
| `create a folder called Notes then create notes.txt in Notes` | Creates a folder and an empty file within it |
| `create a PDF called form with 3 blank pages then rotate page 2 of it by 90 degrees save as turned.pdf then how many pages are in it` | Creates a blank PDF, exports a rotated copy and counts that copy's pages |

Each step uses structured executor results, not generated prose. Pending paths,
permissions, and file identity are checked before starting and around each
confirmation. Earlier outputs are verified again before dependent steps.
The first declined, failed, or unverifiable step stops all subsequent steps.
Completed changes remain, and individual undo IDs are returned where available.
The engine is not a transaction, and a partially completed step may require
inspection before retrying. For supported write workflows, use the journal and reviewed rollback below.

This initial workflow scope covers exact file location, folder listing,
folder/file creation, copy, move, rename, blank PDF creation, PDF page
counting, rotation and extraction into a named new copy. There is no bulk
mutation, destructive workflow step, automatic selection from ranked search,
conditional branch, scheduling, arbitrary application automation or shell
execution. Other existing operations remain available as individual commands.

## Phase 3.5.1 — Contextual file discovery

VEYL can discover files from descriptions instead of requiring an exact name.
Examples:

| Request | Search criteria |
| --- | --- |
| `find the presentation I edited yesterday` | Presentation type, yesterday's local modification time |
| `where's my insurance hackathon PPT?` | Presentation type and topic words |
| `find the PDF that contains my semester marks` | PDF text containing the meaningful keywords |
| `show me videos larger than 100 MB` | Video type and minimum size |
| `find documents about insurance in backup` | Topic and permitted folder scope |

Search ranks exact filename terms above folder matches, a small local synonym
dictionary, and document-text matches. It works without Ollama for these
common forms; the semantic interpreter can propose more unusual discovery
requests for review. This is lexical and metadata-based discovery, **not**
an embedding or vector database. Contents never leave the machine and are
not passed to the LLM.

Only an approved workspace or explicit approved folder is searched. Text,
CSV, supported Office XML and selectable PDF text are processed locally
within strict limits. PDF parsing uses a short-lived worker. Scanned PDFs
require OCR, which is not implemented; unsupported, malformed or encrypted
documents and resource limits are reported as incomplete content coverage.
Spreadsheet search covers stored text rather than formula evaluation.
"Large" means at least 100 MiB; "recently" and "last week" use a rolling
seven-day modification window. Last-opened history is not inferred.

A discovery displays up to 30 ranked results. **No file becomes the active
reference automatically.** Say `select result 1` or `select results 1, 3`
to explicitly choose displayed files. Each identity and permission is checked
again, and selection expires after three minutes. Existing exact filename
and extension searches retain their previous behavior. Discovery does not
change files, guess a mutation target, or replace normal confirmation.

## Multi-file session selection (Phase 2 foundation)

Use `find all .pdf files` (including the dot before the extension) to search the configured workspace recursively, or use the existing explicit-path search. Then use `show those files` and `how many files` to inspect the selection. A search replaces the previous active reference and implicit undo pointer, but does not delete persistent undo records. A single search match may be referred to as "it"; multiple matches require an explicit filename for single-file operations. Directory listing preserves the selection; a subsequent write attempt or `forget that` clears it.

Selections are in-memory and all-or-nothing (maximum 100 files), with fresh permission and file metadata checks before resolution. This is not a content hash, a filesystem lock or authorization for future bulk edits. General bulk filesystem mutations are not implemented; explicit PDF merge and ZIP creation can use the verified selection.

## Safe transformation foundation (internal)

`editing.transform_file` stages a private working copy next to the approved destination, calls a trusted Python transformation and format validator, then publishes a new output without overwriting. It rechecks policy and input/output fingerprints before publication. The original is not passed to the editor. Temporary files are cleaned on ordinary failure or cancellation; abrupt process termination may leave staging directories. This helper is not yet a CLI command or GUI, does not register new tools, and requires the calling tool to obtain confirmation through the shared executor. It supports one input and one new output; multi-output transactions, persistent editor undo and crash recovery are future work. It is application-level protection, not a filesystem lock or OS sandbox.

## Shared frontend execution foundation (internal)

The terminal and graphical workspaces use `executor.execute_tool_call`. Trusted UI code may provide a `request_user` callback receiving an immutable `ConfirmationRequest` (action, risk tier, canonical plan, warning and prompt). It must return actual user-entered approval text or None when cancelled. The backend still enforces approval tokens, rejects blocked tools, validates arguments, rechecks permissions and existing mutation-source identity after approval, and records outcomes. The identity check uses file metadata, not a content hash or lock. Registered tool calls are serialized per process using a non-blocking lock; overlapping calls are refused. This does not serialize direct recovery/permission/undo commands, other processes or session state, and does not replace the future shared editor controller.

## Basic PDF commands

Use a disposable, unencrypted PDF in the approved workspace:

- `yo how many pages are in report.pdf`
- `rotate page 2 of report.pdf by 90 degrees`
- `remove page 3 from report.pdf`
- `extract pages 1 to 4 from report.pdf save as extract.pdf`

Page numbers are one-based; ranges are inclusive; rotation is clockwise. Outputs default to sibling files with _rotated, _removed or _extracted suffixes. A bare explicit output name resolves in the workspace. Edits save a new copy by default. Explicit PDF replacement requires separate destructive confirmation and a verified sibling backup. Successful exports and verified replacements become the active file reference (`it`). A source that changes while choosing how to save or during confirmation is refused.

The first pypdf engine limits files to 100 MiB and 10000 pages, not resource isolation. Encrypted PDFs and PDFs with AcroForm or Perms entries are refused for editing. Page-level exports may lose document-level metadata, bookmarks, attachments and signatures. Validation checks page count, dimensions and rotation, not rendering fidelity. No general editing undo journal or arbitrary PDF-language inference. Use trusted disposable PDFs.

### Reproducible dependencies

The Python 3.12 requirements use `constraints-py312.txt` to select the
exact direct and transitive dependency versions observed in passing Windows
and Ubuntu CI run [51035076918](https://github.com/Adiya-07/VEYL/actions/runs/51035076918).
Use a clean virtual environment; upgrade these pins deliberately and run
both CI jobs before accepting an update. Windows-only COM remains
conditional. This is a version constraint set, not a hash-verified
package lock or a pin for the external Ollama server, model, or Poppler.

Model requests, explicit warm-up and benchmark model-status queries use a
finite HTTP inactivity timeout (default 180 seconds, connection up to 5
seconds). A stalled model fails cleanly without authorizing an operation.
This is not a hard wall-clock limit or an instruction to stop Ollama's
server-side computation. Explicit local commands continue working if the
model is unavailable.

### Desktop responsiveness and bounded reads

The main VEYL command box runs one request at a time on a worker thread.
The request appears immediately and the UI stays responsive while it is
working. Approval dialogs still run on the UI thread and the existing
permission tokens remain mandatory. The Run button and tool launchers are
disabled until completion; close any open PDF/image tool window before
running a command. Closing VEYL during a command is refused rather than
pretending to cancel an operation. Dedicated tool windows still perform
their own operations synchronously.

Use `recycle bin`, `undo list`, `permissions`, and `retention` in either
frontend to inspect local state. The desktop also supports `restore <ID>`
and `undo <ID>` with the same backend and typed confirmation tokens as
the terminal. Permission changes, retention changes, pinning and permanent
bin deletion stay terminal-only. A read-only intent never invokes these
mutating handlers.

Use `history` in either the desktop command box or terminal to see the
recent local audit history. The display reads at most a bounded 2 MiB tail
of the log, skips invalid or oversized entries, and shows at most 20
entries by default. The original audit file is not rewritten.

Directory listing and recursive file search refuse requests exceeding
20,000 visited entries or 2,000 matches. They never return a truncated set
as a complete selection. Narrow the location or pattern and retry.

### Everyday command variations and conversion feedback

`permission`, `permissions`, `show me permissions`, and `check permission`
are read-only aliases in the CLI and desktop. Permission edits are not
inferred from these aliases.

If you previously created an empty extensionless file, `convert notes to a
pdf file` can create a valid one-page blank PDF beside it after approval.
The original file is retained. VEYL does not guess the type of a nonempty
extensionless file; instead it explains the missing format. For unsupported
known source/target pairs, it lists the available target formats. Nonempty
plain-text to PDF remains unsupported.

## Access control

The default workspace is ~/veyl_test for fresh installations; upgraded installations may retain ~/nexus_test. The CLI displays the active workspace. All other paths are denied unless explicitly approved.

Ask `Can you access Demo?` to check the rules without changing anything.
In the terminal, `I give you access to Demo` asks for read-only or read-write
access and previews the full target. Bare names refer to the active workspace.
An optional workspace prefix such as `nexus_test\Demo` is accepted there.
Downloads, Documents, Desktop and Pictures are home-folder shortcuts.
Use an absolute path for other locations. Grants require an existing target.

Direct permission commands:

- `permissions`
- `Allow access to D:/College`
- `Restrict your access to D:/College/Finance`
- `Set read-only access to D:/College/Notes`
- `Remove restriction for D:/College/Finance`

Changes require typing CONFIRM. Blocked and read-only rules override more permissive rules. The model cannot change permissions. Protected system locations, application state and the source repository are excluded. Links, junctions and hard-linked files are refused.

Type `what next?` to see suggestions for the current file or pending draft.
Suggestions never run commands automatically. Routine file changes run directly
in approved folders by default. Deletion requires typing `delete_file`. Destinations are checked again after confirmation. Copy, move and rename use no-replace publication; cross-volume moves are refused.

## Recovery and undo

Deleting a regular file moves it to VEYL's private recycle bin on the same volume. New unpinned entries expire after seven days by default. Cleanup runs at startup and between requests when an hour has elapsed, not while the application is closed.

| Direct command | Behaviour |
|---|---|
| recycle bin | List recoverable files and expiry |
| restore <ID> | Restore without overwriting; type RESTORE |
| keep <ID> | Pin indefinitely |
| unkeep <ID> | Start a fresh retention period; type UNKEEP |
| retention 14 | Change retention for new entries; type CONFIRM |
| empty bin | Permanently purge unpinned entries; type EMPTY |
| undo list | List persistent reversal records |
| undo | Reverse the last verified reversible action in the current session |
| undo <ID> | Reverse a specified recorded action; type UNDO |
| forget that | Clear session context |

A narrowly recognized explicit user request for session undo needs no second confirmation. It never falls back to an older record. Undo uses SHA-256, file identity, current permissions and no-overwrite checks. Undoing a copy moves the duplicate to the recycle bin. Recovery backups remain after restoration. Legacy entries without expiry remain pinned by default.

Folder creation, empty-file creation and unjournaled operations are not covered by general undo. Undo records in pending or uncertain states require manual investigation. Session memory tracks a verified file or a bounded search selection, not a full conversation, and resets on exit.

## Upgrade compatibility

The implementation package is now `veyl`. Launch with `python -m veyl.main`.

Fresh installations use ~/.veyl for application state. Existing ~/.nexus state and ~/nexus_test workspaces are retained when detected, preserving rules, logs, recovery and undo records. If both state directories exist, startup refuses to guess which to use. No data migration or deletion is performed by the rename.

## Source structure

| Module | Responsibility |
|---|---|
| main.py | CLI routing |
| fast_path.py, language.py | Deterministic parsing and aliases |
| ollama_planner.py, semantic.py | Local model intent extraction, validation and resolution |
| performance.py, benchmark.py | Bounded timing diagnostics and disposable local/live benchmarks |
| screen_context.py | Direct-only, freshly approved Windows screen OCR |
| screen_search.py | Region geometry, bounded OCR word parsing and batch literal text location |
| window_ocr.py | Conservative visible window rectangle resolution and stacking checks |
| ui_controls.py, uia_worker.py | Direct consented control metadata inspection and bounded Windows COM worker |
| screen_performance.py, screen_benchmark.py | Content-free timings and generated-image benchmark |
| session.py | Verified short-term file context |
| workflows.py | Bounded plan compilation, preview, dependency verification and step execution |
| workflow_recovery.py | Local workflow journal, explicit rollback review and conservative reverse execution |
| memory.py | Opt-in persistent file labels, recent observations and verified local recall |
| validation.py, path_policy.py | Argument and filesystem authorization |
| permissions.py, permission_commands.py | Risk tiers and direct user permission management |
| executor.py, tools.py, registry.py | Shared execution, frontend approval adapter and explicitly grouped whitelisted operations |
| editing.py, publication.py | Staged non-destructive transformation and no-replace output publication |
| recovery.py, undo.py | Recycle bin and reversal journal |
| state.py | Installation compatibility and state paths |

## Verification

Phase 4.2–4.3 was merged in [PR #24](https://github.com/Adiya-07/VEYL/pull/24) and its [post-merge regression run](https://github.com/Adiya-07/VEYL/actions/runs/50969832904) passed on Windows and Ubuntu.

Phase 4.1 was merged in [PR #23](https://github.com/Adiya-07/VEYL/pull/23). Its [post-merge regression run](https://github.com/Adiya-07/VEYL/actions/runs/50964983431) passed on Windows and Ubuntu.

Phase 3.5.5 was merged in [PR #22](https://github.com/Adiya-07/VEYL/pull/22). Its [post-merge regression run](https://github.com/Adiya-07/VEYL/actions/runs/50843864235) passed on Windows and Ubuntu. Phase 4 work requires fresh regression and interactive Windows capture testing.

```bash
python -m unittest discover -s tests -v
```

Phase 2 release-candidate regression run [48956955568](https://github.com/Adiya-07/VEYL/actions/runs/48956955568): Windows 208 passed; Linux 206 passed and 2 skipped. Tests include real local FFmpeg operations, ZIP extraction checks and mocked model/application interactions. Live Windows GUI and local Qwen inference for the new Phase 2 features still require manual smoke testing. These results do not establish complete security or universal model accuracy.

## Manual smoke test before completing Phase 4.4

Run this on Windows with Ollama running and a dedicated disposable workspace. Use the CLI and repeat supported actions in the GUI (`python -m veyl.window`).

- Files: create a new file, rename it, undo the rename, delete and restore the file from recovery. Decline a write and verify no change. Check that a blocked test folder cannot be modified.
- Documents: create a blank multi-page PDF, count its pages, remove a page into a new copy and verify the original is unchanged. On a disposable copy, select replacement and verify the sibling backup and the new page count. Try an image conversion and a small ZIP create/extract.
- Desktop: launch Notepad, list running windows, remember its window and try minimize/restore. Decline a window action. Use `clear context!` and verify that `close that app` and `focus that window` require a fresh reference. Close Notepad by name and respond to any save prompt.
- Model: try informal requests for these same operations with the local model. Verify the displayed target and approval prompt before accepting. Record failures or timing concerns rather than assuming CI proves interactive behavior.

- Responsiveness: while an OCR search, local-model request or media conversion runs, move or resize VEYL and scroll its output. Verify that a second request cannot start and closing VEYL is refused while it is working. Reject a confirmation and verify no changes; retry and approve a disposable operation. Open a PDF tool and verify that the command box asks you to close the tool window first. Use `history` and test again after a failed command. List the recycle bin, undo history and permissions; restore a disposable file by ID, first cancelling and then typing the required token.
- Accessibility: in a disposable Notepad or Calculator window, list controls and find a named button; check an intentionally missing button and duplicate labels if available. Repeat at different Windows DPI settings (100%, 125%, 150%). Decline inspection and confirm no metadata is displayed. Try `find button Save on screen` and verify it asks for a named window without initiating OCR. Do not enter private information into test windows.

These are manual checks, not reported as passed by the automated suite.

## Control inspection reliability

UI Automation control results are read-only point-in-time observations, not action handles. The worker checks live control role, visibility, process, bounds, and sensitive state around label retrieval, checks live enabled state, and refuses stale sensitive branches. Duplicate matches are explicitly ambiguous; a partial search cannot establish uniqueness. Extra provider calls can increase inspection latency; the existing timeout still applies. Real Windows provider and DPI behavior still requires manual testing before action planning.

## Known limitations

- Application-level protection, not an operating-system sandbox. Concurrent filesystem changes can still race validation. Use a dedicated workspace, avoid broad sensitive grants and keep independent backups. Registered writes now recheck approved directory identities (including missing parents) after consent and undo snapshotting. Copy checks source identity during staging and refuses changed sources or replaced staging files. Undo and recovery also recheck affected directories and file identities. A shared directory guard applies the same checks to ZIP, conversion, image, media and PDF export paths, including explicit GUI approval boundaries. These checks reduce errors from concurrent changes but do not close every operating-system check/use race.
- Local model interpretation is imperfect; workflows support a bounded ordered subset of filesystem and PDF operations, not general autonomous planning.
- Fingerprinting large files adds overhead. The journal is not a transactional filesystem. An interrupted operation may require manual recovery.
- Cross-volume move and recovery are unsupported. Session awareness and file selections are intentionally bounded; persistent memory covers opt-in file references only, not general conversation history or a semantic memory index.
- History logging is best-effort and reports failures; direct commands do not all use the shared executor.

## Roadmap

- Phase 1: filesystem control.
- Phase 1.5: hybrid routing, reliability, recovery, short-term context and performance.
- Phase 2: file transformation (PDF, conversion/compression, image, media) with on-demand interactive editing; no content generation.
- Phase 3: expanded application discovery and control beyond the initial Windows allowlist.
- Phase 4: screen understanding and memory; 4.1 adds explicitly approved local screen OCR; 4.2 adds targeted regions and literal text location; 4.3 adds window-area reading, batch searches, and measured performance refinements; 4.4 adds read-only native accessibility control inspection.
- Phase 5: voice and proactive assistance.
- Long-term goal: a local AI-native desktop interaction layer.

Never extend the tool registry with unrestricted shell commands or bypass the shared authorization layer.

## Merge PDFs on Windows

Double-click **Merge PDFs.cmd** or drop PDF files onto the launcher. Choose files from a folder VEYL has permission to read (the default is the veyl_test folder in your user folder). Select a document to preview its pages, use Move up or Move down, then choose **Save merged copy**. Confirm the displayed order and a new filename in a writable folder. The window can open the finished PDF.

The window uses Python with Tk and the project dependencies. Page previews use Poppler's pdftoppm on PATH. Launch directly with `python -m veyl.merge_window`. This workflow runs locally without Ollama.

## VEYL on Windows

Open **VEYL.cmd** for one window with file commands, PDF tools, Photos to PDF, and Resize Image. The command box supports direct parsing and local model-assisted intent resolution. Try:

- `find all .pdf files` then `merge those PDFs`.
- `rotate all pages of report.pdf by 90 degrees`.
- `remove pages 2 and 4 from report.pdf`.
- `extract pages 1, 3 and 7-10 from report.pdf`.
- `rearrange pages of report.pdf in order 3, 1, 2`.
- `split report.pdf after page 2`.
- `compress report.pdf` to compare sizes and save a smaller lossless copy when possible.

PDF commands confirm changes and normally export copies. Explicit replacement retains a verified backup beside the original. Image conversions support PNG, JPEG, WebP, BMP and TIFF. Photos to PDF keeps the displayed order, with one photo per page. Resize Image keeps the aspect ratio. The window runs locally with Python and the project dependencies. PDF previews use Poppler's pdftoppm.

## Phase 2 command examples

Run these on disposable files in an approved workspace.

```text
convert data.csv to xlsx
yo turn that document into txt real quick
flip photo.png horizontally
trim clip.mp4 from 00:10 to 00:30
extract audio from that clip as mp3
zip notes
show me what's inside that archive
extract it
open notepad
close that app
```

## Phase 2 release-candidate limitations

- Document exports focus on text or values, not layout fidelity. Word-to-PDF, OCR and multi-sheet Excel conversion are not supported.
- Media exports re-encode primary streams; subtitles, additional streams and metadata are not preserved. Inputs are limited to 128 MiB and 10 minutes; compression is saved only if smaller.
- ZIP extraction supports Windows and Linux where no-replace directory publication is available, with a 128 MiB expanded-size and 1,000-entry limit. RAR and 7z are unsupported.
- PDF replacement saves a verified sibling file named `veyl-backup-...-original.pdf`. These backups are not automatically restored or deleted. Keep separate backups of important files.
- App control is Windows-only, using four built-in application names and explicitly approved registered executables. Windows may hand off a launch to another process; VEYL will not force-kill or close an unowned process. A close request is not proof that the app closed.
- Model-assisted routing covers selected intents; other operations use constrained language patterns. Live Qwen quality, GUI responsiveness and Windows application behavior need manual verification. Use this build as a preview, not a production-grade sandbox.

## Experimental intent lab (Phase 4.4 stabilization)

The intent lab is a **read-only classification experiment**, separate from VEYL's
normal CLI/GUI and security pipeline. It compares the existing core regex parser
with a candidate retrieval layer for nine common file/folder intents. It never
looks up a user file, dispatches a tool, or approves an action. It does not
classify all VEYL features, infer file arguments, or solve conversational context
yet. Unsupported, uncertain, and restricted requests abstain; a candidate is
not an instruction to execute. The synthetic held-out benchmark reports correct
intent labels, wrong labels, missed/abstained requests, unwanted candidates on
negative examples, and median/p95 classification time. It is not end-to-end
VEYL or user accuracy and similarity scores are not calibrated probabilities.

To try it on Windows, create a separate optional environment so the normal VEYL
dependencies are untouched:

```powershell
python -m venv .venv-intent
.\.venv-intent\Scripts\python.exe -m pip install scikit-learn
.\.venv-intent\Scripts\python.exe -m veyl.intent_lab
.\.venv-intent\Scripts\python.exe -m veyl.intent_lab --interactive
```

Try phrases that normally fail in VEYL; type `quit` to finish. Add `--details`
to the benchmark to see individual cases. The lexical backend uses word and
character TF-IDF similarity and requires no model download.

The optional [all-MiniLM-L6-v2](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2)
backend uses CPU sentence embeddings. The following setup deliberately installs
the optional dependency and downloads the model (requires internet and additional
disk space); the lab itself only accepts a local model directory:

```powershell
.\.venv-intent\Scripts\python.exe -m pip install sentence-transformers
.\.venv-intent\Scripts\python.exe -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('sentence-transformers/all-MiniLM-L6-v2', device='cpu', trust_remote_code=False).save_pretrained('.veyl-models/all-MiniLM-L6-v2')"
.\.venv-intent\Scripts\python.exe -m veyl.intent_lab --backend minilm --model-dir .veyl-models/all-MiniLM-L6-v2
.\.venv-intent\Scripts\python.exe -m veyl.intent_lab --backend minilm --model-dir .veyl-models/all-MiniLM-L6-v2 --interactive
```

Compare both backends on the same held-out cases and additional real-world
phrases before changing the live router. Provisional retrieval thresholds are
not a release gate. No candidate is used to authorize or execute anything, even
if the similarity score is high. The MiniLM adapter can be tested without
weights, but actual model loading and inference require the downloaded model.

## Conversation and optional live semantic suggestions

The CLI and desktop router handle incomplete rename, copy, move and convert
requests locally. Try "yo i need an assignment file", "Word and call it Lab",
"rename it", "call it Draft", "actually call it Final", then "accept plan".
A missing file reference requires a name. Cancel with "never mind". Changes
apply only to pending requests. Completed operations are never silently redone.

While VEYL is asking for a file type, you can correct the pending name.
For example, try `create a file called first`, then `no name it - AI assignment`,
then `Word`. The original folder and three-minute expiry still apply.
A small typo in a creation word can start a clarification. VEYL preserves
the spelling of the filename, including an equals sign. Quote titles with
words such as "and". A new command can replace the draft.

For optional CPU MiniLM suggestions use the same Python as VEYL, from the repo root:

```powershell
python -m pip install -r requirements-semantic.txt
python -m veyl.minilm_cpu --download
python -m veyl.main
```

The explicit download fetches a quantized Xenova/all-MiniLM-L6-v2 encoder and
tokenizer from Hugging Face. Only use trusted model files. Inference stays
local. Type `semantic status` to check the active classifier. In auto mode the
router looks under .veyl-models/all-MiniLM-L6-v2 or VEYL_MINILM_DIR. It also
accepts an existing SentenceTransformers directory with that package installed.
If MiniLM is missing, a standard-library word/character similarity classifier
runs without any download or extra Python packages. When both are available,
either can suggest an action; disagreements ask the user which action was meant.
Neither can change permissions or silently execute an inferred action.
Set VEYL_SEMANTIC to fast, minilm, lexical (optional scikit-learn), or off to
choose one backend or disable suggestions. Restart after changing the setting.

Explicit commands run first. For unfamiliar requests the candidate layer can
suggest a reviewed rename, copy, move, locate, blank file, folder or directory
listing. For example, try `I'd like an extra copy of "Assignment 2.pdf" in "College Work"`,
`can you stash report.pdf under Class`, or `I need another version of it in Work`
after a successful file operation. It preserves quoted names and uses verified
session references; literal paths are still checked by the existing executor.
Low confidence or unsupported operations fall back to clarification or Ollama.
Review the displayed arguments. Similarity is not understanding of unrestricted
language, and both models can be wrong.

Compare the new local candidate layer against the regex baseline:

```powershell
python -m veyl.intent_lab --backend fast
python -m veyl.intent_lab --backend fast --fresh --details
```

The original benchmark is a development set; `--fresh` runs a separate set
written after the initial classifier and thresholds were chosen. These are
synthetic classification tests, not full task-execution or Ollama speed tests.

Compare installed Ollama models without executing any file tasks:

```powershell
python -m veyl.benchmark --models qwen2.5:3b qwen2.5:1.5b --summary
```

This uses ten synthetic requests per model, including two informal file requests.
The summary shows median latency for correct plans. Omit `--summary` for exact intent and
argument matches, errors, first-request timings and repeat cache hits. It
doesn't pull models or switch the configured default. First calls may include
model loading. Compare successful plans and errors alongside latency.

### File conversations and reviewed batches

- With a current file, try `put a copy of it in Backup`, `move the copy to College`,
  then `undo the move`. A named undo only applies to the latest verified operation.
  Use `undo list` for earlier records.
- `Find that assignment I created yesterday` uses filesystem creation dates.
  It cannot prove authorship. Files with unknown creation dates are skipped
  and counted. Use `modified yesterday` if creation dates are unavailable.
- With a PDF selected, say `add a heading to that PDF` and supply one line.
  The copy has a 40-point band above the first page. Existing files are never
  overwritten. Use the visual editor for rotated or cropped first pages.
  The same WinAnsi font and line length limits as Add Text apply.
- `Create a folder, move my assignments there and zip it` asks for a name.
  Review the exact files, then type `accept workflow` or `cancel`.
  Only top-level workspace filenames containing the word assignment or
  assignments are matched. To choose specific files, select discovery results
  first and say `create a folder called Class, copy selected files there and zip it`.
  The ZIP contains only the listed files, beside the new folder.
  Batches support 1–4 files (six total steps), up to 128 MiB of input.
  A failure stops execution. Review `rollback last workflow` to reverse verified steps.

Optional semantic suggestions use extra examples when a file reference can be
verified. Inferred plans still require review. No model can grant permissions.

## Conversational desktop and revised plans

Launch with `VEYL.cmd` or `python -m veyl.window`. The desktop conversation
shows suggested replies for the current draft. Send or clear any typed text
before using a shortcut. The CLI and desktop share the same session logic.

- After copying and renaming a file, say **use the original** to select the source.
  **Use the previous file** selects the last other recorded file. Changed or
  inaccessible references are refused. Switching files clears the current draft
  and implicit undo target. Use **undo list** for earlier actions.
- While answering a question, **where is it** and **recent files** leave the
  draft alone. Say **pause**, ask for **help**, then **resume**. One pending
  draft or workflow can be paused. Its deadline keeps running. A new task
  discards it. This does not interrupt a running tool.
- During a pending copy or move plan, **actually copy it instead** or
  **move it instead** keeps the file and destination for a new review.
- Try **create a folder called School then copy essay.txt into it then rename it to lab**.
  Before accepting, say **change step 3 to rename it to final**. VEYL rebuilds
  the entire plan using local commands and checks the original inputs. Failed
  revisions discard the plan. This applies to explicit sequences, excluding
  automatically expanded group operations. Review before **accept workflow**.

Run `python -m veyl.benchmark --installed` to test the configured baseline and
installed small Qwen, Llama and Gemma tags on the same ten synthetic requests.
It reports exact plans, errors and median latency for correct plans only.
No model is downloaded or selected as the new default. For other tags use
`python -m veyl.benchmark --models qwen2.5:3b qwen2.5:1.5b --summary`.

## Planning from a goal

Try these in the terminal or desktop. Use quotes around names with spaces.

- `Set up a folder called Semester with blank notes.txt and blank marks.xlsx`
- `Copy essay.txt and lab.pdf into a new folder called Submission`
- `Prepare a folder with essay.txt and notes.docx`
- `Create a PDF called form with 3 blank pages, rotate page 2 of it by 90 degrees save as turned.pdf, count pages in it`

VEYL checks whether it needs to create the destination, asks for missing names
and ambiguous file actions, and previews up to six steps. Explicitly requesting
a new folder fails if it exists. Choose **Edit step** in a multi-step preview to
load the original instruction into the composer. Send your edit to rebuild
the preview. **Accept workflow** starts execution. A failure can leave completed
steps in place. Use workflow history to review rollback options.

The local parser handles the examples above. For indirect requests like
`copy essay.txt into School and give it a new name final`, VEYL can ask Ollama
for a structured proposal. You can also prefix an unfamiliar multi-action
request with `plan`. VEYL checks each proposed action against your wording and
the supported workflow operations, then compiles it through the existing
permission checks. Review actual sources, destinations and step order before
accepting. Model interpretations may be wrong or incomplete. This planner
does not support arbitrary applications, permission changes or deletion.

## Adaptive workflow recovery

Try this in a disposable workspace with no existing Form.pdf or turned.pdf.

```text
create a PDF called Form with 2 blank pages then count pages in it then rotate page 5 of it by 90 degrees save as turned.pdf
accept workflow
last
accept workflow
```

The actual count triggers a question before the out-of-range edit starts.
The second preview contains only unfinished work. You can also request
`rotate the last page of it by 90 degrees save as turned.pdf` directly
as a workflow step. For extraction, enter a valid range such as `1-2`.

If a previously free output name becomes occupied before a supported write,
VEYL can ask for a different filename in the same folder. Keep the file type.
This covers new files, PDF outputs, archives and renames with unambiguous
dependencies. An interrupted read can offer `retry`. Each correction must
pass fresh access and identity checks and a new workflow review. Replies
expire after three minutes and are held only in this session. Say `cancel`
to leave completed work in place. An uncertain write, changed input or
declined operation requires inspection and is never automatically repeated.

A continuation gets its own journal if it writes files. To reverse both
parts, review the continuation first, then use the earlier ID from
`workflow history`. Explicit sequences accept up to 12 steps within the
existing request length limit. Structured model sequences also accept up to 12 validated steps. Folder layouts
are limited to six steps, with up to four files for grouped ZIP workflows.

## Goal-based file organization

Try `ensure School contains notes.txt and essay.docx`. VEYL checks the
permitted workspace and prepares a review based on what exists.

* An existing file with the requested name in School satisfies a presence
  request regardless of contents. VEYL leaves it untouched.
* A unique exact match elsewhere is proposed as a copy, preserving the
  original. Multiple matches require a numbered choice.
* If no exact source exists, choose **blank** explicitly or cancel. A new
  file cannot recover the contents of an unavailable original.
* Missing directories appear before the file actions. If all files are
  present, no workflow needs to run.

Use `goal status` to recheck the last workflow in this session. The final
audit compares file metadata and directory identities against verified
results, checks that consumed paths are absent, and accounts for later
moves or renames. It cannot verify the meaning of document contents.
This check runs on demand and after execution. It does not monitor files
in the background. `clear context` discards the report.

Use `replan goal` after a completed presence request to review missing
items again. A changed file, changed source or revoked permission can
prevent repair. VEYL never replays an uncertain write. The repair workflow
needs its own acceptance and has its own recovery history.

Indirect folder requests may use the local Ollama model to identify the
desired layout. Directory listings are not sent with the request. The
model can propose an outcome, while local code selects supported actions
and applies access checks. Review the actual paths before accepting.

## Testing language understanding locally

Run `python -m veyl.benchmark --reasoning` in the VS Code terminal with Ollama
running. It checks installed small models and the configured baseline. To
compare specific installed tags, use
`python -m veyl.benchmark --reasoning --models qwen2.5:1.5b qwen2.5:3b`.
Nothing is downloaded or executed from the responses. Seven synthetic cases
test layout extraction, a missing destination, ordered references, app order
and refusal. Each case makes one model call. The JSON report includes elapsed
milliseconds, correctness, errors and median latency for correct answers.
These are small smoke tests. Startup and model loading can affect a single run.
Use the separate `--installed` benchmark for single-operation requests.

Optional PowerShell settings for two locally installed models follow.

```powershell
$env:VEYL_FAST_MODEL = "qwen2.5:1.5b"
$env:VEYL_REASONING_MODEL = "qwen2.5:3b"
python -m veyl.main
```

Use `model routing` to see the configured tags. With neither override,
both use VEYL_MODEL. Routing uses local cues such as request length,
references, active selections during fallback and multi-step goals.
It does not send selection data or history to choose a model. Fast local
commands still skip inference. Model choices are manual until you have
measured accuracy and latency on your hardware.

## Keeping a task across restarts

Try the following in VEYL with an existing essay.txt in the workspace.

```text
memory on
ensure School contains essay.txt
accept workflow
remember task school
```

Skip acceptance if everything is already present. In a new session, use
`list tasks` and `recall task school`. VEYL checks current permissions and
plans any missing work for review. A task records the desired folder and
filenames only. Any existing regular file with the desired name satisfies
that presence requirement, even if its contents have changed. No approvals,
file contents, prompts or pending operations are restored. Up to 32 named
tasks can be stored. Use `forget task school` to remove one, or `memory off`
to erase all task and file memory and disable tracking.

When you change a pending transfer with `actually copy it instead` or
`move it instead`, a successful accepted transfer influences the order
of future ambiguous choices. This preference lasts until `clear context`,
memory clearing or exit. VEYL still asks which operation you want.

On Windows, try `open Notepad and Calculator` or
`I need Calculator and Notepad ready for class`. Direct lists use local
parsing. Indirect requests require a matching model proposal. Review the
order before replying `accept apps`. Existing app approvals still apply.
VEYL checks all launch targets again and stops on cancellation or failure.
Earlier apps may stay open. This supports launching two to six named apps,
without typing into their windows or transferring data between them.

## Measuring conversational accuracy

Run the local conversation tests from the project root.

```powershell
python -m unittest discover -s tests -p test_language_replay.py -v
```

These 32 scripted conversations include earlier user-reported failures and
new variants. They use temporary workspaces, temporary access rules, the fast
classifier and the real local file tools. The tests check resulting paths,
blank PDF page counts, referents, cancellation, transfer and undo results,
and permission state. A fallback to Ollama fails a local case. These cases
are regression checks used during development. Their pass rate does not
estimate accuracy on new users' requests.

With Ollama running, compare installed models on 16 separate synthetic
single-turn requests. This evaluates the model interpreter directly, so
local shortcuts cannot inflate the model score.

```powershell
python -m veyl.benchmark --language
```

To pin specific installed models, append `--models qwen2.5:1.5b qwen2.5:3b`.
The JSON includes each phrase, the expected and decoded arguments, failures
and the median time for correct responses. An incomplete request must leave
the missing argument empty. A statement needs an explicit clarification
response. Timeouts and malformed responses count as failures. No proposed
action runs. The separate `--reasoning` suite evaluates multi-step goals.

### Frozen language evaluation

Run `python -m veyl.benchmark --unseen --models qwen2.5:3b` with that tag
installed. The 16 synthetic cases in unseen-v1 cover eight complete requests,
four incomplete requests and four statements. Keep them out of prompts and
training data. A rerun after tuning on failures is a regression check.

`raw_matches` checks the predicted intent and nonempty literal arguments.
`correct` additionally requires VEYL to validate the proposal. Inspect the
reason on rejected matches. The model might have invented supporting
evidence, or a validator might reject a reasonable interpretation.
`unwanted_proposals` counts statements that passed validation as actions.
The benchmark never executes those proposals. Timing includes local inference
and validation, and may include loading the model on the first request.

### Intent and argument verification

For single file requests the local model can return only the action for
copy, move, rename, locate, convert, compress, create_file and create_folder.
VEYL binds literal arguments from the request and checks them against the
operation's schema before review. A missing source or destination prompts
a question. References remain symbolic in the cache. Model proposals using
the current file are checked against session state at review and acceptance.
Other operations still use the full evidence and slot schema. Permissions,
deletion confirmation and the existing execution checks remain in force.

Run `python -m veyl.benchmark --paired --models qwen2.5:3b` for the current
interpreter on paired-v2. The language evaluation workflow runs the previous
interpreter at 9e6af9b and the new one with the same Qwen model and cases.
Compare `intent_matches` and `correct` for the new path. The old raw slot
metric does not credit arguments intentionally omitted by an intent-only
model. The evaluation checks symbolic references without opening user files.
Session tests separately check stale and missing references.

The first classification call now requests a JSON schema containing only
the intent. For operations outside the eight local binders, a second call
is restricted to that operation's arguments and may decline. A different
action is rejected. This requires Ollama structured output support.

The workflow also runs paired-v3, a second 16-case set frozen after the
initial paired-v2 format failure. The two sets are scored separately.
The previous interpreter runs first. Scores measure single-turn interpretation
and validation, excluding execution, application availability and GUI routing.
