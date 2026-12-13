"""Engine trích xuất cấu trúc bảng, tự động nhận diện đề BTCK và đối chiếu Cấu trúc + M Code."""

import datetime
import difflib
import json
import logging
import math
import os
import re
import unicodedata
import zipfile
from collections import Counter
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from backend.btvn_compare import (
    MAX_EXCEL_COLS_SCAN,
    MAX_EXCEL_ROWS_SCAN,
    _norm_cell,
    _norm_dtype,
    _norm_ident,
    _norm_ident_alnum,
    compare_relationships,
    compare_table_schema,
    find_matching_table_snapshot,
)

logger = logging.getLogger(__name__)

MAX_EXCEL_TYPE_SAMPLE_ROWS = 60

GENERIC_TABLE_NAMES = {
    "sheet1",
    "sheet2",
    "sheet3",
    "table1",
    "table2",
    "query1",
    "query2",
    "data",
    "bang1",
    "trangtinh1",
}

FILENAME_STOPWORDS = {
    "btck",
    "btvn",
    "bai",
    "tap",
    "cuoi",
    "khoa",
    "dap",
    "an",
    "dapan",
    "power",
    "bi",
    "query",
    "pq",
    "pbi",
    "final",
    "project",
    "excel",
    "xlsx",
    "pbix",
    "pbit",
    "pbip",
    "dataset",
    "semanticmodel",
    "file",
    "hv",
    "hoc",
    "vien",
    "hocvien",
    "nop",
    "solution",
    "answer",
    "answers",
    "key",
    "keys",
    "mau",
    "chuan",
    "de",
    "lop",
    "k",
    "v1",
    "v2",
    "copy",
    "new",
    "finalproject",
}

TRIVIAL_M_FUNCTIONS = {
    "table.transformcolumntypes",
    "table.buffer",
    "table.reordercolumns",
}

M_FUNC_RE = re.compile(
    r"\b((?:Table|List|Record|Text|Number|Date|DateTime|DateTimeZone|Time|Duration|Binary|Value|Excel|Csv|Folder|Web|Sql|File|Splitter|Combiner|Comparer|Lines|Json|Xml|Character|Int64|Decimal|Currency|Logical|Type)\.[A-Z][A-Za-z0-9_]*)\b"
)


def strip_accents(text: str) -> str:
    if not text:
        return ""
    text = text.replace("đ", "d").replace("Đ", "D")
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def tokenize_identifier(text: str, drop_stopwords: bool = False) -> List[str]:
    """Tách từ chuẩn hóa (bỏ dấu tiếng Việt, tách camelCase và ký tự đặc biệt)."""
    if not text:
        return []
    # Tách camelCase trước khi lowercase
    spaced = re.sub(r"([a-z\u00e0-\u1ef9])([A-Z\u00c0-\u1ef8])", r"\1 \2", text)
    ascii_text = strip_accents(spaced).lower()
    raw_tokens = re.findall(r"[a-z0-9]+", ascii_text)
    if drop_stopwords:
        return [t for t in raw_tokens if len(t) >= 2 and t not in FILENAME_STOPWORDS and not t.isdigit()]
    return [t for t in raw_tokens if t]


def _normalize_m_type_token(raw_type: str) -> str:
    t = re.sub(r"\s+", " ", (raw_type or "").strip()).lower()
    if any(k in t for k in ("int64", "number", "currency", "decimal", "percentage", "double", "single")):
        return "number"
    if any(k in t for k in ("datetime", "date", "time", "duration")):
        return "date"
    if "logical" in t or "bool" in t:
        return "boolean"
    if "text" in t or "string" in t:
        return "text"
    return "unknown"


def _infer_excel_cell_type(val: Any) -> str:
    if val is None:
        return "empty"
    if isinstance(val, bool):
        return "boolean"
    if isinstance(val, (int, float)):
        if isinstance(val, float) and val != val:
            return "empty"
        return "number"
    if isinstance(val, (datetime.datetime, datetime.date)):
        return "date"
    s = str(val).strip()
    if not s:
        return "empty"
    if s.lower() in ("true", "false"):
        return "boolean"
    if re.fullmatch(r"-?\d+(?:[.,]\d+)?%?", s):
        return "number"
    if re.fullmatch(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?", s) or re.fullmatch(
        r"\d{1,2}[-/]\d{1,2}[-/]\d{2,4}", s
    ):
        return "date"
    return "text"


def _summarize_inferred_types(counts: Counter) -> str:
    non_empty = {k: v for k, v in counts.items() if k != "empty" and v > 0}
    if not non_empty:
        return "empty"
    total = sum(non_empty.values())
    top_type, top_cnt = max(non_empty.items(), key=lambda x: x[1])
    if top_cnt / total >= 0.8:
        return top_type
    return "mixed"


# =====================================================================
# 1. TRÍCH XUẤT CẤU TRÚC BẢNG & DẤU HIỆU M CODE
# =====================================================================

def extract_excel_table_structures(xlsx_path: str) -> Dict[str, dict]:
    """Đọc cấu trúc bảng gọn nhẹ (tên cột, kiểu dữ liệu suy luận, số dòng) từ các sheet Excel."""
    try:
        import openpyxl
    except ImportError:
        logger.warning("[BTCK] openpyxl chưa được cài đặt.")
        return {}

    structures: Dict[str, dict] = {}
    wb = None
    try:
        wb = openpyxl.load_workbook(xlsx_path, data_only=True, read_only=True)
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            if getattr(ws, "sheet_state", "visible") == "veryHidden":
                continue

            buffered_rows: List[List[Any]] = []
            row_iter = ws.iter_rows(values_only=True)

            # Đọc tối đa 10 dòng có dữ liệu đầu tiên để nhận diện đúng dòng header (tránh tiêu đề gộp 1 ô)
            for row_tuple in row_iter:
                cells = list(row_tuple[:MAX_EXCEL_COLS_SCAN])
                if any(c is not None and str(c).strip() != "" for c in cells):
                    buffered_rows.append(cells)
                    if len(buffered_rows) >= 10:
                        break

            if not buffered_rows:
                continue

            header_idx = 0
            first_non_empty = [c for c in buffered_rows[0] if c is not None and str(c).strip() != ""]
            if len(first_non_empty) <= 1 and len(buffered_rows) > 1:
                for cand_idx in range(1, min(5, len(buffered_rows))):
                    cand_cells = [c for c in buffered_rows[cand_idx] if c is not None and str(c).strip() != ""]
                    if len(cand_cells) >= 2:
                        str_ratio = sum(1 for c in cand_cells if isinstance(c, str)) / len(cand_cells)
                        if str_ratio >= 0.5:
                            header_idx = cand_idx
                            break

            header_cells = buffered_rows[header_idx]
            seen_cols: Dict[str, int] = {}
            valid_col_indices: List[int] = []
            raw_headers: List[str] = []
            norm_cols: List[str] = []

            for idx, cell in enumerate(header_cells):
                label = _norm_cell(cell)
                if not label:
                    continue
                norm_l = _norm_ident(label)
                if norm_l in seen_cols:
                    seen_cols[norm_l] += 1
                    norm_l = f"{norm_l}_{seen_cols[norm_l]}"
                else:
                    seen_cols[norm_l] = 1
                valid_col_indices.append(idx)
                raw_headers.append(label)
                norm_cols.append(norm_l)

            if not raw_headers:
                continue

            col_type_counters: Dict[str, Counter] = {c: Counter() for c in norm_cols}
            row_count = 0
            sampled = 0

            def _consume_data_row(cells_row: List[Any]) -> None:
                nonlocal row_count, sampled
                vals = [cells_row[i] if i < len(cells_row) else None for i in valid_col_indices]
                if not any(v is not None and str(v).strip() != "" for v in vals):
                    return
                row_count += 1
                if sampled < MAX_EXCEL_TYPE_SAMPLE_ROWS:
                    sampled += 1
                    for nc, val in zip(norm_cols, vals):
                        col_type_counters[nc][_infer_excel_cell_type(val)] += 1

            for rem_row in buffered_rows[header_idx + 1 :]:
                _consume_data_row(rem_row)

            for row_tuple in row_iter:
                if row_count >= MAX_EXCEL_ROWS_SCAN:
                    break
                cells = list(row_tuple[:MAX_EXCEL_COLS_SCAN])
                _consume_data_row(cells)

            column_types = {nc: _summarize_inferred_types(cnt) for nc, cnt in col_type_counters.items()}
            structures[sheet_name] = {
                "sheet_name": sheet_name,
                "columns": raw_headers,
                "norm_columns": norm_cols,
                "column_types": column_types,
                "row_count": row_count,
                "source": "excel_sheet",
                "measures": [],
            }
    except Exception as e:
        logger.warning(f"[BTCK] Lỗi đọc cấu trúc bảng Excel ({xlsx_path}): {e}")
    finally:
        if wb is not None:
            try:
                wb.close()
            except Exception:
                pass
    return structures


def extract_mcode_functions(mcode: str, include_trivial: bool = True) -> List[str]:
    """Trích danh sách hàm Power Query M theo thứ tự xuất hiện (loại trùng)."""
    if not mcode:
        return []
    seen: Set[str] = set()
    out: List[str] = []
    for match in M_FUNC_RE.finditer(mcode):
        fn = match.group(1)
        fn_low = fn.lower()
        if not include_trivial and fn_low in TRIVIAL_M_FUNCTIONS:
            continue
        if fn_low not in seen:
            seen.add(fn_low)
            out.append(fn)
    return out


def extract_mcode_source_hints(mcode: str) -> List[str]:
    """Trích dấu hiệu nguồn dữ liệu (tên file data gốc, tên sheet/item trong bước Source) để tăng độ chính xác khớp đề."""
    if not mcode:
        return []
    hints: Set[str] = set()

    # Basename từ File.Contents("...") hoặc Folder.Files("...")
    for m in re.finditer(r'(?:File\.Contents|Folder\.Files)\s*\(\s*"([^"]+)"', mcode, flags=re.IGNORECASE):
        raw_path = m.group(1).replace("\\", "/").rstrip("/")
        base = os.path.basename(raw_path).strip().lower()
        if base and len(base) >= 3:
            hints.add(base)
            stem = os.path.splitext(base)[0]
            if stem and len(stem) >= 3:
                hints.add(stem)

    # Item="SheetName" hoặc Name="TableName" trong bước điều hướng Source{[Item="...", Kind="Sheet"]}
    for m in re.finditer(r'\b(?:Item|Name)\s*=\s*"([^"]+)"', mcode, flags=re.IGNORECASE):
        val = _norm_ident(m.group(1))
        if val and val not in GENERIC_TABLE_NAMES and len(val) >= 2:
            hints.add(f"item:{val}")

    return sorted(hints)


def extract_mcode_referenced_columns(mcode: str) -> List[str]:
    """Thu thập tên cột xuất hiện trong M Code (cho cả đối chiếu đề và suy luận cấu trúc)."""
    if not mcode:
        return []
    cols: List[str] = []
    seen: Set[str] = set()

    def _add(name: str) -> None:
        cleaned = (name or "").strip()
        if not cleaned or len(cleaned) > 100:
            return
        if cleaned.lower() in {"data", "item", "kind", "name", "hidden", "content", "extension", "folder path"}:
            return
        norm = _norm_ident(cleaned)
        if norm and norm not in seen:
            seen.add(norm)
            cols.append(cleaned)

    # 1. Cặp {"ColName", type ...} trong TransformColumnTypes
    for m in re.finditer(r'\{\s*"([^"]+)"\s*,\s*(?:type\s+[a-zA-Z]+|[A-Za-z0-9_]+\.Type)\s*\}', mcode):
        _add(m.group(1))

    # 2. Cột được thêm qua Table.AddColumn(..., "NewCol", ...)
    for m in re.finditer(r'Table\.AddColumn\s*\([^,]+,\s*"([^"]+)"', mcode, flags=re.IGNORECASE):
        _add(m.group(1))

    # 3. Cột trong Table.SelectColumns / Table.ReorderColumns / Table.Group / Table.ExpandTableColumn
    for m in re.finditer(
        r'Table\.(?:SelectColumns|ReorderColumns|Group|UnpivotOtherColumns)\s*\([^,]+,\s*\{([^{}]+)\}',
        mcode,
        flags=re.IGNORECASE,
    ):
        for cm in re.finditer(r'"([^"]+)"', m.group(1)):
            _add(cm.group(1))

    # 4. Cột sau Rename: {"Old", "New"}
    for m in re.finditer(r'Table\.RenameColumns\s*\([^,]+,\s*\{(.*?)\}\s*\)', mcode, flags=re.IGNORECASE | re.DOTALL):
        for pair in re.finditer(r'\{\s*"([^"]+)"\s*,\s*"([^"]+)"\s*\}', m.group(1)):
            _add(pair.group(2))

    # 5. Tham chiếu cột kiểu [ColumnName] trong biểu thức each
    for m in re.finditer(r"\[([A-Za-z0-9_\u00C0-\u1EF9][A-Za-z0-9_\s\-\(\)%\./\u00C0-\u1EF9]{0,60})\]", mcode):
        inner = m.group(1).strip()
        if "=" in inner or '"' in inner:
            continue
        _add(inner)

    return cols


def infer_table_structure_from_mcode(mcode: str) -> dict:
    """Suy luận cấu trúc cột & kiểu dữ liệu từ Power Query M Code (hữu ích khi .pbix nén VertiPaq không có DataModelSchema)."""
    if not mcode:
        return {
            "columns": [],
            "norm_columns": [],
            "column_types": {},
            "row_count": None,
            "source": "mcode_inferred",
            "measures": [],
        }

    ordered_cols: List[str] = []
    col_types: Dict[str, str] = {}

    def _find_idx(norm_target: str) -> int:
        for i, c in enumerate(ordered_cols):
            if _norm_ident(c) == norm_target:
                return i
        return -1

    def _ensure_col(col_name: str, dtype: str = "unknown") -> None:
        cleaned = (col_name or "").strip()
        if not cleaned:
            return
        norm = _norm_ident(cleaned)
        if not norm:
            return
        if _find_idx(norm) == -1:
            ordered_cols.append(cleaned)
        if dtype != "unknown":
            col_types[norm] = dtype
        elif norm not in col_types:
            col_types[norm] = "unknown"

    def _remove_col(col_name: str) -> None:
        norm = _norm_ident(col_name)
        idx = _find_idx(norm)
        if idx >= 0:
            ordered_cols.pop(idx)
        col_types.pop(norm, None)

    for raw_line in mcode.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        low = line.lower()

        if "table.transformcolumntypes" in low:
            for m in re.finditer(r'\{\s*"([^"]+)"\s*,\s*((?:type\s+[a-zA-Z]+)|(?:[A-Za-z0-9_]+\.Type))\s*\}', line):
                _ensure_col(m.group(1), _normalize_m_type_token(m.group(2)))

        elif "table.selectcolumns" in low:
            m = re.search(r"\{([^{}]+)\}", line)
            if m:
                selected = re.findall(r'"([^"]+)"', m.group(1))
                if selected:
                    new_order: List[str] = []
                    new_types: Dict[str, str] = {}
                    for sc in selected:
                        norm = _norm_ident(sc)
                        new_order.append(sc)
                        new_types[norm] = col_types.get(norm, "unknown")
                    ordered_cols = new_order
                    col_types = new_types

        elif "table.removecolumns" in low:
            m = re.search(r"\{([^{}]+)\}", line)
            if m:
                for rc in re.findall(r'"([^"]+)"', m.group(1)):
                    _remove_col(rc)

        elif "table.renamecolumns" in low:
            for pair in re.finditer(r'\{\s*"([^"]+)"\s*,\s*"([^"]+)"\s*\}', line):
                old_name, new_name = pair.group(1), pair.group(2)
                old_norm = _norm_ident(old_name)
                new_norm = _norm_ident(new_name)
                idx = _find_idx(old_norm)
                prev_dt = col_types.pop(old_norm, "unknown")
                if idx >= 0:
                    ordered_cols[idx] = new_name
                    col_types[new_norm] = prev_dt
                else:
                    _ensure_col(new_name, prev_dt)

        elif "table.addcolumn" in low:
            m = re.search(r'Table\.AddColumn\s*\([^,]+,\s*"([^"]+)"', line, flags=re.IGNORECASE)
            if m:
                dt_match = re.search(r",\s*((?:type\s+[a-zA-Z]+)|(?:[A-Za-z0-9_]+\.Type))\s*\)\s*,?$", line)
                dt = _normalize_m_type_token(dt_match.group(1)) if dt_match else "unknown"
                _ensure_col(m.group(1), dt)

        elif "table.expandtablecolumn" in low:
            m_src = re.search(r'Table\.ExpandTableColumn\s*\([^,]+,\s*"([^"]+)"', line, flags=re.IGNORECASE)
            if m_src:
                _remove_col(m_src.group(1))
            brace_groups = re.findall(r"\{([^{}]+)\}", line)
            if brace_groups:
                # Nhóm cuối cùng là danh sách tên cột mới (aliases) nếu có 2 nhóm, ngược lại nhóm duy nhất
                target_group = brace_groups[-1]
                for ec in re.findall(r'"([^"]+)"', target_group):
                    _ensure_col(ec, "unknown")

        elif "table.group" in low:
            m_keys = re.search(r"Table\.Group\s*\([^,]+,\s*\{([^{}]+)\}", line, flags=re.IGNORECASE)
            if m_keys:
                keys = re.findall(r'"([^"]+)"', m_keys.group(1))
                aggs = re.findall(r'\{\s*"([^"]+)"\s*,\s*each\b', line, flags=re.IGNORECASE)
                if keys or aggs:
                    new_order = []
                    new_types = {}
                    for k in keys:
                        norm = _norm_ident(k)
                        new_order.append(k)
                        new_types[norm] = col_types.get(norm, "unknown")
                    for a in aggs:
                        norm = _norm_ident(a)
                        new_order.append(a)
                        new_types[norm] = "number"
                    ordered_cols = new_order
                    col_types = new_types

        elif "table.unpivotothercolumns" in low:
            m_u = re.search(
                r'Table\.UnpivotOtherColumns\s*\([^,]+,\s*\{([^{}]+)\}\s*,\s*"([^"]+)"\s*,\s*"([^"]+)"',
                line,
                flags=re.IGNORECASE,
            )
            if m_u:
                kept = re.findall(r'"([^"]+)"', m_u.group(1))
                attr_col, val_col = m_u.group(2), m_u.group(3)
                new_order = []
                new_types = {}
                for k in kept:
                    norm = _norm_ident(k)
                    new_order.append(k)
                    new_types[norm] = col_types.get(norm, "unknown")
                new_order.extend([attr_col, val_col])
                new_types[_norm_ident(attr_col)] = "text"
                new_types[_norm_ident(val_col)] = "unknown"
                ordered_cols = new_order
                col_types = new_types

        elif "table.splitcolumn" in low:
            m_sp = re.search(r'Table\.SplitColumn\s*\([^,]+,\s*"([^"]+)"', line, flags=re.IGNORECASE)
            if m_sp:
                _remove_col(m_sp.group(1))
            m_list = re.search(r"\{([^{}]+)\}", line)
            if m_list:
                for nc in re.findall(r'"([^"]+)"', m_list.group(1)):
                    _ensure_col(nc, "text")

        elif "table.reordercolumns" in low:
            m_ro = re.search(r"\{([^{}]+)\}", line)
            if m_ro:
                for rc in re.findall(r'"([^"]+)"', m_ro.group(1)):
                    _ensure_col(rc, "unknown")

    if not ordered_cols:
        for ref in extract_mcode_referenced_columns(mcode):
            _ensure_col(ref, "unknown")

    norm_cols = [_norm_ident(c) for c in ordered_cols]
    return {
        "columns": ordered_cols,
        "norm_columns": norm_cols,
        "column_types": {nc: col_types.get(nc, "unknown") for nc in norm_cols},
        "row_count": None,
        "source": "mcode_inferred",
        "measures": [],
    }


def extract_pbix_layout_column_hints(pbix_path: str) -> Dict[str, List[str]]:
    """Đọc Report/Layout trong .pbix để lấy thêm tên bảng/cột dùng trong biểu đồ nếu thiếu DataModelSchema."""
    hints: Dict[str, Set[str]] = {}
    try:
        with zipfile.ZipFile(pbix_path, "r") as zf:
            entry = next((n for n in zf.namelist() if n.lower() == "report/layout"), None)
            if not entry:
                return {}
            raw = zf.read(entry)
    except Exception:
        return {}

    text = ""
    for enc in ("utf-16-le", "utf-8-sig", "utf-8"):
        try:
            text = raw.decode(enc).lstrip("\ufeff")
            if text.startswith("{"):
                break
        except Exception:
            continue
    if not text:
        return {}

    # Tìm mẫu "Entity":"TableName" gần "Property":"ColumnName" trong JSON visual config (nhanh & an toàn)
    for m in re.finditer(
        r'"Entity"\s*:\s*"([^"]{1,80})"[^\{\}]{0,120}"Property"\s*:\s*"([^"]{1,80})"',
        text,
    ):
        ent, prop = m.group(1).strip(), m.group(2).strip()
        if ent and prop:
            hints.setdefault(ent, set()).add(prop)

    # Tìm thêm mẫu ngược Property trước Entity (xuất hiện trong Column/Measure Expression)
    for m in re.finditer(
        r'"SourceRef"\s*:\s*\{\s*"Entity"\s*:\s*"([^"]{1,80})"\s*\}\s*\}\s*,\s*"Property"\s*:\s*"([^"]{1,80})"',
        text,
    ):
        ent, prop = m.group(1).strip(), m.group(2).strip()
        if ent and prop:
            hints.setdefault(ent, set()).add(prop)

    return {k: sorted(v) for k, v in hints.items()}


def build_btck_bundle(
    display_name: str,
    file_type: str,
    creator: str,
    queries: Dict[str, str],
    excel_structures: Optional[Dict[str, dict]] = None,
    model_schema: Optional[dict] = None,
    layout_hints: Optional[Dict[str, List[str]]] = None,
) -> dict:
    """Gom M Code + Cấu trúc bảng thống nhất cho 1 bài BTCK (đáp án hoặc bài học viên)."""
    tables_struct: Dict[str, dict] = {}
    source_hints: Set[str] = set()

    model_tables = (model_schema or {}).get("tables") or {}
    model_rels = (model_schema or {}).get("relationships") or []
    excel_structs = excel_structures or {}

    # 1. Nạp từ Model Schema (ưu tiên cao nhất cho Power BI: .pbip / .pbit / .pbix có DataModelSchema)
    for t_name, t_schema in model_tables.items():
        raw_cols = t_schema.get("columns") or []
        cols = [c["name"] for c in raw_cols if c.get("name")]
        norm_cols = [_norm_ident(c) for c in cols]
        col_types = {_norm_ident(c["name"]): _norm_dtype(c.get("dataType", "")) for c in raw_cols if c.get("name")}
        tables_struct[t_name] = {
            "columns": cols,
            "norm_columns": norm_cols,
            "column_types": col_types,
            "row_count": None,
            "source": "model_schema",
            "measures": t_schema.get("measures") or [],
            "raw_schema_table": t_schema,
        }

    # 2. Nạp từ Power Query M Code + khớp với cấu trúc sheet Excel nếu có
    used_excel_sheets: Set[str] = set()
    for q_name, mcode in (queries or {}).items():
        for h in extract_mcode_source_hints(mcode):
            source_hints.add(h)

        # Kiểm tra bảng tương ứng đã có trong model_schema chưa (không phân biệt hoa thường)
        existing_key = next((k for k in tables_struct if _norm_ident(k) == _norm_ident(q_name)), None)
        if existing_key:
            continue

        # Ưu tiên cấu trúc thực tế từ Excel sheet nếu tìm thấy
        if excel_structs:
            match_sheet = find_matching_table_snapshot(q_name, excel_structs)
            if match_sheet:
                sh_name, sh_struct = match_sheet
                used_excel_sheets.add(sh_name)
                m_inf = infer_table_structure_from_mcode(mcode)
                merged_types = dict(sh_struct.get("column_types") or {})
                for nc, m_dt in (m_inf.get("column_types") or {}).items():
                    if merged_types.get(nc) in (None, "empty", "unknown") and m_dt != "unknown":
                        merged_types[nc] = m_dt
                tables_struct[q_name] = {
                    "sheet_name": sh_name,
                    "columns": list(sh_struct.get("columns") or []),
                    "norm_columns": list(sh_struct.get("norm_columns") or []),
                    "column_types": merged_types,
                    "row_count": sh_struct.get("row_count"),
                    "source": "excel_sheet",
                    "measures": [],
                }
                continue

        # Fallback: suy luận cấu trúc bảng trực tiếp từ M Code (+ layout hints nếu là .pbix)
        inferred = infer_table_structure_from_mcode(mcode)
        if layout_hints:
            lh_key = next((k for k in layout_hints if _norm_ident(k) == _norm_ident(q_name)), None)
            if lh_key:
                existing_norms = set(inferred["norm_columns"])
                for prop in layout_hints[lh_key]:
                    pn = _norm_ident(prop)
                    if pn and pn not in existing_norms:
                        inferred["columns"].append(prop)
                        inferred["norm_columns"].append(pn)
                        inferred["column_types"][pn] = "unknown"
                        existing_norms.add(pn)
        tables_struct[q_name] = inferred

    # 3. Thêm các Excel sheet có dữ liệu chưa map vào query (trường hợp học viên chỉ paste bảng hoặc đổi tên sheet)
    for sh_name, sh_struct in excel_structs.items():
        if sh_name in used_excel_sheets:
            continue
        if any(_norm_ident(k) == _norm_ident(sh_name) for k in tables_struct):
            continue
        tables_struct[sh_name] = {
            "sheet_name": sh_name,
            "columns": list(sh_struct.get("columns") or []),
            "norm_columns": list(sh_struct.get("norm_columns") or []),
            "column_types": dict(sh_struct.get("column_types") or {}),
            "row_count": sh_struct.get("row_count"),
            "source": "excel_sheet",
            "measures": [],
        }

    return {
        "display_name": display_name,
        "file_type": file_type,
        "creator": creator,
        "queries": dict(queries or {}),
        "structure": {
            "tables": tables_struct,
            "relationships": model_rels,
            "source_hints": sorted(source_hints),
        },
    }


def make_assignment_display_name(assignment_key: str) -> str:
    clean = assignment_key.replace("\\", "/").strip("/")
    parts = [p for p in clean.split("/") if p]
    if len(parts) <= 1:
        return clean
    return f"{' / '.join(parts[:-1])} — {parts[-1]}"


def strip_common_root_folder(rel_paths: List[str]) -> Dict[str, str]:
    """Loại bỏ thư mục gốc chung khi user chọn cả folder đáp án BTCK (VD: 'DapAn_BTCK/De1.xlsx' -> 'De1.xlsx')."""
    if not rel_paths:
        return {}
    split_paths = [[p for p in rp.replace("\\", "/").strip("/").split("/") if p] for rp in rel_paths]
    if len(rel_paths) >= 1 and all(len(sp) >= 2 for sp in split_paths):
        first_root = split_paths[0][0]
        if all(sp[0] == first_root for sp in split_paths):
            return {rp: "/".join(sp[1:]) for rp, sp in zip(rel_paths, split_paths)}
    return {rp: "/".join(sp) for rp, sp in zip(rel_paths, split_paths)}


# =====================================================================
# 2. TỰ ĐỘNG NHẬN DIỆN ĐỀ BTCK (AUTO-MATCHING ENGINE)
# =====================================================================

def _collect_bundle_column_tokens(queries: Dict[str, str], structure: dict) -> Set[str]:
    tokens: Set[str] = set()
    for t_info in (structure.get("tables") or {}).values():
        for col in t_info.get("norm_columns") or []:
            if col:
                tokens.add(col)
                alnum = _norm_ident_alnum(col)
                if alnum:
                    tokens.add(alnum)
    for mcode in (queries or {}).values():
        for col in extract_mcode_referenced_columns(mcode):
            norm = _norm_ident(col)
            if norm:
                tokens.add(norm)
            alnum = _norm_ident_alnum(col)
            if alnum:
                tokens.add(alnum)
    return tokens


def _collect_table_column_sets(queries: Dict[str, str], structure: dict) -> Dict[str, Set[str]]:
    out: Dict[str, Set[str]] = {}
    tables = structure.get("tables") or {}
    all_names = set(tables.keys()) | set((queries or {}).keys())
    for name in all_names:
        cols: Set[str] = set()
        t_info = tables.get(name) or {}
        for col in t_info.get("norm_columns") or []:
            alnum = _norm_ident_alnum(col)
            if alnum:
                cols.add(alnum)
        if not cols and name in (queries or {}):
            for col in extract_mcode_referenced_columns(queries[name]):
                alnum = _norm_ident_alnum(col)
                if alnum:
                    cols.add(alnum)
        out[name] = cols
    return out


def _weighted_dice(set_a: Set[str], set_b: Set[str], idf: Dict[str, float]) -> float:
    if not set_a or not set_b:
        return 0.0
    common = set_a & set_b
    if not common:
        return 0.0
    w_common = sum(idf.get(tok, 1.0) for tok in common)
    w_a = sum(idf.get(tok, 1.0) for tok in set_a)
    w_b = sum(idf.get(tok, 1.0) for tok in set_b)
    denom = w_a + w_b
    return (2.0 * w_common / denom) if denom > 0 else 0.0


def _table_name_overlap_score(student_names: List[str], answer_names: List[str]) -> float:
    s_clean = [_norm_ident_alnum(n) for n in student_names if _norm_ident_alnum(n) and _norm_ident_alnum(n) not in GENERIC_TABLE_NAMES]
    a_clean = [_norm_ident_alnum(n) for n in answer_names if _norm_ident_alnum(n) and _norm_ident_alnum(n) not in GENERIC_TABLE_NAMES]
    if not s_clean or not a_clean:
        return 0.0

    def _avg_best(src: List[str], dst: List[str]) -> float:
        total = 0.0
        for s in src:
            best = 0.0
            for d in dst:
                if s == d:
                    best = 1.0
                    break
                sim = difflib.SequenceMatcher(None, s, d).ratio()
                if sim > best:
                    best = sim
            total += best if best >= 0.55 else 0.0
        return total / len(src)

    return 0.5 * (_avg_best(s_clean, a_clean) + _avg_best(a_clean, s_clean))


def _best_table_column_overlap(s_tables_cols: Dict[str, Set[str]], a_tables_cols: Dict[str, Set[str]]) -> float:
    s_non_empty = [cols for cols in s_tables_cols.values() if cols]
    a_non_empty = [cols for cols in a_tables_cols.values() if cols]
    if not s_non_empty or not a_non_empty:
        return 0.0

    scores = []
    for sc in s_non_empty:
        best = 0.0
        for ac in a_non_empty:
            inter = len(sc & ac)
            if inter == 0:
                continue
            dice = (2.0 * inter) / (len(sc) + len(ac))
            if dice > best:
                best = dice
        scores.append(best)
    return sum(scores) / len(scores)


def _quick_mcode_similarity(
    s_queries: Dict[str, str],
    a_queries: Dict[str, str],
    parse_norm_fn: Callable[[str], Tuple[List[str], Dict[str, str]]],
    s_source_hints: Set[str],
    a_source_hints: Set[str],
) -> float:
    hint_sim = 0.0
    if s_source_hints and a_source_hints:
        inter = len(s_source_hints & a_source_hints)
        hint_sim = (2.0 * inter) / (len(s_source_hints) + len(a_source_hints))

    if not s_queries or not a_queries:
        return hint_sim

    s_sigs = []
    for code in s_queries.values():
        steps, _ = parse_norm_fn(code)
        funcs = {f.lower() for f in extract_mcode_functions(code, include_trivial=False)}
        cols = {_norm_ident_alnum(c) for c in extract_mcode_referenced_columns(code) if _norm_ident_alnum(c)}
        s_sigs.append((steps, funcs, cols))

    a_sigs = []
    for code in a_queries.values():
        steps, _ = parse_norm_fn(code)
        funcs = {f.lower() for f in extract_mcode_functions(code, include_trivial=False)}
        cols = {_norm_ident_alnum(c) for c in extract_mcode_referenced_columns(code) if _norm_ident_alnum(c)}
        a_sigs.append((steps, funcs, cols))

    best_matches = []
    for s_steps, s_funcs, s_cols in s_sigs:
        best = 0.0
        for a_steps, a_funcs, a_cols in a_sigs:
            step_sim = difflib.SequenceMatcher(None, s_steps, a_steps).ratio() if (s_steps and a_steps) else 0.0
            func_sim = (
                (2.0 * len(s_funcs & a_funcs) / (len(s_funcs) + len(a_funcs)))
                if (s_funcs and a_funcs)
                else 0.0
            )
            col_sim = (
                (2.0 * len(s_cols & a_cols) / (len(s_cols) + len(a_cols)))
                if (s_cols and a_cols)
                else 0.0
            )
            combined = 0.45 * step_sim + 0.25 * func_sim + 0.30 * col_sim
            if combined > best:
                best = combined
        best_matches.append(best)

    query_sim = sum(best_matches) / len(best_matches) if best_matches else 0.0
    if s_source_hints and a_source_hints:
        return 0.72 * query_sim + 0.28 * hint_sim
    return query_sim


def _filename_hint_score(student_path: str, answer_key: str, answer_name: str) -> float:
    s_tokens = set(tokenize_identifier(student_path, drop_stopwords=True))
    a_tokens = set(tokenize_identifier(f"{answer_key} {answer_name}", drop_stopwords=True))
    if not s_tokens or not a_tokens:
        return 0.0
    inter = s_tokens & a_tokens
    if inter:
        return min(1.0, len(inter) / max(1, min(len(s_tokens), len(a_tokens))))
    # Thử khớp tiền tố / chuỗi con cho các token >= 4 ký tự (VD: "banle" vs "banle2024")
    fuzzy_hits = 0
    for st in s_tokens:
        if len(st) < 4:
            continue
        if any(st in at or at in st for at in a_tokens if len(at) >= 4):
            fuzzy_hits += 1
    return min(0.85, fuzzy_hits / max(1, min(len(s_tokens), len(a_tokens))))


def match_student_to_btck_answer(
    student_bundle: dict,
    answer_bank: List[dict],
    parse_norm_fn: Callable[[str], Tuple[List[str], Dict[str, str]]],
    ai_identify_fn: Optional[Callable[[dict, List[dict], Optional[str]], Optional[dict]]] = None,
    api_key: str = "",
) -> dict:
    """Tự động lọc xem bài làm học viên thuộc đề BTCK nào trong kho đáp án của lớp."""
    if not answer_bank:
        return {
            "matched_answer": None,
            "confidence_pct": 0,
            "match_method": "unmatched",
            "match_reason": "Kho đáp án BTCK đang trống.",
            "signal_scores": {},
            "top_candidates": [],
        }

    s_queries = student_bundle.get("queries") or {}
    s_struct = student_bundle.get("structure") or {}
    s_col_tokens = _collect_bundle_column_tokens(s_queries, s_struct)
    s_table_cols = _collect_table_column_sets(s_queries, s_struct)
    s_table_names = sorted(set((s_struct.get("tables") or {}).keys()) | set(s_queries.keys()))
    s_source_hints = set(s_struct.get("source_hints") or [])
    s_path = student_bundle.get("display_name") or ""

    # Tính IDF cho cột trên toàn bộ kho đáp án để ưu tiên các cột đặc trưng riêng của từng đề BTCK
    doc_freq: Counter = Counter()
    answer_col_tokens_cache: Dict[int, Set[str]] = {}
    for ans in answer_bank:
        aid = ans["id"]
        a_cols = _collect_bundle_column_tokens(ans.get("queries") or {}, ans.get("structure") or {})
        answer_col_tokens_cache[aid] = a_cols
        for tok in a_cols:
            doc_freq[tok] += 1

    total_docs = max(1, len(answer_bank))
    idf_map = {tok: math.log((total_docs + 1.0) / (df + 0.5)) + 1.0 for tok, df in doc_freq.items()}

    scored: List[dict] = []
    for ans in answer_bank:
        aid = ans["id"]
        a_queries = ans.get("queries") or {}
        a_struct = ans.get("structure") or {}
        a_col_tokens = answer_col_tokens_cache[aid]
        a_table_cols = _collect_table_column_sets(a_queries, a_struct)
        a_table_names = sorted(set((a_struct.get("tables") or {}).keys()) | set(a_queries.keys()))
        a_source_hints = set(a_struct.get("source_hints") or [])

        # Signal 1: Cấu trúc cột (IDF-weighted + khớp từng bảng)
        col_idf_sim = _weighted_dice(s_col_tokens, a_col_tokens, idf_map)
        col_tbl_sim = _best_table_column_overlap(s_table_cols, a_table_cols)
        column_score = 0.55 * col_idf_sim + 0.45 * col_tbl_sim

        # Signal 2: Power Query M Code + Source hints
        mcode_score = _quick_mcode_similarity(s_queries, a_queries, parse_norm_fn, s_source_hints, a_source_hints)

        # Signal 3: Tên bảng
        table_name_score = _table_name_overlap_score(s_table_names, a_table_names)

        # Signal 4: Tên file / thư mục (bổ trợ)
        filename_score = _filename_hint_score(s_path, ans.get("assignment_key", ""), ans.get("assignment_name", ""))

        # Tự điều chỉnh trọng số theo dữ liệu thực có
        has_cols = bool(s_col_tokens and a_col_tokens)
        has_mcode = bool(s_queries and a_queries)

        if has_cols and has_mcode:
            total = 0.42 * column_score + 0.34 * mcode_score + 0.14 * table_name_score + 0.10 * filename_score
        elif has_cols:
            total = 0.68 * column_score + 0.20 * table_name_score + 0.12 * filename_score
        elif has_mcode:
            total = 0.64 * mcode_score + 0.24 * table_name_score + 0.12 * filename_score
        else:
            total = 0.60 * table_name_score + 0.40 * filename_score

        scored.append(
            {
                "answer": ans,
                "score": round(total, 4),
                "signals": {
                    "column": round(column_score, 3),
                    "mcode": round(mcode_score, 3),
                    "table_name": round(table_name_score, 3),
                    "filename": round(filename_score, 3),
                },
            }
        )

    scored.sort(key=lambda x: x["score"], reverse=True)
    top_candidates = [
        {
            "id": c["answer"]["id"],
            "assignment_name": c["answer"]["assignment_name"],
            "score_pct": int(round(c["score"] * 100)),
        }
        for c in scored[:3]
    ]

    top1 = scored[0]
    top2_score = scored[1]["score"] if len(scored) > 1 else 0.0
    gap = top1["score"] - top2_score

    # 1. Khớp chắc chắn bằng thuật toán đa tín hiệu
    if top1["score"] >= 0.45 and (len(scored) == 1 or gap >= 0.10):
        return {
            "matched_answer": top1["answer"],
            "confidence_pct": min(99, max(50, int(round(top1["score"] * 100)))),
            "match_method": "auto_high",
            "match_reason": (
                f"Tự động khớp theo cấu trúc cột ({int(top1['signals']['column'] * 100)}%), "
                f"M Code ({int(top1['signals']['mcode'] * 100)}%) và tên bảng ({int(top1['signals']['table_name'] * 100)}%)."
            ),
            "signal_scores": top1["signals"],
            "top_candidates": top_candidates,
        }

    # 2. Trường hợp phân vân / độ tin cậy trung bình -> Nhờ Gemini AI chọn trong top 5 ứng viên
    if top1["score"] >= 0.16 and ai_identify_fn and api_key:
        student_profile = {
            "file_name": s_path,
            "tables": {
                tn: {
                    "columns": ((s_struct.get("tables") or {}).get(tn) or {}).get("columns", [])[:25],
                    "mcode_preview": (s_queries.get(tn) or "")[:280],
                }
                for tn in s_table_names[:10]
            },
            "source_hints": list(s_source_hints)[:8],
        }
        cand_payload = []
        for c in scored[:5]:
            ans = c["answer"]
            a_st = (ans.get("structure") or {}).get("tables") or {}
            a_q = ans.get("queries") or {}
            t_names = sorted(set(a_st.keys()) | set(a_q.keys()))
            cand_payload.append(
                {
                    "id": ans["id"],
                    "assignment_name": ans["assignment_name"],
                    "heuristic_score_pct": int(round(c["score"] * 100)),
                    "tables": {
                        tn: {
                            "columns": (a_st.get(tn) or {}).get("columns", [])[:20],
                            "mcode_preview": (a_q.get(tn) or "")[:220],
                        }
                        for tn in t_names[:8]
                    },
                }
            )
        try:
            ai_pick = ai_identify_fn(student_profile, cand_payload, api_key)
            if isinstance(ai_pick, dict) and ai_pick.get("matched_id") is not None:
                picked_id = int(ai_pick["matched_id"])
                picked_entry = next((c for c in scored[:5] if c["answer"]["id"] == picked_id), None)
                if picked_entry:
                    ai_conf = int(ai_pick.get("confidence") or round(picked_entry["score"] * 100))
                    ai_conf = max(35, min(98, ai_conf))
                    return {
                        "matched_answer": picked_entry["answer"],
                        "confidence_pct": ai_conf,
                        "match_method": "ai_verified",
                        "match_reason": ai_pick.get("reason") or "Gemini AI xác định đúng đề BTCK tương ứng.",
                        "signal_scores": picked_entry["signals"],
                        "top_candidates": top_candidates,
                    }
        except Exception as e:
            logger.warning(f"[BTCK AI Match] Lỗi gọi AI nhận diện đề: {e}")

    # 3. Fallback ngưỡng trung bình nếu không có AI
    if top1["score"] >= 0.28:
        return {
            "matched_answer": top1["answer"],
            "confidence_pct": int(round(top1["score"] * 100)),
            "match_method": "auto_medium",
            "match_reason": (
                f"Khớp gần đúng theo cấu trúc cột ({int(top1['signals']['column'] * 100)}%) "
                f"và M Code ({int(top1['signals']['mcode'] * 100)}%)."
            ),
            "signal_scores": top1["signals"],
            "top_candidates": top_candidates,
        }

    return {
        "matched_answer": None,
        "confidence_pct": int(round(top1["score"] * 100)),
        "match_method": "unmatched",
        "match_reason": "Không tìm thấy đề BTCK phù hợp rõ ràng trong kho đáp án của lớp đã chọn.",
        "signal_scores": top1["signals"],
        "top_candidates": top_candidates,
    }


# =====================================================================
# 3. GHÉP BẢNG & ĐỐI CHIẾU CẤU TRÚC BẢNG + M CODE POWER QUERY
# =====================================================================

def pair_btck_tables(
    student_bundle: dict,
    answer_record: dict,
    clean_code_fn: Callable[[str], str],
    ai_table_map_fn: Optional[Callable[[dict, dict, Optional[str]], dict]] = None,
    api_key: str = "",
) -> Tuple[List[Tuple[str, str]], List[str], List[str]]:
    """Ghép từng bảng học viên với từng bảng đáp án theo tổ hợp: tên bảng + cấu trúc cột + M Code."""
    s_queries = student_bundle.get("queries") or {}
    a_queries = answer_record.get("queries") or {}
    s_tables = (student_bundle.get("structure") or {}).get("tables") or {}
    a_tables = (answer_record.get("structure") or {}).get("tables") or {}

    s_all = sorted(set(s_queries.keys()) | set(s_tables.keys()))
    a_all = sorted(set(a_queries.keys()) | set(a_tables.keys()))

    s_cols_map = _collect_table_column_sets(s_queries, student_bundle.get("structure") or {})
    a_cols_map = _collect_table_column_sets(a_queries, answer_record.get("structure") or {})

    scored_pairs = []
    for s_name in s_all:
        s_alnum = _norm_ident_alnum(s_name)
        s_clean = clean_code_fn(s_queries.get(s_name, ""))
        s_cols = s_cols_map.get(s_name, set())

        for a_name in a_all:
            a_alnum = _norm_ident_alnum(a_name)
            a_clean = clean_code_fn(a_queries.get(a_name, ""))
            a_cols = a_cols_map.get(a_name, set())

            name_sim = 1.0 if (s_alnum and s_alnum == a_alnum) else difflib.SequenceMatcher(None, s_alnum, a_alnum).ratio()
            col_sim = (2.0 * len(s_cols & a_cols) / (len(s_cols) + len(a_cols))) if (s_cols and a_cols) else 0.0
            m_sim = (
                1.0
                if (s_clean and s_clean == a_clean)
                else (difflib.SequenceMatcher(None, s_clean, a_clean).ratio() if (s_clean and a_clean) else 0.0)
            )

            # Điểm tổng hợp ưu tiên cấu trúc cột + tên bảng + M Code
            if s_alnum and s_alnum == a_alnum and s_alnum not in GENERIC_TABLE_NAMES:
                score = 2.0 + 0.5 * col_sim + 0.5 * m_sim
            else:
                score = 0.95 * col_sim + 0.75 * m_sim + (0.9 * name_sim if name_sim >= 0.7 else 0.35 * name_sim)

            scored_pairs.append((score, col_sim, m_sim, name_sim, s_name, a_name))

    scored_pairs.sort(key=lambda x: x[0], reverse=True)

    matched_s: Set[str] = set()
    matched_a: Set[str] = set()
    pairs: List[Tuple[str, str]] = []

    for score, col_sim, m_sim, name_sim, s_name, a_name in scored_pairs:
        if s_name in matched_s or a_name in matched_a:
            continue
        if score >= 0.85 or col_sim >= 0.60 or m_sim >= 0.70 or (name_sim >= 0.85 and _norm_ident_alnum(s_name) not in GENERIC_TABLE_NAMES):
            pairs.append((s_name, a_name))
            matched_s.add(s_name)
            matched_a.add(a_name)

    # AI fallback cho các bảng học viên đặt tên khác hẳn
    unmapped_s_q = {k: s_queries[k] for k in s_all if k not in matched_s and k in s_queries}
    unmapped_a_q = {k: a_queries[k] for k in a_all if k not in matched_a and k in a_queries}
    if unmapped_s_q and unmapped_a_q and ai_table_map_fn and api_key:
        try:
            ai_map = ai_table_map_fn(unmapped_s_q, unmapped_a_q, api_key)
            for s_name, a_name in (ai_map or {}).items():
                if s_name in s_all and a_name in a_all and s_name not in matched_s and a_name not in matched_a:
                    pairs.append((s_name, a_name))
                    matched_s.add(s_name)
                    matched_a.add(a_name)
        except Exception as e:
            logger.warning(f"[BTCK Table Mapping AI] Lỗi: {e}")

    # Ghép vớt nhẹ nếu vẫn còn bảng có tương đồng khá rõ
    for score, col_sim, m_sim, name_sim, s_name, a_name in scored_pairs:
        if s_name in matched_s or a_name in matched_a:
            continue
        if col_sim >= 0.35 or m_sim >= 0.45 or score >= 0.55:
            pairs.append((s_name, a_name))
            matched_s.add(s_name)
            matched_a.add(a_name)

    missing_answer_tables = [a for a in a_all if a not in matched_a]
    extra_student_tables = [s for s in s_all if s not in matched_s]
    return pairs, missing_answer_tables, extra_student_tables


def compare_btck_table_structure(
    student_struct: Optional[dict],
    answer_struct: Optional[dict],
    course: str = "Power Query",
) -> dict:
    """So sánh cấu trúc bảng (tên cột, kiểu dữ liệu, số dòng, và DAX/Schema nếu lớp Power BI)."""
    s_st = student_struct or {}
    a_st = answer_struct or {}

    s_cols = list(s_st.get("columns") or [])
    a_cols = list(a_st.get("columns") or [])
    s_norm = list(s_st.get("norm_columns") or [_norm_ident(c) for c in s_cols])
    a_norm = list(a_st.get("norm_columns") or [_norm_ident(c) for c in a_cols])

    s_types = s_st.get("column_types") or {}
    a_types = a_st.get("column_types") or {}

    # Khớp cột theo chuẩn hóa alnum (chịu được sai khác khoảng trắng/dấu gạch dưới nhẹ)
    s_by_key: Dict[str, Tuple[str, str]] = {}
    for raw, norm in zip(s_cols, s_norm):
        key = _norm_ident_alnum(raw) or norm
        if key not in s_by_key:
            s_by_key[key] = (raw, norm)

    a_by_key: Dict[str, Tuple[str, str]] = {}
    for raw, norm in zip(a_cols, a_norm):
        key = _norm_ident_alnum(raw) or norm
        if key not in a_by_key:
            a_by_key[key] = (raw, norm)

    matched_cols: List[str] = []
    missing_cols: List[str] = []
    extra_cols: List[str] = []
    dtype_mismatches: List[str] = []

    for key, (a_raw, a_n) in a_by_key.items():
        if key in s_by_key:
            s_raw, s_n = s_by_key[key]
            matched_cols.append(a_raw)
            a_dt = a_types.get(a_n, "unknown")
            s_dt = s_types.get(s_n, "unknown")
            if a_dt not in ("unknown", "empty", "mixed") and s_dt not in ("unknown", "empty", "mixed") and a_dt != s_dt:
                dtype_mismatches.append(f"{a_raw} (HV: {s_dt} ≠ Chuẩn: {a_dt})")
        else:
            missing_cols.append(a_raw)

    for key, (s_raw, _) in s_by_key.items():
        if key not in a_by_key:
            extra_cols.append(s_raw)

    # Tính % giống nhau cấu trúc cột
    if a_by_key and s_by_key:
        col_sim = (2.0 * len(matched_cols)) / (len(a_by_key) + len(s_by_key))
        penalty = min(0.25, 0.05 * len(dtype_mismatches))
        sim_pct = max(0, min(100, int(round((col_sim - penalty) * 100))))
    elif not a_by_key and not s_by_key:
        sim_pct = 100
    else:
        sim_pct = 0

    s_rows = s_st.get("row_count")
    a_rows = a_st.get("row_count")

    # Bổ sung so sánh DAX Measure / Calculated Column nếu lớp Power BI và có raw_schema_table
    schema_check = None
    if course == "Power BI" and s_st.get("raw_schema_table") and a_st.get("raw_schema_table"):
        schema_check = compare_table_schema(s_st["raw_schema_table"], a_st["raw_schema_table"])

    issues: List[str] = []
    if missing_cols:
        issues.append(f"Thiếu {len(missing_cols)} cột: {', '.join(missing_cols[:6])}")
    if extra_cols:
        issues.append(f"Dư {len(extra_cols)} cột: {', '.join(extra_cols[:6])}")
    if dtype_mismatches:
        issues.append(f"Lệch kiểu dữ liệu: {', '.join(dtype_mismatches[:4])}")
    if s_rows is not None and a_rows is not None and s_rows != a_rows:
        issues.append(f"Lệch số dòng (Bài làm: {s_rows:,} dòng, Chuẩn: {a_rows:,} dòng)")
    if schema_check and not schema_check.get("is_match"):
        for iss in schema_check.get("issues") or []:
            if not iss.startswith(("Thiếu cột", "Dư cột", "Sai kiểu dữ liệu")):
                issues.append(iss)

    is_exact = len(missing_cols) == 0 and len(extra_cols) == 0 and len(dtype_mismatches) == 0 and (
        schema_check is None or bool(schema_check.get("is_match"))
    )

    if is_exact and (s_rows is None or a_rows is None or s_rows == a_rows):
        row_part = f", {a_rows:,} dòng" if a_rows is not None else ""
        summary = f"Khớp 100% cấu trúc bảng ({len(a_cols)} cột{row_part})"
    elif not a_cols and not s_cols:
        summary = "Chưa trích xuất được danh sách cột để đối chiếu cấu trúc"
    else:
        summary = f"Giống {sim_pct}% cấu trúc ({len(matched_cols)}/{len(a_cols)} cột khớp)"
        if issues:
            summary += f" — {'; '.join(issues)}"

    return {
        "is_exact_match": is_exact,
        "similarity_pct": sim_pct,
        "columns_student": s_cols,
        "columns_answer": a_cols,
        "matched_cols": matched_cols,
        "missing_cols": missing_cols,
        "extra_cols": extra_cols,
        "dtype_mismatches": dtype_mismatches,
        "student_rows": s_rows,
        "answer_rows": a_rows,
        "student_source": s_st.get("source", "unknown"),
        "answer_source": a_st.get("source", "unknown"),
        "schema_check": schema_check,
        "issues": issues,
        "summary": summary,
    }


def compare_btck_mcode(
    student_code: str,
    answer_code: str,
    parse_norm_fn: Callable[[str], Tuple[List[str], Dict[str, str]]],
    diff_fn: Callable[[str, str], Tuple[List[str], List[str], bool]],
    clean_code_fn: Callable[[str], str],
) -> dict:
    """So sánh độ tương đồng M Code Power Query (steps chuẩn hóa + hàm M + diff chi tiết)."""
    if not student_code and not answer_code:
        return {
            "is_identical": True,
            "similarity_pct": 100,
            "student_step_count": 0,
            "answer_step_count": 0,
            "missing_steps": [],
            "extra_steps": [],
            "matched_functions": [],
            "missing_functions": [],
            "extra_functions": [],
            "summary": "Không có Power Query M Code ở cả 2 phía",
        }
    if not student_code:
        a_steps, _ = parse_norm_fn(answer_code)
        a_funcs = extract_mcode_functions(answer_code, include_trivial=False)
        return {
            "is_identical": False,
            "similarity_pct": 0,
            "student_step_count": 0,
            "answer_step_count": len(a_steps),
            "missing_steps": [f"Toàn bộ {len(a_steps)} bước Power Query"],
            "extra_steps": [],
            "matched_functions": [],
            "missing_functions": a_funcs[:8],
            "extra_functions": [],
            "summary": "Bài làm không có Power Query M Code cho bảng này",
        }
    if not answer_code:
        s_steps, _ = parse_norm_fn(student_code)
        return {
            "is_identical": False,
            "similarity_pct": 0,
            "student_step_count": len(s_steps),
            "answer_step_count": 0,
            "missing_steps": [],
            "extra_steps": [],
            "matched_functions": [],
            "missing_functions": [],
            "extra_functions": extract_mcode_functions(student_code, include_trivial=False)[:8],
            "summary": "Đáp án không có M Code cho bảng này",
        }

    s_steps, _ = parse_norm_fn(student_code)
    a_steps, _ = parse_norm_fn(answer_code)
    missing_steps, extra_steps, is_identical = diff_fn(student_code, answer_code)

    s_funcs_raw = extract_mcode_functions(student_code, include_trivial=False)
    a_funcs_raw = extract_mcode_functions(answer_code, include_trivial=False)
    s_func_map = {f.lower(): f for f in s_funcs_raw}
    a_func_map = {f.lower(): f for f in a_funcs_raw}

    matched_funcs = [f for k, f in a_func_map.items() if k in s_func_map]
    missing_funcs = [f for k, f in a_func_map.items() if k not in s_func_map]
    extra_funcs = [f for k, f in s_func_map.items() if k not in a_func_map]

    if is_identical or clean_code_fn(student_code) == clean_code_fn(answer_code):
        sim_pct = 100
        is_identical = True
    else:
        step_sim = difflib.SequenceMatcher(None, s_steps, a_steps).ratio() if (s_steps and a_steps) else 0.0
        func_sim = (
            (2.0 * len(matched_funcs) / (len(s_func_map) + len(a_func_map)))
            if (s_func_map and a_func_map)
            else (1.0 if not s_func_map and not a_func_map else 0.0)
        )
        raw_sim = difflib.SequenceMatcher(None, clean_code_fn(student_code), clean_code_fn(answer_code)).ratio()
        sim_pct = max(0, min(99, int(round((0.55 * step_sim + 0.30 * func_sim + 0.15 * raw_sim) * 100))))

    if is_identical:
        summary = f"Khớp 100% logic M Code ({len(a_steps)} bước)"
    else:
        parts = [f"Giống {sim_pct}% M Code ({len(s_steps)}/{len(a_steps)} bước)"]
        if missing_funcs:
            parts.append(f"thiếu hàm: {', '.join(missing_funcs[:4])}")
        if missing_steps:
            parts.append(f"thiếu/khác bước: {', '.join(missing_steps[:3])}")
        summary = " — ".join(parts)

    return {
        "is_identical": is_identical,
        "similarity_pct": sim_pct,
        "student_step_count": len(s_steps),
        "answer_step_count": len(a_steps),
        "missing_steps": missing_steps[:6],
        "extra_steps": extra_steps[:6],
        "matched_functions": matched_funcs,
        "missing_functions": missing_funcs[:8],
        "extra_functions": extra_funcs[:8],
        "summary": summary,
    }


def compare_btck_submission(
    student_bundle: dict,
    answer_record: dict,
    course: str,
    parse_norm_fn: Callable[[str], Tuple[List[str], Dict[str, str]]],
    diff_fn: Callable[[str, str], Tuple[List[str], List[str], bool]],
    clean_code_fn: Callable[[str], str],
    format_ui_fn: Callable[[str], str],
    ai_table_map_fn: Optional[Callable[[dict, dict, Optional[str]], dict]] = None,
    api_key: str = "",
) -> dict:
    """Đối chiếu toàn diện 1 bài làm BTCK với đề đáp án đã khớp (cấu trúc bảng + M Code + Relationship nếu Power BI)."""
    pairs, missing_tables, extra_tables = pair_btck_tables(
        student_bundle,
        answer_record,
        clean_code_fn=clean_code_fn,
        ai_table_map_fn=ai_table_map_fn,
        api_key=api_key,
    )

    s_queries = student_bundle.get("queries") or {}
    a_queries = answer_record.get("queries") or {}
    s_tables = (student_bundle.get("structure") or {}).get("tables") or {}
    a_tables = (answer_record.get("structure") or {}).get("tables") or {}

    table_comparisons: List[dict] = []
    for s_name, a_name in pairs:
        s_struct = s_tables.get(s_name)
        a_struct = a_tables.get(a_name)
        s_code = s_queries.get(s_name, "")
        a_code = a_queries.get(a_name, "")

        struct_cmp = compare_btck_table_structure(s_struct, a_struct, course=course)
        mcode_cmp = compare_btck_mcode(s_code, a_code, parse_norm_fn, diff_fn, clean_code_fn)

        has_struct = bool(struct_cmp["columns_answer"] or struct_cmp["columns_student"])
        has_mcode = bool(s_code or a_code)
        if has_struct and has_mcode:
            overall_tbl_sim = int(round(0.5 * struct_cmp["similarity_pct"] + 0.5 * mcode_cmp["similarity_pct"]))
        elif has_struct:
            overall_tbl_sim = struct_cmp["similarity_pct"]
        else:
            overall_tbl_sim = mcode_cmp["similarity_pct"]

        table_comparisons.append(
            {
                "table_name": s_name,
                "answer_table_name": a_name,
                "structure_similarity_pct": struct_cmp["similarity_pct"],
                "mcode_similarity_pct": mcode_cmp["similarity_pct"],
                "overall_similarity_pct": overall_tbl_sim,
                "structure_check": struct_cmp,
                "mcode_check": mcode_cmp,
                "student_code": format_ui_fn(s_code) if s_code else "",
                "expected_code": format_ui_fn(a_code) if a_code else "",
                "raw_student_code": s_code,
                "raw_expected_code": a_code,
            }
        )

    # Đối chiếu Relationship nếu lớp Power BI và đáp án có metadata relationship
    rel_check = None
    a_rels = (answer_record.get("structure") or {}).get("relationships") or []
    s_rels = (student_bundle.get("structure") or {}).get("relationships") or []
    if course == "Power BI" and a_rels:
        table_mapping = {s_n: a_n for s_n, a_n in pairs}
        rel_check = compare_relationships(s_rels, a_rels, table_mapping=table_mapping)

    # Tính độ tương đồng trung bình tính trên tổng số bảng đáp án (thiếu bảng = 0%)
    total_answer_tables = max(1, len(pairs) + len(missing_tables))
    avg_struct = int(round(sum(t["structure_similarity_pct"] for t in table_comparisons) / total_answer_tables))
    avg_mcode = int(round(sum(t["mcode_similarity_pct"] for t in table_comparisons) / total_answer_tables))
    overall_sim = int(round(sum(t["overall_similarity_pct"] for t in table_comparisons) / total_answer_tables))

    return {
        "pairs": pairs,
        "missing_tables": missing_tables,
        "extra_tables": extra_tables,
        "table_comparisons": table_comparisons,
        "relationship_check": rel_check,
        "matched_table_count": len(pairs),
        "answer_table_count": len(pairs) + len(missing_tables),
        "avg_structure_similarity_pct": avg_struct,
        "avg_mcode_similarity_pct": avg_mcode,
        "overall_similarity_pct": overall_sim,
    }
