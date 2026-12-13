import asyncio
import base64
import difflib
import io
import json
import logging
import os
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy.orm import Session

from backend.ai_rag import get_gemini_api_key
from backend.btck_matcher import (
    build_btck_bundle,
    compare_btck_submission,
    extract_excel_table_structures,
    extract_pbix_layout_column_hints,
    make_assignment_display_name,
    match_student_to_btck_answer,
)
from backend.btvn_compare import (
    compare_excel_table_snapshots,
    compare_full_model_schemas,
    extract_datamodel_schema_from_zip,
    extract_excel_tables_snapshot,
    extract_pbip_model_schema,
    find_matching_table_snapshot,
)
from backend.btvn_grader import (
    build_deterministic_btck_review,
    grade_batch_with_ai,
    grade_btck_submission_with_ai,
    grade_with_ai,
    grade_with_ai_no_answer,
    identify_btck_assignment_with_ai,
    match_tables_with_ai,
)
from database.db import get_db
from database.models import BtckAnswerFile, BtvnAnswerFile

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/btvn", tags=["BTVN Grader"])

ANSWER_STORAGE_DIR = os.path.join(os.getcwd(), "uploads", "btvn_answers")
os.makedirs(ANSWER_STORAGE_DIR, exist_ok=True)

PBIP_DIR_SUFFIXES = (".dataset", ".semanticmodel")
IGNORED_DIRS = {"__macosx", ".git", "node_modules"}
MAX_ZIP_EXTRACT_BYTES = 200 * 1024 * 1024  # 200 MB chống zip-bomb
MAX_ZIP_FILES = 2000
MAX_GRADE_WORKERS = 4


def _is_ignored_name(name: str) -> bool:
    low = name.lower()
    return name.startswith("~$") or name.startswith(".") or low == "thumbs.db"


def _safe_join(base_dir: str, rel_path: str) -> Optional[str]:
    """Chuẩn hóa đường dẫn upload, chặn path traversal (..)."""
    clean = rel_path.replace("\\", "/").lstrip("/")
    parts = [p for p in clean.split("/") if p and p not in (".", "..")]
    if not parts:
        return None
    full_path = os.path.abspath(os.path.join(base_dir, *parts))
    base_abs = os.path.abspath(base_dir)
    if full_path != base_abs and not full_path.startswith(base_abs + os.sep):
        return None
    return full_path


def _extract_zip_safely(zip_path: str, dest_dir: str) -> None:
    """Giải nén file .zip an toàn (chặn zip-slip & zip-bomb)."""
    total_bytes = 0
    file_count = 0
    os.makedirs(dest_dir, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            parts = [p for p in info.filename.replace("\\", "/").split("/") if p]
            if not parts or any(p.lower() in IGNORED_DIRS for p in parts) or _is_ignored_name(parts[-1]):
                continue
            target = _safe_join(dest_dir, "/".join(parts))
            if not target:
                continue
            file_count += 1
            if file_count > MAX_ZIP_FILES:
                break
            total_bytes += info.file_size
            if total_bytes > MAX_ZIP_EXTRACT_BYTES:
                break
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(info, "r") as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)


def _expand_zips_in_dir(root_dir: str) -> None:
    """Giải nén các file .zip học viên/giáo viên gửi lên thành folder cùng cấp."""
    zip_paths: List[str] = []
    for cur_root, dirs, files in os.walk(root_dir):
        dirs[:] = [d for d in dirs if d.lower() not in IGNORED_DIRS and not d.startswith(".")]
        for fname in files:
            if not _is_ignored_name(fname) and fname.lower().endswith(".zip"):
                zip_paths.append(os.path.join(cur_root, fname))

    for zp in zip_paths:
        target_dir = os.path.splitext(zp)[0]
        try:
            _extract_zip_safely(zp, target_dir)
            os.remove(zp)
        except Exception as e:
            logger.warning(f"[BTVN] Không giải nén được {zp}: {e}")


def extract_creator(zip_path: str, file_name: str = "") -> str:
    creator = "Unknown"
    last_mod = ""
    try:
        with zipfile.ZipFile(zip_path, "r") as z:
            if "docProps/core.xml" in z.namelist():
                root = ET.fromstring(z.read("docProps/core.xml"))
                c_node = root.find(".//{http://purl.org/dc/elements/1.1/}creator")
                if c_node is not None and c_node.text:
                    creator = c_node.text.strip()
                m_node = root.find(".//{http://schemas.openxmlformats.org/package/2006/metadata/core-properties}lastModifiedBy")
                if m_node is not None and m_node.text:
                    last_mod = m_node.text.strip()
    except Exception:
        pass

    if creator.lower() == "admin" or creator == "Unknown":
        if file_name:
            path_parts = file_name.replace("\\", "/").split("/")
            for part in path_parts:
                match = re.search(r"BTVN[-_\s]+([a-zA-ZÀ-ỹ\s]+)", part, re.IGNORECASE)
                if match:
                    extracted = match.group(1).strip()
                    if extracted.lower() not in ["bi", "power bi", "excel", "buổi", "buoi", "data"]:
                        return extracted

        if last_mod and last_mod.lower() != "admin":
            return last_mod

        if file_name:
            return os.path.splitext(os.path.basename(file_name))[0]

    return creator


def _parse_section1_m(section_m_text: str) -> Dict[str, str]:
    queries: Dict[str, str] = {}
    pattern = r'shared\s+(?:#"([^"]+)"|([a-zA-Z0-9_\.]+))\s*='
    matches = list(re.finditer(pattern, section_m_text))
    for i, match in enumerate(matches):
        table_name = match.group(1) or match.group(2)
        start_idx = match.end()
        end_idx = matches[i + 1].start() if i + 1 < len(matches) else len(section_m_text)
        full_steps = section_m_text[start_idx:end_idx].strip()
        if full_steps.endswith(";"):
            full_steps = full_steps[:-1].strip()
        queries[table_name] = full_steps
    return queries


def _parse_section1_m_from_mashup(mashup_bytes: bytes) -> Dict[str, str]:
    if not mashup_bytes or len(mashup_bytes) < 8:
        return {}
    payload_len = struct.unpack("<I", mashup_bytes[4:8])[0]
    inner_zip_bytes = mashup_bytes[8 : 8 + payload_len]
    section_m_text = None
    with zipfile.ZipFile(io.BytesIO(inner_zip_bytes)) as inner_zip:
        for inner_file in inner_zip.namelist():
            if inner_file.lower().endswith("section1.m"):
                section_m_text = inner_zip.read(inner_file).decode("utf-8-sig")
                break
    if not section_m_text:
        return {}
    return _parse_section1_m(section_m_text)


def _parse_tmdl_file(file_path: str, queries: Dict[str, str]) -> None:
    file_tmdl = os.path.basename(file_path)
    with open(file_path, "r", encoding="utf-8-sig") as f:
        content = f.read()

    if file_tmdl.lower() == "expressions.tmdl":
        parts = re.split(r"^\s*expression\s+", content, flags=re.MULTILINE)
        for part in parts[1:]:
            match = re.match(r"([^=]+)=\s*(.*)", part, re.DOTALL)
            if match:
                name = match.group(1).strip().strip("'").strip('"')
                body = match.group(2).strip()
                if body.startswith("```"):
                    pieces = body.split("```")
                    code = pieces[1].strip() if len(pieces) > 1 else body[3:].strip()
                else:
                    code = re.split(
                        r"^\s*(?:annotation|lineageTag|column|measure|queryGroup)\s*[:=]",
                        body,
                        flags=re.MULTILINE,
                    )[0].strip()
                queries[name] = code
    else:
        table_name = os.path.splitext(file_tmdl)[0]
        match = re.search(r"^\s*(?:expression|source)\s*=\s*(.*)", content, re.MULTILINE | re.DOTALL)
        if match:
            body = match.group(1).strip()
            if body.startswith("```"):
                pieces = body.split("```")
                code = pieces[1].strip() if len(pieces) > 1 else body[3:].strip()
            else:
                code = re.split(
                    r"^\s*(?:annotation|lineageTag|column|measure|partition|hierarchy|queryGroup)\s*[:=]",
                    body,
                    flags=re.MULTILINE,
                )[0].strip()
            queries[table_name] = code


def _parse_model_bim(bim_path: str, queries: Dict[str, str]) -> None:
    with open(bim_path, "r", encoding="utf-8-sig") as f:
        data = json.load(f)
    model = data.get("model", data)

    for exp in model.get("expressions", []) or []:
        name = exp.get("name")
        raw_expr = exp.get("expression")
        if name and raw_expr:
            code = "\n".join(raw_expr) if isinstance(raw_expr, list) else str(raw_expr)
            queries[name] = code.strip()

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
                code = "\n".join(raw_expr) if isinstance(raw_expr, list) else str(raw_expr)
                queries[t_name] = code.strip()
                break


# --- Core Extraction Logic ---
def extract_excel_mcode(xlsx_path: str, file_name: str = "") -> tuple:
    creator = extract_creator(xlsx_path, file_name)
    try:
        mashup_bytes = None
        with zipfile.ZipFile(xlsx_path, "r") as outer_zip:
            xml_files = [f for f in outer_zip.namelist() if "customXml/item" in f and f.endswith(".xml")]
            for xml_file in xml_files:
                xml_data = outer_zip.read(xml_file)
                try:
                    root = ET.fromstring(xml_data)
                except ET.ParseError:
                    continue
                mashup_node = None
                for elem in root.iter():
                    if elem.tag.endswith("DataMashup"):
                        mashup_node = elem
                        break
                if mashup_node is not None and mashup_node.text:
                    mashup_bytes = base64.b64decode(mashup_node.text)
                    break

        return _parse_section1_m_from_mashup(mashup_bytes or b""), creator
    except Exception as e:
        logger.warning(f"[BTVN] Excel extract error ({file_name}): {e}")
        return {}, creator


def extract_pbi_file_full(file_path: str, file_name: str) -> Tuple[Dict[str, str], str, dict]:
    """Trích xuất (m_queries, creator, model_schema) từ .pbit hoặc .pbix.
    - Pure Python đọc DataModelSchema (JSON UTF-16LE trong .pbit / .pbix không nén VertiPaq) -> lấy đủ M Code + Schema/DAX/Relationship ngay trên Linux/Render.
    - Nếu thiếu M Code, đọc tiếp DataMashup bằng pure Python.
    - Nếu vẫn thiếu và có cài pbi-tools (Windows), tự động convert sang .pbip tạm (TMDL) để lấy đủ M Code + Schema/DAX/Relationship.
    """
    creator = extract_creator(file_path, file_name)
    queries, model_schema = extract_datamodel_schema_from_zip(file_path)

    if not queries:
        try:
            with zipfile.ZipFile(file_path, "r") as zf:
                mashup_entry = next((n for n in zf.namelist() if n.lower() == "datamashup"), None)
                if mashup_entry:
                    queries = _parse_section1_m_from_mashup(zf.read(mashup_entry))
        except Exception as e:
            logger.debug(f"[BTVN] Direct DataMashup parse failed for {file_name}: {e}")

    if queries and model_schema.get("tables"):
        return queries, creator, model_schema

    # Fallback: tự convert bằng pbi-tools nếu server/máy có cài pbi-tools
    pbi_tools_bin = os.getenv("PBI_TOOLS_PATH", "pbi-tools")
    if not shutil.which(pbi_tools_bin) and not os.path.exists(pbi_tools_bin):
        return queries, creator, model_schema

    temp_workspace = tempfile.mkdtemp()
    try:
        base_name = os.path.basename(file_name or file_path)
        temp_pbix_path = os.path.join(temp_workspace, base_name)
        shutil.copy2(file_path, temp_pbix_path)

        subprocess.run(
            [pbi_tools_bin, "extract", temp_pbix_path, "-modelSerialization", "Tmdl"],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )

        extracted_root = os.path.join(temp_workspace, os.path.splitext(base_name)[0])
        if os.path.isdir(extracted_root):
            tmdl_queries, _ = extract_pbip_mcode(extracted_root)
            tmdl_schema = extract_pbip_model_schema(extracted_root)
            if tmdl_queries:
                queries = tmdl_queries
            if tmdl_schema.get("tables") or tmdl_schema.get("relationships"):
                model_schema = tmdl_schema
    except Exception as e:
        logger.warning(f"[BTVN] pbi-tools auto-convert error ({file_name}): {e}")
    finally:
        shutil.rmtree(temp_workspace, ignore_errors=True)
    return queries, creator, model_schema


def extract_pbix_mcode(pbix_path: str, file_name: str) -> tuple:
    queries, creator, _ = extract_pbi_file_full(pbix_path, file_name)
    return queries, creator


def extract_pbip_mcode(dataset_dir: str) -> tuple:
    creator = "Unknown"
    creator_path = os.path.join(dataset_dir, "creator.txt")
    if os.path.exists(creator_path):
        try:
            with open(creator_path, "r", encoding="utf-8") as f:
                creator = f.read().strip() or "Unknown"
        except Exception:
            pass

    queries: Dict[str, str] = {}
    for root_dir, dirs, files in os.walk(dataset_dir):
        dirs[:] = [d for d in dirs if d.lower() not in IGNORED_DIRS and not d.startswith(".")]
        for fname in files:
            if _is_ignored_name(fname):
                continue
            file_path = os.path.join(root_dir, fname)
            low = fname.lower()
            try:
                if low.endswith(".tmdl"):
                    _parse_tmdl_file(file_path, queries)
                elif low == "model.bim":
                    _parse_model_bim(file_path, queries)
            except Exception as e:
                logger.debug(f"[BTVN] PBIP parse error ({file_path}): {e}")
    return queries, creator


def remove_source_lines(code: str) -> str:
    lines = code.splitlines()
    filtered = []
    skip = False
    for line in lines:
        stripped = line.strip()
        if not skip:
            if re.match(r"^(Source|Nguồn)\s*=", stripped, re.IGNORECASE):
                skip = True
                continue
            filtered.append(line)
        else:
            if re.match(r'^(#"[^"]+"\s*=|[a-zA-Z0-9_]+\s*=)', stripped) or stripped == "in":
                skip = False
                filtered.append(line)
            else:
                continue
    return "\n".join(filtered)


def remove_annotations(code: str) -> str:
    if not code:
        return ""
    return re.sub(r"(?i)\bmeta\s*\[.*?\]", "", code, flags=re.DOTALL)


def format_mcode_for_ui(code: str) -> str:
    if not code:
        return ""
    lines = code.splitlines()
    formatted = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.lower() == "let" or stripped.lower() == "in" or stripped.lower().startswith("in "):
            formatted.append(stripped)
        else:
            formatted.append("    " + stripped)
    return "\n".join(formatted)


def clean_code_for_compare(code: str) -> str:
    if not code:
        return ""
    code = remove_source_lines(code)
    code = remove_annotations(code)
    return re.sub(r"\s+", "", code).lower()


def parse_and_normalize(mcode):
    """Parse M code into normalized step expressions for comparison."""
    if not mcode:
        return [], {}

    mcode = remove_annotations(mcode)
    lines = [l.strip() for l in mcode.splitlines() if l.strip() and l.lower() not in ["let", "in"]]
    norm_steps = []
    norm_to_name = {}
    step_names = []

    for line in lines:
        match = re.match(r'^#?"([^"]+)"\s*=\s*(.*)', line)
        if not match:
            match = re.match(r"^([a-zA-Z0-9_]+)\s*=\s*(.*)", line)
        if match:
            step_names.append(match.group(1))

    step_names.sort(key=len, reverse=True)

    changed_type_re = re.compile(r"table\.transformcolumntypes\s*\(", re.IGNORECASE)
    column_list_re = re.compile(
        r"(table\.(?:reordercolumns|selectcolumns|removecolumns|removematchingrows))\s*\(",
        re.IGNORECASE,
    )

    def sort_column_args(expr):
        def sort_braces(m):
            inner = m.group(1)
            items = [x.strip() for x in inner.split(",")]
            items.sort(key=lambda x: x.lower())
            return "{" + ", ".join(items) + "}"

        return re.sub(r"\{([^{}]+)\}", sort_braces, expr)

    for line in lines:
        match = re.match(r'^#?"([^"]+)"\s*=\s*(.*)', line)
        if not match:
            match = re.match(r"^([a-zA-Z0-9_]+)\s*=\s*(.*)", line)

        if match:
            name = match.group(1)
            expr = match.group(2)

            if expr.endswith(","):
                expr = expr[:-1].strip()

            for sname in step_names:
                expr = expr.replace(f'#"{sname}"', "__STEP__")
                if re.match(r"^[a-zA-Z0-9_]+$", sname):
                    expr = re.sub(rf"\b{re.escape(sname)}\b", "__STEP__", expr)

            expr = re.sub(r"\s+", " ", expr).strip()
            expr_lower = expr.lower()

            if changed_type_re.search(expr_lower):
                name_lower = name.lower()
                if any(kw in name_lower for kw in ["changed type", "đã thay đổi loại", "changedtype", "đổi kiểu"]):
                    continue

            if column_list_re.search(expr_lower):
                expr_lower = sort_column_args(expr_lower)

            norm_steps.append(expr_lower)
            if expr_lower not in norm_to_name:
                norm_to_name[expr_lower] = name

    return norm_steps, norm_to_name


def get_diff_feedback(student_code: str, expected_code: str) -> tuple:
    if not student_code or not expected_code:
        return [], [], False

    s_steps, s_map = parse_and_normalize(student_code)
    e_steps, e_map = parse_and_normalize(expected_code)

    if s_steps == e_steps:
        return [], [], True

    diff = list(difflib.ndiff(e_steps, s_steps))
    missing = []
    extra = []

    for line in diff:
        if line.startswith("- "):
            expr = line[2:]
            name = e_map.get(expr, expr)
            if len(name) > 50:
                name = name[:50] + "..."
            if name not in missing:
                missing.append(name)
        elif line.startswith("+ "):
            expr = line[2:]
            name = s_map.get(expr, expr)
            if len(name) > 50:
                name = name[:50] + "..."
            if name not in extra:
                extra.append(name)

    return missing, extra, False


def format_diff_message(missing: list, extra: list) -> str:
    msg = ""
    if missing:
        missing_str = ", ".join(missing[:2])
        if len(missing) > 2:
            missing_str += " và một số bước khác"
        msg += f"\n  - Lỗi: Bạn đang thực hiện thiếu bước '{missing_str}'"
    if extra:
        extra_str = ", ".join(extra[:2])
        if len(extra) > 2:
            extra_str += " và một số bước khác"
        msg += f"\n  - Lỗi: Dư hoặc làm sai ở bước '{extra_str}'"
    return msg


def filter_queries(queries: dict) -> dict:
    valid = {}
    for table_name, full_steps in queries.items():
        name_lower = table_name.strip().lower()
        steps_clean = full_steps.strip()
        if not steps_clean or steps_clean.isspace():
            continue

        if name_lower.startswith("datetabletemplate") or name_lower.startswith("localdatetable"):
            continue

        is_transform_sample = "transform sample file" in name_lower or "biến đổi tệp mẫu" in name_lower
        is_bad_name = (
            re.match(r"^(sample file|tệp mẫu|transform file|chuyển đổi tệp|chuyển đổi tệp mẫu)(\s*\(\d+\))?$", name_lower)
            is not None
            or name_lower.startswith("parameter")
            or name_lower.startswith("tham số")
        )
        is_binary_function = bool(re.search(r"\(\s*Parameter\d*\s+as\s+binary\s*\)\s*=>", steps_clean))
        is_sample_binding = "FunctionQueryBinding" in steps_clean
        is_param_query = "isparameterquery=true" in steps_clean.lower()

        if is_bad_name or is_binary_function or is_sample_binding or is_param_query:
            if not is_transform_sample:
                continue

        valid[table_name] = full_steps
    return valid


def process_queries_for_records(
    student_queries: dict,
    answer_queries: dict,
    display_name: str,
    file_type: str,
    records: list,
    creator: str = "Unknown",
    api_key: Optional[str] = None,
    ai_cache: Optional[Dict[Tuple[str, str], dict]] = None,
    ai_cache_lock: Optional[threading.Lock] = None,
    student_tables_data: Optional[Dict[str, dict]] = None,
    answer_tables_data: Optional[Dict[str, dict]] = None,
    student_schema: Optional[dict] = None,
    answer_schema: Optional[dict] = None,
):
    valid_s_queries = filter_queries(student_queries)
    file_type_label = (
        "Power BI Project (.pbip)"
        if file_type == ".pbip"
        else ("Power BI Template (.pbit)" if file_type == ".pbit" else ("Power BI" if file_type == ".pbix" else "Excel"))
    )

    def _cache_get(k: Tuple[str, str]) -> Optional[dict]:
        if ai_cache is None:
            return None
        if ai_cache_lock:
            with ai_cache_lock:
                return ai_cache.get(k)
        return ai_cache.get(k)

    def _cache_set(k: Tuple[str, str], val: dict) -> None:
        if ai_cache is None:
            return
        if ai_cache_lock:
            with ai_cache_lock:
                ai_cache[k] = val
        else:
            ai_cache[k] = val

    # ===== CASE 1: No answer key → batch AI evaluation (1 call/file thay vì N call/bảng) =====
    if not answer_queries:
        to_grade = []
        cached_map: Dict[str, dict] = {}
        for s_name, f_steps in valid_s_queries.items():
            ckey = (clean_code_for_compare(f_steps), "")
            hit = _cache_get(ckey)
            if hit:
                cached_map[s_name] = hit
            else:
                to_grade.append({"table_name": s_name, "student_code": f_steps, "expected_code": ""})

        ai_results_map: Dict[str, dict] = {}
        if to_grade:
            try:
                batch_results = grade_batch_with_ai(to_grade, api_key=api_key)
                if batch_results:
                    for r in batch_results:
                        t_key = str(r.get("table_name", "")).strip().lower()
                        if t_key:
                            ai_results_map[t_key] = r
            except Exception as e:
                logger.warning(f"[BTVN No-Answer Batch AI] Lỗi: {e}")

        for s_name, f_steps in valid_s_queries.items():
            status = "Chưa có đáp án"
            feedback = ""
            ai_result = cached_map.get(s_name) or ai_results_map.get(s_name.strip().lower())
            if ai_result and "status" in ai_result and "feedback" in ai_result:
                status = ai_result["status"]
                feedback = ai_result["feedback"]
                _cache_set((clean_code_for_compare(f_steps), ""), {"status": status, "feedback": feedback})

            records.append(
                {
                    "id": f"{display_name}_{s_name}",
                    "student_file": display_name,
                    "creator": creator,
                    "file_type": file_type_label,
                    "table_name": s_name,
                    "status": status,
                    "feedback": feedback,
                    "student_code": format_mcode_for_ui(remove_annotations(remove_source_lines(f_steps))),
                    "expected_code": "",
                    "diff_msg": "",
                }
            )
        return

    # ===== CASE 2: Has answer key → 3-tier deterministic/AI grading =====
    scores = []
    for s_name, s_code in valid_s_queries.items():
        s_clean = clean_code_for_compare(s_code)
        s_name_clean = re.sub(r"[^a-zA-Z0-9]", "", s_name).lower()

        for a_name, a_code in answer_queries.items():
            a_clean = clean_code_for_compare(a_code)
            a_name_clean = re.sub(r"[^a-zA-Z0-9]", "", a_name).lower()

            sim = 1.0 if (s_clean == a_clean and s_clean) else difflib.SequenceMatcher(None, s_clean, a_clean).ratio()
            name_sim = difflib.SequenceMatcher(None, s_name.lower(), a_name.lower()).ratio()
            name_sim_clean = difflib.SequenceMatcher(None, s_name_clean, a_name_clean).ratio()
            best_name_sim = max(name_sim, name_sim_clean)

            if s_name_clean == a_name_clean and s_name_clean != "":
                final_score = sim + 3.0
            elif best_name_sim > 0.8:
                final_score = sim + best_name_sim * 2.0
            elif best_name_sim > 0.6:
                final_score = sim + best_name_sim * 1.0
            else:
                final_score = sim + best_name_sim * 0.5

            scores.append((final_score, sim, s_name, a_name))

    scores.sort(key=lambda x: x[0], reverse=True)

    matched_s = set()
    matched_a = set()
    pairs = []

    for score, raw_sim, s_name, a_name in scores:
        if s_name not in matched_s and a_name not in matched_a:
            if score >= 1.2 or raw_sim > 0.85:
                pairs.append((s_name, a_name, raw_sim))
                matched_s.add(s_name)
                matched_a.add(a_name)

    unmapped_s = {k: v for k, v in valid_s_queries.items() if k not in matched_s}
    unmapped_a = {k: v for k, v in answer_queries.items() if k not in matched_a}

    if unmapped_s and unmapped_a:
        try:
            ai_mapping = match_tables_with_ai(unmapped_s, unmapped_a, api_key=api_key)
            for s_name, a_name in ai_mapping.items():
                if s_name in valid_s_queries and a_name in answer_queries and s_name not in matched_s and a_name not in matched_a:
                    raw_sim = next((p[1] for p in scores if p[2] == s_name and p[3] == a_name), 0.0)
                    pairs.append((s_name, a_name, raw_sim))
                    matched_s.add(s_name)
                    matched_a.add(a_name)
        except Exception as e:
            logger.warning(f"[Hybrid Mapping] Lỗi gọi AI: {e}")

    for score, raw_sim, s_name, a_name in scores:
        if s_name not in matched_s and a_name not in matched_a:
            if score >= 0.1 or raw_sim >= 0.05:
                pairs.append((s_name, a_name, raw_sim))
                matched_s.add(s_name)
                matched_a.add(a_name)

    tier_a = []
    tier_c = []
    unmatched = []
    data_checks_by_table: Dict[str, dict] = {}
    table_mapping: Dict[str, str] = {s_n: a_n for s_n, a_n, _ in pairs}

    # So sánh Schema / DAX / Relationships cho PBIP / PBIT / PBIX nếu cả hai phía có metadata
    schema_comparison = None
    if student_schema and answer_schema and (answer_schema.get("tables") or answer_schema.get("relationships")):
        schema_comparison = compare_full_model_schemas(student_schema, answer_schema, table_mapping=table_mapping)

    for s_name, f_steps in valid_s_queries.items():
        match = next((p for p in pairs if p[0] == s_name), None)
        if not match:
            unmatched.append(s_name)
            continue

        a_name = match[1]
        expected_mcode = answer_queries[a_name]

        # So sánh trực tiếp dữ liệu bảng Excel (nếu có)
        d_check = None
        if student_tables_data and answer_tables_data:
            s_snap_match = find_matching_table_snapshot(s_name, student_tables_data)
            a_snap_match = find_matching_table_snapshot(a_name, answer_tables_data)
            if s_snap_match and a_snap_match:
                d_check = compare_excel_table_snapshots(s_snap_match[1], a_snap_match[1])
                data_checks_by_table[s_name] = d_check

        name_reminder = ""
        if s_name.lower() != a_name.lower():
            name_reminder = f"\n- Lưu ý: Chị nhớ đổi lại tên bảng thành '{a_name}' cho đúng yêu cầu nhé!"

        if clean_code_for_compare(f_steps) == clean_code_for_compare(expected_mcode):
            tier_a.append((s_name, a_name, f_steps, expected_mcode, name_reminder, False))
            continue

        _, _, is_identical = get_diff_feedback(f_steps, expected_mcode)
        if is_identical:
            tier_a.append((s_name, a_name, f_steps, expected_mcode, name_reminder, False))
        elif d_check and d_check.get("is_exact_match"):
            # Dù M Code khác cách viết, bảng dữ liệu đầu ra khớp 100% -> Đúng hoàn toàn (không tốn AI)
            tier_a.append((s_name, a_name, f_steps, expected_mcode, name_reminder, True))
        else:
            tier_c.append((s_name, a_name, f_steps, expected_mcode, name_reminder))

    def _apply_schema_check(table_name: str, status: str, feedback: str) -> Tuple[str, str, Optional[dict]]:
        if not schema_comparison:
            return status, feedback, None
        s_chk = (schema_comparison.get("table_checks") or {}).get(table_name)
        if not s_chk:
            return status, feedback, None
        if not s_chk.get("is_match"):
            issue_lines = "\n".join(f"- Schema/DAX: {iss}" for iss in (s_chk.get("issues") or []))
            if status.startswith("Đúng hoàn toàn"):
                status = "Sai logic/Sai steps"
                feedback = issue_lines
            else:
                feedback = f"{feedback}\n{issue_lines}" if feedback else issue_lines
        return status, feedback, s_chk

    for s_name, a_name, f_steps, expected_mcode, name_reminder, matched_by_data in tier_a:
        d_check = data_checks_by_table.get(s_name)
        status = "Đúng hoàn toàn"
        if matched_by_data and d_check:
            feedback = f"- Bài làm cho kết quả dữ liệu bảng đầu ra chính xác 100% ({d_check['answer_rows']} dòng × {d_check['answer_cols']} cột).{name_reminder}"
        else:
            feedback = f"- Bài làm đã thực hiện chính xác các bước.{name_reminder}"
            if d_check and not d_check.get("is_exact_match"):
                status = "Đúng hoàn toàn (Lệch cực nhỏ)"
                feedback += f"\n- Lưu ý dữ liệu bảng đầu ra đang lệch ({d_check['summary']}). Chị nhớ bấm Refresh lại bảng nhé!"

        status, feedback, s_chk = _apply_schema_check(s_name, status, feedback)
        records.append(
            {
                "id": f"{display_name}_{s_name}",
                "student_file": display_name,
                "creator": creator,
                "file_type": file_type_label,
                "table_name": s_name,
                "status": status,
                "feedback": feedback,
                "student_code": format_mcode_for_ui(remove_annotations(remove_source_lines(f_steps))),
                "expected_code": format_mcode_for_ui(remove_annotations(remove_source_lines(expected_mcode))),
                "diff_msg": " [Khớp 100% dữ liệu bảng]" if matched_by_data else "",
                "data_check": d_check,
                "schema_check": s_chk,
            }
        )

    if tier_c:
        cached_results: Dict[str, dict] = {}
        batch_input = []
        for s_name, a_name, f_steps, expected_mcode, _ in tier_c:
            d_check = data_checks_by_table.get(s_name)
            diff_hint = d_check["summary"] if (d_check and not d_check.get("is_exact_match")) else ""
            ckey = (clean_code_for_compare(f_steps), clean_code_for_compare(expected_mcode))
            hit = _cache_get(ckey) if not diff_hint else None
            if hit:
                cached_results[s_name] = hit
            else:
                batch_input.append(
                    {
                        "table_name": s_name,
                        "student_code": f_steps,
                        "expected_code": expected_mcode,
                        "data_diff_hint": diff_hint,
                    }
                )

        ai_results_map: Dict[str, dict] = {}
        if batch_input:
            try:
                batch_results = grade_batch_with_ai(batch_input, api_key=api_key)
                if batch_results:
                    for r in batch_results:
                        t_key = str(r.get("table_name", "")).strip().lower()
                        if t_key:
                            ai_results_map[t_key] = r
            except Exception as e:
                logger.warning(f"[Batch AI] Lỗi: {e}")

        for s_name, a_name, f_steps, expected_mcode, name_reminder in tier_c:
            d_check = data_checks_by_table.get(s_name)
            ai_result = cached_results.get(s_name) or ai_results_map.get(s_name.strip().lower())

            if ai_result and "status" in ai_result and "feedback" in ai_result:
                status = ai_result["status"]
                feedback = ai_result["feedback"]
                if not d_check or d_check.get("is_exact_match"):
                    ckey = (clean_code_for_compare(f_steps), clean_code_for_compare(expected_mcode))
                    _cache_set(ckey, {"status": status, "feedback": feedback})
                if name_reminder:
                    feedback += name_reminder
                diff_msg = " [AI]"
            else:
                missing, extra, _ = get_diff_feedback(f_steps, expected_mcode)
                diff_msg = format_diff_message(missing, extra)
                status = "Sai logic/Sai steps"
                feedback = (
                    f"- Lỗi sai: Bảng '{s_name}' đang thực hiện thiếu hoặc sai bước so với đáp án '{a_name}'."
                    f"{diff_msg}{name_reminder}\n- Cách sửa: Bạn hãy xem lại và chỉnh sửa nhé!"
                )

            if d_check and not d_check.get("is_exact_match"):
                feedback += f"\n- Đối chiếu dữ liệu bảng: {d_check['summary']}"
                if status == "Đúng hoàn toàn":
                    status = "Sai logic/Sai steps"

            status, feedback, s_chk = _apply_schema_check(s_name, status, feedback)
            records.append(
                {
                    "id": f"{display_name}_{s_name}",
                    "student_file": display_name,
                    "creator": creator,
                    "file_type": file_type_label,
                    "table_name": s_name,
                    "status": status,
                    "feedback": feedback,
                    "student_code": format_mcode_for_ui(remove_annotations(remove_source_lines(f_steps))),
                    "expected_code": format_mcode_for_ui(remove_annotations(remove_source_lines(expected_mcode))),
                    "diff_msg": diff_msg,
                    "data_check": d_check,
                    "schema_check": s_chk,
                }
            )

    for s_name in unmatched:
        f_steps = valid_s_queries[s_name]
        records.append(
            {
                "id": f"{display_name}_{s_name}",
                "student_file": display_name,
                "creator": creator,
                "file_type": file_type_label,
                "table_name": s_name,
                "status": "Tên bảng sai/Dư bảng",
                "feedback": (
                    f"- Bảng '{s_name}': Bảng này không khớp với bất kỳ bảng nào trong đáp án. "
                    "Có thể bạn đặt sai tên hoặc bảng này dư thừa.\n"
                    "- Cách sửa: Kiểm tra lại tên bảng cho đúng với yêu cầu bài tập nhé!"
                ),
                "student_code": format_mcode_for_ui(remove_annotations(remove_source_lines(f_steps))),
                "expected_code": "",
                "diff_msg": "",
                "data_check": None,
                "schema_check": None,
            }
        )

    # Bổ sung kiểm tra cấp Mô hình cho PBIP/PBIT: Bảng Measure thuần không có M Code + Relationships
    if schema_comparison:
        extra_table_checks = schema_comparison.get("table_checks") or {}
        for t_name, s_chk in extra_table_checks.items():
            if t_name in valid_s_queries:
                continue
            status = "Đúng hoàn toàn" if s_chk.get("is_match") else "Sai logic/Sai steps"
            feedback = (
                "- Schema & công thức DAX của bảng đã chính xác."
                if s_chk.get("is_match")
                else "\n".join(f"- {iss}" for iss in (s_chk.get("issues") or []))
            )
            records.append(
                {
                    "id": f"{display_name}_schema_{t_name}",
                    "student_file": display_name,
                    "creator": creator,
                    "file_type": file_type_label,
                    "table_name": f"{t_name} (Schema/DAX)",
                    "status": status,
                    "feedback": feedback,
                    "student_code": "",
                    "expected_code": "",
                    "diff_msg": " [Schema/DAX]",
                    "data_check": None,
                    "schema_check": s_chk,
                }
            )

        rel_check = schema_comparison.get("relationship_check") or {}
        missing_model_tables = schema_comparison.get("missing_model_tables") or []
        has_rel_answer = (rel_check.get("answer_count") or 0) > 0
        if (has_rel_answer and not rel_check.get("is_match")) or missing_model_tables:
            model_issues: List[str] = []
            if missing_model_tables:
                model_issues.append(f"- Thiếu bảng trong Model: {', '.join(missing_model_tables[:6])}")
            for iss in rel_check.get("issues") or []:
                model_issues.append(f"- {iss}")
            records.append(
                {
                    "id": f"{display_name}_model_relationships",
                    "student_file": display_name,
                    "creator": creator,
                    "file_type": file_type_label,
                    "table_name": "[Model: Relationships]",
                    "status": "Sai logic/Sai steps",
                    "feedback": "\n".join(model_issues),
                    "student_code": "",
                    "expected_code": "",
                    "diff_msg": " [Model]",
                    "data_check": None,
                    "schema_check": {
                        "is_match": False,
                        "issues": rel_check.get("issues") or [],
                        "summary": rel_check.get("summary") or "",
                        "relationship_check": rel_check,
                        "missing_model_tables": missing_model_tables,
                    },
                }
            )
        elif has_rel_answer and rel_check.get("is_match"):
            records.append(
                {
                    "id": f"{display_name}_model_relationships",
                    "student_file": display_name,
                    "creator": creator,
                    "file_type": file_type_label,
                    "table_name": "[Model: Relationships]",
                    "status": "Đúng hoàn toàn",
                    "feedback": f"- Đã nối chính xác {rel_check.get('answer_count')} Relationship trong mô hình.",
                    "student_code": "",
                    "expected_code": "",
                    "diff_msg": " [Model]",
                    "data_check": None,
                    "schema_check": {
                        "is_match": True,
                        "issues": [],
                        "summary": rel_check.get("summary") or "",
                        "relationship_check": rel_check,
                    },
                }
            )


def _discover_submission_items(temp_input: str) -> List[Tuple[str, str, str]]:
    """Quét toàn bộ thư mục upload (hỗ trợ nhiều folder con, .Dataset, .SemanticModel, model.bim, .tmdl, .pbix, .xlsx).
    Trả về danh sách (item_type: '.pbip'|'.pbix'|'.xlsx', full_path, display_name).
    """
    items: List[Tuple[str, str, str]] = []
    pbip_roots: List[str] = []

    def _under_pbip(path: str) -> bool:
        return any(path == pr or path.startswith(pr + os.sep) for pr in pbip_roots)

    for root_dir, dirs, files in os.walk(temp_input):
        dirs[:] = sorted(d for d in dirs if d.lower() not in IGNORED_DIRS and not d.startswith("."))
        if _under_pbip(root_dir):
            dirs[:] = []
            continue

        # 1. Nhận diện thư mục .Dataset / .SemanticModel
        remaining_dirs = []
        for d in dirs:
            full_d = os.path.join(root_dir, d)
            if d.lower().endswith(PBIP_DIR_SUFFIXES):
                pbip_roots.append(full_d)
                display_name = os.path.relpath(full_d, temp_input).replace("\\", "/")
                items.append((".pbip", full_d, display_name))
            else:
                remaining_dirs.append(d)
        dirs[:] = remaining_dirs

        # 2. Nhận diện thư mục PBIP tự đặt tên (chứa trực tiếp model.bim hoặc *.tmdl)
        clean_files = sorted(f for f in files if not _is_ignored_name(f))
        has_pbip_files = any(f.lower() == "model.bim" or f.lower().endswith(".tmdl") for f in clean_files)
        if has_pbip_files:
            # Nếu đang ở trong thư mục con `tables/` hoặc `definition/`, gom lên thư mục bài làm cha hợp lý
            project_dir = root_dir
            parent_name = os.path.basename(project_dir).lower()
            if parent_name == "tables" and os.path.basename(os.path.dirname(project_dir)).lower() == "definition":
                project_dir = os.path.dirname(os.path.dirname(project_dir))
            elif parent_name == "definition":
                project_dir = os.path.dirname(project_dir)

            if not _under_pbip(project_dir) and os.path.abspath(project_dir) != os.path.abspath(temp_input):
                pbip_roots.append(project_dir)
                display_name = os.path.relpath(project_dir, temp_input).replace("\\", "/")
                items.append((".pbip", project_dir, display_name))
                dirs[:] = []
                continue
            elif not _under_pbip(root_dir):
                pbip_roots.append(root_dir)
                display_name = os.path.relpath(root_dir, temp_input).replace("\\", "/")
                if display_name == ".":
                    display_name = "PBIP_Project"
                items.append((".pbip", root_dir, display_name))
                continue

        # 3. Nhận diện file đơn lẻ .pbix / .pbit / .xlsx
        for fname in clean_files:
            ext = os.path.splitext(fname)[1].lower()
            if ext not in (".pbix", ".pbit", ".xlsx"):
                continue
            file_path = os.path.join(root_dir, fname)
            if _under_pbip(file_path):
                continue
            display_name = os.path.relpath(file_path, temp_input).replace("\\", "/")
            items.append((ext, file_path, display_name))

    return items


def _extract_answer_bundle(target_path: str) -> Tuple[Dict[str, str], dict]:
    """Trích xuất (m_queries, model_meta) từ file/thư mục đáp án.
    model_meta = {"tables_data": {sheet: snapshot}, "model_schema": {"tables": ..., "relationships": ...}}
    """
    extracted_queries: Dict[str, str] = {}
    tables_data: Dict[str, dict] = {}
    model_tables: Dict[str, dict] = {}
    model_rels: List[dict] = []

    def _merge_schema(schema: dict) -> None:
        if not schema:
            return
        model_tables.update(schema.get("tables") or {})
        model_rels.extend(schema.get("relationships") or [])

    if os.path.isdir(target_path):
        _expand_zips_in_dir(target_path)
        if target_path.lower().endswith(PBIP_DIR_SUFFIXES):
            q, _ = extract_pbip_mcode(target_path)
            for k, v in q.items():
                if v and not v.isspace():
                    extracted_queries[k] = v
            _merge_schema(extract_pbip_model_schema(target_path))
        else:
            for item_type, item_path, display_name in _discover_submission_items(target_path):
                if item_type == ".pbip":
                    q, _ = extract_pbip_mcode(item_path)
                    _merge_schema(extract_pbip_model_schema(item_path))
                elif item_type in (".pbix", ".pbit"):
                    q, _, sc = extract_pbi_file_full(item_path, display_name)
                    _merge_schema(sc)
                else:
                    q, _ = extract_excel_mcode(item_path, display_name)
                    tables_data.update(extract_excel_tables_snapshot(item_path))
                for k, v in q.items():
                    if v and not v.isspace():
                        extracted_queries[k] = v
    elif os.path.isfile(target_path):
        ext = os.path.splitext(target_path)[1].lower()
        q = {}
        if ext in (".pbix", ".pbit"):
            q, _, sc = extract_pbi_file_full(target_path, os.path.basename(target_path))
            _merge_schema(sc)
        elif ext == ".xlsx":
            q, _ = extract_excel_mcode(target_path, target_path)
            tables_data.update(extract_excel_tables_snapshot(target_path))
        elif ext == ".zip":
            tmp_dir = tempfile.mkdtemp()
            try:
                _extract_zip_safely(target_path, tmp_dir)
                return _extract_answer_bundle(tmp_dir)
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)
        for k, v in q.items():
            if v and not v.isspace():
                extracted_queries[k] = v

    model_meta: dict = {}
    if tables_data:
        model_meta["tables_data"] = tables_data
    if model_tables or model_rels:
        model_meta["model_schema"] = {"tables": model_tables, "relationships": model_rels}

    return filter_queries(extracted_queries), model_meta


def _extract_queries_from_path(target_path: str) -> Dict[str, str]:
    queries, _ = _extract_answer_bundle(target_path)
    return queries


def _grade_single_item(
    item: Tuple[str, str, str],
    answer_queries: Dict[str, str],
    api_key: str,
    ai_cache: Dict[Tuple[str, str], dict],
    ai_cache_lock: threading.Lock,
    answer_meta: Optional[dict] = None,
) -> List[Dict[str, Any]]:
    item_type, item_path, display_name = item
    item_records: List[Dict[str, Any]] = []
    answer_tables_data = (answer_meta or {}).get("tables_data") or {}
    answer_schema = (answer_meta or {}).get("model_schema") or {}

    if item_type == ".pbip":
        queries, creator = extract_pbip_mcode(item_path)
        student_schema = extract_pbip_model_schema(item_path)
        if creator == "Unknown":
            creator = extract_creator("", display_name)
        if not queries and not (student_schema.get("tables") or student_schema.get("relationships")):
            item_records.append(
                {
                    "id": f"{display_name}_error",
                    "student_file": display_name,
                    "creator": creator,
                    "file_type": "Power BI Project (.pbip)",
                    "table_name": "(Không có Query)",
                    "status": "Lỗi/Không có Code",
                    "feedback": "Không tìm thấy file model.bim/.tmdl hoặc không có M Code trong thư mục này.",
                    "student_code": "",
                    "expected_code": "",
                    "diff_msg": "",
                }
            )
            return item_records
        process_queries_for_records(
            queries,
            answer_queries,
            display_name,
            ".pbip",
            item_records,
            creator,
            api_key=api_key,
            ai_cache=ai_cache,
            ai_cache_lock=ai_cache_lock,
            student_schema=student_schema,
            answer_schema=answer_schema,
        )
        return item_records

    if item_type in (".pbix", ".pbit"):
        queries, creator, student_schema = extract_pbi_file_full(item_path, display_name)
        if not queries and not (student_schema.get("tables") or student_schema.get("relationships")):
            item_records.append(
                {
                    "id": f"{display_name}_error",
                    "student_file": display_name,
                    "creator": creator,
                    "file_type": "Power BI Template (.pbit)" if item_type == ".pbit" else "Power BI",
                    "table_name": "(Không có Query)",
                    "status": "Lỗi/Không có Code",
                    "feedback": "Không thể trích xuất M Code từ file này (file .pbix nén VertiPaq trên Linux cần lưu sang .pbit hoặc .pbip để đọc đầy đủ).",
                    "student_code": "",
                    "expected_code": "",
                    "diff_msg": "",
                }
            )
            return item_records
        process_queries_for_records(
            queries,
            answer_queries,
            display_name,
            item_type,
            item_records,
            creator,
            api_key=api_key,
            ai_cache=ai_cache,
            ai_cache_lock=ai_cache_lock,
            student_schema=student_schema,
            answer_schema=answer_schema,
        )
        return item_records

    # Excel (.xlsx): trích cả M Code và dữ liệu các bảng trên sheet
    queries, creator = extract_excel_mcode(item_path, display_name)
    student_tables_data = extract_excel_tables_snapshot(item_path) if answer_tables_data else {}

    if not queries:
        # Nếu không có M Code nhưng có bảng dữ liệu & đáp án có bảng dữ liệu -> vẫn đối chiếu dữ liệu bảng trực tiếp
        if student_tables_data and answer_tables_data:
            for a_sheet, a_snap in answer_tables_data.items():
                s_match = find_matching_table_snapshot(a_sheet, student_tables_data)
                if not s_match:
                    item_records.append(
                        {
                            "id": f"{display_name}_sheet_{a_sheet}",
                            "student_file": display_name,
                            "creator": creator,
                            "file_type": "Excel",
                            "table_name": f"{a_sheet} (Dữ liệu bảng)",
                            "status": "Sai logic/Sai steps",
                            "feedback": f"- Thiếu sheet/bảng dữ liệu '{a_sheet}' trong file Excel.",
                            "student_code": "",
                            "expected_code": "",
                            "diff_msg": " [Dữ liệu bảng]",
                            "data_check": None,
                        }
                    )
                    continue
                d_chk = compare_excel_table_snapshots(s_match[1], a_snap)
                item_records.append(
                    {
                        "id": f"{display_name}_sheet_{a_sheet}",
                        "student_file": display_name,
                        "creator": creator,
                        "file_type": "Excel",
                        "table_name": f"{s_match[0]} (Dữ liệu bảng)",
                        "status": "Đúng hoàn toàn" if d_chk["is_exact_match"] else "Sai logic/Sai steps",
                        "feedback": f"- {d_chk['summary']} (File không chứa Power Query M Code).",
                        "student_code": "",
                        "expected_code": "",
                        "diff_msg": " [Dữ liệu bảng]",
                        "data_check": d_chk,
                    }
                )
            return item_records

        item_records.append(
            {
                "id": f"{display_name}_error",
                "student_file": display_name,
                "creator": creator,
                "file_type": "Excel",
                "table_name": "(Không có Query)",
                "status": "Lỗi/Không có Code",
                "feedback": "Không thể trích xuất M Code từ file Excel này.",
                "student_code": "",
                "expected_code": "",
                "diff_msg": "",
            }
        )
        return item_records

    process_queries_for_records(
        queries,
        answer_queries,
        display_name,
        item_type,
        item_records,
        creator,
        api_key=api_key,
        ai_cache=ai_cache,
        ai_cache_lock=ai_cache_lock,
        student_tables_data=student_tables_data,
        answer_tables_data=answer_tables_data,
    )
    return item_records


def _run_grading_pipeline(
    temp_input: str,
    answer_queries: Dict[str, str],
    api_key: str,
    answer_meta: Optional[dict] = None,
) -> List[Dict[str, Any]]:
    _expand_zips_in_dir(temp_input)
    items = _discover_submission_items(temp_input)
    if not items:
        return []

    ai_cache: Dict[Tuple[str, str], dict] = {}
    ai_cache_lock = threading.Lock()

    if len(items) == 1:
        return _grade_single_item(items[0], answer_queries, api_key, ai_cache, ai_cache_lock, answer_meta=answer_meta)

    workers = min(MAX_GRADE_WORKERS, len(items))
    records: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [
            executor.submit(_grade_single_item, item, answer_queries, api_key, ai_cache, ai_cache_lock, answer_meta)
            for item in items
        ]
        for fut in futures:
            records.extend(fut.result())
    return records


@router.get("/settings")
def get_btvn_settings(db: Session = Depends(get_db)):
    key = get_gemini_api_key(db)
    masked = f"{key[:6]}...{key[-4:]}" if key and len(key) > 10 else ("***" if key else "")
    return {
        "has_gemini_key": bool(key),
        "masked_key": masked,
        "provider": "Gemini",
    }


@router.post("/upload_grade")
async def grade_upload(
    student_files: List[UploadFile] = File(...),
    answer_files: Optional[List[UploadFile]] = File(None),
    answer_file_id: Optional[int] = Form(None),
    db: Session = Depends(get_db),
):
    api_key = get_gemini_api_key(db)
    temp_workspace = tempfile.mkdtemp()
    temp_input = os.path.join(temp_workspace, "input")
    temp_dapan = os.path.join(temp_workspace, "dapan")
    os.makedirs(temp_input, exist_ok=True)
    os.makedirs(temp_dapan, exist_ok=True)

    try:
        answer_queries: Dict[str, str] = {}
        answer_meta: dict = {}
        if answer_file_id:
            ans_record = db.query(BtvnAnswerFile).filter(BtvnAnswerFile.id == answer_file_id).first()
            if ans_record:
                has_queries = bool(ans_record.queries_json and isinstance(ans_record.queries_json, dict) and len(ans_record.queries_json) > 0)
                has_meta = bool(ans_record.model_meta_json and isinstance(ans_record.model_meta_json, dict) and len(ans_record.model_meta_json) > 0)
                if has_queries:
                    answer_queries = filter_queries(dict(ans_record.queries_json))
                if has_meta:
                    answer_meta = dict(ans_record.model_meta_json)
                if (not has_queries or not has_meta) and os.path.exists(ans_record.file_path):
                    q_ext, m_ext = await asyncio.to_thread(_extract_answer_bundle, ans_record.file_path)
                    if q_ext and not has_queries:
                        answer_queries = q_ext
                        ans_record.queries_json = q_ext
                    if m_ext and not has_meta:
                        answer_meta = m_ext
                        ans_record.model_meta_json = m_ext
                    if q_ext or m_ext:
                        db.commit()
                elif not has_queries and not has_meta:
                    raise HTTPException(
                        status_code=400,
                        detail=f"File đáp án '[{ans_record.course}] Buổi {ans_record.session_number}' không còn tồn tại trên server và chưa có dữ liệu M Code trong DB. Vui lòng upload lại đáp án.",
                    )
        elif answer_files:
            for ans in answer_files:
                if not ans or not ans.filename:
                    continue
                ans_path = _safe_join(temp_dapan, ans.filename)
                if not ans_path:
                    continue
                os.makedirs(os.path.dirname(ans_path), exist_ok=True)
                content = await ans.read()
                with open(ans_path, "wb") as f:
                    f.write(content)
            answer_queries, answer_meta = await asyncio.to_thread(_extract_answer_bundle, temp_dapan)

        for sf in student_files:
            if not sf.filename:
                continue
            sf_path = _safe_join(temp_input, sf.filename)
            if not sf_path:
                continue
            os.makedirs(os.path.dirname(sf_path), exist_ok=True)
            content = await sf.read()
            with open(sf_path, "wb") as f:
                f.write(content)

        records = await asyncio.to_thread(_run_grading_pipeline, temp_input, answer_queries, api_key, answer_meta)

        return {
            "records": records,
            "has_answer_key": bool(answer_queries or answer_meta),
            "has_gemini_key": bool(api_key),
        }
    finally:
        shutil.rmtree(temp_workspace, ignore_errors=True)


@router.get("/answer_files")
def get_answer_files(db: Session = Depends(get_db)):
    files = db.query(BtvnAnswerFile).order_by(BtvnAnswerFile.course, BtvnAnswerFile.session_number).all()
    out = []
    for f in files:
        meta = f.model_meta_json if isinstance(f.model_meta_json, dict) else {}
        excel_tables = len(meta.get("tables_data") or {})
        schema = meta.get("model_schema") or {}
        schema_tables = len(schema.get("tables") or {})
        rel_count = len(schema.get("relationships") or {})
        out.append(
            {
                "id": f.id,
                "course": f.course,
                "session_number": f.session_number,
                "file_path": f.file_path,
                "file_name": os.path.basename(f.file_path),
                "table_count": len(f.queries_json) if isinstance(f.queries_json, dict) else 0,
                "excel_table_count": excel_tables,
                "schema_table_count": schema_tables,
                "relationship_count": rel_count,
                "exists": bool(
                    (isinstance(f.queries_json, dict) and len(f.queries_json) > 0)
                    or bool(meta)
                    or os.path.exists(f.file_path)
                ),
            }
        )
    return out


@router.post("/answer_files")
async def upload_answer_file(
    course: str = Form(...),
    session_number: int = Form(...),
    file: Optional[UploadFile] = File(None),
    files: Optional[List[UploadFile]] = File(None),
    paths: Optional[List[str]] = Form(None),
    db: Session = Depends(get_db),
):
    safe_course = re.sub(r"[^a-zA-Z0-9_-]", "_", course)
    dest_dir = os.path.join(ANSWER_STORAGE_DIR, f"{safe_course}_buoi_{session_number}")
    if os.path.exists(dest_dir):
        shutil.rmtree(dest_dir, ignore_errors=True)
    os.makedirs(dest_dir, exist_ok=True)

    upload_list = files if files else ([file] if file else [])
    if not upload_list:
        raise HTTPException(status_code=400, detail="Vui lòng chọn file hoặc thư mục đáp án.")

    if len(upload_list) == 1 and (not paths or len(paths[0].replace("\\", "/").split("/")) <= 1):
        single = upload_list[0]
        safe_name = os.path.basename(single.filename or "answer.xlsx")
        final_path = os.path.join(dest_dir, safe_name)
        content = await single.read()
        with open(final_path, "wb") as f:
            f.write(content)
    else:
        folder_name = f"{safe_course}_Buoi{session_number}.Dataset"
        final_path = os.path.join(dest_dir, folder_name)
        os.makedirs(final_path, exist_ok=True)
        for idx, up_file in enumerate(upload_list):
            rel_path = (paths[idx] if paths and idx < len(paths) else up_file.filename) or f"file_{idx}"
            full_fp = _safe_join(final_path, rel_path)
            if not full_fp:
                continue
            os.makedirs(os.path.dirname(full_fp), exist_ok=True)
            content = await up_file.read()
            with open(full_fp, "wb") as f:
                f.write(content)

    extracted_queries, extracted_meta = await asyncio.to_thread(_extract_answer_bundle, final_path)

    existing = (
        db.query(BtvnAnswerFile)
        .filter(BtvnAnswerFile.course == course, BtvnAnswerFile.session_number == session_number)
        .first()
    )
    if existing:
        existing.file_path = final_path
        existing.queries_json = extracted_queries
        existing.model_meta_json = extracted_meta
        db.commit()
        db.refresh(existing)
        return {
            "id": existing.id,
            "course": existing.course,
            "session_number": existing.session_number,
            "file_name": os.path.basename(final_path),
            "table_count": len(extracted_queries),
            "excel_table_count": len((extracted_meta or {}).get("tables_data") or {}),
            "schema_table_count": len(((extracted_meta or {}).get("model_schema") or {}).get("tables") or {}),
        }

    new_ans = BtvnAnswerFile(
        course=course,
        session_number=session_number,
        file_path=final_path,
        queries_json=extracted_queries,
        model_meta_json=extracted_meta,
    )
    db.add(new_ans)
    db.commit()
    db.refresh(new_ans)
    return {
        "id": new_ans.id,
        "course": new_ans.course,
        "session_number": new_ans.session_number,
        "file_name": os.path.basename(final_path),
        "table_count": len(extracted_queries),
        "excel_table_count": len((extracted_meta or {}).get("tables_data") or {}),
        "schema_table_count": len(((extracted_meta or {}).get("model_schema") or {}).get("tables") or {}),
    }


@router.delete("/answer_files/{answer_id}")
def delete_answer_file(answer_id: int, db: Session = Depends(get_db)):
    ans = db.query(BtvnAnswerFile).filter(BtvnAnswerFile.id == answer_id).first()
    if not ans:
        raise HTTPException(status_code=404, detail="Không tìm thấy đáp án")
    if ans.file_path and os.path.exists(ans.file_path):
        try:
            if os.path.isdir(ans.file_path):
                shutil.rmtree(ans.file_path, ignore_errors=True)
            else:
                os.remove(ans.file_path)
        except Exception:
            pass
    db.delete(ans)
    db.commit()
    return {"ok": True}


# =====================================================================
# BÀI TẬP CUỐI KHÓA (BTCK): KHO ĐÁP ÁN & TỰ ĐỘNG NHẬN DIỆN ĐỀ + CHẤM AI
# =====================================================================

VALID_BTCK_COURSES = {"Power Query", "Power BI"}


def _validate_btck_course(course: str) -> str:
    cleaned = (course or "").strip()
    if cleaned not in VALID_BTCK_COURSES:
        raise HTTPException(status_code=400, detail="Lớp học phải là 'Power Query' hoặc 'Power BI'.")
    return cleaned


def _format_clean_mcode_for_ui(code: str) -> str:
    return format_mcode_for_ui(remove_annotations(remove_source_lines(code)))


def _extract_btck_item(item_type: str, item_path: str, display_name: str) -> dict:
    """Trích xuất trọn bộ M Code + Cấu trúc bảng cho 1 file/thư mục BTCK."""
    if item_type == ".pbip":
        raw_queries, creator = extract_pbip_mcode(item_path)
        model_schema = extract_pbip_model_schema(item_path)
        if creator == "Unknown":
            creator = extract_creator("", display_name)
        return build_btck_bundle(
            display_name=display_name,
            file_type=item_type,
            creator=creator,
            queries=filter_queries(raw_queries),
            model_schema=model_schema,
        )

    if item_type in (".pbix", ".pbit"):
        raw_queries, creator, model_schema = extract_pbi_file_full(item_path, display_name)
        layout_hints = None if (model_schema or {}).get("tables") else extract_pbix_layout_column_hints(item_path)
        return build_btck_bundle(
            display_name=display_name,
            file_type=item_type,
            creator=creator,
            queries=filter_queries(raw_queries),
            model_schema=model_schema,
            layout_hints=layout_hints,
        )

    raw_queries, creator = extract_excel_mcode(item_path, display_name)
    excel_structures = extract_excel_table_structures(item_path)
    return build_btck_bundle(
        display_name=display_name,
        file_type=".xlsx",
        creator=creator,
        queries=filter_queries(raw_queries),
        excel_structures=excel_structures,
    )


def _extract_btck_answers_from_dir(root_dir: str, course: str) -> Tuple[List[dict], List[dict]]:
    """Quét thư mục chứa tất cả đáp án BTCK, trích từng đề đáp án riêng biệt và bỏ qua file data thô không có M Code."""
    _expand_zips_in_dir(root_dir)
    items = _discover_submission_items(root_dir)
    extracted: List[dict] = []
    skipped: List[dict] = []

    for item_type, item_path, display_name in items:
        bundle = _extract_btck_item(item_type, item_path, display_name)
        queries = bundle.get("queries") or {}
        struct = bundle.get("structure") or {}
        struct_tables = struct.get("tables") or {}

        has_mcode = len(queries) > 0
        has_pbi_schema = (
            course == "Power BI"
            and item_type in (".pbip", ".pbit", ".pbix")
            and len(struct_tables) > 0
        )

        if not has_mcode and not has_pbi_schema:
            skipped.append(
                {
                    "file_name": display_name,
                    "reason": "Không chứa Power Query M Code / Model (bỏ qua file dữ liệu thô)",
                }
            )
            continue

        assignment_key = display_name.replace("\\", "/").strip("/")
        extracted.append(
            {
                "assignment_key": assignment_key,
                "assignment_name": make_assignment_display_name(assignment_key),
                "file_type": item_type,
                "queries": queries,
                "structure": struct,
            }
        )

    return extracted, skipped


def _serialize_btck_answer_summary(row: BtckAnswerFile) -> dict:
    queries = row.queries_json if isinstance(row.queries_json, dict) else {}
    struct = row.structure_json if isinstance(row.structure_json, dict) else {}
    struct_tables = struct.get("tables") if isinstance(struct.get("tables"), dict) else {}
    rels = struct.get("relationships") if isinstance(struct.get("relationships"), list) else []
    all_table_names = sorted(set(queries.keys()) | set(struct_tables.keys()))
    return {
        "id": row.id,
        "course": row.course,
        "assignment_key": row.assignment_key,
        "assignment_name": row.assignment_name,
        "file_type": row.file_type,
        "table_count": len(queries),
        "structure_table_count": len(struct_tables),
        "relationship_count": len(rels),
        "table_names": all_table_names[:20],
        "updated_at": row.updated_at.isoformat() if row.updated_at else (row.created_at.isoformat() if row.created_at else None),
    }


def _btck_file_type_label(item_type: str) -> str:
    if item_type == ".pbip":
        return "Power BI Project (.pbip)"
    if item_type == ".pbit":
        return "Power BI Template (.pbit)"
    if item_type == ".pbix":
        return "Power BI"
    return "Excel"


def _grade_single_btck_item(
    item: Tuple[str, str, str],
    course: str,
    answer_bank: List[dict],
    api_key: str,
) -> dict:
    item_type, item_path, display_name = item
    file_type_label = _btck_file_type_label(item_type)
    bundle = _extract_btck_item(item_type, item_path, display_name)
    creator = bundle.get("creator") or "Unknown"
    s_queries = bundle.get("queries") or {}
    s_struct = bundle.get("structure") or {}
    s_tables = s_struct.get("tables") or {}

    if not s_queries and not s_tables:
        return {
            "id": f"btck_{display_name}",
            "student_file": display_name,
            "creator": creator,
            "file_type": file_type_label,
            "course": course,
            "matched_answer_id": None,
            "matched_answer_name": None,
            "matched_assignment_key": None,
            "match_confidence_pct": 0,
            "match_method": "error",
            "match_reason": "Không trích xuất được Power Query M Code hoặc cấu trúc bảng từ bài nộp.",
            "top_candidates": [],
            "overall_status": "Lỗi/Không có Code",
            "overall_feedback": (
                "Không thể trích xuất Power Query M Code hoặc cấu trúc bảng từ file này "
                "(với file .pbix nén VertiPaq trên Linux, vui lòng lưu sang .pbit hoặc .pbip nếu file không có M Code)."
            ),
            "overall_similarity_pct": 0,
            "avg_structure_similarity_pct": 0,
            "avg_mcode_similarity_pct": 0,
            "matched_table_count": 0,
            "answer_table_count": 0,
            "missing_tables": [],
            "extra_tables": [],
            "relationship_check": None,
            "tables": [],
        }

    # 1. Tự động lọc xem bài học viên thuộc đề BTCK nào trong kho đáp án
    match_res = match_student_to_btck_answer(
        student_bundle=bundle,
        answer_bank=answer_bank,
        parse_norm_fn=parse_and_normalize,
        ai_identify_fn=identify_btck_assignment_with_ai,
        api_key=api_key,
    )
    matched_ans = match_res.get("matched_answer")

    if not matched_ans:
        student_table_list = sorted(set(s_queries.keys()) | set(s_tables.keys()))
        cand_hint = ""
        top_cands = match_res.get("top_candidates") or []
        if top_cands:
            cand_str = ", ".join(f"{c['assignment_name']} ({c['score_pct']}%)" for c in top_cands[:3])
            cand_hint = f"\n- Gợi ý gần nhất trong kho đáp án: {cand_str}."
        return {
            "id": f"btck_{display_name}",
            "student_file": display_name,
            "creator": creator,
            "file_type": file_type_label,
            "course": course,
            "matched_answer_id": None,
            "matched_answer_name": None,
            "matched_assignment_key": None,
            "match_confidence_pct": match_res.get("confidence_pct", 0),
            "match_method": "unmatched",
            "match_reason": match_res.get("match_reason", ""),
            "top_candidates": top_cands,
            "overall_status": "Không khớp đề BTCK",
            "overall_feedback": (
                f"- Không tự động nhận diện được bài làm này thuộc đề BTCK nào trong kho đáp án lớp {course}.\n"
                f"- Các bảng tìm thấy trong bài làm: {', '.join(student_table_list[:8]) or '(Trống)'}."
                f"{cand_hint}\n"
                "- Chị kiểm tra lại đã chọn đúng lớp (Power Query / Power BI) và đã nạp đủ folder đáp án BTCK chưa nhé."
            ),
            "overall_similarity_pct": 0,
            "avg_structure_similarity_pct": 0,
            "avg_mcode_similarity_pct": 0,
            "matched_table_count": 0,
            "answer_table_count": 0,
            "missing_tables": [],
            "extra_tables": student_table_list,
            "relationship_check": None,
            "tables": [],
        }

    # 2. Đối chiếu cấu trúc bảng + M Code Power Query (+ Relationship nếu Power BI)
    cmp_res = compare_btck_submission(
        student_bundle=bundle,
        answer_record=matched_ans,
        course=course,
        parse_norm_fn=parse_and_normalize,
        diff_fn=get_diff_feedback,
        clean_code_fn=clean_code_for_compare,
        format_ui_fn=_format_clean_mcode_for_ui,
        ai_table_map_fn=match_tables_with_ai,
        api_key=api_key,
    )

    table_comparisons = cmp_res["table_comparisons"]
    missing_tables = cmp_res["missing_tables"]
    extra_tables = cmp_res["extra_tables"]
    rel_check = cmp_res["relationship_check"]

    # Fast-path: 100% khớp cả cấu trúc bảng lẫn M Code và đủ bảng -> không tốn call AI
    all_perfect = (
        bool(table_comparisons)
        and not missing_tables
        and not extra_tables
        and (rel_check is None or bool(rel_check.get("is_match")))
        and all(
            tc["structure_check"].get("is_exact_match")
            and tc["mcode_check"].get("is_identical")
            and tc["table_name"].strip().lower() == tc["answer_table_name"].strip().lower()
            for tc in table_comparisons
        )
    )

    review = None
    if not all_perfect and api_key:
        try:
            review = grade_btck_submission_with_ai(
                course=course,
                assignment_name=matched_ans["assignment_name"],
                table_comparisons=table_comparisons,
                missing_tables=missing_tables,
                extra_tables=extra_tables,
                relationship_check=rel_check,
                api_key=api_key,
            )
        except Exception as e:
            logger.warning(f"[BTCK AI Grade] Lỗi gọi Gemini ({display_name}): {e}")

    deterministic = build_deterministic_btck_review(
        course=course,
        table_comparisons=table_comparisons,
        missing_tables=missing_tables,
        extra_tables=extra_tables,
        relationship_check=rel_check,
    )
    final_review = review if review else deterministic

    det_by_tbl = {r["table_name"].strip().lower(): r for r in deterministic.get("table_reviews") or []}
    ai_by_tbl = {
        str(r.get("table_name", "")).strip().lower(): r
        for r in (final_review.get("table_reviews") or [])
        if isinstance(r, dict) and r.get("table_name")
    }

    enriched_tables: List[dict] = []
    for tc in table_comparisons:
        key_l = tc["table_name"].strip().lower()
        t_rev = ai_by_tbl.get(key_l) or det_by_tbl.get(key_l) or {}
        enriched_tables.append(
            {
                "id": f"btck_{display_name}_{tc['table_name']}",
                "student_file": display_name,
                "creator": creator,
                "file_type": file_type_label,
                "matched_answer_name": matched_ans["assignment_name"],
                "table_name": tc["table_name"],
                "answer_table_name": tc["answer_table_name"],
                "status": t_rev.get("status") or ("Đúng hoàn toàn" if tc["overall_similarity_pct"] == 100 else "Sai logic/Sai steps"),
                "structure_similarity_pct": tc["structure_similarity_pct"],
                "mcode_similarity_pct": tc["mcode_similarity_pct"],
                "overall_similarity_pct": tc["overall_similarity_pct"],
                "structure_check": tc["structure_check"],
                "mcode_check": tc["mcode_check"],
                "structure_comment": t_rev.get("structure_comment") or tc["structure_check"].get("summary", ""),
                "mcode_comment": t_rev.get("mcode_comment") or tc["mcode_check"].get("summary", ""),
                "feedback": t_rev.get("feedback") or "",
                "student_code": tc["student_code"],
                "expected_code": tc["expected_code"],
            }
        )

    return {
        "id": f"btck_{display_name}",
        "student_file": display_name,
        "creator": creator,
        "file_type": file_type_label,
        "course": course,
        "matched_answer_id": matched_ans["id"],
        "matched_answer_name": matched_ans["assignment_name"],
        "matched_assignment_key": matched_ans["assignment_key"],
        "match_confidence_pct": match_res.get("confidence_pct", 0),
        "match_method": match_res.get("match_method", "auto_high"),
        "match_reason": match_res.get("match_reason", ""),
        "top_candidates": match_res.get("top_candidates") or [],
        "overall_status": final_review.get("overall_status") or deterministic["overall_status"],
        "overall_feedback": final_review.get("overall_feedback") or deterministic["overall_feedback"],
        "overall_similarity_pct": cmp_res["overall_similarity_pct"],
        "avg_structure_similarity_pct": cmp_res["avg_structure_similarity_pct"],
        "avg_mcode_similarity_pct": cmp_res["avg_mcode_similarity_pct"],
        "matched_table_count": cmp_res["matched_table_count"],
        "answer_table_count": cmp_res["answer_table_count"],
        "missing_tables": missing_tables,
        "extra_tables": extra_tables,
        "relationship_check": rel_check,
        "tables": enriched_tables,
    }


def _run_btck_grading_pipeline(
    temp_input: str,
    course: str,
    answer_bank: List[dict],
    api_key: str,
) -> List[dict]:
    _expand_zips_in_dir(temp_input)
    items = _discover_submission_items(temp_input)
    if not items:
        return []

    if len(items) == 1:
        return [_grade_single_btck_item(items[0], course, answer_bank, api_key)]

    workers = min(MAX_GRADE_WORKERS, len(items))
    results: List[dict] = []
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [
            executor.submit(_grade_single_btck_item, item, course, answer_bank, api_key)
            for item in items
        ]
        for fut in futures:
            results.append(fut.result())
    return results


@router.get("/btck/answers")
def get_btck_answers(course: Optional[str] = None, db: Session = Depends(get_db)):
    q = db.query(BtckAnswerFile)
    if course:
        cleaned = _validate_btck_course(course)
        q = q.filter(BtckAnswerFile.course == cleaned)
    rows = q.order_by(BtckAnswerFile.course, BtckAnswerFile.assignment_name).all()
    return [_serialize_btck_answer_summary(r) for r in rows]


@router.post("/btck/answers/upload")
async def upload_btck_answers(
    course: str = Form(...),
    replace_existing: bool = Form(False),
    files: List[UploadFile] = File(...),
    db: Session = Depends(get_db),
):
    course_clean = _validate_btck_course(course)
    if not files:
        raise HTTPException(status_code=400, detail="Vui lòng chọn thư mục hoặc file đáp án BTCK.")

    temp_workspace = tempfile.mkdtemp()
    try:
        for up in files:
            if not up or not up.filename:
                continue
            dest = _safe_join(temp_workspace, up.filename)
            if not dest:
                continue
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            content = await up.read()
            with open(dest, "wb") as f:
                f.write(content)

        extracted, skipped = await asyncio.to_thread(_extract_btck_answers_from_dir, temp_workspace, course_clean)

        if replace_existing:
            db.query(BtckAnswerFile).filter(BtckAnswerFile.course == course_clean).delete()
            db.flush()

        saved_summaries: List[dict] = []
        for item in extracted:
            existing = (
                db.query(BtckAnswerFile)
                .filter(
                    BtckAnswerFile.course == course_clean,
                    BtckAnswerFile.assignment_key == item["assignment_key"],
                )
                .first()
            )
            if existing:
                existing.assignment_name = item["assignment_name"]
                existing.file_type = item["file_type"]
                existing.queries_json = item["queries"]
                existing.structure_json = item["structure"]
                row = existing
            else:
                row = BtckAnswerFile(
                    course=course_clean,
                    assignment_key=item["assignment_key"],
                    assignment_name=item["assignment_name"],
                    file_type=item["file_type"],
                    queries_json=item["queries"],
                    structure_json=item["structure"],
                )
                db.add(row)
            db.flush()
            saved_summaries.append(_serialize_btck_answer_summary(row))

        db.commit()
        total_saved = db.query(BtckAnswerFile).filter(BtckAnswerFile.course == course_clean).count()
        return {
            "course": course_clean,
            "imported_count": len(saved_summaries),
            "skipped_count": len(skipped),
            "imported": saved_summaries,
            "skipped": skipped[:30],
            "total_saved_in_course": total_saved,
        }
    finally:
        shutil.rmtree(temp_workspace, ignore_errors=True)


@router.delete("/btck/answers/{answer_id}")
def delete_btck_answer(answer_id: int, db: Session = Depends(get_db)):
    row = db.query(BtckAnswerFile).filter(BtckAnswerFile.id == answer_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Không tìm thấy đáp án BTCK.")
    db.delete(row)
    db.commit()
    return {"ok": True}


@router.delete("/btck/answers")
def clear_btck_answers(course: str, db: Session = Depends(get_db)):
    course_clean = _validate_btck_course(course)
    deleted = db.query(BtckAnswerFile).filter(BtckAnswerFile.course == course_clean).delete()
    db.commit()
    return {"ok": True, "deleted_count": deleted, "course": course_clean}


@router.post("/btck/grade")
async def grade_btck_upload(
    course: str = Form(...),
    student_files: List[UploadFile] = File(...),
    db: Session = Depends(get_db),
):
    course_clean = _validate_btck_course(course)
    answer_rows = (
        db.query(BtckAnswerFile)
        .filter(BtckAnswerFile.course == course_clean)
        .order_by(BtckAnswerFile.assignment_name)
        .all()
    )
    if not answer_rows:
        raise HTTPException(
            status_code=400,
            detail=f"Chưa có đáp án BTCK cho lớp {course_clean}. Vui lòng tải thư mục chứa đáp án BTCK trước khi chấm.",
        )

    answer_bank = [
        {
            "id": r.id,
            "course": r.course,
            "assignment_key": r.assignment_key,
            "assignment_name": r.assignment_name,
            "file_type": r.file_type,
            "queries": filter_queries(dict(r.queries_json)) if isinstance(r.queries_json, dict) else {},
            "structure": dict(r.structure_json) if isinstance(r.structure_json, dict) else {},
        }
        for r in answer_rows
    ]

    api_key = get_gemini_api_key(db)
    temp_workspace = tempfile.mkdtemp()
    temp_input = os.path.join(temp_workspace, "input")
    os.makedirs(temp_input, exist_ok=True)

    try:
        for sf in student_files:
            if not sf or not sf.filename:
                continue
            sf_path = _safe_join(temp_input, sf.filename)
            if not sf_path:
                continue
            os.makedirs(os.path.dirname(sf_path), exist_ok=True)
            content = await sf.read()
            with open(sf_path, "wb") as f:
                f.write(content)

        submissions = await asyncio.to_thread(_run_btck_grading_pipeline, temp_input, course_clean, answer_bank, api_key)
        flat_records = [tbl for sub in submissions for tbl in (sub.get("tables") or [])]
        return {
            "course": course_clean,
            "answer_bank_count": len(answer_bank),
            "has_gemini_key": bool(api_key),
            "submissions": submissions,
            "records": flat_records,
        }
    finally:
        shutil.rmtree(temp_workspace, ignore_errors=True)
