"""Policy: rules that must never be broken. Checked in code, not left to the LLM.

check_plan()  - meal plans (after the Checker's computation)
check_write() - write drafts (before they are shown to the user for confirmation)
Each returns a list of violations (Chinese, specific enough for the agent to fix).
"""
from __future__ import annotations

from typing import Any

from . import kitchen as k
from .models import MealPlan, WriteDraft
from .sheets import SheetsDB


def check_plan(plan: MealPlan, ev: dict[str, Any], user_text: str) -> list[str]:
    v: list[str] = []
    for hit in ev["banned_hits"]:
        v.append(f"第 {hit['day']} 天「{hit['recipe']}」含有使用者過敏或不吃的「{hit['item']}」，必須換掉。")
    for name in ev["unknown_recipes"]:
        v.append(f"食譜「{name}」不存在，只能用 search_recipe 找得到的食譜。")
    if plan.budget is None and _mentions_budget(user_text):
        v.append("使用者有提到預算，計畫的 budget 不可以是 null。")
    if ev["over_budget_by"] > 0:
        worst = sorted([s for s in ev["shopping"] if s.get("cost")], key=lambda s: -s["cost"])[:3]
        v.append(f"預估花費 {ev['estimated_cost']} 元（含 {int(ev['buffer'] * 100)}% 緩衝 "
                 f"{ev['estimated_cost_with_buffer']} 元）超過預算 {plan.budget:g} 元，多出 {ev['over_budget_by']} 元。"
                 f"最貴的是：" + "、".join(f"{s['item']} {s['cost']} 元" for s in worst))
    for issue in ev["variety_issues"]:
        v.append("多樣性不符：" + issue)
    days_in_plan = {m.day for m in plan.meals}
    missing_days = [d for d in range(1, plan.days + 1) if d not in days_in_plan]
    if missing_days:
        v.append(f"第 {'、'.join(map(str, missing_days))} 天沒有安排餐點；不可以自己減少天數，做不到要回報。")
    return v


def _mentions_budget(text: str) -> bool:
    return any(w in text for w in ("元", "塊", "預算", "$"))


def check_write(db: SheetsDB, draft: WriteDraft) -> dict[str, list[str]]:
    """Returns {'violations': [...], 'warnings': [...]}. Violations block; warnings are shown to the user."""
    v: list[str] = []
    w: list[str] = []
    stock = {r["食材"]: r for r in db.fresh("庫存")}
    expenses = db.fresh("消費紀錄")
    today = k.today().isoformat()
    use: dict[str, float] = {}
    for op in draft.ops:
        if op.op in ("add_stock", "use_stock", "discard", "add_expense") and (op.qty is None or op.qty <= 0):
            v.append(f"「{op.item}」的數量必須大於 0。")
        if op.op == "add_expense" and (op.amount is None or op.amount < 0):
            v.append(f"「{op.item}」缺少金額；不清楚就要問使用者，不能自己填。")
        if op.op in ("use_stock", "discard") and op.qty:
            use[op.item] = use.get(op.item, 0) + op.qty
        if op.op in ("add_stock", "use_stock", "discard", "add_expense") and op.unit:
            base = k.unit_table().get(op.item, (None, {}))[0]
            if base and op.unit != base:
                v.append(f"「{op.item}」要用標準單位「{base}」（目前是「{op.unit}」），請依 inventory-rules 換算。")
            row = stock.get(op.item)
            if row and row["單位"] and op.unit != row["單位"] and op.op != "add_expense":
                v.append(f"「{op.item}」庫存單位是「{row['單位']}」，這次用「{op.unit}」，無法相加減。")
        if op.op == "add_expense" and op.amount is not None:
            dup = [e for e in expenses if e["日期"] == today and e["品項"] == op.item
                   and abs(k.num(e["金額"]) - op.amount) < 0.01]
            if dup:
                w.append(f"今天已經記過「{op.item} {op.amount:g} 元」，確認不是重複記帳嗎？")
        if op.op == "set_preference" and op.item not in ("過敏", "不吃", "喜歡", "份量人數"):
            v.append(f"偏好項目只能是 過敏／不吃／喜歡／份量人數，不能是「{op.item}」。")
    for item, qty in use.items():
        have = k.num(stock[item]["數量"]) if item in stock else 0.0
        if qty > have + 1e-9:
            v.append(f"「{item}」庫存只有 {have:g}，不能扣 {qty:g}（不可扣成負數）；請改成實際用量或問使用者。")
    return {"violations": v, "warnings": w}
