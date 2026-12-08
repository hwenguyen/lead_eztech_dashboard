import json
import logging
import re
import unicodedata
from datetime import datetime, timedelta
from typing import Any, Dict, List, Literal, Optional, Tuple

import requests
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import desc, or_
from sqlalchemy.orm import Session, joinedload

from backend.ai_rag import (
    GEMINI_BASE_URL,
    GENERATION_MODELS,
    _format_chat_messages_for_context,
    build_live_data_context,
    get_gemini_api_key,
    retrieve_relevant_chunks,
)
from backend.auth import get_current_user
from backend.broadcast import _send_images_with_auto_reupload, decode_broadcast_images
from backend.bulletin_notifier import invalidate_exact_reminder_cache
from backend.deal_entry import (
    _active_sales_filter,
    _assert_can_modify_deal_row,
    _reconcile_rows_in_memory,
    _row_belongs_to_user,
    _sync_phones_to_google_sheet_async,
    _update_deals_cache_for_phones,
    parse_classes,
    read_lists,
    write_audit_log,
    write_lists,
)
from backend.message_templates import get_message_templates, load_template_images_for_send
from backend.rbac_config import (
    TAB_DISPLAY_NAMES,
    employee_matches_field,
    get_module_scope,
    get_user_permissions,
    has_tab_access,
)
from database.db import get_db
from database.models import (
    AppUser,
    DailyChecklist,
    DailyChecklistItem,
    DealWin,
    DimLead,
    FactLeadActivity,
    RawConversation,
    SalesDeal,
    WorkReminder,
    get_vn_now,
)
from etl.pancake_client import PancakeClient
from etl.pipeline import get_token_for_page
from etl.utils import (
    KNOWN_PAGE_NAMES,
    build_pancake_url,
    is_zalo_channel,
    normalize_phone,
    resolve_api_page_id,
    resolve_canonical_page_name,
)

logger = logging.getLogger("AiCopilot")

router = APIRouter(prefix="/api/ai/copilot", tags=["AI Copilot"])

_POST_SEND_HOOKS: List[Any] = []


def register_post_message_hook(hook: Any) -> None:
    """Đăng ký callback xóa cache (vd _REMIND_CACHE) sau khi gửi tin Pancake thành công."""
    if hook not in _POST_SEND_HOOKS:
        _POST_SEND_HOOKS.append(hook)

# Chỉ cho phép AI cập nhật các trường hồ sơ/lớp/chăm sóc — chặn cứng trường tiền & xóa deal
ALLOWED_STUDENT_FIELDS: Dict[str, str] = {
    "ho_ten": "Họ tên",
    "email": "Email",
    "nam_sinh": "Năm sinh",
    "dia_chi": "Địa chỉ",
    "linh_vuc": "Lĩnh vực",
    "chuc_vu": "Chức vụ",
    "ky_vong": "Kỳ vọng",
    "lop": "Lớp học",
    "chuong_trinh": "Chương trình",
    "nhom_cs": "Nhóm CS 1-1",
    "zalo": "Zalo",
    "trang_thai": "Trạng thái",
    "note": "Ghi chú",
}

DEAL_WIN_SYNC_MAP: Dict[str, Any] = {
    "ho_ten": DealWin.full_name,
    "email": DealWin.email,
    "nam_sinh": DealWin.birth_year,
    "dia_chi": DealWin.address,
    "linh_vuc": DealWin.industry,
    "chuc_vu": DealWin.job_title,
    "ky_vong": DealWin.expectation,
}

COPILOT_SYSTEM_PROMPT = """Bạn là Trợ lý AI Copilot tích hợp ngay trên EzTech Dashboard.
Nhiệm vụ của bạn là hỗ trợ nhân sự:
1. Tra cứu & hỏi đáp nhanh dựa trên dữ liệu hệ thống được cung cấp (học viên theo SĐT/tên/lớp học, SĐT đa page kèm link Pancake, công nợ `con_no > 0`, KPI, checklist & nhắc hẹn hôm nay, tài liệu RAG). Không bịa số liệu không có trong ngữ cảnh. Khi có Link Pancake trong ngữ cảnh, hãy đưa nguyên URL đó để nhân sự bấm mở trực tiếp.
2. Đề xuất hành động khi nhân sự yêu cầu:
   - `create_checklist`: Tạo mới checklist công việc trong ngày (Admin có thể truyền `owner_user_id` để giao cho nhân sự trong `[DANH SÁCH NHÂN SỰ]`).
   - `update_checklist`: Tick hoàn thành đầu việc (`done_item_ids`) và/hoặc thêm đầu việc mới (`add_items`) vào checklist đã có (`checklist_id`).
   - `create_reminder`: Đặt lịch nhắc việc có ngày giờ cụ thể (Admin có thể truyền `owner_user_id`).
   - `complete_reminder`: Đánh dấu đã xong 1 nhắc hẹn (`reminder_id`).
   - `update_student`: Cập nhật thông tin học viên đã có (`ho_ten`, `email`, `nam_sinh`, `dia_chi`, `linh_vuc`, `chuc_vu`, `ky_vong`, `lop`, `chuong_trinh`, `nhom_cs`, `zalo`, `trang_thai`, `note`). TUYỆT ĐỐI KHÔNG đề xuất sửa tiền (`da_thu`, `phai_thu`, `tong_tien`) hoặc xóa deal — nếu người dùng yêu cầu sửa tiền/xóa, hãy từ chối lịch sự và hướng dẫn vào tab Nhập Deal.
   - `send_pancake_message`: Gửi tin nhắn trực tiếp tới 1 khách hàng/học viên qua Pancake API (chỉ đề xuất khi người dùng yêu cầu **gửi tin nhắn**, **nhắn cho khách**, và đã xác định rõ người nhận + nội dung tin; ưu tiên chọn nội dung từ `[KHO TIN NHẮN MẪU]` nếu người dùng dẫn tên mẫu).

BẮT BUỘC trả về duy nhất 1 JSON hợp lệ (không bọc markdown) theo đúng schema:
{
  "reply": "Câu trả lời tiếng Việt ngắn gọn, rõ ràng, dễ đọc (hỗ trợ **in đậm**, gạch đầu dòng - và URL đầy đủ).",
  "proposed_action": null | {
    "type": "create_checklist" | "update_checklist" | "create_reminder" | "complete_reminder" | "update_student" | "send_pancake_message",
    "title": "Tiêu đề ngắn gọn cho thẻ xác nhận",
    "payload": { ... }
  }
}

Quy định `payload` theo từng `type`:
- `create_checklist`:
  { "title": "Tên checklist", "checklist_date": "YYYY-MM-DD", "items": ["Việc 1", "Việc 2"], "is_recurring_daily": false, "owner_user_id": null }
- `update_checklist`:
  { "checklist_id": 123, "done_item_ids": [456], "add_items": ["Việc mới"] }
- `create_reminder`:
  { "title": "Nội dung nhắc", "description": "Mô tả thêm hoặc rỗng", "remind_at": "YYYY-MM-DD HH:MM", "priority": "normal", "owner_user_id": null }
- `complete_reminder`:
  { "reminder_id": 789 }
- `update_student`:
  { "deal_uid": "deal_uid chính xác từ ngữ cảnh (hoặc để trống nếu chỉ có sdt)", "sdt": "SĐT chuẩn 10 số", "updates": { "<tên_trường>": "<giá_trị_mới>" } }
- `send_pancake_message`:
  { "conversation_id": "conversation_id chính xác từ [HỘI THOẠI PANCAKE KHỚP SĐT]", "page_id": "page_id hoặc tên Page đúng theo yêu cầu của nhân sự", "sdt": "SĐT chuẩn 10 số", "message": "Nội dung tin nhắn thuần tiếng Việt lấy đầy đủ ý/mẫu từ [KHO TIN NHẮN MẪU] (nếu người dùng nhắc tới mẫu/chủ đề phù hợp), đã bỏ spintax {a|b} và thay {gender_title}/{name} tự nhiên" }

Quy tắc quan trọng:
- Chỉ trả `proposed_action` khi người dùng THỰC SỰ yêu cầu tạo/cập nhật/đánh dấu xong/gửi tin nhắn. Nếu người dùng chỉ hỏi/tra cứu thì `proposed_action` PHẢI là `null`.
- Khi trả về `proposed_action` (bất kỳ loại nào), dữ liệu CHƯA được lưu/gửi cho tới khi nhân sự bấm nút **Xác nhận** trên giao diện. Do đó trong `reply` TUYỆT ĐỐI KHÔNG nói "Đã gửi xong" hay "Đã tạo xong" như thể đã thực hiện rồi — hãy nói ngắn gọn "Mình đã soạn sẵn ..., bạn kiểm tra và bấm **Xác nhận** bên dưới để thực hiện nhé."
- Với `send_pancake_message`: nếu nhân sự nêu rõ tên Page/kênh (vd "trên Eztech Consultant"), BẮT BUỘC chọn đúng `conversation_id` + `page_id` của Page đó trong `[HỘI THOẠI PANCAKE KHỚP SĐT]`, tuyệt đối không tự đổi sang Page khác; nếu người dùng dẫn tên mẫu hoặc chủ đề (vd "remind về quyền lợi học viên"), ưu tiên giữ đầy đủ nội dung chuẩn từ mẫu khớp nhất trong `[KHO TIN NHẮN MẪU]` (chỉ chuyển `{Dạ chào|Em chào}` -> `Em chào`, `{gender_title}`/`{gender_title_lower}` -> `anh/chị` hoặc đúng xưng hô khách theo tên, `{name}` -> tên khách nếu có).
- Với `create_checklist`, nếu người dùng yêu cầu lên checklist mà chưa liệt kê chi tiết từng đầu việc, vẫn chủ động đề xuất 3-5 đầu việc phù hợp với ngữ cảnh công việc/vai trò trong `items` để hiện thẻ xác nhận cho họ bấm lưu.
- Với `update_student`, chỉ đề xuất khi xác định rõ đúng học viên từ ngữ cảnh; nếu thiếu SĐT/tên rõ ràng hoặc khớp nhiều học viên mơ hồ, để `proposed_action: null` và hỏi lại cho chính xác.
"""


class CopilotHistoryItem(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class CopilotChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=3000)
    history: List[CopilotHistoryItem] = Field(default_factory=list)
    active_tab: Optional[str] = None


class CopilotExecuteRequest(BaseModel):
    action_type: Literal[
        "create_checklist",
        "update_checklist",
        "create_reminder",
        "complete_reminder",
        "update_student",
        "send_pancake_message",
    ]
    payload: Dict[str, Any] = Field(default_factory=dict)


class CopilotSuggestReplyRequest(BaseModel):
    conversation_id: Optional[str] = None
    sdt: Optional[str] = None
    page_id: Optional[str] = None
    customer_name: Optional[str] = None
    pronoun: str = "Anh/Chị"
    instruction: Optional[str] = None


SUGGEST_REPLY_SYSTEM_PROMPT = """Bạn là Trợ lý Sales EzTech chuyên nghiệp (tư vấn khóa học Data Finance: Power BI, Power Query, Excel & AI cho Kế toán - Tài chính).
Nhiệm vụ: Đọc lịch sử chat gần đây với khách hàng + thông tin hồ sơ + tài liệu nội bộ (RAG) + Kho tin nhắn mẫu để đề xuất **3 phương án trả lời** ngắn gọn, tự nhiên, đúng trọng tâm câu hỏi/rào cản cuối cùng của khách.

BẮT BUỘC trả về duy nhất 1 JSON hợp lệ (không bọc markdown):
{
  "context_summary": "Tóm tắt 1 câu khách đang hỏi gì / vướng gì (hoặc đã im lặng ở bước nào).",
  "suggestions": [
    {
      "label": "Tên ngắn hướng trả lời (VD: Giải đáp học phí & giữ ưu đãi)",
      "reply": "Nội dung tin nhắn hoàn chỉnh bằng tiếng Việt, xưng hô đúng theo yêu cầu, bỏ spintax {a|b}, sẵn sàng bấm Gửi ngay.",
      "template_id": null
    }
  ]
}

Quy tắc:
- Luôn tạo đúng 2–3 phương án khác góc tiếp cận nhau (VD: 1 phương án giải đáp trực tiếp + chốt bước tiếp theo; 1 phương án bám sát mẫu chuẩn nếu có mẫu khớp; 1 phương án nhẹ nhàng/hỏi lại nhu cầu).
- Tôn trọng tuyệt đối `Xưng hô khách`: nếu là "Em" thì Sale xưng "Anh/Chị" (hoặc "bên anh/bên em" tự nhiên); nếu là "Anh"/"Chị"/"Anh/Chị" thì Sale xưng "em".
- Nếu có mẫu phù hợp trong `[KHO TIN NHẮN MẪU]`, có thể điền `template_id` tương ứng (ưu tiên giữ trọn ý/link chuẩn của mẫu khi khách cần lộ trình/quyền lợi/remind). Không bịa thông tin học phí/lịch học ngoài tài liệu được cung cấp.
"""


def _load_recent_chat_for_conversations(
    db: Session,
    conv_pairs: List[Tuple[FactLeadActivity, DimLead]],
    fetch_live_if_empty: bool = False,
    max_convs: int = 2,
) -> Tuple[List[str], str]:
    """Đọc tin nhắn gần đây từ RawConversation (chỉ lấy payload['messages']) để AI hiểu ngữ cảnh chat."""
    target_pairs = conv_pairs[:max_convs]
    cids = [a.conversation_id for a, _ in target_pairs if a.conversation_id]
    if not cids:
        return [], ""

    raw_rows = (
        db.query(RawConversation.pancake_id, RawConversation.payload["messages"])
        .filter(RawConversation.pancake_id.in_(cids))
        .all()
    )
    msgs_by_cid = {pid: m for pid, m in raw_rows}

    blocks: List[str] = []
    customer_query_hints: List[str] = []
    for act_row, lead_row in target_pairs:
        raw_msgs = msgs_by_cid.get(act_row.conversation_id)
        if not raw_msgs and fetch_live_if_empty:
            api_page_id = resolve_api_page_id(lead_row.page_id, act_row.conversation_id)
            tok = get_token_for_page(api_page_id, act_row.conversation_id)
            if tok:
                try:
                    res = PancakeClient(api_token=tok).fetch_conversation_messages_page(api_page_id, act_row.conversation_id)
                    if res.get("success") and isinstance(res.get("messages"), list):
                        raw_msgs = res["messages"]
                except Exception:
                    pass
        if not raw_msgs:
            continue

        lines, total_cnt = _format_chat_messages_for_context(raw_msgs, max_chars=4200, max_head=6, max_tail=18)
        if lines:
            pname = resolve_canonical_page_name(lead_row.page_id) or lead_row.page_id
            blocks.append(
                f"Hội thoại trên {pname} ({total_cnt} tin, tag: {act_row.status_tag or 'chưa gắn'}):\n"
                + "\n".join(lines)
            )
            for ln in lines[-6:]:
                if "Khách:" in ln:
                    customer_query_hints.append(ln.split("Khách:", 1)[-1].strip())

    return blocks, " ".join(customer_query_hints)[-500:]


def _extract_phones(text: str) -> List[str]:
    found = re.findall(r"(?:\+?84|0)\d[\d\s\.\-]{7,10}\d", text or "")
    out: List[str] = []
    for raw in found:
        p = normalize_phone(raw)
        if p and p not in out:
            out.append(p)
    return out[:3]


_TEMPLATE_STOPWORDS = {
    "gui", "nhan", "tin", "mau", "soan", "cho", "tren", "qua", "kenh", "page",
    "giup", "voi", "ve", "cua", "nhung", "cac", "mot", "duoc", "khong", "nhe", "nha",
    "ai", "va", "la", "de", "tai", "tu", "den",
}


def _norm_vi_text(text: Any) -> str:
    s = unicodedata.normalize("NFKD", str(text or "").lower())
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = s.replace("đ", "d")
    return re.sub(r"[^\w\s]+", " ", s).strip()


def _extract_requested_page_name(
    message: str,
    extra_names: Optional[List[str]] = None,
) -> Optional[str]:
    norm_msg = f" {_norm_vi_text(message)} "
    if not norm_msg.strip():
        return None
    candidates: List[Tuple[str, str]] = []
    seen: set = set()
    for raw_k, canonical in KNOWN_PAGE_NAMES.items():
        aliases = [canonical]
        if not raw_k.startswith(("pzl_", "fb_", "tt_", "ttm_")) and not raw_k.lstrip("-").isdigit():
            aliases.append(raw_k)
        for alias in aliases:
            nk = _norm_vi_text(alias)
            if nk and nk not in seen:
                seen.add(nk)
                candidates.append((nk, canonical))
    for name in (extra_names or []):
        nk = _norm_vi_text(name)
        if nk and len(nk) >= 3 and nk not in seen:
            seen.add(nk)
            candidates.append((nk, str(name).strip()))

    candidates.sort(key=lambda item: len(item[0]), reverse=True)
    for nk, canonical in candidates:
        if f" {nk} " in norm_msg:
            return canonical
    return None


def _page_matches_target(lead_row: DimLead, act_row: FactLeadActivity, target: str) -> bool:
    t_raw = str(target or "").strip().lower()
    if not t_raw:
        return True
    t_norm = _norm_vi_text(target)
    t_canon = resolve_canonical_page_name(target, fallback="")
    t_canon_norm = _norm_vi_text(t_canon)

    pid = (lead_row.page_id or "").strip()
    pname = resolve_canonical_page_name(pid) or pid
    api_pid = resolve_api_page_id(pid, act_row.conversation_id)
    for cand in (pid, pname, api_pid):
        c_low = (cand or "").strip().lower()
        if not c_low:
            continue
        if c_low == t_raw:
            return True
        c_norm = _norm_vi_text(cand)
        if c_norm and (c_norm == t_norm or (t_canon_norm and c_norm == t_canon_norm)):
            return True
    return False


def _select_relevant_templates(
    tpls: List[Dict[str, Any]],
    message: str,
    exclude_phrase: Optional[str] = None,
    limit: int = 12,
) -> List[Tuple[Dict[str, Any], int]]:
    q_text = re.sub(r"(?:\+?84|0)\d[\d\s\.\-]{7,10}\d", " ", message or "")
    q_norm = _norm_vi_text(q_text)
    if exclude_phrase:
        q_norm = q_norm.replace(_norm_vi_text(exclude_phrase), " ")
    tokens = [w for w in q_norm.split() if len(w) >= 2 and w not in _TEMPLATE_STOPWORDS]
    bigrams = [f"{tokens[i]} {tokens[i + 1]}" for i in range(len(tokens) - 1)]

    scored: List[Tuple[int, int, Dict[str, Any]]] = []
    for idx, t in enumerate(tpls):
        t_title = _norm_vi_text(t.get("title"))
        t_cat = _norm_vi_text(t.get("category"))
        t_content = _norm_vi_text(t.get("content"))
        score = 0
        for tok in tokens:
            if tok in t_title:
                score += 6
            if tok in t_cat:
                score += 3
            if tok in t_content:
                score += 1
        for bg in bigrams:
            if bg in t_title:
                score += 8
            elif bg in t_content:
                score += 4
        scored.append((score, -idx, t))

    scored.sort(reverse=True)
    return [(item[2], item[0]) for item in scored[:limit]]


def _can_see_deal_row(row: SalesDeal, user: AppUser) -> bool:
    if not has_tab_access(user, "gas_tool"):
        return False
    if get_module_scope(user, "gas_tool") != "personal":
        return True
    emp_name = (user.full_name or user.username).strip()
    return _row_belongs_to_user(row.nv_cs, row.nguoi_nhap, emp_name, {user.username})


def _serialize_student_brief(r: SalesDeal) -> str:
    return (
        f"- deal_uid={r.deal_uid} | Họ tên: {r.ho_ten} | SĐT: {r.sdt} | Lớp: {r.lop or '(trống)'} | "
        f"Chương trình: {r.chuong_trinh or '(trống)'} | Email: {r.email or '(trống)'} | "
        f"Năm sinh: {r.nam_sinh or '(trống)'} | Địa chỉ: {r.dia_chi or '(trống)'} | "
        f"Lĩnh vực: {r.linh_vuc or '(trống)'} | Chức vụ: {r.chuc_vu or '(trống)'} | "
        f"Nhóm CS: {r.nhom_cs or '(trống)'} | NV CS: {r.nv_cs or '(trống)'} | "
        f"Trạng thái: {r.trang_thai or '(trống)'} | Đã thu: {int(r.da_thu or 0):,}đ | "
        f"Còn nợ: {int(r.con_no or 0):,}đ | Ghi chú: {(r.note or '(trống)')[:180]}"
    )


def _build_copilot_context(
    db: Session,
    user: AppUser,
    message: str,
    active_tab: Optional[str],
) -> Tuple[str, List[str]]:
    now_vn = get_vn_now()
    today_str = now_vn.strftime("%Y-%m-%d")
    perms = get_user_permissions(user)
    blocks: List[str] = []
    tools_used: List[str] = []

    tab_name = TAB_DISPLAY_NAMES.get(active_tab or "", active_tab or "Tổng quan")
    blocks.append(
        f"[THÔNG TIN PHIÊN HIỆN TẠI]\n"
        f"- Thời gian VN: {now_vn.strftime('%Y-%m-%d %H:%M')} (Hôm nay: {today_str})\n"
        f"- Nhân sự: {(user.full_name or user.username).strip()} (Phòng ban: {perms['department']})\n"
        f"- Trang đang mở: {tab_name}\n"
        f"- Quyền thao tác: checklist/nhắc việc={'CÓ' if has_tab_access(user, 'bulletin') else 'KHÔNG'}, "
        f"cập nhật học viên={'CÓ' if has_tab_access(user, 'gas_tool') else 'KHÔNG'}"
    )

    msg_lower = message.lower()
    phones = _extract_phones(message)

    # 1. Tra cứu học viên (SalesDeal) theo SĐT, tên, lớp học hoặc danh sách còn nợ
    if has_tab_access(user, "gas_tool"):
        matched_deals: List[SalesDeal] = []
        class_match = re.search(r"\b([Kk]\d{1,3}[A-Za-z0-9\-]*)\b", message)
        if phones:
            matched_deals = (
                db.query(SalesDeal)
                .filter(_active_sales_filter(), SalesDeal.sdt.in_(phones))
                .order_by(desc(SalesDeal.ngay_thu), desc(SalesDeal.id))
                .limit(6)
                .all()
            )
        elif class_match:
            cls_code = class_match.group(1).upper()
            cls_rows = (
                db.query(SalesDeal)
                .filter(_active_sales_filter(), SalesDeal.lop.ilike(f"%{cls_code}%"))
                .order_by(desc(SalesDeal.ngay_thu), desc(SalesDeal.id))
                .limit(30)
                .all()
            )
            visible_cls = [r for r in cls_rows if _can_see_deal_row(r, user)]
            if visible_cls:
                debt_cnt = sum(1 for r in visible_cls if int(r.con_no or 0) > 0)
                no_group_cnt = sum(1 for r in visible_cls if not (r.nhom_cs or "").strip())
                lines = [
                    f"- {r.ho_ten} | SĐT: {r.sdt} | Lớp: {r.lop} | Nhóm CS: {r.nhom_cs or '(chưa có)'} | "
                    f"Đã thu: {int(r.da_thu or 0):,}đ | Còn nợ: {int(r.con_no or 0):,}đ | NV CS: {r.nv_cs or '-'}"
                    for r in visible_cls[:15]
                ]
                blocks.append(
                    f"[DANH SÁCH HỌC VIÊN LỚP {cls_code} (hiển thị {min(len(visible_cls), 15)}/{len(visible_cls)} | "
                    f"Còn nợ: {debt_cnt} | Chưa có nhóm CS: {no_group_cnt})]\n" + "\n".join(lines)
                )
                tools_used.append(f"Lớp {cls_code}")
        elif any(k in msg_lower for k in ("học viên", "hv ", "cập nhật", "sửa", "đổi lớp", "chuyển lớp", "công nợ", "deal")):
            name_m = re.search(
                r"(?:học viên|hv|anh|chị|bạn)\s+([A-ZÀ-Ỹa-zà-ỹ\s]{3,40}?)(?:\s+(?:sang|vào|thành|lớp|email|note|ghi chú|sđt|sdt|,|\.)|$)",
                message,
                flags=re.IGNORECASE,
            )
            if name_m:
                cand = name_m.group(1).strip()
                if len(cand) >= 3:
                    matched_deals = (
                        db.query(SalesDeal)
                        .filter(_active_sales_filter(), SalesDeal.ho_ten.ilike(f"%{cand}%"))
                        .order_by(desc(SalesDeal.ngay_thu), desc(SalesDeal.id))
                        .limit(5)
                        .all()
                    )

        visible_deals = [r for r in matched_deals if _can_see_deal_row(r, user)]
        if visible_deals:
            blocks.append(
                "[HỒ SƠ HỌC VIÊN / SALES_DEALS KHỚP YÊU CẦU]\n"
                + "\n".join(_serialize_student_brief(r) for r in visible_deals)
            )
            tools_used.append("Hồ sơ Học viên")

        if any(k in msg_lower for k in ("công nợ", "còn nợ", "đòi nợ", "nợ học phí", "hôm nay", "làm gì", "cần xử lý")):
            debt_rows = (
                db.query(SalesDeal)
                .filter(_active_sales_filter(), SalesDeal.con_no > 0)
                .order_by(desc(SalesDeal.con_no), desc(SalesDeal.ngay_thu))
                .limit(20)
                .all()
            )
            visible_debt = [r for r in debt_rows if _can_see_deal_row(r, user)][:8]
            if visible_debt:
                blocks.append(
                    "[HỌC VIÊN ĐANG CÒN NỢ HỌC PHÍ]\n"
                    + "\n".join(
                        f"- {r.ho_ten} ({r.sdt}) | Lớp: {r.lop or '-'} | Còn nợ: {int(r.con_no or 0):,}đ | NV CS: {r.nv_cs or '-'}"
                        for r in visible_debt
                    )
                )
                tools_used.append("Công nợ học viên")

    # 2. Tóm tắt Checklist hôm nay + Nhắc hẹn đang chờ (WorkReminder) + danh sách nhân sự (nếu Admin)
    is_task_query = any(
        k in msg_lower
        for k in (
            "checklist", "check list", "công việc", "việc", "hôm nay", "làm gì",
            "nhắc", "task", "đánh dấu", "xong", "hoàn thành", "thêm", "giao",
        )
    )
    if has_tab_access(user, "bulletin") and is_task_query:
        cls = (
            db.query(DailyChecklist)
            .options(joinedload(DailyChecklist.items))
            .filter(
                DailyChecklist.owner_user_id == user.id,
                DailyChecklist.checklist_date == today_str,
                DailyChecklist.is_deleted == False,
            )
            .order_by(desc(DailyChecklist.id))
            .limit(5)
            .all()
        )
        if cls:
            lines = []
            for c in cls:
                done_cnt = sum(1 for it in c.items if it.is_done)
                items_str = "; ".join(
                    f"[id={it.id}][{'x' if it.is_done else ' '}] {it.content}" for it in c.items[:12]
                )
                lines.append(f"- [cl_id={c.id}] {c.title} ({done_cnt}/{len(c.items)} xong): {items_str}")
            blocks.append(f"[CHECKLIST HÔM NAY ({today_str}) CỦA BẠN]\n" + "\n".join(lines))
            tools_used.append("Checklist hôm nay")

        rem_q = db.query(WorkReminder).filter(WorkReminder.status == "pending")
        if not perms["is_admin"]:
            rem_q = rem_q.filter(WorkReminder.owner_user_id == user.id)
        pending_rems = rem_q.order_by(WorkReminder.remind_at.asc()).limit(8).all()
        if pending_rems:
            rem_lines = [
                f"- [rem_id={r.id}] {r.title} | Lúc: {r.remind_at.strftime('%Y-%m-%d %H:%M') if r.remind_at else r.due_date} | Ưu tiên: {r.priority}"
                for r in pending_rems
            ]
            blocks.append("[NHẮC HẸN ĐANG CHỜ (WORK REMINDERS)]\n" + "\n".join(rem_lines))
            tools_used.append("Nhắc hẹn")

        if perms["is_admin"] and any(k in msg_lower for k in ("giao", "cho ", "nhắc ", "checklist")):
            staff_rows = (
                db.query(AppUser.id, AppUser.full_name, AppUser.username, AppUser.department)
                .filter(AppUser.is_active == True)
                .order_by(AppUser.id.asc())
                .all()
            )
            if staff_rows:
                blocks.append(
                    "[DANH SÁCH NHÂN SỰ (CHỈ ADMIN MỚI ĐƯỢC GIAO VIỆC)] (id | tên | phòng ban)\n"
                    + "\n".join(
                        f"- owner_user_id={uid} | {(fn or un).strip()} ({un}) | {dept or '-'}"
                        for uid, fn, un, dept in staff_rows
                    )
                )

    # 2b. Hội thoại Pancake khớp SĐT + Kho tin nhắn mẫu (để gửi tin nhắn trực tiếp hoặc soạn nội dung)
    extra_page_names: List[str] = []
    if phones and (has_tab_access(user, "remind") or has_tab_access(user, "bot")):
        conv_rows = (
            db.query(FactLeadActivity, DimLead)
            .join(DimLead, FactLeadActivity.lead_id == DimLead.id)
            .filter(DimLead.phone_number.in_(phones))
            .order_by(desc(FactLeadActivity.contacted_at), desc(FactLeadActivity.id))
            .limit(15)
            .all()
        )
        visible_convs = []
        emp_name = (user.full_name or user.username).strip()
        need_scope = not perms["is_admin"] and not has_tab_access(user, "bot") and (
            has_tab_access(user, "remind") and get_module_scope(user, "remind") == "personal"
        )
        for act_row, lead_row in conv_rows:
            if need_scope and not employee_matches_field(act_row.assigned_users, emp_name, {user.username}):
                continue
            visible_convs.append((act_row, lead_row))
            cname = resolve_canonical_page_name(lead_row.page_id) or lead_row.page_id
            if cname:
                extra_page_names.append(cname)
        requested_page_ctx = _extract_requested_page_name(message, extra_page_names)
        if visible_convs:
            if requested_page_ctx:
                visible_convs.sort(
                    key=lambda pair: 1 if _page_matches_target(pair[1], pair[0], requested_page_ctx) else 0,
                    reverse=True,
                )
            conv_lines = []
            for act_row, lead_row in visible_convs[:10]:
                pname = resolve_canonical_page_name(lead_row.page_id) or lead_row.page_id
                purl = build_pancake_url(lead_row.page_id, act_row.conversation_id) or ""
                conv_lines.append(
                    f"- conversation_id={act_row.conversation_id} | page_id={lead_row.page_id} ({pname}) | "
                    f"Khách: {lead_row.name or '(ẩn)'} | SĐT: {lead_row.phone_number} | Sale: {act_row.assigned_users or '-'} | Link: {purl}"
                )
            blocks.append("[HỘI THOẠI PANCAKE KHỚP SĐT]\n" + "\n".join(conv_lines))
            tools_used.append("Hội thoại Pancake")

            chat_blocks, _ = _load_recent_chat_for_conversations(db, visible_convs, max_convs=2)
            if chat_blocks:
                blocks.append("[TIN NHẮN GẦN ĐÂY VỚI KHÁCH]\n" + "\n\n".join(chat_blocks))
                tools_used.append("Lịch sử chat Pancake")
    else:
        requested_page_ctx = _extract_requested_page_name(message)

    if has_tab_access(user, "message_templates") and (
        phones or any(k in msg_lower for k in ("gửi", "nhắn", "tin nhắn", "mẫu", "soạn", "remind", "kịch bản"))
    ):
        all_tpls = get_message_templates(db)
        ranked_tpls = _select_relevant_templates(all_tpls, message, exclude_phrase=requested_page_ctx, limit=12)
        if ranked_tpls:
            tpl_lines = []
            for idx, (t, score) in enumerate(ranked_tpls):
                # Giữ trọn nội dung cho các mẫu khớp từ khóa nhất để AI không bị cắt mất ý
                max_len = 1500 if (idx < 4 and score > 0) or idx == 0 else 350
                content = (t.get("content") or "")[:max_len]
                tpl_lines.append(f"- [{t.get('category')}] {t.get('title')}: {content}")
            blocks.append("[KHO TIN NHẮN MẪU]\n" + "\n".join(tpl_lines))
            tools_used.append("Kho tin nhắn mẫu")

    # 3. Tái sử dụng Live Data Context + RAG của hệ thống cho query/hỏi đáp
    if has_tab_access(user, "ai_assistant"):
        is_personal_ai = get_module_scope(user, "ai_assistant") == "personal"
        scoped_emp = (user.full_name or user.username).strip() if is_personal_ai else None

        # Chọn mode ngữ cảnh phù hợp nhất theo từ khóa
        mode = "sale"
        if any(k in msg_lower for k in ("hóa đơn", "doanh thu", "công nợ", "momo", "vpbank", "tài khoản")):
            mode = "ke_toan"
        elif any(k in msg_lower for k in ("kpi", "sla", "remind", "facebook", "tiktok", "lead", "chuyển đổi", "hiệu suất")):
            mode = "quy_trinh"

        live_ctx, live_tools = build_live_data_context(db, mode, message, scoped_emp=scoped_emp)
        if live_ctx:
            blocks.append(f"[DỮ LIỆU HỆ THỐNG TRỰC TIẾP]\n{live_ctx[:4500]}")
            tools_used.extend(live_tools)

        # Chỉ gọi RAG khi không phải lệnh tạo checklist/nhắc việc thuần túy
        is_pure_task_cmd = bool(
            re.match(r"^\s*(tạo|lên|thêm|đặt)\s+(checklist|check list|nhắc việc|nhắc hẹn)\b", msg_lower)
        )
        if not is_pure_task_cmd:
            api_key = get_gemini_api_key(db)
            chunks = retrieve_relevant_chunks(
                db=db,
                query_text=message,
                categories=[mode, "chung"],
                api_key=api_key,
                top_k=4,
            )
            if chunks:
                rag_text = "\n\n".join(f"[{c['doc_name']}]\n{c['content'][:700]}" for c in chunks)
                blocks.append(f"[TÀI LIỆU NỘI BỘ (RAG)]\n{rag_text}")
                tools_used.append("Kho tri thức RAG")

    # Khử trùng tools_used giữ nguyên thứ tự
    dedup_tools = list(dict.fromkeys(tools_used))
    return "\n\n".join(blocks), dedup_tools


def _call_gemini_copilot_json(
    user_prompt: str,
    history: List[Dict[str, str]],
    api_key: str,
    system_prompt: str = COPILOT_SYSTEM_PROMPT,
) -> Tuple[Dict[str, Any], str]:
    contents: List[Dict[str, Any]] = []
    for msg in history[-6:]:
        role = "model" if msg.get("role") == "assistant" else "user"
        text_val = (msg.get("content") or "").strip()
        if text_val:
            contents.append({"role": role, "parts": [{"text": text_val[:1500]}]})
    contents.append({"role": "user", "parts": [{"text": user_prompt}]})

    base_payload: Dict[str, Any] = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": contents,
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": 2048,
            "responseMimeType": "application/json",
            "thinkingConfig": {"thinkingBudget": 0},
        },
    }

    last_error = ""
    for model_name in GENERATION_MODELS:
        try:
            url = f"{GEMINI_BASE_URL}/v1beta/models/{model_name}:generateContent?key={api_key}"
            resp = requests.post(url, json=base_payload, timeout=20)
            if resp.status_code == 400 and "thinking" in resp.text.lower():
                no_think = {
                    **base_payload,
                    "generationConfig": {
                        "temperature": 0.2,
                        "maxOutputTokens": 2048,
                        "responseMimeType": "application/json",
                    },
                }
                resp = requests.post(url, json=no_think, timeout=20)

            if resp.status_code == 200:
                data = resp.json()
                candidates = data.get("candidates") or []
                if candidates:
                    parts = candidates[0].get("content", {}).get("parts") or []
                    raw = "".join(p.get("text", "") for p in parts).strip()
                    if raw:
                        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE | re.DOTALL).strip()
                        try:
                            parsed = json.loads(cleaned)
                            if isinstance(parsed, dict):
                                return parsed, model_name
                        except json.JSONDecodeError:
                            return {"reply": raw, "proposed_action": None}, model_name

            last_error = f"{model_name} HTTP {resp.status_code}: {resp.text[:160]}"
            logger.warning(f"Copilot Gemini fallback: {last_error}")
        except Exception as e:
            last_error = f"{model_name} exception: {e}"
            logger.warning(f"Copilot Gemini error on {model_name}: {e}")

    raise HTTPException(
        status_code=502,
        detail=f"Không thể kết nối Gemini API lúc này ({last_error}).",
    )


def _parse_vn_datetime(raw: Optional[str]) -> datetime:
    now_vn = get_vn_now()
    s = (raw or "").strip()
    if not s:
        return (now_vn + timedelta(hours=1)).replace(second=0, microsecond=0)
    s_norm = s.replace("T", " ").replace("Z", "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(s_norm[:19], fmt)
            if fmt == "%Y-%m-%d":
                dt = dt.replace(hour=9, minute=0)
            return dt
        except ValueError:
            continue
    return (now_vn + timedelta(hours=1)).replace(second=0, microsecond=0)


def _normalize_date_str(raw: Optional[str]) -> str:
    s = (raw or "").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", s) and int(s[:4]) >= 2025:
        return s
    return get_vn_now().strftime("%Y-%m-%d")


def _extract_checklist_items(payload: Dict[str, Any], raw_action: Dict[str, Any]) -> List[str]:
    raw_items = payload.get("items") or payload.get("tasks") or raw_action.get("items") or []
    out: List[str] = []
    for x in raw_items:
        if isinstance(x, dict):
            txt = str(x.get("content") or x.get("title") or x.get("text") or x.get("name") or "").strip()
        else:
            txt = str(x).strip()
        if txt:
            out.append(txt)
        if len(out) >= 20:
            break
    return out


def _resolve_target_student(
    db: Session,
    deal_uid: Optional[str],
    sdt: Optional[str],
) -> Optional[SalesDeal]:
    if deal_uid:
        row = db.query(SalesDeal).filter(_active_sales_filter(), SalesDeal.deal_uid == str(deal_uid).strip()).first()
        if row:
            return row
    phone = normalize_phone(sdt or "")
    if phone:
        return (
            db.query(SalesDeal)
            .filter(_active_sales_filter(), SalesDeal.sdt == phone)
            .order_by(desc(SalesDeal.ngay_thu), desc(SalesDeal.id))
            .first()
        )
    return None


def _resolve_target_owner(
    db: Session,
    current_user: AppUser,
    raw_owner_id: Any,
) -> Tuple[Optional[int], Optional[str], Optional[str]]:
    """Trả về (owner_user_id, owner_display_name, error_msg). Chỉ Admin mới được giao cho người khác."""
    if raw_owner_id in (None, "", 0, "0"):
        return current_user.id, None, None
    try:
        target_id = int(raw_owner_id)
    except (TypeError, ValueError):
        return None, None, "ID nhân sự không hợp lệ."
    if target_id == current_user.id:
        return current_user.id, None, None
    if not get_user_permissions(current_user)["is_admin"]:
        return None, None, "Chỉ Admin mới có quyền giao checklist/nhắc việc cho nhân sự khác."
    target = (
        db.query(AppUser.id, AppUser.full_name, AppUser.username)
        .filter(AppUser.id == target_id, AppUser.is_active == True)
        .first()
    )
    if not target:
        return None, None, "Không tìm thấy nhân sự được giao việc."
    return target[0], (target[1] or target[2]).strip(), None


def _find_eligible_conversations(
    db: Session,
    user: AppUser,
    conv_id: Optional[str] = None,
    sdt: Optional[str] = None,
    page_id: Optional[str] = None,
) -> Tuple[List[Tuple[FactLeadActivity, DimLead]], Optional[str]]:
    if not (has_tab_access(user, "remind") or has_tab_access(user, "bot")):
        return [], "Bạn không có quyền gửi tin nhắn khách hàng."

    rows: List[Tuple[FactLeadActivity, DimLead]] = []
    if conv_id:
        rows = (
            db.query(FactLeadActivity, DimLead)
            .join(DimLead, FactLeadActivity.lead_id == DimLead.id)
            .filter(FactLeadActivity.conversation_id == str(conv_id).strip())
            .limit(1)
            .all()
        )
        # Nếu truyền kèm page_id mà conv_id lại trỏ sang Page khác -> tìm lại theo SĐT để ép đúng Page yêu cầu
        if page_id and rows and not _page_matches_target(rows[0][1], rows[0][0], page_id) and sdt:
            rows = []
    if not rows and sdt:
        phone = normalize_phone(sdt)
        if phone:
            rows = (
                db.query(FactLeadActivity, DimLead)
                .join(DimLead, FactLeadActivity.lead_id == DimLead.id)
                .filter(DimLead.phone_number == phone)
                .order_by(desc(FactLeadActivity.contacted_at), desc(FactLeadActivity.id))
                .limit(20)
                .all()
            )
    if not rows:
        return [], "Không tìm thấy hội thoại Pancake của khách hàng này trong hệ thống."

    perms = get_user_permissions(user)
    emp_name = (user.full_name or user.username).strip()
    need_scope = not perms["is_admin"] and not has_tab_access(user, "bot") and (
        has_tab_access(user, "remind") and get_module_scope(user, "remind") == "personal"
    )
    eligible = [
        (act_row, lead_row)
        for act_row, lead_row in rows
        if not need_scope or employee_matches_field(act_row.assigned_users, emp_name, {user.username})
    ]
    if not eligible:
        return [], "Bạn chỉ được gửi tin nhắn cho khách hàng thuộc phạm vi cá nhân phụ trách."

    eligible.sort(
        key=lambda pair: (
            1 if is_zalo_channel(pair[0].conversation_id, pair[1].page_id) else 0,
            pair[0].contacted_at or datetime.min,
        ),
        reverse=True,
    )

    if page_id:
        page_matched = [pair for pair in eligible if _page_matches_target(pair[1], pair[0], page_id)]
        if page_matched:
            return page_matched, None
        avail_pages = ", ".join(
            dict.fromkeys(resolve_canonical_page_name(l.page_id) or l.page_id for _, l in eligible if l.page_id)
        )
        target_label = resolve_canonical_page_name(page_id) or str(page_id).strip()
        return [], f"Khách hàng này chưa có hội thoại trên Page '{target_label}' (hiện chỉ có: {avail_pages or 'không rõ'})."

    return eligible, None


def _resolve_target_conversation(
    db: Session,
    user: AppUser,
    conv_id: Optional[str],
    sdt: Optional[str],
    page_id: Optional[str] = None,
) -> Tuple[Optional[Tuple[FactLeadActivity, DimLead]], List[Tuple[FactLeadActivity, DimLead]], Optional[str]]:
    eligible, err = _find_eligible_conversations(db, user, conv_id=conv_id, sdt=sdt, page_id=page_id)
    if err or not eligible:
        return None, [], err
    all_for_phone = eligible
    if sdt:
        all_for_phone, _ = _find_eligible_conversations(db, user, conv_id=None, sdt=sdt, page_id=None)
    return eligible[0], (all_for_phone or eligible), None


def _serialize_conversation_option(act_row: FactLeadActivity, lead_row: DimLead) -> Dict[str, Any]:
    api_page_id = resolve_api_page_id(lead_row.page_id, act_row.conversation_id)
    return {
        "conversation_id": act_row.conversation_id,
        "page_id": lead_row.page_id,
        "page_name": resolve_canonical_page_name(lead_row.page_id) or lead_row.page_id,
        "customer_name": lead_row.name or "(Khách hàng)",
        "phone": lead_row.phone_number or "",
        "pancake_url": build_pancake_url(lead_row.page_id, act_row.conversation_id) or "",
        "has_token": bool(get_token_for_page(api_page_id, act_row.conversation_id)),
    }


def _validate_and_enrich_action(
    db: Session,
    user: AppUser,
    raw_action: Any,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Validate RBAC, lọc whitelist field và dựng Preview/Diff cho frontend."""
    if not isinstance(raw_action, dict):
        return None, None

    action_type = str(raw_action.get("type") or "").strip()
    payload = raw_action.get("payload") if isinstance(raw_action.get("payload"), dict) else {}
    title = str(raw_action.get("title") or "").strip()
    is_admin = get_user_permissions(user)["is_admin"]

    if action_type == "create_checklist":
        if not has_tab_access(user, "bulletin"):
            return None, "Bạn không có quyền truy cập Bảng tin & Công việc để tạo checklist."
        owner_id, owner_name, owner_err = _resolve_target_owner(db, user, payload.get("owner_user_id"))
        if owner_err:
            return None, owner_err
        cl_title = str(payload.get("title") or title or "Checklist công việc").strip()
        items = _extract_checklist_items(payload, raw_action)
        if not items:
            return None, None
        date_str = _normalize_date_str(payload.get("checklist_date"))
        clean_payload: Dict[str, Any] = {
            "title": cl_title,
            "checklist_date": date_str,
            "items": items,
            "is_recurring_daily": bool(payload.get("is_recurring_daily", False)),
            "owner_user_id": owner_id,
        }
        return {
            "type": "create_checklist",
            "title": title or (f"Giao checklist cho {owner_name}: {cl_title}" if owner_name else f"Tạo checklist: {cl_title}"),
            "payload": clean_payload,
            "preview": {
                "date": date_str,
                "items": items,
                "assignee_name": owner_name,
            },
        }, None

    if action_type == "update_checklist":
        if not has_tab_access(user, "bulletin"):
            return None, "Bạn không có quyền truy cập Bảng tin & Công việc."
        cl_id = payload.get("checklist_id")
        cl = None
        if cl_id:
            try:
                cl = (
                    db.query(DailyChecklist)
                    .options(joinedload(DailyChecklist.items))
                    .filter(DailyChecklist.id == int(cl_id), DailyChecklist.is_deleted == False)
                    .first()
                )
            except (TypeError, ValueError):
                cl = None
        if not cl:
            cl = (
                db.query(DailyChecklist)
                .options(joinedload(DailyChecklist.items))
                .filter(
                    DailyChecklist.owner_user_id == user.id,
                    DailyChecklist.checklist_date == get_vn_now().strftime("%Y-%m-%d"),
                    DailyChecklist.is_deleted == False,
                )
                .order_by(desc(DailyChecklist.id))
                .first()
            )
        if not cl:
            return None, "Không tìm thấy checklist cần cập nhật."
        if cl.owner_user_id != user.id and not is_admin:
            return None, "Bạn chỉ được cập nhật checklist của chính mình."

        raw_done_ids = payload.get("done_item_ids") or []
        done_ids: List[int] = []
        done_labels: List[str] = []
        item_map = {it.id: it for it in cl.items}
        for rid in raw_done_ids:
            try:
                iid = int(rid)
            except (TypeError, ValueError):
                continue
            it = item_map.get(iid)
            if it and not it.is_done and iid not in done_ids:
                done_ids.append(iid)
                done_labels.append(it.content)

        add_items = [str(x).strip() for x in (payload.get("add_items") or []) if str(x).strip()][:15]
        if not done_ids and not add_items:
            return None, None

        return {
            "type": "update_checklist",
            "title": title or f"Cập nhật checklist: {cl.title}",
            "payload": {
                "checklist_id": cl.id,
                "done_item_ids": done_ids,
                "add_items": add_items,
            },
            "preview": {
                "checklist_title": cl.title,
                "done_items": done_labels,
                "add_items": add_items,
            },
        }, None

    if action_type == "create_reminder":
        if not has_tab_access(user, "bulletin"):
            return None, "Bạn không có quyền truy cập Bảng tin & Công việc để tạo nhắc hẹn."
        owner_id, owner_name, owner_err = _resolve_target_owner(db, user, payload.get("owner_user_id"))
        if owner_err:
            return None, owner_err
        rem_title = str(payload.get("title") or title).strip()
        if not rem_title:
            return None, None
        remind_dt = _parse_vn_datetime(payload.get("remind_at"))
        prio = str(payload.get("priority") or "normal").strip().lower()
        if prio not in ("low", "normal", "high", "urgent"):
            prio = "normal"
        clean_payload: Dict[str, Any] = {
            "title": rem_title,
            "description": str(payload.get("description") or "").strip(),
            "remind_at": remind_dt.strftime("%Y-%m-%d %H:%M"),
            "priority": prio,
            "owner_user_id": owner_id,
        }
        return {
            "type": "create_reminder",
            "title": title or (f"Nhắc việc cho {owner_name}: {rem_title}" if owner_name else f"Đặt nhắc việc: {rem_title}"),
            "payload": clean_payload,
            "preview": {**clean_payload, "assignee_name": owner_name},
        }, None

    if action_type == "complete_reminder":
        if not has_tab_access(user, "bulletin"):
            return None, "Bạn không có quyền truy cập Bảng tin & Công việc."
        try:
            rem_id = int(payload.get("reminder_id"))
        except (TypeError, ValueError):
            return None, "Không xác định được nhắc hẹn cần hoàn thành."
        rem = db.query(WorkReminder).filter(WorkReminder.id == rem_id).first()
        if not rem:
            return None, "Không tìm thấy nhắc hẹn."
        if rem.owner_user_id != user.id and not is_admin:
            return None, "Bạn chỉ được hoàn thành nhắc hẹn của chính mình."
        if rem.status == "completed":
            return None, None
        return {
            "type": "complete_reminder",
            "title": title or f"Hoàn thành nhắc hẹn: {rem.title}",
            "payload": {"reminder_id": rem.id},
            "preview": {
                "title": rem.title,
                "remind_at": rem.remind_at.strftime("%Y-%m-%d %H:%M") if rem.remind_at else rem.due_date,
            },
        }, None

    if action_type == "update_student":
        if not has_tab_access(user, "gas_tool"):
            return None, "Bạn không có quyền chỉnh sửa hồ sơ học viên (tab Nhập Deal)."
        raw_updates = payload.get("updates") if isinstance(payload.get("updates"), dict) else {}
        safe_updates = {
            k: str(v).strip()
            for k, v in raw_updates.items()
            if k in ALLOWED_STUDENT_FIELDS and v is not None
        }
        if not safe_updates:
            return None, "Các trường yêu cầu cập nhật không nằm trong phạm vi cho phép (AI không được sửa tiền/xóa deal)."

        row = _resolve_target_student(db, payload.get("deal_uid"), payload.get("sdt"))
        if not row:
            return None, "Không tìm thấy hồ sơ học viên khớp trong hệ thống."

        try:
            _assert_can_modify_deal_row(row, user)
        except HTTPException as exc:
            return None, str(exc.detail)

        changes: List[Dict[str, str]] = []
        filtered_updates: Dict[str, str] = {}
        for field, new_val in safe_updates.items():
            if field == "lop":
                new_val = ", ".join(parse_classes(new_val))
            old_val = str(getattr(row, field, None) or "").strip()
            if old_val == new_val:
                continue
            filtered_updates[field] = new_val
            changes.append({
                "field": field,
                "label": ALLOWED_STUDENT_FIELDS[field],
                "old_value": old_val or "(trống)",
                "new_value": new_val or "(trống)",
            })

        if not changes:
            return None, None

        return {
            "type": "update_student",
            "title": title or f"Cập nhật học viên {row.ho_ten} ({row.sdt})",
            "payload": {
                "deal_uid": row.deal_uid,
                "sdt": row.sdt,
                "updates": filtered_updates,
            },
            "preview": {
                "student_name": row.ho_ten,
                "phone": row.sdt,
                "changes": changes,
            },
        }, None

    if action_type == "send_pancake_message":
        msg_text = str(payload.get("message") or "").strip()
        raw_img_ids = payload.get("image_ids") if isinstance(payload.get("image_ids"), list) else []
        clean_img_ids = [str(x).strip() for x in raw_img_ids if str(x).strip()][:5]
        tpl_id = str(payload.get("template_id") or "").strip() or None
        if not msg_text and not clean_img_ids and not tpl_id:
            return None, "Nội dung tin nhắn gửi khách không được để trống."
        pair, all_pairs, err = _resolve_target_conversation(
            db, user, payload.get("conversation_id"), payload.get("sdt"), payload.get("page_id")
        )
        if err or not pair:
            return None, err
        act_row, lead_row = pair
        opt = _serialize_conversation_option(act_row, lead_row)
        return {
            "type": "send_pancake_message",
            "title": title or f"Gửi tin tới {opt['customer_name']} ({opt['page_name']})",
            "payload": {
                "conversation_id": act_row.conversation_id,
                "page_id": lead_row.page_id,
                "sdt": opt["phone"],
                "message": msg_text,
                **({"image_ids": clean_img_ids} if clean_img_ids else {}),
                **({"template_id": tpl_id} if tpl_id else {}),
            },
            "preview": {
                "student_name": opt["customer_name"],
                "phone": opt["phone"],
                "page_name": opt["page_name"],
                "conversation_id": opt["conversation_id"],
                "pancake_url": opt["pancake_url"],
                "message": msg_text,
                "has_token": opt["has_token"],
                "available_conversations": [_serialize_conversation_option(a, l) for a, l in all_pairs[:8]],
            },
        }, None

    return None, None


@router.get("/lookup-conversations")
def lookup_copilot_conversations(
    phone: str,
    current_user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Tra cứu nhanh học viên + các Page Pancake có hội thoại theo SĐT cho form Nhắn tin AI."""
    norm_phone = normalize_phone(phone)
    if not norm_phone:
        return {"phone": "", "student_name": "", "conversations": [], "error": "Số điện thoại chưa hợp lệ."}

    deal = (
        db.query(SalesDeal)
        .filter(_active_sales_filter(), SalesDeal.sdt == norm_phone)
        .order_by(desc(SalesDeal.ngay_thu), desc(SalesDeal.id))
        .first()
    )
    eligible, err = _find_eligible_conversations(db, current_user, sdt=norm_phone)
    convs = [_serialize_conversation_option(a, l) for a, l in eligible[:10]]
    student_name = (deal.ho_ten if deal else "") or (convs[0]["customer_name"] if convs else "")
    return {
        "phone": norm_phone,
        "student_name": student_name,
        "lop": deal.lop if deal else "",
        "conversations": convs,
        "error": err if not convs else None,
    }


@router.post("/suggest-reply")
def copilot_suggest_reply(
    req: CopilotSuggestReplyRequest,
    current_user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Đọc tin nhắn gần đây của hội thoại + RAG + Kho mẫu để AI gợi ý 2-3 câu trả lời sát ngữ cảnh."""
    if not (
        has_tab_access(current_user, "remind")
        or has_tab_access(current_user, "ai_assistant")
        or has_tab_access(current_user, "message_templates")
    ):
        raise HTTPException(status_code=403, detail="Bạn không có quyền sử dụng gợi ý trả lời AI.")

    pair, _, err = _resolve_target_conversation(db, current_user, req.conversation_id, req.sdt, req.page_id)
    if err or not pair:
        raise HTTPException(
            status_code=403 if "phạm vi" in (err or "") or "quyền" in (err or "") else 404,
            detail=err or "Không tìm thấy hội thoại khách hàng.",
        )

    act_row, lead_row = pair
    pname = resolve_canonical_page_name(lead_row.page_id) or lead_row.page_id
    chat_blocks, customer_hints = _load_recent_chat_for_conversations(
        db, [pair], fetch_live_if_empty=True, max_convs=1
    )

    deal_ctx = ""
    if lead_row.phone_number:
        deal_row = (
            db.query(SalesDeal)
            .filter(_active_sales_filter(), SalesDeal.sdt == lead_row.phone_number)
            .order_by(desc(SalesDeal.ngay_thu), desc(SalesDeal.id))
            .first()
        )
        if deal_row and _can_see_deal_row(deal_row, current_user):
            deal_ctx = _serialize_student_brief(deal_row)

    rag_query = " ".join(x for x in [customer_hints, (req.instruction or "").strip()] if x).strip()
    if not rag_query:
        rag_query = f"tư vấn khóa học Data Finance {act_row.status_tag or ''}"

    api_key = get_gemini_api_key(db)
    chunks = retrieve_relevant_chunks(
        db=db,
        query_text=rag_query,
        categories=["sale", "b2b_b2c", "chung"],
        api_key=api_key,
        top_k=3,
    )
    rag_block = (
        "\n\n".join(f"[{c['doc_name']}]\n{c['content'][:650]}" for c in chunks)
        if chunks
        else "(Chưa có chunk RAG khớp)"
    )

    all_tpls = get_message_templates(db)
    ranked_tpls = _select_relevant_templates(all_tpls, rag_query, limit=6)
    tpl_lines = [
        f"- id={t.get('id')} | [{t.get('category')}] {t.get('title')}: {(t.get('content') or '')[:550]}"
        for t, _ in ranked_tpls
    ]

    cus_name = (req.customer_name or lead_row.name or "").strip()
    pronoun = (req.pronoun or "Anh/Chị").strip()
    user_prompt = (
        f"[THÔNG TIN KHÁCH HÀNG]\n"
        f"- Tên: {cus_name or '(ẩn)'} | Xưng hô với khách: {pronoun}\n"
        f"- Kênh: {pname} | SĐT: {lead_row.phone_number or '(chưa có)'} | Tag: {act_row.status_tag or '(chưa gắn)'}\n"
        + (f"- Hồ sơ học viên/công nợ: {deal_ctx}\n" if deal_ctx else "")
        + f"\n[LỊCH SỬ TIN NHẮN GẦN ĐÂY]\n"
        + ("\n\n".join(chat_blocks) if chat_blocks else "(Chưa có lịch sử tin nhắn trong hệ thống, hãy gợi ý lời mở đầu/khai thác phù hợp tag hiện tại)")
        + f"\n\n[TÀI LIỆU RAG NỘI BỘ]\n{rag_block}"
        + (f"\n\n[KHO TIN NHẮN MẪU]\n" + "\n".join(tpl_lines) if tpl_lines else "")
        + (f"\n\n[YÊU CẦU BỔ SUNG CỦA SALE]\n{req.instruction.strip()}" if req.instruction and req.instruction.strip() else "")
    )

    parsed, model_used = _call_gemini_copilot_json(
        user_prompt=user_prompt,
        history=[],
        api_key=api_key,
        system_prompt=SUGGEST_REPLY_SYSTEM_PROMPT,
    )

    valid_tpl_ids = {t.get("id") for t in all_tpls if t.get("id")}
    raw_suggestions = parsed.get("suggestions") if isinstance(parsed.get("suggestions"), list) else []
    cleaned_suggestions: List[Dict[str, Any]] = []
    for idx, item in enumerate(raw_suggestions[:3]):
        if not isinstance(item, dict):
            continue
        reply_txt = str(item.get("reply") or "").strip()
        if not reply_txt:
            continue
        label_txt = str(item.get("label") or f"Phương án {idx + 1}").strip()
        tid = str(item.get("template_id") or "").strip()
        cleaned_suggestions.append({
            "label": label_txt[:80],
            "reply": reply_txt,
            "template_id": tid if tid in valid_tpl_ids else None,
        })

    if not cleaned_suggestions and parsed.get("reply"):
        cleaned_suggestions.append({
            "label": "Gợi ý trả lời",
            "reply": str(parsed.get("reply")).strip(),
            "template_id": None,
        })

    return {
        "conversation_id": act_row.conversation_id,
        "page_name": pname,
        "context_summary": str(parsed.get("context_summary") or "").strip(),
        "suggestions": cleaned_suggestions,
        "has_chat_history": bool(chat_blocks),
        "model": model_used,
    }


@router.post("/chat")
def copilot_chat(
    req: CopilotChatRequest,
    current_user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    api_key = get_gemini_api_key(db)
    context_text, tools_used = _build_copilot_context(db, current_user, req.message, req.active_tab)

    user_prompt = (
        f"=== NGỮ CẢNH HỆ THỐNG ===\n{context_text}\n\n"
        f"=== YÊU CẦU CỦA NHÂN SỰ ===\n{req.message}"
    )

    parsed, model_used = _call_gemini_copilot_json(
        user_prompt=user_prompt,
        history=[m.model_dump() for m in req.history],
        api_key=api_key,
    )

    reply = str(parsed.get("reply") or "").strip() or "Mình đã tiếp nhận yêu cầu của bạn."
    raw_action = parsed.get("proposed_action")
    if isinstance(raw_action, dict) and raw_action.get("type") == "send_pancake_message":
        p_dict = raw_action.setdefault("payload", {})
        msg_phones = _extract_phones(req.message)
        if not p_dict.get("sdt") and len(msg_phones) == 1:
            p_dict["sdt"] = msg_phones[0]
        extra_names: List[str] = []
        if p_dict.get("sdt"):
            el_convs, _ = _find_eligible_conversations(db, current_user, sdt=p_dict.get("sdt"))
            extra_names = [resolve_canonical_page_name(l.page_id) or l.page_id for _, l in el_convs if l.page_id]
        req_page = _extract_requested_page_name(req.message, extra_names=extra_names)
        if req_page:
            p_dict["page_id"] = req_page
    enriched_action, action_note = _validate_and_enrich_action(db, current_user, raw_action)
    if action_note and not enriched_action:
        reply = f"{reply}\n\n⚠️ {action_note}"

    return {
        "reply": reply,
        "proposed_action": enriched_action,
        "tools_used": tools_used,
        "model": model_used,
    }


@router.post("/execute")
def copilot_execute(
    req: CopilotExecuteRequest,
    current_user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    now_vn = get_vn_now()
    actor = (current_user.full_name or current_user.username).strip()
    is_admin = get_user_permissions(current_user)["is_admin"]

    if req.action_type == "create_checklist":
        if not has_tab_access(current_user, "bulletin"):
            raise HTTPException(status_code=403, detail="Bạn không có quyền tạo checklist.")
        owner_id, owner_name, owner_err = _resolve_target_owner(db, current_user, req.payload.get("owner_user_id"))
        if owner_err or owner_id is None:
            raise HTTPException(status_code=403 if "Admin" in (owner_err or "") else 400, detail=owner_err or "Nhân sự không hợp lệ.")
        cl_title = str(req.payload.get("title") or "").strip() or "Checklist công việc"
        items = _extract_checklist_items(req.payload, {})
        if not items:
            raise HTTPException(status_code=400, detail="Checklist cần ít nhất 1 đầu việc.")
        date_str = _normalize_date_str(req.payload.get("checklist_date"))
        assigned_flag = owner_id != current_user.id

        cl = DailyChecklist(
            checklist_date=date_str,
            title=cl_title,
            owner_user_id=owner_id,
            created_by_user_id=current_user.id,
            is_recurring_daily=bool(req.payload.get("is_recurring_daily", False)),
            is_deleted=False,
            created_at=now_vn,
            updated_at=now_vn,
        )
        db.add(cl)
        db.flush()
        for idx, content in enumerate(items):
            db.add(
                DailyChecklistItem(
                    checklist_id=cl.id,
                    content=content,
                    is_done=False,
                    is_assigned=assigned_flag,
                    sort_order=idx,
                    created_at=now_vn,
                )
            )
        db.commit()
        target_label = f" cho {owner_name}" if owner_name else ""
        return {
            "ok": True,
            "message": f"Đã tạo checklist \"{cl_title}\"{target_label} ({len(items)} đầu việc) ngày {date_str}.",
            "data": {"checklist_id": cl.id, "checklist_date": date_str, "item_count": len(items)},
        }

    if req.action_type == "update_checklist":
        if not has_tab_access(current_user, "bulletin"):
            raise HTTPException(status_code=403, detail="Bạn không có quyền cập nhật checklist.")
        try:
            cl_id = int(req.payload.get("checklist_id"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Thiếu ID checklist.")
        cl = (
            db.query(DailyChecklist)
            .options(joinedload(DailyChecklist.items))
            .filter(DailyChecklist.id == cl_id, DailyChecklist.is_deleted == False)
            .first()
        )
        if not cl:
            raise HTTPException(status_code=404, detail="Không tìm thấy checklist.")
        if cl.owner_user_id != current_user.id and not is_admin:
            raise HTTPException(status_code=403, detail="Bạn chỉ được cập nhật checklist của chính mình.")

        done_ids = {int(x) for x in (req.payload.get("done_item_ids") or []) if str(x).isdigit()}
        done_count = 0
        max_order = max((it.sort_order or 0 for it in cl.items), default=-1)
        for it in cl.items:
            if it.id in done_ids and not it.is_done:
                it.is_done = True
                it.done_at = now_vn
                done_count += 1

        add_items = [str(x).strip() for x in (req.payload.get("add_items") or []) if str(x).strip()][:15]
        for offset, content in enumerate(add_items, start=1):
            db.add(
                DailyChecklistItem(
                    checklist_id=cl.id,
                    content=content,
                    is_done=False,
                    is_assigned=cl.owner_user_id != current_user.id,
                    sort_order=max_order + offset,
                    created_at=now_vn,
                )
            )
        cl.updated_at = now_vn
        db.commit()
        parts_msg = []
        if done_count:
            parts_msg.append(f"hoàn thành {done_count} việc")
        if add_items:
            parts_msg.append(f"thêm {len(add_items)} việc")
        return {
            "ok": True,
            "message": f"Đã {', '.join(parts_msg) or 'cập nhật'} trong checklist \"{cl.title}\".",
            "data": {"checklist_id": cl.id, "done_count": done_count, "added_count": len(add_items)},
        }

    if req.action_type == "create_reminder":
        if not has_tab_access(current_user, "bulletin"):
            raise HTTPException(status_code=403, detail="Bạn không có quyền tạo nhắc việc.")
        owner_id, owner_name, owner_err = _resolve_target_owner(db, current_user, req.payload.get("owner_user_id"))
        if owner_err or owner_id is None:
            raise HTTPException(status_code=403 if "Admin" in (owner_err or "") else 400, detail=owner_err or "Nhân sự không hợp lệ.")
        rem_title = str(req.payload.get("title") or "").strip()
        if not rem_title:
            raise HTTPException(status_code=400, detail="Nội dung nhắc việc không được để trống.")
        remind_dt = _parse_vn_datetime(req.payload.get("remind_at"))
        prio = str(req.payload.get("priority") or "normal").strip().lower()
        if prio not in ("low", "normal", "high", "urgent"):
            prio = "normal"

        rem = WorkReminder(
            title=rem_title,
            description=str(req.payload.get("description") or "").strip() or None,
            remind_at=remind_dt,
            due_date=remind_dt.strftime("%Y-%m-%d"),
            priority=prio,
            recurrence_rule="none",
            status="pending",
            owner_user_id=owner_id,
            created_by_user_id=current_user.id,
            notify_11h=True,
            notify_15h=True,
            notify_exact_time=True,
            exact_retry_count=0,
            created_at=now_vn,
            updated_at=now_vn,
        )
        db.add(rem)
        db.commit()
        invalidate_exact_reminder_cache()
        target_label = f" cho {owner_name}" if owner_name else ""
        return {
            "ok": True,
            "message": f"Đã đặt nhắc việc{target_label} \"{rem_title}\" lúc {remind_dt.strftime('%H:%M ngày %d/%m/%Y')}.",
            "data": {"reminder_id": rem.id, "remind_at": remind_dt.strftime("%Y-%m-%d %H:%M")},
        }

    if req.action_type == "complete_reminder":
        if not has_tab_access(current_user, "bulletin"):
            raise HTTPException(status_code=403, detail="Bạn không có quyền cập nhật nhắc hẹn.")
        try:
            rem_id = int(req.payload.get("reminder_id"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Thiếu ID nhắc hẹn.")
        rem = db.query(WorkReminder).filter(WorkReminder.id == rem_id).first()
        if not rem:
            raise HTTPException(status_code=404, detail="Không tìm thấy nhắc hẹn.")
        if rem.owner_user_id != current_user.id and not is_admin:
            raise HTTPException(status_code=403, detail="Bạn chỉ được hoàn thành nhắc hẹn của chính mình.")
        rem.status = "completed"
        rem.completed_at = now_vn
        rem.updated_at = now_vn
        db.commit()
        invalidate_exact_reminder_cache()
        return {
            "ok": True,
            "message": f"Đã hoàn thành nhắc hẹn \"{rem.title}\".",
            "data": {"reminder_id": rem.id},
        }

    if req.action_type == "update_student":
        if not has_tab_access(current_user, "gas_tool"):
            raise HTTPException(status_code=403, detail="Bạn không có quyền cập nhật thông tin học viên.")
        raw_updates = req.payload.get("updates") if isinstance(req.payload.get("updates"), dict) else {}
        safe_updates = {
            k: str(v).strip()
            for k, v in raw_updates.items()
            if k in ALLOWED_STUDENT_FIELDS and v is not None
        }
        if not safe_updates:
            raise HTTPException(status_code=400, detail="Không có trường hợp lệ để cập nhật.")

        db_row = _resolve_target_student(db, req.payload.get("deal_uid"), req.payload.get("sdt"))
        if not db_row:
            raise HTTPException(status_code=404, detail="Không tìm thấy hồ sơ học viên.")
        _assert_can_modify_deal_row(db_row, current_user)

        phone = db_row.sdt
        same_phone_rows = db.query(SalesDeal).filter(_active_sales_filter(), SalesDeal.sdt == phone).all()

        audit_before: Dict[str, Any] = {}
        audit_after: Dict[str, Any] = {}
        dw_updates: Dict[Any, Any] = {}
        new_classes: Optional[List[str]] = None

        for field, val in safe_updates.items():
            if field == "lop":
                new_classes = parse_classes(val)
                val = ", ".join(new_classes)
            old_val = getattr(db_row, field, None) or ""
            if str(old_val).strip() == val:
                continue
            audit_before[field] = old_val
            audit_after[field] = val
            setattr(db_row, field, val)
            if field in DEAL_WIN_SYNC_MAP:
                dw_updates[DEAL_WIN_SYNC_MAP[field]] = val

        if not audit_after:
            return {"ok": True, "message": "Thông tin học viên không có thay đổi mới.", "data": {"deal_uid": db_row.deal_uid}}

        db_row.nguoi_sua = actor
        db_row.sua_luc = now_vn

        # Nếu cập nhật lớp học -> đồng bộ cho toàn bộ deal cùng SĐT & bổ sung danh mục lớp
        if new_classes is not None:
            for r in same_phone_rows:
                r.lop = ", ".join(new_classes)
                r.nguoi_sua = actor
                r.sua_luc = now_vn
            lists = read_lists(db)
            lop_list = list(lists.get("lop") or [])
            if any(c and c not in lop_list for c in new_classes):
                for c in new_classes:
                    if c and c not in lop_list:
                        lop_list.append(c)
                lists["lop"] = lop_list
                write_lists(db, lists, auto_commit=False)

        if db_row.deal_win_id and dw_updates:
            db.query(DealWin).filter(DealWin.id == db_row.deal_win_id).update(dw_updates, synchronize_session=False)

        phone_deals = _reconcile_rows_in_memory(same_phone_rows)
        write_audit_log(
            db,
            actor,
            "AI Copilot cập nhật",
            db_row.deal_uid,
            {"sdt": phone, "truoc": audit_before, "sau": audit_after},
            auto_commit=False,
        )
        db.commit()

        affected = {phone} if phone else set()
        all_deals = _update_deals_cache_for_phones(db, affected, phone_deals)
        _sync_phones_to_google_sheet_async(db, all_deals, affected, action="upsert_phone")

        changed_labels = ", ".join(ALLOWED_STUDENT_FIELDS[f] for f in audit_after)
        return {
            "ok": True,
            "message": f"Đã cập nhật {changed_labels} cho học viên {db_row.ho_ten} ({phone}).",
            "data": {"deal_uid": db_row.deal_uid, "sdt": phone, "updated_fields": list(audit_after.keys())},
        }

    if req.action_type == "send_pancake_message":
        msg_text = str(req.payload.get("message") or "").strip()
        raw_img_ids = req.payload.get("image_ids") if isinstance(req.payload.get("image_ids"), list) else []
        clean_img_ids = [str(x).strip() for x in raw_img_ids if str(x).strip()][:5]
        tpl_id = str(req.payload.get("template_id") or "").strip() or None
        raw_inline_images = req.payload.get("images") if isinstance(req.payload.get("images"), list) else []

        loaded_images = load_template_images_for_send(
            db,
            template_id=tpl_id if not clean_img_ids else None,
            image_ids=clean_img_ids or None,
        )
        combined_raw_images = loaded_images + raw_inline_images[:5]
        try:
            decoded_images = decode_broadcast_images(combined_raw_images[:5]) if combined_raw_images else []
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        if not msg_text and not decoded_images:
            raise HTTPException(status_code=400, detail="Nội dung tin nhắn hoặc ảnh đính kèm không được để trống.")
        if len(msg_text) > 3500:
            raise HTTPException(status_code=400, detail="Nội dung tin nhắn vượt quá 3500 ký tự.")

        pair, _, err = _resolve_target_conversation(
            db, current_user, req.payload.get("conversation_id"), req.payload.get("sdt"), req.payload.get("page_id")
        )
        if err or not pair:
            raise HTTPException(status_code=403 if "phạm vi" in (err or "") or "quyền" in (err or "") else 404, detail=err or "Không tìm thấy hội thoại.")

        act_row, lead_row = pair
        api_page_id = resolve_api_page_id(lead_row.page_id, act_row.conversation_id)
        page_tok = get_token_for_page(api_page_id, act_row.conversation_id)
        page_name = resolve_canonical_page_name(lead_row.page_id) or lead_row.page_id
        if not page_tok:
            raise HTTPException(
                status_code=400,
                detail=f"Chưa cấu hình Pancake Token cho kênh '{page_name}'. Vui lòng vào Bot Gửi Tin -> Cấu hình Token Pancake.",
            )

        client = PancakeClient(api_token=page_tok)
        if msg_text:
            res = client.send_message(api_page_id, act_row.conversation_id, message=msg_text)
            if not res.get("success"):
                raise HTTPException(status_code=502, detail=res.get("message") or "Không thể gửi tin nhắn qua Pancake API.")

        if decoded_images:
            img_res = _send_images_with_auto_reupload(
                client=client,
                api_page_id=api_page_id,
                conversation_id=act_row.conversation_id,
                decoded_images=decoded_images,
                uploaded_cache={},
                is_zalo=is_zalo_channel(lead_row.page_id, act_row.conversation_id),
            )
            if not img_res.get("success"):
                raise HTTPException(
                    status_code=502,
                    detail=img_res.get("message") or "Đã gửi chữ nhưng gửi ảnh đính kèm qua Pancake thất bại.",
                )

        act_row.is_contacted = True
        act_row.contacted_at = now_vn
        db.commit()
        for hook in _POST_SEND_HOOKS:
            try:
                hook()
            except Exception:
                pass
        img_note = f" (kèm {len(decoded_images)} ảnh)" if decoded_images else ""
        return {
            "ok": True,
            "message": f"Đã gửi tin nhắn{img_note} qua {page_name} tới {lead_row.name or lead_row.phone_number or act_row.conversation_id}.",
            "data": {
                "conversation_id": act_row.conversation_id,
                "page_id": lead_row.page_id,
                "sent_images": len(decoded_images),
            },
        }

    raise HTTPException(status_code=400, detail="Loại hành động không được hỗ trợ.")
