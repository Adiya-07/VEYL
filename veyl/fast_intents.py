"""Small local text classifier, no optional dependencies or network access.

Word/character TF-IDF vectors are built once from curated examples. This is
an intent candidate layer, not an argument parser or execution authority.
"""
from collections import Counter
from math import log, sqrt
import re

# Paraphrases include different grammatical shapes, not just synonyms of
# command verbs. Keep independent evaluation phrases in a separate corpus.
EXAMPLES = {
    "rename": (
        "give the existing file a different title", "I dislike its current filename",
        "change the title of filename to draft", "the document needs renaming",
        "let's call it coursework", "I need the name of filename changed",
        "retitle filename as literal", "use a different filename for that document",
        "correct the filename of that file", "label that existing file differently",
    ),
    "move": (
        "get this file into the other directory", "I want that document in the school folder",
        "place filename into the folder Class", "shift that existing file over to Work",
        "file it under College", "put the document away in the archive",
        "relocate filename into Documents", "this document belongs inside the project directory",
        "take filename to Work", "keep it in a different folder",
    ),
    "copy": (
        "keep a spare of it in the other folder", "leave an identical version in another directory",
        "I need an extra copy of that document", "save a duplicate of filename in Work",
        "clone that file inside School", "I'd like a backup of filename in Projects",
        "make another identical file from this one", "keep another version of it in Class",
        "replicate filename into my project folder", "can I get a second copy of that file",
    ),
    "create_file": (
        "prepare a new blank document for school", "whip up an empty file named literal",
        "I could really use a blank file for my project", "can I have a fresh Word document",
        "generate an empty spreadsheet with a name", "set me up with a fresh text document",
        "produce a document with no content", "give me a blank PDF with the title literal",
        "get a new document ready for me", "I need a fresh file for notes",
    ),
    "create_folder": (
        "I need a separate directory for my work", "prepare an empty folder for this project",
        "could I have a new folder named literal", "set up another directory called literal",
        "give me a separate place to keep my documents", "make a new folder for college files",
        "start a fresh directory for the course", "add a folder with this name",
        "get an empty folder ready", "open up a new directory for my files",
    ),
    "locate": (
        "where did I leave filename", "I am trying to find filename", "track down that file",
        "I can't remember where the document is", "tell me the path to filename",
        "help me find the location of filename", "where can that document be found",
        "look up the location of filename", "find the file on disk", "which directory holds filename",
    ),
    "list": (
        "what files are in the directory", "let me inspect the folder contents",
        "show what's stored in literal", "what does this directory hold",
        "I'd like to see the contents of that folder", "display the items in Class",
        "what documents are inside the Work folder", "show the files under literal",
        "list whatever is inside the project directory", "let me see the folder's entries",
    ),
    "search": (
        "look through the files for documents of this type", "find each file with extension pdf",
        "show all files of type png", "search for documents ending with txt",
    ),
    "delete": (
        "throw away the old document", "dispose of that file", "make this file go away",
        "get rid of the file named filename", "put the unwanted file in recovery",
    ),
    "abstain": (
        "I have a question about the document", "could you explain what this file contains",
        "tell me whether this title sounds good", "this folder looks fine",
        "I need to know what a directory is", "I like the name of filename",
        "how does a copy work", "please give me some advice", "what type is filename",
        "a folder called literal exists", "the file is called literal",
        "I already have a backup of the document", "the file seems to be in Class",
        "please launch the browser", "turn this picture into a JPEG",
        "write the assignment for me", "add a title inside the PDF",
        "what's up bro", "resize this image", "read this PDF to me",
        "why is my file opening slowly", "tell me about this file",
        "I have a new document", "the title of this document is literal",
        "I think the file should stay here", "what's the difference between copy and move",
        "rename seems confusing to me", "I want to learn about creating folders",
        "I will create a file myself", "the document belongs in Work according to this note",
    ),
}

# Shared lexical concepts complement the character and word features.
# These are evidence for classification only; literal extraction sees the
# original input. Multiple concepts may be present in an ambiguous request.
CONCEPTS = {
    "name": "rename renaming renamed retitle title titled filename filenames label labeled labelled",
    "transfer": "move moved moving relocate shift shifted transfer transferred place placed stored stash relocating put",
    "duplicate": "copy copies copied duplicate duplicated duplication clone cloned backup spare replica replicate identical extra",
    "new": "create created creation make making generate produce prepare blank fresh new empty start",
    "file": "file files document documents pdf spreadsheet spreadsheets text word",
    "folder": "folder folders directory directories",
    "find": "find finding locate locating location located track looking search searching",
    "list": "list listing display contents contains contain entries items inside",
    "delete": "delete deleting remove discard dispose trash recycle gone erase throw",
    "question": "what why explain meaning difference think advice question",
}
CONCEPT_BY_WORD = {}
for concept, vocabulary in CONCEPTS.items():
    for word in vocabulary.split():
        CONCEPT_BY_WORD.setdefault(word, []).append(concept)


def features(text):
    words = re.findall(r"[\w]+", text.casefold())
    for word in words:
        yield "w:" + word
        for concept in CONCEPT_BY_WORD.get(word, ()):
            yield "s:" + concept
        padded = " " + word + " "
        for size in (3, 4, 5):
            for offset in range(len(padded) - size + 1):
                yield "c:" + padded[offset:offset + size]
    for a, b in zip(words, words[1:]):
        yield "b:" + a + " " + b


class FastBackend:
    """Sparse, normalized word/character vectors with inverse document frequency."""
    name = "fast"

    def __init__(self, phrases):
        counts = [Counter(features(phrase)) for phrase in phrases]
        df = Counter(key for row in counts for key in row)
        self.idf = {k: 1 + log((1 + len(counts)) / (1 + n)) for k, n in df.items()}
        self.rows = [self.vector(row) for row in counts]

    def vector(self, counts):
        groups = {"w": {}, "b": {}, "c": {}, "s": {}}
        for key, count in counts.items():
            if key in self.idf:
                groups[key[0]][key] = (1 + log(count)) * self.idf[key]
        vector = {}
        for kind, weight in (("w", 1.0), ("b", 0.6), ("c", 0.9), ("s", 1.0)):
            group = groups[kind]
            norm = sqrt(sum(v*v for v in group.values()))
            if norm:
                vector.update({key: val * weight / norm for key, val in group.items()})
        norm = sqrt(sum(v*v for v in vector.values()))
        return {k: v/norm for k, v in vector.items()} if norm else {}

    def similarities(self, phrase):
        vector = self.vector(Counter(features(phrase)))
        return [sum(v * row.get(k, 0.0) for k, v in vector.items()) for row in self.rows]
