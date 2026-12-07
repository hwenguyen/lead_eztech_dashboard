import json
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.auth import get_current_user, require_admin, require_tab_access
from backend.rbac_config import get_user_permissions, has_tab_access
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


class MessageTemplateUpsertPayload(BaseModel):
    id: Optional[str] = None
    title: str = Field(..., min_length=1, max_length=160)
    category: str = Field(default="Tư vấn / Khai thác", max_length=80)
    content: str = Field(..., min_length=1, max_length=4000)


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
    templates, dismissed = _read_store(db)
    is_admin = get_user_permissions(current_user)["is_admin"]
    found = next((t for t in templates if t.get("id") == tpl_id), None)
    if not found:
        raise HTTPException(status_code=404, detail="Không tìm thấy mẫu tin nhắn.")

    owner_username = (found.get("owner_username") or "").strip()
    if not is_admin and owner_username != current_user.username:
        raise HTTPException(status_code=403, detail="Chỉ Admin hoặc người tạo mới được xóa mẫu này.")

    remaining = [t for t in templates if t.get("id") != tpl_id]
    if tpl_id in DEFAULT_TEMPLATE_IDS and tpl_id not in dismissed:
        dismissed = [*dismissed, tpl_id]
    _write_store(db, remaining, dismissed)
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
