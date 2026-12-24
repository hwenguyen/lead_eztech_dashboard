"""
Module Phân Tích Tỷ Lệ Chuyển Đổi & Hành Trình Khách Hàng (CRM Funnel + Ghosting).

5 chặng phễu chuẩn (đã chốt với user):
1. Có thông tin          (`co_thong_tin`)
2. Đã gửi TT             (`da_gui_tt`)
3. Remind / Quan tâm sâu (`remind_qts`)
4. Đồng ý học            (`dong_y_hoc`)
5. Đã là học viên        (`da_la_hoc_vien` — tag HOẶC DealWin.is_student == True)

Hai góc nhìn song song để tránh ảo số khi Sale gỡ tag cũ lúc chuyển chặng:
- Phễu tích lũy (`reached_count`): khách đạt chặng k (hoặc từng có tag chặng >= k) được tính đi qua mọi chặng 0..k.
- Điểm nghẽn / Ghosting (`stuck_current_count`, `ghosted_count`): khách đang dừng ở đúng chặng cao nhất (0..3) và im lặng >= ghost_days ngày.
"""

import logging
import re
import threading
import time
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import desc, or_
from sqlalchemy.orm import Session

from backend.lead_metrics import normalize_text, resolve_period
from backend.rbac_config import employee_matches_field
from database.db import get_db
from database.models import DealWin, DimLead, FactLeadActivity
from etl.utils import (
    KNOWN_PAGE_NAMES,
    VN_TZ,
    build_pancake_url,
    normalize_phone,
    resolve_canonical_page_name,
    zalo_page_keys,
)

logger = logging.getLogger("ConversionFunnel")

router = APIRouter(prefix="/api/conversion-funnel", tags=["Conversion Funnel"])

FUNNEL_STAGES: List[Tuple[str, str, Tuple[str, ...]]] = [
    ("co_thong_tin", "Có thông tin", ("co thong tin",)),
    ("da_gui_tt", "Đã gửi TT", ("da gui tt", "da gui thong tin")),
    ("remind_qts", "Remind / Quan tâm sâu", ("remind", "quan tam sau")),
    ("dong_y_hoc", "Đồng ý học", ("dong y hoc",)),
    ("da_la_hoc_vien", "Đã là học viên", ("da la hoc vien",)),
]

STAGE_KEY_TO_IDX: Dict[str, int] = {k: i for i, (k, _, _) in enumerate(FUNNEL_STAGES)}
STAGE_KEY_TO_LABEL: Dict[str, str] = {k: lbl for k, lbl, _ in FUNNEL_STAGES}

TRANSITIONS: List[Tuple[int, int, str, str]] = [
    (0, 1, "ctt_to_dgtt", "Có TT → Đã gửi TT"),
    (1, 2, "dgtt_to_rqts", "Đã gửi TT → Remind/QTS"),
    (2, 3, "rqts_to_dyh", "Remind/QTS → Đồng ý học"),
    (3, 4, "dyh_to_hv", "Đồng ý học → Học viên"),
]

_FUNNEL_LOCK = threading.Lock()
_FUNNEL_CACHE: Dict[Tuple[str, str, str, str, Optional[str]], Tuple[float, List[Dict[str, Any]]]] = {}
_FUNNEL_TTL = 1800.0  # 30 phút
_FUNNEL_MAX_KEYS = 40


def clear_conversion_funnel_cache() -> None:
    with _FUNNEL_LOCK:
        _FUNNEL_CACHE.clear()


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
        indices.add(4)
    return indices


def _resolve_channel_filter(channel_scope: str):
    clean = (channel_scope or "zalo_all").strip()
    if clean == "zalo_all":
        return DimLead.page_id.in_(sorted(zalo_page_keys()))
    if clean == "source_only":
        return DimLead.page_id.notin_(sorted(zalo_page_keys()))
    if clean in ("all_channels", "all", ""):
        return None
    canonical = resolve_canonical_page_name(clean, fallback=clean)
    possible_pids: Set[str] = {clean, canonical}
    for k, v in KNOWN_PAGE_NAMES.items():
        if v == canonical or k == clean:
            possible_pids.add(k)
            possible_pids.add(v)
    return DimLead.page_id.in_(list(possible_pids))


def _deduplicate_and_build_records(
    raw_rows: List[Any],
    deal_student_phones: Set[str],
    deal_student_lead_ids: Set[int],
    now_vn: datetime,
) -> List[Dict[str, Any]]:
    """Gộp các hội thoại trùng SĐT chuẩn hóa thành 1 hành trình khách hàng duy nhất."""
    grouped: Dict[str, List[Any]] = defaultdict(list)
    for r in raw_rows:
        norm_p = normalize_phone(r.phone_number) if r.phone_number else None
        key = f"ph:{norm_p}" if norm_p else f"cid:{r.conversation_id}"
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
        merged_tags: List[str] = []
        seen_tag_norm: Set[str] = set()
        merged_employees: List[str] = []
        seen_emp_norm: Set[str] = set()
        channels_seen: Set[str] = set()

        is_student_deal = False
        for r in rows_sorted:
            if r.lead_id in deal_student_lead_ids:
                is_student_deal = True
            rp = normalize_phone(r.phone_number) if r.phone_number else None
            if rp and rp in deal_student_phones:
                is_student_deal = True

            ever_indices.update(_extract_stage_indices(r.status_tag, r.tag_timeline, is_student_deal=False))

            if r.status_tag:
                for t in str(r.status_tag).split(","):
                    tc = t.strip()
                    tn = _strip_vi(tc)
                    if tc and tn not in seen_tag_norm:
                        seen_tag_norm.add(tn)
                        merged_tags.append(tc)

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

        if is_student_deal:
            ever_indices.add(4)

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
                "lead_id": primary.lead_id,
                "conversation_id": primary.conversation_id,
                "customer_id": primary.customer_id,
                "name": primary.name or "Khách hàng",
                "phone_number": norm_phone or (primary.phone_number or ""),
                "page_id": primary.page_id,
                "page_name": primary_page_name,
                "merged_channels_count": len(channels_seen),
                "assigned_users": assigned_primary,
                "employees": emp_list,
                "all_employees": merged_employees or ["Chưa phân công"],
                "status_tag": ", ".join(merged_tags),
                "highest_stage_idx": highest_idx,
                "stage_key": FUNNEL_STAGES[highest_idx][0] if highest_idx >= 0 else "untagged",
                "stage_label": FUNNEL_STAGES[highest_idx][1] if highest_idx >= 0 else "Chưa gắn tag CRM",
                "last_contact_at": last_dt,
                "days_since_last_contact": days_since,
                "pancake_url": build_pancake_url(
                    conversation_id=primary.conversation_id,
                    customer_id=primary.customer_id,
                    page_name_or_id=primary.page_id,
                ),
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
    norm_scope = (channel_scope or "zalo_all").strip()
    norm_cohort = "created" if (cohort_mode or "active").strip().lower() == "created" else "active"
    cache_key = (
        start.strftime("%Y-%m-%d"),
        end.strftime("%Y-%m-%d"),
        norm_scope,
        norm_cohort,
        None,
    )
    now_ts = time.time()
    records: Optional[List[Dict[str, Any]]] = None

    if not bypass_cache:
        with _FUNNEL_LOCK:
            cached = _FUNNEL_CACHE.get(cache_key)
            if cached and (now_ts - cached[0]) < _FUNNEL_TTL:
                records = cached[1]

    if records is None:
        now_vn = datetime.now(VN_TZ).replace(tzinfo=None)
        q = (
            db.query(
                FactLeadActivity.conversation_id,
                FactLeadActivity.status_tag,
                FactLeadActivity.assigned_users,
                FactLeadActivity.contacted_at,
                FactLeadActivity.tag_timeline,
                DimLead.id.label("lead_id"),
                DimLead.customer_id,
                DimLead.name,
                DimLead.phone_number,
                DimLead.page_id,
                DimLead.first_created_at,
            )
            .join(DimLead, FactLeadActivity.lead_id == DimLead.id)
            .filter(~FactLeadActivity.conversation_id.like("pzl_g_%"))
        )

        ch_filter = _resolve_channel_filter(norm_scope)
        if ch_filter is not None:
            q = q.filter(ch_filter)

        if norm_cohort == "created":
            q = q.filter(DimLead.first_created_at.between(start, end))
        else:
            q = q.filter(
                or_(
                    DimLead.first_created_at.between(start, end),
                    FactLeadActivity.contacted_at.between(start, end),
                )
            )

        raw_rows = q.all()

        # Chỉ tải 2 cột scalar từ DealWin (KHÔNG đọc raw_data) để chốt chính xác chặng 5
        dw_rows = (
            db.query(DealWin.phone_number, DealWin.dim_lead_id)
            .filter(DealWin.is_student == True)
            .all()
        )
        deal_student_phones: Set[str] = set()
        deal_student_lead_ids: Set[int] = set()
        for dw_phone, dw_lid in dw_rows:
            if dw_lid is not None:
                deal_student_lead_ids.add(int(dw_lid))
            np = normalize_phone(dw_phone) if dw_phone else None
            if np:
                deal_student_phones.add(np)

        records = _deduplicate_and_build_records(raw_rows, deal_student_phones, deal_student_lead_ids, now_vn)

        with _FUNNEL_LOCK:
            if len(_FUNNEL_CACHE) >= _FUNNEL_MAX_KEYS:
                expired = [k for k, (t, _) in _FUNNEL_CACHE.items() if now_ts - t >= _FUNNEL_TTL]
                for k in expired:
                    _FUNNEL_CACHE.pop(k, None)
                if len(_FUNNEL_CACHE) >= _FUNNEL_MAX_KEYS:
                    _FUNNEL_CACHE.pop(next(iter(_FUNNEL_CACHE)), None)
            _FUNNEL_CACHE[cache_key] = (now_ts, records)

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


def _compute_funnel_metrics(records: List[Dict[str, Any]], ghost_days: int) -> Dict[str, Any]:
    """Tính toàn bộ KPI phễu tích lũy, điểm rơi rụng lớn nhất, và thống kê ghosting."""
    reached = [0] * len(FUNNEL_STAGES)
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
        for i in range(hi + 1):
            reached[i] += 1
        stuck[hi] += 1
        stuck_days_sum[hi] += r["days_since_last_contact"]
        if 0 <= hi <= 3 and r["days_since_last_contact"] >= ghost_days:
            ghosted[hi] += 1

    top_count = reached[0]
    stages_out: List[Dict[str, Any]] = []
    biggest_dropoff: Optional[Dict[str, Any]] = None

    for idx, (s_key, s_label, _) in enumerate(FUNNEL_STAGES):
        r_cnt = reached[idx]
        pct_of_top = round((r_cnt / top_count * 100.0), 1) if top_count > 0 else 0.0
        if idx == 0:
            step_cr = 100.0 if top_count > 0 else 0.0
            drop_cnt = 0
            drop_pct = 0.0
        else:
            prev_cnt = reached[idx - 1]
            step_cr = round((r_cnt / prev_cnt * 100.0), 1) if prev_cnt > 0 else 0.0
            drop_cnt = max(0, prev_cnt - r_cnt)
            drop_pct = round((drop_cnt / prev_cnt * 100.0), 1) if prev_cnt > 0 else 0.0
            if prev_cnt >= 5:
                if biggest_dropoff is None or drop_pct > biggest_dropoff["drop_off_pct"] or (
                    drop_pct == biggest_dropoff["drop_off_pct"] and drop_cnt > biggest_dropoff["drop_off_count"]
                ):
                    biggest_dropoff = {
                        "from_key": FUNNEL_STAGES[idx - 1][0],
                        "from_label": FUNNEL_STAGES[idx - 1][1],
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
            }
        )

    won_count = reached[4]
    overall_cr = round((won_count / top_count * 100.0), 1) if top_count > 0 else 0.0
    total_ghosted = sum(ghosted[:4])

    top_ghost_stage: Optional[Dict[str, Any]] = None
    best_g_idx = max(range(4), key=lambda i: ghosted[i])
    if ghosted[best_g_idx] > 0:
        top_ghost_stage = {
            "key": FUNNEL_STAGES[best_g_idx][0],
            "label": FUNNEL_STAGES[best_g_idx][1],
            "ghosted_count": ghosted[best_g_idx],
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
        "stages": stages_out,
    }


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
        reached = [0] * len(FUNNEL_STAGES)
        ghosted_cnt = 0
        for r in group_recs:
            hi = r["highest_stage_idx"]
            for i in range(hi + 1):
                reached[i] += 1
            if 0 <= hi <= 3 and r["days_since_last_contact"] >= ghost_days:
                ghosted_cnt += 1

        step_rates: Dict[str, Optional[float]] = {}
        weakest: Optional[Dict[str, Any]] = None
        for from_i, to_i, t_key, t_label in TRANSITIONS:
            denom = reached[from_i]
            rate = round(reached[to_i] / denom * 100.0, 1) if denom > 0 else None
            step_rates[t_key] = rate
            if denom >= 3 and rate is not None:
                if weakest is None or rate < weakest["rate"]:
                    weakest = {"label": t_label, "rate": rate, "drop_count": denom - reached[to_i]}

        overall_cr = round(reached[4] / reached[0] * 100.0, 1) if reached[0] > 0 else 0.0
        rows_out.append(
            {
                "name": label,
                "in_funnel": reached[0],
                "stage_counts": {FUNNEL_STAGES[i][0]: reached[i] for i in range(len(FUNNEL_STAGES))},
                "step_rates": step_rates,
                "overall_cr_pct": overall_cr,
                "ghosted_count": ghosted_cnt,
                "weakest_transition": weakest,
            }
        )

    rows_out.sort(key=lambda x: (x["in_funnel"], x["ghosted_count"]), reverse=True)
    return rows_out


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
        by_employee = _build_breakdown_rows(all_records if not employee else filtered_records, ghost_days, "employee")
        by_channel = _build_breakdown_rows(filtered_records, ghost_days, "channel")

        return {
            "start_date": start.strftime("%Y-%m-%d"),
            "end_date": end.strftime("%Y-%m-%d"),
            "channel_scope": channel_scope,
            "cohort_mode": "created" if cohort_mode == "created" else "active",
            "ghost_days": ghost_days,
            "employees": employees,
            "untagged_count": metrics["kpis"]["total_untagged"],
            **metrics,
            "by_employee": by_employee,
            "by_channel": by_channel,
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception(f"conversion_funnel summary failed: {exc}")
        raise HTTPException(status_code=500, detail=f"Lỗi tải phễu chuyển đổi: {str(exc)[:180]}")


@router.get("/leads")
def get_conversion_funnel_leads(
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
    channel_scope: str = Query(default="zalo_all"),
    cohort_mode: str = Query(default="active"),
    employee: Optional[str] = None,
    ghost_days: int = Query(default=7, ge=1, le=90),
    stage_key: str = Query(default="all"),
    only_ghosted: bool = Query(default=True),
    search: Optional[str] = None,
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    try:
        start, end = resolve_period(start_date, end_date)
        records = _load_funnel_dataset(
            db, start, end, channel_scope, cohort_mode, employee=employee, bypass_cache=False
        )

        s_key = (stage_key or "all").strip()
        q_search = _strip_vi(search) if search and search.strip() else ""

        matched: List[Dict[str, Any]] = []
        for r in records:
            hi = r["highest_stage_idx"]
            is_ghosted = 0 <= hi <= 3 and r["days_since_last_contact"] >= ghost_days

            if s_key == "untagged":
                if hi >= 0:
                    continue
            elif s_key != "all":
                if r["stage_key"] != s_key:
                    continue
            else:
                if only_ghosted and hi < 0:
                    continue

            if only_ghosted and s_key not in ("da_la_hoc_vien", "untagged"):
                if not is_ghosted:
                    continue

            if q_search:
                name_n = _strip_vi(r["name"])
                phone_n = _strip_vi(r["phone_number"])
                if q_search not in name_n and q_search not in phone_n:
                    continue

            matched.append({**r, "is_ghosted": is_ghosted})

        # Ưu tiên khách im lặng lâu nhất lên đầu để Admin/Sale xử lý trước
        matched.sort(key=lambda x: x["days_since_last_contact"], reverse=True)

        total = len(matched)
        total_pages = max(1, (total + size - 1) // size)
        page_rows = matched[(page - 1) * size : page * size]

        items = [
            {
                "lead_id": r["lead_id"],
                "conversation_id": r["conversation_id"],
                "name": r["name"],
                "phone_number": r["phone_number"],
                "page_name": r["page_name"],
                "merged_channels_count": r["merged_channels_count"],
                "assigned_users": r["assigned_users"],
                "stage_key": r["stage_key"],
                "stage_label": r["stage_label"],
                "status_tag": r["status_tag"],
                "last_contact_at": r["last_contact_at"].strftime("%Y-%m-%d %H:%M:%S") if r["last_contact_at"] else None,
                "days_since_last_contact": r["days_since_last_contact"],
                "is_ghosted": r["is_ghosted"],
                "pancake_url": r["pancake_url"],
            }
            for r in page_rows
        ]

        return {
            "total": total,
            "page": page,
            "size": size,
            "total_pages": total_pages,
            "ghost_days": ghost_days,
            "items": items,
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception(f"conversion_funnel leads failed: {exc}")
        raise HTTPException(status_code=500, detail=f"Lỗi tải danh sách khách theo chặng: {str(exc)[:180]}")
