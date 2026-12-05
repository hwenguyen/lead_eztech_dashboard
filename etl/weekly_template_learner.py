"""
ETL Weekly Template Learner: Hàng tuần đọc lại toàn bộ tin nhắn lead mới trong 7 ngày qua,
rút trích những mẫu tin nhắn/kịch bản mới hiệu quả (không trùng mẫu sẵn có)
và tự động thêm vào Kho tin nhắn mẫu (`MESSAGE_TEMPLATES_JSON` trong `app_configs`).

Chạy độc lập bằng `requirements-etl.txt` (không phụ thuộc FastAPI/Pydantic).
"""

import argparse
import json
import logging
import os
import re
import uuid
from datetime import timedelta
from typing import Any, Dict, List, Set, Tuple

import requests
from dotenv import load_dotenv
from sqlalchemy import desc
from sqlalchemy.orm import Session

from database.db import SessionLocal
from database.models import AppConfig, DimLead, FactLeadActivity, RawConversation, get_vn_now
from etl.ai_autolearn import (
    GENERATION_MODELS,
    _get_config,
    _resolve_gemini_key,
    _set_config,
    clean_and_mask_messages,
)

load_dotenv(".env.local")
load_dotenv(".env")

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("WeeklyTemplateLearner")

MESSAGE_TEMPLATES_CONFIG_KEY = "MESSAGE_TEMPLATES_JSON"
LAST_WEEKLY_RUN_KEY = "ai_weekly_templates_last_run"

VALID_CATEGORIES = [
    "Tư vấn / Khai thác",
    "Remind Lead",
    "Chăm sóc Học viên",
    "Nhắc học phí / Công nợ",
    "Ưu đãi / Khai giảng",
    "Khác",
]


def _read_template_store(db: Session) -> Tuple[List[Dict[str, Any]], List[str]]:
    raw = _get_config(db, MESSAGE_TEMPLATES_CONFIG_KEY)
    if not raw:
        return [], []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [x for x in parsed if isinstance(x, dict) and x.get("id")], []
        if isinstance(parsed, dict):
            items = parsed.get("templates") if isinstance(parsed.get("templates"), list) else []
            dismissed = parsed.get("dismissed_defaults") if isinstance(parsed.get("dismissed_defaults"), list) else []
            return [x for x in items if isinstance(x, dict) and x.get("id")], [str(x) for x in dismissed if x]
    except Exception:
        pass
    return [], []


def _write_template_store(db: Session, items: List[Dict[str, Any]], dismissed: List[str]) -> None:
    payload = json.dumps(
        {"templates": items, "dismissed_defaults": list(dict.fromkeys(dismissed))},
        ensure_ascii=False,
    )
    _set_config(db, MESSAGE_TEMPLATES_CONFIG_KEY, payload)


def _norm_text(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def _call_gemini_extract_templates(
    convs_text: str,
    existing_titles: List[str],
    api_key: str,
) -> List[Dict[str, str]]:
    existing_block = "\n".join(f"- {t}" for t in existing_titles[:30]) or "- (chưa có)"
    prompt = (
        "Bạn là chuyên gia tối ưu kịch bản Sale & Chăm sóc Khách hàng của EzTech Việt Nam.\n"
        "Dưới đây là toàn bộ tin nhắn giữa Sale và các Lead mới trong 7 ngày vừa qua.\n"
        "Nhiệm vụ: Tìm ra tối đa 3 kịch bản / mẫu tin nhắn MỚI hay nhất mà Sale thực tế đang dùng hiệu quả "
        "(giúp khách trả lời, giải quyết từ chối mới, chăm sóc hoặc chốt đơn) nhưng CHƯA TRÙNG LẶP với danh sách mẫu đã có bên dưới.\n\n"
        f"[DANH SÁCH MẪU ĐÃ CÓ TRONG KHO — KHÔNG TẠO TRÙNG]\n{existing_block}\n\n"
        "QUY TẮC BẮT BUỘC CHO MỖI MẪU MỚI:\n"
        "1. TUYỆT ĐỐI KHÔNG chứa tên riêng khách hàng, SĐT, link zoom cá nhân hoặc ngày cụ thể dễ lỗi thời.\n"
        "2. Thay chỗ xưng hô bằng biến `{gender_title}` (đầu câu/viết hoa), `{gender_title_lower}` (trong câu: anh/chị/em), `{name}` (sau xưng hô nếu cần) và người nhắn xưng `em` để hệ thống tự đổi ngôi xưng khi copy.\n"
        "3. `category` BẮT BUỘC thuộc đúng 1 trong các giá trị: "
        + ", ".join(f'"{c}"' for c in VALID_CATEGORIES)
        + ".\n"
        "4. Trả về DUY NHẤT 1 JSON array gồm các object: "
        '[{"title": "Tên ngắn gọn dễ tìm", "category": "...", "content": "Nội dung tin nhắn mẫu..."}]. '
        "Nếu không có kịch bản mới nào thực sự khác biệt với kho đã có, trả về [].\n\n"
        f"[HỘI THOẠI LEAD MỚI TRONG TUẦN]\n{convs_text}"
    )

    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.25,
            "maxOutputTokens": 2500,
            "thinkingConfig": {"thinkingBudget": 0},
        },
    }
    base_url = (os.getenv("GEMINI_API_BASE_URL") or "https://generativelanguage.googleapis.com").strip().rstrip("/")
    for model_name in GENERATION_MODELS:
        url = f"{base_url}/v1beta/models/{model_name}:generateContent?key={api_key}"
        try:
            resp = requests.post(url, json=payload, timeout=25)
            if resp.status_code == 400 and "thinking" in resp.text.lower():
                no_think = {**payload, "generationConfig": {"temperature": 0.25, "maxOutputTokens": 2500}}
                resp = requests.post(url, json=no_think, timeout=25)
            if resp.status_code == 200:
                parts = (resp.json().get("candidates") or [{}])[0].get("content", {}).get("parts") or []
                raw = "".join(p.get("text", "") for p in parts).strip()
                m = re.search(r"\[.*\]", raw, flags=re.S)
                if m:
                    parsed = json.loads(m.group(0))
                    if isinstance(parsed, list):
                        out: List[Dict[str, str]] = []
                        for item in parsed:
                            if not isinstance(item, dict):
                                continue
                            t = str(item.get("title") or "").strip()
                            c = str(item.get("content") or "").strip()
                            cat = str(item.get("category") or "Khác").strip()
                            if cat not in VALID_CATEGORIES:
                                cat = "Khác"
                            if t and len(c) >= 25:
                                out.append({"title": t[:150], "category": cat, "content": c[:3500]})
                        return out[:3]
                return []
        except Exception as e:
            logger.warning(f"Weekly template Gemini fallback on {model_name}: {e}")
    return []


def run_weekly_template_learn(
    db: Session,
    days_back: int = 7,
    max_convs: int = 25,
    force: bool = False,
) -> int:
    now_vn = get_vn_now()
    today_str = now_vn.strftime("%Y-%m-%d")

    if not force:
        last_run = _get_config(db, LAST_WEEKLY_RUN_KEY)
        if last_run:
            try:
                from datetime import datetime
                last_dt = datetime.strptime(last_run, "%Y-%m-%d")
                if (now_vn.replace(tzinfo=None) - last_dt).days < 6:
                    logger.info(f"Bỏ qua weekly template learn (lần chạy gần nhất: {last_run}).")
                    return 0
            except ValueError:
                pass

    api_key = _resolve_gemini_key(db)
    if not api_key:
        logger.warning("Chưa cấu hình GEMINI_API_KEY, bỏ qua weekly template learn.")
        return 0

    cutoff = now_vn - timedelta(days=days_back)
    acts = (
        db.query(
            FactLeadActivity.conversation_id,
            FactLeadActivity.status_tag,
            FactLeadActivity.message_count,
        )
        .join(DimLead, FactLeadActivity.lead_id == DimLead.id)
        .filter(
            ~FactLeadActivity.conversation_id.like("pzl_g_%"),
            (DimLead.first_created_at >= cutoff) | (FactLeadActivity.updated_at >= cutoff),
        )
        .order_by(desc(FactLeadActivity.message_count), desc(FactLeadActivity.updated_at))
        .limit(max_convs * 3)
        .all()
    )
    if not acts:
        logger.info(f"Không có hội thoại lead mới trong {days_back} ngày qua.")
        _set_config(db, LAST_WEEKLY_RUN_KEY, today_str)
        db.commit()
        return 0

    # Ưu tiên lead đã chốt hoặc tương tác sâu trước
    def _priority(row: Tuple[str, Any, Any]) -> Tuple[int, int]:
        tag = str(row[1] or "").lower()
        score = 2 if "học viên" in tag else (1 if any(k in tag for k in ("quan tâm", "remind", "gửi tt")) else 0)
        return (score, int(row[2] or 0))

    sorted_acts = sorted(acts, key=_priority, reverse=True)
    target_cids = [cid for cid, _, _ in sorted_acts[:max_convs]]

    raw_rows = (
        db.query(RawConversation.pancake_id, RawConversation.payload["messages"])
        .filter(RawConversation.pancake_id.in_(target_cids))
        .all()
    )
    msg_by_cid = {cid: msgs for cid, msgs in raw_rows}

    transcripts: List[str] = []
    for cid, tag, _ in sorted_acts[:max_convs]:
        msgs = msg_by_cid.get(cid)
        if isinstance(msgs, str):
            try:
                msgs = json.loads(msgs)
            except Exception:
                msgs = []
        if not isinstance(msgs, list) or len(msgs) < 4:
            continue
        cleaned = clean_and_mask_messages(msgs, max_msgs=20)
        if len(cleaned) >= 120:
            tag_label = f" (Tag: {tag})" if tag else ""
            transcripts.append(f"=== Hội thoại{tag_label} ===\n{cleaned}")
        if len(transcripts) >= 15:
            break

    if not transcripts:
        logger.info("Không đủ hội thoại có nội dung dài để rút trích kịch bản.")
        _set_config(db, LAST_WEEKLY_RUN_KEY, today_str)
        db.commit()
        return 0

    items, dismissed = _read_template_store(db)
    existing_titles: List[str] = [str(t.get("title") or "") for t in items]
    existing_norm_titles: Set[str] = {_norm_text(t) for t in existing_titles}
    existing_norm_contents: Set[str] = {_norm_text(str(t.get("content") or ""))[:140] for t in items}

    candidates = _call_gemini_extract_templates("\n\n".join(transcripts), existing_titles, api_key)
    added_count = 0
    now_label = now_vn.strftime("%d/%m")
    now_str = now_vn.strftime("%Y-%m-%d %H:%M")

    for cand in candidates:
        nt = _norm_text(cand["title"])
        nc = _norm_text(cand["content"])[:140]
        if nt in existing_norm_titles or nc in existing_norm_contents:
            continue
        items.insert(
            0,
            {
                "id": f"tpl_wk_{uuid.uuid4().hex[:8]}",
                "title": cand["title"],
                "category": cand["category"],
                "content": cand["content"],
                "created_by": f"AI Học Tuần ({now_label})",
                "updated_at": now_str,
            },
        )
        existing_norm_titles.add(nt)
        existing_norm_contents.add(nc)
        added_count += 1

    if added_count > 0:
        _write_template_store(db, items, dismissed)
    _set_config(db, LAST_WEEKLY_RUN_KEY, today_str)
    db.commit()
    logger.info(f"Weekly template learn hoàn tất: đọc {len(transcripts)} hội thoại, thêm {added_count} mẫu mới.")
    return added_count


def main():
    parser = argparse.ArgumentParser(description="Weekly extract new message templates from recent lead chats")
    parser.add_argument("--days", type=int, default=7, help="Số ngày đọc lại tin nhắn lead (mặc định 7)")
    parser.add_argument("--limit", type=int, default=25, help="Số hội thoại tối đa mỗi tuần")
    parser.add_argument("--force", action="store_true", help="Bắt buộc chạy bỏ qua kiểm tra 6 ngày")
    args = parser.parse_args()

    with SessionLocal() as db:
        run_weekly_template_learn(db, days_back=args.days, max_convs=args.limit, force=args.force)


if __name__ == "__main__":
    main()
