import base64
import io
import json
import os
import struct
import tempfile
import zipfile
from unittest.mock import patch

from backend.btvn_router import (
    _discover_submission_items,
    _run_grading_pipeline,
    _safe_join,
    extract_excel_mcode,
    extract_pbip_mcode,
    extract_pbix_mcode,
)


def _build_mashup_bytes(section_m: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Formulas/Section1.m", section_m.encode("utf-8"))
    inner = buf.getvalue()
    return b"\x00\x00\x00\x00" + struct.pack("<I", len(inner)) + inner


def _write_fake_xlsx(path: str, section_m: str) -> None:
    mashup_b64 = base64.b64encode(_build_mashup_bytes(section_m)).decode("ascii")
    xml = f'<DataMashup xmlns="http://schemas.microsoft.com/DataMashup">{mashup_b64}</DataMashup>'
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("customXml/item1.xml", xml.encode("utf-8"))


def _write_fake_pbix(path: str, section_m: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("DataMashup", _build_mashup_bytes(section_m))


def test_safe_join_blocks_traversal():
    with tempfile.TemporaryDirectory() as tmp:
        assert _safe_join(tmp, "LopA/HV1/bai.xlsx") == os.path.abspath(os.path.join(tmp, "LopA", "HV1", "bai.xlsx"))
        # Các segment ".." bị loại bỏ an toàn, không thoát ra khỏi tmp
        joined = _safe_join(tmp, "../../etc/passwd")
        assert joined is not None and joined.startswith(os.path.abspath(tmp) + os.sep)


def test_multi_folder_discovery_and_extraction():
    m_code = 'section Section1;\nshared FactSales = let\n    Source = Excel.Workbook(File.Contents("C:\\a.xlsx")),\n    Filtered = Table.SelectRows(Source, each [Amount] > 0)\nin\n    Filtered;'

    with tempfile.TemporaryDirectory() as tmp:
        # 1. Folder .Dataset (.tmdl)
        ds_dir = os.path.join(tmp, "HV1", "Bai1.Dataset", "definition", "tables")
        os.makedirs(ds_dir, exist_ok=True)
        with open(os.path.join(ds_dir, "FactSales.tmdl"), "w", encoding="utf-8") as f:
            f.write("table FactSales\n\tpartition p = m\n\t\tsource =\n\t\t\tlet\n\t\t\t    Source = null,\n\t\t\t    Filtered = Table.SelectRows(Source, each [Amount] > 0)\n\t\t\tin\n\t\t\t    Filtered\n")

        # 2. Folder .SemanticModel (.tmdl - chuẩn PBIP mới)
        sm_dir = os.path.join(tmp, "HV2", "Bai2.SemanticModel", "definition", "tables")
        os.makedirs(sm_dir, exist_ok=True)
        with open(os.path.join(sm_dir, "FactSales.tmdl"), "w", encoding="utf-8") as f:
            f.write("table FactSales\n\tpartition p = m\n\t\tsource =\n\t\t\tlet\n\t\t\t    Source = null,\n\t\t\t    Filtered = Table.SelectRows(Source, each [Amount] > 0)\n\t\t\tin\n\t\t\t    Filtered\n")

        # 3. Folder PBIP tự đặt tên chứa model.bim
        bim_dir = os.path.join(tmp, "HV3_CustomPBIP")
        os.makedirs(bim_dir, exist_ok=True)
        with open(os.path.join(bim_dir, "model.bim"), "w", encoding="utf-8") as f:
            json.dump(
                {
                    "model": {
                        "tables": [
                            {
                                "name": "FactSales",
                                "partitions": [
                                    {
                                        "source": {
                                            "type": "m",
                                            "expression": [
                                                "let",
                                                "    Source = null,",
                                                "    Filtered = Table.SelectRows(Source, each [Amount] > 0)",
                                                "in",
                                                "    Filtered",
                                            ],
                                        }
                                    }
                                ],
                            }
                        ]
                    }
                },
                f,
            )

        # 4. File .xlsx và .pbix trong subfolder + file rác ~$
        xlsx_path = os.path.join(tmp, "HV4", "btvn.xlsx")
        pbix_path = os.path.join(tmp, "HV5", "btvn.pbix")
        _write_fake_xlsx(xlsx_path, m_code)
        _write_fake_pbix(pbix_path, m_code)
        _write_fake_xlsx(os.path.join(tmp, "HV4", "~$btvn.xlsx"), m_code)

        # Kiểm tra extract trực tiếp từng loại
        q_xlsx, _ = extract_excel_mcode(xlsx_path, "HV4/btvn.xlsx")
        q_pbix, _ = extract_pbix_mcode(pbix_path, "HV5/btvn.pbix")
        q_bim, _ = extract_pbip_mcode(bim_dir)
        assert "FactSales" in q_xlsx
        assert "FactSales" in q_pbix
        assert "FactSales" in q_bim

        items = _discover_submission_items(tmp)
        display_names = sorted(d for _, _, d in items)
        assert len(items) == 5
        assert display_names == [
            "HV1/Bai1.Dataset",
            "HV2/Bai2.SemanticModel",
            "HV3_CustomPBIP",
            "HV4/btvn.xlsx",
            "HV5/btvn.pbix",
        ]


def test_parallel_grading_zip_and_ai_dedup():
    answer_queries = {
        "FactSales": "let\n    Source = Excel.Workbook(null),\n    Filtered = Table.SelectRows(Source, each [Amount] > 0)\nin\n    Filtered"
    }
    wrong_m = 'section Section1;\nshared FactSales = let\n    Source = Excel.Workbook(null),\n    Filtered = Table.SelectRows(Source, each [Amount] > 100)\nin\n    Filtered;'
    right_m = 'section Section1;\nshared FactSales = let\n    Source = Excel.Workbook(null),\n    Filtered = Table.SelectRows(Source, each [Amount] > 0)\nin\n    Filtered;'

    with tempfile.TemporaryDirectory() as tmp:
        # 2 học viên làm sai giống hệt nhau nằm trong file .zip + 1 học viên làm đúng
        inner_dir = os.path.join(tmp, "_src")
        _write_fake_xlsx(os.path.join(inner_dir, "HV_A", "bai.xlsx"), wrong_m)
        _write_fake_xlsx(os.path.join(inner_dir, "HV_B", "bai.xlsx"), wrong_m)
        zip_path = os.path.join(tmp, "LopK10.zip")
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for r, _, fs in os.walk(inner_dir):
                for fn in fs:
                    fp = os.path.join(r, fn)
                    zf.write(fp, os.path.relpath(fp, inner_dir))
        import shutil
        shutil.rmtree(inner_dir)

        _write_fake_xlsx(os.path.join(tmp, "HV_C", "bai.xlsx"), right_m)

        call_count = {"n": 0}

        def fake_batch(tables, api_key=None):
            call_count["n"] += 1
            return [
                {"table_name": t["table_name"], "status": "Sai logic/Sai steps", "feedback": "- Sai điều kiện lọc > 100."}
                for t in tables
            ]

        with patch("backend.btvn_router.grade_batch_with_ai", side_effect=fake_batch):
            records = _run_grading_pipeline(tmp, answer_queries, api_key="fake-key")

        assert len(records) == 3
        by_file = {r["student_file"]: r for r in records}
        assert by_file["HV_C/bai.xlsx"]["status"] == "Đúng hoàn toàn"
        assert by_file["LopK10/HV_A/bai.xlsx"]["status"] == "Sai logic/Sai steps"
        assert by_file["LopK10/HV_B/bai.xlsx"]["status"] == "Sai logic/Sai steps"
        # Do chạy song song tối đa 2 call (hoặc 1 call nhờ dedup cache), nhưng luôn trả đủ kết quả chính xác
        assert call_count["n"] <= 2
