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

# Separate first-run comparison after the v2 response-format failure.
FINAL_CASES = (
    ('Please duplicate "Project brief.docx" into "Shared Notes"', "copy",
     {"source": "Project brief.docx", "folder": "Shared Notes"}),
    ("Change the name of cover.pdf to Front", "rename", {"source": "cover.pdf", "name": "Front"}),
    ("Please relocate it into Coursework", "move", {"source": "it", "folder": "Coursework"}),
    ("Help me find attendance.xlsx", "locate", {"source": "attendance.xlsx"}),
    ("Can you convert profile.jpg to png", "convert", {"source": "profile.jpg", "format": "png"}),
    ("Please make lesson.mp4 smaller", "compress", {"source": "lesson.mp4"}),
    ("I need a blank file called midterm.txt", "create_file", {"name": "midterm.txt"}),
    ('Set up a new folder named "Lab Work"', "create_folder", {"name": "Lab Work"}),
    ("I want a duplicate of this file", "copy", {"source": "this file"}),
    ("Could you rename index.html for me", "rename", {"source": "index.html"}),
    ("I need to move expenses.csv", "move", {"source": "expenses.csv"}),
    ("Please prepare an empty file", "create_file", {}),
    ("They made a copy of scores.csv", None, {}),
    ("My new folder is full of screenshots", None, {}),
    ("I moved the file by accident", None, {}),
    ("That is the name of my old file", None, {}),
)
