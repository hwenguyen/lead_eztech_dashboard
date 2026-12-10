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
from backend.btvn_grader import (
    grade_batch_with_ai,
    grade_with_ai,
    grade_with_ai_no_answer,
    match_tables_with_ai,
)
from database.db import get_db
from database.models import BtvnAnswerFile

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


def extract_pbix_mcode(pbix_path: str, file_name: str) -> tuple:
    creator = extract_creator(pbix_path, file_name)

    # Cách 1 (Pure Python - chạy nhanh trên cả Linux/Render & Windows): Đọc trực tiếp DataMashup trong .pbix
    try:
        with zipfile.ZipFile(pbix_path, "r") as zf:
            mashup_entry = next((n for n in zf.namelist() if n.lower() == "datamashup"), None)
            if mashup_entry:
                queries = _parse_section1_m_from_mashup(zf.read(mashup_entry))
                if queries:
                    return queries, creator
    except Exception as e:
        logger.debug(f"[BTVN] Direct DataMashup parse failed for {file_name}: {e}")

    # Cách 2 (Fallback trên Windows nếu cài pbi-tools cho .pbix chuẩn nén mới)
    pbi_tools_bin = os.getenv("PBI_TOOLS_PATH", "pbi-tools")
    if not shutil.which(pbi_tools_bin) and not os.path.exists(pbi_tools_bin):
        return {}, creator

    queries: Dict[str, str] = {}
    temp_workspace = tempfile.mkdtemp()
    try:
        base_name = os.path.basename(file_name or pbix_path)
        temp_pbix_path = os.path.join(temp_workspace, base_name)
        shutil.copy2(pbix_path, temp_pbix_path)

        subprocess.run(
            [pbi_tools_bin, "extract", temp_pbix_path, "-modelSerialization", "Tmdl"],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )

        extracted_root = os.path.join(temp_workspace, os.path.splitext(base_name)[0])
        if os.path.isdir(extracted_root):
            queries, _ = extract_pbip_mcode(extracted_root)
    except Exception as e:
        logger.warning(f"[BTVN] pbi-tools fallback error ({file_name}): {e}")
    finally:
        shutil.rmtree(temp_workspace, ignore_errors=True)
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
):
    valid_s_queries = filter_queries(student_queries)
    file_type_label = "Power BI Project (.pbip)" if file_type == ".pbip" else ("Power BI" if file_type == ".pbix" else "Excel")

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

    for s_name, f_steps in valid_s_queries.items():
        match = next((p for p in pairs if p[0] == s_name), None)
        if not match:
            unmatched.append(s_name)
            continue

        a_name = match[1]
        expected_mcode = answer_queries[a_name]

        name_reminder = ""
        if s_name.lower() != a_name.lower():
            name_reminder = f"\n- Lưu ý: Chị nhớ đổi lại tên bảng thành '{a_name}' cho đúng yêu cầu nhé!"

        if clean_code_for_compare(f_steps) == clean_code_for_compare(expected_mcode):
            tier_a.append((s_name, a_name, f_steps, expected_mcode, name_reminder))
            continue

        _, _, is_identical = get_diff_feedback(f_steps, expected_mcode)
        if is_identical:
            tier_a.append((s_name, a_name, f_steps, expected_mcode, name_reminder))
        else:
            tier_c.append((s_name, a_name, f_steps, expected_mcode, name_reminder))

    for s_name, a_name, f_steps, expected_mcode, name_reminder in tier_a:
        records.append(
            {
                "id": f"{display_name}_{s_name}",
                "student_file": display_name,
                "creator": creator,
                "file_type": file_type_label,
                "table_name": s_name,
                "status": "Đúng hoàn toàn",
                "feedback": f"- Bài làm đã thực hiện chính xác các bước.{name_reminder}",
                "student_code": format_mcode_for_ui(remove_annotations(remove_source_lines(f_steps))),
                "expected_code": format_mcode_for_ui(remove_annotations(remove_source_lines(expected_mcode))),
                "diff_msg": "",
            }
        )

    if tier_c:
        cached_results: Dict[str, dict] = {}
        batch_input = []
        for s_name, a_name, f_steps, expected_mcode, _ in tier_c:
            ckey = (clean_code_for_compare(f_steps), clean_code_for_compare(expected_mcode))
            hit = _cache_get(ckey)
            if hit:
                cached_results[s_name] = hit
            else:
                batch_input.append({"table_name": s_name, "student_code": f_steps, "expected_code": expected_mcode})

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
            ai_result = cached_results.get(s_name) or ai_results_map.get(s_name.strip().lower())

            if ai_result and "status" in ai_result and "feedback" in ai_result:
                status = ai_result["status"]
                feedback = ai_result["feedback"]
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

        # 3. Nhận diện file đơn lẻ .pbix / .xlsx
        for fname in clean_files:
            ext = os.path.splitext(fname)[1].lower()
            if ext not in (".pbix", ".xlsx"):
                continue
            file_path = os.path.join(root_dir, fname)
            if _under_pbip(file_path):
                continue
            display_name = os.path.relpath(file_path, temp_input).replace("\\", "/")
            items.append((ext, file_path, display_name))

    return items


def _extract_queries_from_path(target_path: str) -> Dict[str, str]:
    extracted: Dict[str, str] = {}
    if os.path.isdir(target_path):
        _expand_zips_in_dir(target_path)
        if target_path.lower().endswith(PBIP_DIR_SUFFIXES):
            q, _ = extract_pbip_mcode(target_path)
            for k, v in q.items():
                if v and not v.isspace():
                    extracted[k] = v
        else:
            for item_type, item_path, display_name in _discover_submission_items(target_path):
                if item_type == ".pbip":
                    q, _ = extract_pbip_mcode(item_path)
                elif item_type == ".pbix":
                    q, _ = extract_pbix_mcode(item_path, display_name)
                else:
                    q, _ = extract_excel_mcode(item_path, display_name)
                for k, v in q.items():
                    if v and not v.isspace():
                        extracted[k] = v
    elif os.path.isfile(target_path):
        ext = os.path.splitext(target_path)[1].lower()
        q = {}
        if ext == ".pbix":
            q, _ = extract_pbix_mcode(target_path, os.path.basename(target_path))
        elif ext == ".xlsx":
            q, _ = extract_excel_mcode(target_path, target_path)
        elif ext == ".zip":
            tmp_dir = tempfile.mkdtemp()
            try:
                _extract_zip_safely(target_path, tmp_dir)
                return _extract_queries_from_path(tmp_dir)
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)
        for k, v in q.items():
            if v and not v.isspace():
                extracted[k] = v
    return filter_queries(extracted)


def _grade_single_item(
    item: Tuple[str, str, str],
    answer_queries: Dict[str, str],
    api_key: str,
    ai_cache: Dict[Tuple[str, str], dict],
    ai_cache_lock: threading.Lock,
) -> List[Dict[str, Any]]:
    item_type, item_path, display_name = item
    item_records: List[Dict[str, Any]] = []

    if item_type == ".pbip":
        queries, creator = extract_pbip_mcode(item_path)
        if creator == "Unknown":
            creator = extract_creator("", display_name)
        if not queries:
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
            queries, answer_queries, display_name, ".pbip", item_records, creator, api_key=api_key, ai_cache=ai_cache, ai_cache_lock=ai_cache_lock
        )
        return item_records

    if item_type == ".pbix":
        queries, creator = extract_pbix_mcode(item_path, display_name)
    else:
        queries, creator = extract_excel_mcode(item_path, display_name)

    if not queries:
        item_records.append(
            {
                "id": f"{display_name}_error",
                "student_file": display_name,
                "creator": creator,
                "file_type": "Power BI" if item_type == ".pbix" else "Excel",
                "table_name": "(Không có Query)",
                "status": "Lỗi/Không có Code",
                "feedback": "Không thể trích xuất M Code từ file này (file không có Power Query hoặc định dạng nén mới cần chuyển sang .pbip/.xlsx).",
                "student_code": "",
                "expected_code": "",
                "diff_msg": "",
            }
        )
        return item_records

    process_queries_for_records(
        queries, answer_queries, display_name, item_type, item_records, creator, api_key=api_key, ai_cache=ai_cache, ai_cache_lock=ai_cache_lock
    )
    return item_records


def _run_grading_pipeline(temp_input: str, answer_queries: Dict[str, str], api_key: str) -> List[Dict[str, Any]]:
    _expand_zips_in_dir(temp_input)
    items = _discover_submission_items(temp_input)
    if not items:
        return []

    ai_cache: Dict[Tuple[str, str], dict] = {}
    ai_cache_lock = threading.Lock()

    if len(items) == 1:
        return _grade_single_item(items[0], answer_queries, api_key, ai_cache, ai_cache_lock)

    workers = min(MAX_GRADE_WORKERS, len(items))
    records: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [
            executor.submit(_grade_single_item, item, answer_queries, api_key, ai_cache, ai_cache_lock)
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
        if answer_file_id:
            ans_record = db.query(BtvnAnswerFile).filter(BtvnAnswerFile.id == answer_file_id).first()
            if ans_record:
                if ans_record.queries_json and isinstance(ans_record.queries_json, dict) and len(ans_record.queries_json) > 0:
                    answer_queries = filter_queries(dict(ans_record.queries_json))
                elif os.path.exists(ans_record.file_path):
                    answer_queries = await asyncio.to_thread(_extract_queries_from_path, ans_record.file_path)
                    if answer_queries:
                        ans_record.queries_json = answer_queries
                        db.commit()
                else:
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
            answer_queries = await asyncio.to_thread(_extract_queries_from_path, temp_dapan)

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

        records = await asyncio.to_thread(_run_grading_pipeline, temp_input, answer_queries, api_key)

        return {
            "records": records,
            "has_answer_key": bool(answer_queries),
            "has_gemini_key": bool(api_key),
        }
    finally:
        shutil.rmtree(temp_workspace, ignore_errors=True)


@router.get("/answer_files")
def get_answer_files(db: Session = Depends(get_db)):
    files = db.query(BtvnAnswerFile).order_by(BtvnAnswerFile.course, BtvnAnswerFile.session_number).all()
    return [
        {
            "id": f.id,
            "course": f.course,
            "session_number": f.session_number,
            "file_path": f.file_path,
            "file_name": os.path.basename(f.file_path),
            "table_count": len(f.queries_json) if isinstance(f.queries_json, dict) else 0,
            "exists": bool((isinstance(f.queries_json, dict) and len(f.queries_json) > 0) or os.path.exists(f.file_path)),
        }
        for f in files
    ]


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

    extracted_queries = await asyncio.to_thread(_extract_queries_from_path, final_path)

    existing = (
        db.query(BtvnAnswerFile)
        .filter(BtvnAnswerFile.course == course, BtvnAnswerFile.session_number == session_number)
        .first()
    )
    if existing:
        existing.file_path = final_path
        existing.queries_json = extracted_queries
        db.commit()
        db.refresh(existing)
        return {
            "id": existing.id,
            "course": existing.course,
            "session_number": existing.session_number,
            "file_name": os.path.basename(final_path),
            "table_count": len(extracted_queries),
        }

    new_ans = BtvnAnswerFile(
        course=course,
        session_number=session_number,
        file_path=final_path,
        queries_json=extracted_queries,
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
