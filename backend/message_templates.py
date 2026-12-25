import base64
import json
import re
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import desc, or_
from sqlalchemy.orm import Session

from backend.auth import get_current_user, require_admin, require_tab_access
from backend.rbac_config import employee_matches_field, get_module_scope, get_user_permissions, has_tab_access
from database.db import get_db
from database.models import AppConfig, AppUser, DimLead, FactLeadActivity, get_vn_now
from etl.utils import (
    is_zalo_channel,
    normalize_phone,
    resolve_api_page_id,
    resolve_canonical_page_name,
)

router = APIRouter(prefix="/api/templates", tags=["Message Templates"])

MESSAGE_TEMPLATES_CONFIG_KEY = "MESSAGE_TEMPLATES_JSON"
MESSAGE_ROADMAPS_CONFIG_KEY = "MESSAGE_ROADMAPS_JSON"
TEMPLATE_IMAGE_KEY_PREFIX = "TPL_IMG:"
MAX_TEMPLATE_IMAGES = 5
MAX_TEMPLATE_IMAGE_BYTES = 5 * 1024 * 1024
MAX_TEMPLATE_PDF_BYTES = 10 * 1024 * 1024
MAX_ROADMAP_STEPS = 10
ALLOWED_TEMPLATE_IMAGE_MIMES = {"image/jpeg", "image/png", "image/gif", "image/webp"}
ALLOWED_TEMPLATE_FILE_MIMES = ALLOWED_TEMPLATE_IMAGE_MIMES | {"application/pdf"}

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


class RoadmapStepPayload(BaseModel):
    id: Optional[str] = None
    kind: str = Field(..., pattern="^(text|images|pdf)$")
    content: str = Field(default="", max_length=4000)
    files: List[TemplateImageMetaPayload] = Field(default_factory=list)


class RoadmapUpsertPayload(BaseModel):
    id: Optional[str] = None
    title: str = Field(..., min_length=1, max_length=160)
    description: str = Field(default="", max_length=400)
    steps: List[RoadmapStepPayload] = Field(default_factory=list)


class RoadmapSendStepPayload(BaseModel):
    kind: str = Field(..., pattern="^(text|images|pdf)$")
    content: str = Field(default="", max_length=4000)
    file_ids: List[str] = Field(default_factory=list)


class RoadmapSendPayload(BaseModel):
    conversation_id: str = Field(..., min_length=1, max_length=160)
    page_id: Optional[str] = None
    roadmap_id: Optional[str] = None
    steps: List[RoadmapSendStepPayload] = Field(..., min_length=1, max_length=MAX_ROADMAP_STEPS)


DEFAULT_ROADMAP_PACKS: List[Dict[str, Any]] = [
    {
        "id": "rm_default_data_finance",
        "title": "Lộ trình Data Finance (K1-K2-K3)",
        "description": "Gửi tổng quan 3 khóa học, link Demo, sau đó đính kèm thêm ảnh/PDF giáo trình.",
        "steps": [
            {
                "id": "rms_df_1",
                "kind": "text",
                "content": (
                    "Em gửi {gender_title_lower} chương trình Data Finance dành riêng cho các anh chị làm trong lĩnh vực tài chính, kế toán ạ, mình sẽ có 3 khoá học với 3 module:\n"
                    "K1. Ứng dụng Power BI xây dựng báo cáo quản trị tài chính & kinh doanh - 10 buổi - 4.5 triệu\n"
                    "K2. Ứng dụng Power Query, Excel và AI cho tài chính kế toán - 14 buổi - 5 triệu\n"
                    "K3. Ứng dụng Power BI xây dựng báo cáo tài chính & phân tích (khóa Elearning) - 9 buổi\n\n"
                    "Hiện tại bên em đang có chương trình khi mình đăng ký 2 khoá đầu sẽ được tặng khoá 3 thì học phí giảm còn 7.5tr nhé ạ."
                ),
                "files": [],
            },
            {
                "id": "rms_df_2",
                "kind": "text",
                "content": (
                    "Đây là link Demo học viên trả bài sau khoá học, cũng là report mình sẽ xây dựng trong khoá học {gender_title_lower} tham khảo ạ:\n"
                    "K1.1: https://app.powerbi.com/view?r=eyJrIjoiOWZhY2Q1ZmYtYTNhNy00Yzg4LWI1YjQtZmRhYTUyOWY5MWI2IiwidCI6IjkzOGJhZDgxLWU1NWItNGQ2MS04MDliLWIwZGRmMWU1NmM1ZCIsImMiOjEwfQ%3D%3D\n"
                    "K1.2: Báo cáo Lãi Lỗ: https://app.powerbi.com/view?r=eyJrIjoiOGVkY2FjMDMtNzRkMy00NWEzLTg5MWUtOTM5YjgxZGQyYjUyIiwidCI6IjkzOGJhZDgxLWU1NWItNGQ2MS04MDliLWIwZGRmMWU1NmM1ZCIsImMiOjEwfQ%3D%3D\n"
                    "K3: https://app.powerbi.com/view?r=eyJrIjoiMTQxNTkzNDYtYzlhNS00ZTg3LTlkMDMtYzVjN2Y1MWFkNjY3IiwidCI6IjkzOGJhZDgxLWU1NWItNGQ2MS04MDliLWIwZGRmMWU1NmM1ZCIsImMiOjEwfQ%3D%3D"
                ),
                "files": [],
            },
        ],
        "created_by": "Hệ thống EzTech",
    }
]


def _normalize_roadmap_steps(raw_steps: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw_steps, list):
        return []
    out: List[Dict[str, Any]] = []
    for st in raw_steps[:MAX_ROADMAP_STEPS]:
        if isinstance(st, RoadmapStepPayload):
            sid = (st.id or "").strip() or f"rms_{uuid.uuid4().hex[:8]}"
            kind = st.kind
            content = st.content.strip()
            files = _normalize_image_meta_list(st.files)
        elif isinstance(st, dict):
            sid = str(st.get("id") or "").strip() or f"rms_{uuid.uuid4().hex[:8]}"
            kind = str(st.get("kind") or "text").strip().lower()
            content = str(st.get("content") or "").strip()
            files = _normalize_image_meta_list(st.get("files"))
        else:
            continue
        if kind not in ("text", "images", "pdf"):
            continue
        if kind == "text":
            if not content:
                continue
            out.append({"id": sid, "kind": "text", "content": content, "files": []})
        elif kind == "images":
            img_files = [f for f in files if f["content_type"] != "application/pdf"]
            if not img_files:
                continue
            out.append({"id": sid, "kind": "images", "content": "", "files": img_files})
        elif kind == "pdf":
            pdf_files = [f for f in files if f["content_type"] == "application/pdf"]
            if not pdf_files:
                continue
            out.append({"id": sid, "kind": "pdf", "content": "", "files": pdf_files})
    return out


def _read_roadmaps_raw(db: Session) -> List[Dict[str, Any]]:
    cfg = db.query(AppConfig).filter(AppConfig.config_key == MESSAGE_ROADMAPS_CONFIG_KEY).first()
    if cfg and cfg.config_value:
        try:
            parsed = json.loads(cfg.config_value)
            if isinstance(parsed, list):
                return [item for item in parsed if isinstance(item, dict) and item.get("id")]
        except Exception:
            pass
    now_str = get_vn_now().strftime("%Y-%m-%d %H:%M")
    seeded = [dict(r, updated_at=now_str) for r in DEFAULT_ROADMAP_PACKS]
    _write_roadmaps_raw(db, seeded)
    return seeded


def _write_roadmaps_raw(db: Session, items: List[Dict[str, Any]]) -> None:
    payload_str = json.dumps(items, ensure_ascii=False)
    cfg = db.query(AppConfig).filter(AppConfig.config_key == MESSAGE_ROADMAPS_CONFIG_KEY).first()
    now_vn = get_vn_now()
    if cfg:
        cfg.config_value = payload_str
        cfg.updated_at = now_vn
    else:
        db.add(
            AppConfig(
                config_key=MESSAGE_ROADMAPS_CONFIG_KEY,
                config_value=payload_str,
                updated_at=now_vn,
            )
        )
    db.commit()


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
    remaining_roadmaps: Optional[List[Dict[str, Any]]] = None,
) -> None:
    if not candidate_ids:
        return
    still_used = {
        str(img.get("id") or "").strip()
        for t in remaining_templates
        for img in (t.get("images") or [])
        if isinstance(img, dict)
    }
    roadmaps_to_check = remaining_roadmaps if remaining_roadmaps is not None else _read_roadmaps_raw(db)
    for rm in roadmaps_to_check:
        for st in (rm.get("steps") or []):
            if isinstance(st, dict):
                for f in (st.get("files") or []):
                    if isinstance(f, dict) and f.get("id"):
                        still_used.add(str(f["id"]).strip())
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
    """Lưu 1 ảnh hoặc file PDF đính kèm cho mẫu tin nhắn / lộ trình (lưu tách khỏi JSON danh sách để tránh tốn Neon Egress)."""
    ctype = payload.content_type.split(";")[0].strip().lower()
    if ctype == "image/jpg":
        ctype = "image/jpeg"
    if not ctype and payload.filename.lower().endswith(".pdf"):
        ctype = "application/pdf"
    if ctype not in ALLOWED_TEMPLATE_FILE_MIMES:
        raise HTTPException(
            status_code=400,
            detail=f"Định dạng '{payload.content_type}' không hỗ trợ (chỉ nhận JPG/PNG/GIF/WEBP hoặc PDF).",
        )

    b64_str = payload.data_base64.strip()
    if "," in b64_str and b64_str.lower().startswith("data:"):
        b64_str = b64_str.split(",", 1)[1].strip()
    try:
        raw_bytes = base64.b64decode(b64_str, validate=True)
    except Exception:
        raise HTTPException(status_code=400, detail="Dữ liệu file base64 không hợp lệ.")

    if not raw_bytes:
        raise HTTPException(status_code=400, detail="File rỗng (0 bytes).")
    is_pdf = ctype == "application/pdf"
    max_bytes = MAX_TEMPLATE_PDF_BYTES if is_pdf else MAX_TEMPLATE_IMAGE_BYTES
    if len(raw_bytes) > max_bytes:
        limit_mb = max_bytes // (1024 * 1024)
        raise HTTPException(status_code=400, detail=f"Dung lượng file vượt quá giới hạn {limit_mb}MB.")

    img_id = f"tplimg_{uuid.uuid4().hex[:16]}"
    default_ext = ".pdf" if is_pdf else ".jpg"
    clean_fname = (payload.filename or f"{img_id}{default_ext}").strip()[:180]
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
    """Phục vụ ảnh / PDF mẫu đã lưu (kèm RAM cache + Cache-Control immutable để tiết kiệm tối đa Neon Egress)."""
    clean_id = img_id.strip()
    if not re.match(r"^tplimg_[a-f0-9]{8,32}$", clean_id):
        raise HTTPException(status_code=404, detail="Không tìm thấy tệp đính kèm.")

    rec = _get_cached_template_image_map(db, [clean_id]).get(clean_id)
    if not rec:
        raise HTTPException(status_code=404, detail="Tệp không tồn tại hoặc đã bị xóa.")

    try:
        raw_bytes = base64.b64decode(rec["data_base64"], validate=False)
        ctype = rec["content_type"]
    except Exception:
        raise HTTPException(status_code=500, detail="Không thể đọc dữ liệu tệp.")

    headers = {
        "Cache-Control": "public, max-age=31536000, immutable",
        "X-Content-Type-Options": "nosniff",
    }
    if ctype == "application/pdf":
        safe_name = re.sub(r'[^a-zA-Z0-9._\- ]', '_', str(rec.get("filename") or f"{clean_id}.pdf"))
        headers["Content-Disposition"] = f'inline; filename="{safe_name}"'

    return Response(
        content=raw_bytes,
        media_type=ctype,
        headers=headers,
    )


@router.get("/roadmaps")
def list_roadmap_packs(
    current_user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not (has_tab_access(current_user, "message_templates") or has_tab_access(current_user, "remind")):
        raise HTTPException(status_code=403, detail="Bạn không có quyền xem Bộ lộ trình.")
    return {"roadmaps": _read_roadmaps_raw(db)}


@router.post("/roadmaps")
def upsert_roadmap_pack(
    payload: RoadmapUpsertPayload,
    current_user: AppUser = Depends(require_tab_access("message_templates")),
    db: Session = Depends(get_db),
):
    clean_steps = _normalize_roadmap_steps(payload.steps)
    if not clean_steps:
        raise HTTPException(status_code=400, detail="Bộ lộ trình cần ít nhất 1 bước (tin nhắn, ảnh hoặc PDF).")

    roadmaps = _read_roadmaps_raw(db)
    actor = (current_user.full_name or current_user.username).strip()
    is_admin = get_user_permissions(current_user)["is_admin"]
    now_str = get_vn_now().strftime("%Y-%m-%d %H:%M")

    clean_title = payload.title.strip()
    clean_desc = payload.description.strip()
    target_id = (payload.id or "").strip()

    if target_id:
        for item in roadmaps:
            if item.get("id") == target_id:
                owner_username = (item.get("owner_username") or "").strip()
                if not is_admin and owner_username and owner_username != current_user.username:
                    raise HTTPException(status_code=403, detail="Bạn chỉ được sửa bộ lộ trình do mình tạo.")
                old_file_ids = [
                    str(f.get("id") or "").strip()
                    for st in (item.get("steps") or [])
                    if isinstance(st, dict)
                    for f in (st.get("files") or [])
                    if isinstance(f, dict)
                ]
                item["title"] = clean_title
                item["description"] = clean_desc
                item["steps"] = clean_steps
                item["updated_at"] = now_str
                item["updated_by"] = actor
                _write_roadmaps_raw(db, roadmaps)
                _cleanup_removed_template_images(db, old_file_ids, _read_templates_raw(db), roadmaps)
                return {"ok": True, "roadmap": item, "roadmaps": roadmaps}
        raise HTTPException(status_code=404, detail="Không tìm thấy bộ lộ trình cần sửa.")

    new_item = {
        "id": f"rm_{uuid.uuid4().hex[:10]}",
        "title": clean_title,
        "description": clean_desc,
        "steps": clean_steps,
        "created_by": actor,
        "owner_username": current_user.username,
        "updated_at": now_str,
    }
    roadmaps.insert(0, new_item)
    _write_roadmaps_raw(db, roadmaps)
    return {"ok": True, "roadmap": new_item, "roadmaps": roadmaps}


@router.delete("/roadmaps/{rm_id}")
def delete_roadmap_pack(
    rm_id: str,
    current_user: AppUser = Depends(require_tab_access("message_templates")),
    db: Session = Depends(get_db),
):
    roadmaps = _read_roadmaps_raw(db)
    is_admin = get_user_permissions(current_user)["is_admin"]
    found = next((r for r in roadmaps if r.get("id") == rm_id), None)
    if not found:
        raise HTTPException(status_code=404, detail="Không tìm thấy bộ lộ trình.")
    owner_username = (found.get("owner_username") or "").strip()
    if not is_admin and owner_username != current_user.username:
        raise HTTPException(status_code=403, detail="Chỉ Admin hoặc người tạo mới được xóa bộ lộ trình này.")

    old_file_ids = [
        str(f.get("id") or "").strip()
        for st in (found.get("steps") or [])
        if isinstance(st, dict)
        for f in (st.get("files") or [])
        if isinstance(f, dict)
    ]
    remaining = [r for r in roadmaps if r.get("id") != rm_id]
    _write_roadmaps_raw(db, remaining)
    _cleanup_removed_template_images(db, old_file_ids, _read_templates_raw(db), remaining)
    return {"ok": True, "roadmaps": remaining}


@router.get("/roadmaps/lookup")
def lookup_roadmap_recipients(
    q: str = Query(..., min_length=2, max_length=120),
    current_user: AppUser = Depends(require_tab_access("message_templates")),
    db: Session = Depends(get_db),
):
    """Tìm nhanh hội thoại Pancake của khách theo SĐT hoặc tên để gửi lộ trình (ưu tiên Zalo có token)."""
    from etl.pipeline import get_token_for_page

    clean_q = q.strip()
    digits = re.sub(r"\D", "", clean_q)
    norm_p = normalize_phone(clean_q) if len(digits) >= 8 else None

    query = (
        db.query(
            FactLeadActivity.conversation_id,
            FactLeadActivity.status_tag,
            FactLeadActivity.assigned_users,
            FactLeadActivity.contacted_at,
            DimLead.id.label("lead_id"),
            DimLead.name,
            DimLead.phone_number,
            DimLead.page_id,
            DimLead.first_created_at,
        )
        .join(DimLead, FactLeadActivity.lead_id == DimLead.id)
        .filter(~FactLeadActivity.conversation_id.like("pzl_g_%"))
    )

    if norm_p:
        like_pat = f"%{norm_p[-9:]}%"
        query = query.filter(
            or_(
                DimLead.phone_number == norm_p,
                DimLead.phone_number.ilike(like_pat),
            )
        )
    elif len(digits) >= 4:
        query = query.filter(
            or_(
                DimLead.phone_number.ilike(f"%{digits}%"),
                DimLead.name.ilike(f"%{clean_q}%"),
            )
        )
    else:
        query = query.filter(DimLead.name.ilike(f"%{clean_q}%"))

    rows = query.order_by(desc(FactLeadActivity.contacted_at), desc(FactLeadActivity.id)).limit(40).all()

    is_personal = get_module_scope(current_user, "remind") == "personal" and not get_user_permissions(current_user)["is_admin"]
    emp_name = (current_user.employee_name or current_user.full_name or "").strip()

    items: List[Dict[str, Any]] = []
    seen_cids: set[str] = set()
    for r in rows:
        if r.conversation_id in seen_cids:
            continue
        # Nếu nhân viên scope cá nhân tìm theo tên chung (không gõ đúng SĐT 9-10 số) thì lọc theo nhân viên phụ trách
        if is_personal and not norm_p and emp_name:
            if not employee_matches_field(r.assigned_users or "", emp_name):
                continue
        seen_cids.add(r.conversation_id)
        page_name = resolve_canonical_page_name(r.page_id, fallback=r.page_id)
        api_pid = resolve_api_page_id(r.page_id, r.conversation_id)
        is_zl = is_zalo_channel(page_name, r.conversation_id)
        has_tok = bool(get_token_for_page(api_pid, r.conversation_id))
        items.append(
            {
                "conversation_id": r.conversation_id,
                "lead_id": r.lead_id,
                "name": r.name or "Khách hàng",
                "phone_number": r.phone_number or "",
                "page_id": r.page_id,
                "page_name": page_name,
                "is_zalo": is_zl,
                "assigned_users": r.assigned_users or "Chưa phân công",
                "status_tag": r.status_tag or "",
                "has_token": has_tok,
                "last_contact_at": (r.contacted_at or r.first_created_at).strftime("%Y-%m-%d %H:%M")
                if (r.contacted_at or r.first_created_at)
                else None,
            }
        )

    items.sort(key=lambda x: (1 if x["has_token"] else 0, 1 if x["is_zalo"] else 0, x["last_contact_at"] or ""), reverse=True)
    return {"items": items[:15]}


@router.post("/roadmaps/send")
def send_roadmap_pack(
    payload: RoadmapSendPayload,
    current_user: AppUser = Depends(require_tab_access("message_templates")),
    db: Session = Depends(get_db),
):
    """Gửi tuần tự nhiều tin nhắn, ảnh và file PDF trong 1 lượt tới 1 hội thoại Pancake."""
    try:
        from backend.ai_copilot import _POST_SEND_HOOKS
        from backend.broadcast import _send_images_with_auto_reupload, decode_broadcast_images
        from etl.pancake_client import PancakeClient
        from etl.pipeline import get_token_for_page

        pair = (
            db.query(FactLeadActivity, DimLead)
            .join(DimLead, FactLeadActivity.lead_id == DimLead.id)
            .filter(FactLeadActivity.conversation_id == payload.conversation_id.strip())
            .first()
        )
        if not pair:
            raise HTTPException(status_code=404, detail="Không tìm thấy hội thoại đích trong hệ thống.")

        act_row, lead_row = pair
        target_page_raw = (payload.page_id or lead_row.page_id or "").strip()
        api_page_id = resolve_api_page_id(target_page_raw, act_row.conversation_id)
        page_tok = get_token_for_page(api_page_id, act_row.conversation_id)
        page_name = resolve_canonical_page_name(target_page_raw, fallback=target_page_raw)
        if not page_tok:
            raise HTTPException(
                status_code=400,
                detail=f"Chưa cấu hình Pancake Token cho kênh '{page_name}'. Vui lòng vào Bot Gửi Tin → Cấu hình Token Pancake.",
            )

        # Nạp trước toàn bộ tệp (ảnh + PDF) từ RAM cache / AppConfig trong 1 lượt
        all_file_ids: List[str] = []
        for st in payload.steps:
            for fid in (st.file_ids or [])[:MAX_TEMPLATE_IMAGES]:
                clean_fid = str(fid or "").strip()
                if clean_fid and re.match(r"^tplimg_[a-f0-9]{8,32}$", clean_fid) and clean_fid not in all_file_ids:
                    all_file_ids.append(clean_fid)
        file_map = _get_cached_template_image_map(db, all_file_ids) if all_file_ids else {}

        client = PancakeClient(api_token=page_tok)
        is_zl = is_zalo_channel(page_name, act_row.conversation_id)
        results: List[Dict[str, Any]] = []
        sent_count = 0
        failed_count = 0

        for idx, st in enumerate(payload.steps):
            if idx > 0:
                time.sleep(0.8)

            if st.kind == "text":
                txt = st.content.strip()
                if not txt:
                    results.append({"step_index": idx, "kind": "text", "label": f"Tin nhắn #{idx + 1}", "success": False, "error": "Nội dung rỗng."})
                    failed_count += 1
                    continue
                res = client.send_message(api_page_id, act_row.conversation_id, message=txt)
                if res.get("success"):
                    sent_count += 1
                    results.append({"step_index": idx, "kind": "text", "label": f"Tin nhắn #{idx + 1}", "success": True})
                else:
                    failed_count += 1
                    results.append({
                        "step_index": idx,
                        "kind": "text",
                        "label": f"Tin nhắn #{idx + 1}",
                        "success": False,
                        "error": str(res.get("message") or "Gửi tin nhắn thất bại."),
                    })
            elif st.kind == "images":
                raw_imgs = [file_map[fid] for fid in (st.file_ids or [])[:MAX_TEMPLATE_IMAGES] if fid in file_map]
                if not raw_imgs:
                    failed_count += 1
                    results.append({"step_index": idx, "kind": "images", "label": f"Ảnh #{idx + 1}", "success": False, "error": "Không tìm thấy dữ liệu ảnh."})
                    continue
                try:
                    decoded = decode_broadcast_images(raw_imgs)
                except ValueError as exc:
                    failed_count += 1
                    results.append({"step_index": idx, "kind": "images", "label": f"Ảnh #{idx + 1}", "success": False, "error": str(exc)})
                    continue
                img_res = _send_images_with_auto_reupload(
                    client=client,
                    api_page_id=api_page_id,
                    conversation_id=act_row.conversation_id,
                    decoded_images=decoded,
                    uploaded_cache={},
                    is_zalo=is_zl,
                )
                if img_res.get("success"):
                    sent_count += 1
                    results.append({"step_index": idx, "kind": "images", "label": f"{len(decoded)} ảnh", "success": True})
                else:
                    failed_count += 1
                    results.append({
                        "step_index": idx,
                        "kind": "images",
                        "label": f"{len(decoded)} ảnh",
                        "success": False,
                        "error": str(img_res.get("message") or "Gửi ảnh thất bại."),
                    })
            elif st.kind == "pdf":
                pdf_recs = [file_map[fid] for fid in (st.file_ids or [])[:MAX_TEMPLATE_IMAGES] if fid in file_map]
                if not pdf_recs:
                    failed_count += 1
                    results.append({"step_index": idx, "kind": "pdf", "label": f"PDF #{idx + 1}", "success": False, "error": "Không tìm thấy file PDF."})
                    continue
                step_ok = True
                step_err = ""
                sent_names: List[str] = []
                for p_i, rec in enumerate(pdf_recs):
                    if p_i > 0:
                        time.sleep(0.6)
                    try:
                        pdf_bytes = base64.b64decode(rec["data_base64"], validate=False)
                    except Exception:
                        step_ok = False
                        step_err = f"Lỗi giải mã PDF '{rec['filename']}'."
                        break
                    up_res = client.upload_content(
                        page_id=api_page_id,
                        file_bytes=pdf_bytes,
                        filename=rec["filename"],
                        content_type="application/pdf",
                        conversation_id=act_row.conversation_id,
                    )
                    if not up_res.get("success") or not up_res.get("id"):
                        step_ok = False
                        step_err = str(up_res.get("message") or f"Upload PDF '{rec['filename']}' thất bại.")
                        break
                    send_res = client.send_message(
                        page_id=api_page_id,
                        conversation_id=act_row.conversation_id,
                        message="",
                        action="reply_inbox",
                        content_ids=[str(up_res["id"])],
                    )
                    if not send_res.get("success"):
                        step_ok = False
                        step_err = str(send_res.get("message") or f"Gửi PDF '{rec['filename']}' thất bại.")
                        break
                    sent_names.append(rec["filename"])
                if step_ok:
                    sent_count += 1
                    results.append({
                        "step_index": idx,
                        "kind": "pdf",
                        "label": ", ".join(sent_names) or "File PDF",
                        "success": True,
                    })
                else:
                    failed_count += 1
                    results.append({
                        "step_index": idx,
                        "kind": "pdf",
                        "label": pdf_recs[0]["filename"],
                        "success": False,
                        "error": step_err,
                    })

        if sent_count > 0:
            act_row.is_contacted = True
            act_row.contacted_at = get_vn_now()
            db.commit()
            for hook in _POST_SEND_HOOKS:
                try:
                    hook()
                except Exception:
                    pass

        return {
            "ok": failed_count == 0,
            "sent_count": sent_count,
            "failed_count": failed_count,
            "recipient_name": lead_row.name or lead_row.phone_number or act_row.conversation_id,
            "page_name": page_name,
            "results": results,
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Lỗi gửi lộ trình: {str(exc)[:180]}")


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
