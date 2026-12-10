import datetime
import difflib
import hashlib
import json
import logging
import os
import re
import zipfile
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# shortcut: Excel snapshots store full rows up to 1,500 rows and exact row-hash multisets up to 25,000 rows;
# increase limits or stream to disk if grading >25k-row workbooks.
MAX_EXCEL_ROWS_SCAN = 25000
MAX_EXCEL_ROWS_STORE = 1500
MAX_EXCEL_COLS_SCAN = 100
IGNORED_MODEL_TABLES_PREFIX = ("datetabletemplate", "localdatetable")


def _norm_ident(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip()).lower()


def _norm_ident_alnum(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9\u00C0-\u1EF9]", "", (name or "")).lower()


def _norm_cell(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int,)):
        return str(val)
    if isinstance(val, float):
        if val != val:  # NaN
            return ""
        rounded = round(val, 4)
        if rounded == int(rounded):
            return str(int(rounded))
        return f"{rounded:.4f}".rstrip("0").rstrip(".")
    if isinstance(val, datetime.datetime):
        if val.hour == 0 and val.minute == 0 and val.second == 0:
            return val.strftime("%Y-%m-%d")
        return val.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(val, datetime.date):
        return val.strftime("%Y-%m-%d")
    s = re.sub(r"\s+", " ", str(val).strip())
    # Chuẩn hóa chuỗi số như "10.0" về "10" để tránh lệch format hiển thị Excel
    if re.fullmatch(r"-?\d+\.\d+", s):
        try:
            f = round(float(s), 4)
            return str(int(f)) if f == int(f) else f"{f:.4f}".rstrip("0").rstrip(".")
        except ValueError:
            pass
    return s


def _row_hash(norm_col_names: List[str], row_vals: List[str]) -> str:
    pairs = sorted(zip(norm_col_names, row_vals), key=lambda x: x[0])
    payload = "\x1f".join(f"{k}={v}" for k, v in pairs)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


# =====================================================================
# 1. EXCEL DATA TABLE EXTRACTION & COMPARISON (.xlsx)
# =====================================================================

def extract_excel_tables_snapshot(xlsx_path: str) -> Dict[str, dict]:
    """Đọc dữ liệu thực tế các sheet có dữ liệu trong file .xlsx thành snapshot nhỏ gọn để so sánh."""
    try:
        import openpyxl
    except ImportError:
        logger.warning("[BTVN Compare] openpyxl chưa được cài đặt.")
        return {}

    snapshots: Dict[str, dict] = {}
    wb = None
    try:
        wb = openpyxl.load_workbook(xlsx_path, data_only=True, read_only=True)
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            if getattr(ws, "sheet_state", "visible") == "veryHidden":
                continue

            header_raw: Optional[List[str]] = None
            valid_col_indices: List[int] = []
            norm_cols: List[str] = []
            row_hash_counts: Counter = Counter()
            stored_rows: List[List[str]] = []
            row_count = 0
            truncated = False

            for row_tuple in ws.iter_rows(values_only=True):
                cells = list(row_tuple[:MAX_EXCEL_COLS_SCAN])
                if not any(c is not None and str(c).strip() != "" for c in cells):
                    continue

                if header_raw is None:
                    # Dòng đầu tiên không rỗng là header
                    seen_cols: Dict[str, int] = {}
                    raw_headers: List[str] = []
                    for idx, cell in enumerate(cells):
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
                    header_raw = raw_headers
                    continue

                if row_count >= MAX_EXCEL_ROWS_SCAN:
                    truncated = True
                    break

                vals = [_norm_cell(cells[i]) if i < len(cells) else "" for i in valid_col_indices]
                if not any(vals):
                    continue

                row_count += 1
                row_hash_counts[_row_hash(norm_cols, vals)] += 1
                if len(stored_rows) < MAX_EXCEL_ROWS_STORE:
                    stored_rows.append(vals)

            if header_raw is not None:
                snapshots[sheet_name] = {
                    "sheet_name": sheet_name,
                    "columns": header_raw,
                    "norm_columns": norm_cols,
                    "row_count": row_count,
                    "truncated": truncated,
                    "row_hashes": dict(row_hash_counts),
                    "sample_rows": stored_rows,
                }
    except Exception as e:
        logger.warning(f"[BTVN Compare] Lỗi đọc bảng dữ liệu Excel ({xlsx_path}): {e}")
    finally:
        if wb is not None:
            try:
                wb.close()
            except Exception:
                pass
    return snapshots


def find_matching_table_snapshot(target_name: str, tables_data: Dict[str, dict]) -> Optional[Tuple[str, dict]]:
    """Tìm bảng dữ liệu Excel tương ứng với tên query/bảng."""
    if not tables_data or not target_name:
        return None
    if target_name in tables_data:
        return target_name, tables_data[target_name]

    t_low = _norm_ident(target_name)
    t_alnum = _norm_ident_alnum(target_name)
    for k, v in tables_data.items():
        if _norm_ident(k) == t_low or (t_alnum and _norm_ident_alnum(k) == t_alnum):
            return k, v

    # Fallback: khớp gần đúng tên sheet với tên query (Excel giới hạn tên sheet 31 ký tự)
    best_key = None
    best_score = 0.0
    for k in tables_data:
        k_alnum = _norm_ident_alnum(k)
        if t_alnum and k_alnum and (t_alnum.startswith(k_alnum) or k_alnum.startswith(t_alnum)):
            score = 0.9
        else:
            score = difflib.SequenceMatcher(None, t_alnum, k_alnum).ratio()
        if score > best_score:
            best_score = score
            best_key = k

    if best_key and best_score >= 0.72:
        return best_key, tables_data[best_key]
    return None


def compare_excel_table_snapshots(student_snap: dict, answer_snap: dict) -> dict:
    """So sánh 2 bảng dữ liệu Excel (bỏ qua thứ tự cột & thứ tự dòng)."""
    s_cols = student_snap.get("columns") or []
    a_cols = answer_snap.get("columns") or []
    s_norm = student_snap.get("norm_columns") or [_norm_ident(c) for c in s_cols]
    a_norm = answer_snap.get("norm_columns") or [_norm_ident(c) for c in a_cols]

    s_col_map = dict(zip(s_norm, s_cols))
    a_col_map = dict(zip(a_norm, a_cols))

    s_set = set(s_norm)
    a_set = set(a_norm)
    missing_cols = [a_col_map[c] for c in a_norm if c not in s_set]
    extra_cols = [s_col_map[c] for c in s_norm if c not in a_set]

    s_rows = int(student_snap.get("row_count", 0))
    a_rows = int(answer_snap.get("row_count", 0))

    diff_columns: List[str] = []
    matched_rows = 0
    is_exact_match = False

    if not missing_cols and not extra_cols:
        s_hashes = Counter(student_snap.get("row_hashes") or {})
        a_hashes = Counter(answer_snap.get("row_hashes") or {})
        matched_rows = sum((s_hashes & a_hashes).values())
        if s_rows == a_rows and matched_rows == a_rows:
            is_exact_match = True
        else:
            # Phân tích chi tiết cột nào lệch giá trị trên sample_rows
            s_sample = student_snap.get("sample_rows") or []
            a_sample = answer_snap.get("sample_rows") or []
            if s_sample and a_sample:
                s_idx_map = {col: i for i, col in enumerate(s_norm)}
                a_idx_map = {col: i for i, col in enumerate(a_norm)}
                for col in a_norm:
                    si = s_idx_map[col]
                    ai = a_idx_map[col]
                    s_col_counter = Counter(r[si] if si < len(r) else "" for r in s_sample)
                    a_col_counter = Counter(r[ai] if ai < len(r) else "" for r in a_sample)
                    if s_col_counter != a_col_counter:
                        diff_columns.append(a_col_map[col])

    denom = max(s_rows, a_rows, 1)
    match_ratio = 1.0 if is_exact_match else round(matched_rows / denom, 4)

    issues: List[str] = []
    if missing_cols:
        issues.append(f"Thiếu {len(missing_cols)} cột: {', '.join(missing_cols[:5])}")
    if extra_cols:
        issues.append(f"Dư {len(extra_cols)} cột: {', '.join(extra_cols[:5])}")
    if s_rows != a_rows:
        issues.append(f"Lệch số dòng (Bài làm: {s_rows} dòng, Đáp án: {a_rows} dòng)")
    if not is_exact_match and not missing_cols and not extra_cols:
        mismatched = max(s_rows, a_rows) - matched_rows
        if mismatched > 0:
            col_hint = f" — lệch giá trị tại cột: {', '.join(diff_columns[:5])}" if diff_columns else ""
            issues.append(f"Lệch dữ liệu ở {mismatched}/{max(s_rows, a_rows)} dòng (khớp {matched_rows} dòng){col_hint}")

    summary = (
        f"Khớp 100% dữ liệu bảng ({a_rows} dòng × {len(a_cols)} cột)"
        if is_exact_match
        else ("; ".join(issues) if issues else "Dữ liệu bảng có sai lệch")
    )

    return {
        "is_exact_match": is_exact_match,
        "match_ratio": match_ratio,
        "student_sheet": student_snap.get("sheet_name", ""),
        "answer_sheet": answer_snap.get("sheet_name", ""),
        "student_rows": s_rows,
        "answer_rows": a_rows,
        "student_cols": len(s_cols),
        "answer_cols": len(a_cols),
        "matched_rows": matched_rows,
        "missing_cols": missing_cols,
        "extra_cols": extra_cols,
        "diff_columns": diff_columns,
        "issues": issues,
        "summary": summary,
    }


# =====================================================================
# 2. PBIP / PBIT / PBIX SCHEMA, DAX & RELATIONSHIP COMPARISON
# =====================================================================

def _norm_dax(expr: str) -> str:
    if not expr:
        return ""
    # Bỏ comment DAX (-- ... hoặc // ... hoặc /* ... */)
    cleaned = re.sub(r"/\*.*?\*/", " ", expr, flags=re.DOTALL)
    cleaned = re.sub(r"(--|//).*?$", "", cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().lower()
    # Bỏ dấu nháy đơn quanh tên bảng không chứa khoảng trắng để so công bằng
    cleaned = re.sub(r"'([a-z0-9_]+)'\[", r"\1[", cleaned)
    return cleaned


def _norm_dtype(dtype: str) -> str:
    d = (dtype or "").strip().lower()
    mapping = {
        "int64": "number",
        "double": "number",
        "decimal": "number",
        "currency": "number",
        "whole number": "number",
        "string": "text",
        "datetime": "date",
        "date": "date",
        "boolean": "boolean",
    }
    return mapping.get(d, d or "unknown")


def _extract_tmdl_block_value(lines: List[str], start_idx: int, inline_val: str) -> Tuple[str, int]:
    """Đọc giá trị biểu thức DAX/M trong TMDL (hỗ trợ cả inline, backtick ``` và block thụt lề)."""
    val = inline_val.strip()
    if val.startswith("```"):
        if val.count("```") >= 2:
            return val.split("```")[1].strip(), start_idx + 1
        collected = [val[3:]]
        idx = start_idx + 1
        while idx < len(lines):
            if "```" in lines[idx]:
                collected.append(lines[idx].split("```")[0])
                idx += 1
                break
            collected.append(lines[idx])
            idx += 1
        return "\n".join(collected).strip(), idx

    if val:
        return val, start_idx + 1

    # Multi-line indented expression
    collected = []
    idx = start_idx + 1
    stop_kw = re.compile(
        r"^\s*(?:formatString|lineageTag|annotation|displayFolder|summarizeBy|dataType|sourceColumn|isHidden|changedProperty|measure|column|partition|hierarchy)\b"
    )
    while idx < len(lines):
        if stop_kw.match(lines[idx]):
            break
        collected.append(lines[idx])
        idx += 1
    return "\n".join(collected).strip(), idx


def _parse_tmdl_table_schema(file_path: str) -> Tuple[str, dict]:
    table_name = os.path.splitext(os.path.basename(file_path))[0]
    with open(file_path, "r", encoding="utf-8-sig") as f:
        lines = f.read().splitlines()

    columns: List[dict] = []
    measures: List[dict] = []

    i = 0
    while i < len(lines):
        line = lines[i]
        m_table = re.match(r"^\s*table\s+(.+?)\s*$", line)
        if m_table and i < 5:
            table_name = m_table.group(1).strip().strip("'").strip('"')
            i += 1
            continue

        # Measure: measure 'Name' = expr
        m_measure = re.match(r"^\s*measure\s+('(?:[^']|'')+'|\"[^\"]+\"|[^=\s]+)\s*=\s*(.*)$", line)
        if m_measure:
            m_name = m_measure.group(1).strip().strip("'").strip('"').replace("''", "'")
            expr, next_i = _extract_tmdl_block_value(lines, i, m_measure.group(2))
            measures.append({"name": m_name, "expression": expr})
            i = next_i
            continue

        # Calculated Column: column 'Name' = expr
        m_calc_col = re.match(r"^\s*column\s+('(?:[^']|'')+'|\"[^\"]+\"|[^=\s]+)\s*=\s*(.*)$", line)
        if m_calc_col:
            c_name = m_calc_col.group(1).strip().strip("'").strip('"').replace("''", "'")
            expr, next_i = _extract_tmdl_block_value(lines, i, m_calc_col.group(2))
            dtype = ""
            j = next_i
            while j < len(lines) and not re.match(r"^\s*(?:column|measure|partition|hierarchy)\b", lines[j]):
                m_dt = re.match(r"^\s*dataType:\s*(\S+)", lines[j])
                if m_dt:
                    dtype = m_dt.group(1).strip()
                    break
                j += 1
            if not c_name.startswith("RowNumber-"):
                columns.append({"name": c_name, "dataType": dtype, "expression": expr, "isCalculated": True})
            i = next_i
            continue

        # Regular Column: column 'Name'
        m_col = re.match(r"^\s*column\s+('(?:[^']|'')+'|\"[^\"]+\"|\S+)\s*$", line)
        if m_col:
            c_name = m_col.group(1).strip().strip("'").strip('"').replace("''", "'")
            dtype = ""
            j = i + 1
            while j < len(lines) and not re.match(r"^\s*(?:column|measure|partition|hierarchy)\b", lines[j]):
                m_dt = re.match(r"^\s*dataType:\s*(\S+)", lines[j])
                if m_dt:
                    dtype = m_dt.group(1).strip()
                j += 1
            if not c_name.startswith("RowNumber-"):
                columns.append({"name": c_name, "dataType": dtype, "expression": "", "isCalculated": False})
            i = j
            continue

        i += 1

    return table_name, {"columns": columns, "measures": measures}


def _parse_tmdl_relationships(file_path: str) -> List[dict]:
    with open(file_path, "r", encoding="utf-8-sig") as f:
        content = f.read()

    rels: List[dict] = []
    blocks = re.split(r"^\s*relationship\s+", content, flags=re.MULTILINE)
    for block in blocks[1:]:
        from_m = re.search(r"^\s*fromColumn:\s*(.+)$", block, flags=re.MULTILINE)
        to_m = re.search(r"^\s*toColumn:\s*(.+)$", block, flags=re.MULTILINE)
        if not from_m or not to_m:
            continue

        def _split_ref(ref: str) -> Tuple[str, str]:
            ref = ref.strip()
            m = re.match(r"^'((?:[^']|'')+)'\.(.+)$", ref)
            if m:
                return m.group(1).replace("''", "'"), m.group(2).strip().strip("'").strip('"')
            parts = ref.split(".", 1)
            if len(parts) == 2:
                return parts[0].strip().strip("'").strip('"'), parts[1].strip().strip("'").strip('"')
            return ref, ""

        ft, fc = _split_ref(from_m.group(1))
        tt, tc = _split_ref(to_m.group(1))
        if ft.lower().startswith(IGNORED_MODEL_TABLES_PREFIX) or tt.lower().startswith(IGNORED_MODEL_TABLES_PREFIX):
            continue
        cross_m = re.search(r"^\s*crossFilteringBehavior:\s*(\S+)", block, flags=re.MULTILINE)
        active_m = re.search(r"^\s*isActive:\s*(\S+)", block, flags=re.MULTILINE)
        rels.append(
            {
                "fromTable": ft,
                "fromColumn": fc,
                "toTable": tt,
                "toColumn": tc,
                "crossFilteringBehavior": cross_m.group(1).strip() if cross_m else "oneDirection",
                "isActive": (active_m.group(1).strip().lower() != "false") if active_m else True,
            }
        )
    return rels


def extract_model_schema_from_bim_dict(data: dict) -> dict:
    """Trích xuất Tables (Columns + Calculated Columns + Measures DAX) và Relationships từ model.bim / DataModelSchema."""
    model = data.get("model", data) if isinstance(data, dict) else {}
    tables_out: Dict[str, dict] = {}

    for table in model.get("tables", []) or []:
        t_name = str(table.get("name") or "").strip()
        if not t_name or t_name.lower().startswith(IGNORED_MODEL_TABLES_PREFIX):
            continue

        cols = []
        for col in table.get("columns", []) or []:
            c_name = str(col.get("name") or "").strip()
            if not c_name or c_name.startswith("RowNumber-"):
                continue
            raw_expr = col.get("expression")
            expr = "\n".join(raw_expr) if isinstance(raw_expr, list) else (str(raw_expr) if raw_expr else "")
            cols.append(
                {
                    "name": c_name,
                    "dataType": str(col.get("dataType") or ""),
                    "expression": expr.strip(),
                    "isCalculated": bool(expr.strip() or col.get("type") == "calculated"),
                }
            )

        measures = []
        for ms in table.get("measures", []) or []:
            m_name = str(ms.get("name") or "").strip()
            if not m_name:
                continue
            raw_expr = ms.get("expression")
            expr = "\n".join(raw_expr) if isinstance(raw_expr, list) else (str(raw_expr) if raw_expr else "")
            measures.append({"name": m_name, "expression": expr.strip()})

        tables_out[t_name] = {"columns": cols, "measures": measures}

    rels_out: List[dict] = []
    for rel in model.get("relationships", []) or []:
        ft = str(rel.get("fromTable") or "").strip()
        fc = str(rel.get("fromColumn") or "").strip()
        tt = str(rel.get("toTable") or "").strip()
        tc = str(rel.get("toColumn") or "").strip()
        if not ft or not tt:
            continue
        if ft.lower().startswith(IGNORED_MODEL_TABLES_PREFIX) or tt.lower().startswith(IGNORED_MODEL_TABLES_PREFIX):
            continue
        rels_out.append(
            {
                "fromTable": ft,
                "fromColumn": fc,
                "toTable": tt,
                "toColumn": tc,
                "crossFilteringBehavior": str(rel.get("crossFilteringBehavior") or "oneDirection"),
                "isActive": bool(rel.get("isActive", True)),
            }
        )

    return {"tables": tables_out, "relationships": rels_out}


def extract_datamodel_schema_from_zip(zip_path: str) -> Tuple[Dict[str, str], dict]:
    """Đọc file DataModelSchema (JSON UTF-16LE) từ .pbit hoặc .pbix (nếu có).
    Trả về (m_queries, model_schema).
    """
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            entry = next((n for n in zf.namelist() if n.lower() == "datamodelschema"), None)
            if not entry:
                return {}, {}
            raw = zf.read(entry)
    except Exception:
        return {}, {}

    data = None
    for enc in ("utf-16-le", "utf-16", "utf-8-sig", "utf-8"):
        try:
            text = raw.decode(enc).lstrip("\ufeff")
            data = json.loads(text)
            break
        except Exception:
            continue
    if not isinstance(data, dict):
        return {}, {}

    # Trích M queries
    model = data.get("model", data)
    queries: Dict[str, str] = {}
    for exp in model.get("expressions", []) or []:
        name = exp.get("name")
        raw_expr = exp.get("expression")
        if name and raw_expr:
            queries[name] = ("\n".join(raw_expr) if isinstance(raw_expr, list) else str(raw_expr)).strip()
    for table in model.get("tables", []) or []:
        t_name = table.get("name")
        if not t_name:
            continue
        for part in table.get("partitions", []) or []:
            src = part.get("source") or {}
            if src.get("type", "m").lower() != "m":
                continue
            raw_expr = src.get("expression")
            if raw_expr:
                queries[t_name] = ("\n".join(raw_expr) if isinstance(raw_expr, list) else str(raw_expr)).strip()
                break

    schema = extract_model_schema_from_bim_dict(data)
    return queries, schema


def extract_pbip_model_schema(dataset_dir: str) -> dict:
    """Trích xuất toàn bộ Schema (Columns, DataTypes, Calculated Columns, Measures DAX, Relationships) từ thư mục PBIP."""
    tables: Dict[str, dict] = {}
    relationships: List[dict] = []

    for root_dir, dirs, files in os.walk(dataset_dir):
        dirs[:] = [d for d in dirs if d.lower() not in {"__macosx", ".git"} and not d.startswith(".")]
        for fname in files:
            low = fname.lower()
            fp = os.path.join(root_dir, fname)
            try:
                if low == "model.bim":
                    with open(fp, "r", encoding="utf-8-sig") as f:
                        bim = extract_model_schema_from_bim_dict(json.load(f))
                    tables.update(bim.get("tables") or {})
                    relationships.extend(bim.get("relationships") or [])
                elif low == "relationships.tmdl":
                    relationships.extend(_parse_tmdl_relationships(fp))
                elif low.endswith(".tmdl") and low not in ("model.tmdl", "database.tmdl", "expressions.tmdl", "cultures.tmdl"):
                    # Chỉ đọc file nằm trong thư mục tables hoặc có khai báo table
                    t_name, t_schema = _parse_tmdl_table_schema(fp)
                    if t_name and not t_name.lower().startswith(IGNORED_MODEL_TABLES_PREFIX):
                        if t_schema["columns"] or t_schema["measures"]:
                            tables[t_name] = t_schema
            except Exception as e:
                logger.debug(f"[BTVN Compare] PBIP schema parse error ({fp}): {e}")

    return {"tables": tables, "relationships": relationships}


def compare_table_schema(student_table: dict, answer_table: dict) -> dict:
    """So sánh cột, kiểu dữ liệu, calculated columns và measures DAX giữa 2 bảng PBIP."""
    s_cols = { _norm_ident(c["name"]): c for c in (student_table.get("columns") or []) }
    a_cols = { _norm_ident(c["name"]): c for c in (answer_table.get("columns") or []) }

    missing_cols = [c["name"] for k, c in a_cols.items() if k not in s_cols]
    extra_cols = [c["name"] for k, c in s_cols.items() if k not in a_cols]
    dtype_mismatches = []
    calc_col_diffs = []

    for k, a_c in a_cols.items():
        if k not in s_cols:
            continue
        s_c = s_cols[k]
        a_dt = _norm_dtype(a_c.get("dataType", ""))
        s_dt = _norm_dtype(s_c.get("dataType", ""))
        if a_dt != "unknown" and s_dt != "unknown" and a_dt != s_dt:
            dtype_mismatches.append(f"{a_c['name']} ({s_c.get('dataType')} ≠ {a_c.get('dataType')})")
        if a_c.get("isCalculated") and a_c.get("expression"):
            if _norm_dax(s_c.get("expression", "")) != _norm_dax(a_c.get("expression", "")):
                calc_col_diffs.append(a_c["name"])

    s_ms = { _norm_ident(m["name"]): m for m in (student_table.get("measures") or []) }
    a_ms = { _norm_ident(m["name"]): m for m in (answer_table.get("measures") or []) }

    missing_measures = [m["name"] for k, m in a_ms.items() if k not in s_ms]
    extra_measures = [m["name"] for k, m in s_ms.items() if k not in a_ms]
    diff_measures = []
    for k, a_m in a_ms.items():
        if k not in s_ms:
            continue
        s_m = s_ms[k]
        if _norm_dax(s_m.get("expression", "")) != _norm_dax(a_m.get("expression", "")):
            diff_measures.append(
                {
                    "name": a_m["name"],
                    "student_dax": s_m.get("expression", ""),
                    "answer_dax": a_m.get("expression", ""),
                }
            )

    issues: List[str] = []
    if missing_cols:
        issues.append(f"Thiếu cột: {', '.join(missing_cols[:5])}")
    if extra_cols:
        issues.append(f"Dư cột: {', '.join(extra_cols[:5])}")
    if dtype_mismatches:
        issues.append(f"Sai kiểu dữ liệu: {', '.join(dtype_mismatches[:4])}")
    if calc_col_diffs:
        issues.append(f"Khác công thức Calculated Column: {', '.join(calc_col_diffs[:4])}")
    if missing_measures:
        issues.append(f"Thiếu Measure DAX: {', '.join(missing_measures[:5])}")
    if diff_measures:
        issues.append(f"Khác công thức Measure DAX: {', '.join(m['name'] for m in diff_measures[:5])}")

    is_match = len(issues) == 0
    return {
        "is_match": is_match,
        "missing_cols": missing_cols,
        "extra_cols": extra_cols,
        "dtype_mismatches": dtype_mismatches,
        "calc_col_diffs": calc_col_diffs,
        "missing_measures": missing_measures,
        "extra_measures": extra_measures,
        "diff_measures": diff_measures,
        "issues": issues,
        "summary": "Schema & DAX khớp" if is_match else "; ".join(issues),
    }


def compare_relationships(
    student_rels: List[dict],
    answer_rels: List[dict],
    table_mapping: Optional[Dict[str, str]] = None,
) -> dict:
    """So sánh danh sách Relationship giữa mô hình học viên và đáp án."""
    # Map tên bảng học viên -> tên bảng đáp án chuẩn để không báo oan nếu chỉ khác tên bảng
    s_to_a = {_norm_ident(k): _norm_ident(v) for k, v in (table_mapping or {}).items()}

    def _rel_key(r: dict, apply_map: bool) -> Tuple[str, str, str, str]:
        ft = _norm_ident(r.get("fromTable", ""))
        tt = _norm_ident(r.get("toTable", ""))
        if apply_map:
            ft = s_to_a.get(ft, ft)
            tt = s_to_a.get(tt, tt)
        fc = _norm_ident(r.get("fromColumn", ""))
        tc = _norm_ident(r.get("toColumn", ""))
        # Chuẩn hóa không phân biệt chiều from/to khi kiểm tra cặp kết nối
        endpoints = sorted([(ft, fc), (tt, tc)])
        return endpoints[0][0], endpoints[0][1], endpoints[1][0], endpoints[1][1]

    def _rel_label(r: dict) -> str:
        return f"{r.get('fromTable')}[{r.get('fromColumn')}] → {r.get('toTable')}[{r.get('toColumn')}]"

    s_map = {_rel_key(r, True): r for r in (student_rels or [])}
    a_map = {_rel_key(r, False): r for r in (answer_rels or [])}

    missing = [_rel_label(r) for k, r in a_map.items() if k not in s_map]
    extra = [_rel_label(r) for k, r in s_map.items() if k not in a_map]
    prop_diffs = []
    for k, a_r in a_map.items():
        if k not in s_map:
            continue
        s_r = s_map[k]
        if bool(s_r.get("isActive", True)) != bool(a_r.get("isActive", True)):
            prop_diffs.append(f"{_rel_label(a_r)} (isActive: {s_r.get('isActive')} ≠ {a_r.get('isActive')})")
        elif str(s_r.get("crossFilteringBehavior", "oneDirection")).lower() != str(
            a_r.get("crossFilteringBehavior", "oneDirection")
        ).lower():
            prop_diffs.append(
                f"{_rel_label(a_r)} (chiều lọc: {s_r.get('crossFilteringBehavior')} ≠ {a_r.get('crossFilteringBehavior')})"
            )

    issues: List[str] = []
    if missing:
        issues.append(f"Thiếu Relationship: {'; '.join(missing[:5])}")
    if extra:
        issues.append(f"Dư Relationship: {'; '.join(extra[:5])}")
    if prop_diffs:
        issues.append(f"Sai cấu hình Relationship: {'; '.join(prop_diffs[:4])}")

    is_match = len(issues) == 0
    return {
        "is_match": is_match,
        "student_count": len(student_rels or []),
        "answer_count": len(answer_rels or []),
        "missing": missing,
        "extra": extra,
        "prop_diffs": prop_diffs,
        "issues": issues,
        "summary": f"Khớp {len(a_map)} Relationship" if is_match else "; ".join(issues),
    }


def compare_full_model_schemas(
    student_schema: dict,
    answer_schema: dict,
    table_mapping: Optional[Dict[str, str]] = None,
) -> dict:
    """So sánh toàn bộ Schema/DAX theo từng bảng + Relationships cấp Model."""
    s_tables = student_schema.get("tables") or {}
    a_tables = answer_schema.get("tables") or {}
    mapping = dict(table_mapping or {})

    # Tự ghép thêm các bảng chưa có trong table_mapping (ví dụ bảng Measure thuần không có M Code)
    a_by_norm = {_norm_ident(k): k for k in a_tables}
    for s_name in s_tables:
        if s_name not in mapping:
            a_match = a_by_norm.get(_norm_ident(s_name))
            if a_match:
                mapping[s_name] = a_match

    table_checks: Dict[str, dict] = {}
    matched_a = set()
    for s_name, a_name in mapping.items():
        if s_name in s_tables and a_name in a_tables:
            table_checks[s_name] = compare_table_schema(s_tables[s_name], a_tables[a_name])
            matched_a.add(a_name)

    # Tìm các bảng thuần DAX/Calculated có trong đáp án nhưng học viên thiếu
    missing_model_tables = [a_name for a_name in a_tables if a_name not in matched_a]

    rel_check = compare_relationships(
        student_schema.get("relationships") or [],
        answer_schema.get("relationships") or [],
        table_mapping=mapping,
    )

    return {
        "table_checks": table_checks,
        "relationship_check": rel_check,
        "missing_model_tables": missing_model_tables,
        "mapping": mapping,
    }
