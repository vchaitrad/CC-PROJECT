#!/usr/bin/env python3
"""Generate the RFDS Final Research Report DOCX from the Markdown source.

Produces a professionally formatted document with:
- Title page
- Table of contents field (updatable in Word)
- Page numbers in footer
- Styled headings, tables (including markdown tables), and captions
"""

import csv
import re
from pathlib import Path
from docx import Document
from docx.shared import Pt, Inches, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml.ns import qn
from docx.oxml import OxmlElement


def add_page_number(paragraph):
    run = paragraph.add_run()
    fldChar1 = OxmlElement('w:fldChar')
    fldChar1.set(qn('w:fldCharType'), 'begin')
    instrText = OxmlElement('w:instrText')
    instrText.set(qn('xml:space'), 'preserve')
    instrText.text = 'PAGE'
    fldChar2 = OxmlElement('w:fldChar')
    fldChar2.set(qn('w:fldCharType'), 'end')
    run._r.append(fldChar1)
    run._r.append(instrText)
    run._r.append(fldChar2)


def add_toc(paragraph):
    run = paragraph.add_run()
    fldChar1 = OxmlElement('w:fldChar')
    fldChar1.set(qn('w:fldCharType'), 'begin')
    instrText = OxmlElement('w:instrText')
    instrText.set(qn('xml:space'), 'preserve')
    instrText.text = 'TOC \\o "1-3" \\h \\z \\u'
    fldChar2 = OxmlElement('w:fldChar')
    fldChar2.set(qn('w:fldCharType'), 'separate')
    t = OxmlElement('w:t')
    t.text = "Right-click and select 'Update Field' to generate the table of contents."
    fldChar3 = OxmlElement('w:fldChar')
    fldChar3.set(qn('w:fldCharType'), 'end')
    run._r.append(fldChar1)
    run._r.append(instrText)
    run._r.append(fldChar2)
    br = OxmlElement('w:br')
    run._r.append(br)
    run._r.append(t)
    run._r.append(fldChar3)


def set_cell_background(cell, color_hex):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement('w:shd')
    shd.set(qn('w:val'), 'clear')
    shd.set(qn('w:color'), 'auto')
    shd.set(qn('w:fill'), color_hex)
    tcPr.append(shd)


def add_table_from_csv(doc, csv_path, caption, header_bg='1F4E79'):
    import csv as csvmod
    with open(csv_path, newline='', encoding='utf-8') as f:
        rows = list(csvmod.reader(f))
    if not rows:
        return
    table = doc.add_table(rows=len(rows), cols=len(rows[0]))
    table.style = 'Table Grid'
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    for i, row in enumerate(rows):
        for j, val in enumerate(row):
            cell = table.cell(i, j)
            cell.text = val
            if i == 0:
                set_cell_background(cell, header_bg)
                for p in cell.paragraphs:
                    for r in p.runs:
                        r.font.bold = True
                        r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
                        r.font.size = Pt(9)
    cap = doc.add_paragraph()
    cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = cap.add_run(caption)
    run.font.bold = True
    run.font.size = Pt(10)
    run.font.color.rgb = RGBColor(0x1F, 0x4E, 0x79)
    doc.add_paragraph()


def add_markdown_table(doc, lines, start_idx, caption):
    """Parse a markdown table starting at start_idx and add it to doc."""
    # Collect table rows
    table_lines = []
    idx = start_idx
    while idx < len(lines) and lines[idx].strip().startswith('|'):
        table_lines.append(lines[idx].strip())
        idx += 1

    if not table_lines:
        return start_idx

    # Parse rows
    parsed = []
    for tl in table_lines:
        cells = [c.strip() for c in tl.strip('|').split('|')]
        # Skip separator row (contains only dashes, colons, spaces)
        if all(set(c) <= set('-: ') and c.replace(':', '').replace('-', '').strip() == '' for c in cells):
            continue
        parsed.append(cells)

    if not parsed:
        return start_idx

    ncols = len(parsed[0])
    # Normalize column counts
    for row in parsed:
        while len(row) < ncols:
            row.append('')
        row[:] = row[:ncols]

    table = doc.add_table(rows=len(parsed), cols=ncols)
    table.style = 'Table Grid'
    table.alignment = WD_TABLE_ALIGNMENT.CENTER

    for i, row in enumerate(parsed):
        for j, val in enumerate(row):
            cell = table.cell(i, j)
            cell.text = val
            if i == 0:
                set_cell_background(cell, '1F4E79')
                for p in cell.paragraphs:
                    for r in p.runs:
                        r.font.bold = True
                        r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
                        r.font.size = Pt(9)

    # Caption
    if caption:
        cap = doc.add_paragraph()
        cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = cap.add_run(caption)
        run.font.bold = True
        run.font.size = Pt(10)
        run.font.color.rgb = RGBColor(0x1F, 0x4E, 0x79)
    doc.add_paragraph()

    return idx


def add_rich_paragraph(doc, text):
    """Add a paragraph with **bold** markdown support."""
    parts = re.split(r'(\*\*.*?\*\*)', text)
    p = doc.add_paragraph()
    for part in parts:
        if part.startswith('**') and part.endswith('**') and len(part) > 4:
            run = p.add_run(part[2:-2])
            run.font.bold = True
        else:
            run = p.add_run(part)
    return p


def main():
    doc = Document()

    # Base style
    style = doc.styles['Normal']
    style.font.name = 'Calibri'
    style.font.size = Pt(11)

    # Heading styles
    for level, size in [(1, 16), (2, 14), (3, 12)]:
        h = doc.styles[f'Heading {level}']
        h.font.name = 'Calibri'
        h.font.size = Pt(size)
        h.font.color.rgb = RGBColor(0x1F, 0x4E, 0x79)
        h.font.bold = True

    # ===== TITLE PAGE =====
    for _ in range(4):
        doc.add_paragraph()

    title = doc.add_paragraph()
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = title.add_run('Risk-Aware and Fair Deadline-Constrained Scheduling of\nMulti-Tenant Batch Workloads in Kubernetes Clusters (RFDS)')
    run.font.size = Pt(20)
    run.font.bold = True
    run.font.color.rgb = RGBColor(0x1F, 0x4E, 0x79)

    doc.add_paragraph()

    subtitle = doc.add_paragraph()
    subtitle.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = subtitle.add_run('A Research Prototype Implementation and Evaluation')
    run.font.size = Pt(14)
    run.font.color.rgb = RGBColor(0x40, 0x40, 0x40)

    doc.add_paragraph()
    doc.add_paragraph()

    info = [
        ('Authors:', 'Chaitra (01FE25BCI706), Abhijit (01FE25BCI709), Sagar (01FE25BCI712), Ishani (01fe22bci009)'),
        ('Institution:', 'School of Computer Science and Artificial Intelligence Engineering, KLE Technological University, Hubballi'),
        ('Guide:', '[Guide name]'),
        ('Date:', 'December 2026'),
        ('Repository:', '~/rfds-dev (Ubuntu/WSL 24.04)'),
        ('Cluster:', 'kind v0.33.0, kindest/node v1.37.0, 1 control-plane + 3 workers, Kubernetes v1.37.0'),
    ]
    for label, value in info:
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r1 = p.add_run(label + ' ')
        r1.font.bold = True
        r1.font.size = Pt(11)
        r2 = p.add_run(value)
        r2.font.size = Pt(11)

    doc.add_page_break()

    # ===== TABLE OF CONTENTS =====
    doc.add_heading('Table of Contents', level=1)
    toc_para = doc.add_paragraph()
    add_toc(toc_para)

    doc.add_page_break()

    # ===== READ MARKDOWN AND CONVERT =====
    md_path = Path('/home/chaitra/rfds-dev/reports/RFDS_Final_Research_Report.md')
    with open(md_path, encoding='utf-8') as f:
        md_lines = f.readlines()

    i = 0
    while i < len(md_lines):
        line = md_lines[i].rstrip('\n')
        stripped = line.strip()

        # Skip horizontal rules
        if stripped == '---':
            i += 1
            continue

        # Skip HTML comments
        if stripped.startswith('<!--'):
            i += 1
            continue

        # Skip the main title (already on title page)
        if stripped.startswith('# RFDS Final Research Report'):
            i += 1
            continue

        # Skip title-page info lines (already on title page)
        if stripped.startswith('**Authors:**') or stripped.startswith('**Institution:**') or \
           stripped.startswith('**Guide:**') or stripped.startswith('**Date:**') or \
           stripped.startswith('**Repository:**') or stripped.startswith('**Cluster:**'):
            i += 1
            continue

        # Headings
        if stripped.startswith('## '):
            doc.add_heading(stripped[3:], level=1)
            i += 1
            continue
        elif stripped.startswith('### '):
            doc.add_heading(stripped[4:], level=2)
            i += 1
            continue
        elif stripped.startswith('#### '):
            doc.add_heading(stripped[5:], level=3)
            i += 1
            continue
        elif stripped.startswith('##### '):
            doc.add_heading(stripped[6:], level=3)
            i += 1
            continue

        # Markdown tables
        if stripped.startswith('|') and stripped.endswith('|'):
            # Determine caption from preceding context
            caption = None
            # Look ahead for common table captions
            if 'Policy' in stripped and 'Met' in stripped:
                caption = 'Table: Policy comparison (from markdown)'
            i = add_markdown_table(doc, md_lines, i, caption)
            continue

        # Regular paragraph or blank line
        if stripped:
            add_rich_paragraph(doc, stripped)
        else:
            doc.add_paragraph()

        i += 1

    # ===== APPENDIX: CSV TABLES =====
    doc.add_page_break()
    doc.add_heading('Appendix: Result Tables from CSV Files', level=1)

    tables_to_add = [
        ('results/statistical_tests.csv', 'Table A-1: Part A five-seed results (results/statistical_tests.csv)'),
        ('results/statistical_tests_10seeds_policy_summary.csv', 'Table A-2: Task 5 ten-seed simulation policy summary'),
        ('results/statistical_tests_10seeds_tests.csv', 'Table A-3: Task 5 statistical tests (RFDS vs baseline)'),
        ('results/trace_replay_reconstruction.csv', 'Table A-4: 102-job trace-replay reconstruction'),
        ('results/conformal_calibration.csv', 'Table A-5: Conformal calibration coverage'),
        ('results/ablation_cpu_mem_comparison.csv', 'Table A-6: Task 3 CPU-only vs CPU+memory ablation comparison'),
        ('results/ablation_admission_comparison.csv', 'Table A-7: Task 4 admission-control ablation comparison'),
    ]

    root = Path('/home/chaitra/rfds-dev')
    for csv_rel, caption in tables_to_add:
        csv_path = root / csv_rel
        if csv_path.exists():
            add_table_from_csv(doc, csv_path, caption)
        else:
            p = doc.add_paragraph(f'(Table not found: {csv_rel})')
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER

    # ===== FOOTER WITH PAGE NUMBERS =====
    section = doc.sections[0]
    footer = section.footer
    footer_para = footer.paragraphs[0]
    footer_para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = footer_para.add_run('RFDS Final Research Report — Page ')
    run.font.size = Pt(8)
    run.font.color.rgb = RGBColor(0x80, 0x80, 0x80)
    add_page_number(footer_para)

    out_path = '/home/chaitra/rfds-dev/reports/RFDS_Final_Research_Report.docx'
    doc.save(out_path)
    print(f'Saved: {out_path}')


if __name__ == '__main__':
    main()
