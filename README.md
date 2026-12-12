# VEYL — Local AI File Assistant

Phase 2.1 | Basic PDF engine (development)

Latest published release: [v0.1.0 — Foundation Release](https://github.com/Adiya-07/VEYL/releases/tag/v0.1.0)

VEYL is a local, natural-language computer assistant. Its first milestone focuses on filesystem control: the user describes an operation in ordinary language, and VEYL resolves the request into a restricted Python action.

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
- Persistent access rules, protected paths and explicit write confirmations.
- Deterministic fast path for simple requests and structured local AI inference for informal language.
- One verified file reference or a bounded selection of up to 100 search results in session memory.
- File location queries and undo of supported file operations.

## Setup

Install Python 3.10+ and [Ollama](https://ollama.com/download), then run:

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

Informal requests are interpreted by the local model. Exact commands may run entirely in Python. The CLI reports elapsed time, which may include user confirmation and model loading.

Explicit empty-file creation in an existing named folder can use `create test.txt in backup`, or `yo create test.txt in nexus_test folder` when that is the configured workspace. The deterministic parser accepts the current workspace name, a simple direct child name, or an absolute folder path (quote spaces). It does not search for or guess folders. Shorthand creation requires a filename with an extension; extensionless files require explicit wording such as `create a file called notes in backup`. The common executor still validates the target and requests confirmation.

## Multi-file session selection (Phase 2 foundation)

Use `find all .pdf files` (including the dot before the extension) to search the configured workspace recursively, or use the existing explicit-path search. Then use `show those files` and `how many files` to inspect the selection. A search replaces the previous active reference and implicit undo pointer, but does not delete persistent undo records. A single search match may be referred to as "it"; multiple matches require an explicit filename for single-file operations. Directory listing preserves the selection; a subsequent write attempt or `forget that` clears it.

Selections are in-memory and all-or-nothing (maximum 100 files), with fresh permission and file metadata checks before resolution. This is not a content hash, a filesystem lock or authorization for future bulk edits. Bulk mutations are not implemented.

## Safe transformation foundation (internal)

`editing.transform_file` stages a private working copy next to the approved destination, calls a trusted Python transformation and format validator, then publishes a new output without overwriting. It rechecks policy and input/output fingerprints before publication. The original is not passed to the editor. Temporary files are cleaned on ordinary failure or cancellation; abrupt process termination may leave staging directories. This helper is not yet a CLI command or GUI, does not register new tools, and requires the calling tool to obtain confirmation through the shared executor. It supports one input and one new output; multi-output transactions, persistent editor undo and crash recovery are future work. It is application-level protection, not a filesystem lock or OS sandbox.

## Shared frontend execution foundation (internal)

The terminal and future graphical workspaces use `executor.execute_tool_call`. Trusted UI code may provide a `request_user` callback receiving an immutable `ConfirmationRequest` (action, risk tier, canonical plan, warning and prompt). It must return actual user-entered approval text or None when cancelled. The backend still enforces approval tokens, rejects blocked tools, validates arguments, rechecks permissions after approval, and records outcomes. No UI-specific code or new tool is installed. Registered tool calls are serialized per process using a non-blocking lock; overlapping calls are refused. This does not serialize direct recovery/permission/undo commands, other processes or session state, and does not replace the future shared editor controller.

## Basic PDF commands

Use a disposable, unencrypted PDF in the approved workspace:

- `yo how many pages are in report.pdf`
- `rotate page 2 of report.pdf by 90 degrees`
- `remove page 3 from report.pdf`
- `extract pages 1 to 4 from report.pdf save as extract.pdf`

Page numbers are one-based; ranges are inclusive; rotation is clockwise. Outputs default to sibling files with _rotated, _removed or _extracted suffixes. A bare explicit output name resolves in the workspace. Edits require approval and never overwrite. Successful exports become the active file reference (`it`).

The first pypdf engine limits files to 100 MiB and 10000 pages, not resource isolation. Encrypted PDFs and PDFs with AcroForm or Perms entries are refused for editing. Page-level exports may lose document-level metadata, bookmarks, attachments and signatures. Validation checks page count, dimensions and rotation, not rendering fidelity. No editing undo journal, GUI, batch editing or arbitrary PDF-language inference yet. Use trusted disposable PDFs.

## Access control

The default workspace is ~/veyl_test for fresh installations; upgraded installations may retain ~/nexus_test. The CLI displays the active workspace. All other paths are denied unless explicitly approved.

Direct permission commands:

- `permissions`
- `Allow access to D:/College`
- `Restrict your access to D:/College/Finance`
- `Set read-only access to D:/College/Notes`
- `Remove restriction for D:/College/Finance`

Changes require typing CONFIRM. Blocked and read-only rules override more permissive rules. The model cannot change permissions. Protected system locations, application state and the source repository are excluded. Links, junctions and hard-linked files are refused.

Read-only operations run automatically. Forward writes require y/N confirmation; deletion requires typing delete_file. Destinations are checked again after confirmation. Copy, move and rename use no-replace publication; cross-volume moves are refused.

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
| session.py | Verified short-term file context |
| validation.py, path_policy.py | Argument and filesystem authorization |
| permissions.py, permission_commands.py | Risk tiers and direct user permission management |
| executor.py, tools.py, registry.py | Shared execution, frontend approval adapter and explicitly grouped whitelisted operations |
| editing.py, publication.py | Staged non-destructive transformation and no-replace output publication |
| recovery.py, undo.py | Recycle bin and reversal journal |
| state.py | Installation compatibility and state paths |

## Verification

```bash
python -m unittest discover -s tests -v
```

The Windows release-candidate run completed 82 tests in 5.581 seconds: 81 passed, one skipped (symlink creation unavailable in the test environment). Manual Windows checks also demonstrated informal Qwen requests, contextual file operations and undo. The Phase 2.0 development suite subsequently completed a 136-test run successfully on Windows, as reported by the project maintainer; final parser regression checks are additional. These results do not establish complete security or universal model accuracy.

## Known limitations

- Application-level protection, not an operating-system sandbox. Concurrent filesystem changes can still race validation. Use a dedicated workspace, avoid broad sensitive grants and keep independent backups.
- Local model interpretation is imperfect; the current semantic route handles one operation per request, not general multi-step planning.
- Fingerprinting large files adds overhead. The journal is not a transactional filesystem. An interrupted operation may require manual recovery.
- Cross-volume move and recovery are unsupported. Session awareness and file selections are intentionally bounded; long-term memory is not implemented.
- History logging is best-effort and reports failures; direct commands do not all use the shared executor.

## Roadmap

- Phase 1: filesystem control.
- Phase 1.5: hybrid routing, reliability, recovery, short-term context and performance.
- Phase 2: file transformation (PDF, conversion/compression, image, media) with on-demand interactive editing; no content generation.
- Phase 3: application control.
- Phase 4: screen understanding and memory.
- Phase 5: voice and proactive assistance.
- Long-term goal: a local AI-native desktop interaction layer.

Never extend the tool registry with unrestricted shell commands or bypass the shared authorization layer.

## Merge PDFs on Windows

Double-click **Merge PDFs.cmd** or drop PDF files onto the launcher. Choose files from a folder VEYL has permission to read (the default is the veyl_test folder in your user folder). Select a document to preview its pages, use Move up or Move down, then choose **Save merged copy**. Confirm the displayed order and a new filename in a writable folder. The window can open the finished PDF.

The window uses Python with Tk and the project dependencies. Page previews use Poppler's pdftoppm on PATH. Launch directly with `python -m veyl.merge_window`. This workflow runs locally without Ollama.

## VEYL on Windows

Open **VEYL.cmd** for one window with file commands, PDF tools, Photos to PDF, and Resize Image. The command box supports the direct command parser. Try:

- `find all .pdf files` then `merge those PDFs`.
- `rotate all pages of report.pdf by 90 degrees`.
- `remove pages 2 and 4 from report.pdf`.
- `extract pages 1, 3 and 7-10 from report.pdf`.
- `rearrange pages of report.pdf in order 3, 1, 2`.
- `split report.pdf after page 2`.
- `compress report.pdf` to compare sizes and save a smaller lossless copy when possible.

The PDF commands confirm changes and export copies. Images use PNG or JPEG. Photos to PDF keeps the displayed order, with one photo per page. Resize Image keeps the aspect ratio. The window runs locally with Python and the project dependencies. PDF previews use Poppler's pdftoppm.
