from fastapi import FastAPI, Depends, Query, Request, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from pydantic import BaseModel
from sqlalchemy.orm import Session, defer
from sqlalchemy import or_, desc, func
from collections import Counter
from datetime import datetime, timedelta
from typing import Optional, Dict, List, Tuple, Any, Union
import os
import time
import re
import html
import json
import threading
import logging
from database.db import get_db, SessionLocal
from database.models import DimLead, FactLeadActivity, RawConversation, DealWin, SalesDeal
from database.deal_sync import find_lead_info_by_phone, sync_all_deals_with_dim_leads, DEFAULT_SOURCE_PAGE
from database.schema import ensure_schema
from backend.schemas import (
    LeadMetricsPrevious,
    LeadMetricsSummary,
    PageMetricItem,
    TrendResponse,
    TrendDataPoint,
    LeadListResponse,
    LeadResponse,
    RemindLeadResponse,
    RemindLeadItem,
    RemindSummary,
    DealWinItem,
    DealWinUpdateRequest,
    DealWinListResponse,
    DealWinSummary,
    DealWinOptions,
)
from backend.lead_metrics import (
    classify_leads,
    resolve_period,
    normalize_text,
    clear_metrics_cache,
    TAG_CATEGORIES,
    TAG_TO_CATEGORY,
    LEAD_TAG_BUCKETS,
    _tag_key,
    _categorize_tag,
    resolve_lead_tag_category,
    resolve_lead_representative_tag,
)
from etl.utils import (
    parse_pancake_date,
    parse_deal_date,
    resolve_phone,
    normalize_phone,
    is_page_id,
    resolve_canonical_page_name,
    is_zalo_channel,
    KNOWN_PAGE_NAMES,
    ZALO_PAGE_NAMES,
    VN_TZ,
    build_pancake_url,
    build_post_url,
    resolve_api_page_id,
)
from etl.pancake_client import PancakeClient
from etl.pipeline import get_token_for_page

logger = logging.getLogger(__name__)

from backend.broadcast import router as broadcast_router, clear_broadcast_cache
from backend.auth import (
    router as auth_router,
    get_current_user,
    require_admin,
    require_tab_access,
    invalidate_employees_auth_cache,
)
from backend.rbac_config import (
    get_module_scope,
    get_user_permissions,
    resolve_scoped_employee,
    employee_matches_field,
)
from database.models import AppUser
from backend.deal_entry import router as deal_entry_router, invalidate_deal_entry_cache
from backend.facebook_metrics import router as facebook_router, clear_facebook_cache
from backend.tiktok_metrics import router as tiktok_router, clear_tiktok_cache
from backend.work_report import router as work_report_router, clear_work_report_cache
from backend.add_friend import router as add_friend_router, clear_add_friend_cache
from backend.ai_rag import router as ai_rag_router, clear_ai_knowledge_cache
from backend.ai_copilot import router as ai_copilot_router, register_post_message_hook
from backend.message_templates import router as message_templates_router
from backend.data_export import router as data_export_router, clear_data_export_cache
from backend.btvn_router import router as btvn_router
from backend.bulletin import router as bulletin_router
from backend.class_list import router as class_list_router
from backend.scheduled_messages import router as scheduled_messages_router
from backend.conversion_funnel import router as conversion_funnel_router, clear_conversion_funnel_cache

app = FastAPI(title="Pancake Lead Reporting API")
app.include_router(auth_router)
app.include_router(broadcast_router, prefix="/api/broadcast", tags=["Broadcast"], dependencies=[Depends(require_tab_access("bot"))])
app.include_router(add_friend_router, prefix="/api/add-friend", tags=["AutoAddFriend"], dependencies=[Depends(require_tab_access("add_friend"))])
app.include_router(deal_entry_router, dependencies=[Depends(require_tab_access("gas_tool"))])
app.include_router(class_list_router, dependencies=[Depends(require_tab_access("class_list"))])
app.include_router(facebook_router, dependencies=[Depends(require_tab_access("facebook"))])
app.include_router(tiktok_router, dependencies=[Depends(require_tab_access("tiktok"))])
app.include_router(work_report_router, dependencies=[Depends(require_tab_access("work_report"))])
app.include_router(ai_rag_router)
app.include_router(ai_copilot_router)
app.include_router(message_templates_router)
app.include_router(data_export_router, dependencies=[Depends(require_tab_access("data_export"))])
app.include_router(btvn_router, dependencies=[Depends(require_tab_access("btvn_grader"))])
app.include_router(bulletin_router)
app.include_router(scheduled_messages_router)
app.include_router(conversion_funnel_router, dependencies=[Depends(require_tab_access("conversion_funnel"))])

# Cấu hình CORS: Bắt buộc dùng danh sách ALLOWED_ORIGINS cụ thể (không bao giờ mở wildcard '*')
allowed_origins_env = os.getenv("ALLOWED_ORIGINS", "").strip()
if allowed_origins_env:
    allowed_origins = [orig.strip() for orig in allowed_origins_env.split(",") if orig.strip() and orig.strip() != "*"]
else:
    allowed_origins = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]
    render_url = os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
    if render_url:
        allowed_origins.append(render_url)
    logger.warning("ALLOWED_ORIGINS chưa được cấu hình — chỉ cho phép origin local dev (không mở '*').")

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Bật nén GZip cho mọi phản hồi API >= 1KB (giảm 70-85% băng thông mạng truyền tải về client)
app.add_middleware(GZipMiddleware, minimum_size=1000)
@app.middleware("http")
async def add_cache_headers(request: Request, call_next):
    response = await call_next(request)
    # Bổ sung Cache-Control chuẩn cho các API đọc dữ liệu để trình duyệt tận dụng HTTP Cache (0 Network RTT)
    if request.method == "GET" and request.url.path.startswith("/api/"):
        path = request.url.path
        if not any(
            skip in path
            for skip in (
                "/auth/",
                "/broadcast/status",
                "/broadcast/active",
                "/admin/backfill/status",
                "/add-friend/status",
                "/add-friend/active",
                "/add-friend/state",
                "/add-friend/leads-phones",
                "/add-friend/history",
                "/ai/",
                "/bulletin/",
                "/scheduled-messages",
                "/templates/roadmaps",
                "/health",
            )
        ):
            if response.status_code == 200:
                response.headers["Cache-Control"] = "private, max-age=180, stale-while-revalidate=300"
                response.headers["Vary"] = "Authorization"
        elif "/scheduled-messages" in path or "/templates/roadmaps" in path:
            response.headers["Cache-Control"] = "no-store"
    return response


def verify_webhook_secret(request: Request):
    """Xác thực Webhook Secret từ Header X-Webhook-Secret hoặc query param ?secret=."""
    webhook_secret = os.getenv("WEBHOOK_SECRET", "").strip()
    if not webhook_secret:
        return
    token = request.headers.get("X-Webhook-Secret") or request.query_params.get("secret")
    if not token or token.strip() != webhook_secret:
        raise HTTPException(
            status_code=401,
            detail="Unauthorized: Sai hoặc thiếu mã bí mật Webhook (Header X-Webhook-Secret hoặc ?secret=)"
        )

def verify_admin_secret(request: Request):
    """Xác thực Admin Secret cho các tác vụ quản trị (clear cache, repair)."""
    admin_secret = os.getenv("ADMIN_SECRET_KEY", "").strip() or os.getenv("WEBHOOK_SECRET", "").strip()
    if not admin_secret:
        return
    token = (
        request.headers.get("X-Admin-Secret")
        or request.headers.get("X-Webhook-Secret")
        or request.query_params.get("secret")
    )
    if not token or token.strip() != admin_secret:
        raise HTTPException(
            status_code=401,
            detail="Unauthorized: Cần cung cấp mã Admin Secret (Header X-Admin-Secret hoặc ?secret=)"
        )

@app.get("/")
def root():
    return {"status": "ok", "service": "Pancake Lead API"}

@app.get("/health")
def health():
    return {"status": "healthy"}

def auto_repair_contacted_dates():
    """Đồng bộ lại contacted_dates, contacted_at, first_created_at, SĐT (phone_number, phone_at) và chuẩn hoá page_id cho từng Fanpage riêng biệt."""
    db = SessionLocal()
    try:
        raws = db.query(RawConversation).order_by(RawConversation.id).all()
        all_leads = db.query(DimLead).all()
        if not all_leads and not raws:
            return

        all_acts = {act.conversation_id: act for act in db.query(FactLeadActivity).all()}
        lead_dict = {l.id: l for l in all_leads}
        # lead id -> [(SĐT, thời điểm khách gửi số)] tìm thấy trong payload các hội thoại của lead
        lead_phones: Dict[int, List[Tuple[str, Optional[datetime]]]] = {}

        # 1. Khởi tạo và xây dựng bản đồ ánh xạ (Mapping) từ Page ID (số / pzl_) sang Page Name (chữ) cho TỪNG PAGE
        id_to_name_map: Dict[str, str] = KNOWN_PAGE_NAMES.copy()
        for r in raws:
            if r.pancake_id and r.pancake_id.startswith("pzl_g_"):
                continue
            payload = r.payload if isinstance(r.payload, dict) else {}
            pid = str(payload.get('page_id') or (r.page_id if r.page_id and is_page_id(r.page_id) else '') or '')

            # Nếu r.page_id là tên chữ và pid là ID -> map pid -> tên chữ đó
            if r.page_id and not is_page_id(r.page_id) and pid:
                id_to_name_map[pid] = r.page_id.strip()

            # Tìm tên Fanpage từ tin nhắn do Page gửi đi (m_from.id == pid)
            if pid and pid not in id_to_name_map:
                for m in payload.get('messages', []):
                    if isinstance(m, dict):
                        m_from = m.get('from') or {}
                        sender_id = str(m_from.get('id') or '')
                        sender_name = str(m_from.get('name') or '').strip()
                        if sender_id and sender_id in (pid, pid.replace("pzl_", "")) and sender_name and not is_page_id(sender_name):
                            id_to_name_map[pid] = sender_name
                            break

        has_changes = False

        # 2. Cập nhật RawConversation.page_id nếu đang là ID số sang tên chữ tương ứng của page đó
        conv_to_page: Dict[str, str] = {}
        for r in raws:
            if r.pancake_id and r.pancake_id.startswith("pzl_g_"):
                continue
            payload = r.payload if isinstance(r.payload, dict) else {}
            pid = str(payload.get('page_id') or (r.page_id if r.page_id and is_page_id(r.page_id) else '') or '')

            target_name = (
                id_to_name_map.get(pid)
                or resolve_canonical_page_name(pid, fallback=None)
                or (r.page_id if r.page_id and not is_page_id(r.page_id) else None)
                or resolve_canonical_page_name(r.page_id, fallback=None)
            )

            if target_name:
                conv_to_page[r.pancake_id] = target_name
                if r.page_id != target_name:
                    r.page_id = target_name
                    has_changes = True

            act = all_acts.get(r.pancake_id)
            if not act:
                continue

            msgs = payload.get('messages') or []
            msg_times = [dt for dt in (parse_pancake_date(m.get('inserted_at')) for m in msgs if isinstance(m, dict)) if dt]
            conv_updated = parse_pancake_date(payload.get('updated_at'))
            if conv_updated:
                msg_times.append(conv_updated)
            contacted_dates_str = ",".join(sorted({dt.strftime("%Y-%m-%d") for dt in msg_times})) or None
            if act.contacted_dates != contacted_dates_str:
                act.contacted_dates = contacted_dates_str
                has_changes = True
            contacted_at = max(msg_times) if msg_times else None
            if contacted_at and act.contacted_at != contacted_at:
                act.contacted_at = contacted_at
                has_changes = True

            # Chuẩn hoá thời gian gắn tag (tag_timeline) sang giờ Việt Nam
            tl = act.tag_timeline or payload.get('tag_timeline')
            if tl and isinstance(tl, list):
                tl_updated = False
                new_tl = []
                for item in tl:
                    if isinstance(item, dict):
                        tagged_at = item.get('tagged_at')
                        if tagged_at and isinstance(tagged_at, str) and 'T' in tagged_at:
                            dt = parse_pancake_date(tagged_at)
                            if dt:
                                item = dict(item)
                                item['tagged_at'] = dt.strftime("%Y-%m-%d %H:%M:%S")
                                tl_updated = True
                        new_tl.append(item)
                if tl_updated or (not act.tag_timeline and new_tl):
                    act.tag_timeline = new_tl
                    has_changes = True

            lead = lead_dict.get(act.lead_id)
            if not lead:
                continue

            conv_inserted = parse_pancake_date(payload.get('inserted_at'))
            if conv_inserted and (not lead.first_created_at or lead.first_created_at > conv_inserted):
                lead.first_created_at = conv_inserted
                has_changes = True

            phone, phone_at = resolve_phone(payload)
            if phone:
                lead_phones.setdefault(lead.id, []).append((phone, phone_at))

        # 3. Chuẩn hoá DimLead.page_id theo đúng page của hội thoại của lead đó
        for act in all_acts.values():
            lead = lead_dict.get(act.lead_id)
            if not lead:
                continue
            # Nếu lead.page_id là ID số / pzl_ hoặc rỗng, gán theo tên page của hội thoại thuộc lead đó
            if not lead.page_id or is_page_id(lead.page_id):
                page_for_lead = (
                    conv_to_page.get(act.conversation_id)
                    or resolve_canonical_page_name(lead.page_id, fallback=None)
                    or id_to_name_map.get(str(lead.page_id or ''))
                )
                if page_for_lead:
                    lead.page_id = page_for_lead
                    has_changes = True

        # 4. SĐT: chỉ chuẩn hoá, điền số còn thiếu và lùi phone_at về thời điểm sớm nhất tìm thấy.
        # Không xoá / ghi đè số đã lưu vì payload chỉ còn 30 tin gần nhất của mỗi hội thoại.
        for lead in all_leads:
            found = lead_phones.get(lead.id, [])
            phone = normalize_phone(lead.phone_number) or lead.phone_number
            if not phone and found:
                phone = min(found, key=lambda item: item[1] or datetime.max)[0]
            if phone != lead.phone_number:
                lead.phone_number = phone
                has_changes = True
            dates = [at for found_phone, at in found if found_phone == phone and at]
            if dates and (not lead.phone_at or min(dates) < lead.phone_at):
                lead.phone_at = min(dates)
                has_changes = True

        if has_changes:
            db.commit()
        logger.info(f"Auto repair completed successfully. Page mappings: {id_to_name_map}")
    except Exception as e:
        db.rollback()
        logger.error(f"Auto repair error: {e}")
    finally:
        db.close()

@app.on_event("startup")
def startup_event():
    # Khởi tạo DB Schema khi server khởi động (không chặn module import)
    try:
        ensure_schema()
        logger.info("Database schema verified on startup.")
        from backend.auth import init_default_admin
        with SessionLocal() as db_session:
            init_default_admin(db_session)

        # Tự động đồng bộ và tái tạo pancake_state.json từ bảng app_configs cho Playwright Bot
        try:
            from backend.add_friend import ensure_pancake_state_file
            st_path = ensure_pancake_state_file()
            if st_path:
                logger.info(f"Pancake storage state synced from app_configs to {st_path}")
        except Exception as st_err:
            logger.warning(f"Could not sync pancake storage state on startup: {st_err}")
    except Exception as e:
        logger.error(f"Error ensuring database schema on startup: {e}")

    # Nạp sẵn _DEALS_CACHE ở luồng nền lúc server vừa khởi động để mở trang Nhập Deal không bị khựng 5-7s
    def _warmup_deals_cache_bg():
        try:
            from backend.deal_entry import get_cached_deals
            with SessionLocal() as warm_db:
                get_cached_deals(warm_db)
        except Exception as w_err:
            logger.warning(f"Background warmup deals cache skipped: {w_err}")

    if os.getenv("ENABLE_WARMUP_CACHE", "").strip().lower() in ("true", "1", "yes"):
        threading.Thread(target=_warmup_deals_cache_bg, daemon=True).start()

    # Ngăn chặn tự động tải toàn bộ bảng raw_conversations khi Render khởi động lại (bảo vệ băng thông Neon).
    # Chỉ chạy khi đặt RUN_AUTO_REPAIR="force" hoặc gọi trực tiếp qua API /api/admin/repair
    if os.getenv("RUN_AUTO_REPAIR", "false").lower() == "force":
        logger.info("RUN_AUTO_REPAIR is force, starting auto_repair_contacted_dates thread...")
        threading.Thread(target=auto_repair_contacted_dates, daemon=True).start()

    try:
        from backend.bulletin_notifier import start_exact_reminder_worker_if_enabled
        start_exact_reminder_worker_if_enabled()
    except Exception as rem_err:
        logger.warning(f"Could not start exact reminder worker: {rem_err}")

    try:
        from backend.ai_rag import start_daily_review_worker_if_enabled
        start_daily_review_worker_if_enabled()
    except Exception as dr_err:
        logger.warning(f"Could not start daily review worker: {dr_err}")

# Logic phân loại tag dùng chung từ backend.lead_metrics (alias giữ tương thích nội bộ)
_resolve_lead_tag_category = resolve_lead_tag_category


def _lead_matches_date(lead, day_str: str) -> bool:
    if lead.is_new:
        return bool(lead.first_created_at and lead.first_created_at.strftime("%Y-%m-%d") == day_str)
    days = set(lead.contact_days)
    if not days and lead.phone_event_at:
        days.add(lead.phone_event_at.strftime("%Y-%m-%d"))
    return day_str in days


def _normalize_cross_filters(
    selected_date: Optional[str] = None,
    lead_type: Optional[str] = None,
    tag_category: Optional[str] = None,
    has_phone: Optional[bool] = None,
    primary_employee: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str], Optional[str], Optional[bool], Optional[str]]:
    clean_date = selected_date.strip() if selected_date and selected_date.strip() else None
    clean_type = lead_type.strip().lower() if lead_type and lead_type.strip() else None
    if clean_type not in ("new", "recontact"):
        clean_type = None
    clean_tag = _tag_key(tag_category) if tag_category and tag_category.strip() else None
    clean_emp = normalize_text(primary_employee) if primary_employee and primary_employee.strip() else None
    return clean_date, clean_type, clean_tag, has_phone, clean_emp


def _matches_cross_filters(
    lead,
    selected_date: Optional[str] = None,
    lead_type: Optional[str] = None,
    tag_category: Optional[str] = None,
    has_phone: Optional[bool] = None,
    primary_employee: Optional[str] = None,
) -> bool:
    if selected_date and not _lead_matches_date(lead, selected_date):
        return False
    if lead_type == "new" and not lead.is_new:
        return False
    if lead_type == "recontact" and lead.is_new:
        return False
    if has_phone is not None and bool(lead.has_phone) is not bool(has_phone):
        return False
    if primary_employee and normalize_text(lead.primary_employee or "") != primary_employee:
        return False
    if tag_category and _tag_key(_resolve_lead_tag_category(lead)) != tag_category:
        return False
    return True


def _resolve_prev_period_window(
    start: datetime,
    end: datetime,
    clean_date: Optional[str],
) -> Tuple[datetime, datetime]:
    """Xác định khung thời gian kỳ trước liền kề (cùng số ngày, hoặc ngày liền trước nếu đang lọc 1 ngày)."""
    if clean_date:
        try:
            sel_day = datetime.strptime(clean_date, "%Y-%m-%d")
            prev_day = sel_day - timedelta(days=1)
            return (
                prev_day.replace(hour=0, minute=0, second=0, microsecond=0),
                prev_day.replace(hour=23, minute=59, second=59, microsecond=999999),
            )
        except ValueError:
            pass
    span_days = max(1, (end.date() - start.date()).days + 1)
    prev_end = (start - timedelta(days=1)).replace(hour=23, minute=59, second=59, microsecond=999999)
    prev_start = (start - timedelta(days=span_days)).replace(hour=0, minute=0, second=0, microsecond=0)
    return prev_start, prev_end


def _tally_previous_period(
    leads: Dict[int, Any],
    prev_start: datetime,
    prev_end: datetime,
    clean_type: Optional[str],
    clean_has_phone: Optional[bool],
    clean_emp: Optional[str],
    clean_tag: Optional[str],
) -> LeadMetricsPrevious:
    """Đếm tổng hợp Lead & SĐT kỳ trước theo cùng bộ lọc chéo đang chọn."""
    prev_new = prev_recontact = prev_new_phone = prev_recontact_phone = 0
    for lead in leads.values():
        emp = lead.primary_employee
        chosen_cat = _resolve_lead_tag_category(lead)
        if not (
            (clean_type is None or (clean_type == "new" and lead.is_new) or (clean_type == "recontact" and not lead.is_new))
            and (clean_has_phone is None or (bool(lead.has_phone) is bool(clean_has_phone)))
            and (not clean_emp or normalize_text(emp or "") == clean_emp)
            and (not clean_tag or _tag_key(chosen_cat) == clean_tag)
        ):
            continue
        if lead.is_new:
            prev_new += 1
            if lead.has_phone:
                prev_new_phone += 1
        else:
            prev_recontact += 1
            if lead.has_phone:
                prev_recontact_phone += 1

    return LeadMetricsPrevious(
        start_date=prev_start.strftime("%Y-%m-%d"),
        end_date=prev_end.strftime("%Y-%m-%d"),
        total_leads=prev_new + prev_recontact,
        new_leads=prev_new,
        recontact_leads=prev_recontact,
        phone_leads=prev_new_phone + prev_recontact_phone,
        new_phone_leads=prev_new_phone,
        recontact_phone_leads=prev_recontact_phone,
    )


@app.get("/api/metrics/summary", response_model=LeadMetricsSummary)
def get_summary(
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
    page_id: Optional[str] = None,
    employee: Optional[str] = None,
    selected_date: Optional[str] = None,
    lead_type: Optional[str] = None,
    tag_category: Optional[str] = None,
    has_phone: Optional[bool] = None,
    primary_employee: Optional[str] = None,
    current_user: AppUser = Depends(require_tab_access("overview")),
    db: Session = Depends(get_db)
):
    employee = resolve_scoped_employee(current_user, "overview", employee)
    start, end = resolve_period(start_date, end_date)
    leads = classify_leads(db, start, end, page_id, employee)
    clean_date, clean_type, clean_tag, clean_has_phone, clean_emp = _normalize_cross_filters(
        selected_date, lead_type, tag_category, has_phone, primary_employee
    )

    new_leads = recontact_leads = new_phone_leads = recontact_phone_leads = 0
    ratio_new_leads = ratio_recontact_leads = 0
    new_leads_employee_stats: Counter = Counter()
    phone_leads_employee_stats: Counter = Counter()
    tag_seed = {k: 0 for k in LEAD_TAG_BUCKETS}
    tag_stats: Counter = Counter(tag_seed)
    phone_tag_stats: Counter = Counter(tag_seed)
    new_phone_tag_stats: Counter = Counter(tag_seed)
    recontact_phone_tag_stats: Counter = Counter(tag_seed)
    tag_breakdown: Dict[str, Counter] = {k: Counter() for k in LEAD_TAG_BUCKETS}
    phone_tag_breakdown: Dict[str, Counter] = {k: Counter() for k in LEAD_TAG_BUCKETS}
    new_phone_tag_breakdown: Dict[str, Counter] = {k: Counter() for k in LEAD_TAG_BUCKETS}
    recontact_tag_breakdown: Dict[str, Counter] = {k: Counter() for k in LEAD_TAG_BUCKETS}
    page_buckets: Dict[str, Dict[str, Any]] = {}

    # Tập tên nhân viên (cả tên đầy đủ và tên gọi cuối) để ưu tiên tag chủ đề trong nhóm Other
    staff_name_keys: set = set()
    for ld in leads.values():
        for emp_name in (ld.employees or []):
            ek = _tag_key(str(emp_name))
            if ek and ek not in ("chưa phân công", "chua phan cong"):
                staff_name_keys.add(ek)
                parts = ek.split()
                if parts:
                    staff_name_keys.add(parts[-1])

    def _tally_bucket_tags(bucket_map: Dict[str, Counter], cat: str, rep_tag: str) -> None:
        bucket_map.setdefault(cat, Counter())[rep_tag] += 1

    def _serialize_breakdown(bucket_map: Dict[str, Counter]) -> Dict[str, Dict[str, int]]:
        return {k: dict(c.most_common(25)) for k, c in bucket_map.items() if c}

    for lead in leads.values():
        # Pie Chart: mỗi lead chỉ gán cho 1 nhân viên chính để tổng không bị lặp
        emp = lead.primary_employee
        chosen_cat = _resolve_lead_tag_category(lead)
        rep_tag = resolve_lead_representative_tag(lead, chosen_cat, staff_name_keys)

        match_date = (not clean_date) or _lead_matches_date(lead, clean_date)
        match_type = (
            clean_type is None
            or (clean_type == "new" and lead.is_new)
            or (clean_type == "recontact" and not lead.is_new)
        )
        match_phone = (clean_has_phone is None) or (bool(lead.has_phone) is bool(clean_has_phone))
        match_emp = (not clean_emp) or (normalize_text(emp or "") == clean_emp)
        match_tag = (not clean_tag) or (_tag_key(chosen_cat) == clean_tag)

        if match_date and match_type and match_phone and match_emp and match_tag:
            pg = lead.page_id or "Không rõ"
            bucket = page_buckets.get(pg)
            if bucket is None:
                bucket = page_buckets[pg] = {
                    "new_leads": 0,
                    "recontact_leads": 0,
                    "new_phone_leads": 0,
                    "recontact_phone_leads": 0,
                    "tag_stats": Counter(tag_seed),
                    "tag_breakdown": {k: Counter() for k in LEAD_TAG_BUCKETS},
                    "new_tag_stats": Counter(tag_seed),
                    "recontact_tag_stats": Counter(tag_seed),
                    "phone_tag_stats": Counter(tag_seed),
                    "new_phone_tag_stats": Counter(tag_seed),
                    "recontact_phone_tag_stats": Counter(tag_seed),
                    "new_tag_breakdown": {k: Counter() for k in LEAD_TAG_BUCKETS},
                    "recontact_tag_breakdown": {k: Counter() for k in LEAD_TAG_BUCKETS},
                    "phone_tag_breakdown": {k: Counter() for k in LEAD_TAG_BUCKETS},
                }
            if lead.is_new:
                new_leads += 1
                bucket["new_leads"] += 1
                bucket["new_tag_stats"][chosen_cat] += 1
                bucket["new_tag_breakdown"].setdefault(chosen_cat, Counter())[rep_tag] += 1
                if lead.has_phone:
                    new_phone_leads += 1
                    bucket["new_phone_leads"] += 1
                    bucket["phone_tag_stats"][chosen_cat] += 1
                    bucket["new_phone_tag_stats"][chosen_cat] += 1
                    bucket["phone_tag_breakdown"].setdefault(chosen_cat, Counter())[rep_tag] += 1
            else:
                recontact_leads += 1
                bucket["recontact_leads"] += 1
                bucket["recontact_tag_stats"][chosen_cat] += 1
                bucket["recontact_tag_breakdown"].setdefault(chosen_cat, Counter())[rep_tag] += 1
                if lead.has_phone:
                    recontact_phone_leads += 1
                    bucket["recontact_phone_leads"] += 1
                    bucket["phone_tag_stats"][chosen_cat] += 1
                    bucket["recontact_phone_tag_stats"][chosen_cat] += 1
                    bucket["phone_tag_breakdown"].setdefault(chosen_cat, Counter())[rep_tag] += 1
            bucket["tag_stats"][chosen_cat] += 1
            bucket["tag_breakdown"].setdefault(chosen_cat, Counter())[rep_tag] += 1

        if match_date and match_phone and match_emp and match_tag:
            if lead.is_new:
                ratio_new_leads += 1
            else:
                ratio_recontact_leads += 1

        if match_date and match_type and match_phone and match_tag:
            if lead.is_new and emp and normalize_text(emp) != "chưa phân công":
                new_leads_employee_stats[emp] += 1
            if lead.has_phone:
                phone_leads_employee_stats[emp] += 1

        if match_date and match_type and match_phone and match_emp:
            tag_stats[chosen_cat] += 1
            _tally_bucket_tags(tag_breakdown, chosen_cat, rep_tag)

        if match_date and match_type and match_emp and lead.has_phone:
            phone_tag_stats[chosen_cat] += 1
            _tally_bucket_tags(phone_tag_breakdown, chosen_cat, rep_tag)
            if lead.is_new:
                new_phone_tag_stats[chosen_cat] += 1
                _tally_bucket_tags(new_phone_tag_breakdown, chosen_cat, rep_tag)
            else:
                recontact_phone_tag_stats[chosen_cat] += 1
                _tally_bucket_tags(recontact_tag_breakdown, chosen_cat, rep_tag)

    prev_start, prev_end = _resolve_prev_period_window(start, end, clean_date)
    prev_leads = classify_leads(db, prev_start, prev_end, page_id, employee)
    previous_period = _tally_previous_period(
        prev_leads,
        prev_start,
        prev_end,
        clean_type,
        clean_has_phone,
        clean_emp,
        clean_tag,
    )

    page_stats = sorted(
        [
            PageMetricItem(
                page_id=pg,
                total_leads=b["new_leads"] + b["recontact_leads"],
                new_leads=b["new_leads"],
                recontact_leads=b["recontact_leads"],
                phone_leads=b["new_phone_leads"] + b["recontact_phone_leads"],
                new_phone_leads=b["new_phone_leads"],
                recontact_phone_leads=b["recontact_phone_leads"],
                phone_rate=round((b["new_phone_leads"] / b["new_leads"] * 100.0), 1) if b["new_leads"] > 0 else 0.0,
                tag_stats=dict(b["tag_stats"]),
                tag_breakdown={k: dict(c.most_common(15)) for k, c in b["tag_breakdown"].items() if c},
                new_tag_stats=dict(b["new_tag_stats"]),
                recontact_tag_stats=dict(b["recontact_tag_stats"]),
                phone_tag_stats=dict(b["phone_tag_stats"]),
                new_phone_tag_stats=dict(b["new_phone_tag_stats"]),
                recontact_phone_tag_stats=dict(b["recontact_phone_tag_stats"]),
                new_tag_breakdown={k: dict(c.most_common(15)) for k, c in b["new_tag_breakdown"].items() if c},
                recontact_tag_breakdown={k: dict(c.most_common(15)) for k, c in b["recontact_tag_breakdown"].items() if c},
                phone_tag_breakdown={k: dict(c.most_common(15)) for k, c in b["phone_tag_breakdown"].items() if c},
            )
            for pg, b in page_buckets.items()
        ],
        key=lambda item: (-item.total_leads, -item.phone_leads, item.page_id),
    )

    return LeadMetricsSummary(
        new_leads=new_leads,
        recontact_leads=recontact_leads,
        ratio_new_leads=ratio_new_leads,
        ratio_recontact_leads=ratio_recontact_leads,
        total_leads=new_leads + recontact_leads,
        phone_leads=new_phone_leads + recontact_phone_leads,
        new_phone_leads=new_phone_leads,
        recontact_phone_leads=recontact_phone_leads,
        new_leads_employee_stats=dict(new_leads_employee_stats),
        phone_leads_employee_stats=dict(phone_leads_employee_stats),
        tag_stats=dict(tag_stats),
        phone_tag_stats=dict(phone_tag_stats),
        new_phone_tag_stats=dict(new_phone_tag_stats),
        recontact_phone_tag_stats=dict(recontact_phone_tag_stats),
        other_tag_breakdown=dict(tag_breakdown["Other"].most_common(20)),
        phone_other_tag_breakdown=dict(phone_tag_breakdown["Other"].most_common(20)),
        new_phone_other_tag_breakdown=dict(new_phone_tag_breakdown["Other"].most_common(20)),
        recontact_other_tag_breakdown=dict(recontact_tag_breakdown["Other"].most_common(20)),
        tag_breakdown=_serialize_breakdown(tag_breakdown),
        phone_tag_breakdown=_serialize_breakdown(phone_tag_breakdown),
        new_phone_tag_breakdown=_serialize_breakdown(new_phone_tag_breakdown),
        recontact_tag_breakdown=_serialize_breakdown(recontact_tag_breakdown),
        page_stats=page_stats,
        previous_period=previous_period,
    )

@app.get("/api/metrics/trend", response_model=TrendResponse)
def get_trend(
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
    page_id: Optional[str] = None,
    employee: Optional[str] = None,
    lead_type: Optional[str] = None,
    tag_category: Optional[str] = None,
    has_phone: Optional[bool] = None,
    primary_employee: Optional[str] = None,
    current_user: AppUser = Depends(require_tab_access("overview")),
    db: Session = Depends(get_db)
):
    """Theo ngày. Mới/Contact Lại được phân loại theo CẢ KỲ để cộng dồn khớp KPI:
    lead tạo trong kỳ chỉ được tính ở ngày tạo, kể cả khi nhắn lại vào ngày sau.
    phone_leads = số Lead có SĐT thu được/tương tác trong ngày."""
    employee = resolve_scoped_employee(current_user, "overview", employee)
    start, end = resolve_period(start_date, end_date)
    leads = classify_leads(db, start, end, page_id, employee)
    _, clean_type, clean_tag, clean_has_phone, clean_emp = _normalize_cross_filters(
        None, lead_type, tag_category, has_phone, primary_employee
    )

    trend: Dict[str, Dict[str, int]] = {}
    day = start
    while day <= end:
        trend[day.strftime("%Y-%m-%d")] = {"new_leads": 0, "recontact_leads": 0, "phone_leads": 0}
        day += timedelta(days=1)

    for lead in leads.values():
        if not _matches_cross_filters(lead, None, clean_type, clean_tag, clean_has_phone, clean_emp):
            continue
        if lead.is_new:
            day_str = lead.first_created_at.strftime("%Y-%m-%d") if lead.first_created_at else None
            if day_str and day_str in trend:
                trend[day_str]["new_leads"] += 1
                if lead.has_phone:
                    trend[day_str]["phone_leads"] += 1
        else:
            days = set(lead.contact_days)
            if not days and lead.phone_event_at:
                days.add(lead.phone_event_at.strftime("%Y-%m-%d"))
            for d in days:
                if d in trend:
                    trend[d]["recontact_leads"] += 1
                    if lead.has_phone:
                        trend[d]["phone_leads"] += 1

    return TrendResponse(data=[TrendDataPoint(date=d, **counts) for d, counts in trend.items()])

@app.get("/api/employees/list")
def get_employees(
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
    page_id: Optional[str] = None,
    current_user: AppUser = Depends(require_tab_access("overview")),
    db: Session = Depends(get_db)
):
    if get_module_scope(current_user, "overview") == "personal":
        return {"data": [(current_user.full_name or current_user.username).strip()]}
    start, end = resolve_period(start_date, end_date)
    leads = classify_leads(db, start, end, page_id=page_id)
    employees = set()
    for lead in leads.values():
        employees.update(lead.employees)
    return {"data": sorted(list(employees))}

_PAGES_CACHE: Dict[str, Any] = {}
_PAGES_CACHE_TTL = 3600.0  # 60 phút cache cho danh sách page
_PAGES_LOCK = threading.Lock()

@app.get("/api/pages/list")
def get_pages(_: AppUser = Depends(get_current_user), db: Session = Depends(get_db)):
    with _PAGES_LOCK:
        now = time.time()
        if "data" in _PAGES_CACHE and (now - _PAGES_CACHE.get("time", 0) < _PAGES_CACHE_TTL):
            return _PAGES_CACHE["data"]

        results = db.query(DimLead.page_id).distinct().all()
        pages = set()
        for (page,) in results:
            if page:
                p_name = resolve_canonical_page_name(page.strip(), fallback=None)
                if p_name and not is_page_id(p_name):
                    pages.add(p_name)
        # Luôn đưa các kênh đã cấu hình sẵn vào danh sách lựa chọn trên dashboard
        for known_name in set(KNOWN_PAGE_NAMES.values()):
            pages.add(known_name)
        # zalo_pages: các page không được cộng vào "Tất cả Page" (kênh chăm sóc), dashboard hiển thị thành nhóm riêng
        result = {"data": sorted(list(pages)), "zalo_pages": sorted(p for p in pages if p in ZALO_PAGE_NAMES)}
        _PAGES_CACHE["data"] = result
        _PAGES_CACHE["time"] = now
        return result

_REMIND_CACHE: Dict[str, Tuple[float, Any]] = {}
_REMIND_LOCK = threading.Lock()
_REMIND_TTL = 14400.0  # 4 giờ TTL cache (tự xóa sau mỗi lần ETL / gửi tin) để tiết kiệm tối đa Neon Egress

_LAST_MSG_CACHE: Dict[str, Tuple[float, Optional[str]]] = {}
_LAST_MSG_LOCK = threading.Lock()
_LAST_MSG_TTL = 3600.0  # 60 phút cache tin nhắn cuối

_TAG_TL_CACHE: Dict[str, Tuple[float, List[dict]]] = {}
_TAG_TL_LOCK = threading.Lock()
_TAG_TL_TTL = 3600.0  # 60 phút cache tag_timeline theo từng hội thoại

_DEAL_CACHE: Dict[str, Tuple[float, Any]] = {}
_DEAL_CACHE_LOCK = threading.Lock()
_DEAL_CACHE_TTL = 14400.0  # 4 giờ cache cho Deal Win (tự xóa khi có webhook / sync / ETL)


def clear_remind_cache() -> None:
    with _REMIND_LOCK:
        _REMIND_CACHE.clear()


register_post_message_hook(clear_remind_cache)

def _fetch_tag_timelines(db: Session, conv_ids: List[str]) -> Dict[str, List[dict]]:
    """Chỉ tải cột JSON tag_timeline cho đúng 15-20 hội thoại hiển thị trên trang hiện tại (tiết kiệm 99.9% Egress)."""
    if not conv_ids:
        return {}
    now_ts = time.time()
    tl_map: Dict[str, List[dict]] = {}
    missing_cids: List[str] = []

    with _TAG_TL_LOCK:
        for cid in conv_ids:
            if cid in _TAG_TL_CACHE and (now_ts - _TAG_TL_CACHE[cid][0] < _TAG_TL_TTL):
                tl_map[cid] = _TAG_TL_CACHE[cid][1]
            else:
                missing_cids.append(cid)

    if missing_cids:
        rows = db.query(
            FactLeadActivity.conversation_id,
            FactLeadActivity.tag_timeline
        ).filter(FactLeadActivity.conversation_id.in_(missing_cids)).all()
        fetched_tl = {cid: (tl if isinstance(tl, list) else []) for cid, tl in rows}

        with _TAG_TL_LOCK:
            if len(_TAG_TL_CACHE) > 2000:
                expired = [k for k, (t, _) in _TAG_TL_CACHE.items() if now_ts - t > _TAG_TL_TTL]
                for k in expired:
                    _TAG_TL_CACHE.pop(k, None)
            for cid in missing_cids:
                val = fetched_tl.get(cid, [])
                _TAG_TL_CACHE[cid] = (now_ts, val)
                tl_map[cid] = val

    return tl_map

@app.post("/api/admin/clear-cache", dependencies=[Depends(verify_admin_secret)])
def clear_cache():
    """Xoá toàn bộ cache metrics, page list, tin nhắn cuối, remind leads & deal wins."""
    clear_metrics_cache()
    clear_broadcast_cache()
    clear_facebook_cache()
    clear_tiktok_cache()
    clear_work_report_cache()
    clear_add_friend_cache()
    clear_data_export_cache()
    clear_conversion_funnel_cache()
    with _PAGES_LOCK:
        _PAGES_CACHE.clear()
    with _REMIND_LOCK:
        _REMIND_CACHE.clear()
    with _LAST_MSG_LOCK:
        _LAST_MSG_CACHE.clear()
    with _TAG_TL_LOCK:
        _TAG_TL_CACHE.clear()
    with _DEAL_CACHE_LOCK:
        _DEAL_CACHE.clear()
    invalidate_deal_entry_cache()
    invalidate_employees_auth_cache()
    try:
        from backend.ai_rag import clear_ai_knowledge_cache
        clear_ai_knowledge_cache()
    except Exception:
        pass
    return {"status": "ok", "message": "All metrics, pages, last messages, remind, and deal caches have been cleared."}

@app.post("/api/admin/repair", dependencies=[Depends(verify_admin_secret)])
def trigger_manual_repair():
    """Kích hoạt chạy auto_repair_contacted_dates thủ công trong background."""
    threading.Thread(target=auto_repair_contacted_dates, daemon=True).start()
    return {"status": "ok", "message": "Auto repair background job has been triggered."}

class BackfillRequest(BaseModel):
    page: Optional[str] = ""
    limit: Optional[int] = 2000
    chunk: Optional[int] = 120
    stop_date: Optional[str] = "2024-01-01"

@app.get("/api/admin/backfill/status", dependencies=[Depends(require_admin)])
def get_backfill_status():
    from etl.backfill_history import backfill_manager
    return backfill_manager.get_status()

@app.post("/api/admin/backfill/start", dependencies=[Depends(require_admin)])
def start_backfill(req: Optional[BackfillRequest] = None):
    from etl.backfill_history import backfill_manager
    p = req.page if req else ""
    l = req.limit if req and req.limit else 2000
    c = req.chunk if req and req.chunk else 120
    d = req.stop_date if req and req.stop_date else "2024-01-01"
    ok, msg = backfill_manager.start_async(page_term=p, limit=l, chunk=c, stop_date=d)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"status": "ok", "message": msg}

@app.post("/api/admin/backfill/stop", dependencies=[Depends(require_admin)])
def stop_backfill():
    from etl.backfill_history import backfill_manager
    ok, msg = backfill_manager.stop()
    return {"status": "ok" if ok else "ignored", "message": msg}

@app.get("/api/leads/list", response_model=LeadListResponse)
def list_leads(
    page: int = Query(1, ge=1),
    size: int = Query(50, ge=1, le=100),
    page_id: Optional[str] = None,
    employee: Optional[str] = None,
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
    selected_date: Optional[str] = None,
    lead_type: Optional[str] = None,
    tag_category: Optional[str] = None,
    has_phone: Optional[bool] = None,
    primary_employee: Optional[str] = None,
    current_user: AppUser = Depends(require_tab_access("overview")),
    db: Session = Depends(get_db)
):
    import json
    employee = resolve_scoped_employee(current_user, "overview", employee)
    start, end = resolve_period(start_date, end_date)
    clean_date, clean_type, clean_tag, clean_has_phone, clean_emp = _normalize_cross_filters(
        selected_date, lead_type, tag_category, has_phone, primary_employee
    )
    leads = sorted(
        (
            lead for lead in classify_leads(db, start, end, page_id, employee).values()
            if _matches_cross_filters(lead, clean_date, clean_type, clean_tag, clean_has_phone, clean_emp)
        ),
        key=lambda l: l.first_created_at or datetime.min,
        reverse=True,
    )
    total = len(leads)
    paginated = leads[(page - 1) * size : page * size]

    # Chỉ lấy tin nhắn cuối cùng cho page hiện tại và lưu cache 15 phút
    conv_ids = [cid for lead in paginated for cid in lead.conversation_ids if cid]
    now_ts = time.time()
    last_msg_map: Dict[str, Optional[str]] = {}
    missing_cids: List[str] = []

    with _LAST_MSG_LOCK:
        for cid in conv_ids:
            if cid in _LAST_MSG_CACHE and (now_ts - _LAST_MSG_CACHE[cid][0] < _LAST_MSG_TTL):
                last_msg_map[cid] = _LAST_MSG_CACHE[cid][1]
            else:
                missing_cids.append(cid)

    if missing_cids:
        is_pg = bool(db.bind and db.bind.dialect.name == "postgresql")
        if is_pg:
            # Trên Postgres (Neon): chỉ trích xuất phần tử tin nhắn cuối cùng (-1) ngay trong SQL (~100 bytes thay vì 25KB/hội thoại)
            rows = db.query(
                RawConversation.pancake_id,
                RawConversation.payload.op('->')('messages').op('->')(-1)
            ).filter(RawConversation.pancake_id.in_(missing_cids)).all()
            fetched_map = {}
            for cid, last_m in rows:
                if isinstance(last_m, str):
                    try:
                        last_m = json.loads(last_m)
                    except Exception:
                        last_m = None
                msg_str = None
                if isinstance(last_m, dict) and last_m.get("message"):
                    sender = last_m.get("sender_name", last_m.get("role", "Unknown"))
                    clean_msg = re.sub(r'<[^>]+>', '', str(last_m.get('message', '')))
                    msg_str = f"[{sender}]: {clean_msg}"
                fetched_map[cid] = msg_str
        else:
            raw_results = db.query(RawConversation).filter(RawConversation.pancake_id.in_(missing_cids)).all()
            fetched_map = {}
            for r in raw_results:
                msg_str = None
                if r.payload and isinstance(r.payload, dict):
                    for m in reversed(r.payload.get("messages", [])):
                        if isinstance(m, dict) and m.get("message"):
                            sender = m.get("sender_name", m.get("role", "Unknown"))
                            clean_msg = re.sub(r'<[^>]+>', '', str(m.get('message', '')))
                            msg_str = f"[{sender}]: {clean_msg}"
                            break
                fetched_map[r.pancake_id] = msg_str

        with _LAST_MSG_LOCK:
            if len(_LAST_MSG_CACHE) > 2000:
                expired_c = [k for k, (t, _) in _LAST_MSG_CACHE.items() if now_ts - t > _LAST_MSG_TTL]
                for k in expired_c:
                    _LAST_MSG_CACHE.pop(k, None)
            for cid in missing_cids:
                val = fetched_map.get(cid)
                _LAST_MSG_CACHE[cid] = (now_ts, val)
                last_msg_map[cid] = val

    # Chỉ tải tag_timeline cho đúng 15 lead hiển thị trên trang hiện tại
    tl_map = _fetch_tag_timelines(db, conv_ids)

    data = []
    for lead in paginated:
        messages = []
        lead_tl = []
        for cid in lead.conversation_ids:
            m_str = last_msg_map.get(cid)
            if m_str:
                messages.append(m_str)
            for t_item in tl_map.get(cid, []):
                if t_item not in lead_tl:
                    lead_tl.append(t_item)

        data.append(LeadResponse(
            id=lead.id,
            customer_id=lead.customer_id,
            name=lead.name,
            phone_number=lead.phone_number,
            page_id=lead.page_id,
            first_created_at=lead.first_created_at,
            status_tag=", ".join(sorted(lead.tags)) if lead.tags else None,
            tag_timeline=lead_tl if lead_tl else None,
            assigned_users=", ".join(sorted(lead.employees)) if lead.employees else None,
            messages="\n".join(messages) if messages else None,
            is_contacted=lead.is_contacted,
            is_new=lead.is_new,
            pancake_url=build_pancake_url(
                conversation_id=lead.conversation_ids[0] if lead.conversation_ids else None,
                customer_id=lead.customer_id,
                page_name_or_id=lead.page_id,
            ),
            post_id=lead.post_id,
            post_url=lead.post_url or (build_post_url(lead.post_id, lead.page_id) if lead.post_id else None),
        ))

    return LeadListResponse(total=total, page=page, size=size, data=data)


@app.get("/api/leads/remind", response_model=RemindLeadResponse)
def get_remind_leads(
    employee: Optional[str] = None,
    page_id: Optional[str] = None,
    tag: Optional[str] = None,
    search: Optional[str] = None,
    days_bucket: Optional[str] = None,
    sort_order: Optional[str] = "asc",
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    current_user: AppUser = Depends(require_tab_access("remind")),
    db: Session = Depends(get_db)
):
    """Bảng Chăm sóc Lead: lấy lead theo tag (hoặc tất cả lead nếu tag='all'), tính khoảng cách ngày đến tin nhắn cuối và sắp xếp từ thấp nhất lên xa nhất."""
    is_personal = get_module_scope(current_user, "remind") == "personal"
    employee = resolve_scoped_employee(current_user, "remind", employee)
    now_vn = datetime.now(VN_TZ).replace(tzinfo=None)

    # Chuẩn hóa filter tag & page để đẩy thẳng vào SQL WHERE (tránh kéo full 30.000+ dòng từ Neon khi lọc tag=Remind)
    clean_tag = tag.strip().lower() if (tag and tag.strip() and tag.strip().lower() != "all") else ""
    possible_pids = None
    page_cache_key = "all"
    if page_id and page_id.strip():
        from backend.lead_metrics import expand_page_ids
        pk, expanded = expand_page_ids(page_id)
        if pk == "zalo_all" or expanded:
            possible_pids = expanded
            page_cache_key = pk
        elif pk == "source_only":
            from etl.utils import zalo_page_keys
            possible_pids = None
            page_cache_key = "source_only"

    emp_scope_key = normalize_text(employee) if (is_personal and employee and employee.strip()) else "all"
    remind_cache_key = f"{clean_tag or 'all'}|{page_cache_key}|{emp_scope_key}"

    # 1. Cache kết quả theo (tag, page, personal_emp) trong RAM (TTL 4 giờ) với single-flight lock:
    # KHÔNG tải cột JSON tag_timeline (5.2 MB) ở đây; chỉ tải cho 20 dòng trang hiện tại.
    with _REMIND_LOCK:
        now_ts = time.time()
        rows = None
        if remind_cache_key in _REMIND_CACHE:
            ts, cached_rows = _REMIND_CACHE[remind_cache_key]
            if now_ts - ts < _REMIND_TTL:
                rows = cached_rows
        elif "all|all|all" in _REMIND_CACHE:
            ts, all_cached = _REMIND_CACHE["all|all|all"]
            if now_ts - ts < _REMIND_TTL:
                rows = all_cached
                if clean_tag:
                    rows = [r for r in rows if r.status_tag and clean_tag in r.status_tag.lower()]
                if possible_pids is not None:
                    rows = [r for r in rows if r.page_id in possible_pids]
        elif f"{clean_tag or 'all'}|{page_cache_key}|all" in _REMIND_CACHE:
            ts, cached_rows = _REMIND_CACHE[f"{clean_tag or 'all'}|{page_cache_key}|all"]
            if now_ts - ts < _REMIND_TTL:
                rows = cached_rows

        if rows is None:
            q = db.query(
                FactLeadActivity.id.label('activity_id'),
                FactLeadActivity.conversation_id,
                FactLeadActivity.status_tag,
                FactLeadActivity.assigned_users,
                FactLeadActivity.contacted_at,
                DimLead.id.label('lead_id'),
                DimLead.customer_id,
                DimLead.name,
                DimLead.phone_number,
                DimLead.page_id,
                DimLead.first_created_at
            ).join(DimLead, FactLeadActivity.lead_id == DimLead.id).filter(
                ~FactLeadActivity.conversation_id.like("pzl_g_%")
            )
            if clean_tag:
                q = q.filter(FactLeadActivity.status_tag.ilike(f"%{clean_tag}%"))
            if possible_pids is not None:
                q = q.filter(DimLead.page_id.in_(list(possible_pids)))
            # Scope cá nhân (Sale/CSKH): chỉ kéo đúng các hội thoại thuộc nhân viên này thay vì kéo hết 31k+ dòng
            skip_sql_fetch = False
            if is_personal and employee and employee.strip():
                emp_clean = employee.strip()
                if normalize_text(emp_clean) in ("chua phan cong", "chưa phân công"):
                    q = q.filter(or_(FactLeadActivity.assigned_users.is_(None), func.trim(FactLeadActivity.assigned_users) == ""))
                else:
                    distinct_assigned = [
                        val for (val,) in db.query(FactLeadActivity.assigned_users).distinct().filter(
                            FactLeadActivity.assigned_users.isnot(None),
                            FactLeadActivity.assigned_users != "",
                        ).all()
                    ]
                    matched_vals = [val for val in distinct_assigned if employee_matches_field(val, emp_clean)]
                    if not matched_vals:
                        rows = []
                        skip_sql_fetch = True
                    else:
                        q = q.filter(FactLeadActivity.assigned_users.in_(matched_vals))
            if not skip_sql_fetch:
                rows = q.all()
            if len(_REMIND_CACHE) >= 50:
                expired_keys = [k for k, (t, _) in _REMIND_CACHE.items() if now_ts - t >= _REMIND_TTL]
                for k in expired_keys:
                    _REMIND_CACHE.pop(k, None)
                if len(_REMIND_CACHE) >= 50:
                    _REMIND_CACHE.pop(next(iter(_REMIND_CACHE)), None)
            _REMIND_CACHE[remind_cache_key] = (now_ts, rows)

    # Lọc theo Nhân viên trong RAM nếu có
    if employee and employee.strip():
        emp_clean = employee.strip()
        if normalize_text(emp_clean) in ("chua phan cong", "chưa phân công"):
            rows = [r for r in rows if not r.assigned_users or not r.assigned_users.strip()]
        else:
            rows = [
                r for r in rows
                if employee_matches_field(r.assigned_users, emp_clean)
            ]

    # Thu thập danh sách nhân viên & toàn bộ thẻ (tags) có trong hệ thống
    all_remind_employees = set()
    all_system_tags = set()
    for r in rows:
        emps = [x.strip() for x in (r.assigned_users or '').split(',') if x.strip()]
        if not emps:
            all_remind_employees.add("Chưa phân công")
        else:
            all_remind_employees.update(emps)
        if r.status_tag:
            for t in r.status_tag.split(','):
                t_clean = t.strip()
                if t_clean:
                    all_system_tags.add(t_clean)

    if is_personal and employee:
        all_remind_employees = {employee.strip()}

    sorted_tags = sorted(list(all_system_tags))
    if "Remind" in sorted_tags:
        sorted_tags.remove("Remind")
        sorted_tags = ["Remind"] + sorted_tags

    # Lọc tìm kiếm theo Tên khách / SĐT trong RAM
    filtered_rows = rows
    if search and search.strip():
        s_clean = search.strip().lower()
        filtered_rows = [
            r for r in rows
            if (r.name and s_clean in r.name.lower()) or (r.phone_number and s_clean in r.phone_number.lower())
        ]

    matched_tuples = []
    summary_total = len(filtered_rows)
    cnt_under_1 = 0
    cnt_1_to_3 = 0
    cnt_3_to_7 = 0
    cnt_over_7 = 0

    for r in filtered_rows:
        last_contact = r.contacted_at or r.first_created_at or now_vn
        diff_sec = max(0.0, (now_vn - last_contact).total_seconds())
        days_float = round(diff_sec / 86400.0, 1)
        days_int = int(diff_sec // 86400.0)

        # Thống kê buckets
        if days_int == 0:
            cnt_under_1 += 1
        elif 1 <= days_int <= 3:
            cnt_1_to_3 += 1
        elif 4 <= days_int <= 7:
            cnt_3_to_7 += 1
        else:
            cnt_over_7 += 1

        # Lọc theo days_bucket nếu người dùng bấm chọn
        if days_bucket:
            if days_bucket == "today" and days_int != 0:
                continue
            elif days_bucket == "1_to_3" and not (1 <= days_int <= 3):
                continue
            elif days_bucket == "3_to_7" and not (4 <= days_int <= 7):
                continue
            elif days_bucket == "over_7" and days_int <= 7:
                continue

        matched_tuples.append((days_float, days_int, r))

    # Sort trên tuple nhẹ trước, rồi chỉ dựng RemindLeadItem cho đúng 20 dòng của trang hiện tại
    reverse_sort = (sort_order == "desc")
    matched_tuples.sort(key=lambda x: x[0], reverse=reverse_sort)

    total_filtered = len(matched_tuples)
    total_pages = (total_filtered + size - 1) // size if total_filtered > 0 else 1
    page_tuples = matched_tuples[(page - 1) * size : page * size]

    paginated = []
    for days_float, days_int, r in page_tuples:
        lead_tags = [t.strip() for t in (r.status_tag or '').split(',') if t.strip()]
        display_tag = "Remind" if any("remind" in t.lower() for t in lead_tags) else (lead_tags[0] if lead_tags else "Không có tag")
        canonical_pg = resolve_canonical_page_name(r.page_id, fallback=r.page_id)
        paginated.append(
            RemindLeadItem(
                lead_id=r.lead_id,
                customer_id=r.customer_id,
                name=r.name,
                phone_number=r.phone_number,
                page_id=canonical_pg,
                assigned_users=r.assigned_users or "Chưa phân công",
                status_tag=r.status_tag,
                remind_tag=display_tag,
                remind_tagged_at=None,
                contacted_at=r.contacted_at,
                days_since_last_contact=days_float,
                days_int=days_int,
                conversation_id=r.conversation_id,
                pancake_url=build_pancake_url(
                    conversation_id=r.conversation_id,
                    customer_id=r.customer_id,
                    page_name_or_id=r.page_id,
                ),
            )
        )

    # Chỉ tải tag_timeline cho 20 dòng của trang hiện tại để lấy remind_tagged_at
    page_cids = [it.conversation_id for it in paginated if it.conversation_id]
    tl_map = _fetch_tag_timelines(db, page_cids)
    target_check = (tag.strip().lower() if tag and tag.lower() != 'all' else 'remind')
    for it in paginated:
        for t_item in tl_map.get(it.conversation_id or "", []):
            if isinstance(t_item, dict):
                t_name = str(t_item.get('tag') or '').strip().lower()
                if target_check in t_name and t_item.get('action') == 'add':
                    it.remind_tagged_at = t_item.get('tagged_at')
                    break

    return RemindLeadResponse(
        total=total_filtered,
        page=page,
        size=size,
        total_pages=total_pages,
        summary=RemindSummary(
            total=summary_total,
            under_1_day=cnt_under_1,
            days_1_to_3=cnt_1_to_3,
            days_3_to_7=cnt_3_to_7,
            over_7_days=cnt_over_7
        ),
        employees=sorted(list(all_remind_employees)),
        tags=sorted_tags,
        items=paginated
    )


def _extract_last_n_messages(
    raw_messages: Any,
    api_page_id: Optional[str] = None,
    limit: int = 5,
) -> List[Dict[str, Any]]:
    """Chuẩn hóa và trích xuất tối đa `limit` tin nhắn cuối theo thứ tự cũ -> mới."""
    msgs = raw_messages
    if isinstance(msgs, str):
        try:
            msgs = json.loads(msgs)
        except Exception:
            msgs = []
    if not isinstance(msgs, list) or not msgs:
        return []

    parsed_rows: List[Tuple[datetime, int, Dict[str, Any]]] = []
    for idx, m in enumerate(msgs):
        if not isinstance(m, dict):
            continue

        raw_txt = html.unescape(str(m.get("message") or m.get("original_message") or ""))
        raw_txt = re.sub(r"<br\s*/?>", "\n", raw_txt, flags=re.IGNORECASE)
        clean_txt = re.sub(r"<[^>]+>", " ", raw_txt)
        clean_txt = re.sub(r"[ \t]+", " ", clean_txt)
        clean_txt = re.sub(r"\n{2,}", "\n", clean_txt).strip()
        if not clean_txt:
            clean_txt = "[Đã gửi ảnh/file/đính kèm]"

        if m.get("role"):
            raw_role = str(m.get("role")).strip().lower()
            is_customer = raw_role in ("khách hàng", "khach hang", "customer", "user")
            sender_name = str(m.get("sender_name") or ("Khách hàng" if is_customer else "Sale / Page")).strip()
        else:
            m_from = m.get("from") if isinstance(m.get("from"), dict) else {}
            is_admin = bool(
                m_from
                and (
                    "admin" in str(m_from).lower()
                    or m_from.get("admin_name")
                    or (api_page_id and str(m_from.get("id")) == str(api_page_id))
                )
            )
            is_customer = not is_admin
            sender_name = str(
                m_from.get("admin_name")
                or m.get("admin_name")
                or m_from.get("name")
                or m_from.get("username")
                or ("Khách hàng" if is_customer else "Sale / Page")
            ).strip()

        dt_vn = parse_pancake_date(m.get("inserted_at") or m.get("created_at"))
        parsed_rows.append(
            (
                dt_vn or datetime.min,
                idx,
                {
                    "is_customer": is_customer,
                    "sender_name": sender_name or ("Khách hàng" if is_customer else "Sale / Page"),
                    "message": clean_txt,
                    "sent_at": dt_vn.strftime("%d/%m/%Y %H:%M") if dt_vn else "",
                },
            )
        )

    parsed_rows.sort(key=lambda item: (item[0], item[1]))
    return [row[2] for row in parsed_rows[-limit:]]


@app.get("/api/leads/remind/recent-messages")
def get_remind_recent_messages(
    conversation_id: str = Query(..., min_length=1),
    limit: int = Query(5, ge=1, le=20),
    refresh: bool = False,
    current_user: AppUser = Depends(require_tab_access("remind")),
    db: Session = Depends(get_db),
):
    """Lấy N tin nhắn cuối của 1 hội thoại Remind (ưu tiên RawConversation trong DB, tùy chọn tải mới từ Pancake)."""
    conv_id = conversation_id.strip()
    pair = (
        db.query(FactLeadActivity, DimLead)
        .join(DimLead, FactLeadActivity.lead_id == DimLead.id)
        .filter(FactLeadActivity.conversation_id == conv_id)
        .first()
    )
    if not pair:
        raise HTTPException(status_code=404, detail="Không tìm thấy hội thoại trong hệ thống.")

    act_row, lead_row = pair
    is_admin = get_user_permissions(current_user)["is_admin"]
    if get_module_scope(current_user, "remind") == "personal" and not is_admin:
        emp_name = (current_user.full_name or current_user.username).strip()
        if not employee_matches_field(act_row.assigned_users, emp_name, {current_user.username}):
            raise HTTPException(status_code=403, detail="Bạn chỉ được xem tin nhắn của khách hàng mình phụ trách.")

    api_page_id = resolve_api_page_id(lead_row.page_id, conv_id)
    messages: List[Dict[str, Any]] = []
    source = "db"

    if not refresh:
        raw_msgs_row = (
            db.query(RawConversation.payload["messages"])
            .filter(RawConversation.pancake_id == conv_id)
            .first()
        )
        if raw_msgs_row:
            messages = _extract_last_n_messages(raw_msgs_row[0], api_page_id=api_page_id, limit=limit)

    if refresh or not messages:
        page_tok = get_token_for_page(api_page_id, conv_id)
        if page_tok:
            client = PancakeClient(api_token=page_tok)
            res = client.fetch_conversation_messages_page(api_page_id, conv_id)
            if res.get("success") and isinstance(res.get("messages"), list):
                live_items = _extract_last_n_messages(res["messages"], api_page_id=api_page_id, limit=limit)
                if live_items or refresh:
                    messages = live_items
                    source = "pancake"
            elif refresh and not messages:
                raise HTTPException(
                    status_code=502,
                    detail=res.get("message") or "Không thể tải tin nhắn mới từ Pancake.",
                )
        elif refresh and not messages:
            raise HTTPException(
                status_code=400,
                detail="Kênh này chưa cấu hình Pancake Token nên chưa thể tải tin nhắn trực tiếp.",
            )

    return {
        "conversation_id": conv_id,
        "source": source,
        "messages": messages,
    }


# ==========================================
# DEAL WIN APIs (Google Sheet / Form Webhook)
# ==========================================

def _extract_field(row: Dict[str, Any], candidates: List[str]) -> Optional[Any]:
    """Tìm giá trị trường dữ liệu theo danh sách từ khóa ứng viên (không phân biệt hoa thường/dấu)."""
    normalized_row = {normalize_text(str(k)): v for k, v in row.items()}
    # 1. Tìm khớp chính xác
    for c in candidates:
        norm_c = normalize_text(c)
        if norm_c in normalized_row and normalized_row[norm_c] is not None:
            val = normalized_row[norm_c]
            if isinstance(val, str) and not val.strip():
                continue
            return val
    # 2. Tìm khớp chứa chuỗi con
    for c in candidates:
        norm_c = normalize_text(c)
        for k, v in normalized_row.items():
            if norm_c in k and v is not None:
                if isinstance(v, str) and not v.strip():
                    continue
                return v
    return None

@app.post("/api/deals/webhook", dependencies=[Depends(verify_webhook_secret)])
async def receive_deal_webhook(request: Request, db: Session = Depends(get_db)):
    """Nhận dữ liệu Deal Win được đẩy tự động từ Google Sheet / Google Form.
    Hỗ trợ nhận 1 dòng đơn lẻ (dict) hoặc nhiều dòng (list).
    Tự động chuẩn hóa tên cột tiếng Việt, SĐT, số tiền và loại bỏ trùng lặp.
    """
    try:
        body = await request.json()
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid JSON payload: {e}")

    # Chuẩn hoá đầu vào thành danh sách các dòng (rows)
    rows: List[Dict[str, Any]] = []
    if isinstance(body, list):
        rows = [r for r in body if isinstance(r, dict)]
    elif isinstance(body, dict):
        if "data" in body and isinstance(body["data"], list):
            rows = [r for r in body["data"] if isinstance(r, dict)]
        else:
            rows = [body]

    if not rows:
        return {"status": "ok", "synced_count": 0, "message": "No data rows provided."}

    synced_count = 0
    updated_count = 0

    for row in rows:
        # Bóc tách chính xác theo các cột Google Sheet 'THÔNG TIN HỌC VIÊN - EzTech'
        submitted_raw = _extract_field(row, ["timestamp", "dấu thời gian", "thời gian", "ngày", "created_at"])
        submitted_at = parse_deal_date(submitted_raw) if submitted_raw else datetime.now(VN_TZ).replace(tzinfo=None)

        email = _extract_field(row, ["email", "mail", "thư điện tử"])
        full_name = _extract_field(row, ["họ và tên", "họ tên", "tên học viên", "tên", "khách hàng", "full_name", "customer_name"])
        raw_phone = _extract_field(row, ["sđt", "số điện thoại", "số điện thoạt", "phone_number", "phone", "mobile"])
        phone = normalize_phone(raw_phone) if raw_phone else None

        birth_year = _extract_field(row, ["năm sinh", "birth_year"])
        birth_year_str = str(int(float(birth_year))) if birth_year and str(birth_year).replace('.', '', 1).isdigit() else (str(birth_year).strip() if birth_year else None)

        address = _extract_field(row, ["địa chỉ (tỉnh / thành phố)", "nơi ở", "địa chỉ", "address", "tỉnh", "thành phố"])
        industry = _extract_field(row, ["lĩnh vực hoạt động", "lĩnh vực", "industry"])
        job_title = _extract_field(row, ["vị trí/ ngành nghề (ví dụ: kế toán trưởng - thời trang)", "vị trí", "ngành nghề", "job_title"])
        expectation = _extract_field(row, ["mục đích/ kì vọng tham gia khoá học", "mục đích", "kì vọng", "expectation"])
        care_by = _extract_field(row, ["chăm sóc", "sale", "nhân viên chốt", "nhân viên", "care_by", "sales_person"])

        # Định danh dòng trên Sheet
        sheet_row_id = _extract_field(row, ["sheet_row_id", "row_id", "row_number", "id"])
        if sheet_row_id:
            sheet_row_id = str(sheet_row_id).strip()

        # Map với DimLead và Pancake qua SĐT (kèm fallback tên khi Zalo học viên bị thiếu SĐT)
        dim_lead_id, is_student, pancake_care, lead_tag, page_id, source_page = find_lead_info_by_phone(
            phone, db, full_name=full_name, deal_timestamp=submitted_at
        )
        from database.deal_sync import normalize_sale_name
        final_care_by = pancake_care or normalize_sale_name(care_by) or "Chưa phân công"

        # Kiểm tra trùng lặp theo sheet_row_id hoặc theo SĐT (defer raw_data để tiết kiệm băng thông)
        existing_deal = None
        if sheet_row_id:
            existing_deal = db.query(DealWin).options(defer(DealWin.raw_data)).filter_by(sheet_row_id=sheet_row_id).first()

        if not existing_deal and phone:
            existing_deal = db.query(DealWin).options(defer(DealWin.raw_data)).filter(DealWin.phone_number == phone).first()

        if existing_deal:
            if getattr(existing_deal, "is_manually_edited", False):
                continue
            existing_deal.timestamp = submitted_at
            existing_deal.email = str(email).strip() if email else existing_deal.email
            existing_deal.full_name = str(full_name).strip() if full_name else existing_deal.full_name
            existing_deal.phone_number = phone or existing_deal.phone_number
            existing_deal.birth_year = birth_year_str or existing_deal.birth_year
            existing_deal.address = str(address).strip() if address else existing_deal.address
            existing_deal.industry = str(industry).strip() if industry else existing_deal.industry
            existing_deal.job_title = str(job_title).strip() if job_title else existing_deal.job_title
            existing_deal.expectation = str(expectation).strip() if expectation else existing_deal.expectation
            existing_deal.care_by = final_care_by or existing_deal.care_by
            existing_deal.page_id = page_id
            existing_deal.source_page = source_page
            existing_deal.dim_lead_id = dim_lead_id or existing_deal.dim_lead_id
            existing_deal.is_student = is_student
            existing_deal.lead_tag = lead_tag or existing_deal.lead_tag
            existing_deal.raw_data = row
            updated_count += 1
        else:
            new_deal = DealWin(
                sheet_row_id=sheet_row_id,
                timestamp=submitted_at,
                email=str(email).strip() if email else None,
                full_name=str(full_name).strip() if full_name else "Học viên",
                phone_number=phone,
                birth_year=birth_year_str,
                address=str(address).strip() if address else None,
                industry=str(industry).strip() if industry else None,
                job_title=str(job_title).strip() if job_title else None,
                expectation=str(expectation).strip() if expectation else None,
                care_by=final_care_by,
                page_id=page_id,
                source_page=source_page,
                dim_lead_id=dim_lead_id,
                is_student=is_student,
                lead_tag=lead_tag,
                raw_data=row,
            )
            db.add(new_deal)
            synced_count += 1

    db.commit()

    # Xóa cache Deal Win để dashboard cập nhật số liệu mới ngay
    with _DEAL_CACHE_LOCK:
        _DEAL_CACHE.clear()
    invalidate_deal_entry_cache()

    return {
        "status": "ok",
        "synced_count": synced_count,
        "updated_count": updated_count,
        "total_processed": len(rows),
        "message": f"Đã lưu thành công {synced_count} học viên mới và cập nhật {updated_count} học viên."
    }

@app.post("/api/deals/sync-leads")
def trigger_deal_leads_sync(
    current_user: AppUser = Depends(require_tab_access("deals")),
    db: Session = Depends(get_db),
):
    """Đồng bộ Deal Win với DimLead (map SĐT, kiểm tra tag Đã là học viên, cập nhật nhân viên chăm sóc từ Pancake)."""
    if get_module_scope(current_user, "deals") == "personal":
        raise HTTPException(status_code=403, detail="Chỉ tài khoản Quản lý hoặc Admin mới có quyền chạy đồng bộ toàn cục.")
    from database.deal_sync import sync_all_deals_with_dim_leads, normalize_sale_name
    from backend.deal_entry import sync_from_deal_wins
    total, students, updated = sync_all_deals_with_dim_leads(db, full_scan=True)
    sync_from_deal_wins(db, force=True, skip_dim_sync=True)
    with _DEAL_CACHE_LOCK:
        _DEAL_CACHE.clear()
    invalidate_deal_entry_cache()
    return {
        "status": "ok",
        "total_deals": total,
        "students_count": students,
        "care_by_updated": updated,
        "message": f"Đã map thành công {total} deal: {students} học viên có tag 'Đã là học viên', {updated} lượt cập nhật nhân viên chăm sóc từ Pancake."
    }

@app.get("/api/deals/options", response_model=DealWinOptions)
def get_deals_options(
    only_student: bool = Query(True, description="Chỉ lấy danh sách sale có tag Đã là học viên"),
    current_user: AppUser = Depends(require_tab_access("deals")),
    db: Session = Depends(get_db)
):
    """Lấy danh sách các nhân viên sale và page từ Deal Win để render dropdown filters (có cache 10 phút).
    Luôn lấy logic chuẩn tương đương với 'Đã là học viên' (chỉ lấy các nhân viên chăm sóc từ hội thoại có tag học viên).
    """
    from database.deal_sync import normalize_sale_name
    is_personal = get_module_scope(current_user, "deals") == "personal"
    personal_emp = (current_user.full_name or current_user.username).strip()
    cache_key = f"deals_options_{only_student}"
    cached_res = None
    with _DEAL_CACHE_LOCK:
        if cache_key in _DEAL_CACHE:
            ts, val = _DEAL_CACHE[cache_key]
            if time.time() - ts < 600.0:
                cached_res = val

    if cached_res is not None:
        if is_personal:
            return DealWinOptions(sales_persons=[personal_emp], pages=cached_res.pages, sources=cached_res.sources)
        return cached_res

    # Lấy danh sách nhân viên phụ trách (lọc theo is_student nếu only_student=True)
    sales_query = db.query(DealWin.care_by).distinct().filter(
        DealWin.care_by.isnot(None),
        func.trim(DealWin.care_by) != ""
    )
    if only_student:
        sales_query = sales_query.filter(DealWin.is_student == True)

    raw_sales = [r[0] for r in sales_query.all() if r[0]]
    individual_sales = set()
    for s in raw_sales:
        norm = normalize_sale_name(s)
        if norm:
            for name in norm.split(","):
                clean_name = name.strip()
                if clean_name and clean_name != "Chưa phân công":
                    individual_sales.add(clean_name)
    sales = sorted(list(individual_sales))

    pages_query = db.query(DealWin.page_id).distinct().filter(
        DealWin.page_id.isnot(None),
        func.trim(DealWin.page_id) != ""
    )
    if only_student:
        pages_query = pages_query.filter(DealWin.is_student == True)
    pages = sorted({
        resolve_canonical_page_name(r[0], fallback=r[0])
        for r in pages_query.all()
        if r[0] and str(r[0]).strip() and is_zalo_channel(r[0])
    })

    sources_query = db.query(DealWin.source_page).distinct().filter(
        DealWin.source_page.isnot(None),
        func.trim(DealWin.source_page) != ""
    )
    if only_student:
        sources_query = sources_query.filter(DealWin.is_student == True)
    sources = sorted({str(r[0]).strip() for r in sources_query.all() if r[0] and str(r[0]).strip()})
    if DEFAULT_SOURCE_PAGE not in sources:
        sources.append(DEFAULT_SOURCE_PAGE)

    res = DealWinOptions(sales_persons=sales, pages=pages, sources=sources)
    with _DEAL_CACHE_LOCK:
        _DEAL_CACHE[cache_key] = (time.time(), res)
    if is_personal:
        return DealWinOptions(sales_persons=[personal_emp], pages=pages, sources=sources)
    return res


def _apply_deal_source_filter(filters_or_query, source_page: Optional[str], is_query: bool = False):
    if not source_page or not source_page.strip():
        return filters_or_query
    vals = [x.strip() for x in source_page.split(",") if x.strip()]
    if not vals:
        return filters_or_query
    has_default = DEFAULT_SOURCE_PAGE in vals
    other_vals = [v for v in vals if v != DEFAULT_SOURCE_PAGE]
    conds = []
    if has_default:
        conds.extend([
            DealWin.source_page == DEFAULT_SOURCE_PAGE,
            DealWin.source_page.is_(None),
            func.trim(DealWin.source_page) == "",
        ])
    if other_vals:
        conds.append(DealWin.source_page.in_(other_vals) if len(other_vals) > 1 else (DealWin.source_page == other_vals[0]))
    cond = or_(*conds) if len(conds) > 1 else conds[0]
    if is_query:
        return filters_or_query.filter(cond)
    filters_or_query.append(cond)
    return filters_or_query


@app.get("/api/deals/summary", response_model=DealWinSummary)
def get_deals_summary(
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
    sales_person: Optional[str] = None,
    page_id: Optional[str] = None,
    source_page: Optional[str] = None,
    only_student: bool = Query(True, description="Chỉ tính những ai có tag Đã là học viên"),
    current_user: AppUser = Depends(require_tab_access("deals")),
    db: Session = Depends(get_db)
):
    """Thống kê tổng quan Deal Win theo khoảng thời gian - Tối ưu 100% bằng in-memory cache và thống kê sale chuẩn xác."""
    is_personal = get_module_scope(current_user, "deals") == "personal"
    sales_person = resolve_scoped_employee(current_user, "deals", sales_person)
    start, end = resolve_period(start_date, end_date)
    page_ids = [x.strip() for x in (page_id or "").split(",") if x.strip()]
    page_cache_key = "|".join(sorted(page_ids)) if page_ids else ""
    src_cache_key = "|".join(sorted(x.strip() for x in (source_page or "").split(",") if x.strip()))
    cache_key = f"deals_summary_{start}_{end}_{sales_person}_{page_cache_key}_{src_cache_key}_{only_student}_{'p' if is_personal else 'a'}"

    with _DEAL_CACHE_LOCK:
        if cache_key in _DEAL_CACHE:
            ts, val = _DEAL_CACHE[cache_key]
            if time.time() - ts < _DEAL_CACHE_TTL:
                return val

    filters = [DealWin.timestamp.between(start, end)]
    if only_student:
        filters.append(DealWin.is_student == True)
    if sales_person and sales_person.strip():
        filters.append(DealWin.care_by.ilike(f"%{sales_person.strip()}%"))
    if page_ids:
        filters.append(DealWin.page_id.in_(page_ids) if len(page_ids) > 1 else (DealWin.page_id == page_ids[0]))
    _apply_deal_source_filter(filters, source_page, is_query=False)

    # 1. Total deals count
    total_deals = db.query(func.count(DealWin.id)).filter(*filters).scalar() or 0

    # 2. Total phones collected in period (SĐT thu về trong kỳ) & Tỷ lệ Convert
    lead_page_filter = None
    if page_ids:
        lead_page_filter = ",".join(sorted(page_ids))
    elif source_page and source_page.strip() and source_page.strip() != DEFAULT_SOURCE_PAGE:
        lead_page_filter = ",".join(sorted(x.strip() for x in source_page.split(",") if x.strip() and x.strip() != DEFAULT_SOURCE_PAGE)) or None
    leads = classify_leads(db, start, end, page_id=lead_page_filter)
    if sales_person and sales_person.strip():
        target_norm = normalize_text(sales_person)
        phones_count = 0
        for l in leads.values():
            if l.has_phone and l.phone_event_at:
                emps_norm = [normalize_text(e) for e in l.employees]
                if any(target_norm in e or e in target_norm for e in emps_norm):
                    phones_count += 1
        total_phones = phones_count
    else:
        total_phones = sum(1 for l in leads.values() if l.has_phone and l.phone_event_at)

    conversion_rate = round((total_deals / total_phones * 100), 2) if total_phones > 0 else 0.0

    # 3. Sales person stats (Tách các tên ghép phẩy để thống kê riêng từng nhân viên cho biểu đồ Top Sales)
    care_rows = db.query(DealWin.care_by).filter(*filters).all()
    sales_counts = {}
    for (care_val,) in care_rows:
        if not care_val or not str(care_val).strip():
            sales_counts["Chưa phân công"] = sales_counts.get("Chưa phân công", 0) + 1
        else:
            names = [n.strip() for n in str(care_val).split(",") if n.strip()]
            if not names:
                sales_counts["Chưa phân công"] = sales_counts.get("Chưa phân công", 0) + 1
            else:
                for n in names:
                    if is_personal and sales_person and not employee_matches_field(n, sales_person):
                        continue
                    sales_counts[n] = sales_counts.get(n, 0) + 1
    sales_stats = dict(sorted(sales_counts.items(), key=lambda item: item[1], reverse=True))

    # 3. Daily trend (GROUP BY DATE(timestamp))
    trend_query = db.query(
        func.date(DealWin.timestamp).label("d"),
        func.count(DealWin.id).label("cnt")
    ).filter(*filters).group_by(func.date(DealWin.timestamp)).order_by("d").all()
    daily_trend = [{"date": str(r.d), "count": r.cnt} for r in trend_query if r.d]

    top_sale = next(iter(sales_stats.keys()), None)

    summary = DealWinSummary(
        total_deals=total_deals,
        total_phones=total_phones,
        conversion_rate=conversion_rate,
        top_sales_person=top_sale,
        sales_person_stats=sales_stats,
        daily_trend=daily_trend
    )

    with _DEAL_CACHE_LOCK:
        _DEAL_CACHE[cache_key] = (time.time(), summary)

    return summary

@app.get("/api/deals/list", response_model=DealWinListResponse)
def get_deals_list(
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
    sales_person: Optional[str] = None,
    page_id: Optional[str] = None,
    source_page: Optional[str] = None,
    search: Optional[str] = None,
    only_student: bool = Query(True, description="Chỉ hiển thị những ai có tag Đã là học viên"),
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    current_user: AppUser = Depends(require_tab_access("deals")),
    db: Session = Depends(get_db)
):
    """Danh sách Deal Win có phân trang tối ưu - Chỉ fetch các cột cần thiết, KHÔNG tải raw_data JSON để tiết kiệm tối đa Network Transfer."""
    sales_person = resolve_scoped_employee(current_user, "deals", sales_person)
    start, end = resolve_period(start_date, end_date)

    page_ids = [x.strip() for x in (page_id or "").split(",") if x.strip()]
    page_cache_key = "|".join(sorted(page_ids)) if page_ids else ""
    src_cache_key = "|".join(sorted(x.strip() for x in (source_page or "").split(",") if x.strip()))
    list_cache_key = f"deals_list_{start}_{end}_{sales_person}_{page_cache_key}_{src_cache_key}_{search or ''}_{only_student}_{page}_{size}"
    with _DEAL_CACHE_LOCK:
        if list_cache_key in _DEAL_CACHE:
            ts, val = _DEAL_CACHE[list_cache_key]
            if time.time() - ts < _DEAL_CACHE_TTL:
                return val

    query = db.query(DealWin).filter(DealWin.timestamp.between(start, end))

    if only_student:
        query = query.filter(DealWin.is_student == True)

    if sales_person and sales_person.strip():
        query = query.filter(DealWin.care_by.ilike(f"%{sales_person.strip()}%"))

    if page_ids:
        query = query.filter(DealWin.page_id.in_(page_ids) if len(page_ids) > 1 else (DealWin.page_id == page_ids[0]))

    query = _apply_deal_source_filter(query, source_page, is_query=True)

    if search and search.strip():
        s = f"%{search.strip()}%"
        query = query.filter(
            or_(
                DealWin.full_name.ilike(s),
                DealWin.phone_number.ilike(s),
                DealWin.email.ilike(s),
                DealWin.care_by.ilike(s),
                DealWin.page_id.ilike(s),
                DealWin.source_page.ilike(s)
            )
        )

    # Đếm tổng số O(1) qua SQL count
    total = query.with_entities(func.count(DealWin.id)).scalar() or 0
    total_pages = (total + size - 1) // size if total > 0 else 1

    # Fetch các cột nhẹ với SQL LIMIT & OFFSET (bỏ qua raw_data)
    rows = query.with_entities(
        DealWin.id,
        DealWin.sheet_row_id,
        DealWin.timestamp,
        DealWin.email,
        DealWin.full_name,
        DealWin.phone_number,
        DealWin.birth_year,
        DealWin.address,
        DealWin.industry,
        DealWin.job_title,
        DealWin.expectation,
        DealWin.care_by,
        DealWin.page_id,
        DealWin.source_page,
        DealWin.is_student,
        DealWin.lead_tag,
        DealWin.dim_lead_id,
        DealWin.is_manually_edited,
        DealWin.edited_by,
        DealWin.edited_at,
        DealWin.created_at
    ).order_by(desc(DealWin.timestamp)).offset((page - 1) * size).limit(size).all()

    items = [
        DealWinItem(
            id=r.id,
            sheet_row_id=r.sheet_row_id,
            timestamp=r.timestamp,
            email=r.email,
            full_name=r.full_name,
            phone_number=r.phone_number,
            birth_year=r.birth_year,
            address=r.address,
            industry=r.industry,
            job_title=r.job_title,
            expectation=r.expectation,
            care_by=r.care_by,
            page_id=r.page_id,
            source_page=r.source_page or DEFAULT_SOURCE_PAGE,
            is_student=r.is_student,
            lead_tag=r.lead_tag,
            dim_lead_id=r.dim_lead_id,
            is_manually_edited=bool(r.is_manually_edited),
            edited_by=r.edited_by,
            edited_at=r.edited_at,
            raw_data=None,  # Tối ưu băng thông
            created_at=r.created_at
        )
        for r in rows
    ]

    res = DealWinListResponse(
        total=total,
        page=page,
        size=size,
        total_pages=total_pages,
        data=items
    )
    with _DEAL_CACHE_LOCK:
        if len(_DEAL_CACHE) >= 120:
            _DEAL_CACHE.pop(next(iter(_DEAL_CACHE)), None)
        _DEAL_CACHE[list_cache_key] = (time.time(), res)
    return res

@app.get("/api/deals/{deal_id}", response_model=DealWinItem)
def get_deal_detail(
    deal_id: int,
    current_user: AppUser = Depends(require_tab_access("deals")),
    db: Session = Depends(get_db),
):
    """Lấy chi tiết 1 Deal Win (bao gồm cả raw_data) chỉ khi người dùng click xem chi tiết modal."""
    deal = db.query(DealWin).filter(DealWin.id == deal_id).first()
    if not deal:
        raise HTTPException(status_code=404, detail="Deal không tồn tại")
    if get_module_scope(current_user, "deals") == "personal":
        emp_name = (current_user.full_name or current_user.username).strip()
        if not employee_matches_field(deal.care_by, emp_name):
            raise HTTPException(status_code=403, detail="Bạn chỉ được xem chi tiết Deal thuộc phạm vi cá nhân phụ trách.")
    item = DealWinItem.from_orm(deal)
    item.source_page = item.source_page or DEFAULT_SOURCE_PAGE
    return item


@app.put("/api/deals/{deal_id}", response_model=DealWinItem)
def update_deal_win(
    deal_id: int,
    payload: DealWinUpdateRequest,
    current_user: AppUser = Depends(require_tab_access("deals")),
    db: Session = Depends(get_db),
):
    """Cập nhật thông tin 1 học viên Deal Win từ bảng danh sách và đánh dấu is_manually_edited=True để ETL không cào đè lại."""
    deal = db.query(DealWin).filter(DealWin.id == deal_id).first()
    if not deal:
        raise HTTPException(status_code=404, detail="Deal không tồn tại")

    updates = payload.model_dump(exclude_unset=True) if hasattr(payload, "model_dump") else payload.dict(exclude_unset=True)
    actor = (current_user.full_name or current_user.username or "").strip()
    now_vn = datetime.now(VN_TZ).replace(tzinfo=None)
    old_phone = (deal.phone_number or "").strip()

    def _clean_opt_str(val: Optional[str]) -> Optional[str]:
        if val is None:
            return None
        s = str(val).strip()
        return s if s else None

    if "full_name" in updates:
        deal.full_name = _clean_opt_str(updates["full_name"]) or deal.full_name or "Học viên"
    if "phone_number" in updates:
        raw_p = _clean_opt_str(updates["phone_number"])
        deal.phone_number = (normalize_phone(raw_p) or raw_p) if raw_p else None
    if "email" in updates:
        deal.email = _clean_opt_str(updates["email"])
    if "birth_year" in updates:
        deal.birth_year = _clean_opt_str(updates["birth_year"])
    if "address" in updates:
        deal.address = _clean_opt_str(updates["address"])
    if "industry" in updates:
        deal.industry = _clean_opt_str(updates["industry"])
    if "job_title" in updates:
        deal.job_title = _clean_opt_str(updates["job_title"])
    if "expectation" in updates:
        deal.expectation = _clean_opt_str(updates["expectation"])
    if "care_by" in updates:
        deal.care_by = _clean_opt_str(updates["care_by"]) or "Chưa phân công"
    if "page_id" in updates:
        deal.page_id = _clean_opt_str(updates["page_id"])
    if "source_page" in updates:
        deal.source_page = _clean_opt_str(updates["source_page"]) or DEFAULT_SOURCE_PAGE
    if "lead_tag" in updates:
        deal.lead_tag = _clean_opt_str(updates["lead_tag"])
    if "is_student" in updates and updates["is_student"] is not None:
        deal.is_student = bool(updates["is_student"])

    deal.is_manually_edited = True
    deal.edited_by = actor
    deal.edited_at = now_vn

    # Đồng bộ sang bảng SalesDeal (khớp theo deal_win_id hoặc SĐT cũ/mới)
    match_conds = [SalesDeal.deal_win_id == deal.id]
    if old_phone:
        match_conds.append(SalesDeal.sdt == old_phone)
    if deal.phone_number and deal.phone_number != old_phone:
        match_conds.append(SalesDeal.sdt == deal.phone_number)
    linked_sales = db.query(SalesDeal).filter(
        or_(*match_conds),
        or_(SalesDeal.is_deleted == False, SalesDeal.is_deleted.is_(None)),
    ).all()
    if linked_sales:
        from backend.deal_entry import resolve_canonical_zalo_cs
        zalo_cs_val = resolve_canonical_zalo_cs(deal.page_id) if deal.page_id else ""
        nv_cs_val = "" if not deal.care_by or deal.care_by == "Chưa phân công" else deal.care_by
        for sd in linked_sales:
            if sd.deal_win_id is None:
                sd.deal_win_id = deal.id
            if deal.full_name:
                sd.ho_ten = deal.full_name
            if deal.phone_number:
                sd.sdt = deal.phone_number
            sd.email = deal.email
            sd.nam_sinh = deal.birth_year
            sd.dia_chi = deal.address
            sd.linh_vuc = deal.industry
            sd.chuc_vu = deal.job_title
            sd.ky_vong = deal.expectation
            sd.nv_cs = nv_cs_val
            sd.zalo_cs = zalo_cs_val
            sd.nguon = deal.source_page or DEFAULT_SOURCE_PAGE
            sd.is_student = bool(deal.is_student)
            sd.lead_tag = deal.lead_tag
            sd.nguoi_sua = actor
            sd.sua_luc = now_vn

    db.commit()
    db.refresh(deal)

    with _DEAL_CACHE_LOCK:
        _DEAL_CACHE.clear()
    invalidate_deal_entry_cache()

    if linked_sales:
        from backend.deal_entry import get_cached_deals, _sync_phones_to_google_sheet_async
        affected_phones = {sd.sdt for sd in linked_sales if sd.sdt}
        if affected_phones:
            _sync_phones_to_google_sheet_async(db, get_cached_deals(db), affected_phones, action="upsert_phone")

    item = DealWinItem.from_orm(deal)
    item.source_page = item.source_page or DEFAULT_SOURCE_PAGE
    return item




