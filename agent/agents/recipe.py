"""Recipe agent (食譜與餐點 Agent): owns the recipe book; answers recipe questions or drafts a meal plan.
Read-only. Its plan is never trusted as-is: the Checker recomputes everything."""
from __future__ import annotations

from pydantic import ValidationError

from ..config import SETTINGS
from ..models import MealPlan
from ..tools.registry import Registry, Tool, obj
from .base import Ctx, common_tools, inline_refs, now_text, run_loop, soul

_SYSTEM = """你是「食譜與餐點 Agent」（廚師），四個 Agent 之一。

{soul}

## 你的工作
- 你掌握食譜資料。回答食譜問題，或依庫存、期限、偏好、預算排出餐點草案。
- 排餐點時：第一步**同時**呼叫 load_skill("recipe-selection") 和 get_planning_context（一次拿齊資料），
  照 Skill 的優先順序與多樣性規則挑選，然後直接 submit_plan。不需要再逐一搜尋。
- 使用者有給預算，plan 的 budget 一定要填那個數字。
- 只能用 search_recipe 找得到的食譜名稱，不要自己編食譜。主食（白飯）也是一道食譜，配菜要配飯時記得加。
- 花費不用你算（檢查 Agent 會用程式算），但挑菜時要考慮成本等級。
- 排好用 submit_plan；單純回答問題用 answer。
- 現在時間：{now}
回覆一律用繁體中文。"""


class RecipeAgent:
    NAME = "食譜與餐點"

    def __init__(self, registry: Registry):
        self.registry = registry

    def run(self, ctx: Ctx, request: str) -> dict:
        reads = [self.registry.get(n) for n in
                 ["get_planning_context", "search_recipe", "get_recipe", "find_substitute"]]
        schema = inline_refs(MealPlan.model_json_schema())
        tools = reads + common_tools(ctx, self.NAME, ["recipe-selection"]) + [
            Tool("submit_plan", "提出餐點草案（之後由檢查 Agent 獨立檢查）。",
                 {"type": "object", "properties": {"plan": schema}, "required": ["plan"]}, "meta", lambda plan: {}),
            Tool("answer", "回答食譜相關問題（不排餐點時）。", obj({"text": {"type": "string"}}, ["text"]), "meta",
                 lambda text: {}),
        ]

        def submit(args: dict):
            try:
                plan = MealPlan.model_validate(args.get("plan", {}))
            except ValidationError as e:
                return False, {"ok": False, "error": "invalid_plan", "detail": str(e)[:600]}
            ctx.state["plan"] = plan
            return True, {"plan": plan}

        system = _SYSTEM.format(soul=soul(), now=now_text())
        return run_loop(ctx, self.NAME, system, request, tools,
                        {"submit_plan": submit, "answer": lambda a: (True, {"text": a.get("text", "")})},
                        SETTINGS.max_sub_steps + 2)
