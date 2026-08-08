"""Generate tc-samples.xlsx - the Excel form of the sample test cases, in the
layout test teams actually use (Title/Precondition block above a Step +
Expected Result table). Upload it in the web chat to demo the Excel intake.

    python make_xlsx.py
"""
from openpyxl import Workbook

CASES = [
    {
        "sheet": "TC_HVAC_001",
        "title": "Bat dieu hoa va dat nhiet do ghe lai",
        "precondition": "Xe dang o man hinh Home; AC dang tat",
        "rows": [
            ("Mo man hinh Climate", "Man hinh Climate Control hien thi"),
            ("Bam nut AC", "AC bat"),
            ("Dat nhiet do ghe lai 20 do", "Nhiet do hien thi 20.0"),
        ],
    },
    {
        "sheet": "TC_CONN_003",
        "title": "Bat ket noi Bluetooth",
        "precondition": "Xe o man hinh Home; Bluetooth dang tat",
        "rows": [
            ("Mo Settings", "Man hinh Settings hien thi"),
            ("Bat Bluetooth", "Bluetooth ON"),
        ],
    },
    {
        "sheet": "TC_BT_001",
        "title": "Tat Bluetooth tren thiet bi",
        "precondition": "Thiet bi dang o man hinh Home",
        "rows": [
            ("Mo Cai dat", "Man hinh Cai dat duoc mo ra"),
            ("An vao Ket noi", "Man hinh Ket noi duoc mo ra"),
            ("An vao Bluetooth", "Man hinh Bluetooth hien ra"),
            ("Tat Bluetooth", "Bluetooth duoc tat thanh cong"),
        ],
    },
]


def main() -> None:
    wb = Workbook()
    wb.remove(wb.active)
    for case in CASES:
        ws = wb.create_sheet(case["sheet"])
        ws.append(["Title", case["title"]])
        ws.append(["Precondition", case["precondition"]])
        ws.append([])
        ws.append(["No", "Step", "Expected Result"])
        for i, (step, expected) in enumerate(case["rows"], 1):
            ws.append([i, step, expected])
        ws.column_dimensions["B"].width = 44
        ws.column_dimensions["C"].width = 44
    wb.save("tc-samples.xlsx")
    print("wrote tc-samples.xlsx")


if __name__ == "__main__":
    main()
