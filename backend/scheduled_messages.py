import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import asc, desc
from sqlalchemy.orm import Session

from backend.ai_copilot import _resolve_target_conversation
from backend.auth import get_current_user
from backend.broadcast import _send_images_with_auto_reupload, decode_broadcast_images
from backend.message_templates import load_template_images_for_send
from backend.rbac_config import get_user_permissions, has_tab_access
from database.db import get_db
from database.models import AppUser, FactLeadActivity, ScheduledMessage, get_vn_now
from etl.pancake_client import PancakeClient
from etl.pipeline import get_token_for_page
from etl.utils import is_zalo_channel, resolve_api_page_id, resolve_canonical_page_name

logger = logging.getLogger("ScheduledMessages")

router = APIRouter(prefix="/api/scheduled-messages", tags=["Scheduled Messages"])


class ScheduleMessageCreatePayload(BaseModel):
    conversation_id: Optional[str] = None
    page_id: Optional[str] = None
    sdt: Optional[str] = None
    message: str = Field(default="", max_length=3500)
    image_ids: List[str] = Field(default_factory=list)
    scheduled_at: str = Field(..., description="YYYY-MM-DD HH:MM hoặc ISO YYYY-MM-DDTHH:MM")


def _parse_vn_dt(raw: str) -> datetime:
    txt = (raw or "").strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M"):
        try:
            return datetime.strptime(txt[:19], fmt)
        except ValueError:
            continue
    raise HTTPException(
        status_code=400,
        detail="Định dạng giờ hẹn không hợp lệ (cần YYYY-MM-DD HH:MM hoặc YYYY-MM-DDTHH:MM).",
    )


def _serialize_scheduled(row: ScheduledMessage) -> Dict[str, Any]:
    return {
        "id": row.id,
        "owner_user_id": row.owner_user_id,
        "owner_name": row.owner_name or "",
        "conversation_id": row.conversation_id,
        "page_id": row.page_id,
        "page_name": row.page_name or row.page_id,
        "customer_name": row.customer_name or "",
        "phone_number": row.phone_number or "",
        "message_text": row.message_text or "",
        "image_ids": row.image_ids_json if isinstance(row.image_ids_json, list) else [],
        "scheduled_at": row.scheduled_at.strftime("%Y-%m-%d %H:%M") if row.scheduled_at else "",
        "status": row.status,
        "error_message": row.error_message,
        "sent_at": row.sent_at.strftime("%Y-%m-%d %H:%M") if row.sent_at else None,
        "created_at": row.created_at.strftime("%Y-%m-%d %H:%M") if row.created_at else None,
    }


def dispatch_due_scheduled_messages(db: Session, dry_run: bool = False, limit: int = 30) -> Dict[str, Any]:
    """Gửi toàn bộ tin nhắn 1-1 đã đến giờ hẹn (status='pending' & scheduled_at <= now_vn)."""
    now_vn = get_vn_now()
    due_rows = (
        db.query(ScheduledMessage)
        .filter(ScheduledMessage.status == "pending", ScheduledMessage.scheduled_at <= now_vn)
        .order_by(asc(ScheduledMessage.scheduled_at), asc(ScheduledMessage.id))
        .limit(limit)
        .all()
    )

    sent = 0
    failed = 0
    for row in due_rows:
        if dry_run:
            sent += 1
            continue
        try:
            api_page_id = resolve_api_page_id(row.page_id, row.conversation_id)
            page_tok = get_token_for_page(api_page_id, row.conversation_id)
            if not page_tok:
                row.status = "failed"
                row.error_message = f"Chưa cấu hình Pancake Token cho kênh '{row.page_name or row.page_id}'."
                failed += 1
                continue

            client = PancakeClient(api_token=page_tok)
            msg_text = (row.message_text or "").strip()
            if msg_text:
                res = client.send_message(api_page_id, row.conversation_id, message=msg_text)
                if not res.get("success"):
                    row.status = "failed"
                    row.error_message = str(res.get("message") or "Gửi tin nhắn văn bản thất bại.")[:400]
                    failed += 1
                    continue

            img_ids = row.image_ids_json if isinstance(row.image_ids_json, list) else []
            if img_ids:
                loaded_imgs = load_template_images_for_send(db, image_ids=img_ids)
                if loaded_imgs:
                    decoded = decode_broadcast_images(loaded_imgs)
                    img_res = _send_images_with_auto_reupload(
                        client=client,
                        api_page_id=api_page_id,
                        conversation_id=row.conversation_id,
                        decoded_images=decoded,
                        uploaded_cache={},
                        is_zalo=is_zalo_channel(row.page_id, row.conversation_id),
                    )
                    if not img_res.get("success"):
                        row.status = "failed"
                        row.error_message = str(img_res.get("message") or "Gửi ảnh đính kèm thất bại.")[:400]
                        failed += 1
                        continue

            row.status = "sent"
            row.sent_at = get_vn_now()
            row.error_message = None
            db.query(FactLeadActivity).filter(FactLeadActivity.conversation_id == row.conversation_id).update(
                {"is_contacted": True, "contacted_at": row.sent_at},
                synchronize_session=False,
            )
            sent += 1
        except Exception as exc:
            logger.warning(f"ScheduledMessage id={row.id} failed: {exc}")
            row.status = "failed"
            row.error_message = str(exc)[:400]
            failed += 1

    if due_rows and not dry_run:
        db.commit()

    return {"checked": len(due_rows), "sent": sent, "failed": failed}


@router.post("")
def create_scheduled_message(
    payload: ScheduleMessageCreatePayload,
    current_user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not (has_tab_access(current_user, "remind") or has_tab_access(current_user, "bot")):
        raise HTTPException(status_code=403, detail="Bạn không có quyền hẹn giờ gửi tin nhắn.")

    msg_text = (payload.message or "").strip()
    clean_img_ids = [str(x).strip() for x in (payload.image_ids or []) if str(x).strip()][:5]
    if not msg_text and not clean_img_ids:
        raise HTTPException(status_code=400, detail="Nội dung tin nhắn hoặc ảnh đính kèm không được để trống.")

    sched_dt = _parse_vn_dt(payload.scheduled_at)
    now_vn = get_vn_now()
    if sched_dt < now_vn - timedelta(minutes=2):
        raise HTTPException(status_code=400, detail="Giờ hẹn gửi phải nằm ở tương lai (sau thời điểm hiện tại).")

    pair, _, err = _resolve_target_conversation(
        db, current_user, payload.conversation_id, payload.sdt, payload.page_id
    )
    if err or not pair:
        raise HTTPException(
            status_code=403 if "phạm vi" in (err or "") or "quyền" in (err or "") else 404,
            detail=err or "Không tìm thấy hội thoại khách hàng.",
        )

    act_row, lead_row = pair
    page_name = resolve_canonical_page_name(lead_row.page_id) or lead_row.page_id
    api_page_id = resolve_api_page_id(lead_row.page_id, act_row.conversation_id)
    if not get_token_for_page(api_page_id, act_row.conversation_id):
        raise HTTPException(
            status_code=400,
            detail=f"Kênh '{page_name}' chưa cấu hình Pancake Token nên chưa thể hẹn giờ gửi.",
        )

    row = ScheduledMessage(
        owner_user_id=current_user.id,
        owner_name=(current_user.full_name or current_user.username).strip(),
        conversation_id=act_row.conversation_id,
        page_id=lead_row.page_id,
        page_name=page_name,
        customer_name=(lead_row.name or "").strip(),
        phone_number=lead_row.phone_number,
        message_text=msg_text,
        image_ids_json=clean_img_ids,
        scheduled_at=sched_dt,
        status="pending",
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    return {
        "ok": True,
        "message": f"Đã hẹn gửi tin tới {row.customer_name or row.phone_number or row.conversation_id} lúc {sched_dt.strftime('%H:%M %d/%m/%Y')}.",
        "item": _serialize_scheduled(row),
    }


@router.get("")
def list_scheduled_messages(
    status: str = Query(default="pending", description="pending | sent | failed | cancelled | all"),
    limit: int = Query(default=40, ge=1, le=100),
    current_user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    is_admin = get_user_permissions(current_user)["is_admin"]
    q = db.query(ScheduledMessage)
    if not is_admin:
        q = q.filter(ScheduledMessage.owner_user_id == current_user.id)
    if status and status != "all":
        q = q.filter(ScheduledMessage.status == status)
    if status == "pending":
        q = q.order_by(asc(ScheduledMessage.scheduled_at), asc(ScheduledMessage.id))
    else:
        q = q.order_by(desc(ScheduledMessage.created_at), desc(ScheduledMessage.id))
    rows = q.limit(limit).all()
    pending_count = (
        db.query(ScheduledMessage)
        .filter(
            ScheduledMessage.status == "pending",
            *([] if is_admin else [ScheduledMessage.owner_user_id == current_user.id]),
        )
        .count()
    )
    return {
        "items": [_serialize_scheduled(r) for r in rows],
        "pending_count": pending_count,
    }


@router.delete("/{msg_id}")
def cancel_scheduled_message(
    msg_id: int,
    current_user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = db.query(ScheduledMessage).filter(ScheduledMessage.id == msg_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Không tìm thấy lịch gửi tin.")
    is_admin = get_user_permissions(current_user)["is_admin"]
    if not is_admin and row.owner_user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Bạn chỉ được hủy lịch gửi do mình tạo.")
    if row.status != "pending":
        raise HTTPException(status_code=400, detail="Chỉ có thể hủy tin nhắn đang ở trạng thái chờ gửi.")
    row.status = "cancelled"
    db.commit()
    return {"ok": True, "id": msg_id}


@router.post("/dispatch-due")
def dispatch_due_now(
    current_user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Cho phép gửi ngay các tin nhắn đã đến giờ hẹn mà không cần đợi nhịp cron 15 phút."""
    if not (has_tab_access(current_user, "remind") or get_user_permissions(current_user)["is_admin"]):
        raise HTTPException(status_code=403, detail="Không có quyền thực hiện.")
    res = dispatch_due_scheduled_messages(db=db, dry_run=False)
    return {"ok": True, **res}
