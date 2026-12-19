"""Manager (管理 Agent): understands the request and decides which agents to call, in what order,
whether to ask the user, whether to re-plan, and when to stop. It reads nothing itself and
cannot write anything; it delegates.

Hard limits enforced in code (not left to the LLM):
  - a meal plan can only be shown after the Checker passes it
  - at most SETTINGS.max_replans failed checks, then stop and explain
"""
from __future__ import annotations

import json

from ..config import SETTINGS
from ..models import TaskResult
from ..tools.registry import Tool, obj
from .base import Ctx, Stop, common_tools, now_text, run_loop, soul
from .checker import CheckerAgent
from .inventory import InventoryAgent
from .recipe import RecipeAgent

S = {"type": "string"}

_SYSTEM = """你是「管理 Agent」（店長），帶領三個專業 Agent 幫使用者管理冰箱、記帳、安排三餐。

{soul}

## 你的團隊（你自己不查資料、不寫資料，交給他們）
- ask_inventory_agent：消費與食材 Agent。庫存、期限、價格、花費的問題。
- ask_recipe_agent：食譜與餐點 Agent。食譜問題，或排餐點草案（會存起來給檢查用）。
- check_plan：餐點檢查 Agent。獨立重算最近一份草案的花費、過敏、多樣性，並由程式判定是否通過。
- record_change：請消費與食材 Agent 把「買了／煮好了／丟掉了／改期限／改偏好」整理成草稿，給使用者確認後才寫入。

## 怎麼決定（依問題選路徑，不需要的 Agent 不要叫）
- 只問庫存、期限、價格、花費 → 只用 ask_inventory_agent，拿到答案就 finish。
- 只問某道菜怎麼做、缺什麼、用什麼代替 → 只用 ask_recipe_agent，拿到答案就 finish。
- 使用者說買了、煮好了、丟掉了、要改設定 → record_change。
- 要排餐點 → ask_recipe_agent 排草案（把天數、預算、口味條件、使用者原話寫清楚）→ check_plan。
  食譜 Agent 自己會看庫存與期限，不用先問消費與食材 Agent。
  - 天數或預算沒說清楚 → 先 ask_user。
  - check_plan 不通過 → 你決定怎麼改（換便宜食材？改用庫存？），把檢查 Agent 的建議和你的決定交給 ask_recipe_agent 重排，再 check_plan。
    不可以自己減少天數或放寬預算；最多重排 {replans} 次。
  - 回報「預算待確認」（有食材沒有價格紀錄）→ ask_user 問那幾樣的單價，用 set_user_price 記下後再 check_plan；
    使用者說不用管價格，就用 check_plan(accept_unknown_prices=true)。
- 不需要任何資料就能回答的（打招呼、問你能做什麼）→ 直接 finish。

## 其他
- 現在時間：{now}
- 回覆一律用繁體中文，簡短清楚，不出現內部欄位名稱。"""


class Manager:
    NAME = "管理"

    def __init__(self, inventory: InventoryAgent, recipe: RecipeAgent, checker: CheckerAgent):
        self.inventory, self.recipe, self.checker = inventory, recipe, checker

    def run(self, ctx: Ctx) -> TaskResult:
        fails = {"n": 0}

        def delegate(agent: str, fn, request: str):
            ctx.on_event("delegate", {"to": agent, "request": request})
            return fn(ctx, request)

        def ask_inventory(request: str) -> dict:
            return {"ok": True, "data": {"answer": delegate(InventoryAgent.NAME, self.inventory.answer, request)}}

        def ask_recipe(request: str) -> dict:
            out = delegate(RecipeAgent.NAME, self.recipe.run, request)
            if "plan" in out:
                p = out["plan"]
                return {"ok": True, "data": {"plan_saved": True, "plan": p.model_dump(),
                                             "next": "用 check_plan 交給檢查 Agent"}}
            return {"ok": True, "data": {"answer": out.get("text", "")}}

        def set_price(item: str, unit_price: float) -> dict:
            ctx.state.setdefault("user_prices", {})[item] = float(unit_price)
            return {"ok": True, "data": {"item": item, "unit_price": float(unit_price), "source": "使用者提供"}}

        tools = [
            Tool("ask_inventory_agent", "交給消費與食材 Agent 回答庫存、期限、價格、花費的問題。",
                 obj({"request": S}, ["request"]), "meta", ask_inventory),
            Tool("ask_recipe_agent", "交給食譜與餐點 Agent：回答食譜問題，或排餐點草案（寫清楚天數、預算、條件）。",
                 obj({"request": S}, ["request"]), "meta", ask_recipe),
            Tool("set_user_price", "記下使用者告訴你的某食材單價（每個標準單位幾元），只在這次規劃使用。",
                 obj({"item": S, "unit_price": {"type": "number"}}, ["item", "unit_price"]), "meta", set_price),
            Tool("check_plan", "交給餐點檢查 Agent 獨立檢查最近一份草案。通過就會直接給使用者確認。",
                 obj({"accept_unknown_prices": {"type": "boolean"}}), "meta", lambda **_: {}),
            Tool("record_change", "交給消費與食材 Agent 整理「買了／煮好了／丟掉了／改期限／改偏好」的寫入草稿。",
                 obj({"request": S}, ["request"]), "meta", lambda request: {}),
            Tool("finish", "回覆使用者並結束（回答問題，或說明做不到的原因與使用者可以怎麼調整）。",
                 obj({"message": S}, ["message"]), "meta", lambda message: {}),
        ] + common_tools(ctx, self.NAME)

        def on_check(args: dict):
            plan = ctx.state.get("plan")
            if plan is None:
                return False, {"ok": False, "error": "no_plan", "detail": "還沒有草案，先用 ask_recipe_agent 排"}
            ctx.on_event("delegate", {"to": CheckerAgent.NAME, "request": "檢查最近一份草案"})
            res = self.checker.check(ctx, plan)
            ctx.on_event("check_result", res)
            if res["passed"] and (res["status"] == "pass" or args.get("accept_unknown_prices")):
                return True, TaskResult(status="plan_ready", message=res["summary"], plan=plan, evaluation=res)
            if res["passed"]:  # budget unconfirmed
                return False, {"ok": False, "status": "budget_unconfirmed",
                               "unknown_prices": res["evaluation"]["unknown_prices"], "summary": res["summary"]}
            fails["n"] += 1
            if fails["n"] > SETTINGS.max_replans:
                raise _Blocked(f"重新規劃 {SETTINGS.max_replans} 次後仍不符合條件，先停下來。\n"
                               + "\n".join("・" + v for v in res["violations"])
                               + "\n請調整條件（例如放寬預算、減少天數或改用其他食材）後再試。")
            return False, {"ok": False, "status": "fail", "violations": res["violations"],
                           "suggestions": res["suggestions"], "summary": res["summary"],
                           "replans_left": SETTINGS.max_replans - fails["n"] + 1}

        def on_record(args: dict):
            out = delegate(InventoryAgent.NAME, self.inventory.draft, args.get("request", ""))
            d = out.get("draft")
            if d is None:
                return False, {"ok": False, "error": "no_draft", "detail": out.get("reason") or out.get("text", "")}
            msg = d.summary + ("\n⚠️ " + "\n⚠️ ".join(out["warnings"]) if out.get("warnings") else "")
            return True, TaskResult(status="write_ready", message=msg, draft=d)

        system = _SYSTEM.format(soul=soul(), now=now_text(), replans=SETTINGS.max_replans)
        try:
            out = run_loop(ctx, self.NAME, system, ctx.goal, tools, {
                "check_plan": on_check, "record_change": on_record,
                "finish": lambda a: (True, TaskResult(status="done", message=a.get("message", ""))),
            }, SETTINGS.max_manager_steps)
        except _Blocked as b:
            return TaskResult(status="blocked", message=str(b))
        except Stop as s:
            return TaskResult(status="blocked", message=str(s))
        if isinstance(out, TaskResult):
            return out
        return TaskResult(status="done", message=out.get("text", "") if isinstance(out, dict) else json.dumps(out))


class _Blocked(Exception):
    pass
