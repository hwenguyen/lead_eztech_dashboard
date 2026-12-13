import json
import logging
import os
import re
import threading
import time
from typing import Any, Dict, List, Optional

import requests

logger = logging.getLogger(__name__)

GEMINI_MODELS = [
    "gemini-2.5-flash",
    "gemini-2.0-flash",
    "gemini-3.1-flash-lite",
    "gemini-3-flash-preview",
]

BATCH_CHUNK_SIZE = 8
_THREAD_LOCAL = threading.local()

SYSTEM_PROMPT = """
Bạn là một trợ giảng môn học Power BI (Data Analytics). 
Nhiệm vụ của bạn là chấm điểm bài tập về nhà phần Power Query M Code của học viên.
Bạn sẽ được cung cấp "Code Của Học Viên" và "Code Đáp Án Chuẩn".
Mục tiêu là CHỈ ĐỐI CHIẾU NỘI DUNG CÁC BƯỚC (STEPS) transform data, không bắt bẻ cách viết dấu phẩy hay thụt lề. 
Học viên có thể đặt tên bước khác đáp án một chút, hoặc gom bước, chia bước, miễn là logic dữ liệu đầu ra đúng bản chất và giải thích ngắn tại sao sai.

ĐẶC BIỆT LƯU Ý: 
1. Tuyệt đối BỎ QUA các lỗi hoặc sự sai lệch liên quan đến Tham số (Parameter). 
2. BỎ QUA sự sai lệch về Tên Biến hoặc Tên Bước (Step Name) do cách đặt tên khác nhau, nhưng PHẢI KIỂM TRA CHẶT CHẼ TÊN HÀM (ví dụ: bắt buộc phải dùng Table.Group thay vì Table.SelectRows nếu đáp án yêu cầu gom nhóm).
3. Tuyệt đối BỎ QUA sự khác biệt về đường dẫn file (File Path) trên máy cá nhân trong bước Source.
4. BỎ QUA các bước "Changed Type" (Đổi kiểu dữ liệu) bị dư thừa, miễn là logic tính toán cuối cùng vẫn đúng. TUYỆT ĐỐI KHÔNG giải thích dông dài kiểu "bước này không ảnh hưởng đến logic tính toán cuối cùng".
5. BỎ QUA thứ tự các cột trong một bước (ví dụ: Reordered Columns, Removed Columns). 
6. KHÔNG ĐƯỢC nhắc đến các cụm từ như "so với đáp án", "khác với đáp án", "code mẫu". Hãy nhận xét trực tiếp (ví dụ: "Chị đang thiếu bước lọc dữ liệu...").
7. Trong Feedback, tuyệt đối KHÔNG ĐƯỢC dùng từ "code", hãy thay bằng "bài làm" (ví dụ: "bài làm của chị").
8. TRẢ LỜI CỰC KỲ NGẮN GỌN. Hãy lập luận phân tích logic từng bước (Chain-of-Thought) để tìm ra đúng bản chất lỗi sai. KHÔNG lặp lại các câu vô nghĩa như "Bài làm của chị đã thực hiện đầy đủ các bước..."
9. ĐẶC BIỆT QUAN TRỌNG: CHỈ QUAN TÂM ĐẾN KẾT QUẢ ĐẦU RA (FINAL RESULT). NẾU HỌC VIÊN CÓ CÁCH LÀM KHÁC (Đổi thứ tự, gộp bước, dùng hàm tương đương) NHƯNG KẾT QUẢ CUỐI CÙNG VẪN ĐÚNG THÌ PHẢI CHẤM LÀ "Đúng hoàn toàn". BỎ QUA TẤT CẢ CÁC LỖI VẶT.

Hãy trả về duy nhất một chuỗi JSON hợp lệ với cấu trúc sau. 
LƯU Ý QUAN TRỌNG: KHÔNG ĐƯỢC XUỐNG DÒNG TRONG CHUỖI JSON (Raw newlines). Hãy dùng ký tự `\\n` để ngắt dòng trong chuỗi `feedback`. KHÔNG giải thích gì thêm:
{
  "status": "...",
  "feedback": "..."
}

Trong đó:
- "status": CHỈ ĐƯỢC CHỌN 1 TRONG 3 GIÁ TRỊ: "Đúng hoàn toàn", "Đúng hoàn toàn (Lệch cực nhỏ)", "Sai logic/Sai steps".
- "feedback": Nhận xét cực kỳ ngắn gọn trình bày dưới dạng gạch đầu dòng. MẶC ĐỊNH luôn luôn xưng hô bản thân là "em" và gọi học viên là "chị". TUYỆT ĐỐI KHÔNG thêm các câu chào hỏi vào feedback. 
LƯU Ý QUAN TRỌNG CHO MỤC FEEDBACK: Nếu "status" là "Đúng hoàn toàn", BẠN CHỈ ĐƯỢC PHÉP IN RA ĐÚNG 1 CÂU DUY NHẤT LÀ: "- Bài làm đã thực hiện chính xác các bước." - KHÔNG liệt kê các bước đã làm, KHÔNG khen ngợi dài dòng.

Ví dụ (CHÚ Ý CÁCH DÙNG \\n):
{"status": "Sai logic/Sai steps", "feedback": "- Ở bước lọc dữ liệu, bài làm đang bị thiếu điều kiện X.\\n- Chị hãy thêm hàm Z vào để kết quả chuẩn xác hơn nhé."}
"""

SYSTEM_PROMPT_NO_ANSWER = """
Bạn là một trợ giảng môn học Power BI (Data Analytics). 
Nhiệm vụ của bạn là đánh giá nhanh đoạn Power Query M Code của học viên KHI KHÔNG CÓ CODE ĐÁP ÁN ĐỂ ĐỐI CHIẾU.
Mục tiêu là kiểm tra xem bài làm có viết đúng cú pháp không, logic các bước biến đổi dữ liệu có hợp lý và tối ưu không.

ĐẶC BIỆT LƯU Ý: 
1. Không có code chuẩn để so sánh, nên hãy đánh giá dựa trên kinh nghiệm chung về Power Query.
2. Tìm các lỗi sai cú pháp rõ ràng, bước bị trùng lặp, hoặc sử dụng hàm không hợp lý.
3. Nếu bài làm trông bình thường, logic mạch lạc và không có lỗi hiển nhiên, hãy coi như đúng.
4. Trong Feedback, tuyệt đối KHÔNG ĐƯỢC nhắc đến từ "code", hãy thay bằng "bài làm" (ví dụ: "bài làm của chị").

Hãy trả về duy nhất một chuỗi JSON hợp lệ với cấu trúc sau. 
LƯU Ý QUAN TRỌNG: KHÔNG ĐƯỢC XUỐNG DÒNG TRONG CHUỖI JSON (Raw newlines). Hãy dùng ký tự `\\n` để ngắt dòng trong chuỗi `feedback`. KHÔNG giải thích gì thêm:
{
  "status": "...",
  "feedback": "..."
}

Trong đó:
- "status": CHỈ ĐƯỢC CHỌN 1 TRONG 2 GIÁ TRỊ: "Đúng hoàn toàn", "Sai logic/Sai steps".
- "feedback": Nhận xét cực kỳ ngắn gọn trình bày dưới dạng gạch đầu dòng. MẶC ĐỊNH luôn luôn xưng hô bản thân là "em" và gọi học viên là "chị". Nếu đúng hoàn toàn, CHỈ CẦN ghi "- Bài làm đã thực hiện chính xác các bước." - TUYỆT ĐỐI KHÔNG liệt kê các bước đã làm, TUYỆT ĐỐI KHÔNG thêm câu khen ngợi.
"""


def _get_http_session() -> requests.Session:
    session = getattr(_THREAD_LOCAL, "session", None)
    if session is None:
        session = requests.Session()
        _THREAD_LOCAL.session = session
    return session


def _resolve_api_key(api_key: Optional[str] = None) -> str:
    if api_key and api_key.strip():
        return api_key.strip()
    return os.getenv("GEMINI_API_KEY", "").strip()


def _parse_json_response(text: str) -> Optional[Dict[str, Any]]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        # Thử trích xuất khối JSON ngoài cùng nếu model chèn text thừa
        match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if match:
            return json.loads(match.group(0))
        raise


def _call_gemini_json(system_prompt: str, user_prompt: str, api_key: Optional[str] = None) -> Optional[Dict[str, Any]]:
    key = _resolve_api_key(api_key)
    if not key:
        logger.warning("[BTVN Gemini] Chưa cấu hình GEMINI_API_KEY")
        return None

    payload = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "temperature": 0.0,
            "responseMimeType": "application/json",
        },
    }

    base_url = (os.getenv("GEMINI_API_BASE_URL") or "https://generativelanguage.googleapis.com").strip().rstrip("/")
    session = _get_http_session()
    last_error = None

    for model_name in GEMINI_MODELS:
        url = f"{base_url}/v1beta/models/{model_name}:generateContent?key={key}"
        for attempt in range(2):
            try:
                resp = session.post(url, json=payload, timeout=45)
                if resp.status_code in (429, 503) and attempt == 0:
                    time.sleep(1.5)
                    continue
                if resp.status_code != 200:
                    last_error = f"{model_name}: HTTP {resp.status_code} - {resp.text[:200]}"
                    logger.warning(last_error)
                    break
                data = resp.json()
                candidates = data.get("candidates") or []
                if not candidates:
                    last_error = f"{model_name}: no candidates"
                    break
                parts = candidates[0].get("content", {}).get("parts", [])
                text = "".join(p.get("text", "") for p in parts).strip()
                if not text:
                    last_error = f"{model_name}: empty response"
                    break
                return _parse_json_response(text)
            except Exception as e:
                last_error = f"{model_name}: {e}"
                logger.warning(f"[BTVN Gemini] {last_error}")
                break

    logger.error(f"[BTVN Gemini] All models failed: {last_error}")
    return None


def grade_with_ai(student_code: str, expected_code: str, table_name: str, api_key: Optional[str] = None) -> Optional[dict]:
    user_prompt = f"""
Tên Bảng đang chấm: {table_name}

=== CODE ĐÁP ÁN CHUẨN ===
{expected_code}

=== CODE CỦA HỌC VIÊN ===
{student_code}
"""
    return _call_gemini_json(SYSTEM_PROMPT, user_prompt, api_key=api_key)


def grade_with_ai_no_answer(student_code: str, table_name: str, api_key: Optional[str] = None) -> Optional[dict]:
    user_prompt = f"""
Tên Bảng đang chấm: {table_name}

=== CODE CỦA HỌC VIÊN ===
{student_code}
"""
    return _call_gemini_json(SYSTEM_PROMPT_NO_ANSWER, user_prompt, api_key=api_key)


def grade_batch_with_ai(tables: List[dict], api_key: Optional[str] = None) -> Optional[List[dict]]:
    if not tables:
        return []
    key = _resolve_api_key(api_key)
    if not key:
        return None

    batch_prompt = """
Bạn là một trợ giảng môn học Power BI (Data Analytics). 
Nhiệm vụ của bạn là chấm điểm bài tập về nhà phần Power Query M Code của học viên cho NHIỀU BẢNG CÙNG LÚC.
Mục tiêu là CHỈ ĐỐI CHIẾU NỘI DUNG CÁC BƯỚC (STEPS) transform data, không bắt bẻ cách viết dấu phẩy hay thụt lề. 
Học viên có thể đặt tên bước khác đáp án một chút, hoặc gom bước, chia bước, miễn là logic dữ liệu đầu ra đúng bản chất và giải thích ngắn tại sao sai.

ĐẶC BIỆT LƯU Ý: 
1. Tuyệt đối BỎ QUA các lỗi hoặc sự sai lệch liên quan đến Tham số (Parameter). 
2. BỎ QUA sự sai lệch về Tên Biến hoặc Tên Bước (Step Name) do cách đặt tên khác nhau, nhưng PHẢI KIỂM TRA CHẶT CHẼ TÊN HÀM (ví dụ: bắt buộc phải dùng Table.Group thay vì Table.SelectRows nếu đáp án yêu cầu gom nhóm).
3. Tuyệt đối BỎ QUA sự khác biệt về đường dẫn file (File Path) trên máy cá nhân trong bước Source.
4. BỎ QUA các bước "Changed Type" (Đổi kiểu dữ liệu) bị dư thừa, miễn là logic tính toán cuối cùng vẫn đúng.
5. BỎ QUA thứ tự các cột trong một bước (ví dụ: Reordered Columns, Removed Columns). 
6. KHÔNG ĐƯỢC nhắc đến các cụm từ như "so với đáp án", "khác với đáp án", "code mẫu". Hãy nhận xét trực tiếp (ví dụ: "Chị đang thiếu bước lọc dữ liệu...").
7. Trong Feedback, tuyệt đối KHÔNG ĐƯỢC dùng từ "code", hãy thay bằng "bài làm" (ví dụ: "bài làm của chị").
8. TRẢ LỜI CỰC KỲ NGẮN GỌN.
9. ĐẶC BIỆT QUAN TRỌNG: CHỈ QUAN TÂM ĐẾN KẾT QUẢ ĐẦU RA (FINAL RESULT). NẾU HỌC VIÊN CÓ CÁCH LÀM KHÁC NHƯNG KẾT QUẢ CUỐI CÙNG VẪN ĐÚNG THÌ PHẢI CHẤM LÀ "Đúng hoàn toàn".
10. Giữ nguyên chính xác "table_name" như đầu vào. Nếu "status" là "Đúng hoàn toàn", feedback chỉ ghi: "- Bài làm đã thực hiện chính xác các bước."

Hãy trả về duy nhất một JSON Object chứa mảng "results" với cấu trúc sau:
{
  "results": [
    {
      "table_name": "Tên bảng",
      "status": "Đúng hoàn toàn | Đúng hoàn toàn (Lệch cực nhỏ) | Sai logic/Sai steps",
      "feedback": "..."
    }
  ]
}
"""
    all_results: List[dict] = []
    any_succeeded = False

    for start in range(0, len(tables), BATCH_CHUNK_SIZE):
        chunk = tables[start : start + BATCH_CHUNK_SIZE]
        tables_text = ""
        for i, t in enumerate(chunk, 1):
            tables_text += f"\n--- BẢNG {i}: {t['table_name']} ---\n"
            if t.get("expected_code"):
                tables_text += f"=== CODE ĐÁP ÁN CHUẨN ===\n{t['expected_code']}\n"
            else:
                tables_text += "=== CODE ĐÁP ÁN CHUẨN ===\n(Không có đáp án, hãy tự đánh giá logic)\n"
            tables_text += f"=== CODE CỦA HỌC VIÊN ===\n{t['student_code']}\n"
            if t.get("data_diff_hint"):
                tables_text += f"=== KẾT QUẢ SO SÁNH BẢNG DỮ LIỆU THỰC TẾ ===\n{t['data_diff_hint']}\n"

        res_json = _call_gemini_json(batch_prompt, tables_text, api_key=key)
        if res_json and isinstance(res_json.get("results"), list):
            any_succeeded = True
            all_results.extend(res_json["results"])

    return all_results if any_succeeded else None


def match_tables_with_ai(student_queries: dict, answer_queries: dict, api_key: Optional[str] = None) -> dict:
    if not student_queries or not answer_queries:
        return {}
    key = _resolve_api_key(api_key)
    if not key:
        return {}

    prompt = f"""
Bạn là một trợ giảng Power BI.
Học viên nộp bài gồm các bảng (và đoạn M Code tương ứng):
{json.dumps({k: v[:250] for k, v in student_queries.items()}, ensure_ascii=False, indent=2)}

Trong khi đó, Đáp án chuẩn có các bảng sau:
{json.dumps({k: v[:250] for k, v in answer_queries.items()}, ensure_ascii=False, indent=2)}

Nhiệm vụ của bạn: Hãy đối chiếu (mapping) xem tên bảng nào của Học viên tương ứng với tên bảng nào trong Đáp án chuẩn dựa trên tên bảng hoặc nội dung M Code (cùng nguồn dữ liệu, cùng mục đích biến đổi).
CHỈ ghép nối những bảng thực sự tương ứng. Bảng nào của học viên không có trong đáp án thì không ghép (bỏ qua hoặc không đưa vào JSON).

Trả về DUY NHẤT một JSON Object có cấu trúc key là "Tên bảng học viên" và value là "Tên bảng đáp án chuẩn".
Ví dụ: {{"Du_lieu_ban_hang": "FactSales", "Bang_Khach_Hang": "DimCustomer"}}
"""
    res = _call_gemini_json(
        "Bạn là trợ lý ánh xạ tên bảng Power Query. Chỉ trả về JSON object hợp lệ.",
        prompt,
        api_key=key,
    )
    return res if isinstance(res, dict) else {}


def identify_btck_assignment_with_ai(
    student_profile: dict,
    candidates: List[dict],
    api_key: Optional[str] = None,
) -> Optional[dict]:
    """Nhờ Gemini AI xác định bài BTCK học viên thuộc đề nào trong danh sách ứng viên rút gọn."""
    if not student_profile or not candidates:
        return None
    key = _resolve_api_key(api_key)
    if not key:
        return None

    system_prompt = """
Bạn là trợ giảng chuyên môn Power Query / Power BI.
Nhiệm vụ của bạn là đối chiếu bài tập cuối khóa (BTCK) của học viên với danh sách các đề đáp án ứng viên để xác định học viên đang làm đề nào.
Dựa vào: tên bảng, danh sách cột dữ liệu, dấu hiệu nguồn dữ liệu và nội dung bước biến đổi Power Query.
Chỉ chọn một `matched_id` nếu thực sự cùng bài toán/bộ dữ liệu; nếu không khớp với đề nào trong danh sách thì trả về `matched_id: null`.

Trả về DUY NHẤT JSON hợp lệ:
{
  "matched_id": 123,
  "confidence": 85,
  "reason": "1 câu tiếng Việt cực ngắn giải thích lý do khớp (VD: Khớp các bảng FactSales, DimCustomer và nhóm cột doanh thu bán lẻ)."
}
"""
    user_prompt = (
        "=== BÀI LÀM HỌC VIÊN ===\n"
        + json.dumps(student_profile, ensure_ascii=False, indent=2)
        + "\n\n=== DANH SÁCH ĐỀ ĐÁP ÁN BTCK ỨNG VIÊN ===\n"
        + json.dumps(candidates, ensure_ascii=False, indent=2)
    )
    res = _call_gemini_json(system_prompt, user_prompt, api_key=key)
    return res if isinstance(res, dict) else None


def build_deterministic_btck_review(
    course: str,
    table_comparisons: List[dict],
    missing_tables: List[str],
    extra_tables: List[str],
    relationship_check: Optional[dict] = None,
) -> dict:
    """Sinh nhận xét BTCK chuẩn xác dựa trên đối chiếu cấu trúc bảng & M Code (dùng cho fast-path 100% hoặc fallback không có AI)."""
    table_reviews: List[dict] = []
    issue_bullets: List[str] = []

    if missing_tables:
        issue_bullets.append(f"- Đang thiếu {len(missing_tables)} bảng cần có: {', '.join(missing_tables[:6])}.")
    if extra_tables:
        issue_bullets.append(f"- Có {len(extra_tables)} bảng phát sinh chưa khớp cấu trúc chuẩn: {', '.join(extra_tables[:6])}.")
    if relationship_check and not relationship_check.get("is_match"):
        for iss in relationship_check.get("issues") or []:
            issue_bullets.append(f"- Mô hình dữ liệu (Relationship): {iss}.")

    has_major_error = bool(missing_tables) or bool(relationship_check and not relationship_check.get("is_match"))
    has_minor_diff = bool(extra_tables)

    for tc in table_comparisons:
        t_name = tc["table_name"]
        a_name = tc["answer_table_name"]
        s_chk = tc["structure_check"]
        m_chk = tc["mcode_check"]
        s_pct = int(tc["structure_similarity_pct"])
        m_pct = int(tc["mcode_similarity_pct"])

        struct_comment = s_chk.get("summary") or f"Cấu trúc bảng tương đồng {s_pct}%."
        mcode_comment = m_chk.get("summary") or f"Các bước Power Query tương đồng {m_pct}%."

        t_lines: List[str] = []
        if s_name_diff := (t_name.strip().lower() != a_name.strip().lower()):
            t_lines.append(f"- Chị nhớ đặt lại tên bảng thành '{a_name}' cho đúng chuẩn nhé.")
        if s_chk.get("missing_cols"):
            t_lines.append(f"- Cấu trúc bảng đang thiếu cột: {', '.join(s_chk['missing_cols'][:5])}.")
        if s_chk.get("extra_cols"):
            t_lines.append(f"- Cấu trúc bảng có dư cột: {', '.join(s_chk['extra_cols'][:5])}.")
        if s_chk.get("dtype_mismatches"):
            t_lines.append(f"- Cần chỉnh lại kiểu dữ liệu ở cột: {', '.join(s_chk['dtype_mismatches'][:4])}.")
        if s_chk.get("student_rows") is not None and s_chk.get("answer_rows") is not None and s_chk["student_rows"] != s_chk["answer_rows"]:
            t_lines.append(
                f"- Số dòng dữ liệu đang lệch ({s_chk['student_rows']:,} dòng thay vì {s_chk['answer_rows']:,} dòng), chị kiểm tra lại bước lọc hoặc gộp bảng nhé."
            )
        if not m_chk.get("is_identical"):
            if m_chk.get("missing_functions"):
                t_lines.append(
                    f"- Phần xử lý Power Query đang thiếu thao tác liên quan đến: {', '.join(m_chk['missing_functions'][:4])}."
                )
            elif m_chk.get("missing_steps"):
                t_lines.append(f"- Phần xử lý Power Query đang thiếu hoặc khác ở bước: {', '.join(m_chk['missing_steps'][:3])}.")
            elif m_pct < 85:
                t_lines.append("- Các bước xử lý Power Query đang khác hướng xử lý chính, chị rà soát lại logic biến đổi dữ liệu nhé.")

        if s_chk.get("is_exact_match") and m_chk.get("is_identical") and not s_name_diff:
            t_status = "Đúng hoàn toàn"
            t_feedback = "- Cấu trúc bảng và các bước xử lý Power Query đã chính xác."
        elif s_pct >= 85 and m_pct >= 80 and not s_chk.get("missing_cols"):
            t_status = "Đúng hoàn toàn (Lệch cực nhỏ)"
            has_minor_diff = True
            t_feedback = "\n".join(t_lines) if t_lines else "- Cấu trúc bảng và bước xử lý Power Query cơ bản đã chuẩn, chỉ có khác biệt nhỏ."
        else:
            t_status = "Sai logic/Sai steps"
            has_major_error = True
            t_feedback = "\n".join(t_lines) if t_lines else "- Cấu trúc bảng hoặc các bước xử lý Power Query đang có sai lệch cần kiểm tra lại."
            issue_bullets.append(f"[ Bảng '{t_name}' ]:\n{t_feedback}")

        table_reviews.append(
            {
                "table_name": t_name,
                "status": t_status,
                "structure_comment": struct_comment,
                "mcode_comment": mcode_comment,
                "feedback": t_feedback,
            }
        )

    if not has_major_error and not has_minor_diff:
        overall_status = "Đúng hoàn toàn"
        overall_feedback = (
            f"Em chào chị, em đã xem bài tập cuối khóa lớp {course} của mình, em gửi lại chị nhận xét nhé ạ:\n\n"
            "- Cấu trúc các bảng (số lượng bảng, tên cột, kiểu dữ liệu) và các bước xử lý Power Query trong bài làm của chị đều đã chính xác và đầy đủ.\n\n"
            "Chúc mừng chị đã hoàn thành rất tốt bài tập cuối khóa nhé ạ!"
        )
    elif not has_major_error:
        overall_status = "Đạt (Lệch nhẹ)"
        minor_notes = "\n".join(
            f"[ Bảng '{r['table_name']}' ]:\n{r['feedback']}"
            for r in table_reviews
            if r["status"] != "Đúng hoàn toàn"
        )
        combined = "\n\n".join(p for p in ["\n".join(issue_bullets), minor_notes] if p.strip())
        overall_feedback = (
            f"Em chào chị, em đã xem bài tập cuối khóa lớp {course} của mình, em gửi lại chị nhận xét nhé ạ:\n\n"
            f"{combined or '- Bài làm cơ bản đã hoàn thiện tốt, chỉ còn một vài chi tiết nhỏ cần chỉnh chu thêm.'}\n\n"
            "Chị điều chỉnh nhẹ các điểm trên để bài làm hoàn thiện hơn nhé ạ!"
        )
    else:
        overall_status = "Chưa đạt / Có lỗi sai"
        combined = "\n\n".join(issue_bullets) if issue_bullets else "- Bài làm còn một số sai lệch ở cấu trúc bảng và bước xử lý Power Query."
        overall_feedback = (
            f"Em chào chị, em đã xem bài tập cuối khóa lớp {course} của mình, em gửi lại chị nhận xét chi tiết nhé ạ:\n\n"
            f"{combined}\n\n"
            "Chị xem lại các điểm trên và hoàn thiện bổ sung, nếu có vướng mắc chị nhắn lên nhóm hỗ trợ để em đồng hành cùng chị nhé ạ."
        )

    return {
        "overall_status": overall_status,
        "overall_feedback": overall_feedback,
        "table_reviews": table_reviews,
    }


def grade_btck_submission_with_ai(
    course: str,
    assignment_name: str,
    table_comparisons: List[dict],
    missing_tables: List[str],
    extra_tables: List[str],
    relationship_check: Optional[dict] = None,
    api_key: Optional[str] = None,
) -> Optional[dict]:
    """Chấm và nhận xét bài tập cuối khóa (BTCK) bằng Gemini AI dựa trên cấu trúc bảng & Power Query M Code."""
    if not table_comparisons and not missing_tables:
        return None
    key = _resolve_api_key(api_key)
    if not key:
        return None

    system_prompt = f"""
Bạn là trợ giảng chuyên môn môn {course} (Data Analytics) tại EzTech.
Nhiệm vụ của bạn là chấm Bài Tập Cuối Khóa (BTCK) của học viên dựa trên dữ liệu đối chiếu:
1) CẤU TRÚC BẢNG: số lượng bảng, tên cột, cột thiếu/dư, kiểu dữ liệu, số dòng (nếu có), và Measure DAX / Relationship (nếu là lớp Power BI).
2) POWER QUERY M CODE: logic biến đổi dữ liệu giữa bài học viên và bảng chuẩn.

QUY TẮC BẮT BUỘC:
1. BỎ QUA đường dẫn file cá nhân trong bước Source, tên bước (Step Name), bước Changed Type dư thừa, tham số Parameter và thứ tự cột miễn là cấu trúc đầu ra và logic tính toán đúng.
2. Nếu học viên làm khác cách nhưng kết quả cấu trúc bảng và logic đầu ra vẫn đúng bản chất -> chấm "Đúng hoàn toàn" (hoặc "Đúng hoàn toàn (Lệch cực nhỏ)").
3. Trong phần nhận xét gửi học viên (`overall_feedback`, `structure_comment`, `mcode_comment`, `feedback`):
   - Xưng "em", gọi học viên là "chị".
   - TUYỆT ĐỐI KHÔNG dùng từ "code", hãy thay bằng "bài làm" hoặc "bước xử lý Power Query".
   - TUYỆT ĐỐI KHÔNG nhắc các cụm từ "so với đáp án", "khác đáp án", "file mẫu", "code mẫu". Hãy nhận xét trực tiếp vào bài làm học viên.
   - Nhận xét ngắn gọn, rõ ý theo 2 khía cạnh: cấu trúc bảng và các bước xử lý Power Query.
4. Giữ nguyên chính xác `table_name` như đầu vào cho từng phần tử trong `table_reviews`.
5. KHÔNG dùng raw newline bên trong chuỗi JSON, hãy dùng `\\n`.

Trả về DUY NHẤT một JSON Object hợp lệ theo cấu trúc:
{{
  "overall_status": "Đúng hoàn toàn | Đạt (Lệch nhẹ) | Chưa đạt / Có lỗi sai",
  "overall_feedback": "Em chào chị, em đã xem bài tập cuối khóa lớp {course} của mình, em gửi lại chị nhận xét nhé ạ:\\n\\n...",
  "table_reviews": [
    {{
      "table_name": "Tên bảng học viên",
      "status": "Đúng hoàn toàn | Đúng hoàn toàn (Lệch cực nhỏ) | Sai logic/Sai steps",
      "structure_comment": "1 câu cực ngắn nhận xét cấu trúc bảng",
      "mcode_comment": "1 câu cực ngắn nhận xét các bước xử lý Power Query",
      "feedback": "- Gạch đầu dòng nhận xét ngắn cho bảng này"
    }}
  ]
}}
"""

    lines: List[str] = [
        f"Lớp: {course}",
        f"Bài BTCK khớp nội bộ: {assignment_name}",
        f"Bảng đáp án bị thiếu trong bài làm: {', '.join(missing_tables) if missing_tables else 'Không có'}",
        f"Bảng dư/chưa ghép được trong bài làm: {', '.join(extra_tables) if extra_tables else 'Không có'}",
    ]
    if relationship_check:
        lines.append(f"Đối chiếu Relationship Power BI: {relationship_check.get('summary', '')}")

    for idx, tc in enumerate(table_comparisons, 1):
        s_chk = tc["structure_check"]
        m_chk = tc["mcode_check"]
        lines.append(f"\n=== BẢNG {idx}: Học viên='{tc['table_name']}' | Chuẩn='{tc['answer_table_name']}' ===")
        lines.append(
            f"[Cấu trúc bảng - Tương đồng {tc['structure_similarity_pct']}%] {s_chk.get('summary', '')}"
        )
        if s_chk.get("columns_answer"):
            lines.append(f"- Cột chuẩn ({len(s_chk['columns_answer'])}): {', '.join(s_chk['columns_answer'][:30])}")
        if s_chk.get("columns_student"):
            lines.append(f"- Cột học viên ({len(s_chk['columns_student'])}): {', '.join(s_chk['columns_student'][:30])}")
        if s_chk.get("missing_cols"):
            lines.append(f"- Thiếu cột: {', '.join(s_chk['missing_cols'][:15])}")
        if s_chk.get("extra_cols"):
            lines.append(f"- Dư cột: {', '.join(s_chk['extra_cols'][:15])}")
        if s_chk.get("dtype_mismatches"):
            lines.append(f"- Lệch kiểu dữ liệu: {', '.join(s_chk['dtype_mismatches'][:10])}")
        if s_chk.get("schema_check") and not s_chk["schema_check"].get("is_match"):
            lines.append(f"- Schema/DAX Power BI: {s_chk['schema_check'].get('summary', '')}")

        lines.append(
            f"[Power Query M Code - Tương đồng {tc['mcode_similarity_pct']}%] {m_chk.get('summary', '')}"
        )
        # Chỉ gửi đầy đủ M Code khi có sai khác hoặc tổng số bảng vừa phải để tối ưu tốc độ
        if m_chk.get("is_identical") and len(table_comparisons) > 6:
            lines.append("- M Code khớp 100% logic chuẩn.")
        else:
            exp_snippet = (tc.get("expected_code") or "")[:1800]
            stu_snippet = (tc.get("student_code") or "")[:1800]
            lines.append(f"--- M CODE CHUẨN ---\n{exp_snippet or '(Trống)'}")
            lines.append(f"--- M CODE HỌC VIÊN ---\n{stu_snippet or '(Trống)'}")

    user_prompt = "\n".join(lines)
    res = _call_gemini_json(system_prompt, user_prompt, api_key=key)
    if not isinstance(res, dict) or not res.get("overall_status"):
        return None
    return res
