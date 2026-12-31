"""Read-only command reference available without an Ollama round trip."""
from .nlu import request_body

TOPICS = {
    "files": (
        "Files and folders (quote names containing spaces):",
        "  create a Word document called report",
        "  create an Excel spreadsheet named budget",
        "  create a folder called Backup",
        "  find report.docx",
        "  show me all PDFs",
        "  copy report.docx to Backup",
        "  move report.docx to Backup",
        "  rename report.docx to final",
        "  ensure School contains notes.txt and essay.docx",
        "  goal status | replan goal  (check results or repair a completed folder goal)",
        "  use the original | use the previous file",
        "  pause | resume | cancel  (pending requests)",
        "  actually move it instead  (during a copy plan)",
        "  change step 2 to copy report.docx into Backup  (before workflow acceptance)",
        "  delete report.docx  (requires typed confirmation; moves to recovery)",
        "Blank types: TXT, PDF, DOCX, XLSX, ZIP or intentional no extension. "
        "Use an exact filename and an approved destination.",
    ),
    "pdf": (
        "PDF (use an existing disposable PDF for editing):",
        "  create a PDF called demo with 3 blank pages",
        "  how many pages are in demo.pdf",
        "  rotate page 2 of demo.pdf by 90 degrees",
        "  remove page 3 from demo.pdf",
        "  extract pages 1 to 2 from demo.pdf save as extract.pdf",
        "Edits save a separate copy by default. Replacing originals requires approval.",
    ),
    "recovery": (
        "Recovery and history:",
        "  history",
        "  recycle bin",
        "  restore <ID>  (type RESTORE)",
        "  undo list",
        "  undo <ID>  (type UNDO)",
        "  workflow history",
        "  retention",
        "Recoverable files are kept for the configured retention period. "
        "Restore cannot overwrite a file. Not every operation supports undo.",
    ),
    "permissions": (
        "Access rules:",
        "  permissions",
        "  allow access to D:/College  (terminal only, type CONFIRM)",
        "  set read-only access to D:/College/Notes  (terminal only)",
        "  restrict your access to D:/College/Finance  (terminal only)",
        "All unapproved paths and protected system locations are denied. "
        "VEYL cannot grant itself permissions.",
    ),
    "apps": (
        "Windows apps:",
        "  open Notepad",
        "  list installed apps",
        "  open Notepad and Calculator (review with accept apps)",
        "  list running windows",
        "  remember window Notepad",
        "  minimize that window",
        "  restore that window",
        "  close Notepad",
        "Only allowlisted or explicitly registered apps are launched. "
        "Window actions are subject to the usual approval and identity checks.",
    ),
    "screen": (
        "Windows screen and accessibility (optional dependencies):",
        "  screen status",
        "  read screen",
        "  read window Notepad",
        "  find Save as on screen",
        "  controls status",
        "  list controls in window Notepad",
        "  find button Save in window Notepad",
        "Each read requires fresh privacy approval. "
        "These are read-only observations; clicking, typing and scrolling are not supported.",
    ),
    "workflows": (
        "Reviewable workflows:",
        "  create a file called draft.txt then rename it to final",
        "  create a folder called Backup then create notes.txt in Backup",
        "  find report then copy it to Backup then rename it to final",
        "  accept workflow  (after reviewing the plan)",
        "  cancel",
        "  workflow history",
        "  rollback last workflow  (review, then confirm rollback)",
        "Steps keep their existing approval and verification rules.",
    ),
    "memory": (
        "Optional verified file memory:",
        "  memory status",
        "  memory on",
        "  ensure School contains essay.txt",
        "  remember task school | list tasks | recall task school | forget task school",
        "  model routing",
        "  remember it as college report",
        "  recall college report",
        "  recall last output",
        "  clear context",
        "  memory off",
        "Persistent file memory is opt-in; turning it off erases saved entries. "
        "It is not general chat memory.",
    ),
}


def _conversions():
    from .conversion import ROUTES
    groups = {}
    for source, target in ROUTES:
        groups.setdefault(source, set()).add(target)
    lines = ["Supported conversions (new copy; source retained):",
             "  convert photo.png to pdf",
             "  convert data.csv to xlsx",
             "  convert notes.txt to docx",
             "  convert report.pdf to txt",
             "Exact supported targets by input extension:"]
    lines.extend(f"  {source}: {', '.join(sorted(targets))}" for source, targets in sorted(groups.items()))
    lines.append("An empty extensionless file can become a blank PDF. "
                 "Unknown nonempty formats and unsupported pairs are refused.")
    return tuple(lines)


def run_help_command(text):
    command = request_body(text).casefold().rstrip(".").strip()
    tabs = ("files", "pdf", "conversion", "recovery", "permissions", "apps", "screen", "workflows", "memory")
    overview = ("VEYL command help — choose a topic:",
                "  semantic status  — check optional local intent suggestions",
                "  help files       — create, find, copy, move, rename and delete",
                "  help pdf         — create, count, rotate and extract pages",
                "  help conversion  — exact supported format pairs",
                "  help recovery    — recycle bin, restoration and undo",
                "  help permissions — approved folders and restrictions",
                "  help apps        — local app and window commands",
                "  help screen      — OCR and accessibility inspection",
                "  help workflows   — reviewed multi-step requests",
                "  help memory      — optional file memory",
                "Use cancel to abandon a pending request. Routine file changes run immediately by default. Deletion and access changes require confirmation.")
    if command in {"help", "commands", "show commands", "list commands",
                   "what can you do", "what commands do you support"}:
        return "\n".join(overview)
    if not command.startswith("help "):
        return None
    topic = command[5:].strip()
    topic = {"file": "files", "convert": "conversion", "conversions": "conversion",
             "permission": "permissions", "app": "apps", "workflow": "workflows",
             "undo": "recovery", "controls": "screen"}.get(topic, topic)
    if topic == "conversion":
        return "\n".join(_conversions())
    if topic in TOPICS:
        return "\n".join(TOPICS[topic])
    return "Unknown help topic. Choose: " + ", ".join(tabs) + ". No action taken."
