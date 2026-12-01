"""Build resume.pdf from resume.txt for every fictional employee in capstone/employees/.

Run again whenever a resume.txt changes:
    python capstone/tools/make_resume_pdfs.py
"""

from pathlib import Path

import pymupdf

EMPLOYEES = Path(__file__).resolve().parents[1] / "employees"
PAGE_W, PAGE_H, MARGIN = 612, 792, 54  # US Letter, 0.75-inch margins


def text_to_pdf(text: str, out: Path) -> None:
    lines = text.splitlines()
    name, body = lines[0], "\n".join(lines[1:])
    box = pymupdf.Rect(MARGIN, MARGIN + 30, PAGE_W - MARGIN, PAGE_H - MARGIN)
    # Courier keeps the resume's column alignment; shrink the font until it fits on one page.
    for size in (9, 8.5, 8, 7.5, 7):
        doc = pymupdf.open()
        page = doc.new_page(width=PAGE_W, height=PAGE_H)
        page.insert_text((MARGIN, MARGIN + 14), name, fontname="hebo", fontsize=16)
        if page.insert_textbox(box, body, fontname="cour", fontsize=size) >= 0:
            break
    else:
        raise RuntimeError(f"{out.parent.name}: resume does not fit on one page")
    doc.set_metadata({"title": f"Resume - {name.title()} (fictional)", "subject": "GBUS 562 course project"})
    doc.save(out)


def main() -> None:
    for txt in sorted(EMPLOYEES.glob("*/resume.txt")):
        pdf = txt.with_suffix(".pdf")
        text_to_pdf(txt.read_text(encoding="utf-8"), pdf)
        print(f"wrote {pdf.relative_to(EMPLOYEES.parent)}")


if __name__ == "__main__":
    main()
