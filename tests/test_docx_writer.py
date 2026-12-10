from docx import Document

from jobhunt.docx_writer import markdown_to_docx

RESUME = """# Jane Doe
jane@example.com | [LinkedIn](https://linkedin.com/in/jane)

## Profile
Data engineer with **8 years** of experience.

## Experience
### Data Engineer | Acme, Amsterdam || 07/2021 - Present
- Built *streaming* pipelines
- **Impact:** cut costs 30%
"""


def test_markdown_renders_without_template(tmp_path):
    out = markdown_to_docx(RESUME, tmp_path / "sub" / "cv.docx", None)
    assert out.exists()
    texts = [p.text for p in Document(out).paragraphs]
    joined = "\n".join(texts)
    assert "Jane Doe" in joined
    assert "Profile" in joined
    assert "Data Engineer | Acme, Amsterdam\t07/2021 - Present" in joined
    assert "Built streaming pipelines" in joined  # markdown markers removed
    assert "**" not in joined


def test_markdown_renders_with_docx_template(tmp_path):
    template = markdown_to_docx(RESUME, tmp_path / "base.docx", None)
    out = markdown_to_docx(RESUME.replace("Jane", "John"), tmp_path / "tailored.docx", template)
    assert "John Doe" in "\n".join(p.text for p in Document(out).paragraphs)


def test_name_is_bold(tmp_path):
    out = markdown_to_docx(RESUME, tmp_path / "cv.docx", None)
    name = next(p for p in Document(out).paragraphs if p.text == "Jane Doe")
    assert all(r.bold for r in name.runs if r.text.strip())
