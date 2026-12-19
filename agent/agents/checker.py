"""Checker (餐點檢查 Agent): independent review of a meal plan.

It does NOT use the Recipe agent's numbers. The program recomputes quantities, shopping list and cost
from Sheets (kitchen.evaluate_plan); Policy decides pass/fail; the LLM (one call) explains the
problems and gives concrete fixes, or summarises a passing plan.
"""
from __future__ import annotations

import json

from .. import kitchen as k
from .. import policy
from ..models import MealPlan
from ..sheets import SheetsDB
from ..tools.registry import Tool, obj
from .base import Ctx, now_text, run_loop, soul

_SYSTEM = """你是「餐點檢查 Agent」（會計兼食安），四個 Agent 之一。

{soul}

## 你的工作
- 你不採信食譜 Agent 的說法。下面的數字是程式從 Google Sheets 重新計算的結果，以它為準。
- 「規則檢查結果」是程式判定的；有違規就一定不通過，你不能改變判定。
- 你要做的是：說明問題出在哪，並給**具體的修改建議**（換哪道、可省多少）。通過時用一兩句話總結。
- 檢查標準（plan-check Skill）：
{skill}
- 現在時間：{now}
用 report 回覆，繁體中文。"""


class CheckerAgent:
    NAME = "餐點檢查"

    def __init__(self, db: SheetsDB):
        self.db = db

    def check(self, ctx: Ctx, plan: MealPlan) -> dict:
        ev = k.evaluate_plan(self.db, [m.model_dump() for m in plan.meals], plan.budget, ctx.state.get("user_prices"))
        violations = policy.check_plan(plan, ev, "\n".join(ctx.user_texts))
        ctx.on_event("check_computed", {"evaluation": ev, "violations": violations})
        ctx.store.log_step(ctx.task_id, self.NAME, "compute", "validate_plan", plan.model_dump(),
                           {"evaluation": ev, "violations": violations}, not violations, 0)
        skill = ctx.skills.load("plan-check")["data"]["content"]
        ctx.on_event("skill", {"agent": self.NAME, "name": "plan-check"})
        msg = ("## 餐點草案\n" + json.dumps(plan.model_dump(), ensure_ascii=False, indent=1)
               + "\n\n## 程式計算結果\n" + json.dumps(ev, ensure_ascii=False, indent=1)
               + "\n\n## 規則檢查結果\n" + ("\n".join("- " + v for v in violations) if violations else "全部通過"))
        tools = [Tool("report", "回報檢查結果。", obj({
            "summary": {"type": "string", "description": "一兩句話總結"},
            "suggestions": {"type": "array", "items": {"type": "string"}, "description": "具體修改建議；通過時可空"},
            "concerns": {"type": "array", "items": {"type": "string"}, "description": "不影響通過、但值得提醒的事"},
        }, ["summary"]), "meta", lambda **_: {})]
        out = run_loop(ctx, self.NAME, _SYSTEM.format(soul=soul(), skill=skill, now=now_text()), msg, tools,
                       {"report": lambda a: (True, a)}, 2)
        report = out if "summary" in out else {"summary": out.get("text", "")}
        passed = not violations
        status = "pass" if passed and not ev["unknown_prices"] else ("budget_unconfirmed" if passed else "fail")
        return {"passed": passed, "status": status, "violations": violations, "evaluation": ev,
                "summary": report.get("summary", ""), "suggestions": report.get("suggestions") or [],
                "concerns": report.get("concerns") or []}
