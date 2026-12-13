"""Đồng bộ schema DB: tạo bảng, thêm cột và index còn thiếu cho bảng đã tồn tại (create_all không tự làm việc này)."""
import os
import logging
import time
import threading
from sqlalchemy import inspect, text
from database.db import engine, Base
import database.models  # noqa: F401 - đăng ký model vào Base.metadata

logger = logging.getLogger(__name__)

_SCHEMA_ENSURED = False
_SCHEMA_LOCK = threading.Lock()

INDEX_DDL = [
    "CREATE INDEX IF NOT EXISTS ix_deal_wins_timestamp ON deal_wins (timestamp)",
    "CREATE INDEX IF NOT EXISTS ix_deal_wins_phone_number ON deal_wins (phone_number)",
    "CREATE INDEX IF NOT EXISTS ix_deal_wins_full_name ON deal_wins (full_name)",
    "CREATE INDEX IF NOT EXISTS ix_deal_wins_care_by ON deal_wins (care_by)",
    "CREATE INDEX IF NOT EXISTS ix_deal_wins_page_id ON deal_wins (page_id)",
    "CREATE INDEX IF NOT EXISTS ix_deal_wins_source_page ON deal_wins (source_page)",
    "CREATE INDEX IF NOT EXISTS ix_dim_leads_first_created_at ON dim_leads (first_created_at)",
    "CREATE INDEX IF NOT EXISTS ix_dim_leads_phone_at ON dim_leads (phone_at)",
    "CREATE INDEX IF NOT EXISTS ix_dim_leads_post_id ON dim_leads (post_id)",
    "CREATE INDEX IF NOT EXISTS ix_dim_leads_ad_id ON dim_leads (ad_id)",
    "CREATE INDEX IF NOT EXISTS ix_fact_lead_activities_lead_id ON fact_lead_activities (lead_id)",
    "CREATE INDEX IF NOT EXISTS ix_fact_lead_activities_contacted_at ON fact_lead_activities (contacted_at)",
    "CREATE INDEX IF NOT EXISTS ix_fact_lead_activities_post_id ON fact_lead_activities (post_id)",
    "CREATE INDEX IF NOT EXISTS ix_fact_lead_activities_ad_id ON fact_lead_activities (ad_id)",
    "CREATE INDEX IF NOT EXISTS ix_comments_inserted_at ON comments (inserted_at)",
    "CREATE INDEX IF NOT EXISTS ix_comments_page_id ON comments (page_id)",
    "CREATE INDEX IF NOT EXISTS ix_comments_post_id ON comments (post_id)",
    "CREATE INDEX IF NOT EXISTS ix_comments_customer_id ON comments (customer_id)",
    "CREATE INDEX IF NOT EXISTS ix_comments_phone_number ON comments (phone_number)",
    "CREATE INDEX IF NOT EXISTS ix_posts_page_id ON posts (page_id)",
    "CREATE INDEX IF NOT EXISTS ix_posts_platform ON posts (platform)",
    "CREATE INDEX IF NOT EXISTS ix_posts_inserted_at ON posts (inserted_at)",
    "CREATE INDEX IF NOT EXISTS ix_posts_type ON posts (type)",
    "CREATE INDEX IF NOT EXISTS ix_sales_deals_sdt ON sales_deals (sdt)",
    "CREATE INDEX IF NOT EXISTS ix_sales_deals_ngay_thu ON sales_deals (ngay_thu)",
    "CREATE INDEX IF NOT EXISTS ix_sales_deals_trang_thai ON sales_deals (trang_thai)",
    "CREATE INDEX IF NOT EXISTS ix_sales_deals_deal_win_id ON sales_deals (deal_win_id)",
    "CREATE INDEX IF NOT EXISTS ix_sales_deals_is_deleted ON sales_deals (is_deleted)",
    "CREATE INDEX IF NOT EXISTS ix_sales_deals_active_order ON sales_deals (is_deleted, ngay_thu, id)",
    "CREATE INDEX IF NOT EXISTS ix_deal_wins_student_ts ON deal_wins (is_student, timestamp)",
    "CREATE INDEX IF NOT EXISTS ix_knowledge_chunks_doc_id ON knowledge_chunks (doc_id)",
    "CREATE INDEX IF NOT EXISTS ix_knowledge_chunks_category ON knowledge_chunks (category)",
    "CREATE INDEX IF NOT EXISTS ix_eztech_staff_user_id ON eztech_staff (user_id)",
    "CREATE INDEX IF NOT EXISTS ix_bulletin_posts_posted_at ON bulletin_posts (posted_at)",
    "CREATE INDEX IF NOT EXISTS ix_bulletin_posts_boss_key ON bulletin_posts (boss_key)",
    "CREATE INDEX IF NOT EXISTS ix_bulletin_reads_post_user ON bulletin_reads (post_id, user_id)",
    "CREATE INDEX IF NOT EXISTS ix_work_reminders_owner_due ON work_reminders (owner_user_id, due_date, status)",
    "CREATE INDEX IF NOT EXISTS ix_work_reminders_exact ON work_reminders (status, notify_exact_time, remind_at)",
    "CREATE INDEX IF NOT EXISTS ix_daily_checklists_owner_date ON daily_checklists (owner_user_id, checklist_date)",
    "CREATE INDEX IF NOT EXISTS ix_zalo_reminder_logs_date_slot ON zalo_reminder_logs (dispatch_date, slot, user_id)",
    "CREATE INDEX IF NOT EXISTS ix_btck_answer_files_course ON btck_answer_files (course)",
]


def _run_ddl(statements):
    with engine.begin() as conn:
        if engine.dialect.name == "postgresql":
            # Không chờ khoá vô hạn khi ETL / auto repair đang giữ transaction trên bảng
            conn.execute(text("SET LOCAL lock_timeout = '30s'"))
        for ddl in statements:
            conn.execute(text(ddl))


def _add_missing_columns():
    inspector = inspect(engine)
    if_not_exists = "IF NOT EXISTS " if engine.dialect.name == "postgresql" else ""
    ddl_statements = []

    existing_dim = {col["name"] for col in inspector.get_columns("dim_leads")}
    if "phone_at" not in existing_dim:
        ddl_statements.append(f"ALTER TABLE dim_leads ADD COLUMN {if_not_exists}phone_at TIMESTAMP")
        logger.info("Đã lên kế hoạch thêm cột dim_leads.phone_at.")
    if "post_id" not in existing_dim:
        ddl_statements.append(f"ALTER TABLE dim_leads ADD COLUMN {if_not_exists}post_id VARCHAR(255)")
        logger.info("Đã lên kế hoạch thêm cột dim_leads.post_id.")
    if "post_url" not in existing_dim:
        ddl_statements.append(f"ALTER TABLE dim_leads ADD COLUMN {if_not_exists}post_url TEXT")
        logger.info("Đã lên kế hoạch thêm cột dim_leads.post_url.")
    if "ad_id" not in existing_dim:
        ddl_statements.append(f"ALTER TABLE dim_leads ADD COLUMN {if_not_exists}ad_id VARCHAR(255)")
        logger.info("Đã lên kế hoạch thêm cột dim_leads.ad_id.")

    existing_fact = {col["name"] for col in inspector.get_columns("fact_lead_activities")}
    if "tag_timeline" not in existing_fact:
        col_type = "JSONB" if engine.dialect.name == "postgresql" else "JSON"
        ddl_statements.append(f"ALTER TABLE fact_lead_activities ADD COLUMN {if_not_exists}tag_timeline {col_type}")
        logger.info("Đã lên kế hoạch thêm cột fact_lead_activities.tag_timeline.")
    if "post_id" not in existing_fact:
        ddl_statements.append(f"ALTER TABLE fact_lead_activities ADD COLUMN {if_not_exists}post_id VARCHAR(255)")
        logger.info("Đã lên kế hoạch thêm cột fact_lead_activities.post_id.")
    if "post_url" not in existing_fact:
        ddl_statements.append(f"ALTER TABLE fact_lead_activities ADD COLUMN {if_not_exists}post_url TEXT")
        logger.info("Đã lên kế hoạch thêm cột fact_lead_activities.post_url.")
    if "ad_id" not in existing_fact:
        ddl_statements.append(f"ALTER TABLE fact_lead_activities ADD COLUMN {if_not_exists}ad_id VARCHAR(255)")
        logger.info("Đã lên kế hoạch thêm cột fact_lead_activities.ad_id.")

    table_names = inspector.get_table_names()
    if "deal_wins" in table_names:
        existing_deals = {col["name"] for col in inspector.get_columns("deal_wins")}
        if "page_id" not in existing_deals:
            ddl_statements.append(f"ALTER TABLE deal_wins ADD COLUMN {if_not_exists}page_id VARCHAR(255)")
            logger.info("Đã lên kế hoạch thêm cột deal_wins.page_id.")
        if "source_page" not in existing_deals:
            ddl_statements.append(f"ALTER TABLE deal_wins ADD COLUMN {if_not_exists}source_page VARCHAR(255)")
            logger.info("Đã lên kế hoạch thêm cột deal_wins.source_page.")
        if "is_manually_edited" not in existing_deals:
            ddl_statements.append(f"ALTER TABLE deal_wins ADD COLUMN {if_not_exists}is_manually_edited BOOLEAN DEFAULT FALSE")
            logger.info("Đã lên kế hoạch thêm cột deal_wins.is_manually_edited.")
        if "edited_by" not in existing_deals:
            ddl_statements.append(f"ALTER TABLE deal_wins ADD COLUMN {if_not_exists}edited_by VARCHAR(255)")
            logger.info("Đã lên kế hoạch thêm cột deal_wins.edited_by.")
        if "edited_at" not in existing_deals:
            ddl_statements.append(f"ALTER TABLE deal_wins ADD COLUMN {if_not_exists}edited_at TIMESTAMP")
            logger.info("Đã lên kế hoạch thêm cột deal_wins.edited_at.")

    if "posts" in table_names:
        existing_posts = {col["name"] for col in inspector.get_columns("posts")}
        if "platform" not in existing_posts:
            ddl_statements.append(f"ALTER TABLE posts ADD COLUMN {if_not_exists}platform VARCHAR(50) DEFAULT 'tiktok'")
        if "share_count" not in existing_posts:
            ddl_statements.append(f"ALTER TABLE posts ADD COLUMN {if_not_exists}share_count INTEGER DEFAULT 0")
        if "view_count" not in existing_posts:
            ddl_statements.append(f"ALTER TABLE posts ADD COLUMN {if_not_exists}view_count INTEGER DEFAULT 0")

    if "sales_deals" in table_names:
        existing_sd = {col["name"] for col in inspector.get_columns("sales_deals")}
        for col_name, col_type in [
            ("deal_win_id", "INTEGER"),
            ("email", "VARCHAR(255)"),
            ("nam_sinh", "VARCHAR(50)"),
            ("dia_chi", "VARCHAR(255)"),
            ("linh_vuc", "VARCHAR(255)"),
            ("ky_vong", "TEXT"),
            ("is_student", "BOOLEAN DEFAULT TRUE"),
            ("lead_tag", "VARCHAR(255)"),
            ("is_deleted", "BOOLEAN DEFAULT FALSE"),
        ]:
            if col_name not in existing_sd:
                ddl_statements.append(f"ALTER TABLE sales_deals ADD COLUMN {if_not_exists}{col_name} {col_type}")
                if col_name == "is_deleted":
                    ddl_statements.append("UPDATE sales_deals SET is_deleted = FALSE WHERE is_deleted IS NULL")

    if "btvn_answer_files" in table_names:
        existing_btvn_ans = {col["name"] for col in inspector.get_columns("btvn_answer_files")}
        col_type = "JSONB" if engine.dialect.name == "postgresql" else "JSON"
        if "queries_json" not in existing_btvn_ans:
            ddl_statements.append(f"ALTER TABLE btvn_answer_files ADD COLUMN {if_not_exists}queries_json {col_type}")
        if "model_meta_json" not in existing_btvn_ans:
            ddl_statements.append(f"ALTER TABLE btvn_answer_files ADD COLUMN {if_not_exists}model_meta_json {col_type}")

    if "btck_answer_files" in table_names:
        existing_btck_ans = {col["name"] for col in inspector.get_columns("btck_answer_files")}
        col_type = "JSONB" if engine.dialect.name == "postgresql" else "JSON"
        if "queries_json" not in existing_btck_ans:
            ddl_statements.append(f"ALTER TABLE btck_answer_files ADD COLUMN {if_not_exists}queries_json {col_type}")
        if "structure_json" not in existing_btck_ans:
            ddl_statements.append(f"ALTER TABLE btck_answer_files ADD COLUMN {if_not_exists}structure_json {col_type}")
        if "file_type" not in existing_btck_ans:
            ddl_statements.append(f"ALTER TABLE btck_answer_files ADD COLUMN {if_not_exists}file_type VARCHAR(32) DEFAULT '.xlsx'")
        if "updated_at" not in existing_btck_ans:
            ddl_statements.append(f"ALTER TABLE btck_answer_files ADD COLUMN {if_not_exists}updated_at TIMESTAMP")

    if "bulletin_posts" in table_names:
        existing_bp = {col["name"] for col in inspector.get_columns("bulletin_posts")}
        if "merged_message_ids" not in existing_bp:
            col_type = "JSONB" if engine.dialect.name == "postgresql" else "JSON"
            ddl_statements.append(f"ALTER TABLE bulletin_posts ADD COLUMN {if_not_exists}merged_message_ids {col_type}")

    if "work_reminders" in table_names:
        existing_wr = {col["name"] for col in inspector.get_columns("work_reminders")}
        for col_name, col_type in [
            ("exact_retry_count", "INTEGER DEFAULT 0 NOT NULL"),
            ("exact_last_error_at", "TIMESTAMP"),
            ("recurrence_rule", "VARCHAR(32) DEFAULT 'none' NOT NULL"),
        ]:
            if col_name not in existing_wr:
                ddl_statements.append(f"ALTER TABLE work_reminders ADD COLUMN {if_not_exists}{col_name} {col_type}")

    if "daily_checklists" in table_names:
        existing_dc = {col["name"] for col in inspector.get_columns("daily_checklists")}
        if "is_deleted" not in existing_dc:
            ddl_statements.append(f"ALTER TABLE daily_checklists ADD COLUMN {if_not_exists}is_deleted BOOLEAN DEFAULT FALSE NOT NULL")
        if "admin_note" not in existing_dc:
            ddl_statements.append(f"ALTER TABLE daily_checklists ADD COLUMN {if_not_exists}admin_note TEXT")
        if "admin_note_by" not in existing_dc:
            ddl_statements.append(f"ALTER TABLE daily_checklists ADD COLUMN {if_not_exists}admin_note_by VARCHAR(255)")

    if "daily_checklist_items" in table_names:
        existing_dci = {col["name"] for col in inspector.get_columns("daily_checklist_items")}
        if "rolled_over_from_item_id" not in existing_dci:
            ddl_statements.append(f"ALTER TABLE daily_checklist_items ADD COLUMN {if_not_exists}rolled_over_from_item_id INTEGER")
        if "is_assigned" not in existing_dci:
            ddl_statements.append(f"ALTER TABLE daily_checklist_items ADD COLUMN {if_not_exists}is_assigned BOOLEAN DEFAULT FALSE NOT NULL")

    if "app_users" in table_names:
        existing_users = {col["name"] for col in inspector.get_columns("app_users")}
        if "department" not in existing_users:
            ddl_statements.append(f"ALTER TABLE app_users ADD COLUMN {if_not_exists}department VARCHAR(100) DEFAULT 'Consultant'")
            ddl_statements.append("UPDATE app_users SET department = 'Admin' WHERE role = 'admin'")
        if "is_default_password" not in existing_users:
            ddl_statements.append(f"ALTER TABLE app_users ADD COLUMN {if_not_exists}is_default_password BOOLEAN DEFAULT TRUE")
            ddl_statements.append("UPDATE app_users SET is_default_password = FALSE WHERE role = 'admin'")

    if "btvn_students" in table_names:
        ddl_statements.append("DROP TABLE IF EXISTS btvn_students")
    if "btvn_classes" in table_names:
        ddl_statements.append("DROP TABLE IF EXISTS btvn_classes")

    if ddl_statements:
        _run_ddl(ddl_statements)
        logger.info("Đã cập nhật các cột mới vào database schema.")


def ensure_schema(retries: int = 5, force: bool = False):
    """Gọi khi khởi động Backend và đầu mỗi lần chạy ETL. Thiếu cột thì raise để không chạy nửa vời.
    Ghi nhớ _SCHEMA_ENSURED trong tiến trình để không chạy lại 18 câu DDL lặp đi lặp lại tốn băng thông Neon."""
    global _SCHEMA_ENSURED

    if _SCHEMA_ENSURED and not force:
        return

    with _SCHEMA_LOCK:
        if _SCHEMA_ENSURED and not force:
            return

        if os.getenv("SKIP_ENSURE_SCHEMA", "").strip().lower() in ("true", "1", "yes"):
            _SCHEMA_ENSURED = True
            logger.info("Bỏ qua ensure_schema do SKIP_ENSURE_SCHEMA=true.")
            return

        Base.metadata.create_all(bind=engine)

        for attempt in range(1, retries + 1):
            try:
                _add_missing_columns()
                break
            except Exception as e:
                if attempt == retries:
                    raise
                logger.warning(f"Chưa thêm được cột (lần {attempt}/{retries}): {e}")
                time.sleep(5)

        try:
            _run_ddl(INDEX_DDL)
        except Exception as e:
            logger.error(f"Create index error: {e}")

        _SCHEMA_ENSURED = True
