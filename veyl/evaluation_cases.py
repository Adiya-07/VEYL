"""Frozen v2 paired evaluation only. Never import into production routing."""

PAIRED_CASES = (
    ('Would you mind making a copy of "Lab Record.pdf" in "Second Year"', "copy",
     {"source": "Lab Record.pdf", "folder": "Second Year"}),
    ("Please retitle outline.docx as Proposal", "rename", {"source": "outline.docx", "name": "Proposal"}),
    ("Would you move that file to Reports", "move", {"source": "that file", "folder": "Reports"}),
    ("Where exactly is my syllabus.pdf", "locate", {"source": "syllabus.pdf"}),
    ("I could use diagram.png as a jpg", "convert", {"source": "diagram.png", "format": "jpg"}),
    ("Is there a way you could shrink pitch.mp4", "compress", {"source": "pitch.mp4"}),
    ("Make me an empty file named readme_v2.txt", "create_file", {"name": "readme_v2.txt"}),
    ('I want a new directory called "Year Two"', "create_folder", {"name": "Year Two"}),
    ("Please leave me a spare of results.csv", "copy", {"source": "results.csv"}),
    ("The name of receipt.pdf needs changing", "rename", {"source": "receipt.pdf"}),
    ("Could you relocate this document", "move", {"source": "this document"}),
    ("I could use a new empty document", "create_file", {}),
    ("I used to move old slides into Storage", None, {}),
    ("We already have a copy of resume.pdf", None, {}),
    ("The new folder has been there for months", None, {}),
    ("I managed to rename summary.txt myself", None, {}),
)
