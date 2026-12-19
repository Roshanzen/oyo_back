"""Lightweight OpenXML (.xlsx) workbook read/write helper with openpyxl support and stdlib fallback."""

import io
import zipfile
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

XLSX_MIME = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


def _col_letter(idx_one_based: int) -> str:
    res = ''
    n = idx_one_based
    while n > 0:
        n, rem = divmod(n - 1, 26)
        res = chr(65 + rem) + res
    return res or 'A'


def _build_minimal_xlsx_bytes(sheet_title: str, headers: list, rows: list[list]) -> bytes:
    safe_title = escape((sheet_title or 'Sheet1')[:31])
    all_rows = [headers] + list(rows)

    sheet_rows_xml = []
    for r_idx, row in enumerate(all_rows, start=1):
        cells_xml = []
        for c_idx, val in enumerate(row, start=1):
            ref = f'{_col_letter(c_idx)}{r_idx}'
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                cells_xml.append(f'<c r="{ref}" t="n"><v>{val}</v></c>')
            else:
                text = escape('' if val is None else str(val))
                cells_xml.append(
                    f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{text}</t></is></c>'
                )
        sheet_rows_xml.append(f'<row r="{r_idx}">{"".join(cells_xml)}</row>')

    worksheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(sheet_rows_xml)}</sheetData>'
        '</worksheet>'
    )

    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{safe_title}" sheetId="1" r:id="rId1"/></sheets>'
        '</workbook>'
    )

    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '</Types>'
    )

    rels_root_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/>'
        '</Relationships>'
    )

    rels_wb_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/>'
        '</Relationships>'
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('[Content_Types].xml', content_types_xml.encode('utf-8'))
        zf.writestr('_rels/.rels', rels_root_xml.encode('utf-8'))
        zf.writestr('xl/workbook.xml', workbook_xml.encode('utf-8'))
        zf.writestr('xl/_rels/workbook.xml.rels', rels_wb_xml.encode('utf-8'))
        zf.writestr('xl/worksheets/sheet1.xml', worksheet_xml.encode('utf-8'))
    return buf.getvalue()


def build_xlsx_bytes(sheet_title: str, headers: list, rows: list[list]) -> bytes:
    """Return valid .xlsx bytes using openpyxl if available, or stdlib OOXML builder."""
    try:
        import openpyxl

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = (sheet_title or 'Sheet1')[:31]
        ws.append(list(headers))
        for row in rows:
            ws.append(list(row))
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()
    except ImportError:
        return _build_minimal_xlsx_bytes(sheet_title, list(headers), rows)


def parse_xlsx_rows(raw_bytes: bytes) -> list[dict]:
    """Parse an uploaded .xlsx file into a list of dicts keyed by lower-cased header."""
    try:
        import openpyxl

        wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
        ws = wb.active
        all_rows = list(ws.iter_rows(values_only=True))
    except ImportError:
        all_rows = _parse_minimal_xlsx_bytes(raw_bytes)

    if not all_rows:
        return []
    headers = [str(h or '').strip().lower() for h in all_rows[0]]
    parsed = []
    for r in all_rows[1:]:
        if not r or not any(cell is not None and str(cell).strip() for cell in r):
            continue
        row_dict = {
            headers[idx]: ('' if idx >= len(r) or r[idx] is None else str(r[idx]).strip())
            for idx in range(len(headers))
            if headers[idx]
        }
        if row_dict:
            parsed.append(row_dict)
    return parsed


def _parse_minimal_xlsx_bytes(raw_bytes: bytes) -> list[list[str]]:
    ns = {'s': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    with zipfile.ZipFile(io.BytesIO(raw_bytes), 'r') as zf:
        shared_strings: list[str] = []
        if 'xl/sharedStrings.xml' in zf.namelist():
            sst = ET.fromstring(zf.read('xl/sharedStrings.xml'))
            for si in sst.findall('s:si', ns):
                parts = [t.text or '' for t in si.findall('.//s:t', ns)]
                shared_strings.append(''.join(parts))
        sheet_names = sorted(
            name for name in zf.namelist()
            if name.startswith('xl/worksheets/sheet') and name.endswith('.xml')
        )
        if not sheet_names:
            return []
        ws_root = ET.fromstring(zf.read(sheet_names[0]))
        rows_out: list[list[str]] = []
        for row_el in ws_root.findall('.//s:sheetData/s:row', ns):
            row_vals: list[str] = []
            for c_el in row_el.findall('s:c', ns):
                ref = c_el.attrib.get('r', '')
                col_letters = ''.join(ch for ch in ref if ch.isalpha())
                col_idx = 0
                for ch in col_letters.upper():
                    col_idx = col_idx * 26 + (ord(ch) - 64)
                while col_idx > 0 and len(row_vals) < col_idx - 1:
                    row_vals.append('')
                c_type = c_el.attrib.get('t', '')
                val_str = ''
                if c_type == 'inlineStr':
                    t_el = c_el.find('s:is/s:t', ns)
                    val_str = t_el.text or '' if t_el is not None else ''
                elif c_type == 's':
                    v_el = c_el.find('s:v', ns)
                    if v_el is not None and v_el.text is not None:
                        try:
                            val_str = shared_strings[int(v_el.text)]
                        except (ValueError, IndexError):
                            val_str = v_el.text
                else:
                    v_el = c_el.find('s:v', ns)
                    val_str = v_el.text or '' if v_el is not None else ''
                if col_idx > 0 and len(row_vals) >= col_idx:
                    row_vals[col_idx - 1] = val_str
                else:
                    row_vals.append(val_str)
            rows_out.append(row_vals)
        return rows_out
