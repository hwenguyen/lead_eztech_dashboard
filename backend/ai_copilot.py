import json
import logging
import re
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
    build_live_data_context,
    get_gemini_api_key,
    retrieve_relevant_chunks,
)
from backend.auth import get_current_user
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
from backend.rbac_config import (
    TAB_DISPLAY_NAMES,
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
    SalesDeal,
    WorkReminder,
    get_vn_now,
)
from etl.utils import normalize_phone

logger = logging.getLogger("AiCopilot")

router = APIRouter(prefix="/api/ai/copilot", tags=["AI Copilot"])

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
1. Tra cứu & hỏi đáp nhanh dựa trên dữ liệu hệ thống được cung cấp (học viên, SĐT đa page, KPI, checklist hôm nay, tài liệu RAG). Không bịa số liệu không có trong ngữ cảnh.
2. Đề xuất hành động khi nhân sự yêu cầu:
   - `create_checklist`: Lên danh sách đầu việc (checklist công việc trong ngày).
   - `create_reminder`: Đặt lịch nhắc việc có ngày giờ cụ thể.
   - `update_student`: Cập nhật thông tin học viên đã có trong hệ thống (`ho_ten`, `email`, `nam_sinh`, `dia_chi`, `linh_vuc`, `chuc_vu`, `ky_vong`, `lop`, `chuong_trinh`, `nhom_cs`, `zalo`, `trang_thai`, `note`). TUYỆT ĐỐI KHÔNG đề xuất sửa tiền (`da_thu`, `phai_thu`, `tong_tien`) hoặc xóa deal — nếu người dùng yêu cầu sửa tiền/xóa, hãy từ chối lịch sự và hướng dẫn vào tab Nhập Deal.

BẮT BUỘC trả về duy nhất 1 JSON hợp lệ (không bọc markdown) theo đúng schema:
{
  "reply": "Câu trả lời tiếng Việt ngắn gọn, rõ ràng, dễ đọc (hỗ trợ **in đậm** và gạch đầu dòng -).",
  "proposed_action": null | {
    "type": "create_checklist" | "create_reminder" | "update_student",
    "title": "Tiêu đề ngắn gọn cho thẻ xác nhận",
    "payload": { ... }
  }
}

Quy định `payload` theo từng `type`:
- `create_checklist`:
  { "title": "Tên checklist", "checklist_date": "YYYY-MM-DD", "items": ["Việc 1", "Việc 2"], "is_recurring_daily": false }
- `create_reminder`:
  { "title": "Nội dung nhắc", "description": "Mô tả thêm hoặc rỗng", "remind_at": "YYYY-MM-DD HH:MM", "priority": "normal" }
- `update_student`:
  { "deal_uid": "deal_uid chính xác từ ngữ cảnh (hoặc để trống nếu chỉ có sdt)", "sdt": "SĐT chuẩn 10 số", "updates": { "<tên_trường>": "<giá_trị_mới>" } }

Quy tắc quan trọng:
- Chỉ trả `proposed_action` khi người dùng THỰC SỰ yêu cầu tạo/cập nhật. Nếu người dùng chỉ hỏi/tra cứu thì `proposed_action` PHẢI là `null`.
- Khi trả về `proposed_action` (bất kỳ loại nào), dữ liệu CHƯA được lưu cho tới khi nhân sự bấm nút **Xác nhận** trên giao diện. Do đó trong `reply` TUYỆT ĐỐI KHÔNG nói "Đã tạo xong" hay "Đã cập nhật xong" như thể đã lưu rồi — hãy nói ngắn gọn "Mình đã soạn sẵn ..., bạn kiểm tra và bấm **Xác nhận** bên dưới để lưu nhé."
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
    action_type: Literal["create_checklist", "create_reminder", "update_student"]
    payload: Dict[str, Any] = Field(default_factory=dict)


def _extract_phones(text: str) -> List[str]:
    found = re.findall(r"(?:\+?84|0)\d[\d\s\.\-]{7,10}\d", text or "")
    out: List[str] = []
    for raw in found:
        p = normalize_phone(raw)
        if p and p not in out:
            out.append(p)
    return out[:3]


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

    # 1. Tra cứu học viên (SalesDeal) theo SĐT hoặc từ khóa tên
    if has_tab_access(user, "gas_tool"):
        matched_deals: List[SalesDeal] = []
        if phones:
            matched_deals = (
                db.query(SalesDeal)
                .filter(_active_sales_filter(), SalesDeal.sdt.in_(phones))
                .order_by(desc(SalesDeal.ngay_thu), desc(SalesDeal.id))
                .limit(6)
                .all()
            )
        elif any(k in msg_lower for k in ("học viên", "hv ", "cập nhật", "sửa", "đổi lớp", "chuyển lớp", "công nợ", "deal")):
            # Tìm ứng viên tên có ít nhất 2 từ viết hoa hoặc sau từ khóa "học viên"/"hv"
            name_m = re.search(r"(?:học viên|hv|anh|chị|bạn)\s+([A-ZÀ-Ỹa-zà-ỹ\s]{3,40}?)(?:\s+(?:sang|vào|thành|lớp|email|note|ghi chú|sđt|sdt|,|\.)|$)", message, flags=re.IGNORECASE)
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

    # 2. Tóm tắt checklist hôm nay của nhân sự nếu câu hỏi liên quan
    if has_tab_access(user, "bulletin") and any(
        k in msg_lower for k in ("checklist", "check list", "công việc", "việc hôm nay", "nhắc việc", "nhắc hẹn", "việc cần làm", "task")
    ):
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
                    f"[{'x' if it.is_done else ' '}] {it.content}" for it in c.items[:8]
                )
                lines.append(f"- {c.title} ({done_cnt}/{len(c.items)} xong): {items_str}")
            blocks.append(f"[CHECKLIST HÔM NAY ({today_str}) CỦA BẠN]\n" + "\n".join(lines))
            tools_used.append("Checklist hôm nay")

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
) -> Tuple[Dict[str, Any], str]:
    contents: List[Dict[str, Any]] = []
    for msg in history[-6:]:
        role = "model" if msg.get("role") == "assistant" else "user"
        text_val = (msg.get("content") or "").strip()
        if text_val:
            contents.append({"role": role, "parts": [{"text": text_val[:1500]}]})
    contents.append({"role": "user", "parts": [{"text": user_prompt}]})

    base_payload: Dict[str, Any] = {
        "systemInstruction": {"parts": [{"text": COPILOT_SYSTEM_PROMPT}]},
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

    if action_type == "create_checklist":
        if not has_tab_access(user, "bulletin"):
            return None, "Bạn không có quyền truy cập Bảng tin & Công việc để tạo checklist."
        cl_title = str(payload.get("title") or title or "Checklist công việc").strip()
        items = _extract_checklist_items(payload, raw_action)
        if not items:
            return None, None
        date_str = _normalize_date_str(payload.get("checklist_date"))
        clean_payload = {
            "title": cl_title,
            "checklist_date": date_str,
            "items": items,
            "is_recurring_daily": bool(payload.get("is_recurring_daily", False)),
        }
        return {
            "type": "create_checklist",
            "title": title or f"Tạo checklist: {cl_title}",
            "payload": clean_payload,
            "preview": {
                "date": date_str,
                "items": items,
            },
        }, None

    if action_type == "create_reminder":
        if not has_tab_access(user, "bulletin"):
            return None, "Bạn không có quyền truy cập Bảng tin & Công việc để tạo nhắc hẹn."
        rem_title = str(payload.get("title") or title).strip()
        if not rem_title:
            return None, None
        remind_dt = _parse_vn_datetime(payload.get("remind_at"))
        prio = str(payload.get("priority") or "normal").strip().lower()
        if prio not in ("low", "normal", "high", "urgent"):
            prio = "normal"
        clean_payload = {
            "title": rem_title,
            "description": str(payload.get("description") or "").strip(),
            "remind_at": remind_dt.strftime("%Y-%m-%d %H:%M"),
            "priority": prio,
        }
        return {
            "type": "create_reminder",
            "title": title or f"Đặt nhắc việc: {rem_title}",
            "payload": clean_payload,
            "preview": clean_payload,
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

    return None, None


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
    enriched_action, action_note = _validate_and_enrich_action(db, current_user, parsed.get("proposed_action"))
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

    if req.action_type == "create_checklist":
        if not has_tab_access(current_user, "bulletin"):
            raise HTTPException(status_code=403, detail="Bạn không có quyền tạo checklist.")
        cl_title = str(req.payload.get("title") or "").strip() or "Checklist công việc"
        items = _extract_checklist_items(req.payload, {})
        if not items:
            raise HTTPException(status_code=400, detail="Checklist cần ít nhất 1 đầu việc.")
        date_str = _normalize_date_str(req.payload.get("checklist_date"))

        cl = DailyChecklist(
            checklist_date=date_str,
            title=cl_title,
            owner_user_id=current_user.id,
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
                    is_assigned=False,
                    sort_order=idx,
                    created_at=now_vn,
                )
            )
        db.commit()
        return {
            "ok": True,
            "message": f"Đã tạo checklist \"{cl_title}\" ({len(items)} đầu việc) cho ngày {date_str}.",
            "data": {"checklist_id": cl.id, "checklist_date": date_str, "item_count": len(items)},
        }

    if req.action_type == "create_reminder":
        if not has_tab_access(current_user, "bulletin"):
            raise HTTPException(status_code=403, detail="Bạn không có quyền tạo nhắc việc.")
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
            owner_user_id=current_user.id,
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
        return {
            "ok": True,
            "message": f"Đã đặt nhắc việc \"{rem_title}\" lúc {remind_dt.strftime('%H:%M ngày %d/%m/%Y')}.",
            "data": {"reminder_id": rem.id, "remind_at": remind_dt.strftime("%Y-%m-%d %H:%M")},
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

    raise HTTPException(status_code=400, detail="Loại hành động không được hỗ trợ.")
