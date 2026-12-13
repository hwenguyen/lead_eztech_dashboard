"""
ETL B2B/B2C Learner: Đọc các hội thoại gắn tag B2B / B2C từ Neon DB,
rút trích Flow nhắn tin, cách khai thác nhu cầu, xử lý case và mẫu giải pháp / SOW
vào bảng `knowledge_chunks` (category='b2b_b2c').

Chạy độc lập với FastAPI/Pydantic bằng `requirements-etl.txt`.
Hỗ trợ `--backfill` để học toàn bộ dữ liệu B2B/B2C lịch sử hoặc chạy định kỳ hằng tuần.
"""

import argparse
import html
import json
import logging
import os
import re
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

import requests
from dotenv import load_dotenv
from sqlalchemy import desc
from sqlalchemy.orm import Session

from database.db import SessionLocal
from database.models import DimLead, FactLeadActivity, KnowledgeChunk, RawConversation, get_vn_now
from etl.ai_autolearn import (
    GENERATION_MODELS,
    _embed_batch,
    _get_config,
    _resolve_gemini_key,
    _set_config,
    is_duplicate_case,
)
from etl.utils import resolve_canonical_page_name

load_dotenv(".env.local")
load_dotenv(".env")

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("B2bB2cLearner")

B2B_FLOW_DOC_NAME = "Flow Nhắn Tin & Tư Vấn B2B/B2C (AI Học Từ Hội Thoại)"
B2B_CASE_DOC_NAME = "Case Study & Giải Pháp B2B/B2C Thực Tế (AI Tự Học)"
B2B_SEEN_CONVS_KEY = "ai_b2b_b2c_seen_convs"
B2B_LAST_RUN_KEY = "ai_b2b_b2c_last_run"
MAX_B2B_B2C_CHUNKS = 80
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?84|0)\d[\d\s\.\-]{7,10}\d(?!\d)")


def _clean_msg_text(raw_val: Any, max_len: int = 320) -> str:
    txt = html.unescape(str(raw_val or ""))
    txt = re.sub(r"<br\s*/?>", " ", txt, flags=re.IGNORECASE)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    if not txt:
        return ""
    return _PHONE_RE.sub("[SĐT]", txt)[:max_len]


def _format_b2b_b2c_transcript(
    msgs: List[Dict[str, Any]],
    max_head: int = 18,
    max_tail: int = 34,
) -> str:
    """Làm sạch hội thoại và giữ cả phần đầu (khai thác nhu cầu) lẫn phần cuối (đề xuất/chốt)."""
    if not isinstance(msgs, list):
        return ""
    msgs_sorted = sorted(
        [m for m in msgs if isinstance(m, dict)],
        key=lambda m: str(m.get("inserted_at") or m.get("created_at") or ""),
    )
    cleaned_lines: List[str] = []
    for m in msgs_sorted:
        txt = _clean_msg_text(m.get("message") or m.get("original_message"))
        if not txt:
            continue
        raw_role = str(m.get("role") or "").strip().lower()
        sender = "Khách" if raw_role in ("khách hàng", "khach hang", "customer", "user") else "Sale/Admin"
        cleaned_lines.append(f"{sender}: {txt}")

    if len(cleaned_lines) > max_head + max_tail:
        omitted = len(cleaned_lines) - (max_head + max_tail)
        cleaned_lines = (
            cleaned_lines[:max_head]
            + [f"... [lược bớt {omitted} tin ở giữa] ..."]
            + cleaned_lines[-max_tail:]
        )
    return "\n".join(cleaned_lines)


def _call_gemini_extract_b2b_b2c(convs_text: str, kind: str, api_key: str) -> List[str]:
    """Dùng Gemini rút trích Flow nhắn tin hoặc Case Study B2B/B2C ẩn danh dạng JSON array."""
    if kind == "flow":
        instruction = (
            "Hãy phân tích các đoạn hội thoại thật gắn tag B2B/B2C của EzTech dưới đây và rút trích từ 4 đến 6 quy tắc/FLOW NHẮN TIN & TƯ VẤN chuẩn mực nhất.\n"
            "Tập trung làm rõ:\n"
            "1. Flow mở đầu, cách đặt câu hỏi khai thác nhu cầu doanh nghiệp/cá nhân (dữ liệu nguồn, công cụ đang dùng, số lượng nhân sự/báo cáo, nỗi đau).\n"
            "2. Cách định hướng giải pháp (Excel + Power Query vs Power BI vs Tool tự động hóa vs Đào tạo In-house/Combo) sao cho tối ưu chi phí và dễ triển khai.\n"
            "3. Cách hẹn gửi file mẫu/demo, báo chi phí sơ bộ, chốt Scope of Work (SOW) & xử lý từ chối.\n"
            "4. Giọng văn, cách xưng hô và cấu trúc nhắn tin đặc trưng của team EzTech."
        )
    else:
        instruction = (
            "Hãy rút trích tối đa 6 CASE STUDY / BÀI TOÁN THỰC TẾ hay nhất từ các hội thoại B2B/B2C dưới đây.\n"
            "Mỗi phần tử trong JSON array viết cô đọng, đầy đủ theo đúng khung:\n"
            "'Phân loại (B2B/B2C) & Ngành | Bài toán & Nhu cầu khách hàng | Giải pháp đề xuất | Scope of Work (SOW) & Deliverables mẫu | Cách Sale tư vấn/xử lý case'"
        )

    prompt = (
        f"{instruction}\n\n"
        "QUY TẮC BẮT BUỘC:\n"
        "- TUYỆT ĐỐI KHÔNG chứa tên riêng khách hàng, tên công ty cụ thể dễ nhận diện, SĐT hoặc thông tin cá nhân.\n"
        "- Không bịa thêm tính năng hay giá tiền không xuất hiện trong hội thoại; chỉ giữ tri thức tư vấn, kỹ thuật và cách xử lý thực tế.\n"
        "- Trả về DUY NHẤT 1 JSON array gồm các chuỗi văn bản tiếng Việt thuần (mỗi chuỗi 1 mục rõ ràng). Nếu không rút trích được mục nào giá trị, trả về [].\n\n"
        f"[DỮ LIỆU HỘI THOẠI B2B / B2C]\n{convs_text}"
    )

    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.25,
            "maxOutputTokens": 3000,
            "thinkingConfig": {"thinkingBudget": 0},
        },
    }
    base_url = (os.getenv("GEMINI_API_BASE_URL") or "https://generativelanguage.googleapis.com").strip().rstrip("/")
    for model_name in GENERATION_MODELS:
        url = f"{base_url}/v1beta/models/{model_name}:generateContent?key={api_key}"
        try:
            resp = requests.post(url, json=payload, timeout=30)
            if resp.status_code == 400 and "thinking" in resp.text.lower():
                no_think = {**payload, "generationConfig": {"temperature": 0.25, "maxOutputTokens": 3000}}
                resp = requests.post(url, json=no_think, timeout=30)
            if resp.status_code == 200:
                parts = (resp.json().get("candidates") or [{}])[0].get("content", {}).get("parts") or []
                raw = "".join(p.get("text", "") for p in parts).strip()
                m = re.search(r"\[.*\]", raw, flags=re.S)
                if m:
                    items = json.loads(m.group(0))
                    if isinstance(items, list):
                        return [str(x).strip() for x in items if str(x).strip()]
                return []
            logger.warning(f"Gemini extract {kind} HTTP {resp.status_code} on {model_name}: {resp.text[:160]}")
        except Exception as e:
            logger.warning(f"Gemini B2B/B2C extract fallback on {model_name}: {e}")
    return []


def _batch_transcript_blocks(blocks: List[str], max_chars: int = 16000, max_items: int = 7) -> List[str]:
    batches: List[str] = []
    cur: List[str] = []
    cur_len = 0
    for blk in blocks:
        if cur and (cur_len + len(blk) > max_chars or len(cur) >= max_items):
            batches.append("\n\n".join(cur))
            cur = []
            cur_len = 0
        cur.append(blk)
        cur_len += len(blk)
    if cur:
        batches.append("\n\n".join(cur))
    return batches


def _store_learned_chunks(
    db: Session,
    doc_name: str,
    texts: List[str],
    api_key: str,
    replace_existing: bool = False,
) -> int:
    clean_texts = [t.strip() for t in texts if t and len(t.strip()) >= 40]
    if not clean_texts:
        return 0
    existing_items: List[Tuple[str, Optional[List[float]]]] = []
    if replace_existing:
        db.query(KnowledgeChunk).filter(
            KnowledgeChunk.category == "b2b_b2c",
            KnowledgeChunk.doc_name == doc_name,
        ).delete(synchronize_session=False)
    else:
        existing_rows = (
            db.query(KnowledgeChunk.content, KnowledgeChunk.embedding)
            .filter(
                KnowledgeChunk.category == "b2b_b2c",
                KnowledgeChunk.doc_name == doc_name,
            )
            .order_by(desc(KnowledgeChunk.id))
            .limit(MAX_B2B_B2C_CHUNKS)
            .all()
        )
        existing_items = [
            (c or "", emb if isinstance(emb, list) else None)
            for c, emb in existing_rows
            if c
        ]

    embeddings = _embed_batch(clean_texts, api_key)
    doc_id = f"doc_{uuid.uuid4().hex[:10]}"
    added = 0
    for txt, emb in zip(clean_texts, embeddings):
        if is_duplicate_case(txt, emb, existing_items):
            logger.info(f"Bỏ qua B2B/B2C chunk trùng lặp: {txt.splitlines()[0][:80]}")
            continue
        db.add(
            KnowledgeChunk(
                doc_id=doc_id,
                doc_name=doc_name,
                category="b2b_b2c",
                chunk_index=added,
                content=txt,
                embedding=emb,
                created_by="b2b_b2c_learner_etl",
            )
        )
        existing_items.append((txt, emb if isinstance(emb, list) else None))
        added += 1
    return added


def run_b2b_b2c_learn(
    db: Session,
    days_back: int = 7,
    max_b2b: int = 15,
    max_b2c: int = 20,
    backfill: bool = False,
    force: bool = False,
) -> int:
    now_vn = get_vn_now()
    today_str = now_vn.strftime("%Y-%m-%d")

    if not force and not backfill:
        last_run = _get_config(db, B2B_LAST_RUN_KEY)
        if last_run:
            try:
                if (now_vn.date() - datetime.strptime(last_run, "%Y-%m-%d").date()).days < 6:
                    logger.info(f"Bỏ qua B2B/B2C learn (lần chạy gần nhất: {last_run}).")
                    return 0
            except ValueError:
                pass

    api_key = _resolve_gemini_key(db)
    if not api_key:
        logger.warning("Chưa cấu hình GEMINI_API_KEY, bỏ qua B2B/B2C learn.")
        return 0

    try:
        seen_ids: List[str] = json.loads(_get_config(db, B2B_SEEN_CONVS_KEY) or "[]")
        if not isinstance(seen_ids, list):
            seen_ids = []
    except Exception:
        seen_ids = []
    seen_set = set(seen_ids)

    cutoff = now_vn - timedelta(days=days_back)
    base_filter = [~FactLeadActivity.conversation_id.like("pzl_g_%")]
    if not backfill:
        base_filter.append(FactLeadActivity.updated_at >= cutoff)

    b2b_q = (
        db.query(
            FactLeadActivity.conversation_id,
            DimLead.page_id,
            FactLeadActivity.status_tag,
            FactLeadActivity.message_count,
        )
        .join(DimLead, FactLeadActivity.lead_id == DimLead.id)
        .filter(*base_filter, FactLeadActivity.status_tag.ilike("%b2b%"))
        .order_by(desc(FactLeadActivity.message_count), desc(FactLeadActivity.updated_at))
        .limit(max_b2b * 3)
        .all()
    )
    b2c_q = (
        db.query(
            FactLeadActivity.conversation_id,
            DimLead.page_id,
            FactLeadActivity.status_tag,
            FactLeadActivity.message_count,
        )
        .join(DimLead, FactLeadActivity.lead_id == DimLead.id)
        .filter(
            *base_filter,
            FactLeadActivity.status_tag.ilike("%b2c%"),
            ~FactLeadActivity.status_tag.ilike("%b2b%"),
            FactLeadActivity.message_count >= 15,
        )
        .order_by(
            desc(FactLeadActivity.message_count) if backfill else desc(FactLeadActivity.updated_at)
        )
        .limit(max_b2c * 3)
        .all()
    )

    selected_meta: Dict[str, Tuple[str, str, str]] = {}
    b2b_selected = 0
    for cid, pid, tag, _ in b2b_q:
        if not cid or (not backfill and cid in seen_set):
            continue
        selected_meta[cid] = ("B2B", resolve_canonical_page_name(pid) or str(pid or ""), str(tag or "B2B"))
        b2b_selected += 1
        if b2b_selected >= max_b2b:
            break

    b2c_selected = 0
    for cid, pid, tag, _ in b2c_q:
        if not cid or cid in selected_meta or (not backfill and cid in seen_set):
            continue
        selected_meta[cid] = ("B2C", resolve_canonical_page_name(pid) or str(pid or ""), str(tag or "B2C"))
        b2c_selected += 1
        if b2c_selected >= max_b2c:
            break

    if not selected_meta:
        logger.info("Không có hội thoại B2B/B2C mới cần học.")
        _set_config(db, B2B_LAST_RUN_KEY, today_str)
        db.commit()
        return 0

    raw_rows = (
        db.query(RawConversation.pancake_id, RawConversation.payload["messages"])
        .filter(RawConversation.pancake_id.in_(list(selected_meta.keys())))
        .all()
    )
    raw_msg_map = {cid: msgs for cid, msgs in raw_rows}

    transcript_blocks: List[str] = []
    processed_ids: List[str] = []
    # Ưu tiên đưa nhóm B2B lên đầu để extract flow chính xác
    ordered_cids = sorted(
        selected_meta.keys(),
        key=lambda c: 0 if selected_meta[c][0] == "B2B" else 1,
    )
    for cid in ordered_cids:
        processed_ids.append(cid)
        msgs = raw_msg_map.get(cid)
        if isinstance(msgs, str):
            try:
                msgs = json.loads(msgs)
            except Exception:
                msgs = []
        if not isinstance(msgs, list) or len(msgs) < 4:
            continue
        transcript = _format_b2b_b2c_transcript(msgs)
        if len(transcript) < 120:
            continue
        segment, pname, tag = selected_meta[cid]
        transcript_blocks.append(f"=== [{segment} | Page: {pname} | Tag: {tag}] ===\n{transcript}")

    added_chunks = 0
    if transcript_blocks:
        batches = _batch_transcript_blocks(transcript_blocks)
        has_flow_doc = (
            db.query(KnowledgeChunk.id)
            .filter(
                KnowledgeChunk.category == "b2b_b2c",
                KnowledgeChunk.doc_name == B2B_FLOW_DOC_NAME,
            )
            .first()
            is not None
        )
        if backfill or not has_flow_doc or b2b_selected >= 3:
            flow_items = _call_gemini_extract_b2b_b2c(batches[0], "flow", api_key)
            added_chunks += _store_learned_chunks(
                db,
                B2B_FLOW_DOC_NAME,
                flow_items,
                api_key,
                replace_existing=bool(backfill or not has_flow_doc),
            )

        case_items: List[str] = []
        for batch in batches:
            extracted = _call_gemini_extract_b2b_b2c(batch, "cases", api_key)
            case_items.extend(extracted)
        if case_items:
            added_chunks += _store_learned_chunks(
                db,
                B2B_CASE_DOC_NAME,
                case_items,
                api_key,
                replace_existing=bool(backfill),
            )

        # Giới hạn tổng số chunk tự học B2B/B2C để giữ nhẹ Neon Storage
        all_auto = (
            db.query(KnowledgeChunk.id)
            .filter(
                KnowledgeChunk.category == "b2b_b2c",
                KnowledgeChunk.created_by == "b2b_b2c_learner_etl",
            )
            .order_by(desc(KnowledgeChunk.id))
            .all()
        )
        if len(all_auto) > MAX_B2B_B2C_CHUNKS:
            stale_ids = [row_id for (row_id,) in all_auto[MAX_B2B_B2C_CHUNKS:]]
            db.query(KnowledgeChunk).filter(KnowledgeChunk.id.in_(stale_ids)).delete(synchronize_session=False)

    if transcript_blocks and added_chunks == 0:
        logger.warning(
            "Không trích xuất được chunk nào dù đã có hội thoại (có thể do lỗi Gemini API); giữ nguyên seen_ids và last_run để thử lại ở lượt sau."
        )
        return 0

    merged_seen = list(dict.fromkeys(seen_ids + processed_ids))[-500:]
    _set_config(db, B2B_SEEN_CONVS_KEY, json.dumps(merged_seen))
    _set_config(db, B2B_LAST_RUN_KEY, today_str)
    db.commit()
    logger.info(
        f"B2B/B2C learn hoàn tất: đọc {len(processed_ids)} hội thoại "
        f"(B2B={b2b_selected}, B2C={b2c_selected}), thêm {added_chunks} chunk vào RAG."
    )
    return added_chunks


def main():
    parser = argparse.ArgumentParser(description="Learn B2B/B2C sales flows & case studies into RAG")
    parser.add_argument("--days", type=int, default=7, help="Số ngày quét ngược về trước (chế độ định kỳ)")
    parser.add_argument("--max-b2b", type=int, default=15, help="Số hội thoại B2B tối đa")
    parser.add_argument("--max-b2c", type=int, default=20, help="Số hội thoại B2C tối đa")
    parser.add_argument("--backfill", action="store_true", help="Học lại từ toàn bộ dữ liệu B2B/B2C lịch sử")
    parser.add_argument("--force", action="store_true", help="Bỏ qua giới hạn 6 ngày giữa 2 lần chạy")
    args = parser.parse_args()

    with SessionLocal() as db:
        run_b2b_b2c_learn(
            db,
            days_back=args.days,
            max_b2b=args.max_b2b,
            max_b2c=args.max_b2c,
            backfill=args.backfill,
            force=args.force,
        )


if __name__ == "__main__":
    main()
