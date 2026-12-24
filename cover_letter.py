"""Turns cover letter text into a PDF, on its own and joined to your resume."""
import re
import unicodedata
from datetime import datetime

from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

PAGE_WIDTH, PAGE_HEIGHT, MARGIN = 612, 792, 72  # US Letter with 1-inch margins
SIZE, LINE = 11, 14.5                           # text size and line spacing

# How wide each Helvetica character is, from space to ~, in thousandths of the text size.
WIDTHS = [
    278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556,
    556, 556, 556, 556, 556, 556, 556, 278, 278, 584, 584, 584, 556, 1015, 667, 667, 722, 722, 667,
    611, 778, 722, 278, 500, 667, 556, 833, 722, 778, 667, 778, 722, 667, 611, 722, 667, 944, 667,
    667, 611, 278, 278, 278, 469, 556, 333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500,
    222, 833, 556, 556, 556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584,
]
OTHER_WIDTHS = {"‘": 222, "’": 222, "“": 333, "”": 333, "•": 350, "—": 1000, "…": 1000, "™": 1000}


def width(text):
    total = 0
    for char in text:
        plain = unicodedata.normalize("NFD", char)[0]  # é is as wide as e
        total += WIDTHS[ord(plain) - 32] if " " <= plain <= "~" else OTHER_WIDTHS.get(char, 556)
    return total * SIZE / 1000


def clean(text):
    """Swap characters the font doesn't have for ones it does, or say which it can't print."""
    text = unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\t", " ")
    for old, new in {"\u00a0": " ", "\u202f": " ", "\u2011": "-", "\u2010": "-", "\u2212": "-"}.items():
        text = text.replace(old, new)
    text = re.sub("[\u200b-\u200d\u2060\ufeff]", "", text)  # invisible characters
    missing = {c for c in text if c != "\n" and (not c.isprintable() or not c.encode("cp1252", "ignore"))}
    if missing:
        raise ValueError(f"These characters can't be printed, so replace them: {' '.join(sorted(missing))}")
    return text.strip()


def wrap(text):
    """Split text into lines that fit the page. Blank lines stay as gaps between paragraphs."""
    room, lines = PAGE_WIDTH - 2 * MARGIN, []
    for paragraph in text.split("\n"):
        line = ""
        for word in paragraph.split():
            while width(word) > room:  # such as a very long link
                cut = next(n for n in range(len(word), 0, -1) if width(word[:n]) <= room)
                lines += [line] if line else []
                lines.append(word[:cut])
                line, word = "", word[cut:]
            if line and width(f"{line} {word}") > room:
                lines.append(line)
                line = word
            else:
                line = f"{line} {word}".strip()
        lines.append(line)
    return lines


def write_line(font, size, y, text):
    data = text.encode("cp1252").replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")
    return b"BT /%s %g Tf %g %g Td (%s) Tj ET\n" % (font, size, MARGIN, y, data)


def make_letter(path, name, contact, body):
    """Write the letter as a PDF and return how many pages it takes."""
    name = clean(name)
    today = datetime.now()
    lines = wrap(clean(contact)) + ["", f"{today:%B} {today.day}, {today.year}", ""] + wrap(clean(body))
    y = PAGE_HEIGHT - MARGIN - 6
    pages = [write_line(b"Bold", 16, y, name)]
    y -= 20
    for line in lines:
        if y < MARGIN:
            pages.append(b"")
            y = PAGE_HEIGHT - MARGIN
        if line:
            pages[-1] += write_line(b"Body", SIZE, y, line)
        y -= LINE

    writer = PdfWriter()
    fonts = DictionaryObject({
        NameObject(f"/{label}"): writer._add_object(DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject(f"/{font}"),
            NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
        }))
        for label, font in (("Body", "Helvetica"), ("Bold", "Helvetica-Bold"))
    })
    for content in pages:
        page = writer.add_blank_page(PAGE_WIDTH, PAGE_HEIGHT)
        stream = DecodedStreamObject()
        stream.set_data(content)
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): fonts})
        page[NameObject("/Contents")] = writer._add_object(stream)
    writer.add_metadata({"/Title": f"{name} - Cover Letter", "/Author": name})
    path.parent.mkdir(parents=True, exist_ok=True)
    writer.write(path)
    return len(pages)


def join(path, *parts):
    """Put several PDFs into one, in order."""
    writer = PdfWriter()
    for part in parts:
        writer.append(PdfReader(part))
    writer.write(path)
