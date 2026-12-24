"""
Module Phân Tích Tỷ Lệ Chuyển Đổi (Zalo Funnel + Ghosting).

6 chặng phễu chuẩn (có nhánh Remind song song):
1. Có thông tin          (`co_thong_tin`)
2. Đã gửi TT             (`da_gui_tt`)
3. Remind                (`remind` — nhánh bám đuổi từ Đã gửi TT)
4. Quan tâm sâu          (`quan_tam_sau` — đi trực tiếp từ Đã gửi TT HOẶC từ Remind)
5. Đồng ý học            (`dong_y_hoc`)
6. Đã là học viên        (`da_la_hoc_vien` — tag HOẶC DealWin.is_student == True)
"""

import html
import json
import logging
import re
import threading
import time
import unicodedata
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import or_, text
from sqlalchemy.orm import Session

from backend.lead_metrics import _strip_tz, normalize_text, resolve_period
from backend.rbac_config import employee_matches_field
from database.db import get_db
from database.models import AppConfig, DealWin, DimLead, FactLeadActivity, RawConversation
from etl.utils import (
    KNOWN_PAGE_NAMES,
    VN_TZ,
    ZALO_PAGE_NAMES,
    normalize_phone,
    parse_pancake_date,
    resolve_canonical_page_name,
    zalo_page_keys,
)

logger = logging.getLogger("ConversionFunnel")

router = APIRouter(prefix="/api/conversion-funnel", tags=["Conversion Funnel"])

FUNNEL_STAGES: List[Tuple[str, str, Tuple[str, ...]]] = [
    ("co_thong_tin", "Có thông tin", ("co thong tin",)),
    ("da_gui_tt", "Đã gửi TT", ("da gui tt", "da gui thong tin")),
    ("remind", "Remind", ("remind",)),
    ("quan_tam_sau", "Quan tâm sâu", ("quan tam sau",)),
    ("dong_y_hoc", "Đồng ý học", ("dong y hoc",)),
    ("da_la_hoc_vien", "Đã là học viên", ("da la hoc vien",)),
]

STAGE_KEY_TO_IDX: Dict[str, int] = {k: i for i, (k, _, _) in enumerate(FUNNEL_STAGES)}
STAGE_KEY_TO_LABEL: Dict[str, str] = {k: lbl for k, lbl, _ in FUNNEL_STAGES}
WON_STAGE_IDX = 5
MAX_NON_WON_IDX = 4
REMIND_STAGE_IDX = 2
QTS_STAGE_IDX = 3

TRANSITIONS: List[Tuple[str, str]] = [
    ("ctt_to_dgtt", "Có TT → Đã gửi TT"),
    ("dgtt_to_remind", "Đã gửi TT → Remind"),
    ("dgtt_to_qts", "Đã gửi TT → QTS"),
    ("remind_to_qts", "Remind → QTS"),
    ("qts_to_dyh", "QTS → Đồng ý học"),
    ("dyh_to_hv", "Đồng ý → Học viên"),
]

_FUNNEL_LOCK = threading.Lock()
_FUNNEL_CACHE: Dict[Tuple[str, str, str, str, Optional[str]], Tuple[float, List[Dict[str, Any]]]] = {}
_FUNNEL_INFLIGHT: Dict[Tuple[str, str, str, str, Optional[str]], threading.Event] = {}
_FUNNEL_TTL = 7200.0  # 2 giờ (khớp lead_metrics, tự xóa sau mỗi ETL)
_FUNNEL_MAX_KEYS = 40

_DEAL_STUDENTS_LOCK = threading.Lock()
_DEAL_STUDENTS_CACHE: Optional[
    Tuple[float, Tuple[Set[str], Set[int], Dict[str, datetime], Dict[int, datetime]]]
] = None
_DEAL_STUDENTS_TTL = 7200.0  # 2 giờ

_VI_SRC = "ÁÀẢÃẠĂẮẰẲẴẶÂẤẦẨẪẬĐÉÈẺẼẸÊẾỀỂỄỆÍÌỈĨỊÓÒỎÕỌÔỐỒỔỖỘƠỚỜỞỠỢÚÙỦŨỤƯỨỪỬỮỰÝỲỶỸỴáàảãạăắằẳẵặâấầẩẫậđéèẻẽẹêếềểễệíìỉĩịóòỏõọôốồổỗộơớờởỡợúùủũụưứừửữựýỳỷỹỵ"
_VI_DST = "AAAAAAAAAAAAAAAAADEEEEEEEEEEEIIIIIOOOOOOOOOOOOOOOOOUUUUUUUUUUUYYYYYaaaaaaaaaaaaaaaaadeeeeeeeeeeeiiiiiooooooooooooooooouuuuuuuuuuuyyyyy"

_AI_WHY_LOCK = threading.Lock()
_AI_WHY_CACHE: Dict[Tuple[Any, ...], Tuple[float, Dict[str, Any]]] = {}
_AI_WHY_TTL = 1800.0  # 30 phút
_AI_WHY_MAX_KEYS = 30

AI_WHY_CONFIG_KEY = "CONVERSION_FUNNEL_AI_WHY_JSON"
_SAVED_AI_WHY_LOCK = threading.Lock()
_SAVED_AI_WHY_LOADED = False
_SAVED_AI_WHY_DATA: Optional[Dict[str, Any]] = None


def _load_saved_ai_why(db: Session) -> Optional[Dict[str, Any]]:
    global _SAVED_AI_WHY_LOADED, _SAVED_AI_WHY_DATA
    with _SAVED_AI_WHY_LOCK:
        if _SAVED_AI_WHY_LOADED:
            return _SAVED_AI_WHY_DATA
    try:
        row = db.query(AppConfig).filter(AppConfig.config_key == AI_WHY_CONFIG_KEY).first()
        data = json.loads(row.config_value) if (row and row.config_value) else None
        if not isinstance(data, dict):
            data = None
    except Exception:
        data = None
    with _SAVED_AI_WHY_LOCK:
        _SAVED_AI_WHY_DATA = data
        _SAVED_AI_WHY_LOADED = True
        return _SAVED_AI_WHY_DATA


def _save_ai_why(db: Session, payload: Dict[str, Any]) -> None:
    global _SAVED_AI_WHY_LOADED, _SAVED_AI_WHY_DATA
    serialized = json.dumps(payload, ensure_ascii=False)
    row = db.query(AppConfig).filter(AppConfig.config_key == AI_WHY_CONFIG_KEY).first()
    if row:
        row.config_value = serialized
    else:
        db.add(AppConfig(config_key=AI_WHY_CONFIG_KEY, config_value=serialized))
    db.commit()
    with _SAVED_AI_WHY_LOCK:
        _SAVED_AI_WHY_DATA = payload
        _SAVED_AI_WHY_LOADED = True


def clear_conversion_funnel_cache() -> None:
    global _DEAL_STUDENTS_CACHE
    with _FUNNEL_LOCK:
        _FUNNEL_CACHE.clear()
    with _DEAL_STUDENTS_LOCK:
        _DEAL_STUDENTS_CACHE = None
    with _AI_WHY_LOCK:
        _AI_WHY_CACHE.clear()


def _strip_vi(text: Optional[str]) -> str:
    if not text:
        return ""
    s = str(text).strip().lower().replace("đ", "d")
    s = "".join(ch for ch in unicodedata.normalize("NFD", s) if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", s).strip()


def _match_stage_indices_from_text(raw_text: Optional[str]) -> Set[int]:
    norm = _strip_vi(raw_text)
    if not norm:
        return set()
    matched: Set[int] = set()
    for idx, (_, _, keywords) in enumerate(FUNNEL_STAGES):
        if any(kw in norm for kw in keywords):
            matched.add(idx)
    return matched


def _extract_stage_indices(
    status_tag: Optional[str],
    tag_timeline: Any,
    is_student_deal: bool = False,
) -> Set[int]:
    indices = _match_stage_indices_from_text(status_tag)
    if isinstance(tag_timeline, list):
        for entry in tag_timeline:
            if not isinstance(entry, dict):
                continue
            action = str(entry.get("action") or "add").strip().lower()
            if action in ("remove", "delete", "untag"):
                continue
            t_name = entry.get("tag") or entry.get("name") or ""
            indices.update(_match_stage_indices_from_text(t_name))
    if is_student_deal:
        indices.add(WON_STAGE_IDX)
    return indices


def _normalize_channel_scope_key(channel_scope: str) -> str:
    tokens = [t.strip() for t in (channel_scope or "zalo_all").split(",") if t.strip()]
    if not tokens or any(t in ("zalo_all", "all_channels", "all", "source_only") for t in tokens):
        return "zalo_all"
    zalo_keys = set(zalo_page_keys())
    valid_tokens: Set[str] = set()
    for tok in tokens:
        canonical = resolve_canonical_page_name(tok, fallback=tok)
        if tok in zalo_keys or canonical in zalo_keys or any(
            (v == canonical or k == tok) and (k in zalo_keys or v in zalo_keys)
            for k, v in KNOWN_PAGE_NAMES.items()
        ):
            valid_tokens.add(canonical)
    return ",".join(sorted(valid_tokens)) if valid_tokens else "zalo_all"


def _resolve_channel_pids(channel_scope: str) -> List[str]:
    norm_key = _normalize_channel_scope_key(channel_scope)
    zalo_keys = set(zalo_page_keys())
    if norm_key == "zalo_all":
        return sorted(zalo_keys)

    tokens = [t.strip() for t in norm_key.split(",") if t.strip()]
    possible_pids: Set[str] = set()
    for tok in tokens:
        canonical = resolve_canonical_page_name(tok, fallback=tok)
        for cand in (tok, canonical):
            if cand in zalo_keys:
                possible_pids.add(cand)
        for k, v in KNOWN_PAGE_NAMES.items():
            if v == canonical or k == tok:
                if k in zalo_keys:
                    possible_pids.add(k)
                if v in zalo_keys:
                    possible_pids.add(v)
    return sorted(possible_pids) if possible_pids else sorted(zalo_keys)


def _resolve_channel_filter(channel_scope: str):
    return DimLead.page_id.in_(_resolve_channel_pids(channel_scope))


def _parse_compact_stage_tl(stage_tl: Optional[str]) -> Tuple[Set[int], Dict[int, datetime]]:
    """Giải mã chuỗi compact '0|2026-12-01 10:00:00,1|...' đã pushdown từ PostgreSQL."""
    indices: Set[int] = set()
    first_at: Dict[int, datetime] = {}
    if not stage_tl:
        return indices, first_at
    for part in stage_tl.split(","):
        s_id, _, raw_ts = part.partition("|")
        if not s_id.isdigit():
            continue
        idx = int(s_id)
        if 0 <= idx < len(FUNNEL_STAGES):
            indices.add(idx)
            if raw_ts:
                dt = _strip_tz(parse_pancake_date(raw_ts))
                if dt and (idx not in first_at or dt < first_at[idx]):
                    first_at[idx] = dt
    return indices, first_at


def _load_deal_students(
    db: Session,
    bypass_cache: bool = False,
) -> Tuple[Set[str], Set[int], Dict[str, datetime], Dict[int, datetime]]:
    global _DEAL_STUDENTS_CACHE
    now_ts = time.time()
    if not bypass_cache:
        with _DEAL_STUDENTS_LOCK:
            if _DEAL_STUDENTS_CACHE and (now_ts - _DEAL_STUDENTS_CACHE[0]) < _DEAL_STUDENTS_TTL:
                return _DEAL_STUDENTS_CACHE[1]

    # Chỉ tải 3 cột scalar từ DealWin (KHÔNG đọc raw_data) để chốt chính xác chặng Đã là học viên + ngày chốt
    dw_rows = (
        db.query(DealWin.phone_number, DealWin.dim_lead_id, DealWin.timestamp)
        .filter(DealWin.is_student == True)
        .all()
    )
    deal_student_phones: Set[str] = set()
    deal_student_lead_ids: Set[int] = set()
    deal_student_ts_by_phone: Dict[str, datetime] = {}
    deal_student_ts_by_lead_id: Dict[int, datetime] = {}
    for dw_phone, dw_lid, dw_ts in dw_rows:
        dw_dt = _strip_tz(dw_ts) if dw_ts else None
        if dw_lid is not None:
            lid_int = int(dw_lid)
            deal_student_lead_ids.add(lid_int)
            if dw_dt and (lid_int not in deal_student_ts_by_lead_id or dw_dt < deal_student_ts_by_lead_id[lid_int]):
                deal_student_ts_by_lead_id[lid_int] = dw_dt
        np = normalize_phone(dw_phone) if dw_phone else None
        if np:
            deal_student_phones.add(np)
            if dw_dt and (np not in deal_student_ts_by_phone or dw_dt < deal_student_ts_by_phone[np]):
                deal_student_ts_by_phone[np] = dw_dt

    result = (
        deal_student_phones,
        deal_student_lead_ids,
        deal_student_ts_by_phone,
        deal_student_ts_by_lead_id,
    )
    with _DEAL_STUDENTS_LOCK:
        _DEAL_STUDENTS_CACHE = (now_ts, result)
    return result


def _query_funnel_rows(
    db: Session,
    start: datetime,
    end: datetime,
    norm_scope: str,
    norm_cohort: str,
) -> Tuple[List[Any], bool]:
    pids = _resolve_channel_pids(norm_scope)
    start_day = start.strftime("%Y-%m-%d")
    end_day = end.strftime("%Y-%m-%d")
    is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
    if is_pg:
        date_clause = (
            "d.first_created_at BETWEEN :start AND :end"
            if norm_cohort == "created"
            else "(d.first_created_at BETWEEN :start AND :end OR f.contacted_at BETWEEN :start AND :end)"
        )
        sql = text(
            f"""
            SELECT
                f.id AS act_id,
                f.status_tag,
                f.assigned_users,
                f.contacted_at,
                (
                    SELECT string_agg(dt, ',')
                    FROM (
                        SELECT btrim(x) AS dt
                        FROM unnest(string_to_array(COALESCE(f.contacted_dates, ''), ',')) AS x
                    ) cd
                    WHERE cd.dt >= :start_day AND cd.dt <= :end_day
                ) AS contact_days_str,
                (
                    SELECT string_agg(stage_id || '|' || min_ts, ',')
                    FROM (
                        SELECT
                            CASE
                                WHEN t LIKE '%co thong tin%' THEN '0'
                                WHEN t LIKE '%da gui tt%' OR t LIKE '%da gui thong tin%' THEN '1'
                                WHEN t LIKE '%remind%' THEN '2'
                                WHEN t LIKE '%quan tam sau%' THEN '3'
                                WHEN t LIKE '%dong y hoc%' THEN '4'
                                WHEN t LIKE '%da la hoc vien%' THEN '5'
                                ELSE NULL
                            END AS stage_id,
                            MIN(ts) AS min_ts
                        FROM (
                            SELECT
                                regexp_replace(
                                    lower(translate(COALESCE(e->>'tag', e->>'name', ''), :vi_src, :vi_dst)),
                                    '\\s+', ' ', 'g'
                                ) AS t,
                                COALESCE(e->>'tagged_at', e->>'inserted_at', '') AS ts
                            FROM json_array_elements(
                                CASE WHEN f.tag_timeline IS NOT NULL AND json_typeof(f.tag_timeline) = 'array'
                                     THEN f.tag_timeline ELSE '[]'::json END
                            ) AS e
                            WHERE LOWER(COALESCE(e->>'action', 'add')) NOT IN ('remove', 'delete', 'untag')
                        ) sub
                        GROUP BY 1
                    ) g
                    WHERE stage_id IS NOT NULL
                ) AS stage_tl,
                d.id AS lead_id,
                d.phone_number,
                d.page_id,
                d.first_created_at
            FROM fact_lead_activities f
            JOIN dim_leads d ON f.lead_id = d.id
            WHERE f.conversation_id NOT LIKE 'pzl_g_%'
              AND d.page_id = ANY(:pids)
              AND {date_clause}
            """
        )
        rows = db.execute(
            sql,
            {
                "pids": pids,
                "start": start,
                "end": end,
                "start_day": start_day,
                "end_day": end_day,
                "vi_src": _VI_SRC,
                "vi_dst": _VI_DST,
            },
        ).fetchall()
        return rows, True

    q = (
        db.query(
            FactLeadActivity.id.label("act_id"),
            FactLeadActivity.status_tag,
            FactLeadActivity.assigned_users,
            FactLeadActivity.contacted_at,
            FactLeadActivity.contacted_dates.label("contact_days_str"),
            FactLeadActivity.tag_timeline,
            DimLead.id.label("lead_id"),
            DimLead.phone_number,
            DimLead.page_id,
            DimLead.first_created_at,
        )
        .join(DimLead, FactLeadActivity.lead_id == DimLead.id)
        .filter(~FactLeadActivity.conversation_id.like("pzl_g_%"))
        .filter(DimLead.page_id.in_(pids))
    )
    if norm_cohort == "created":
        q = q.filter(DimLead.first_created_at.between(start, end))
    else:
        q = q.filter(
            or_(
                DimLead.first_created_at.between(start, end),
                FactLeadActivity.contacted_at.between(start, end),
            )
        )
    return q.all(), False


def _extract_stage_first_dates(tag_timeline: Any) -> Dict[int, datetime]:
    """Trích xuất thời điểm gắn tag ĐẦU TIÊN (action != remove/delete/untag) cho từng chặng (naive giờ VN)."""
    first_at: Dict[int, datetime] = {}
    if not isinstance(tag_timeline, list):
        return first_at
    for entry in tag_timeline:
        if not isinstance(entry, dict):
            continue
        action = str(entry.get("action") or "add").strip().lower()
        if action in ("remove", "delete", "untag"):
            continue
        t_name = entry.get("tag") or entry.get("name") or ""
        matched = _match_stage_indices_from_text(t_name)
        if not matched:
            continue
        raw_ts = entry.get("tagged_at") or entry.get("inserted_at")
        dt = _strip_tz(parse_pancake_date(raw_ts)) if raw_ts else None
        if not dt:
            continue
        for idx in matched:
            if idx not in first_at or dt < first_at[idx]:
                first_at[idx] = dt
    return first_at


def _deduplicate_and_build_records(
    raw_rows: List[Any],
    deal_student_phones: Set[str],
    deal_student_lead_ids: Set[int],
    now_vn: datetime,
    deal_student_ts_by_phone: Optional[Dict[str, datetime]] = None,
    deal_student_ts_by_lead_id: Optional[Dict[int, datetime]] = None,
    is_compact: bool = False,
    start_day: str = "",
    end_day: str = "",
) -> List[Dict[str, Any]]:
    """Gộp các hội thoại trùng SĐT chuẩn hóa thành 1 hành trình khách hàng duy nhất."""
    grouped: Dict[str, List[Any]] = defaultdict(list)
    for r in raw_rows:
        norm_p = normalize_phone(r.phone_number) if r.phone_number else None
        key = f"ph:{norm_p}" if norm_p else f"act:{r.act_id}"
        grouped[key].append(r)

    records: List[Dict[str, Any]] = []
    for key, rows in grouped.items():
        # Chọn hội thoại tương tác gần nhất làm hội thoại đại diện
        rows_sorted = sorted(
            rows,
            key=lambda x: (
                x.contacted_at or x.first_created_at or datetime.min,
                x.first_created_at or datetime.min,
            ),
            reverse=True,
        )
        primary = rows_sorted[0]
        norm_phone = normalize_phone(primary.phone_number) if primary.phone_number else ""

        ever_indices: Set[int] = set()
        stage_first_at: Dict[int, datetime] = {}
        merged_employees: List[str] = []
        seen_emp_norm: Set[str] = set()
        channels_seen: Set[str] = set()
        contact_days: Set[str] = set()

        is_student_deal = False
        earliest_deal_dt: Optional[datetime] = None
        for r in rows_sorted:
            if r.lead_id in deal_student_lead_ids:
                is_student_deal = True
                dt_l = (deal_student_ts_by_lead_id or {}).get(r.lead_id)
                if dt_l and (earliest_deal_dt is None or dt_l < earliest_deal_dt):
                    earliest_deal_dt = dt_l
            rp = normalize_phone(r.phone_number) if r.phone_number else None
            if rp and rp in deal_student_phones:
                is_student_deal = True
                dt_p = (deal_student_ts_by_phone or {}).get(rp)
                if dt_p and (earliest_deal_dt is None or dt_p < earliest_deal_dt):
                    earliest_deal_dt = dt_p

            if is_compact:
                ever_indices.update(_match_stage_indices_from_text(r.status_tag))
                tl_indices, tl_first_at = _parse_compact_stage_tl(r.stage_tl)
                ever_indices.update(tl_indices)
                for s_idx, s_dt in tl_first_at.items():
                    if s_idx not in stage_first_at or s_dt < stage_first_at[s_idx]:
                        stage_first_at[s_idx] = s_dt
            else:
                ever_indices.update(_extract_stage_indices(r.status_tag, r.tag_timeline, is_student_deal=False))
                for s_idx, s_dt in _extract_stage_first_dates(r.tag_timeline).items():
                    if s_idx not in stage_first_at or s_dt < stage_first_at[s_idx]:
                        stage_first_at[s_idx] = s_dt

            if r.assigned_users:
                for e in str(r.assigned_users).split(","):
                    ec = e.strip()
                    en = normalize_text(ec)
                    if ec and en not in seen_emp_norm:
                        seen_emp_norm.add(en)
                        merged_employees.append(ec)

            cname = resolve_canonical_page_name(r.page_id, fallback=r.page_id or "Khác")
            if cname:
                channels_seen.add(cname)

            raw_cd = getattr(r, "contact_days_str", None)
            if raw_cd:
                for tok in str(raw_cd).split(","):
                    d = tok.strip()
                    if d and (not start_day or start_day <= d <= end_day):
                        contact_days.add(d)
            if r.contacted_at:
                cd_last = r.contacted_at.strftime("%Y-%m-%d")
                if not start_day or start_day <= cd_last <= end_day:
                    contact_days.add(cd_last)

        if is_student_deal:
            ever_indices.add(WON_STAGE_IDX)
            if earliest_deal_dt and (
                WON_STAGE_IDX not in stage_first_at or earliest_deal_dt < stage_first_at[WON_STAGE_IDX]
            ):
                stage_first_at[WON_STAGE_IDX] = earliest_deal_dt

        highest_idx = max(ever_indices) if ever_indices else -1
        last_dt = primary.contacted_at or primary.first_created_at
        days_since = int(max(0.0, (now_vn - last_dt).total_seconds()) // 86400.0) if last_dt else 0
        primary_page_name = resolve_canonical_page_name(primary.page_id, fallback=primary.page_id or "Khác")
        assigned_primary = (primary.assigned_users or "").strip() or (
            ", ".join(merged_employees) if merged_employees else "Chưa phân công"
        )

        # Danh sách nhân viên (cho breakdown theo Sale)
        emp_list = [x.strip() for x in assigned_primary.split(",") if x.strip()] or ["Chưa phân công"]

        records.append(
            {
                "key": key,
                "act_id": primary.act_id,
                "lead_id": primary.lead_id,
                "phone_number": norm_phone or (primary.phone_number or ""),
                "page_id": primary.page_id,
                "page_name": primary_page_name,
                "channels_seen": channels_seen,
                "assigned_users": assigned_primary,
                "employees": emp_list,
                "all_employees": merged_employees or ["Chưa phân công"],
                "ever_indices": sorted(ever_indices),
                "stage_first_at": {s_idx: s_dt.strftime("%Y-%m-%d") for s_idx, s_dt in stage_first_at.items()},
                "contact_days": sorted(contact_days),
                "highest_stage_idx": highest_idx,
                "stage_key": FUNNEL_STAGES[highest_idx][0] if highest_idx >= 0 else "untagged",
                "stage_label": FUNNEL_STAGES[highest_idx][1] if highest_idx >= 0 else "Chưa gắn tag CRM",
                "last_contact_at": last_dt,
                "days_since_last_contact": days_since,
            }
        )

    return records


def _load_funnel_dataset(
    db: Session,
    start: datetime,
    end: datetime,
    channel_scope: str,
    cohort_mode: str,
    employee: Optional[str] = None,
    bypass_cache: bool = False,
) -> List[Dict[str, Any]]:
    norm_scope = _normalize_channel_scope_key(channel_scope)
    norm_cohort = "created" if (cohort_mode or "active").strip().lower() == "created" else "active"
    start_s = start.strftime("%Y-%m-%d")
    end_s = end.strftime("%Y-%m-%d")
    cache_key = (start_s, end_s, norm_scope, norm_cohort, None)
    zalo_all_key = (start_s, end_s, "zalo_all", norm_cohort, None)
    now_ts = time.time()
    records: Optional[List[Dict[str, Any]]] = None

    if not bypass_cache:
        with _FUNNEL_LOCK:
            cached = _FUNNEL_CACHE.get(cache_key)
            if cached and (now_ts - cached[0]) < _FUNNEL_TTL:
                records = cached[1]
            elif norm_scope != "zalo_all":
                all_cached = _FUNNEL_CACHE.get(zalo_all_key)
                if all_cached and (now_ts - all_cached[0]) < _FUNNEL_TTL:
                    target_pages = {t.strip() for t in norm_scope.split(",") if t.strip()}
                    records = [r for r in all_cached[1] if target_pages.intersection(r["channels_seen"])]

    if records is None:
        is_owner = False
        event: Optional[threading.Event] = None
        if not bypass_cache:
            with _FUNNEL_LOCK:
                cached = _FUNNEL_CACHE.get(cache_key)
                if cached and (time.time() - cached[0]) < _FUNNEL_TTL:
                    records = cached[1]
                else:
                    existing_ev = _FUNNEL_INFLIGHT.get(cache_key)
                    if existing_ev is not None:
                        event = existing_ev
                    else:
                        event = threading.Event()
                        _FUNNEL_INFLIGHT[cache_key] = event
                        is_owner = True

            if records is None and not is_owner and event is not None:
                event.wait(timeout=30.0)
                with _FUNNEL_LOCK:
                    cached = _FUNNEL_CACHE.get(cache_key)
                    if cached and (time.time() - cached[0]) < _FUNNEL_TTL:
                        records = cached[1]

        if records is None:
            try:
                now_vn = datetime.now(VN_TZ).replace(tzinfo=None)
                raw_rows, is_compact = _query_funnel_rows(db, start, end, norm_scope, norm_cohort)
                (
                    deal_student_phones,
                    deal_student_lead_ids,
                    deal_student_ts_by_phone,
                    deal_student_ts_by_lead_id,
                ) = _load_deal_students(db, bypass_cache=bypass_cache)

                records = _deduplicate_and_build_records(
                    raw_rows,
                    deal_student_phones,
                    deal_student_lead_ids,
                    now_vn,
                    deal_student_ts_by_phone=deal_student_ts_by_phone,
                    deal_student_ts_by_lead_id=deal_student_ts_by_lead_id,
                    is_compact=is_compact,
                    start_day=start_s,
                    end_day=end_s,
                )

                done_ts = time.time()
                with _FUNNEL_LOCK:
                    if len(_FUNNEL_CACHE) >= _FUNNEL_MAX_KEYS:
                        expired = [k for k, (t, _) in _FUNNEL_CACHE.items() if done_ts - t >= _FUNNEL_TTL]
                        for k in expired:
                            _FUNNEL_CACHE.pop(k, None)
                        if len(_FUNNEL_CACHE) >= _FUNNEL_MAX_KEYS:
                            _FUNNEL_CACHE.pop(next(iter(_FUNNEL_CACHE)), None)
                    _FUNNEL_CACHE[cache_key] = (done_ts, records)
            finally:
                if is_owner and event is not None:
                    with _FUNNEL_LOCK:
                        _FUNNEL_INFLIGHT.pop(cache_key, None)
                    event.set()

    if employee and employee.strip():
        emp_clean = employee.strip()
        if normalize_text(emp_clean) in ("chua phan cong", "chưa phân công"):
            return [r for r in records if r["assigned_users"] == "Chưa phân công"]
        return [
            r for r in records
            if employee_matches_field(r["assigned_users"], emp_clean)
            or any(employee_matches_field(e, emp_clean) for e in r["all_employees"])
        ]
    return records


def _record_ever_set(r: Dict[str, Any]) -> Set[int]:
    ev = r.get("ever_indices")
    if ev is not None:
        return set(ev)
    hi = int(r.get("highest_stage_idx", -1))
    return {hi} if hi >= 0 else set()


def _compute_branch_counts(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Đếm chính xác các nhánh: Đã gửi TT -> Remind, Đã gửi TT -> QTS trực tiếp, Remind -> QTS."""
    reached = [0] * len(FUNNEL_STAGES)
    to_qts_direct = 0
    remind_to_qts = 0
    for r in records:
        hi = r["highest_stage_idx"]
        if hi < 0:
            continue
        ever = _record_ever_set(r)
        reached[0] += 1
        if hi >= 1:
            reached[1] += 1
        if REMIND_STAGE_IDX in ever:
            reached[REMIND_STAGE_IDX] += 1
        if hi >= QTS_STAGE_IDX:
            reached[QTS_STAGE_IDX] += 1
            if REMIND_STAGE_IDX in ever:
                remind_to_qts += 1
            else:
                to_qts_direct += 1
        if hi >= 4:
            reached[4] += 1
        if hi >= WON_STAGE_IDX:
            reached[WON_STAGE_IDX] += 1

    def _pct(num: int, den: int) -> Optional[float]:
        return round(num / den * 100.0, 1) if den > 0 else None

    return {
        "reached": reached,
        "to_qts_direct_count": to_qts_direct,
        "remind_to_qts_count": remind_to_qts,
        "rates": {
            "ctt_to_dgtt": _pct(reached[1], reached[0]),
            "dgtt_to_remind": _pct(reached[REMIND_STAGE_IDX], reached[1]),
            "dgtt_to_qts_direct": _pct(to_qts_direct, reached[1]),
            "dgtt_to_qts": _pct(reached[QTS_STAGE_IDX], reached[1]),
            "remind_to_qts": _pct(remind_to_qts, reached[REMIND_STAGE_IDX]),
            "qts_to_dyh": _pct(reached[4], reached[QTS_STAGE_IDX]),
            "dyh_to_hv": _pct(reached[WON_STAGE_IDX], reached[4]),
        },
    }


def _compute_funnel_metrics(records: List[Dict[str, Any]], ghost_days: int) -> Dict[str, Any]:
    """Tính KPI phễu 6 chặng (Remind là nhánh tùy chọn giữa Đã gửi TT và Quan tâm sâu)."""
    bc = _compute_branch_counts(records)
    reached: List[int] = bc["reached"]
    rates = bc["rates"]
    stuck = [0] * len(FUNNEL_STAGES)
    ghosted = [0] * len(FUNNEL_STAGES)
    stuck_days_sum = [0] * len(FUNNEL_STAGES)

    in_funnel = 0
    untagged = 0

    for r in records:
        hi = r["highest_stage_idx"]
        if hi < 0:
            untagged += 1
            continue
        in_funnel += 1
        stuck[hi] += 1
        stuck_days_sum[hi] += r["days_since_last_contact"]
        if 0 <= hi <= MAX_NON_WON_IDX and r["days_since_last_contact"] >= ghost_days:
            ghosted[hi] += 1

    top_count = reached[0]
    stages_out: List[Dict[str, Any]] = []
    biggest_dropoff: Optional[Dict[str, Any]] = None

    parent_map = {
        1: 0,
        REMIND_STAGE_IDX: 1,
        QTS_STAGE_IDX: 1,
        4: QTS_STAGE_IDX,
        WON_STAGE_IDX: 4,
    }

    for idx, (s_key, s_label, _) in enumerate(FUNNEL_STAGES):
        r_cnt = reached[idx]
        pct_of_top = round((r_cnt / top_count * 100.0), 1) if top_count > 0 else 0.0
        is_branch = idx == REMIND_STAGE_IDX
        if idx == 0:
            step_cr = 100.0 if top_count > 0 else 0.0
            drop_cnt = 0
            drop_pct = 0.0
        else:
            parent_idx = parent_map[idx]
            prev_cnt = reached[parent_idx]
            step_cr = round((r_cnt / prev_cnt * 100.0), 1) if prev_cnt > 0 else 0.0
            drop_cnt = max(0, prev_cnt - r_cnt)
            drop_pct = round((drop_cnt / prev_cnt * 100.0), 1) if prev_cnt > 0 else 0.0
            # Remind là nhánh bám đuổi tùy chọn nên không tính làm điểm rơi chính so với tuyến chính
            if not is_branch and prev_cnt >= 5:
                if biggest_dropoff is None or drop_pct > biggest_dropoff["drop_off_pct"] or (
                    drop_pct == biggest_dropoff["drop_off_pct"] and drop_cnt > biggest_dropoff["drop_off_count"]
                ):
                    biggest_dropoff = {
                        "from_key": FUNNEL_STAGES[parent_idx][0],
                        "from_label": FUNNEL_STAGES[parent_idx][1],
                        "to_key": s_key,
                        "to_label": s_label,
                        "drop_off_count": drop_cnt,
                        "drop_off_pct": drop_pct,
                        "step_conversion_pct": step_cr,
                    }

        avg_days = round(stuck_days_sum[idx] / stuck[idx], 1) if stuck[idx] > 0 else 0.0
        stages_out.append(
            {
                "key": s_key,
                "label": s_label,
                "reached_count": r_cnt,
                "pct_of_top": pct_of_top,
                "step_conversion_pct": step_cr,
                "drop_off_count": drop_cnt,
                "drop_off_pct": drop_pct,
                "stuck_current_count": stuck[idx],
                "ghosted_count": ghosted[idx],
                "avg_days_stuck": avg_days,
                "is_branch": is_branch,
            }
        )

    won_count = reached[WON_STAGE_IDX]
    overall_cr = round((won_count / top_count * 100.0), 1) if top_count > 0 else 0.0
    total_ghosted = sum(ghosted[:WON_STAGE_IDX])

    top_ghost_stage: Optional[Dict[str, Any]] = None
    best_g_idx = max(range(WON_STAGE_IDX), key=lambda i: ghosted[i])
    if ghosted[best_g_idx] > 0:
        top_ghost_stage = {
            "key": FUNNEL_STAGES[best_g_idx][0],
            "label": FUNNEL_STAGES[best_g_idx][1],
            "ghosted_count": ghosted[best_g_idx],
        }

    branch_transitions = {
        "dgtt_total": reached[1],
        "to_remind_count": reached[REMIND_STAGE_IDX],
        "dgtt_to_remind_pct": rates["dgtt_to_remind"] or 0.0,
        "to_qts_direct_count": bc["to_qts_direct_count"],
        "dgtt_to_qts_direct_pct": rates["dgtt_to_qts_direct"] or 0.0,
        "to_qts_total_count": reached[QTS_STAGE_IDX],
        "dgtt_to_qts_total_pct": rates["dgtt_to_qts"] or 0.0,
        "remind_to_qts_count": bc["remind_to_qts_count"],
        "remind_to_qts_pct": rates["remind_to_qts"] or 0.0,
    }

    return {
        "kpis": {
            "total_in_funnel": in_funnel,
            "total_untagged": untagged,
            "won_count": won_count,
            "overall_conversion_pct": overall_cr,
            "total_ghosted": total_ghosted,
            "ghost_days": ghost_days,
            "biggest_dropoff": biggest_dropoff,
            "top_ghost_stage": top_ghost_stage,
        },
        "branch_transitions": branch_transitions,
        "stages": stages_out,
    }


def _compute_direct_step_rates(
    group_recs: List[Dict[str, Any]],
) -> Tuple[Dict[str, Optional[float]], Dict[str, Tuple[int, int]]]:
    """Tính tỷ lệ nhảy thẳng sang tag kế tiếp cho 6 cặp chuyển chặng trong Ma trận chuyển đổi."""
    pairs = (
        ("ctt_to_dgtt", 0, 1),
        ("dgtt_to_remind", 1, REMIND_STAGE_IDX),
        ("dgtt_to_qts", 1, QTS_STAGE_IDX),
        ("remind_to_qts", REMIND_STAGE_IDX, QTS_STAGE_IDX),
        ("qts_to_dyh", QTS_STAGE_IDX, 4),
        ("dyh_to_hv", 4, WON_STAGE_IDX),
    )

    def _reached(hi: int, ever: Set[int], idx: int) -> bool:
        if hi < 0:
            return False
        if idx == REMIND_STAGE_IDX:
            return REMIND_STAGE_IDX in ever
        return hi >= idx

    parsed = []
    for r in group_recs:
        hi = int(r.get("highest_stage_idx", -1))
        if hi < 0:
            continue
        ever = _record_ever_set(r)
        parsed.append((hi, ever))

    rates: Dict[str, Optional[float]] = {}
    counts: Dict[str, Tuple[int, int]] = {}
    for key, src_idx, dst_idx in pairs:
        denom = 0
        hits = 0
        for hi, ever in parsed:
            if not _reached(hi, ever, src_idx):
                continue
            denom += 1
            later = sorted(k for k in ever if k > src_idx)
            next_idx = later[0] if later else (hi if hi > src_idx else None)
            if next_idx == dst_idx:
                hits += 1
        counts[key] = (denom, hits)
        rates[key] = round(hits / denom * 100.0, 1) if denom > 0 else None
    return rates, counts


def _build_breakdown_rows(
    records: List[Dict[str, Any]],
    ghost_days: int,
    group_by: str,
) -> List[Dict[str, Any]]:
    buckets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in records:
        if r["highest_stage_idx"] < 0:
            continue
        if group_by == "employee":
            for emp in r["employees"]:
                buckets[emp].append(r)
        else:
            buckets[r["page_name"]].append(r)

    rows_out: List[Dict[str, Any]] = []
    for label, group_recs in buckets.items():
        bc = _compute_branch_counts(group_recs)
        reached = bc["reached"]
        step_rates = bc["rates"]
        direct_step_rates, direct_counts = _compute_direct_step_rates(group_recs)
        ghosted_cnt = sum(
            1 for r in group_recs
            if 0 <= r["highest_stage_idx"] <= MAX_NON_WON_IDX and r["days_since_last_contact"] >= ghost_days
        )

        # Chỉ xét các tuyến chính để tìm chặng vướng nhất (tránh đánh nhầm tỷ lệ vào Remind là yếu)
        core_checks = [
            ("ctt_to_dgtt", "Có TT → Đã gửi TT", reached[0], reached[1]),
            ("dgtt_to_qts", "Đã gửi TT → QTS", reached[1], reached[QTS_STAGE_IDX]),
            ("qts_to_dyh", "QTS → Đồng ý học", reached[QTS_STAGE_IDX], reached[4]),
            ("dyh_to_hv", "Đồng ý → Học viên", reached[4], reached[WON_STAGE_IDX]),
        ]
        weakest: Optional[Dict[str, Any]] = None
        for t_key, t_label, denom, num in core_checks:
            rate = step_rates.get(t_key)
            if denom >= 3 and rate is not None:
                if weakest is None or rate < weakest["rate"]:
                    weakest = {"label": t_label, "rate": rate, "drop_count": denom - num}

        direct_weakest: Optional[Dict[str, Any]] = None
        for t_key, t_label, _, _ in core_checks:
            denom, num = direct_counts[t_key]
            rate = direct_step_rates.get(t_key)
            if denom >= 3 and rate is not None:
                if direct_weakest is None or rate < direct_weakest["rate"]:
                    direct_weakest = {"label": t_label, "rate": rate, "drop_count": denom - num}

        overall_cr = round(reached[WON_STAGE_IDX] / reached[0] * 100.0, 1) if reached[0] > 0 else 0.0
        rows_out.append(
            {
                "name": label,
                "in_funnel": reached[0],
                "stage_counts": {FUNNEL_STAGES[i][0]: reached[i] for i in range(len(FUNNEL_STAGES))},
                "step_rates": step_rates,
                "direct_step_rates": direct_step_rates,
                "overall_cr_pct": overall_cr,
                "ghosted_count": ghosted_cnt,
                "weakest_transition": weakest,
                "direct_weakest_transition": direct_weakest,
            }
        )

    rows_out.sort(key=lambda x: (x["in_funnel"], x["ghosted_count"]), reverse=True)
    return rows_out


def _compute_ghost_aging_and_why(
    records: List[Dict[str, Any]],
    kpis: Dict[str, Any],
    stages: List[Dict[str, Any]],
    by_channel: List[Dict[str, Any]],
    by_employee: List[Dict[str, Any]],
    ghost_days: int,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Phân bổ tuổi ghost theo chặng & chẩn đoán định lượng nguyên nhân rụng (0 chi phí AI)."""
    fresh_upper = max(ghost_days + 7, 14)
    aging_buckets = [
        {
            "stage_key": FUNNEL_STAGES[i][0],
            "stage_label": FUNNEL_STAGES[i][1],
            "fresh_ghost": 0,
            "mid_ghost": 0,
            "cold_ghost": 0,
            "total_ghost": 0,
        }
        for i in range(WON_STAGE_IDX)
    ]

    total_ghost = 0
    missing_phone_ghost = 0
    unassigned_ghost = 0
    salvageable_ghost = 0

    for r in records:
        hi = r["highest_stage_idx"]
        days = r["days_since_last_contact"]
        if 0 <= hi <= MAX_NON_WON_IDX and days >= ghost_days:
            total_ghost += 1
            b = aging_buckets[hi]
            b["total_ghost"] += 1
            if days <= fresh_upper:
                b["fresh_ghost"] += 1
                salvageable_ghost += 1
            elif days <= 30:
                b["mid_ghost"] += 1
            else:
                b["cold_ghost"] += 1
            if not (r.get("phone_number") or "").strip():
                missing_phone_ghost += 1
            if r.get("assigned_users") == "Chưa phân công":
                unassigned_ghost += 1

    in_funnel = int(kpis.get("total_in_funnel") or 0)
    untagged = int(kpis.get("total_untagged") or 0)
    untagged_pct = round(untagged / (in_funnel + untagged) * 100.0, 1) if (in_funnel + untagged) > 0 else 0.0
    avg_overall_cr = float(kpis.get("overall_conversion_pct") or 0.0)

    def _find_outliers(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        outliers: List[Dict[str, Any]] = []
        for row in rows:
            cnt = int(row.get("in_funnel") or 0)
            if cnt < 5:
                continue
            cr = float(row.get("overall_cr_pct") or 0.0)
            delta = round(cr - avg_overall_cr, 1)
            wt = row.get("weakest_transition")
            if delta < -1.0 or (wt and wt.get("rate", 100) < 35):
                outliers.append(
                    {
                        "label": row["name"],
                        "metric_label": wt["label"] if wt else "Chốt toàn phễu",
                        "value_pct": cr,
                        "avg_pct": avg_overall_cr,
                        "delta_pct": delta,
                        "count": cnt,
                        "ghosted_count": int(row.get("ghosted_count") or 0),
                    }
                )
        outliers.sort(key=lambda x: (x["delta_pct"], -x["ghosted_count"]))
        return outliers[:3]

    channel_outliers = _find_outliers(by_channel)
    employee_outliers = _find_outliers(by_employee)

    diagnostics: List[Dict[str, Any]] = []
    if salvageable_ghost > 0:
        top_fresh_idx = max(range(WON_STAGE_IDX), key=lambda i: aging_buckets[i]["fresh_ghost"])
        top_fresh = aging_buckets[top_fresh_idx]
        diagnostics.append(
            {
                "id": "salvageable_ghost",
                "severity": "high" if salvageable_ghost >= 10 else "medium",
                "title": f"{salvageable_ghost} khách ghost còn trong vùng cứu ngay ({ghost_days}–{fresh_upper} ngày)",
                "detail": f"Tập trung nhiều nhất ở chặng {top_fresh['stage_label']} ({top_fresh['fresh_ghost']} khách). Nhắc lại trong giai đoạn này dễ kéo phản hồi nhất.",
                "action_label": f"Xem {top_fresh['stage_label']}",
                "filter_stage_key": top_fresh["stage_key"],
                "filter_only_ghosted": True,
            }
        )

    bd = kpis.get("biggest_dropoff")
    if bd:
        diagnostics.append(
            {
                "id": "biggest_dropoff",
                "severity": "high",
                "title": f"Rụng mạnh nhất ở bước {bd['from_label']} → {bd['to_label']} (-{bd['drop_off_pct']}%)",
                "detail": f"Có {bd['drop_off_count']:,} khách chưa đi tiếp sang chặng {bd['to_label']}. Bấm phân tích AI để soi lý do khách dừng lại.",
                "action_label": f"Lọc {bd['from_label']}",
                "filter_stage_key": bd["from_key"],
                "filter_only_ghosted": True,
            }
        )

    if total_ghost > 0 and missing_phone_ghost > 0:
        mp_pct = round(missing_phone_ghost / total_ghost * 100.0, 1)
        if mp_pct >= 15.0:
            diagnostics.append(
                {
                    "id": "missing_phone",
                    "severity": "medium",
                    "title": f"{mp_pct}% khách ghost chưa có SĐT ({missing_phone_ghost}/{total_ghost})",
                    "detail": "Không có SĐT nên đội Sale không thể gọi điện hay chuyển sang Zalo khi khách ngưng phản hồi trên kênh chat.",
                    "action_label": "Xem toàn bộ ghost",
                    "filter_stage_key": "all",
                    "filter_only_ghosted": True,
                }
            )

    if total_ghost > 0 and unassigned_ghost > 0:
        diagnostics.append(
            {
                "id": "unassigned_ghost",
                "severity": "high" if unassigned_ghost >= 5 else "medium",
                "title": f"{unassigned_ghost} khách ghost đang 'Chưa phân công'",
                "detail": "Khách chưa có người phụ trách rõ ràng dễ bị bỏ sót khi cần follow-up.",
                "action_label": "Xem toàn bộ ghost",
                "filter_stage_key": "all",
                "filter_only_ghosted": True,
            }
        )
    elif untagged_pct >= 15.0 and len(diagnostics) < 4:
        diagnostics.append(
            {
                "id": "untagged_gap",
                "severity": "info",
                "title": f"{untagged_pct}% khách chưa gắn tag CRM ({untagged:,} khách)",
                "detail": "Độ phủ tag thấp khiến số liệu phễu có thể bỏ sót khách đang được chăm sóc thực tế.",
                "action_label": "Rà khách chưa tag",
                "filter_stage_key": "untagged",
                "filter_only_ghosted": False,
            }
        )

    if channel_outliers and len(diagnostics) < 4:
        co = channel_outliers[0]
        if co["delta_pct"] < -2.0:
            diagnostics.append(
                {
                    "id": "channel_outlier",
                    "severity": "medium",
                    "title": f"Kênh '{co['label']}' thấp hơn TB {abs(co['delta_pct'])} đ%",
                    "detail": f"Chốt toàn phễu {co['value_pct']}% so với TB {co['avg_pct']}% (tập mẫu {co['count']} khách, {co['ghosted_count']} ghost).",
                    "action_label": "Xem khách ghost",
                    "filter_stage_key": "all",
                    "filter_only_ghosted": True,
                }
            )

    why_insights = {
        "fresh_upper_days": fresh_upper,
        "ghost_missing_phone_count": missing_phone_ghost,
        "ghost_missing_phone_pct": round(missing_phone_ghost / total_ghost * 100.0, 1) if total_ghost > 0 else 0.0,
        "ghost_unassigned_count": unassigned_ghost,
        "ghost_unassigned_pct": round(unassigned_ghost / total_ghost * 100.0, 1) if total_ghost > 0 else 0.0,
        "salvageable_ghost_count": salvageable_ghost,
        "untagged_pct": untagged_pct,
        "avg_overall_cr": avg_overall_cr,
        "channel_outliers": channel_outliers,
        "employee_outliers": employee_outliers,
        "diagnostics": diagnostics[:4],
    }
    return aging_buckets, why_insights


class AiWhyInsightRequest(BaseModel):
    start_date: str
    end_date: str
    channel_scope: str = "zalo_all"
    cohort_mode: str = "active"
    employee: Optional[str] = None
    ghost_days: int = Field(default=7, ge=1, le=90)
    stage_key: Optional[str] = None
    bypass_cache: bool = False


def _clean_msg_text(raw: Any) -> str:
    txt = html.unescape(str(raw or ""))
    txt = re.sub(r"<br\s*/?>", "\n", txt, flags=re.IGNORECASE)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt


def _is_customer_message(msg: Dict[str, Any]) -> Optional[bool]:
    raw_role = str(msg.get("role") or "").strip().lower()
    if raw_role in ("khách hàng", "khach hang", "customer", "user"):
        return True
    if raw_role in ("sale", "admin", "staff", "page", "sale/admin", "nhân viên", "nhan vien"):
        return False
    return None


def _compute_stage_transitions(records: List[Dict[str, Any]], ghost_days: int) -> Dict[str, Dict[str, Any]]:
    """Tính tỷ lệ chuyển trực tiếp (không trùng lặp, tổng = 100%) sang tag tiếp theo ngay sau chặng nguồn."""
    def _reached(r: Dict[str, Any], idx: int) -> bool:
        hi = int(r.get("highest_stage_idx", -1))
        if hi < 0:
            return False
        if idx == REMIND_STAGE_IDX:
            return REMIND_STAGE_IDX in _record_ever_set(r)
        return hi >= idx

    out: Dict[str, Dict[str, Any]] = {}
    for src_idx in range(WON_STAGE_IDX):
        src_key = FUNNEL_STAGES[src_idx][0]
        src_recs = [r for r in records if _reached(r, src_idx)]
        base_cnt = len(src_recs)
        direct_counts: Dict[int, int] = {dst_idx: 0 for dst_idx in range(src_idx + 1, len(FUNNEL_STAGES))}
        stuck_cnt = 0
        ghost_cnt = 0

        for r in src_recs:
            ever = _record_ever_set(r)
            hi = int(r.get("highest_stage_idx", -1))
            # Lấy tag nhỏ nhất lớn hơn src_idx mà khách thực sự đã đi qua (bước tiếp theo trực tiếp)
            later = sorted(k for k in ever if k > src_idx)
            if later:
                next_idx = later[0]
                if next_idx in direct_counts:
                    direct_counts[next_idx] += 1
            elif hi > src_idx:
                # Fallback phòng hờ khi ever_indices thiếu nhưng highest_stage_idx lớn hơn
                direct_counts[hi] += 1
            else:
                stuck_cnt += 1
                if r.get("days_since_last_contact", 0) >= ghost_days:
                    ghost_cnt += 1

        targets: List[Dict[str, Any]] = []
        cumulative_targets: List[Dict[str, Any]] = []
        for dst_idx in range(src_idx + 1, len(FUNNEL_STAGES)):
            cnt = direct_counts[dst_idx]
            cum_cnt = sum(1 for r in src_recs if _reached(r, dst_idx))
            targets.append(
                {
                    "to_key": FUNNEL_STAGES[dst_idx][0],
                    "to_label": FUNNEL_STAGES[dst_idx][1],
                    "count": cnt,
                    "rate_pct": round(cnt / base_cnt * 100.0, 1) if base_cnt > 0 else 0.0,
                }
            )
            cumulative_targets.append(
                {
                    "to_key": FUNNEL_STAGES[dst_idx][0],
                    "to_label": FUNNEL_STAGES[dst_idx][1],
                    "count": cum_cnt,
                    "rate_pct": round(cum_cnt / base_cnt * 100.0, 1) if base_cnt > 0 else 0.0,
                }
            )
        out[src_key] = {
            "base_count": base_cnt,
            "stuck_count": stuck_cnt,
            "stuck_pct": round(stuck_cnt / base_cnt * 100.0, 1) if base_cnt > 0 else 0.0,
            "ghosted_count": ghost_cnt,
            "targets": targets,
            "cumulative_targets": cumulative_targets,
        }
    return out


def _compute_tag_trend(
    records: List[Dict[str, Any]],
    start: datetime,
    end: datetime,
) -> List[Dict[str, Any]]:
    """Đếm số khách DUY NHẤT được gắn mỗi tag lần đầu theo từng ngày trong [start, end]."""
    start_day = start.date()
    end_day = end.date()
    if end_day < start_day:
        return []
    start_str = start_day.strftime("%Y-%m-%d")
    end_str = end_day.strftime("%Y-%m-%d")

    stage_keys = [s_key for s_key, _, _ in FUNNEL_STAGES]
    daily: Dict[str, Dict[str, Any]] = {}
    cur = start_day
    while cur <= end_day:
        d_str = cur.strftime("%Y-%m-%d")
        row: Dict[str, Any] = {"date": d_str}
        for sk in stage_keys:
            row[sk] = 0
        daily[d_str] = row
        cur += timedelta(days=1)

    for r in records:
        first_map = r.get("stage_first_at") or {}
        for s_idx, d_str in first_map.items():
            idx_int = int(s_idx)
            if 0 <= idx_int < len(stage_keys) and start_str <= d_str <= end_str:
                daily[d_str][stage_keys[idx_int]] += 1

    return [daily[k] for k in sorted(daily.keys())]


def _compute_care_trend(
    records: List[Dict[str, Any]],
    start: datetime,
    end: datetime,
) -> List[Dict[str, Any]]:
    """Đếm số khách DUY NHẤT có tag (chặng cao nhất hiện tại) được nhắn theo từng ngày trong [start, end]."""
    start_day = start.date()
    end_day = end.date()
    if end_day < start_day:
        return []

    stage_keys = [s_key for s_key, _, _ in FUNNEL_STAGES]
    daily: Dict[str, Dict[str, Any]] = {}
    cur = start_day
    while cur <= end_day:
        d_str = cur.strftime("%Y-%m-%d")
        row: Dict[str, Any] = {"date": d_str}
        for sk in stage_keys:
            row[sk] = 0
        daily[d_str] = row
        cur += timedelta(days=1)

    for r in records:
        hi = r["highest_stage_idx"]
        if 0 <= hi < len(stage_keys):
            sk = stage_keys[hi]
            for d_str in r.get("contact_days") or ():
                if d_str in daily:
                    daily[d_str][sk] += 1

    return [daily[k] for k in sorted(daily.keys())]


@router.get("/summary")
def get_conversion_funnel_summary(
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
    channel_scope: str = Query(default="zalo_all"),
    cohort_mode: str = Query(default="active"),
    employee: Optional[str] = None,
    ghost_days: int = Query(default=7, ge=1, le=90),
    bypass_cache: bool = Query(default=False),
    db: Session = Depends(get_db),
):
    try:
        start, end = resolve_period(start_date, end_date)
        all_records = _load_funnel_dataset(
            db, start, end, channel_scope, cohort_mode, employee=None, bypass_cache=bypass_cache
        )
        emp_set: Set[str] = set()
        for r in all_records:
            emp_set.update(r["employees"])
        employees = sorted(emp_set, key=lambda x: (x == "Chưa phân công", normalize_text(x)))

        filtered_records = all_records
        if employee and employee.strip():
            emp_clean = employee.strip()
            if normalize_text(emp_clean) in ("chua phan cong", "chưa phân công"):
                filtered_records = [r for r in all_records if r["assigned_users"] == "Chưa phân công"]
            else:
                filtered_records = [
                    r for r in all_records
                    if employee_matches_field(r["assigned_users"], emp_clean)
                    or any(employee_matches_field(e, emp_clean) for e in r["all_employees"])
                ]

        metrics = _compute_funnel_metrics(filtered_records, ghost_days)
        by_channel = _build_breakdown_rows(filtered_records, ghost_days, "channel")
        by_employee = _build_breakdown_rows(all_records if not employee else filtered_records, ghost_days, "employee")
        ghost_aging_by_stage, why_insights = _compute_ghost_aging_and_why(
            filtered_records, metrics["kpis"], metrics["stages"], by_channel, by_employee, ghost_days
        )
        tag_trend = _compute_tag_trend(filtered_records, start, end)
        care_trend = _compute_care_trend(filtered_records, start, end)
        stage_transitions = _compute_stage_transitions(filtered_records, ghost_days)
        saved_ai_why = _load_saved_ai_why(db)

        return {
            "start_date": start.strftime("%Y-%m-%d"),
            "end_date": end.strftime("%Y-%m-%d"),
            "channel_scope": _normalize_channel_scope_key(channel_scope),
            "cohort_mode": "created" if cohort_mode == "created" else "active",
            "ghost_days": ghost_days,
            "zalo_channels": sorted(ZALO_PAGE_NAMES),
            "employees": employees,
            "untagged_count": metrics["kpis"]["total_untagged"],
            **metrics,
            "stage_transitions": stage_transitions,
            "tag_trend": tag_trend,
            "care_trend": care_trend,
            "ghost_aging_by_stage": ghost_aging_by_stage,
            "why_insights": why_insights,
            "saved_ai_why": saved_ai_why,
            "by_channel": by_channel,
            "by_employee": by_employee,
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception(f"conversion_funnel summary failed: {exc}")
        raise HTTPException(status_code=500, detail=f"Lỗi tải phễu chuyển đổi: {str(exc)[:180]}")


@router.post("/ai-why-insight")
def analyze_conversion_funnel_why(
    req: AiWhyInsightRequest,
    db: Session = Depends(get_db),
):
    """Phân tích AI nguyên nhân gốc khiến khách rụng/ghost ở 1 chặng cụ thể (cache RAM 30 phút, tối đa 18 mẫu)."""
    try:
        from backend.ai_rag import _mask_phone_numbers, _parse_json_dict, call_gemini_generate, get_gemini_api_key

        start_dt = datetime.strptime(req.start_date[:10], "%Y-%m-%d")
        end_dt = datetime.strptime(req.end_date[:10], "%Y-%m-%d")
        start, end = resolve_period(start_dt, end_dt)
        norm_scope = _normalize_channel_scope_key(req.channel_scope)
        norm_cohort = "created" if (req.cohort_mode or "active").strip().lower() == "created" else "active"
        emp_key = req.employee.strip() if req.employee and req.employee.strip() else ""

        records = _load_funnel_dataset(
            db, start, end, norm_scope, norm_cohort, employee=emp_key or None, bypass_cache=False
        )
        metrics = _compute_funnel_metrics(records, req.ghost_days)

        resolved_stage_key = (req.stage_key or "").strip()
        if resolved_stage_key not in STAGE_KEY_TO_IDX or resolved_stage_key == "da_la_hoc_vien":
            bd = metrics["kpis"].get("biggest_dropoff")
            tg = metrics["kpis"].get("top_ghost_stage")
            if bd and bd.get("from_key") in STAGE_KEY_TO_IDX:
                resolved_stage_key = bd["from_key"]
            elif tg and tg.get("key") in STAGE_KEY_TO_IDX:
                resolved_stage_key = tg["key"]
            else:
                resolved_stage_key = "da_gui_tt"

        stage_label = STAGE_KEY_TO_LABEL.get(resolved_stage_key, resolved_stage_key)
        cache_key = (
            start.strftime("%Y-%m-%d"),
            end.strftime("%Y-%m-%d"),
            norm_scope,
            norm_cohort,
            normalize_text(emp_key),
            req.ghost_days,
            resolved_stage_key,
        )

        now_ts = time.time()
        if not req.bypass_cache:
            with _AI_WHY_LOCK:
                cached = _AI_WHY_CACHE.get(cache_key)
                if cached and (now_ts - cached[0]) < _AI_WHY_TTL:
                    return {**cached[1], "cached": True}

        # Chọn tối đa 18 khách đang bị ghost/kẹt tại chặng mục tiêu, ưu tiên mới ghost nhất để hội thoại sát thực tế
        candidates = [
            r for r in records
            if r["stage_key"] == resolved_stage_key and r["days_since_last_contact"] >= req.ghost_days
        ]
        if len(candidates) < 5:
            candidates = [r for r in records if r["stage_key"] == resolved_stage_key]
        candidates.sort(key=lambda x: x["days_since_last_contact"])
        sample_recs = candidates[:18]
        act_ids = [r["act_id"] for r in sample_recs if r.get("act_id")]

        # Tra cứu conversation_id chỉ cho đúng <=18 mẫu, rồi CHỈ kéo payload["messages"]
        act_to_conv: Dict[int, str] = {}
        if act_ids:
            for a_id, c_id in (
                db.query(FactLeadActivity.id, FactLeadActivity.conversation_id)
                .filter(FactLeadActivity.id.in_(act_ids))
                .all()
            ):
                if c_id:
                    act_to_conv[int(a_id)] = c_id
        conv_ids = list(act_to_conv.values())

        raw_msgs_map: Dict[str, Any] = {}
        if conv_ids:
            q_rows = (
                db.query(
                    RawConversation.pancake_id,
                    RawConversation.payload["messages"].label("messages"),
                )
                .filter(RawConversation.pancake_id.in_(conv_ids))
                .all()
            )
            for cid, msgs_val in q_rows:
                raw_msgs_map[cid] = msgs_val

        cust_last = 0
        sale_last = 0
        unknown_last = 0
        transcript_blocks: List[str] = []

        for idx, rec in enumerate(sample_recs, start=1):
            conv_id = act_to_conv.get(rec["act_id"])
            msgs = raw_msgs_map.get(conv_id) if conv_id else None
            if isinstance(msgs, str):
                try:
                    msgs = json.loads(msgs)
                except Exception:
                    msgs = []
            if not isinstance(msgs, list) or not msgs:
                continue
            valid_msgs = sorted(
                [m for m in msgs if isinstance(m, dict)],
                key=lambda m: str(m.get("inserted_at") or m.get("created_at") or ""),
            )
            if not valid_msgs:
                continue

            is_cust = _is_customer_message(valid_msgs[-1])
            if is_cust is True:
                cust_last += 1
            elif is_cust is False:
                sale_last += 1
            else:
                unknown_last += 1

            tail = valid_msgs[-7:]
            lines: List[str] = []
            for m in tail:
                txt = _clean_msg_text(m.get("message") or m.get("original_message"))
                if not txt:
                    txt = "[Gửi ảnh/file]"
                txt = _mask_phone_numbers(txt)[:220]
                role_lbl = "Khách" if _is_customer_message(m) else "Sale"
                lines.append(f"  {role_lbl}: {txt}")

            transcript_blocks.append(
                f"Ca #{idx} ({rec['page_name']} | Im lặng {rec['days_since_last_contact']}d):\n" + "\n".join(lines)
            )

        analyzed_n = len(transcript_blocks)
        denom = max(1, cust_last + sale_last)
        last_sender_stats = {
            "customer_last_count": cust_last,
            "sale_last_count": sale_last,
            "unknown_count": unknown_last,
            "customer_last_pct": round(cust_last / denom * 100.0, 1) if (cust_last + sale_last) > 0 else 0.0,
            "sale_last_pct": round(sale_last / denom * 100.0, 1) if (cust_last + sale_last) > 0 else 0.0,
        }

        analyzed_at = datetime.now(VN_TZ).strftime("%Y-%m-%d %H:%M")
        if analyzed_n < 3:
            res_small = {
                "stage_key": resolved_stage_key,
                "stage_label": stage_label,
                "sample_size": analyzed_n,
                "analyzed_at": analyzed_at,
                "cached": False,
                "last_sender_stats": last_sender_stats,
                "summary": f"Hiện chỉ tìm thấy {analyzed_n} hội thoại có tin nhắn lưu ở chặng '{stage_label}' trong phạm vi lọc này — chưa đủ mẫu (tối thiểu 3) để AI kết luận nguyên nhân.",
                "root_causes": [],
                "quick_wins": [],
            }
            return res_small

        system_prompt = (
            "Bạn là Chuyên gia Chẩn đoán Chuyển đổi CRM cho EzTech Việt Nam (khóa học Data/Power BI/Excel cho Kế toán - Tài chính). "
            "Hãy đọc các đoạn chat mẫu bị chững lại/ghost và chỉ ra nguyên nhân gốc thực tế vì sao khách chưa đi tiếp. "
            "CHỈ trả về duy nhất 1 JSON hợp lệ (không markdown) theo schema:\n"
            "{\n"
            '  "summary": "1-2 câu súc tích chỉ rõ nút thắt lớn nhất tại chặng này",\n'
            '  "root_causes": [\n'
            '    {\n'
            '      "reason": "Tên rào cản ngắn gọn (VD: Chưa rõ giá trị / Ngại học phí / Sale gửi quá dài)",\n'
            '      "share_pct": 35,\n'
            '      "quote": "Trích dẫn ngắn nguyên văn từ khách hoặc Sale (không để SĐT)",\n'
            '      "action": "Hành động cụ thể đội Sale nên sửa ngay"\n'
            '    }\n'
            "  ],\n"
            '  "quick_wins": ["1 câu ngắn gọn nên làm ngay hôm nay", "1 câu ngắn gọn tiếp theo"]\n'
            "}\n"
            "Yêu cầu: trả tối đa 4 root_causes sắp theo share_pct giảm dần (tổng ~100%). Không bịa dữ kiện ngoài transcript."
        )

        user_prompt = (
            f"Chặng phân tích: {stage_label} (ngưỡng ghost >= {req.ghost_days} ngày, mẫu {analyzed_n} hội thoại).\n"
            f"Thống kê tin nhắn cuối: Khách nhắn cuối {cust_last} ca ({last_sender_stats['customer_last_pct']}%), "
            f"Sale nhắn cuối {sale_last} ca ({last_sender_stats['sale_last_pct']}%).\n\n"
            + "\n\n".join(transcript_blocks)[:15000]
        )

        api_key = get_gemini_api_key(db)
        raw_reply, _, _ = call_gemini_generate(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            history=[],
            api_key=api_key,
            temperature=0.25,
            json_mode=True,
            timeout_sec=35,
        )
        parsed = _parse_json_dict(raw_reply)
        raw_causes = parsed.get("root_causes") if isinstance(parsed.get("root_causes"), list) else []
        root_causes = [
            {
                "reason": str(c.get("reason") or "Chưa phân loại").strip(),
                "share_pct": int(max(0, min(100, float(c.get("share_pct") or 0)))) if str(c.get("share_pct") or "").replace(".", "", 1).isdigit() else 0,
                "quote": _mask_phone_numbers(str(c.get("quote") or "").strip())[:220],
                "action": str(c.get("action") or "").strip()[:260],
            }
            for c in raw_causes[:4]
            if isinstance(c, dict)
        ]
        quick_wins = [str(w).strip()[:200] for w in (parsed.get("quick_wins") or [])[:3] if str(w).strip()]

        result = {
            "stage_key": resolved_stage_key,
            "stage_label": stage_label,
            "sample_size": analyzed_n,
            "analyzed_at": analyzed_at,
            "cached": False,
            "filter_summary": {
                "start_date": start.strftime("%Y-%m-%d"),
                "end_date": end.strftime("%Y-%m-%d"),
                "channel_scope": norm_scope,
                "employee": emp_key or None,
                "ghost_days": req.ghost_days,
            },
            "last_sender_stats": last_sender_stats,
            "summary": str(parsed.get("summary") or "Đã phân tích xong các hội thoại mẫu.").strip(),
            "root_causes": root_causes,
            "quick_wins": quick_wins,
        }

        try:
            _save_ai_why(db, result)
        except Exception as save_exc:
            logger.warning(f"Failed to persist AI why insight to AppConfig: {save_exc}")
            db.rollback()

        with _AI_WHY_LOCK:
            if len(_AI_WHY_CACHE) >= _AI_WHY_MAX_KEYS:
                expired = [k for k, (t, _) in _AI_WHY_CACHE.items() if now_ts - t >= _AI_WHY_TTL]
                for k in expired:
                    _AI_WHY_CACHE.pop(k, None)
                if len(_AI_WHY_CACHE) >= _AI_WHY_MAX_KEYS:
                    _AI_WHY_CACHE.pop(next(iter(_AI_WHY_CACHE)), None)
            _AI_WHY_CACHE[cache_key] = (now_ts, result)

        return result
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception(f"conversion_funnel ai-why-insight failed: {exc}")
        raise HTTPException(status_code=500, detail=f"Lỗi phân tích nguyên nhân AI: {str(exc)[:180]}")
