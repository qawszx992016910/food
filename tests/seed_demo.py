"""Fill SAMPLE inventory + purchase history for testing / demo (source column = 範例資料).

    python -m tests.seed_demo          # add sample data (refuses if inventory already has rows)
    python -m tests.seed_demo --reset  # clear inventory, purchases, shopping list, import log first

Prices are rough sample values. 鮭魚、蝦仁、鯛魚片、吐司 intentionally have NO purchase
history, so the "price unknown -> ask the user" path can be tested.
"""
from __future__ import annotations

import datetime as dt
import sys

from agent.config import SETTINGS
from agent.sheets import SheetsDB

# item, qty, unit, total amount, days ago
HISTORY = [
    ("番茄", 3, "顆", 45, 12), ("雞蛋", 10, "顆", 65, 12), ("白米", 1000, "公克", 80, 20),
    ("豆腐", 1, "盒", 25, 9), ("雞胸肉", 300, "公克", 90, 9), ("雞腿", 2, "隻", 120, 9),
    ("豬肉片", 300, "公克", 120, 9), ("絞肉", 300, "公克", 105, 15), ("牛肉片", 300, "公克", 220, 15),
    ("青菜", 300, "公克", 35, 6), ("高麗菜", 1000, "公克", 60, 15), ("洋蔥", 3, "顆", 45, 15),
    ("馬鈴薯", 3, "顆", 45, 15), ("紅蘿蔔", 2, "根", 30, 15), ("青椒", 2, "顆", 30, 6),
    ("蔥", 100, "公克", 25, 6), ("蒜頭", 100, "公克", 30, 20), ("薑", 100, "公克", 20, 20),
    ("麵條", 400, "公克", 35, 20), ("菇類", 200, "公克", 35, 6), ("玉米粒", 1, "罐", 30, 20),
    ("牛奶", 936, "毫升", 95, 6), ("泡菜", 400, "公克", 80, 20), ("咖哩塊", 8, "塊", 80, 30),
    ("雞蛋", 10, "顆", 70, 5), ("番茄", 3, "顆", 50, 3),
]

# item, qty, unit, expiry in N days
STOCK = [
    ("番茄", 3, "顆", 2), ("雞蛋", 8, "顆", 18), ("白米", 1500, "公克", 150), ("蔥", 60, "公克", 3),
    ("洋蔥", 1, "顆", 20), ("豆腐", 1, "盒", 1), ("青菜", 200, "公克", 1), ("蒜頭", 80, "公克", 25),
    ("麵條", 200, "公克", 60), ("咖哩塊", 4, "塊", 300),
]


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    db = SheetsDB(str(SETTINGS.service_account_file), SETTINGS.sheet_id)
    db.ensure_tables()
    if "--reset" in sys.argv:
        for t, cols in [("庫存", "F"), ("消費紀錄", "H"), ("採購清單", "G"), ("匯入紀錄", "E")]:
            db.ws(t).batch_clear([f"A2:{cols}2000"])
            db._invalidate(t)
        print("cleared inventory / purchases / shopping list / import log")
    elif db.fresh("庫存"):
        print("inventory already has rows; use --reset to replace with sample data")
        return
    today = dt.date.today()
    db.append("消費紀錄", [{
        "紀錄編號": f"S{i + 1:03d}", "日期": (today - dt.timedelta(days=ago)).isoformat(), "店家": "範例超市",
        "品項": item, "數量": qty, "單位": unit, "金額": amt, "來源": "範例資料"}
        for i, (item, qty, unit, amt, ago) in enumerate(HISTORY)])
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    db.append("庫存", [{
        "食材": item, "數量": qty, "單位": unit, "期限": (today + dt.timedelta(days=d)).isoformat(),
        "期限來源": "預估", "更新時間": now} for item, qty, unit, d in STOCK])
    print(f"sample purchases: {len(db.fresh('消費紀錄'))}, sample stock: {len(db.fresh('庫存'))}")


if __name__ == "__main__":
    main()
