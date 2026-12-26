"""Builds a small workbook that mimics the real sheet, for local testing."""
import datetime as dt
import sys

import openpyxl

wb = openpyxl.Workbook()
ws = wb.active
ws.title = "SBI Cashback"
ws.append(["", "", "Cashb<ck ↓***Kindly fill this column***↓", "",
           "Cashback not eligible on Utility, Insurance, Fuel, Rent, Wallet"])
ws.append(["Merchant", "Merchant name on statement", "Cashback received", "Contributor", "Date",
           "Comments", "Last Tried Date"])
rows = [
    ["1mg", "TATA 1MG HEALTHCARE SO Gurgaon IN", 0.05, "xlabd", dt.date(2025, 8, 30), None, None],
    ["Agoda", "Agoda Company PTE LTD Mumbai IN", 0.05, "Saif", dt.date(2026, 2, 20), "Booked hotels in Agoda App", dt.date(2026, 2, 22)],
    ["AGODA", "PPSL* Agoda Company PTE Gurgaon HAR", 0.05, None, dt.date(2025, 9, 9), None, "02-Feb-26"],
    ["Acko", "WWW ACKO COM GURGAON IN", "Update Required", "Makeourdeal", None, None, None],
    ["Air India", "AIRINDIAWEB INR BARODA IN", 0.05, "sart", dt.date(2026, 10, 25), None, dt.date(2026, 6, 23)],
    ["Amazon GV", "AMAZON PAY INDIA Pvt L Bangalore IN", 0.01, "Sriim", 45413, None, dt.date(2025, 9, 17)],
    ["Amazon GV", "ASSPL BANGALORE IN", 0.05, "Dev Prasad", dt.date(2026, 4, 28), "Got 5% cashback from amazon", dt.date(2026, 5, 5)],
    ["Amazon Wallet Load", "WWW AMAZON IN WALLET L BANGALORE", 0, "Mr T", None, "No Cashback", dt.date(2026, 1, 17)],
    ["Axelia Solutions Pvt Ltd", "PharmaEasy", 0.05, None, "12-Sept-2026", None, None],
    ["Blinkit", "RAZ*BLINKIT Gurugram HA IN", 0, "Thota", dt.date(2025, 7, 8), None, None],
    [None, None, None, None, None, None, None],
]
for r in rows:
    ws.append(r)
for row in ws.iter_rows(min_row=3, min_col=3, max_col=3):
    for c in row:
        if isinstance(c.value, (int, float)):
            c.number_format = "0%"

pb = wb.create_sheet("SBI Phonepe Black")
pb.append(["Merchant", "Merchant Name in Statement", "MCC", "Reward %", "Contributor", "Date", "Remarks"])
pb.append(["Agoda", "AGODA COMPANY PTE", "4722", "10%", "ravi", "1-Oct-2026", "PhonePe app"])
pb.append(["Blinkit", "RAZ*BLINKIT", "5411", "1%", "anu", "15-Sep-2026", "grocery capped"])
pb.append(["Swiggy", "SWIGGY BANGALORE", "5812", "10%", "k", "20/09/2026", ""])

mcc = wb.create_sheet("MCC Code")
mcc.append(["MCC", "Description"])
mcc.append(["5411", "Grocery"])
wb.save(sys.argv[1])
