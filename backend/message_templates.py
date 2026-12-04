import json
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.auth import require_admin, require_tab_access
from backend.rbac_config import get_user_permissions
from database.db import get_db
from database.models import AppConfig, AppUser, get_vn_now

router = APIRouter(prefix="/api/templates", tags=["Message Templates"])

MESSAGE_TEMPLATES_CONFIG_KEY = "MESSAGE_TEMPLATES_JSON"

TEMPLATE_CATEGORIES: List[str] = [
    "Tư vấn / Khai thác",
    "Remind Lead",
    "Chăm sóc Học viên",
    "Nhắc học phí / Công nợ",
    "Ưu đãi / Khai giảng",
    "Khác",
]

DEFAULT_MESSAGE_TEMPLATES: List[Dict[str, Any]] = [
    {
        "id": "tpl_step1_excel",
        "title": "Step 1 — Khai thác công cụ đang dùng",
        "category": "Tư vấn / Khai thác",
        "content": (
            "{Dạ chào|Chào} {gender_title} {name}, cho em hỏi thêm mình 1 xíu rằng hiện tại mình chủ yếu đang xử lý dữ liệu thủ công bằng Excel hay mình dùng phần mềm kế toán là chính ạ?"
        ),
        "created_by": "Hệ thống EzTech",
    },
    {
        "id": "tpl_remind_trial",
        "title": "Remind — Mời trải nghiệm buổi học thử / thực hành",
        "category": "Remind Lead",
        "content": (
            "{Dạ chào|Em chào} {gender_title} {name}, hôm trước em thấy {gender_title_lower} đang quan tâm tối ưu xử lý số liệu & báo cáo tự động. "
            "Tuần này bên em có buổi thực hành trực tiếp trên file dữ liệu thực tế (có record + nhóm support 1-1), {gender_title_lower} có muốn em giữ giúp 1 suất trải nghiệm miễn phí không ạ?"
        ),
        "created_by": "Hệ thống EzTech",
    },
    {
        "id": "tpl_remind_installment",
        "title": "Remind — Hỗ trợ chia 2 đợt học phí giữ ưu đãi",
        "category": "Remind Lead",
        "content": (
            "{Dạ|Chào} {gender_title} {name}, bên em đang giữ suất ưu đãi đăng ký sớm cho khóa mới. "
            "Nếu đợt này mình chưa tiện đóng trọn gói, em xin phép quản lý hỗ trợ {gender_title_lower} giữ ưu đãi bằng cách chia 2 đợt học phí để mình vào học luôn khóa này nhé ạ!"
        ),
        "created_by": "Hệ thống EzTech",
    },
    {
        "id": "tpl_hv_welcome_group",
        "title": "Học viên mới — Nhắc vào nhóm CS 1-1 & nhận tài liệu",
        "category": "Chăm sóc Học viên",
        "content": (
            "{Dạ chào|Em chào} {gender_title} {name}, bên em đã kích hoạt tài khoản học và gửi link nhóm Support 1-1 rồi ạ. "
            "{gender_title} kiểm tra tin nhắn giúp em để tham gia nhóm và tải sẵn bộ file thực hành trước buổi khai giảng nhé ạ!"
        ),
        "created_by": "Hệ thống EzTech",
    },
    {
        "id": "tpl_hv_opening_soon",
        "title": "Khai giảng — Nhắc lịch học tối nay lúc 20h00",
        "category": "Ưu đãi / Khai giảng",
        "content": (
            "{Dạ chào|Em chào} {gender_title} {name}, tối nay lúc 20h00 lớp mình khai giảng buổi đầu tiên trên Zoom. "
            "{gender_title} sắp xếp vào trước 10 phút để đội ngũ kỹ thuật kiểm tra mic/file cài đặt cùng mình nhé ạ!"
        ),
        "created_by": "Hệ thống EzTech",
    },
    {
        "id": "tpl_hv_tuition_due",
        "title": "Công nợ — Nhắc hoàn thiện học phí đợt 2",
        "category": "Nhắc học phí / Công nợ",
        "content": (
            "{Dạ chào|Em chào} {gender_title} {name}, em gửi tin nhắc nhẹ lịch hoàn thiện phần học phí còn lại theo kế hoạch để kế toán bên em chốt danh sách lớp trong kỳ. "
            "{gender_title} chuyển khoản xong gửi giúp em ảnh bill để em note xác nhận luôn nhé ạ!"
        ),
        "created_by": "Hệ thống EzTech",
    },
]


class MessageTemplateUpsertPayload(BaseModel):
    id: Optional[str] = None
    title: str = Field(..., min_length=1, max_length=160)
    category: str = Field(default="Tư vấn / Khai thác", max_length=80)
    content: str = Field(..., min_length=1, max_length=4000)


def _read_templates_raw(db: Session) -> List[Dict[str, Any]]:
    cfg = db.query(AppConfig).filter(AppConfig.config_key == MESSAGE_TEMPLATES_CONFIG_KEY).first()
    if cfg and cfg.config_value:
        try:
            parsed = json.loads(cfg.config_value)
            if isinstance(parsed, list):
                return [item for item in parsed if isinstance(item, dict) and item.get("id")]
        except Exception:
            pass
    # Seed mặc định lần đầu khi chưa có dữ liệu
    seeded = [dict(t, updated_at=get_vn_now().strftime("%Y-%m-%d %H:%M")) for t in DEFAULT_MESSAGE_TEMPLATES]
    _write_templates_raw(db, seeded)
    return seeded


def _write_templates_raw(db: Session, items: List[Dict[str, Any]]) -> None:
    payload_str = json.dumps(items, ensure_ascii=False)
    cfg = db.query(AppConfig).filter(AppConfig.config_key == MESSAGE_TEMPLATES_CONFIG_KEY).first()
    now_vn = get_vn_now()
    if cfg:
        cfg.config_value = payload_str
        cfg.updated_at = now_vn
    else:
        db.add(
            AppConfig(
                config_key=MESSAGE_TEMPLATES_CONFIG_KEY,
                config_value=payload_str,
                updated_at=now_vn,
            )
        )
    db.commit()


def get_message_templates(db: Session) -> List[Dict[str, Any]]:
    return _read_templates_raw(db)


@router.get("")
def list_message_templates(
    current_user: AppUser = Depends(require_tab_access("message_templates")),
    db: Session = Depends(get_db),
):
    templates = _read_templates_raw(db)
    return {
        "templates": templates,
        "categories": TEMPLATE_CATEGORIES,
    }


@router.post("")
def upsert_message_template(
    payload: MessageTemplateUpsertPayload,
    current_user: AppUser = Depends(require_tab_access("message_templates")),
    db: Session = Depends(get_db),
):
    templates = _read_templates_raw(db)
    actor = (current_user.full_name or current_user.username).strip()
    is_admin = get_user_permissions(current_user)["is_admin"]
    now_str = get_vn_now().strftime("%Y-%m-%d %H:%M")

    cat = payload.category.strip() or "Khác"
    if cat not in TEMPLATE_CATEGORIES:
        cat = "Khác"

    clean_title = payload.title.strip()
    clean_content = payload.content.strip()
    target_id = (payload.id or "").strip()

    if target_id:
        for item in templates:
            if item.get("id") == target_id:
                owner_username = (item.get("owner_username") or "").strip()
                if not is_admin and owner_username and owner_username != current_user.username:
                    raise HTTPException(status_code=403, detail="Bạn chỉ được sửa mẫu do mình tạo.")
                item["title"] = clean_title
                item["category"] = cat
                item["content"] = clean_content
                item["updated_at"] = now_str
                item["updated_by"] = actor
                _write_templates_raw(db, templates)
                return {"ok": True, "template": item, "templates": templates}
        raise HTTPException(status_code=404, detail="Không tìm thấy mẫu tin nhắn cần sửa.")

    new_item = {
        "id": f"tpl_{uuid.uuid4().hex[:10]}",
        "title": clean_title,
        "category": cat,
        "content": clean_content,
        "created_by": actor,
        "owner_username": current_user.username,
        "updated_at": now_str,
    }
    templates.insert(0, new_item)
    _write_templates_raw(db, templates)
    return {"ok": True, "template": new_item, "templates": templates}


@router.delete("/{tpl_id}")
def delete_message_template(
    tpl_id: str,
    current_user: AppUser = Depends(require_tab_access("message_templates")),
    db: Session = Depends(get_db),
):
    templates = _read_templates_raw(db)
    is_admin = get_user_permissions(current_user)["is_admin"]
    found = next((t for t in templates if t.get("id") == tpl_id), None)
    if not found:
        raise HTTPException(status_code=404, detail="Không tìm thấy mẫu tin nhắn.")

    owner_username = (found.get("owner_username") or "").strip()
    if not is_admin and owner_username != current_user.username:
        raise HTTPException(status_code=403, detail="Chỉ Admin hoặc người tạo mới được xóa mẫu này.")

    remaining = [t for t in templates if t.get("id") != tpl_id]
    _write_templates_raw(db, remaining)
    return {"ok": True, "templates": remaining}


@router.post("/reset-defaults")
def reset_default_templates(
    _: AppUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    existing = _read_templates_raw(db)
    existing_ids = {t.get("id") for t in existing}
    now_str = get_vn_now().strftime("%Y-%m-%d %H:%M")
    merged = list(existing)
    added = 0
    for d in DEFAULT_MESSAGE_TEMPLATES:
        if d["id"] not in existing_ids:
            merged.append({**d, "updated_at": now_str})
            added += 1
    _write_templates_raw(db, merged)
    return {"ok": True, "added": added, "templates": merged}
