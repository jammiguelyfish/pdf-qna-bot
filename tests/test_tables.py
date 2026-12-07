"""Ruled tables are read cell by cell, each row as one self-describing line."""
import pytest

pytest.importorskip("pypdf")
pytest.importorskip("pdfplumber")

from ingestion import _table_lines, chunk_pdf, read_pages, table_pages  # noqa: E402

PAGE_W, PAGE_H = 1000, 792
COL_W, ROW_H, LEFT = 110, 24, 40


def _escape(text):
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _page_stream(items):
    """Draw ``items`` top to bottom: a str is a line of prose, a list a ruled table."""
    ops, y = [], PAGE_H - 60
    for item in items:
        if isinstance(item, str):
            ops.append(f"BT /F1 11 Tf {LEFT} {y} Td ({_escape(item)}) Tj ET")
            y -= 30
            continue
        rows, cols = len(item), len(item[0])
        # wide enough for the longest cell (Helvetica 9pt is under 5pt a character)
        widths = [max(COL_W, 5 * max(len(row[c]) for row in item) + 8) for c in range(cols)]
        xs = [LEFT + sum(widths[:c]) for c in range(cols + 1)]
        top, right = y + 14, xs[-1]
        bottom = top - rows * ROW_H
        for r in range(rows + 1):
            ops.append(f"{LEFT} {top - r * ROW_H} m {right} {top - r * ROW_H} l S")
        for x in xs:
            ops.append(f"{x} {top} m {x} {bottom} l S")
        for r, row in enumerate(item):
            for c, cell in enumerate(row):
                if cell:
                    x, ty = xs[c] + 4, top - (r + 1) * ROW_H + 8
                    ops.append(f"BT /F1 9 Tf {x} {ty} Td ({_escape(cell)}) Tj ET")
        y = bottom - 30
    return "\n".join(ops).encode("latin-1")


def make_pdf(path, pages):
    """Write a minimal PDF (Helvetica text and stroked lines) with correct xref offsets."""
    n = len(pages)
    font_id, first_page = 3, 4  # 1 catalog, 2 pages, 3 font, then (page, contents) pairs
    objects = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: b"<< /Type /Pages /Kids [" + b" ".join(
            f"{first_page + 2 * i} 0 R".encode() for i in range(n)) + f"] /Count {n} >>".encode(),
        font_id: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    }
    for i, items in enumerate(pages):
        page_id, content_id = first_page + 2 * i, first_page + 2 * i + 1
        stream = _page_stream(items)
        objects[page_id] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_W} {PAGE_H}] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {content_id} 0 R >>"
        ).encode()
        objects[content_id] = f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream"
    out, offsets = bytearray(b"%PDF-1.4\n"), {}
    for oid in sorted(objects):
        offsets[oid] = len(out)
        out += f"{oid} 0 obj\n".encode() + objects[oid] + b"\nendobj\n"
    xref = len(out)
    size = max(objects) + 1
    out += f"xref\n0 {size}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offsets[i]:010d} 00000 n \n".encode() for i in range(1, size))
    out += f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(bytes(out))
    return path


HEADER = ["Staff", "Monday", "Tuesday", "Wednesday"]


@pytest.fixture
def schedule(tmp_path):
    page1 = [
        "Weekly Shift Schedule",
        [HEADER, ["COOKS", "", "", ""],
         ["Elena", "3 PM - 11 PM", "3 PM - 11 PM", "OFF"],
         ["Marcus", "OFF", "3 PM - 11 PM", "3 PM - 11 PM"]],
        "Week 2 starts here",
        [HEADER, ["JANITORS", "", "", ""], ["Arthur", "6 PM - 2 AM", "OFF", "OFF"]],
    ]
    page2 = [
        [HEADER, ["Rosa", "OFF", "6 PM - 2 AM", "6 PM - 2 AM"]],  # continues JANITORS
        "Swaps need manager approval.",
    ]
    page3 = ["Just a paragraph, no table on this page."]
    return make_pdf(tmp_path / "schedule.pdf", [page1, page2, page3])


def test_each_row_is_written_with_its_column_headers_and_section(schedule):
    text = read_pages(schedule)[0].page_content
    assert "Staff: Elena | Section: COOKS | Monday: 3 PM - 11 PM | Tuesday: 3 PM - 11 PM | Wednesday: OFF" in text
    assert "Staff: Marcus | Section: COOKS | Monday: OFF" in text
    assert "Staff: Arthur | Section: JANITORS" in text
    assert "\nCOOKS\n" not in text, "a section heading row is folded into its rows"


def test_prose_keeps_its_place_around_the_tables(schedule):
    text = read_pages(schedule)[0].page_content
    order = [text.index(s) for s in ("Weekly Shift Schedule", "Staff: Elena", "Week 2 starts here", "Staff: Arthur")]
    assert order == sorted(order)


def test_a_table_continued_on_the_next_page_keeps_its_section(schedule):
    text = read_pages(schedule)[1].page_content
    assert "Staff: Rosa | Section: JANITORS | Monday: OFF | Tuesday: 6 PM - 2 AM" in text
    assert text.index("Staff: Rosa") < text.index("Swaps need manager approval.")


def test_a_page_without_tables_keeps_the_plain_text(schedule):
    pages = read_pages(schedule)
    assert [p.metadata["page"] for p in pages] == [0, 1, 2]
    assert pages[2].page_content.strip() == "Just a paragraph, no table on this page."
    assert table_pages(schedule, 3)[2] == ""


def test_rows_are_not_split_across_chunks(schedule):
    for chunk in chunk_pdf(schedule):
        for line in chunk.page_content.splitlines():
            if line.startswith("Staff: "):
                assert line.count("|") == 4, line


def test_table_extraction_failure_falls_back_to_plain_text(schedule, monkeypatch):
    import pdfplumber

    def broken(*args, **kwargs):
        raise RuntimeError("parser crashed")

    monkeypatch.setattr(pdfplumber, "open", broken)
    text = read_pages(schedule)[0].page_content
    assert "Elena" in text and "Staff: Elena" not in text


def test_a_table_of_paragraphs_is_left_as_plain_text(tmp_path):
    long = "Morning: temple visit, then a long walk through the old town and its market " * 2
    pdf = make_pdf(tmp_path / "itinerary.pdf", [[
        "Itinerary",
        [["Day", "Plan"], ["Day 1", long[:95]], ["Day 2", long[1:96]]],
    ]])
    assert table_pages(pdf, 1) == [""]
    assert "Day: " not in read_pages(pdf)[0].page_content


def test_value_grid_detection():
    from ingestion import _is_value_grid

    assert _is_value_grid([["Name", "Mon"], ["Ann", "OFF"]])
    assert not _is_value_grid([["Name", "Mon"]]), "a header alone is no table"
    assert not _is_value_grid([["Only one column"], ["x"]])
    assert not _is_value_grid([["Day", "Plan"], ["1", "x" * 61], ["2", "y" * 61]])
    assert _is_value_grid([["Day", "Plan"], ["1", "x" * 60], ["2", ""]]), "empty cells don't count"


def test_empty_header_cells_and_empty_values():
    lines, section = _table_lines(
        [["Ann", "", "x"], ["", "", ""], ["GROUP", "", ""], ["Bob", "y", ""]],
        ["Name", "", "Note"],
        None,
    )
    assert lines == ["Name: Ann | Note: x", "Name: Bob | Section: GROUP | Column 2: y"]
    assert section == "GROUP"
