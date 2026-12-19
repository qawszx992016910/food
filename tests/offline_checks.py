"""Checks that need NO LLM: program calculation, Policy, Skill numbers -> behaviour.

    python -m tests.offline_checks            # uses the live Google Sheet (read-only)

Run `python -m tests.seed_demo --reset` first so the sample data is in a known state.
Nothing is written to Sheets. The Skill file is edited temporarily and restored.
"""
from __future__ import annotations

import sys
from unittest import mock

from agent import kitchen as k
from agent import policy
from agent.config import SETTINGS
from agent.models import MealPlan, WriteDraft
from agent.sheets import SheetsDB

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str) -> None:
    RESULTS.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}\n      {detail}")


def plan(days: int, budget: float | None, meals: list[tuple[int, str]]) -> MealPlan:
    return MealPlan(days=days, budget=budget, summary="test",
                    meals=[{"day": d, "recipe": r, "reason": "test"} for d, r in meals])


def evaluate(db: SheetsDB, p: MealPlan, text: str):
    ev = k.evaluate_plan(db, [m.model_dump() for m in p.meals], p.budget)
    return ev, policy.check_plan(p, ev, text)


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    db = SheetsDB(str(SETTINGS.service_account_file), SETTINGS.sheet_id)

    # 1. unit conversion from the Skill table
    n = k.normalize("雞蛋", 1, "盒")
    check("單位換算：雞蛋 1 盒", n["qty"] == 10 and n["unit"] == "顆", f"→ {n['qty']:g} {n['unit']}")

    # 2. a normal plan passes; cost is recomputed by the program
    p = plan(3, 300, [(1, "番茄炒蛋"), (1, "白飯"), (2, "雞肉炒飯"), (3, "咖哩雞肉飯")])
    ev, v = evaluate(db, p, "三天晚餐 300 元")
    check("正常計畫通過", not v and ev["within_budget"],
          f"程式重算 {ev['estimated_cost']:g} 元，含緩衝 {ev['estimated_cost_with_buffer']:g} 元，預算 300")

    # 3. same plan, budget 100 -> Policy rejects with the most expensive items
    p100 = p.model_copy(update={"budget": 100})
    ev, v = evaluate(db, p100, "三天晚餐 100 元")
    check("超過預算 → 退回", any("超過預算" in x for x in v), v[0] if v else "（沒有退回）")

    # 4. user mentioned a budget but plan has none
    ev, v = evaluate(db, p.model_copy(update={"budget": None}), "三天晚餐 300 元")
    check("使用者說了預算、計畫卻沒填 → 退回", any("budget" in x for x in v), v[0] if v else "（沒有退回）")

    # 5. allergy (preference patched in memory, Sheets untouched)
    real = k.preferences
    with mock.patch.object(k, "preferences", lambda db_: {**real(db_), "allergies": ["蛋"]}):
        ev, v = evaluate(db, p, "三天晚餐 300 元")
    check("過敏食材 → 退回", any("過敏" in x for x in v), v[0] if v else "（沒有退回）")

    # 6. variety: same dish 3 days in a row; staple 白飯 does not count
    pv = plan(3, 300, [(1, "番茄炒蛋"), (2, "番茄炒蛋"), (3, "白飯"), (2, "白飯"), (1, "白飯")])
    ev, v = evaluate(db, pv, "三天 300 元")
    rep = [x for x in v if "重複" in x]
    check("同一道菜 3 天內重複 → 退回（白飯不算）", len(rep) == 1 and "番茄炒蛋" in rep[0], rep[0] if rep else "（沒有退回）")

    # 7. a day without meals
    ev, v = evaluate(db, plan(3, 300, [(1, "番茄炒蛋"), (2, "蒸蛋")]), "三天 300 元")
    check("少排一天 → 退回（不可自己減少天數）", any("沒有安排" in x for x in v), next((x for x in v if "沒有安排" in x), ""))

    # 8. recipe that does not exist
    ev, v = evaluate(db, plan(1, 300, [(1, "龍蝦大餐")]), "一天 300 元")
    check("編造的食譜 → 退回", any("不存在" in x for x in v), v[0] if v else "")

    # 9. unknown price: no purchase history for 鮭魚 in the sample data
    ev, v = evaluate(db, plan(1, 300, [(1, "鹽烤鮭魚"), (1, "白飯")]), "一天 300 元")
    check("沒有價格紀錄 → 標價格未知、不宣稱符合預算",
          "鮭魚" in ev["unknown_prices"] and ev["within_budget"] is None,
          f"unknown_prices={ev['unknown_prices']}，within_budget={ev['within_budget']}")

    # 10. write Policy
    bad = WriteDraft.model_validate({"kind": "cooked", "summary": "x", "ops": [
        {"op": "use_stock", "item": "豆腐", "qty": 3, "unit": "盒"},
        {"op": "use_stock", "item": "雞蛋", "qty": 2, "unit": "盒"},
        {"op": "add_expense", "item": "番茄", "qty": 3, "unit": "顆"}]})
    w = policy.check_write(db, bad)["violations"]
    check("扣成負數 → 退回", any("不可扣成負數" in x for x in w), next((x for x in w if "負數" in x), ""))
    check("非標準單位 → 退回", any("標準單位" in x for x in w), next((x for x in w if "標準單位" in x), ""))
    check("記帳缺金額 → 退回（不能自己填）", any("缺少金額" in x for x in w), next((x for x in w if "缺少金額" in x), ""))

    # 11. Skill number -> behaviour: expiring_days 2 -> 3 (file restored afterwards)
    path = SETTINGS.skills_dir / "inventory-rules.md"
    original = path.read_text(encoding="utf-8")
    before = [i["item"] for i in k.expiring(db)["soon"]]
    try:
        path.write_text(original.replace("expiring_days: 2", "expiring_days: 3"), encoding="utf-8")
        after = [i["item"] for i in k.expiring(db)["soon"]]
    finally:
        path.write_text(original, encoding="utf-8")
    check("改 Skill 數字（快過期 2 天 → 3 天）行為跟著變", len(after) > len(before),
          f"2 天：{'、'.join(before)}／3 天：{'、'.join(after)}")

    passed = sum(ok for _, ok, _ in RESULTS)
    print(f"\n{passed}/{len(RESULTS)} passed")


if __name__ == "__main__":
    main()
