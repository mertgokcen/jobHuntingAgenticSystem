"""Render agent-written Markdown into .docx, reusing the styling of a base resume as the template.

The template's fonts, margins, bullet numbering and tab stops are kept; its body is replaced.
"""

from __future__ import annotations

import copy
import re
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt
from docx.text.paragraph import Paragraph

FORMAT_RULES = """Document format (Markdown that is converted to Word using the base resume's styling):
- Line 1: `# Full Name`. The following lines up to the first blank line are contact lines, centered.
  Use [LinkedIn](https://...) style links for URLs.
- `## Heading` starts a section (Profile, Skills, Experience, Education, ...).
- `### Role | Company, City || 07/2021 - 07/2022` is an entry line. The text before the first ` | ` is bold,
  and the text after ` || ` is right-aligned (use it for dates). Keep the part before ` || ` under about
  70 characters so the dates stay on the same line.
- `- ` starts a bullet. `**Label:** text` gives a bold lead-in. Inline **bold**, *italic* and [text](url) work.
- Any other line is a normal paragraph. Do not use tables, images, code blocks or horizontal rules."""

_INLINE = re.compile(r"(\*\*[^*]+\*\*|\*[^*\s][^*]*\*|\[[^\]]+\]\([^)\s]+\))")
_STRIP_RPR = ("w:b", "w:bCs", "w:i", "w:iCs", "w:sz", "w:szCs", "w:u", "w:color", "w:rStyle")


class DocxRenderer:
    def __init__(self, template: Path | None):
        self.bullet_pPr = self.entry_pPr = self.base_rPr = None
        self.heading_pPr = self.heading_spacer_pPr = None
        if template and template.suffix.lower() == ".docx" and template.exists():
            self.doc = Document(template)
            self._harvest_template()
            body = self.doc.element.body
            for child in list(body):
                if child.tag != qn("w:sectPr"):
                    body.remove(child)
        else:
            self.doc = Document()
            normal = self.doc.styles["Normal"]
            normal.font.name, normal.font.size = "Times New Roman", Pt(11)
        self._spacer_pending = False
        self._sections_seen = 0

    # ---- template introspection ----
    def _harvest_template(self) -> None:
        paras = self.doc.paragraphs
        for i, p in enumerate(paras):
            pPr = p._p.pPr
            runs = [r for r in p.runs if r.text.strip()]
            is_heading = (
                runs
                and all(r.bold for r in runs)
                and runs[0].font.size
                and runs[0].font.size.pt >= 12.5
                and p.alignment is None
                and len(p.text) < 40
            )
            if is_heading and i > 2:  # skip the name line
                if self.heading_pPr is None and pPr is not None:
                    self.heading_pPr = copy.deepcopy(pPr)
                elif self.heading_spacer_pPr is None and i > 0 and not paras[i - 1].text.strip():
                    prev = paras[i - 1]._p.pPr  # blank line before a later heading (often carries a rule)
                    if prev is not None:
                        self.heading_spacer_pPr = copy.deepcopy(prev)
            has_num = pPr is not None and pPr.find(qn("w:numPr")) is not None
            if has_num and p.text.strip() and self.bullet_pPr is None:
                self.bullet_pPr = copy.deepcopy(pPr)
            elif (
                "\t" in p.text
                and not has_num
                and pPr is not None
                and pPr.find(qn("w:tabs")) is not None
                and self.entry_pPr is None
            ):
                self.entry_pPr = copy.deepcopy(pPr)
            if self.base_rPr is None:
                for r in p.runs:
                    if r.text.strip() and r._r.rPr is not None and not r.bold:
                        self.base_rPr = copy.deepcopy(r._r.rPr)
                        break
        if self.base_rPr is not None:
            for tag in _STRIP_RPR:
                for el in self.base_rPr.findall(qn(tag)):
                    self.base_rPr.remove(el)

    # ---- low-level helpers ----
    def _para(self, pPr=None) -> Paragraph:
        p = self.doc.add_paragraph()
        if pPr is not None:
            p._p.insert(0, copy.deepcopy(pPr))
        return p

    def _rPr(self, bold=False, italic=False, size=None, link=False):
        rPr = copy.deepcopy(self.base_rPr) if self.base_rPr is not None else OxmlElement("w:rPr")

        def add(tag, val=None):
            el = OxmlElement(tag)
            if val is not None:
                el.set(qn("w:val"), val)
            rPr.append(el)

        if bold:
            add("w:b")
        if italic:
            add("w:i")
        if link:
            add("w:color", "0563C1")
            add("w:u", "single")
        if size:
            add("w:sz", str(int(size * 2)))
        return rPr

    def _run(self, p: Paragraph, text: str, **fmt) -> None:
        r = p.add_run(text)
        r._r.insert(0, self._rPr(**fmt))

    def _link(self, p: Paragraph, text: str, url: str, size=None) -> None:
        r_id = p.part.relate_to(url, RT.HYPERLINK, is_external=True)
        h = OxmlElement("w:hyperlink")
        h.set(qn("r:id"), r_id)
        r = OxmlElement("w:r")
        r.append(self._rPr(link=True, size=size))
        t = OxmlElement("w:t")
        t.text = text
        t.set(qn("xml:space"), "preserve")
        r.append(t)
        h.append(r)
        p._p.append(h)

    def _inline(self, p: Paragraph, text: str, bold=False, size=None) -> None:
        for tok in _INLINE.split(text):
            if not tok:
                continue
            if tok.startswith("**") and tok.endswith("**"):
                self._run(p, tok[2:-2], bold=True, size=size)
            elif tok.startswith("[") and "](" in tok:
                label, url = tok[1:].split("](", 1)
                self._link(p, label, url[:-1], size=size)
            elif tok.startswith("*") and tok.endswith("*") and len(tok) > 2:
                self._run(p, tok[1:-1], italic=True, bold=bold, size=size)
            else:
                self._run(p, tok, bold=bold, size=size)

    def _spacer(self) -> None:
        self._para()

    # ---- block renderers ----
    def render(self, markdown: str) -> None:
        lines = markdown.replace("\r\n", "\n").split("\n")
        i, n = 0, len(lines)
        started = False
        while i < n:
            line = lines[i].rstrip()
            s = line.strip()
            i += 1
            if not s or re.fullmatch(r"[-*_]{3,}", s):
                if started:
                    self._spacer_pending = True
                continue
            if s.startswith("# "):  # name + contact block
                p = self._para()
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                self._inline(p, s[2:].strip(), bold=True, size=14)
                while i < n and lines[i].strip() and not lines[i].lstrip().startswith("#"):
                    c = self._para()
                    c.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    self._inline(c, lines[i].strip())
                    i += 1
                started = True
                self._spacer_pending = True
                continue
            if s.startswith("## "):
                if started and self._sections_seen:
                    self._para(self.heading_spacer_pPr)
                self._sections_seen += 1
                p = self._para(self.heading_pPr)
                self._inline(p, s[3:].strip(), bold=True, size=13)
                self._spacer_pending = False
            elif s.startswith("### "):
                if self._spacer_pending and started:
                    self._spacer()
                self._entry(s[4:].strip())
                self._spacer_pending = False
            elif re.match(r"^[-*•]\s+", s):
                p = self._para(self.bullet_pPr)
                if self.bullet_pPr is None:
                    p.style = (
                        self.doc.styles["List Bullet"]
                        if "List Bullet" in [st.name for st in self.doc.styles]
                        else p.style
                    )
                self._inline(p, re.sub(r"^[-*•]\s+", "", s))
                self._spacer_pending = False
            else:
                if self._spacer_pending and started:
                    self._spacer()
                p = self._para()
                self._inline(p, s)
                self._spacer_pending = False
            started = True

    def _entry(self, text: str) -> None:
        left, _, right = text.partition(" || ")
        p = self._para(self.entry_pPr)
        if self.entry_pPr is None:
            sec = self.doc.sections[0]
            p.paragraph_format.tab_stops.add_tab_stop(
                sec.page_width - sec.left_margin - sec.right_margin, WD_TAB_ALIGNMENT.RIGHT
            )
        role, sep, rest = left.partition(" | ")
        self._inline(p, role.strip(), bold=True)
        if sep:
            self._inline(p, " | " + rest.strip())
        if right.strip():
            self._run(p, "\t" + right.strip())

    def save(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.doc.save(path)
        return path


def markdown_to_docx(markdown: str, out_path: Path, template: Path | None) -> Path:
    r = DocxRenderer(template)
    r.render(markdown)
    return r.save(out_path)
