import base64
import json
import re
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.auth import get_current_user, require_admin, require_tab_access
from backend.rbac_config import get_user_permissions, has_tab_access
from database.db import get_db
from database.models import AppConfig, AppUser, get_vn_now

router = APIRouter(prefix="/api/templates", tags=["Message Templates"])

MESSAGE_TEMPLATES_CONFIG_KEY = "MESSAGE_TEMPLATES_JSON"
TEMPLATE_IMAGE_KEY_PREFIX = "TPL_IMG:"
MAX_TEMPLATE_IMAGES = 5
MAX_TEMPLATE_IMAGE_BYTES = 5 * 1024 * 1024
ALLOWED_TEMPLATE_IMAGE_MIMES = {"image/jpeg", "image/png", "image/gif", "image/webp"}

# In-Memory Cache cho ảnh TPL_IMG (nặng 200-400KB/ảnh, bất biến theo UUID; tách theo bind_id để an toàn cả đa-DB / unit test)
_TPL_LOCK = threading.Lock()
_IMG_CACHE: Dict[Tuple[int, str], Dict[str, Any]] = {}  # (bind_id, img_id) -> parsed dict
_MAX_IMG_CACHE = 48


def _db_bind_key(db: Session) -> int:
    try:
        return id(db.get_bind())
    except Exception:
        return 0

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
    {
        "id": "tpl_rag_step2a_excel",
        "title": "RAG Step 2A — Khách dùng Excel là chính",
        "category": "Tư vấn / Khai thác",
        "content": (
            "Nhiều anh chị kế toán bên em cũng chia sẻ là càng làm lâu càng thấy Excel không còn ok nữa ý {gender_title_lower}, số lượng dữ liệu nhiều khiến dữ liệu nặng, link giữa các file dễ lỗi, chưa kể mỗi tháng lại phải cập nhật lại từ đầu. Mất nhiều thời gian cho khâu tổng hợp mà không còn thời gian để phân tích hay kiểm soát số liệu sâu luôn ấy {gender_title_lower}\n\n"
            "Nếu {gender_title_lower} chuyển phần thu thập – xử lý – tổng hợp dữ liệu sang Power Query thì mọi thao tác thủ công gần như được loại bỏ, và mình có thể xử lý tổng hợp hàng chục file một lúc ạ. Kết hợp Power BI là 1 công cụ giúp {gender_title_lower} làm báo cáo xịn đẹp chuyên nghiệp hơn với hình ảnh trực quan theo dõi hiệu quả theo nhiều chiều.\n\n"
            "Và quan trọng nhất là {gender_title_lower} chỉ cần thiết kế một form báo cáo mẫu thôi là mỗi lần có thêm dữ liệu mới mình chỉ cần import vào là dữ liệu tự động sẽ cập nhật lại mới hết nhé ạ.\n"
            "Power Query và Power BI bản chất nó không phải là một công cụ phức tạp, thậm chí nó còn dễ dùng hơn Excel vì các thao tác được Microsoft tối ưu bằng việc tick chọn và kéo thả và nó cũng được tích hợp sẵn trong Excel luôn ạ\n\n"
            "Để em gửi {gender_title_lower} tham khảo full lộ trình khoá Data Finance dành riêng cho ngành tài chính - kế toán của bên em nhé ạ"
        ),
        "created_by": "Kho RAG EzTech",
    },
    {
        "id": "tpl_rag_step2a_pmkt",
        "title": "RAG Step 2A — Khách dùng phần mềm kế toán (MISA, FAST...)",
        "category": "Tư vấn / Khai thác",
        "content": (
            "Dạ vâng em thấy ngày nay thời đại công nghệ rất phát triển nên các phần mềm kế toán cũng được tích hợp rất nhiều các chức năng hữu ích phục vụ trong các công việc hạch toán và lưu trữ dữ liệu. Nhưng nếu mình chỉ phụ thuộc vào phần mềm kế toán thì khi cần đối chiếu, tổng hợp dữ liệu từ nhiều nguồn sẽ khá mất thời gian hoặc sếp muốn những báo cáo trực quan, dễ theo dõi, có biểu đồ và phân tích chi tiết hơn, mình sẽ bị giới hạn bởi các mẫu báo cáo có sẵn của phần mềm đó ạ\n\n"
            "Thì em nghĩ mình có thể nâng cấp thêm kĩ năng xử lý dữ liệu thô như đối chiếu sao kê, đối chiếu công nợ, tổng hợp số liệu, hạch toán tự động bằng Power Query và làm báo cáo chuyên nghiệp hơn bằng Power BI thì công việc của mình sẽ tối ưu hơn rất nhiều\n\n"
            "Để em gửi {gender_title_lower} tham khảo full lộ trình khoá Data Finance dành riêng cho ngành tài chính - kế toán của bên em nhé ạ"
        ),
        "created_by": "Kho RAG EzTech",
    },
    {
        "id": "tpl_rag_step3_roadmap",
        "title": "RAG Step 3 — Full Lộ trình K1-K2-K3 & Link Demo",
        "category": "Tư vấn / Khai thác",
        "content": (
            "Em gửi {gender_title_lower} chương trình Data Finance dành riêng cho các anh chị làm trong lĩnh vực tài chính, kế toán ạ, mình sẽ có 3 khoá học vs 3 modun:\n"
            "K1. Ứng dụng Power BI xây dựng báo cáo quản trị tài chính & kinh doanh - 10 buổi - 4.5 triệu\n"
            "K2. Ứng dụng Power query, excel và AI cho tài chính kế toán - 14 buổi - 5 triệu\n"
            "K3. Ứng dụng Power BI xây dựng báo cáo tài chính & phân tích (khóa Elearning) - 9 buổi\n\n"
            "Hiện tại bên em đang có chương trình khi mình đăng ký 2 khoá đầu sẽ được tặng khoá 3 thì giá của mình sẽ được giảm còn 7.5tr nhé ạ\n\n"
            "Đây là link Demo học viên trả bài sau khoá học, cũng là report mình sẽ xây dựng trong khoá học {gender_title_lower} tham khảo ạ\n"
            "K1.1: https://app.powerbi.com/view?r=eyJrIjoiOWZhY2Q1ZmYtYTNhNy00Yzg4LWI1YjQtZmRhYTUyOWY5MWI2IiwidCI6IjkzOGJhZDgxLWU1NWItNGQ2MS04MDliLWIwZGRmMWU1NmM1ZCIsImMiOjEwfQ%3D%3D\n"
            "K1.2: Báo cáo Lãi Lỗ: https://app.powerbi.com/view?r=eyJrIjoiOGVkY2FjMDMtNzRkMy00NWEzLTg5MWUtOTM5YjgxZGQyYjUyIiwidCI6IjkzOGJhZDgxLWU1NWItNGQ2MS04MDliLWIwZGRmMWU1NmM1ZCIsImMiOjEwfQ%3D%3D\n"
            "K3: https://app.powerbi.com/view?r=eyJrIjoiMTQxNTkzNDYtYzlhNS00ZTg3LTlkMDMtYzVjN2Y1MWFkNjY3IiwidCI6IjkzOGJhZDgxLWU1NWItNGQ2MS04MDliLWIwZGRmMWU1NmM1ZCIsImMiOjEwfQ%3D%3D\n\n"
            "Ngoài ra khoá học bên em có mang tính cá nhân hoá, mỗi học viên đều có 1 bạn DA support 1-1 trong và cả sau quá trình học để đảm bảo mọi người thực hành được và áp dụng được vào công việc ạ"
        ),
        "created_by": "Kho RAG EzTech",
    },
    {
        "id": "tpl_rag_remind_v1_scope",
        "title": "RAG Remind Vòng 1 — Video 4 Scope bài giảng",
        "category": "Remind Lead",
        "content": (
            "Em chào {gender_title_lower} ạ, không biết {gender_title_lower} đã tham khảo được lộ trình em gửi mình chưa ạ, nếu được em gửi mình thêm 1 số các video bài giảng bên em để mình hiểu hơn về nội dung và phương pháp học nhé ạ\n\n"
            "Em gửi {gender_title_lower} tham khảo Scope đào tạo cho 2 phần Power BI và Power query có trong chương trình học để mình hiểu hơn về phương pháp học ạ:\n"
            "1. Phần Power BI: xây dựng các trang báo cáo\nhttps://www.youtube.com/watch?v=i5kkS7QPRw4\n"
            "2. Phần Power query, tích hợp dữ liệu và xử lý dữ liệu nhiều nguồn\nhttps://www.youtube.com/watch?v=WpW5yD0kjhM\n"
            "3. Ứng dụng đối chiếu từ hàng chục File sao kê vs NKC\nhttps://youtu.be/i_FpxkzGCo8\n"
            "4. Đổ bút toán tự động giúp tối ưu CV hạch toán:\nhttps://youtu.be/o50ZjLIgVnU"
        ),
        "created_by": "Kho RAG EzTech",
    },
    {
        "id": "tpl_rag_remind_v2_feedback",
        "title": "RAG Remind Vòng 2 — Feedback Học viên KTT & KTTH",
        "category": "Remind Lead",
        "content": (
            "Em gửi {gender_title_lower} feedback của 1 số chị kế toán trưởng & KTTH bên em lớp vừa học xong; trong đó có 1 chị sau khi làm báo cáo cho sếp xong chị ấy xin luôn sang ban Tài chính luôn và vì đây là chương trình thiết kế riêng cho dân Tài chính - kế toán nên học xong mọi người có thể ứng dụng được luôn\n"
            "Có khá nhiều bạn bên em đã học ACCA, CMA và phản hồi chương trình học này gần như học xong cho mình công cụ và tư duy ứng dụng được luôn, {gender_title_lower} tham khảo thêm nhé ạ"
        ),
        "created_by": "Kho RAG EzTech",
    },
    {
        "id": "tpl_rag_remind_v3_layout",
        "title": "RAG Remind Vòng 3 — Layout chi tiết từng buổi học",
        "category": "Remind Lead",
        "content": (
            "Em gửi {gender_title_lower} tham khảo nội dung chi tiết từng buổi học bên em nhé ạ: https://docs.google.com/spreadsheets/d/1dz2f8qJ0GxmD6k8kqMjfpccP7yRUixv39sWPU61CpsY/edit?usp=sharing"
        ),
        "created_by": "Kho RAG EzTech",
    },
    {
        "id": "tpl_rag_remind_v4_benefits",
        "title": "RAG Remind Vòng 4 — 8 Quyền lợi Combo Data Finance",
        "category": "Remind Lead",
        "content": (
            "Em gửi lại {gender_title_lower} một số quyền lợi khi học viên đăng ký học đợt này và đăng ký theo combo nhé ạ:\n"
            "- Được cấp chứng chỉ sau chương trình học (học full khóa)\n"
            "- Được hỗ trợ học phí còn 7tr5 cho combo 3 khóa\n"
            "- Được tặng 1 tài khoản power bi pro full tính năng để HV thực hành cả trong và sau khoá học (TK này nếu tự mua của Microsoft phí khoảng 13USD/user/tháng)\n"
            "- Tặng TK Elearning để học viên xem lại record, học liệu và thực hành lại\n"
            "- Được hỗ trợ bảo lưu và học lại một lần miễn phí\n"
            "- Có nhóm support 1:1 hỗ trợ cá nhân hóa trong và sau chương trình học\n"
            "- Tham gia cộng đồng học viên và sử dụng miễn phí các tools do EzTech phát triển\n"
            "- Tham gia các buổi đào tạo bonus miễn phí dành riêng cho học viên"
        ),
        "created_by": "Kho RAG EzTech",
    },
    {
        "id": "tpl_rag_remind_v5_tools",
        "title": "RAG Remind Vòng 5 — Bộ 100 File Quản trị & Tool Hóa đơn/Excel",
        "category": "Remind Lead",
        "content": (
            "Đợt này thì bên em cũng phát triển rất nhiều tools hỗ trợ cho kế toán trong quá trình làm việc nữa. Và học viên sẽ được tặng miễn phí các file quản lý hoặc bộ dữ liệu mẫu trên Excel và nhiều file thực tế do EzTech xây dựng có hẳn kho bộ 100 file quản lý với từng bài toán nghiệp vụ cho từng ngành, mình có thể lấy áp dụng hoặc tùy biến theo đúng doanh nghiệp của mình, thay vì phải tự thiết kế từ đầu ạ.\n"
            "Đây cũng là đặc quyền riêng của học viên bên em thôi, những anh chị chưa là học viên sẽ mất thêm phí từ 2-5tr/ dịch vụ ấy ạ\n"
            "- Tool hóa đơn: https://www.tiktok.com/@tuananhdata/video/7626154405628284180?is_from_webapp=1&sender_device=pc\n"
            "- Tool Excel: https://www.tiktok.com/@tuananhdata/video/7681529166591692039?is_from_webapp=1&sender_device=pc"
        ),
        "created_by": "Kho RAG EzTech",
    },
    {
        "id": "tpl_rag_remind_v6_ai_update",
        "title": "RAG Remind Vòng 6 — Update K2 14 buổi tích hợp AI",
        "category": "Remind Lead",
        "content": (
            "Em chào {gender_title_lower} ạ, hiện tại bên em vừa có cập nhật nội dung đào tạo khoá Power Query lên 14 buổi trong đó có thêm các buổi học về Ứng dụng AI thực chiến cho kế toán cũng như Excel để mình có thể nâng cao hiệu suất công việc, tối ưu thời gian phải xử lý và lên báo cáo thủ công ạ. Nếu {gender_title_lower} đăng ký full combo em vẫn có thể giữ cho mình được mức giá là 7tr5 nhé ạ. {gender_title} tham khảo, cần thêm thông tin về lịch khai giảng sắp tới cũng như các tài liệu chia sẻ về AI {gender_title_lower} nhắn em hỗ trợ nhé ạ"
        ),
        "created_by": "Kho RAG EzTech",
    },
    {
        "id": "tpl_rag_remind_v7_ghosting",
        "title": "RAG Remind Vòng 7 — Lead im lặng lâu (Tặng Bộ Prompt AI)",
        "category": "Remind Lead",
        "content": (
            "Em chào {gender_title_lower} ạ, không biết đợt này mình có đang phải làm việc với dữ liệu và lên báo cáo nhiều không ạ. Bên em đang có một số tài liệu chia sẻ về Ứng dụng của Power Query, Excel và AI trong công việc, em gửi {gender_title_lower} nhé ạ:\n"
            "- Tài liệu \"Bộ Prompt Mẫu AI trong công việc\": https://drive.google.com/file/d/14Guoh66hilevrACxgwoasfvqyevu-8PJ/view?usp=sharing\n"
            "- Ứng dụng đối chiếu từ hàng chục File sao kê vs NKC: https://youtu.be/i_FpxkzGCo8\n"
            "- Làm form đổ tự động hạch toán lên phần mềm hàng trăm chứng từ: https://youtu.be/o50ZjLIgVnU\n"
            "- Link demo bộ tài liệu tài chính và quản trị doanh nghiệp: https://docs.google.com/spreadsheets/d/176d4NOAgfvJbg0gRenA9TM3b9W-PuXKEc2Sv--JzTUo/edit?gid=0#gid=0"
        ),
        "created_by": "Kho RAG EzTech",
    },
    {
        "id": "tpl_rag_remind_v8_workshop",
        "title": "RAG Remind Vòng 8 — Mời Workshop / Học thử cuối tuần",
        "category": "Ưu đãi / Khai giảng",
        "content": (
            "Em chào {gender_title_lower}, cuối tuần này bên em có 1 buổi workshop miễn phí về ứng dụng AI, Power Query và Power BI trong việc tối ưu các công việc tài chính kế toán thủ công. Không biết tối chủ nhật tuần này {gender_title_lower} có sắp xếp được thời gian tham gia không để em hỗ trợ mình đăng ký nhận link Zoom nhé ạ"
        ),
        "created_by": "Kho RAG EzTech",
    },
]


DEFAULT_TEMPLATE_IDS = {t["id"] for t in DEFAULT_MESSAGE_TEMPLATES}


class TemplateImageMetaPayload(BaseModel):
    id: str = Field(..., min_length=1, max_length=80)
    filename: str = Field(default="image.jpg", max_length=180)
    content_type: str = Field(default="image/jpeg", max_length=80)
    size_bytes: int = Field(default=0, ge=0)


class TemplateImageUploadPayload(BaseModel):
    filename: str = Field(default="image.jpg", max_length=180)
    content_type: str = Field(default="image/jpeg", max_length=80)
    data_base64: str = Field(..., min_length=1)


class MessageTemplateUpsertPayload(BaseModel):
    id: Optional[str] = None
    title: str = Field(..., min_length=1, max_length=160)
    category: str = Field(default="Tư vấn / Khai thác", max_length=80)
    content: str = Field(..., min_length=1, max_length=4000)
    images: List[TemplateImageMetaPayload] = Field(default_factory=list)


def _normalize_image_meta_list(raw_images: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw_images, list):
        return []
    out: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for img in raw_images[:MAX_TEMPLATE_IMAGES]:
        if isinstance(img, TemplateImageMetaPayload):
            iid = img.id.strip()
            fname = img.filename.strip() or "image.jpg"
            ctype = img.content_type.strip().lower() or "image/jpeg"
            sz = int(img.size_bytes or 0)
        elif isinstance(img, dict):
            iid = str(img.get("id") or "").strip()
            fname = str(img.get("filename") or "image.jpg").strip()
            ctype = str(img.get("content_type") or "image/jpeg").strip().lower()
            sz = int(img.get("size_bytes") or 0)
        else:
            continue
        if not iid or iid in seen or not re.match(r"^tplimg_[a-f0-9]{8,32}$", iid):
            continue
        seen.add(iid)
        out.append({"id": iid, "filename": fname, "content_type": ctype, "size_bytes": sz})
    return out


def _cleanup_removed_template_images(
    db: Session,
    candidate_ids: List[str],
    remaining_templates: List[Dict[str, Any]],
) -> None:
    if not candidate_ids:
        return
    still_used = {
        str(img.get("id") or "").strip()
        for t in remaining_templates
        for img in (t.get("images") or [])
        if isinstance(img, dict)
    }
    orphan_keys = [f"{TEMPLATE_IMAGE_KEY_PREFIX}{iid}" for iid in candidate_ids if iid and iid not in still_used]
    if orphan_keys:
        db.query(AppConfig).filter(AppConfig.config_key.in_(orphan_keys)).delete(synchronize_session=False)
        db.commit()
        bind_key = _db_bind_key(db)
        with _TPL_LOCK:
            for iid in candidate_ids:
                if iid and iid not in still_used:
                    _IMG_CACHE.pop((bind_key, iid), None)


def _get_cached_template_image_map(db: Session, img_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """Đọc ảnh mẫu từ RAM cache, chỉ query Neon Postgres cho các img_id chưa có trong RAM."""
    if not img_ids:
        return {}
    bind_key = _db_bind_key(db)
    result: Dict[str, Dict[str, Any]] = {}
    missing: List[str] = []
    with _TPL_LOCK:
        for iid in img_ids:
            if (bind_key, iid) in _IMG_CACHE:
                result[iid] = _IMG_CACHE[(bind_key, iid)]
            else:
                missing.append(iid)

    if missing:
        keys = [f"{TEMPLATE_IMAGE_KEY_PREFIX}{iid}" for iid in missing]
        rows = db.query(AppConfig).filter(AppConfig.config_key.in_(keys)).all()
        loaded: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            if not r.config_value or not r.config_key.startswith(TEMPLATE_IMAGE_KEY_PREFIX):
                continue
            iid = r.config_key[len(TEMPLATE_IMAGE_KEY_PREFIX):]
            try:
                parsed = json.loads(r.config_value)
                b64 = str(parsed.get("data_base64") or "").strip()
                if not b64:
                    continue
                loaded[iid] = {
                    "id": iid,
                    "filename": str(parsed.get("filename") or f"{iid}.jpg"),
                    "content_type": str(parsed.get("content_type") or "image/jpeg"),
                    "data_base64": b64,
                }
            except Exception:
                continue
        with _TPL_LOCK:
            for iid, rec in loaded.items():
                if len(_IMG_CACHE) >= _MAX_IMG_CACHE:
                    _IMG_CACHE.pop(next(iter(_IMG_CACHE)), None)
                _IMG_CACHE[(bind_key, iid)] = rec
                result[iid] = rec

    return result


def load_template_images_for_send(
    db: Session,
    template_id: Optional[str] = None,
    image_ids: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """Nạp dữ liệu ảnh gốc (base64) từ AppConfig (qua RAM cache) theo image_ids hoặc template_id để gửi qua Pancake."""
    ordered_ids: List[str] = []
    if image_ids:
        for iid in image_ids[:MAX_TEMPLATE_IMAGES]:
            clean = str(iid or "").strip()
            if clean and re.match(r"^tplimg_[a-f0-9]{8,32}$", clean) and clean not in ordered_ids:
                ordered_ids.append(clean)
    elif template_id:
        tpl_id = template_id.strip()
        tpl = next((t for t in _read_templates_raw(db) if t.get("id") == tpl_id), None)
        if tpl:
            for img in (tpl.get("images") or [])[:MAX_TEMPLATE_IMAGES]:
                clean = str(img.get("id") or "").strip() if isinstance(img, dict) else ""
                if clean and clean not in ordered_ids:
                    ordered_ids.append(clean)

    if not ordered_ids:
        return []

    by_id = _get_cached_template_image_map(db, ordered_ids)
    return [by_id[iid] for iid in ordered_ids if iid in by_id]


def _read_store(db: Session) -> tuple[List[Dict[str, Any]], List[str]]:
    cfg = db.query(AppConfig).filter(AppConfig.config_key == MESSAGE_TEMPLATES_CONFIG_KEY).first()
    items: Optional[List[Dict[str, Any]]] = None
    dismissed: List[str] = []

    if cfg and cfg.config_value:
        try:
            parsed = json.loads(cfg.config_value)
            if isinstance(parsed, list):
                items = [item for item in parsed if isinstance(item, dict) and item.get("id")]
            elif isinstance(parsed, dict):
                raw_items = parsed.get("templates")
                raw_dismissed = parsed.get("dismissed_defaults")
                if isinstance(raw_items, list):
                    items = [item for item in raw_items if isinstance(item, dict) and item.get("id")]
                if isinstance(raw_dismissed, list):
                    dismissed = [str(x) for x in raw_dismissed if x]
        except Exception:
            items = None

    now_str = get_vn_now().strftime("%Y-%m-%d %H:%M")
    if items is None:
        seeded = [dict(t, updated_at=now_str) for t in DEFAULT_MESSAGE_TEMPLATES]
        _write_store(db, seeded, [])
        return seeded, []

    # Tự động nạp các mẫu mặc định/RAG mới còn thiếu vào kho (bỏ qua mẫu đã chủ động xóa)
    existing_ids = {t.get("id") for t in items}
    dismissed_set = set(dismissed)
    added = False
    for d in DEFAULT_MESSAGE_TEMPLATES:
        if d["id"] not in existing_ids and d["id"] not in dismissed_set:
            items.append({**d, "updated_at": now_str})
            added = True
    if added:
        _write_store(db, items, dismissed)
    return items, dismissed


def _write_store(db: Session, items: List[Dict[str, Any]], dismissed: Optional[List[str]] = None) -> None:
    payload_obj = {
        "templates": items,
        "dismissed_defaults": list(dict.fromkeys(dismissed or [])),
    }
    payload_str = json.dumps(payload_obj, ensure_ascii=False)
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


def _read_templates_raw(db: Session) -> List[Dict[str, Any]]:
    items, _ = _read_store(db)
    return items


def _write_templates_raw(db: Session, items: List[Dict[str, Any]]) -> None:
    _, dismissed = _read_store(db)
    _write_store(db, items, dismissed)


def get_message_templates(db: Session) -> List[Dict[str, Any]]:
    return _read_templates_raw(db)


@router.get("")
def list_message_templates(
    current_user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not (has_tab_access(current_user, "message_templates") or has_tab_access(current_user, "remind")):
        raise HTTPException(
            status_code=403,
            detail="Bạn không có quyền xem Kho tin nhắn mẫu.",
        )
    templates = _read_templates_raw(db)
    return {
        "templates": templates,
        "categories": TEMPLATE_CATEGORIES,
    }


@router.post("/images")
def upload_template_image(
    payload: TemplateImageUploadPayload,
    current_user: AppUser = Depends(require_tab_access("message_templates")),
    db: Session = Depends(get_db),
):
    """Lưu 1 ảnh đính kèm cho mẫu tin nhắn (lưu tách khỏi JSON danh sách mẫu để tránh tốn Neon Egress)."""
    ctype = payload.content_type.split(";")[0].strip().lower()
    if ctype == "image/jpg":
        ctype = "image/jpeg"
    if ctype not in ALLOWED_TEMPLATE_IMAGE_MIMES:
        raise HTTPException(
            status_code=400,
            detail=f"Định dạng ảnh '{payload.content_type}' không hỗ trợ (chỉ nhận JPG/PNG/GIF/WEBP).",
        )

    b64_str = payload.data_base64.strip()
    if "," in b64_str and b64_str.lower().startswith("data:"):
        b64_str = b64_str.split(",", 1)[1].strip()
    try:
        raw_bytes = base64.b64decode(b64_str, validate=True)
    except Exception:
        raise HTTPException(status_code=400, detail="Dữ liệu ảnh base64 không hợp lệ.")

    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Ảnh rỗng (0 bytes).")
    if len(raw_bytes) > MAX_TEMPLATE_IMAGE_BYTES:
        raise HTTPException(status_code=400, detail="Mỗi ảnh chỉ được tối đa 5MB.")

    img_id = f"tplimg_{uuid.uuid4().hex[:16]}"
    clean_fname = (payload.filename or f"{img_id}.jpg").strip()[:180]
    actor = (current_user.full_name or current_user.username).strip()
    record_val = json.dumps(
        {
            "filename": clean_fname,
            "content_type": ctype,
            "size_bytes": len(raw_bytes),
            "data_base64": b64_str,
            "uploaded_by": actor,
        },
        ensure_ascii=False,
    )
    db.add(
        AppConfig(
            config_key=f"{TEMPLATE_IMAGE_KEY_PREFIX}{img_id}",
            config_value=record_val,
            updated_at=get_vn_now(),
        )
    )
    db.commit()
    return {
        "ok": True,
        "image": {
            "id": img_id,
            "filename": clean_fname,
            "content_type": ctype,
            "size_bytes": len(raw_bytes),
        },
    }


@router.get("/images/{img_id}")
def get_template_image(
    img_id: str,
    db: Session = Depends(get_db),
):
    """Phục vụ ảnh mẫu đã lưu (kèm RAM cache + Cache-Control immutable để tiết kiệm tối đa Neon Egress)."""
    clean_id = img_id.strip()
    if not re.match(r"^tplimg_[a-f0-9]{8,32}$", clean_id):
        raise HTTPException(status_code=404, detail="Không tìm thấy ảnh.")

    rec = _get_cached_template_image_map(db, [clean_id]).get(clean_id)
    if not rec:
        raise HTTPException(status_code=404, detail="Ảnh không tồn tại hoặc đã bị xóa.")

    try:
        raw_bytes = base64.b64decode(rec["data_base64"], validate=False)
        ctype = rec["content_type"]
    except Exception:
        raise HTTPException(status_code=500, detail="Không thể đọc dữ liệu ảnh.")

    return Response(
        content=raw_bytes,
        media_type=ctype,
        headers={
            "Cache-Control": "public, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("")
def upsert_message_template(
    payload: MessageTemplateUpsertPayload,
    current_user: AppUser = Depends(require_tab_access("message_templates")),
    db: Session = Depends(get_db),
):
    if len(payload.images) > MAX_TEMPLATE_IMAGES:
        raise HTTPException(status_code=400, detail=f"Mỗi mẫu chỉ được đính kèm tối đa {MAX_TEMPLATE_IMAGES} ảnh.")

    templates = _read_templates_raw(db)
    actor = (current_user.full_name or current_user.username).strip()
    is_admin = get_user_permissions(current_user)["is_admin"]
    now_str = get_vn_now().strftime("%Y-%m-%d %H:%M")

    cat = payload.category.strip() or "Khác"
    if cat not in TEMPLATE_CATEGORIES:
        cat = "Khác"

    clean_title = payload.title.strip()
    clean_content = payload.content.strip()
    clean_images = _normalize_image_meta_list(payload.images)
    target_id = (payload.id or "").strip()

    if target_id:
        for item in templates:
            if item.get("id") == target_id:
                owner_username = (item.get("owner_username") or "").strip()
                if not is_admin and owner_username and owner_username != current_user.username:
                    raise HTTPException(status_code=403, detail="Bạn chỉ được sửa mẫu do mình tạo.")
                old_img_ids = [
                    str(img.get("id") or "").strip()
                    for img in (item.get("images") or [])
                    if isinstance(img, dict)
                ]
                item["title"] = clean_title
                item["category"] = cat
                item["content"] = clean_content
                item["images"] = clean_images
                item["updated_at"] = now_str
                item["updated_by"] = actor
                _write_templates_raw(db, templates)
                _cleanup_removed_template_images(db, old_img_ids, templates)
                return {"ok": True, "template": item, "templates": templates}
        raise HTTPException(status_code=404, detail="Không tìm thấy mẫu tin nhắn cần sửa.")

    new_item = {
        "id": f"tpl_{uuid.uuid4().hex[:10]}",
        "title": clean_title,
        "category": cat,
        "content": clean_content,
        "images": clean_images,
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
    templates, dismissed = _read_store(db)
    is_admin = get_user_permissions(current_user)["is_admin"]
    found = next((t for t in templates if t.get("id") == tpl_id), None)
    if not found:
        raise HTTPException(status_code=404, detail="Không tìm thấy mẫu tin nhắn.")

    owner_username = (found.get("owner_username") or "").strip()
    if not is_admin and owner_username != current_user.username:
        raise HTTPException(status_code=403, detail="Chỉ Admin hoặc người tạo mới được xóa mẫu này.")

    old_img_ids = [
        str(img.get("id") or "").strip()
        for img in (found.get("images") or [])
        if isinstance(img, dict)
    ]
    remaining = [t for t in templates if t.get("id") != tpl_id]
    if tpl_id in DEFAULT_TEMPLATE_IDS and tpl_id not in dismissed:
        dismissed = [*dismissed, tpl_id]
    _write_store(db, remaining, dismissed)
    _cleanup_removed_template_images(db, old_img_ids, remaining)
    return {"ok": True, "templates": remaining}


@router.post("/reset-defaults")
def reset_default_templates(
    _: AppUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    existing, _ = _read_store(db)
    existing_ids = {t.get("id") for t in existing}
    now_str = get_vn_now().strftime("%Y-%m-%d %H:%M")
    merged = list(existing)
    added = 0
    for d in DEFAULT_MESSAGE_TEMPLATES:
        if d["id"] not in existing_ids:
            merged.append({**d, "updated_at": now_str})
            added += 1
    _write_store(db, merged, [])
    return {"ok": True, "added": added, "templates": merged}
