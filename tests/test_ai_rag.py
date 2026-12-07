"""Kiểm thử module AI RAG (chunking, cosine similarity, hybrid retrieval, live context)."""
import os
import sys

os.environ["DATABASE_URL"] = "sqlite:///./leads_data.db"
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from datetime import timedelta
from unittest.mock import patch
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from database.models import AppConfig, AppUser, Base, KnowledgeChunk, SalesDeal, DimLead, FactLeadActivity, RawConversation, Comment, get_vn_now
from backend.ai_rag import (
    AI_ASSISTANTS,
    ChatRequest,
    split_text_into_chunks,
    cosine_similarity,
    retrieve_relevant_chunks,
    build_live_data_context,
    chat_with_assistant,
    clear_ai_knowledge_cache,
    _parse_daily_review_json,
    _collect_recent_customer_messages_sample,
)
from etl.b2b_b2c_learner import run_b2b_b2c_learn


def test_ai_rag_pipeline():
    # 1. Kiểm thử tách đoạn văn bản (chunking)
    sample_text = "Đoạn 1 về khóa học Data Analyst.\n\n" + ("Nội dung chi tiết Power BI và SQL. " * 30)
    chunks = split_text_into_chunks(sample_text, max_chars=300, overlap=50)
    assert len(chunks) >= 2
    assert all(len(c) <= 300 for c in chunks)

    # 2. Kiểm thử độ tương đồng cosine
    assert abs(cosine_similarity([1.0, 0.0], [1.0, 0.0]) - 1.0) < 1e-6
    assert abs(cosine_similarity([1.0, 0.0], [0.0, 1.0]) - 0.0) < 1e-6

    # 3. Kiểm thử Hybrid Retrieval + Cô lập Category theo từng AI (Sale vs Kế toán)
    test_engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=test_engine)
    TestSession = sessionmaker(bind=test_engine)

    with TestSession() as db:
        clear_ai_knowledge_cache()
        db.add_all(
            [
                KnowledgeChunk(
                    doc_id="doc_sale_1",
                    doc_name="Kịch bản Sale",
                    category="sale",
                    chunk_index=0,
                    content="Cách xử lý khi khách chê học phí khóa Data Analyst cao: chia nhỏ lộ trình đóng 2 đợt.",
                    embedding=[0.9, 0.1, 0.0],
                ),
                KnowledgeChunk(
                    doc_id="doc_kt_1",
                    doc_name="Quy định Kế toán",
                    category="ke_toan",
                    chunk_index=0,
                    content="Công thức tính còn nợ = phải thu trừ đã thu trên bảng sales_deals.",
                    embedding=[0.1, 0.9, 0.0],
                ),
                SalesDeal(
                    deal_uid="deal_test_1",
                    ngay_thu="2026-11-16",
                    sdt="0988777666",
                    ho_ten="Nguyễn Văn A",
                    chuong_trinh="Data Analyst",
                    da_thu=3000000,
                    phai_thu=5000000,
                    tong_tien=5000000,
                    con_no=2000000,
                ),
            ]
        )
        db.commit()

        # AI Sale chỉ lấy tài liệu category 'sale' / 'chung', không bốc nhầm 'ke_toan'
        sale_res = retrieve_relevant_chunks(db, "khách chê học phí cao", ["sale", "chung"], api_key="", top_k=3)
        assert len(sale_res) == 1
        assert sale_res[0]["doc_name"] == "Kịch bản Sale"

        # AI Kế toán lấy dữ liệu công nợ trực tiếp từ bảng sales_deals
        kt_ctx, kt_tools = build_live_data_context(db, "ke_toan", "Kiểm tra công nợ SĐT 0988777666")
        assert "Nguyễn Văn A" in kt_ctx
        assert "2,000,000" in kt_ctx
        assert len(kt_tools) >= 1

        # AI Quy trình & SLA đọc dữ liệu Dashboard Tổng quan & tồn đọng Remind
        now_vn = get_vn_now()
        lead1 = DimLead(customer_id="c1", name="Khách 1", phone_number="0901111222", page_id="fb_page_1", first_created_at=now_vn - timedelta(days=1))
        lead2 = DimLead(customer_id="c2", name="Khách 2", phone_number="", page_id="fb_page_1", first_created_at=now_vn - timedelta(days=10))
        db.add_all([lead1, lead2])
        db.flush()
        db.add_all([
            FactLeadActivity(lead_id=lead1.id, conversation_id="conv_1", status_tag="Đào tạo, Remind", assigned_users="Tran Dat", contacted_at=now_vn - timedelta(days=9)),
            FactLeadActivity(lead_id=lead2.id, conversation_id="conv_2", status_tag="Có thông tin", assigned_users="", contacted_at=now_vn - timedelta(days=1)),
        ])
        db.commit()
        clear_ai_knowledge_cache()

        qt_ctx, qt_tools = build_live_data_context(db, "quy_trinh", "Kiểm tra tồn đọng Remind và chỉ số 7 ngày qua")
        assert "DỮ LIỆU DASHBOARD" in qt_ctx
        assert ">7 ngày quá hạn=1" in qt_ctx
        assert "Tran Dat" in qt_ctx
        assert len(qt_tools) >= 2

        # Câu hỏi thuần định nghĩa không gọi nặng dashboard
        rule_ctx, rule_tools = build_live_data_context(db, "quy_trinh", "Cách tính Lead Mới trên Dashboard?")
        assert rule_ctx == ""
        assert rule_tools == []

        # AI Sale đọc TOÀN BỘ hội thoại trên TẤT CẢ các page (3 page + >12 tin + sửa role customer + lọc pzl_g_ + Comment + checklist)
        p_test = "0912345678"
        l_tt = DimLead(customer_id="tt_u1", name="Chị Lan", phone_number=p_test, page_id="Anh Kế toán làm Data (TikTok)", first_created_at=now_vn - timedelta(days=5))
        l_fb = DimLead(customer_id="fb_u1", name="Chị Lan", phone_number=p_test, page_id="Anh Kế toán làm Data (Facebook)", first_created_at=now_vn - timedelta(days=4))
        l_zl = DimLead(customer_id="zl_u1", name="Chị Lan", phone_number=p_test, page_id="Hiền Minh Eztech", first_created_at=now_vn - timedelta(days=3))
        l_grp = DimLead(customer_id="zl_g1", name="Nhóm Lớp", phone_number=p_test, page_id="Hiền Minh Eztech", first_created_at=now_vn - timedelta(days=2))
        db.add_all([l_tt, l_fb, l_zl, l_grp])
        db.flush()
        db.add_all([
            FactLeadActivity(lead_id=l_tt.id, conversation_id="tt_conv_1", status_tag="HV TCKT, đã add", assigned_users="Tran Dat", message_count=2, contacted_at=now_vn - timedelta(days=5)),
            FactLeadActivity(lead_id=l_fb.id, conversation_id="fb_conv_1", status_tag="Có thông tin", assigned_users="Tran Dat", message_count=2, contacted_at=now_vn - timedelta(days=4)),
            FactLeadActivity(lead_id=l_zl.id, conversation_id="pzl_u_1", status_tag="Đã gửi TT, Remind", assigned_users="Hien Minh", message_count=15, contacted_at=now_vn - timedelta(days=1)),
            FactLeadActivity(lead_id=l_grp.id, conversation_id="pzl_g_999", status_tag="Nhóm", assigned_users="", message_count=500, contacted_at=now_vn),
        ])
        zl_msgs = [
            {"message": "<div>Tin đầu tiên số 1: link giữa các file dễ lỗi và tick chọn và kéo thả</div>", "role": "Admin", "inserted_at": "2026-11-10T02:00:00"},
            {"message": "<div>Em gửi lộ trình K1. K2. K3 combo 7.5tr nhé ạ</div>", "role": "Admin", "inserted_at": "2026-11-10T02:05:00"},
        ] + [
            {"message": f"<div>Tin nhắn phụ thứ {k}</div>", "role": "Khách hàng" if k % 2 == 0 else "Admin", "inserted_at": f"2026-11-11T02:{k:02d}:00"}
            for k in range(3, 15)
        ] + [
            {"message": "<div>Mời chị tham gia Data Talk cuối tuần này nhé ạ</div>", "role": "Admin", "inserted_at": "2026-11-15T02:00:00"},
        ]
        db.add_all([
            RawConversation(pancake_id="tt_conv_1", page_id="Anh Kế toán làm Data (TikTok)", payload={"messages": [
                {"message": "<div>Em làm kế toán xây dựng hay phải tổng hợp Excel</div>", "role": "Khách hàng", "inserted_at": "2026-11-09T02:00:00"},
            ]}),
            RawConversation(pancake_id="fb_conv_1", page_id="Anh Kế toán làm Data (Facebook)", payload={"messages": [
                {"message": "<div>Chị nhắn bên FB hỏi thêm học phí</div>", "role": "customer", "inserted_at": "2026-11-09T03:00:00"},
            ]}),
            RawConversation(
                pancake_id="pzl_u_1",
                page_id="Hiền Minh Eztech",
                payload={
                    "messages": zl_msgs,
                    "notes": [
                        {
                            "message": "Khách làm kế toán tổng hợp đang dùng MISA, file Excel nặng, muốn đối chiếu sao kê và lên báo cáo lãi lỗ P&L cho sếp",
                            "created_by": {"fb_name": "Hiền Minh Lý"},
                            "removed_at": None,
                        }
                    ],
                },
            ),
            RawConversation(pancake_id="pzl_g_999", page_id="Hiền Minh Eztech", payload={"messages": [
                {"message": "<div>NOI_DUNG_NHOM_PHAI_BI_LOC</div>", "role": "Khách hàng", "inserted_at": "2026-11-16T02:00:00"},
            ]}),
            Comment(
                comment_id="cmt_1",
                page_id="fb_1",
                page_name="Anh Kế toán làm Data (Facebook)",
                customer_id="fb_u1",
                phone_number=p_test,
                message="Quan tâm khóa Power Query ạ",
                inserted_at=now_vn - timedelta(days=5),
                payload={
                    "page_customer": {
                        "notes": [
                            {
                                "message": "Trần Đạt đã add Zalo, khách hay phải tăng ca tối",
                                "created_by": {"fb_name": "Trần Đạt"},
                            }
                        ]
                    }
                },
            ),
        ])
        db.commit()

        sale_ctx, sale_tools = build_live_data_context(db, "sale", f"Soạn tin remind cho SĐT {p_test}")
        # Đọc đủ cả 3 page (không cắt ở 2 page) và loại bỏ nhóm Zalo pzl_g_
        assert "Anh Kế toán làm Data (TikTok)" in sale_ctx
        assert "Anh Kế toán làm Data (Facebook)" in sale_ctx
        assert "Hiền Minh Eztech" in sale_ctx
        assert "NOI_DUNG_NHOM_PHAI_BI_LOC" not in sale_ctx
        # Đọc đủ >12 tin (thấy tin đầu tiên số 1) và không bị cắt mất tin cũ
        assert "Tin đầu tiên số 1" in sale_ctx
        # Nhận diện đúng role='customer' là Khách (không bị nhầm thành Sale/Admin)
        assert "Khách: Chị nhắn bên FB hỏi thêm học phí" in sale_ctx
        # Đọc được Comment và tạo Checklist cấm lặp Step 2A / Step 3 / Data Talk
        assert "Quan tâm khóa Power Query ạ" in sale_ctx
        assert "Step 2A" in sale_ctx
        assert "Vòng 8: Data Talk" in sale_ctx
        assert "CẤM TUYỆT ĐỐI gửi lại Step 1, Step 2A" in sale_ctx
        # Retrieve được Note của Admin (từ cả RawConversation.payload.notes và Comment.payload.page_customer.notes) & chẩn đoán đúng nỗi đau
        assert "CHẨN ĐOÁN NHANH HỒ SƠ, GHI CHÚ CỦA ADMIN & NỖI ĐAU KHÁCH HÀNG" in sale_ctx
        assert "Note của Hiền Minh Lý" in sale_ctx
        assert "đang dùng MISA, file Excel nặng" in sale_ctx
        assert "Note của Trần Đạt" in sale_ctx
        assert "Quá tải thao tác thủ công trên Excel" in sale_ctx
        assert "Đang dùng phần mềm kế toán (MISA" in sale_ctx
        assert "Áp lực lên Báo cáo quản trị / Dashboard" in sale_ctx
        assert any("Ghi chú của Admin/Sale" in t for t in sale_tools)
        assert "Chẩn đoán nỗi đau khách hàng" in sale_tools
        # Không gọi thừa KPI Lead 7 ngày khi chỉ tra SĐT khách
        assert not any("KPI Lead 7 ngày" in t for t in sale_tools)

        # Kiểm thử parse JSON & ẩn SĐT khi tạo AI Đánh giá hằng ngày
        parsed = _parse_daily_review_json(
            '```json\n{"summary_status":"critical","headline":"Test","overview":["A"],"customer_insight":["B"],"process_sla":["C"],"actions":["D"]}\n```'
        )
        assert parsed["summary_status"] == "critical"
        assert parsed["overview"] == ["A"]
        assert parsed["actions"] == ["D"]

        msg_sample = _collect_recent_customer_messages_sample(db, now_vn, limit_convs=10)
        assert "Chị nhắn bên FB hỏi thêm học phí" in msg_sample
        assert p_test not in msg_sample  # không lộ SĐT trong mẫu insight

    print("ALL AI RAG TESTS PASSED!")


def test_b2b_b2c_assistant_and_learner():
    assert AI_ASSISTANTS["b2b_b2c"]["categories"] == ["b2b_b2c", "sale", "chung"]

    test_engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=test_engine)
    TestSession = sessionmaker(bind=test_engine)

    with TestSession() as db:
        clear_ai_knowledge_cache()
        now_vn = get_vn_now()
        user_admin = AppUser(
            username="admin_u",
            password_hash="x",
            salt="s",
            full_name="Nguyen Gia Huy",
            role="admin",
            is_active=True,
        )
        db.add(user_admin)
        db.add_all([
            KnowledgeChunk(
                doc_id="doc_b2b_1",
                doc_name="Flow B2B",
                category="b2b_b2c",
                chunk_index=0,
                content="Flow B2B: Dùng Excel + Power Query để dễ triển khai và tối ưu chi phí cho doanh nghiệp.",
                embedding=[0.95, 0.05, 0.0],
            ),
            KnowledgeChunk(
                doc_id="doc_kt_only",
                doc_name="Kế toán nội bộ",
                category="ke_toan",
                chunk_index=0,
                content="Tài khoản VPBank 9999336666 chỉ dùng cho thu tiền kế toán.",
                embedding=[0.05, 0.95, 0.0],
            ),
        ])

        # Seed khách B2B không có SĐT (phone_number=None) và 1 khách B2B có SĐT
        ld_oanh = DimLead(
            customer_id="cust_oanh",
            name="Hoàng Oanh",
            phone_number=None,
            page_id="Tuấn Anh Data",
            first_created_at=now_vn - timedelta(days=5),
        )
        ld_an = DimLead(
            customer_id="cust_an",
            name="Viên Kim An",
            phone_number="0764168166",
            page_id="Eztech Phân Tích Dữ Liệu",
            first_created_at=now_vn - timedelta(days=3),
        )
        db.add_all([ld_oanh, ld_an])
        db.flush()
        db.add_all([
            FactLeadActivity(
                lead_id=ld_oanh.id,
                conversation_id="pzl_u_b2b_oanh",
                status_tag="B2C,Có thông tin,B2B",
                assigned_users="Nguyen Gia Huy",
                message_count=45,
                contacted_at=now_vn - timedelta(hours=4),
                updated_at=now_vn - timedelta(hours=4),
            ),
            FactLeadActivity(
                lead_id=ld_an.id,
                conversation_id="pzl_u_b2b_an",
                status_tag="Quan tâm sâu,B2B",
                assigned_users="Trần Đạt",
                message_count=30,
                contacted_at=now_vn - timedelta(days=1),
                updated_at=now_vn - timedelta(days=1),
            ),
        ])
        db.add_all([
            RawConversation(
                pancake_id="pzl_u_b2b_oanh",
                page_id="Tuấn Anh Data",
                payload={
                    "messages": [
                        {"message": "<div>Bên chị muốn tự động hóa báo cáo công nợ nhiều chi nhánh bằng Excel</div>", "role": "Khách hàng", "inserted_at": "2026-12-02T09:00:00"},
                        {"message": "<div>Bên em đề xuất mình sử dụng Excel + Power Query để dễ quản trị mà chi phí hợp lý nhé ạ.</div>", "role": "Admin", "inserted_at": "2026-12-03T09:03:49"},
                        {"message": "<div>Gửi thêm case chi tiết qua số 0912345678 giúp chị nhé</div>", "role": "Khách hàng", "inserted_at": "2026-12-04T10:00:00"},
                        {"message": "<div>Dạ em xin file mẫu để dựng SOW và plan triển khai gửi mình ạ.</div>", "role": "Admin", "inserted_at": "2026-12-05T11:00:00"},
                    ],
                    "notes": [{"message": "Khách doanh nghiệp chuỗi cửa hàng cần SOW Power Query", "created_by": {"fb_name": "Nguyen Gia Huy"}}],
                },
            ),
            RawConversation(
                pancake_id="pzl_u_b2b_an",
                page_id="Eztech Phân Tích Dữ Liệu",
                payload={
                    "messages": [
                        {"message": "<div>Bên anh cần Power BI kết nối ERP</div>", "role": "Khách hàng", "inserted_at": "2026-12-01T08:00:00"},
                        {"message": "<div>Dạ bên em tư vấn giải pháp Power BI doanh nghiệp ạ</div>", "role": "Admin", "inserted_at": "2026-12-01T08:05:00"},
                    ]
                },
            ),
        ])
        db.commit()

        # 1. RAG chỉ lấy category b2b_b2c / sale / chung, không dính ke_toan
        rag_hits = retrieve_relevant_chunks(db, "giải pháp Power Query chi phí hợp lý B2B", ["b2b_b2c", "sale", "chung"], api_key="", top_k=5)
        assert len(rag_hits) == 1 and rag_hits[0]["doc_name"] == "Flow B2B"

        # 2. Tra cứu theo SĐT qua b2b_b2c
        ctx_phone, _ = build_live_data_context(db, "b2b_b2c", "Tóm tắt nhu cầu khách 0764168166")
        assert "Power BI kết nối ERP" in ctx_phone

        # 3. Tra cứu theo TÊN khi khách B2B không có SĐT
        ctx_name, tools_name = build_live_data_context(db, "b2b_b2c", "Tóm tắt nhu cầu và lên SOW cho khách Hoàng Oanh")
        assert "Hoàng Oanh" in ctx_name
        assert "Excel + Power Query" in ctx_name
        assert "chuỗi cửa hàng cần SOW Power Query" in ctx_name
        assert any("Hoàng Oanh" in t for t in tools_name)

        # 4. RBAC scoped_emp chặn đúng khi khách thuộc nhân sự khác
        ctx_block, _ = build_live_data_context(db, "b2b_b2c", "Lên SOW cho khách Hoàng Oanh", scoped_emp="Sale Khác")
        assert "GIỚI HẠN PHẠM VI" in ctx_block and "Excel + Power Query" not in ctx_block

        # 5. Danh sách tổng hợp B2B
        ctx_list, _ = build_live_data_context(db, "b2b_b2c", "Tổng hợp danh sách khách B2B gần đây")
        assert "Hoàng Oanh" in ctx_list and "Viên Kim An" in ctx_list

        # 6. chat_with_assistant bật enable_search=True cho b2b_b2c và False cho sale
        captured_calls = []

        def _fake_gemini(**kwargs):
            captured_calls.append(kwargs)
            return "Trả lời test B2B", "gemini-3.1-flash-lite", True

        with patch("backend.ai_rag.call_gemini_generate", side_effect=_fake_gemini):
            res_b2b = chat_with_assistant(
                ChatRequest(assistant_id="b2b_b2c", question="Lên SOW cho Hoàng Oanh"),
                current_user=user_admin,
                db=db,
            )
            assert res_b2b["assistant_id"] == "b2b_b2c"
            assert "Google Search Grounding" in res_b2b["tools_used"]
            assert captured_calls[-1]["enable_search"] is True

            chat_with_assistant(
                ChatRequest(assistant_id="sale", question="Chào chị ạ"),
                current_user=user_admin,
                db=db,
            )
            assert captured_calls[-1]["enable_search"] is False

        # 7. ETL b2b_b2c_learner học vào category b2b_b2c, ẩn SĐT, và chống học trùng
        seen_prompts = []

        def _fake_extract(convs_text, kind, api_key):
            seen_prompts.append((kind, convs_text))
            if kind == "flow":
                return ["Flow B2B học được: Hỏi rõ số chi nhánh & công cụ đang dùng trước khi đề xuất Excel + Power Query."]
            return ["B2B | Chuỗi cửa hàng | Tự động hóa báo cáo công nợ | Excel + Power Query | SOW: chuẩn hóa file + dashboard mẫu."]

        with patch("etl.b2b_b2c_learner._resolve_gemini_key", return_value="fake_key"), patch(
            "etl.b2b_b2c_learner._call_gemini_extract_b2b_b2c", return_value=[]
        ), patch("etl.b2b_b2c_learner._embed_batch", side_effect=lambda texts, key: [[0.5] * 3 for _ in texts]):
            # Khi Gemini lỗi/rỗng -> không được ghi đè seen_convs hoặc last_run
            fail_cnt = run_b2b_b2c_learn(db, days_back=7, backfill=True, force=True)
            assert fail_cnt == 0
            assert db.query(AppConfig).filter(AppConfig.config_key == "ai_b2b_b2c_seen_convs").first() is None

        with patch("etl.b2b_b2c_learner._resolve_gemini_key", return_value="fake_key"), patch(
            "etl.b2b_b2c_learner._call_gemini_extract_b2b_b2c", side_effect=_fake_extract
        ), patch("etl.b2b_b2c_learner._embed_batch", side_effect=lambda texts, key: [[0.5] * 3 for _ in texts]):
            added_cnt = run_b2b_b2c_learn(db, days_back=7, backfill=True, force=True)
            assert added_cnt == 2
            assert any("0912345678" not in txt and "[SĐT]" in txt for _, txt in seen_prompts)
            stored = db.query(KnowledgeChunk).filter(KnowledgeChunk.category == "b2b_b2c", KnowledgeChunk.created_by == "b2b_b2c_learner_etl").all()
            assert len(stored) == 2

            # Chạy incremental lại (force=True nhưng backfill=False) -> seen_ids đã lưu nên bỏ qua hội thoại cũ
            added_again = run_b2b_b2c_learn(db, days_back=7, backfill=False, force=True)
            assert added_again == 0

    print("test_b2b_b2c_assistant_and_learner PASSED")


if __name__ == "__main__":
    test_ai_rag_pipeline()
    test_b2b_b2c_assistant_and_learner()
