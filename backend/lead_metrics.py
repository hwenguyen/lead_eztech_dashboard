"""Logic phân loại Lead dùng chung cho summary / trend / list.

Định nghĩa theo kỳ [start, end] (giờ Việt Nam):
- Lead Mới: first_created_at nằm trong kỳ.
- Lead Contact Lại: tạo TRƯỚC kỳ và có tin nhắn (khách hoặc nhân viên) trong kỳ.
- Tổng Lead: Mới + Contact Lại (hai nhóm không trùng nhau).
- SĐT thu được trong kỳ: mỗi số chỉ tính 1 lần, vào thời điểm khách gửi số lần đầu (phone_at; không rõ thì
  dùng ngày tạo lead), gộp trùng giữa các page đang chọn. SĐT Mới = số thu từ lead tạo trong kỳ,
  SĐT Contact Lại = số thu từ lead cũ.
- Phạm vi page: không chọn page → mọi page TRỪ page Zalo (kênh chăm sóc sau khi đã có SĐT, không phải nguồn lead).
Hội thoại chưa phân nhân viên được tính cho "Chưa phân công". Mọi cờ được gộp theo LEAD (không theo từng hội thoại).
"""
import unicodedata
import time
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional, Dict, List, Set, Tuple, Any

from sqlalchemy import select, or_, and_, case, true
from sqlalchemy.orm import Session

from database.models import DimLead, FactLeadActivity
from etl.utils import VN_TZ, resolve_canonical_page_name, KNOWN_PAGE_NAMES, normalize_phone, zalo_page_keys, parse_pancake_date

PHONE_TAG = "đã add"

# In-memory TTL Cache cho classify_leads:
# - Chặn Cache Stampede (khi frontend gọi đồng thời 4 API summary, trend, leads, employees lúc vừa mở trang)
# - Tăng TTL lên 15 phút (900s) để tiết kiệm tối đa băng thông Network Transfer (Egress) của Neon Postgres
_CACHE_LOCK = threading.RLock()
_CLASSIFY_CACHE: Dict[Tuple[str, str, Optional[str], Optional[str]], Tuple[float, Dict[int, Any]]] = {}
_PERIOD_QUERY_CACHE: Dict[Tuple[str, str, Optional[str]], Tuple[float, List[Any], Set[int]]] = {}
CACHE_TTL = 7200.0  # 2 giờ (được xóa tự động sau mỗi lần ETL)

def get_period_ttl(end_dt: datetime) -> float:
    """Neu ky nam hoan toan trong qua khu (truoc hom nay), cache 24h (86400s) vi so lieu da chot, khong doi.
    Neu ky chua hom nay, cache 2 gio (7200s) de tiet kiem toi da Egress."""
    today_start = datetime.now(VN_TZ).replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
    if end_dt < today_start:
        return 86400.0  # 24 gio
    return CACHE_TTL    # 2 gio


def clear_metrics_cache():
    """Xoá cache số liệu phân loại lead."""
    with _CACHE_LOCK:
        _CLASSIFY_CACHE.clear()
        _PERIOD_QUERY_CACHE.clear()



@dataclass
class LeadAgg:
    id: int
    customer_id: str
    name: Optional[str]
    phone_number: Optional[str]
    page_id: str
    first_created_at: Optional[datetime]
    is_new: bool
    has_phone: bool  # Có SĐT (bất kỳ lúc nào): phone_number hoặc tag "Đã add"
    phone_at: Optional[datetime] = None  # Thời điểm khách gửi SĐT lần đầu (None = không rõ)
    phone_event_at: Optional[datetime] = None  # Thời điểm thu SĐT, chỉ có khi số này được TÍNH trong kỳ
    contact_days: Set[str] = field(default_factory=set)  # Các ngày "YYYY-MM-DD" có tin nhắn trong kỳ
    tags: Set[str] = field(default_factory=set)
    tag_timeline: List[dict] = field(default_factory=list)
    employees: Set[str] = field(default_factory=set)
    primary_employee: Optional[str] = None  # NV của hội thoại có tin nhắn gần nhất, dùng cho Pie Chart
    primary_contacted_at: Optional[datetime] = None
    conversation_ids: List[str] = field(default_factory=list)
    post_id: Optional[str] = None
    post_url: Optional[str] = None
    ad_id: Optional[str] = None

    @property
    def is_contacted(self) -> bool:
        return bool(self.contact_days)

    @property
    def is_recontact(self) -> bool:
        # Lead cũ gửi SĐT trong kỳ cũng là có tương tác → luôn có SĐT Contact Lại ≤ Lead Contact Lại
        return not self.is_new and (self.is_contacted or self.phone_event_at is not None)


def normalize_text(s: str) -> str:
    """Chuẩn hoá Unicode (NFC) + lower để so sánh tiếng Việt ổn định."""
    return unicodedata.normalize("NFC", s).strip().lower()


def split_csv(s: Optional[str]) -> List[str]:
    return [x.strip() for x in s.split(",") if x.strip()] if s else []


def _strip_tz(dt: Optional[datetime]) -> Optional[datetime]:
    """Đảm bảo datetime luôn là naive (không timezone) để so sánh nhất quán."""
    if dt is not None and dt.tzinfo is not None:
        return dt.replace(tzinfo=None)
    return dt


def resolve_period(start_date: Optional[datetime], end_date: Optional[datetime]) -> Tuple[datetime, datetime]:
    """Mặc định 30 ngày gần nhất theo giờ VN; start về 00:00:00, end về cuối ngày."""
    if not end_date:
        end_date = datetime.now(VN_TZ).replace(tzinfo=None)
    if not start_date:
        start_date = _strip_tz(end_date) - timedelta(days=30)
    start = _strip_tz(start_date).replace(hour=0, minute=0, second=0, microsecond=0)
    end = _strip_tz(end_date).replace(hour=23, minute=59, second=59, microsecond=999999)
    return start, end


def expand_page_ids(page_id: Optional[str]) -> Tuple[str, Optional[Set[str]]]:
    """Chuẩn hóa bộ lọc 1 hoặc nhiều page (ngăn cách bằng dấu phẩy).
    Trả về (cache_key_đã_sắp_xếp, tập_page_id_mở_rộng | None nếu là source_only hoặc all_with_zalo).
    """
    tokens = split_csv(page_id)
    if not tokens:
        return "source_only", None
    if "__all_with_zalo__" in tokens:
        return "all_with_zalo", None

    possible_pids: Set[str] = set()
    canonical_tokens: Set[str] = set()
    zalo_keys = set(zalo_page_keys())

    for raw in tokens:
        if raw == "__all_zalo__":
            possible_pids.update(zalo_keys)
            canonical_tokens.add("zalo_all")
            continue
        if raw == "__source_only__":
            # Caller handles exclusion if sole sentinel; keep explicit marker
            canonical_tokens.add("source_only")
            continue
        canonical_name = resolve_canonical_page_name(raw, fallback=raw)
        canonical_tokens.add(canonical_name)
        possible_pids.add(raw)
        possible_pids.add(canonical_name)
        for k, v in KNOWN_PAGE_NAMES.items():
            if v == canonical_name or k == raw:
                possible_pids.add(k)
                possible_pids.add(v)

    if canonical_tokens == {"source_only"}:
        return "source_only", None
    cache_key = "|".join(sorted(canonical_tokens))
    return cache_key, possible_pids


def _page_scope(page_id: Optional[str]):
    """Điều kiện lọc theo 1 hoặc nhiều page (ngăn cách bằng dấu phẩy).
    - Không chọn page → mọi page trừ Zalo.
    - '__all_zalo__' → gộp chung toàn bộ các page Zalo chăm sóc.
    - '__all_with_zalo__' → toàn bộ page nguồn + Zalo (vẫn loại bỏ nhóm chat pzl_g_).
    """
    cache_key, possible_pids = expand_page_ids(page_id)
    if cache_key == "source_only":
        return DimLead.page_id.notin_(sorted(zalo_page_keys()))
    if cache_key == "all_with_zalo":
        return true()
    return DimLead.page_id.in_(sorted(possible_pids or set()))


def _phone_owner_ids(db: Session, start: datetime, end: datetime, scope) -> Set[int]:
    """ID các lead là "chủ" của một SĐT thu được trong kỳ.

    Mỗi số chỉ tính cho lead có thời điểm thu sớm nhất trong phạm vi page (xét mọi thời gian, không phụ thuộc
    lọc nhân viên) → số đã có từ kỳ trước hoặc trùng với lead khác không bị đếm lại.
    Loại bỏ hoàn toàn các nhóm chat Zalo (pzl_g_).
    """
    obtained_in_period = or_(
        DimLead.phone_at.between(start, end),
        and_(DimLead.phone_at.is_(None), DimLead.first_created_at.between(start, end)),
    )
    period_phones = select(DimLead.phone_number).join(
        FactLeadActivity, DimLead.id == FactLeadActivity.lead_id
    ).where(
        DimLead.phone_number.isnot(None),
        DimLead.phone_number != "",
        obtained_in_period,
        scope,
        ~FactLeadActivity.conversation_id.like("pzl_g_%"),
    ).correlate(None)
    rows = db.query(
        DimLead.id, DimLead.phone_number, DimLead.phone_at, DimLead.first_created_at
    ).filter(
        DimLead.phone_number.in_(period_phones),
        scope,
    ).all()

    first_seen: Dict[str, Tuple[datetime, int]] = {}
    for lid, phone, phone_at, created_at in rows:
        obtained_at = _strip_tz(phone_at or created_at)
        if not obtained_at:
            continue
        key = normalize_phone(phone) or phone
        if key not in first_seen or (obtained_at, lid) < first_seen[key]:
            first_seen[key] = (obtained_at, lid)
    return {lid for obtained_at, lid in first_seen.values() if start <= obtained_at <= end}


def classify_leads(
    db: Session,
    start: datetime,
    end: datetime,
    page_id: Optional[str] = None,
    employee: Optional[str] = None,
    bypass_cache: bool = False,
) -> Dict[int, LeadAgg]:
    """Trả về các lead thuộc Tổng Lead (Mới hoặc Contact Lại) trong kỳ, key = lead id.
    Bỏ qua hoàn toàn các nhóm chat Zalo (tiền tố pzl_g_)."""
    start_day, end_day = start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")
    start_str, end_str = start.strftime("%Y-%m-%d %H:%M:%S"), end.strftime("%Y-%m-%d %H:%M:%S")
    page_key, _ = expand_page_ids(page_id)
    emp_key = employee.strip() if employee else None
    cache_key = (start_str, end_str, page_key, emp_key)
    period_key = (start_str, end_str, page_key)

    # Giữ lock xuyên suốt để chặn Cache Stampede khi 4 request từ frontend gọi tới cùng lúc
    effective_ttl = get_period_ttl(end)
    with _CACHE_LOCK:
        now = time.time()
        if not bypass_cache and cache_key in _CLASSIFY_CACHE:
            cached_time, cached_data = _CLASSIFY_CACHE[cache_key]
            if now - cached_time < effective_ttl:
                return cached_data

        # Kiểm tra cache dữ liệu thô theo kỳ + page (dùng chung cho mọi bộ lọc nhân viên)
        raw_rows = None
        owner_ids = None
        if not bypass_cache and period_key in _PERIOD_QUERY_CACHE:
            p_time, p_rows, p_owners = _PERIOD_QUERY_CACHE[period_key]
            if now - p_time < effective_ttl:
                raw_rows = p_rows
                owner_ids = p_owners

        if raw_rows is None or owner_ids is None:
            scope = _page_scope(page_id)

            # Prefilter theo LEAD: chỉ lấy lead tạo trong kỳ, gửi SĐT trong kỳ, hoặc có hội thoại nhắn tin từ start trở đi.
            # Lấy mọi hội thoại của các lead đó để không mất tag "Đã add" nằm ở hội thoại cũ.
            # Loại bỏ hội thoại nhóm chat (pzl_g_).
            active_lead_ids = select(FactLeadActivity.lead_id).where(
                ~FactLeadActivity.conversation_id.like("pzl_g_%"),
                or_(
                    FactLeadActivity.contacted_at >= start,
                    and_(FactLeadActivity.contacted_at.is_(None), FactLeadActivity.contacted_dates.isnot(None)),
                )
            )
            query = db.query(
                DimLead.id,
                DimLead.customer_id,
                DimLead.name,
                DimLead.phone_number,
                DimLead.phone_at,
                DimLead.page_id,
                DimLead.first_created_at,
                DimLead.post_id.label("dim_post_id"),
                DimLead.post_url.label("dim_post_url"),
                DimLead.ad_id.label("dim_ad_id"),
                FactLeadActivity.conversation_id,
                FactLeadActivity.status_tag,
                FactLeadActivity.assigned_users,
                FactLeadActivity.contacted_dates,
                FactLeadActivity.contacted_at,
                FactLeadActivity.post_id.label("fact_post_id"),
                FactLeadActivity.post_url.label("fact_post_url"),
                FactLeadActivity.ad_id.label("fact_ad_id"),
                case(
                    (
                        and_(
                            DimLead.phone_at.is_(None),
                            or_(
                                FactLeadActivity.status_tag.ilike("%đã add%"),
                                FactLeadActivity.status_tag.ilike("%da add%"),
                            ),
                        ),
                        FactLeadActivity.tag_timeline,
                    ),
                    else_=None,
                ).label("tag_timeline"),
            ).join(FactLeadActivity, DimLead.id == FactLeadActivity.lead_id).filter(
                scope,
                ~FactLeadActivity.conversation_id.like("pzl_g_%"),
                or_(
                    DimLead.first_created_at.between(start, end),
                    DimLead.phone_at.between(start, end),
                    DimLead.id.in_(active_lead_ids),
                ),
            )
            raw_rows = query.all()
            owner_ids = _phone_owner_ids(db, start, end, scope)

            now = time.time()
            if len(_PERIOD_QUERY_CACHE) > 20:
                expired_p = [k for k, (t, _, _) in _PERIOD_QUERY_CACHE.items() if now - t > CACHE_TTL]
                for k in expired_p:
                    _PERIOD_QUERY_CACHE.pop(k, None)
            _PERIOD_QUERY_CACHE[period_key] = (now, raw_rows, owner_ids)

        employee_key = normalize_text(employee) if employee else None
        leads: Dict[int, LeadAgg] = {}

        for (lid, customer_id, name, phone_number, phone_at, pg_id, first_created_at, dim_post_id, dim_post_url, dim_ad_id,
             conversation_id, status_tag, assigned_users, contacted_dates, contacted_at, fact_post_id, fact_post_url, fact_ad_id, tag_timeline) in raw_rows:
            if conversation_id and conversation_id.startswith("pzl_g_"):
                continue
            emps = split_csv(assigned_users)
            if not emps:
                emps = ["Chưa phân công"]

            if employee_key:
                emps = [e for e in emps if normalize_text(e) == employee_key]
                # Nếu đang lọc theo 1 nhân viên cụ thể mà hội thoại không thuộc NV này thì bỏ qua
                if not emps:
                    continue

            agg = leads.get(lid)
            p_id = fact_post_id or dim_post_id
            p_url = fact_post_url or dim_post_url
            merged_aids = []
            for raw_aid in (fact_ad_id, dim_ad_id):
                for a in split_csv(raw_aid):
                    if a not in merged_aids:
                        merged_aids.append(a)
            c_ad_id = ", ".join(merged_aids) if merged_aids else None
            if agg is None:
                created_at = _strip_tz(first_created_at)
                canonical_pg = resolve_canonical_page_name(pg_id, fallback=pg_id)
                agg = leads[lid] = LeadAgg(
                    id=lid,
                    customer_id=customer_id,
                    name=name,
                    phone_number=phone_number,
                    page_id=canonical_pg,
                    first_created_at=created_at,
                    is_new=bool(created_at and start <= created_at <= end),
                    has_phone=bool(phone_number),
                    phone_at=_strip_tz(phone_at),
                    post_id=p_id,
                    post_url=p_url,
                    ad_id=c_ad_id,
                )
            else:
                if p_id and not agg.post_id:
                    agg.post_id = p_id
                if p_url and not agg.post_url:
                    agg.post_url = p_url
                if c_ad_id:
                    cur_aids = split_csv(agg.ad_id)
                    for a in split_csv(c_ad_id):
                        if a not in cur_aids:
                            cur_aids.append(a)
                    agg.ad_id = ", ".join(cur_aids) if cur_aids else None

            agg.conversation_ids.append(conversation_id)
            agg.employees.update(emps)
            if status_tag:
                agg.tags.update(split_csv(status_tag))
                if PHONE_TAG in normalize_text(status_tag):
                    agg.has_phone = True
            if tag_timeline and isinstance(tag_timeline, list):
                for t_item in tag_timeline:
                    if t_item not in agg.tag_timeline:
                        agg.tag_timeline.append(t_item)
            # contacted_dates là chuỗi "YYYY-MM-DD,..." nên so sánh chuỗi là đủ
            agg.contact_days.update(d for d in split_csv(contacted_dates) if start_day <= d <= end_day)
            if contacted_at and start <= contacted_at <= end:
                agg.contact_days.add(contacted_at.strftime("%Y-%m-%d"))

            if agg.primary_employee is None or (
                contacted_at and (agg.primary_contacted_at is None or contacted_at > agg.primary_contacted_at)
            ):
                agg.primary_employee = emps[0]
                agg.primary_contacted_at = contacted_at

        # SĐT thu được trong kỳ: thời điểm thu nằm trong kỳ và lead là chủ của số đó
        for agg in leads.values():
            # Mốc 1: Khách nhắn số (agg.phone_at)
            obtained_at = agg.phone_at
            
            # Mốc 2: Nếu không có mốc 1, lấy thời gian gắn tag "Đã add" (từ tag_timeline)
            if not obtained_at and agg.tag_timeline:
                add_times = []
                for t_item in agg.tag_timeline:
                    if isinstance(t_item, dict) and PHONE_TAG in normalize_text(t_item.get('tag', '')):
                        if t_item.get('action') == 'add':
                            dt = parse_pancake_date(t_item.get('tagged_at'))
                            if dt:
                                add_times.append(dt)
                if add_times:
                    obtained_at = min(add_times)

            # Mốc 3: Dự phòng ngày tạo lead
            if not obtained_at:
                obtained_at = agg.first_created_at

            if not agg.has_phone or not obtained_at or not (start <= obtained_at <= end):
                continue
            # Lead chỉ có tag "Đã add" (không có số) thì không gộp trùng được → tính theo ngày gắn tag / tạo lead
            if not agg.phone_number or agg.id in owner_ids:
                agg.phone_event_at = obtained_at

        result = {lid: agg for lid, agg in leads.items() if agg.is_new or agg.is_recontact}

        # Lưu vào Cache và dọn dẹp các cache quá hạn
        now = time.time()
        if len(_CLASSIFY_CACHE) > 50:
            expired = [k for k, (t, _) in _CLASSIFY_CACHE.items() if now - t > CACHE_TTL]
            for k in expired:
                _CLASSIFY_CACHE.pop(k, None)
        _CLASSIFY_CACHE[cache_key] = (now, result)

        return result


def compute_channel_lead_kpis(
    db: Session,
    start: datetime,
    end: datetime,
    page_names: List[str],
    current_leads: Dict[int, LeadAgg],
) -> Dict[str, Any]:
    """Tính chỉ số SĐT mới/contact lại và so sánh kỳ trước liền kề cho 1 kênh (Facebook / TikTok)."""
    new_phone_leads = sum(1 for l in current_leads.values() if l.is_new and l.has_phone)
    recontact_phone_leads = sum(1 for l in current_leads.values() if not l.is_new and l.has_phone)

    span_days = max(1, (end.date() - start.date()).days + 1)
    prev_end = (start - timedelta(days=1)).replace(hour=23, minute=59, second=59, microsecond=999999)
    prev_start = (start - timedelta(days=span_days)).replace(hour=0, minute=0, second=0, microsecond=0)

    prev_leads: Dict[int, LeadAgg] = {}
    for p_name in page_names:
        if p_name:
            prev_leads.update(classify_leads(db, prev_start, prev_end, page_id=p_name))

    prev_new = sum(1 for l in prev_leads.values() if l.is_new)
    prev_recontact = sum(1 for l in prev_leads.values() if not l.is_new)
    prev_new_phone = sum(1 for l in prev_leads.values() if l.is_new and l.has_phone)
    prev_recontact_phone = sum(1 for l in prev_leads.values() if not l.is_new and l.has_phone)

    return {
        "new_phone_leads": new_phone_leads,
        "recontact_phone_leads": recontact_phone_leads,
        "previous_period": {
            "start_date": prev_start.strftime("%Y-%m-%d"),
            "end_date": prev_end.strftime("%Y-%m-%d"),
            "total_leads": prev_new + prev_recontact,
            "new_leads": prev_new,
            "recontact_leads": prev_recontact,
            "phone_leads": prev_new_phone + prev_recontact_phone,
            "new_phone_leads": prev_new_phone,
            "recontact_phone_leads": prev_recontact_phone,
        },
    }


# Tag phân loại lead (khớp chính xác sau normalize NFC + lowercase):
# gom tên tag khác nhau theo từng page FB/TikTok/Zalo; tag còn lại (gồm tag tên NV) -> "Other".
TAG_CATEGORIES = {
    "Lead Other": ("Lead Other", "Support Other", "HV Khác", "Tiktok HV Other"),
    "Đào tạo": (
        "Đào tạo",
        "HV TCKT",
        "Tiktok HV TCKT",
        "TikTok TCKT",
        "Tiktok SV TCKT",
        "HV Sinh viên",
        "Khoá học",
        "Khóa học",
        "Academy",
    ),
    "B2C": ("B2C",),
}
TAG_CATEGORY_PRIORITY = ("Đào tạo", "B2C", "Lead Other")
LEAD_TAG_BUCKETS = ("Lead Other", "Đào tạo", "B2C", "Other")


def _tag_key(tag: str) -> str:
    return " ".join(normalize_text(tag).split())


TAG_TO_CATEGORY = {_tag_key(tag): label for label, tags in TAG_CATEGORIES.items() for tag in tags}
TAG_CANONICAL_LABEL = {_tag_key(tag): tag for tags in TAG_CATEGORIES.values() for tag in tags}
TAG_ORDER_INDEX = {
    label: {_tag_key(tag): idx for idx, tag in enumerate(tags)}
    for label, tags in TAG_CATEGORIES.items()
}


def _categorize_tag(tag: str) -> Optional[str]:
    return TAG_TO_CATEGORY.get(_tag_key(tag))


def resolve_lead_representative_tag(
    lead: Any,
    chosen_cat: str,
    staff_name_keys: Optional[Set[str]] = None,
) -> str:
    """Trả về ĐÚNG 1 tag đại diện cho mỗi lead trong nhóm `chosen_cat` (tổng các tag con == tổng lead nhóm).
    - Với nhóm thuộc TAG_CATEGORIES (Lead Other / Đào tạo / B2C): CHỈ xét tag thuộc đúng nhóm đó,
      bỏ qua hoàn toàn tag tên nhân viên, Đã add, hay tag nhóm khác.
    - Với nhóm Other: chọn 1 tag duy nhất (ưu tiên tag chủ đề khác Đã add / tên NV), gộp hoa/thường.
    """
    raw_tags = [str(t).strip() for t in (getattr(lead, "tags", None) or []) if str(t).strip()]
    if not raw_tags:
        return "Chưa gắn tag"

    # Ánh xạ tag_key -> nhãn hiển thị (ưu tiên nhãn chuẩn trong TAG_CANONICAL_LABEL)
    key_to_label: Dict[str, str] = {}
    for t in raw_tags:
        k = _tag_key(t)
        if not k:
            continue
        if k in TAG_CANONICAL_LABEL:
            key_to_label[k] = TAG_CANONICAL_LABEL[k]
        elif k == PHONE_TAG:
            key_to_label[k] = "Đã add"
        elif k not in key_to_label:
            key_to_label[k] = t

    timeline = getattr(lead, "tag_timeline", None) or []

    def _pick_latest_from_keys(candidate_keys: Set[str]) -> Optional[str]:
        latest_key = None
        latest_time = None
        for item in timeline:
            if not isinstance(item, dict):
                continue
            k = _tag_key(str(item.get("tag") or ""))
            if k in candidate_keys:
                t_str = item.get("tagged_at")
                if t_str and (latest_time is None or t_str > latest_time):
                    latest_time = t_str
                    latest_key = k
        return latest_key

    # 1. Nhóm chuẩn (Lead Other / Đào tạo / B2C): chỉ lấy đúng tag thuộc nhóm đó
    if chosen_cat in TAG_CATEGORIES:
        cat_keys = {k for k in key_to_label if TAG_TO_CATEGORY.get(k) == chosen_cat}
        if not cat_keys:
            return chosen_cat
        if len(cat_keys) == 1:
            return key_to_label[next(iter(cat_keys))]
        latest_k = _pick_latest_from_keys(cat_keys)
        if latest_k:
            return key_to_label[latest_k]
        order_map = TAG_ORDER_INDEX.get(chosen_cat, {})
        best_k = min(cat_keys, key=lambda k: order_map.get(k, 999))
        return key_to_label[best_k]

    # 2. Nhóm Other: mỗi lead chọn đúng 1 tag đại diện (ưu tiên tag chủ đề trước Đã add & tên nhân viên)
    all_keys = set(key_to_label.keys())
    if len(all_keys) == 1:
        return key_to_label[next(iter(all_keys))]

    emp_keys = staff_name_keys or set()
    lead_emp_tokens: Set[str] = set()
    for emp in (getattr(lead, "employees", None) or []):
        en = _tag_key(str(emp))
        if en:
            lead_emp_tokens.add(en)
            parts = en.split()
            if parts:
                lead_emp_tokens.add(parts[-1])

    def _is_aux_tag(k: str) -> bool:
        if k == PHONE_TAG or k in emp_keys or k in lead_emp_tokens:
            return True
        return False

    primary_keys = {k for k in all_keys if not _is_aux_tag(k)}
    pool = primary_keys if primary_keys else all_keys
    latest_k = _pick_latest_from_keys(pool)
    if latest_k:
        return key_to_label[latest_k]
    # Nếu vẫn còn nhiều tag, ưu tiên tag khác Đã add trước
    non_phone = [k for k in pool if k != PHONE_TAG]
    chosen_k = sorted(non_phone if non_phone else list(pool))[0]
    return key_to_label[chosen_k]


def resolve_lead_tag_category(lead: Any) -> str:
    """Phân loại 1 lead vào Lead Other / Đào tạo / B2C / Other (bỏ qua tag tên nhân viên)."""
    cats = {_categorize_tag(t) for t in lead.tags} - {None}
    if not cats:
        return "Other"
    if len(cats) == 1:
        return next(iter(cats))
    latest_cat = None
    latest_time = None
    for item in lead.tag_timeline or []:
        if not isinstance(item, dict):
            continue
        cat = _categorize_tag(item.get("tag", ""))
        if cat in cats:
            t_str = item.get("tagged_at")
            if t_str and (latest_time is None or t_str > latest_time):
                latest_time = t_str
                latest_cat = cat
    if latest_cat:
        return latest_cat
    for cat in TAG_CATEGORY_PRIORITY:
        if cat in cats:
            return cat
    return "Other"
