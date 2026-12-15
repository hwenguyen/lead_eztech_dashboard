import os
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database.db import Base
from database.models import (
    AppUser,
    DailyChecklist,
    DailyChecklistItem,
    DealAuditLog,
    DealWin,
    DimLead,
    FactLeadActivity,
    RawConversation,
    SalesDeal,
    WorkReminder,
    get_vn_now,
)
from backend.ai_copilot import (
    CopilotChatRequest,
    CopilotExecuteRequest,
    _POST_SEND_HOOKS,
    _build_copilot_context,
    _validate_and_enrich_action,
    copilot_chat,
    copilot_execute,
    lookup_copilot_conversations,
    register_post_message_hook,
)
from backend.message_templates import (
    MessageTemplateUpsertPayload,
    delete_message_template,
    get_message_templates,
    list_message_templates,
    upsert_message_template,
)
from etl.weekly_template_learner import run_weekly_template_learn


def make_db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    return sessionmaker(autocommit=False, autoflush=False, bind=engine)()


def seed_users_and_deals(db):
    admin = AppUser(
        username="admin",
        password_hash="x",
        salt="s",
        full_name="Admin EzTech",
        role="admin",
        department="Admin",
        is_active=True,
    )
    sale_a = AppUser(
        username="sale_a",
        password_hash="x",
        salt="s",
        full_name="Nguyễn Văn A",
        role="user",
        department="Consultant",
        is_active=True,
    )
    sale_b = AppUser(
        username="sale_b",
        password_hash="x",
        salt="s",
        full_name="Trần Thị B",
        role="user",
        department="Consultant",
        is_active=True,
    )
    db.add_all([admin, sale_a, sale_b])
    db.flush()

    dw = DealWin(
        full_name="Lê Minh Học Viên",
        phone_number="0912345678",
        email="old@example.com",
        care_by="Nguyễn Văn A",
    )
    db.add(dw)
    db.flush()

    sd1 = SalesDeal(
        deal_uid="deal-001",
        deal_win_id=dw.id,
        ngay_thu="2026-12-01",
        sdt="0912345678",
        ho_ten="Lê Minh Học Viên",
        email="old@example.com",
        lop="K17",
        nv_cs="Nguyễn Văn A",
        nguoi_nhap="sale_a",
        da_thu=4500000,
        phai_thu=3000000,
        tong_tien=7500000,
        note="Ghi chú cũ",
        is_deleted=False,
    )
    sd2 = SalesDeal(
        deal_uid="deal-002",
        ngay_thu="2026-12-02",
        sdt="0912345678",
        ho_ten="Lê Minh Học Viên",
        lop="K17",
        nv_cs="Nguyễn Văn A",
        nguoi_nhap="sale_a",
        da_thu=3000000,
        phai_thu=0,
        tong_tien=3000000,
        is_deleted=False,
    )
    db.add_all([sd1, sd2])
    db.commit()
    return admin, sale_a, sale_b, dw, sd1, sd2


def test_whitelist_and_rbac_preview():
    db = make_db()
    admin, sale_a, sale_b, _, _, _ = seed_users_and_deals(db)

    # 1. Sale B (scope personal) không được sửa học viên của Sale A
    act, err = _validate_and_enrich_action(
        db,
        sale_b,
        {
            "type": "update_student",
            "payload": {"sdt": "0912345678", "updates": {"lop": "K18"}},
        },
    )
    assert act is None and err is not None and "cá nhân" in err.lower(), f"Expected RBAC block, got {act}, {err}"

    # 2. Lọc bỏ trường tiền (da_thu, tong_tien) & chỉ giữ trường hợp lệ
    act_ok, err_ok = _validate_and_enrich_action(
        db,
        sale_a,
        {
            "type": "update_student",
            "payload": {
                "deal_uid": "deal-001",
                "updates": {"email": "new@example.com", "lop": "K18", "da_thu": "99999999", "tong_tien": "1"},
            },
        },
    )
    assert err_ok is None and act_ok is not None
    assert set(act_ok["payload"]["updates"].keys()) == {"email", "lop"}
    assert len(act_ok["preview"]["changes"]) == 2

    # 3. Chỉ gửi trường cấm -> bị từ chối
    act_forbid, err_forbid = _validate_and_enrich_action(
        db,
        admin,
        {
            "type": "update_student",
            "payload": {"deal_uid": "deal-001", "updates": {"da_thu": "0"}},
        },
    )
    assert act_forbid is None and err_forbid is not None
    print("test_whitelist_and_rbac_preview PASSED")


def test_execute_checklist_and_reminder():
    db = make_db()
    _, sale_a, _, _, _, _ = seed_users_and_deals(db)

    res_cl = copilot_execute(
        CopilotExecuteRequest(
            action_type="create_checklist",
            payload={
                "title": "Việc sáng nay",
                "checklist_date": "2026-12-03",
                "items": ["Gọi lại 5 lead", "Gửi link lớp K18"],
            },
        ),
        current_user=sale_a,
        db=db,
    )
    assert res_cl["ok"] is True
    cl = db.query(DailyChecklist).first()
    items = db.query(DailyChecklistItem).filter(DailyChecklistItem.checklist_id == cl.id).all()
    assert cl.title == "Việc sáng nay" and cl.owner_user_id == sale_a.id
    assert len(items) == 2

    with patch("backend.ai_copilot.invalidate_exact_reminder_cache"):
        res_rem = copilot_execute(
            CopilotExecuteRequest(
                action_type="create_reminder",
                payload={
                    "title": "Họp review tuần",
                    "remind_at": "2026-12-03 15:30",
                    "priority": "high",
                },
            ),
            current_user=sale_a,
            db=db,
        )
    assert res_rem["ok"] is True
    rem = db.query(WorkReminder).first()
    assert rem.title == "Họp review tuần" and rem.priority == "high"
    print("test_execute_checklist_and_reminder PASSED")


def test_execute_update_student_syncs_and_audits():
    db = make_db()
    _, sale_a, sale_b, dw, sd1, sd2 = seed_users_and_deals(db)

    # Sale B gọi trực tiếp execute -> phải bị 403
    try:
        copilot_execute(
            CopilotExecuteRequest(
                action_type="update_student",
                payload={"deal_uid": "deal-001", "updates": {"note": "hack"}},
            ),
            current_user=sale_b,
            db=db,
        )
        raise AssertionError("Expected 403 for Sale B")
    except HTTPException as exc:
        assert exc.status_code == 403

    # Sale A cập nhật email + lớp + cố chèn da_thu
    with patch("backend.ai_copilot._update_deals_cache_for_phones", return_value=[]), patch(
        "backend.ai_copilot._sync_phones_to_google_sheet_async"
    ):
        res = copilot_execute(
            CopilotExecuteRequest(
                action_type="update_student",
                payload={
                    "deal_uid": "deal-001",
                    "updates": {"email": "updated@example.com", "lop": "K18", "da_thu": "0"},
                },
            ),
            current_user=sale_a,
            db=db,
        )

    assert res["ok"] is True
    db.refresh(sd1)
    db.refresh(sd2)
    db.refresh(dw)
    assert sd1.email == "updated@example.com"
    assert sd1.lop == "K18"
    assert sd2.lop == "K18"  # đồng bộ lớp học cho toàn bộ deal cùng SĐT
    assert sd1.da_thu == 4500000  # tiền không bị đụng tới
    assert dw.email == "updated@example.com"  # đồng bộ ngược về DealWin
    audit = db.query(DealAuditLog).filter(DealAuditLog.deal_id == "deal-001").first()
    assert audit is not None and audit.action == "AI Copilot cập nhật"
    print("test_execute_update_student_syncs_and_audits PASSED")


def test_update_checklist_complete_reminder_and_assign_rbac():
    db = make_db()
    admin, sale_a, sale_b, _, _, _ = seed_users_and_deals(db)

    # 1. Non-admin không được giao checklist cho người khác
    act_block, err_block = _validate_and_enrich_action(
        db,
        sale_a,
        {
            "type": "create_checklist",
            "payload": {"title": "Giao cho B", "items": ["Việc 1"], "owner_user_id": sale_b.id},
        },
    )
    assert act_block is None and err_block is not None and "Admin" in err_block

    # 2. Admin giao checklist cho Sale A
    res_assign = copilot_execute(
        CopilotExecuteRequest(
            action_type="create_checklist",
            payload={"title": "Checklist Admin giao", "items": ["Gọi 5 lead", "Check bill"], "owner_user_id": sale_a.id},
        ),
        current_user=admin,
        db=db,
    )
    assert res_assign["ok"] is True
    cl_id = res_assign["data"]["checklist_id"]
    cl_items = db.query(DailyChecklistItem).filter(DailyChecklistItem.checklist_id == cl_id).order_by(DailyChecklistItem.id).all()
    assert len(cl_items) == 2 and all(it.is_assigned for it in cl_items)

    # 3. Sale A tick xong 1 việc & thêm 1 việc mới qua update_checklist
    res_upd = copilot_execute(
        CopilotExecuteRequest(
            action_type="update_checklist",
            payload={"checklist_id": cl_id, "done_item_ids": [cl_items[0].id], "add_items": ["Gửi link K18"]},
        ),
        current_user=sale_a,
        db=db,
    )
    assert res_upd["ok"] is True
    db.refresh(cl_items[0])
    assert cl_items[0].is_done is True
    assert db.query(DailyChecklistItem).filter(DailyChecklistItem.checklist_id == cl_id).count() == 3

    # 4. Complete reminder & chặn Sale B hoàn thành reminder của Sale A
    with patch("backend.ai_copilot.invalidate_exact_reminder_cache"):
        r_rem = copilot_execute(
            CopilotExecuteRequest(
                action_type="create_reminder",
                payload={"title": "Nhắc Sale A 15h", "remind_at": "2026-12-04 15:00", "owner_user_id": sale_a.id},
            ),
            current_user=admin,
            db=db,
        )
        rem_id = r_rem["data"]["reminder_id"]
        try:
            copilot_execute(
                CopilotExecuteRequest(action_type="complete_reminder", payload={"reminder_id": rem_id}),
                current_user=sale_b,
                db=db,
            )
            raise AssertionError("Expected 403 for Sale B")
        except HTTPException as exc:
            assert exc.status_code == 403

        r_done = copilot_execute(
            CopilotExecuteRequest(action_type="complete_reminder", payload={"reminder_id": rem_id}),
            current_user=sale_a,
            db=db,
        )
        assert r_done["ok"] is True
        assert db.query(WorkReminder).filter(WorkReminder.id == rem_id).first().status == "completed"
    print("test_update_checklist_complete_reminder_and_assign_rbac PASSED")


def test_class_and_debt_context():
    db = make_db()
    admin, sale_a, _, _, _, _ = seed_users_and_deals(db)
    with patch("backend.ai_copilot.build_live_data_context", return_value=("", [])), patch(
        "backend.ai_copilot.retrieve_relevant_chunks", return_value=[]
    ):
        ctx_cls, tools_cls = _build_copilot_context(db, sale_a, "Lớp K17 có ai đang còn nợ không?", "gas_tool")
        assert "LỚP K17" in ctx_cls and "0912345678" in ctx_cls and "Lớp K17" in tools_cls

        ctx_adm, _ = _build_copilot_context(db, admin, "Giao checklist hôm nay cho Nguyễn Văn A", "bulletin")
        assert "DANH SÁCH NHÂN SỰ" in ctx_adm and f"owner_user_id={sale_a.id}" in ctx_adm
    print("test_class_and_debt_context PASSED")


def test_message_templates_crud_and_copilot_send():
    db = make_db()
    admin, sale_a, sale_b, _, _, _ = seed_users_and_deals(db)

    # 1. Kho mẫu mặc định tự seed + Sale A tạo mẫu mới + Sale B không được sửa/xóa mẫu của Sale A
    tpls = get_message_templates(db)
    assert len(tpls) >= 6
    res_add = upsert_message_template(
        MessageTemplateUpsertPayload(title="Mẫu test", category="Remind Lead", content="Chào {name}"),
        current_user=sale_a,
        db=db,
    )
    new_id = res_add["template"]["id"]
    try:
        upsert_message_template(
            MessageTemplateUpsertPayload(id=new_id, title="Sửa lén", category="Khác", content="x"),
            current_user=sale_b,
            db=db,
        )
        raise AssertionError("Expected 403 for Sale B")
    except HTTPException as exc:
        assert exc.status_code == 403
    del_res = delete_message_template(new_id, current_user=admin, db=db)
    assert del_res["ok"] is True

    # 2. Copilot send_pancake_message: RBAC theo Sale phụ trách + gọi PancakeClient.send_message
    lead = DimLead(customer_id="cust_1", name="Chị Lan", phone_number="0912345678", page_id="pzl_123")
    lead_fb = DimLead(customer_id="cust_2", name="Chị Lan", phone_number="0912345678", page_id="fb_999")
    db.add_all([lead, lead_fb])
    db.flush()
    act = FactLeadActivity(
        lead_id=lead.id,
        conversation_id="pzl_123_456",
        assigned_users="Nguyễn Văn A",
        is_contacted=False,
    )
    act_fb = FactLeadActivity(
        lead_id=lead_fb.id,
        conversation_id="fb_999_111",
        assigned_users="Nguyễn Văn A",
        is_contacted=False,
    )
    db.add_all([act, act_fb])
    db.commit()

    with patch("backend.ai_copilot.get_token_for_page", return_value="tok_demo"):
        # Tra cứu theo SĐT trả về đầy đủ cả 2 Page + tên học viên + lớp
        lk = lookup_copilot_conversations("0912345678", current_user=sale_a, db=db)
        assert len(lk["conversations"]) == 2 and lk["student_name"] == "Lê Minh Học Viên" and lk["lop"] == "K17"

        # Sale B không phụ trách khách này -> bị chặn
        p_block, e_block = _validate_and_enrich_action(
            db,
            sale_b,
            {"type": "send_pancake_message", "payload": {"sdt": "0912345678", "message": "Chào chị Lan"}},
        )
        assert p_block is None and e_block is not None

        # Chọn đúng page_id=fb_999 -> gửi qua fb_999_111 và liệt kê đủ available_conversations
        p_fb, e_fb = _validate_and_enrich_action(
            db,
            sale_a,
            {"type": "send_pancake_message", "payload": {"sdt": "0912345678", "page_id": "fb_999", "message": "Chào chị Lan"}},
        )
        assert e_fb is None and p_fb["payload"]["conversation_id"] == "fb_999_111"
        assert len(p_fb["preview"]["available_conversations"]) == 2

        # Sale A gửi mặc định (ưu tiên Zalo) -> hợp lệ
        p_ok, e_ok = _validate_and_enrich_action(
            db,
            sale_a,
            {"type": "send_pancake_message", "payload": {"sdt": "0912345678", "message": "Chào chị Lan"}},
        )
        assert e_ok is None and p_ok is not None and p_ok["preview"]["has_token"] is True

        with patch("backend.ai_copilot.PancakeClient") as MockClient:
            MockClient.return_value.send_message.return_value = {"success": True, "id": "m1"}
            res_send = copilot_execute(
                CopilotExecuteRequest(action_type="send_pancake_message", payload=p_ok["payload"]),
                current_user=sale_a,
                db=db,
            )
            assert res_send["ok"] is True
            MockClient.return_value.send_message.assert_called_once()
            db.refresh(act)
            assert act.is_contacted is True

            # Gửi bằng conversation_id cho lead chưa có SĐT + kích hoạt hook xóa cache Remind
            lead_no_phone = DimLead(customer_id="cust_no_phone", name="Hồng Nhung", phone_number=None, page_id="fb_999")
            db.add(lead_no_phone)
            db.flush()
            act_no_phone = FactLeadActivity(
                lead_id=lead_no_phone.id,
                conversation_id="fb_999_no_phone",
                assigned_users="Nguyễn Văn A",
                is_contacted=False,
            )
            db.add(act_no_phone)
            db.commit()

            hook_calls = []
            def _test_hook():
                hook_calls.append(1)

            register_post_message_hook(_test_hook)
            try:
                res_conv = copilot_execute(
                    CopilotExecuteRequest(
                        action_type="send_pancake_message",
                        payload={
                            "conversation_id": "fb_999_no_phone",
                            "page_id": "fb_999",
                            "message": "Nhắn từ bảng Remind",
                        },
                    ),
                    current_user=sale_a,
                    db=db,
                )
                assert res_conv["ok"] is True
                assert len(hook_calls) == 1
                db.refresh(act_no_phone)
                assert act_no_phone.is_contacted is True
            finally:
                if _test_hook in _POST_SEND_HOOKS:
                    _POST_SEND_HOOKS.remove(_test_hook)

    # 3. User có quyền xem trang Remind được phép GET /api/templates
    tpl_res = list_message_templates(current_user=sale_a, db=db)
    assert any("remind" in (t.get("category") or "").lower() for t in tpl_res["templates"])
    print("test_message_templates_crud_and_copilot_send PASSED")


def test_weekly_template_learner():
    db = make_db()
    now_vn = get_vn_now()
    # Seed templates trước để kiểm tra chống trùng và giữ nguyên mẫu có sẵn
    existing = get_message_templates(db)
    existing_count = len(existing)
    dup_title = existing[0]["title"]

    lead = DimLead(
        customer_id="cust_wk_1",
        name="Chị Hoa",
        phone_number="0988777666",
        page_id="pzl_123",
        first_created_at=now_vn,
    )
    db.add(lead)
    db.flush()
    db.add(
        FactLeadActivity(
            lead_id=lead.id,
            conversation_id="pzl_123_wk1",
            status_tag="Đã là học viên",
            message_count=12,
            updated_at=now_vn,
        )
    )
    db.add(
        RawConversation(
            pancake_id="pzl_123_wk1",
            page_id="pzl_123",
            payload={
                "messages": [
                    {"role": "Khách hàng", "message": "Chị dùng MacBook sợ không cài được Power BI"},
                    {"role": "Sale", "message": "Dạ bên em có hướng dẫn cài máy ảo Parallels miễn phí cho MacBook chị yên tâm nhé ạ"},
                    {"role": "Khách hàng", "message": "Ok thế gửi chị đăng ký nhé"},
                    {"role": "Sale", "message": "Dạ em gửi chị thông tin đăng ký ạ"},
                ]
            },
        )
    )
    db.commit()

    mock_extracted = [
        {"title": dup_title, "category": "Remind Lead", "content": "Trùng tiêu đề phải bị bỏ qua"},
        {
            "title": "Xử lý khách dùng MacBook học Power BI",
            "category": "Tư vấn / Khai thác",
            "content": "Dạ với máy MacBook thì bên em có bộ cài đặt & hỗ trợ kỹ thuật 1-1 chạy Power BI mượt luôn {gender_title_lower} yên tâm nhé ạ!",
        },
    ]

    with patch("etl.weekly_template_learner._resolve_gemini_key", return_value="fake_key"), patch(
        "etl.weekly_template_learner._call_gemini_extract_templates", return_value=mock_extracted
    ):
        added = run_weekly_template_learn(db, days_back=7, max_convs=10, force=True)
        assert added == 1, f"Expected 1 new template (dup skipped), got {added}"

        # Chạy lại ngay không có --force -> phải skip vì mới chạy hôm nay
        skipped = run_weekly_template_learn(db, days_back=7, max_convs=10, force=False)
        assert skipped == 0

    after = get_message_templates(db)
    assert len(after) == existing_count + 1
    assert after[0]["title"] == "Xử lý khách dùng MacBook học Power BI"
    assert after[0]["created_by"].startswith("AI Học Tuần")
    print("test_weekly_template_learner PASSED")


def test_copilot_chat_template_search_and_strict_page():
    db = make_db()
    admin, _, _, _, _, _ = seed_users_and_deals(db)

    # Tạo 2 hội thoại cho 0978836385 trên 2 Page khác nhau: Hiền Minh Eztech và Eztech Consultant
    lead_hm = DimLead(
        customer_id="cust_hm",
        name="Nguyễn Thu Hà",
        phone_number="0978836385",
        page_id="pzl_131986891507252646",
    )
    lead_ec = DimLead(
        customer_id="cust_ec",
        name="Nguyễn Thu Hà",
        phone_number="0978836385",
        page_id="pzl_764881945463506349",
    )
    db.add_all([lead_hm, lead_ec])
    db.flush()
    db.add_all([
        FactLeadActivity(
            lead_id=lead_hm.id,
            conversation_id="pzl_131986891507252646_111",
            assigned_users="Nguyễn Văn A",
            contacted_at=get_vn_now(),
        ),
        FactLeadActivity(
            lead_id=lead_ec.id,
            conversation_id="pzl_764881945463506349_222",
            assigned_users="Nguyễn Văn A",
            contacted_at=get_vn_now(),
        ),
    ])
    db.commit()

    prompt = "gửi 0978836385 trên Eztech Consultant remind về quyền lợi học viên"
    with patch("backend.ai_copilot.build_live_data_context", return_value=("", [])), patch(
        "backend.ai_copilot.retrieve_relevant_chunks", return_value=[]
    ):
        ctx, tools = _build_copilot_context(db, admin, prompt, "remind")

    # Mẫu số 14 (RAG Remind Vòng 4 — 8 Quyền lợi Combo Data Finance) phải được tìm thấy và KHÔNG bị cắt ở 260 ký tự
    assert "RAG Remind Vòng 4" in ctx, f"Expected benefit template in context, got:\n{ctx}"
    assert "buổi đào tạo bonus miễn phí" in ctx, "Expected full template content without 260-char truncation"
    assert "Kho tin nhắn mẫu" in tools
    # Eztech Consultant phải được xếp lên đầu [HỘI THOẠI PANCAKE KHỚP SĐT]
    conv_block = ctx.split("[HỘI THOẠI PANCAKE KHỚP SĐT]")[1].split("\n\n")[0]
    first_conv_line = [ln for ln in conv_block.splitlines() if ln.startswith("- ")][0]
    assert "Eztech Consultant" in first_conv_line

    # Giả lập LLM trả về nhầm conversation_id của Hiền Minh Eztech -> backend phải ép về đúng Eztech Consultant
    wrong_llm_resp = (
        {
            "reply": "Mình đã soạn sẵn tin nhắc quyền lợi học viên, bạn kiểm tra và bấm Xác nhận gửi nhé.",
            "proposed_action": {
                "type": "send_pancake_message",
                "title": "Gửi tin cho Nguyễn Thu Hà",
                "payload": {
                    "conversation_id": "pzl_131986891507252646_111",
                    "page_id": "Hiền Minh Eztech",
                    "sdt": "0978836385",
                    "message": "Em gửi lại chị Hà quyền lợi học viên...",
                },
            },
        },
        "gemini-2.5-flash",
    )
    with patch("backend.ai_copilot.get_gemini_api_key", return_value="fake_key"), patch(
        "backend.ai_copilot.build_live_data_context", return_value=("", [])
    ), patch("backend.ai_copilot.retrieve_relevant_chunks", return_value=[]), patch(
        "backend.ai_copilot.get_token_for_page", return_value="tok_ec"
    ), patch("backend.ai_copilot._call_gemini_copilot_json", return_value=wrong_llm_resp):
        chat_res = copilot_chat(CopilotChatRequest(message=prompt, active_tab="remind"), current_user=admin, db=db)
        act = chat_res["proposed_action"]
        assert act is not None
        assert act["payload"]["conversation_id"] == "pzl_764881945463506349_222"
        assert act["preview"]["page_name"] == "Eztech Consultant"

        # Nếu người dùng yêu cầu gửi trên Page mà khách KHÔNG có hội thoại -> phải báo lỗi rõ, không gửi nhầm Page khác
        missing_page_prompt = "gửi 0978836385 trên Tuấn Anh Data remind về quyền lợi học viên"
        miss_res = copilot_chat(
            CopilotChatRequest(message=missing_page_prompt, active_tab="remind"),
            current_user=admin,
            db=db,
        )
        assert miss_res["proposed_action"] is None
        assert "Tuấn Anh Data" in miss_res["reply"]
    print("test_copilot_chat_template_search_and_strict_page PASSED")


def test_remind_recent_messages_endpoint():
    from backend.main import get_remind_recent_messages

    db = make_db()
    admin, sale_a, sale_b, _, _, _ = seed_users_and_deals(db)
    lead = DimLead(customer_id="cust_rec_1", name="Nguyen Ngoc Dieu", phone_number="0939776478", page_id="fb_999")
    db.add(lead)
    db.flush()
    db.add(
        FactLeadActivity(
            lead_id=lead.id,
            conversation_id="fb_999_rec1",
            assigned_users="Nguyễn Văn A",
            status_tag="Remind",
        )
    )
    db.add(
        RawConversation(
            pancake_id="fb_999_rec1",
            page_id="fb_999",
            payload={
                "messages": [
                    {"role": "Khách hàng", "sender_name": "Dieu", "message": f"Tin {i}", "inserted_at": f"2026-12-07T01:0{i}:00"}
                    for i in range(1, 7)
                ]
                + [
                    {
                        "role": "Admin",
                        "sender_name": "Nguyễn Văn A",
                        "message": "Em gửi lại chị<br/>lịch học ạ",
                        "inserted_at": "2026-12-07T02:00:00",
                    }
                ]
            },
        )
    )
    db.commit()

    # Sale B không phụ trách -> 403
    try:
        get_remind_recent_messages(conversation_id="fb_999_rec1", limit=5, refresh=False, current_user=sale_b, db=db)
        raise AssertionError("Expected 403 for Sale B")
    except HTTPException as exc:
        assert exc.status_code == 403

    # Sale A -> lấy đúng 5 tin cuối từ DB theo thứ tự cũ -> mới
    res_db = get_remind_recent_messages(conversation_id="fb_999_rec1", limit=5, refresh=False, current_user=sale_a, db=db)
    assert res_db["source"] == "db"
    assert len(res_db["messages"]) == 5
    assert res_db["messages"][0]["message"] == "Tin 3"
    assert res_db["messages"][-1]["is_customer"] is False
    assert "lịch học ạ" in res_db["messages"][-1]["message"]
    assert res_db["messages"][-1]["sent_at"] == "07/12/2026 09:00"

    # refresh=True -> tải live từ Pancake API và chuẩn hóa format `from`
    with patch("backend.main.get_token_for_page", return_value="tok_live"), patch("backend.main.PancakeClient") as MockClient:
        MockClient.return_value.fetch_conversation_messages_page.return_value = {
            "success": True,
            "messages": [
                {"message": "Chào em", "inserted_at": "2026-12-07T03:00:00", "from": {"id": "c1", "name": "Dieu"}},
                {"message": "", "attachments": [{"type": "photo"}], "inserted_at": "2026-12-07T03:05:00", "from": {"id": "fb_999", "admin_name": "Sale A"}},
            ],
        }
        res_live = get_remind_recent_messages(conversation_id="fb_999_rec1", limit=5, refresh=True, current_user=admin, db=db)
        assert res_live["source"] == "pancake"
        assert len(res_live["messages"]) == 2
        assert res_live["messages"][0]["is_customer"] is True
        assert res_live["messages"][1]["is_customer"] is False
        assert res_live["messages"][1]["message"] == "[Đã gửi ảnh/file/đính kèm]"
    print("test_remind_recent_messages_endpoint PASSED")


def test_scheduled_messages_no_http_cache():
    from datetime import timedelta
    from fastapi.testclient import TestClient
    from backend.main import app
    from backend.auth import create_jwt_token, get_current_user
    from database.db import get_db

    db = make_db()
    _, sale_a, _, _, _, _ = seed_users_and_deals(db)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: sale_a
    try:
        client = TestClient(app)
        tok = create_jwt_token({"sub": sale_a.username}, timedelta(hours=1))
        res = client.get("/api/scheduled-messages", params={"status": "all", "limit": 50}, headers={"Authorization": f"Bearer {tok}"})
        assert res.status_code == 200
        cc = res.headers.get("cache-control", "")
        assert "no-store" in cc and "max-age=180" not in cc, f"Unexpected Cache-Control: {cc!r}"
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)
    print("test_scheduled_messages_no_http_cache PASSED")


if __name__ == "__main__":
    test_whitelist_and_rbac_preview()
    test_execute_checklist_and_reminder()
    test_execute_update_student_syncs_and_audits()
    test_update_checklist_complete_reminder_and_assign_rbac()
    test_class_and_debt_context()
    test_message_templates_crud_and_copilot_send()
    test_weekly_template_learner()
    test_copilot_chat_template_search_and_strict_page()
    test_remind_recent_messages_endpoint()
    test_scheduled_messages_no_http_cache()
    print("ALL AI COPILOT TESTS PASSED!")
