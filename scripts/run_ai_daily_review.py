"""
Script chạy tự động tạo AI Đánh Giá Hiệu Suất & Gợi Ý Kênh Facebook, TikTok (và Overview) hằng ngày lúc 9h sáng VN.
Dùng trong GitHub Actions Cron hoặc chạy thủ công / cronjob ngoài:
    python scripts/run_ai_daily_review.py --channels facebook tiktok overview
"""
import argparse
import sys
import os
import json

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from database.db import SessionLocal
from backend.ai_rag import run_scheduled_daily_reviews, get_vn_now


def main():
    parser = argparse.ArgumentParser(description="Chạy AI Đánh Giá Hiệu Suất & Gợi Ý Kênh hằng ngày lúc 9h sáng VN")
    parser.add_argument("--channels", nargs="*", default=["all"], help="Các kênh: facebook, tiktok, overview hoặc all")
    parser.add_argument("--force", default="false", help="Bắt buộc tạo lại dù hôm nay đã có bản đánh giá (true/false)")
    args = parser.parse_args()

    channels_input = args.channels
    if "all" in channels_input or not channels_input:
        target_channels = ["facebook", "tiktok", "overview"]
    else:
        target_channels = [c.lower() for c in channels_input if c.lower() in ("facebook", "tiktok", "overview")]

    force_flag = str(args.force).strip().lower() in ("true", "1", "yes")

    print(f"=== Bắt đầu chạy AI Đánh Giá Hiệu Suất hằng ngày ===")
    print(f"Thời gian: {get_vn_now().strftime('%Y-%m-%d %H:%M:%S')} VN")
    print(f"Kênh: {target_channels} | Force: {force_flag}")

    with SessionLocal() as db:
        results = run_scheduled_daily_reviews(db, channels=target_channels, force=force_flag)
        print("KẾT QUẢ:")
        print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
