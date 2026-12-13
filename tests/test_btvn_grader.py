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


def _write_real_xlsx_with_data_and_mcode(path: str, sheet_name: str, rows: list, section_m: str) -> None:
    import openpyxl

    os.makedirs(os.path.dirname(path), exist_ok=True)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_name
    for r in rows:
        ws.append(r)
    wb.save(path)
    wb.close()

    # Chèn customXml/item1.xml chứa DataMashup vào file .xlsx thật
    mashup_b64 = base64.b64encode(_build_mashup_bytes(section_m)).decode("ascii")
    xml = f'<DataMashup xmlns="http://schemas.microsoft.com/DataMashup">{mashup_b64}</DataMashup>'
    with zipfile.ZipFile(path, "a", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("customXml/item1.xml", xml.encode("utf-8"))


def test_excel_data_table_comparison_exact_and_diff():
    from backend.btvn_router import _extract_answer_bundle

    ans_m = 'section Section1;\nshared FactSales = let\n    Source = null,\n    Step1 = Table.SelectRows(Source, each [Amount] > 0)\nin\n    Step1;'
    # HV1 viết M Code khác hoàn toàn nhưng dữ liệu bảng giống hệt (khác thứ tự cột và dòng)
    hv1_m = 'section Section1;\nshared FactSales = let\n    Source = null,\n    Step1 = Table.Buffer(Table.SelectRows(Source, each [Amount] >= 1))\nin\n    Step1;'
    hv2_m = 'section Section1;\nshared FactSales = let\n    Source = null,\n    Step1 = Table.SelectRows(Source, each [Amount] > 100)\nin\n    Step1;'

    with tempfile.TemporaryDirectory() as tmp:
        ans_path = os.path.join(tmp, "answer", "DapAn.xlsx")
        _write_real_xlsx_with_data_and_mcode(
            ans_path,
            "FactSales",
            [["OrderID", "Customer", "Amount"], [1, "An", 100.0], [2, "Binh", 250.5]],
            ans_m,
        )
        ans_queries, ans_meta = _extract_answer_bundle(ans_path)
        assert "FactSales" in (ans_meta.get("tables_data") or {})

        in_dir = os.path.join(tmp, "students")
        # HV1: đổi thứ tự cột & đổi thứ tự dòng nhưng giá trị giống hệt 100%
        _write_real_xlsx_with_data_and_mcode(
            os.path.join(in_dir, "HV1.xlsx"),
            "FactSales",
            [["Amount", "OrderID", "Customer"], [250.5, 2, "Binh"], [100, 1, "An"]],
            hv1_m,
        )
        # HV2: sai giá trị cột Amount và thiếu 1 dòng
        _write_real_xlsx_with_data_and_mcode(
            os.path.join(in_dir, "HV2.xlsx"),
            "FactSales",
            [["OrderID", "Customer", "Amount"], [1, "An", 999]],
            hv2_m,
        )

        ai_called_for = []

        def fake_batch(tables, api_key=None):
            for t in tables:
                ai_called_for.append((t["table_name"], t.get("data_diff_hint", "")))
            return [
                {"table_name": t["table_name"], "status": "Sai logic/Sai steps", "feedback": "- Sai điều kiện lọc."}
                for t in tables
            ]

        with patch("backend.btvn_router.grade_batch_with_ai", side_effect=fake_batch):
            records = _run_grading_pipeline(in_dir, ans_queries, api_key="fake-key", answer_meta=ans_meta)

        by_file = {r["student_file"]: r for r in records}
        # HV1 khớp 100% dữ liệu -> Đúng hoàn toàn và KHÔNG gọi AI
        assert by_file["HV1.xlsx"]["status"] == "Đúng hoàn toàn"
        assert by_file["HV1.xlsx"]["data_check"]["is_exact_match"] is True
        # HV2 lệch dữ liệu -> gọi AI kèm data_diff_hint và báo lệch dòng/cột
        assert by_file["HV2.xlsx"]["status"] == "Sai logic/Sai steps"
        assert by_file["HV2.xlsx"]["data_check"]["is_exact_match"] is False
        assert "Amount" in by_file["HV2.xlsx"]["data_check"]["diff_columns"]
        assert len(ai_called_for) == 1
        assert "Lệch số dòng" in ai_called_for[0][1]


def test_pbip_schema_dax_and_relationships():
    from backend.btvn_router import _extract_answer_bundle

    with tempfile.TemporaryDirectory() as tmp:
        # Tạo đáp án PBIP (.SemanticModel)
        ans_sm = os.path.join(tmp, "ans", "Bai1.SemanticModel", "definition")
        os.makedirs(os.path.join(ans_sm, "tables"), exist_ok=True)
        with open(os.path.join(ans_sm, "tables", "FactSales.tmdl"), "w", encoding="utf-8") as f:
            f.write(
                "table FactSales\n"
                "\tmeasure 'Total Sales' = SUM(FactSales[Amount])\n"
                "\tmeasure 'Order Count' = COUNTROWS(FactSales)\n"
                "\tcolumn OrderID\n\t\tdataType: int64\n"
                "\tcolumn Amount\n\t\tdataType: double\n"
                "\tpartition p = m\n\t\tsource =\n\t\t\tlet\n\t\t\t    Source = null,\n\t\t\t    Step1 = Table.SelectRows(Source, each [Amount] > 0)\n\t\t\tin\n\t\t\t    Step1\n"
            )
        with open(os.path.join(ans_sm, "relationships.tmdl"), "w", encoding="utf-8") as f:
            f.write("relationship r1\n\tfromColumn: FactSales.CustomerID\n\ttoColumn: DimCustomer.CustomerID\n")

        ans_queries, ans_meta = _extract_answer_bundle(os.path.join(tmp, "ans"))
        assert "FactSales" in (ans_meta.get("model_schema") or {}).get("tables", {})
        assert len((ans_meta.get("model_schema") or {}).get("relationships", [])) == 1

        # Học viên viết M Code GIỐNG HỆT đáp án, nhưng sai công thức Total Sales, thiếu Order Count, và thiếu Relationship
        hv_sm = os.path.join(tmp, "students", "HV_PBIP.SemanticModel", "definition")
        os.makedirs(os.path.join(hv_sm, "tables"), exist_ok=True)
        with open(os.path.join(hv_sm, "tables", "FactSales.tmdl"), "w", encoding="utf-8") as f:
            f.write(
                "table FactSales\n"
                "\tmeasure 'Total Sales' = AVERAGE(FactSales[Amount])\n"
                "\tcolumn OrderID\n\t\tdataType: int64\n"
                "\tcolumn Amount\n\t\tdataType: string\n"
                "\tpartition p = m\n\t\tsource =\n\t\t\tlet\n\t\t\t    Source = null,\n\t\t\t    Step1 = Table.SelectRows(Source, each [Amount] > 0)\n\t\t\tin\n\t\t\t    Step1\n"
            )

        records = _run_grading_pipeline(os.path.join(tmp, "students"), ans_queries, api_key="", answer_meta=ans_meta)
        by_table = {r["table_name"]: r for r in records}
        assert by_table["FactSales"]["status"] == "Sai logic/Sai steps"
        s_chk = by_table["FactSales"]["schema_check"]
        assert s_chk["is_match"] is False
        assert "Order Count" in s_chk["missing_measures"]
        assert any(dm["name"] == "Total Sales" for dm in s_chk["diff_measures"])
        assert any("Amount" in d for d in s_chk["dtype_mismatches"])
        assert "[Model: Relationships]" in by_table
        assert by_table["[Model: Relationships]"]["status"] == "Sai logic/Sai steps"


def test_pbit_datamodelschema_extraction():
    from backend.btvn_router import extract_pbi_file_full

    schema_json = {
        "model": {
            "tables": [
                {
                    "name": "FactOrders",
                    "columns": [{"name": "OrderID", "dataType": "int64"}],
                    "measures": [{"name": "Revenue", "expression": "SUM(FactOrders[Amount])"}],
                    "partitions": [
                        {
                            "source": {
                                "type": "m",
                                "expression": ["let", "    Source = null", "in", "    Source"],
                            }
                        }
                    ],
                }
            ],
            "relationships": [
                {"fromTable": "FactOrders", "fromColumn": "CustID", "toTable": "DimCust", "toColumn": "CustID"}
            ],
        }
    }
    with tempfile.TemporaryDirectory() as tmp:
        pbit_path = os.path.join(tmp, "demo.pbit")
        with zipfile.ZipFile(pbit_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("DataModelSchema", json.dumps(schema_json).encode("utf-16-le"))

        queries, _, schema = extract_pbi_file_full(pbit_path, "demo.pbit")
        assert "FactOrders" in queries
        assert "FactOrders" in schema["tables"]
        assert len(schema["relationships"]) == 1


def test_btck_answer_folder_extraction_skips_raw_data_and_auto_matches_students():
    """Kiểm tra toàn bộ luồng BTCK Power Query: nạp folder gồm nhiều đề + file data thô,
    sau đó tự động nhận diện đề học viên (dù đặt tên file/bảng khác) và đối chiếu cấu trúc bảng + M Code.
    """
    from backend.btvn_router import _extract_btck_answers_from_dir, _run_btck_grading_pipeline

    m_retail = (
        'section Section1;\n'
        'shared FactSales = let\n'
        '    Source = Excel.Workbook(File.Contents("C:\\\\Data\\\\Data_BanLe_2025.xlsx")),\n'
        '    Nav = Source{[Item="SalesRaw", Kind="Sheet"]}[Data],\n'
        '    Promoted = Table.PromoteHeaders(Nav, [PromoteAllScalars=true]),\n'
        '    Typed = Table.TransformColumnTypes(Promoted, {{"MaDonHang", Int64.Type}, {"MaKhachHang", type text}, {"DoanhThu", type number}, {"NgayBan", type date}}),\n'
        '    Filtered = Table.SelectRows(Typed, each [DoanhThu] > 0)\n'
        'in\n'
        '    Filtered;'
    )
    m_hr = (
        'section Section1;\n'
        'shared BangLuong = let\n'
        '    Source = Excel.Workbook(File.Contents("C:\\\\Data\\\\Data_NhanSu.xlsx")),\n'
        '    Nav = Source{[Item="HR_Raw", Kind="Sheet"]}[Data],\n'
        '    Promoted = Table.PromoteHeaders(Nav, [PromoteAllScalars=true]),\n'
        '    Typed = Table.TransformColumnTypes(Promoted, {{"MaNhanVien", type text}, {"PhongBan", type text}, {"LuongCoBan", type number}, {"PhuCap", type number}}),\n'
        '    Added = Table.AddColumn(Typed, "TongThuNhap", each [LuongCoBan] + [PhuCap], type number)\n'
        'in\n'
        '    Added;'
    )
    m_inv = (
        'section Section1;\n'
        'shared TonKho = let\n'
        '    Source = Excel.Workbook(File.Contents("C:\\\\Data\\\\Data_KhoVan.xlsx")),\n'
        '    Nav = Source{[Item="Warehouse", Kind="Sheet"]}[Data],\n'
        '    Promoted = Table.PromoteHeaders(Nav, [PromoteAllScalars=true]),\n'
        '    Typed = Table.TransformColumnTypes(Promoted, {{"MaKho", type text}, {"MaVatTu", type text}, {"SoLuongTon", Int64.Type}, {"DonGiaNhap", type number}}),\n'
        '    Grouped = Table.Group(Typed, {"MaKho"}, {{"TongTon", each List.Sum([SoLuongTon]), type number}})\n'
        'in\n'
        '    Grouped;'
    )

    with tempfile.TemporaryDirectory() as tmp:
        ans_dir = os.path.join(tmp, "btck_answers")
        # 3 đề BTCK khác nhau
        _write_real_xlsx_with_data_and_mcode(
            os.path.join(ans_dir, "De01_BanLe", "DapAn_BanLe.xlsx"),
            "FactSales",
            [["MaDonHang", "MaKhachHang", "DoanhThu", "NgayBan"], [1, "KH01", 500000, "2025-01-10"]],
            m_retail,
        )
        _write_real_xlsx_with_data_and_mcode(
            os.path.join(ans_dir, "De02_NhanSu", "DapAn_NhanSu.xlsx"),
            "BangLuong",
            [["MaNhanVien", "PhongBan", "LuongCoBan", "PhuCap", "TongThuNhap"], ["NV01", "KT", 15000000, 2000000, 17000000]],
            m_hr,
        )
        _write_real_xlsx_with_data_and_mcode(
            os.path.join(ans_dir, "De03_KhoVan", "DapAn_KhoVan.xlsx"),
            "TonKho",
            [["MaKho", "TongTon"], ["KHO_HN", 120]],
            m_inv,
        )
        # Thêm 1 file Excel dữ liệu thô KHÔNG có Power Query M Code -> phải bị bỏ qua
        import openpyxl

        raw_path = os.path.join(ans_dir, "De01_BanLe", "RawData_Thang1.xlsx")
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["Col1", "Col2"])
        ws.append([1, 2])
        wb.save(raw_path)
        wb.close()

        extracted, skipped = _extract_btck_answers_from_dir(ans_dir, "Power Query")
        assert len(extracted) == 3, f"Expected 3 BTCK answers, got {len(extracted)}"
        assert len(skipped) == 1
        assert "RawData_Thang1.xlsx" in skipped[0]["file_name"]

        # Tạo answer_bank giống DB
        answer_bank = [
            {
                "id": idx + 1,
                "course": "Power Query",
                "assignment_key": item["assignment_key"],
                "assignment_name": item["assignment_name"],
                "file_type": item["file_type"],
                "queries": item["queries"],
                "structure": item["structure"],
            }
            for idx, item in enumerate(extracted)
        ]

        stu_dir = os.path.join(tmp, "students")
        # HV1: Tên file hoàn toàn không ghi tên đề, đổi tên bảng FactSales -> BanHang, làm đúng chuẩn đề Bán Lẻ
        m_hv1 = m_retail.replace("shared FactSales =", "shared BanHang =").replace("C:\\\\Data\\\\Data_BanLe_2025.xlsx", "D:\\\\HocTap\\\\BanLe.xlsx")
        _write_real_xlsx_with_data_and_mcode(
            os.path.join(stu_dir, "NguyenVanA_BTCK.xlsx"),
            "BanHang",
            [["MaDonHang", "MaKhachHang", "DoanhThu", "NgayBan"], [1, "KH01", 500000, "2025-01-10"]],
            m_hv1,
        )

        # HV2: Làm đề Nhân Sự nhưng thiếu cột TongThuNhap và thiếu bước Table.AddColumn
        m_hv2 = (
            'section Section1;\n'
            'shared BangLuong = let\n'
            '    Source = Excel.Workbook(File.Contents("E:\\\\MyFiles\\\\Data_NhanSu.xlsx")),\n'
            '    Nav = Source{[Item="HR_Raw", Kind="Sheet"]}[Data],\n'
            '    Promoted = Table.PromoteHeaders(Nav, [PromoteAllScalars=true]),\n'
            '    Typed = Table.TransformColumnTypes(Promoted, {{"MaNhanVien", type text}, {"PhongBan", type text}, {"LuongCoBan", type number}, {"PhuCap", type number}})\n'
            'in\n'
            '    Typed;'
        )
        _write_real_xlsx_with_data_and_mcode(
            os.path.join(stu_dir, "TranThiB_Final.xlsx"),
            "BangLuong",
            [["MaNhanVien", "PhongBan", "LuongCoBan", "PhuCap"], ["NV01", "KT", 15000000, 2000000]],
            m_hv2,
        )

        # HV3: Làm 1 bài hoàn toàn không thuộc 3 đề nào
        m_unrelated = (
            'section Section1;\n'
            'shared BenhAn = let\n'
            '    Source = null,\n'
            '    Typed = Table.TransformColumnTypes(Source, {{"MaBenhNhan", type text}, {"KhoaKham", type text}, {"VienPhi", type number}})\n'
            'in\n'
            '    Typed;'
        )
        _write_real_xlsx_with_data_and_mcode(
            os.path.join(stu_dir, "LeVanC_La.xlsx"),
            "BenhAn",
            [["MaBenhNhan", "KhoaKham", "VienPhi"], ["BN01", "Noi", 300000]],
            m_unrelated,
        )

        submissions = _run_btck_grading_pipeline(stu_dir, "Power Query", answer_bank, api_key="")
        by_file = {s["student_file"]: s for s in submissions}

        # HV1 tự động khớp Đề 01 Bán Lẻ dù tên file & tên bảng đều khác!
        hv1 = by_file["NguyenVanA_BTCK.xlsx"]
        assert hv1["matched_answer_name"] is not None
        assert "BanLe" in hv1["matched_answer_name"]
        assert hv1["avg_structure_similarity_pct"] == 100
        assert hv1["avg_mcode_similarity_pct"] == 100
        assert hv1["tables"][0]["table_name"] == "BanHang"
        assert hv1["tables"][0]["answer_table_name"] == "FactSales"

        # HV2 tự động khớp Đề 02 Nhân Sự và phát hiện thiếu cột TongThuNhap + thiếu Table.AddColumn
        hv2 = by_file["TranThiB_Final.xlsx"]
        assert hv2["matched_answer_name"] is not None
        assert "NhanSu" in hv2["matched_answer_name"]
        assert hv2["overall_status"] == "Chưa đạt / Có lỗi sai"
        tbl2 = hv2["tables"][0]
        assert "TongThuNhap" in tbl2["structure_check"]["missing_cols"]
        assert "Table.AddColumn" in tbl2["mcode_check"]["missing_functions"]
        assert tbl2["structure_similarity_pct"] < 100
        assert tbl2["mcode_similarity_pct"] < 100

        # HV3 báo Không khớp đề BTCK
        hv3 = by_file["LeVanC_La.xlsx"]
        assert hv3["matched_answer_name"] is None
        assert hv3["overall_status"] == "Không khớp đề BTCK"


def test_btck_power_bi_pbix_inferred_structure_and_pbit_relationships():
    """Kiểm tra BTCK lớp Power BI: .pbix chỉ có DataMashup (suy luận cột từ M Code) và .pbit có DataModelSchema + Relationships."""
    from backend.btvn_router import _extract_btck_answers_from_dir, _run_btck_grading_pipeline

    schema_sales = {
        "model": {
            "tables": [
                {
                    "name": "FactOrders",
                    "columns": [
                        {"name": "OrderID", "dataType": "int64"},
                        {"name": "CustID", "dataType": "string"},
                        {"name": "NetAmount", "dataType": "double"},
                    ],
                    "measures": [{"name": "Total Revenue", "expression": "SUM(FactOrders[NetAmount])"}],
                    "partitions": [
                        {
                            "source": {
                                "type": "m",
                                "expression": [
                                    "let",
                                    '    Source = Excel.Workbook(File.Contents("C:\\\\Data\\\\Orders.xlsx")),',
                                    '    Typed = Table.TransformColumnTypes(Source, {{"OrderID", Int64.Type}, {"CustID", type text}, {"NetAmount", type number}}),',
                                    "    Filtered = Table.SelectRows(Typed, each [NetAmount] > 0)",
                                    "in",
                                    "    Filtered",
                                ],
                            }
                        }
                    ],
                },
                {
                    "name": "DimCustomer",
                    "columns": [
                        {"name": "CustID", "dataType": "string"},
                        {"name": "CustomerName", "dataType": "string"},
                    ],
                    "measures": [],
                    "partitions": [
                        {
                            "source": {
                                "type": "m",
                                "expression": [
                                    "let",
                                    '    Source = Excel.Workbook(File.Contents("C:\\\\Data\\\\Customers.xlsx")),',
                                    '    Typed = Table.TransformColumnTypes(Source, {{"CustID", type text}, {"CustomerName", type text}})',
                                    "in",
                                    "    Typed",
                                ],
                            }
                        }
                    ],
                },
            ],
            "relationships": [
                {"fromTable": "FactOrders", "fromColumn": "CustID", "toTable": "DimCustomer", "toColumn": "CustID"}
            ],
        }
    }

    with tempfile.TemporaryDirectory() as tmp:
        ans_dir = os.path.join(tmp, "pbi_ans")
        os.makedirs(ans_dir, exist_ok=True)
        with zipfile.ZipFile(os.path.join(ans_dir, "BTCK_PBI_Sales.pbit"), "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("DataModelSchema", json.dumps(schema_sales).encode("utf-16-le"))

        # Thêm 1 đề Power BI khác (.pbix chỉ có DataMashup)
        m_finance = (
            'section Section1;\n'
            'shared SoCai = let\n'
            '    Source = null,\n'
            '    Typed = Table.TransformColumnTypes(Source, {{"SoTaiKhoan", type text}, {"PhatSinhNo", type number}, {"PhatSinhCo", type number}})\n'
            'in\n'
            '    Typed;'
        )
        _write_fake_pbix(os.path.join(ans_dir, "BTCK_PBI_Finance.pbix"), m_finance)

        extracted, _ = _extract_btck_answers_from_dir(ans_dir, "Power BI")
        assert len(extracted) == 2

        answer_bank = [
            {
                "id": idx + 1,
                "course": "Power BI",
                "assignment_key": item["assignment_key"],
                "assignment_name": item["assignment_name"],
                "file_type": item["file_type"],
                "queries": item["queries"],
                "structure": item["structure"],
            }
            for idx, item in enumerate(extracted)
        ]

        # Học viên nộp .pbix nén (chỉ có DataMashup) làm đề Sales nhưng thiếu bảng DimCustomer và thiếu lọc NetAmount > 0
        stu_dir = os.path.join(tmp, "pbi_students")
        m_stu_sales = (
            'section Section1;\n'
            'shared FactOrders = let\n'
            '    Source = Excel.Workbook(File.Contents("D:\\\\Orders.xlsx")),\n'
            '    Typed = Table.TransformColumnTypes(Source, {{"OrderID", Int64.Type}, {"CustID", type text}, {"NetAmount", type number}})\n'
            'in\n'
            '    Typed;'
        )
        _write_fake_pbix(os.path.join(stu_dir, "HV_Sales.pbix"), m_stu_sales)

        subs = _run_btck_grading_pipeline(stu_dir, "Power BI", answer_bank, api_key="")
        assert len(subs) == 1
        sub = subs[0]
        assert "BTCK_PBI_Sales" in (sub["matched_answer_name"] or "")
        assert "DimCustomer" in sub["missing_tables"]
        assert sub["tables"][0]["structure_similarity_pct"] == 100
        assert "Table.SelectRows" in sub["tables"][0]["mcode_check"]["missing_functions"]
        assert sub["overall_status"] == "Chưa đạt / Có lỗi sai"


def test_btck_fastapi_endpoints_roundtrip():
    """Kiểm tra end-to-end các handler API /api/btvn/btck/* trên SQLite in-memory."""
    import asyncio
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from starlette.datastructures import UploadFile

    from backend.btvn_router import (
        clear_btck_answers,
        get_btck_answers,
        grade_btck_upload,
        upload_btck_answers,
    )
    from database.db import Base

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db = TestingSession()

    m_sales = (
        'section Section1;\n'
        'shared FactSales = let\n'
        '    Source = Excel.Workbook(File.Contents("C:\\\\Sales.xlsx")),\n'
        '    Typed = Table.TransformColumnTypes(Source, {{"OrderID", Int64.Type}, {"Amount", type number}}),\n'
        '    Filtered = Table.SelectRows(Typed, each [Amount] > 0)\n'
        'in\n'
        '    Filtered;'
    )
    m_hr = (
        'section Section1;\n'
        'shared DimEmp = let\n'
        '    Source = Excel.Workbook(File.Contents("C:\\\\HR.xlsx")),\n'
        '    Typed = Table.TransformColumnTypes(Source, {{"EmpCode", type text}, {"Salary", type number}})\n'
        'in\n'
        '    Typed;'
    )

    try:
        with tempfile.TemporaryDirectory() as tmp:
            p1 = os.path.join(tmp, "De1_Sales.xlsx")
            p2 = os.path.join(tmp, "De2_HR.xlsx")
            p_stu = os.path.join(tmp, "HV_An.xlsx")
            _write_real_xlsx_with_data_and_mcode(p1, "FactSales", [["OrderID", "Amount"], [1, 100]], m_sales)
            _write_real_xlsx_with_data_and_mcode(p2, "DimEmp", [["EmpCode", "Salary"], ["E1", 500]], m_hr)
            _write_real_xlsx_with_data_and_mcode(p_stu, "FactSales", [["OrderID", "Amount"], [1, 100]], m_sales)

            with open(p1, "rb") as f1, open(p2, "rb") as f2:
                up_files = [
                    UploadFile(file=io.BytesIO(f1.read()), filename="De1_Sales.xlsx"),
                    UploadFile(file=io.BytesIO(f2.read()), filename="De2_HR.xlsx"),
                ]
            up_data = asyncio.run(
                upload_btck_answers(course="Power Query", replace_existing=True, files=up_files, db=db)
            )
            assert up_data["imported_count"] == 2
            assert up_data["total_saved_in_course"] == 2

            listed = get_btck_answers(course="Power Query", db=db)
            assert len(listed) == 2

            with patch("backend.btvn_router.get_gemini_api_key", return_value=""):
                with open(p_stu, "rb") as fs:
                    stu_upload = [UploadFile(file=io.BytesIO(fs.read()), filename="HV_An.xlsx")]
                grade_data = asyncio.run(
                    grade_btck_upload(course="Power Query", student_files=stu_upload, db=db)
                )
            assert len(grade_data["submissions"]) == 1
            sub = grade_data["submissions"][0]
            assert sub["matched_answer_name"] == "De1_Sales.xlsx"
            assert sub["overall_status"] == "Đúng hoàn toàn"
            assert sub["avg_structure_similarity_pct"] == 100
            assert sub["avg_mcode_similarity_pct"] == 100

            del_data = clear_btck_answers(course="Power Query", db=db)
            assert del_data["deleted_count"] == 2
            assert len(get_btck_answers(course="Power Query", db=db)) == 0
    finally:
        db.close()



