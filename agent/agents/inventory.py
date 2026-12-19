"""Inventory agent (消費與食材 Agent): the ONLY agent whose work leads to writes.

Two modes:
  answer(request) - read-only questions about stock, expiry, prices, spending
  draft(request)  - turn "I bought / cooked / threw away ..." into a WriteDraft.
                    Policy checks the draft; the user confirms; then Writer applies it and reads back.
"""
from __future__ import annotations

from pydantic import ValidationError

from .. import policy
from ..config import SETTINGS
from ..models import WriteDraft
from ..sheets import SheetsDB
from ..tools.registry import Registry, Tool, obj
from .base import Ctx, common_tools, inline_refs, now_text, run_loop, soul

_SYSTEM = """你是「消費與食材 Agent」（倉管），四個 Agent 之一。

{soul}

## 你的工作
- 你最了解冰箱和帳本：庫存、期限、購買價格、花費。
- 你是唯一負責資料寫入的 Agent，但你**不能直接寫**：你只能用 submit_draft 提出「要寫什麼」，
  由程式檢查規則、使用者按確認後，程式才會寫入並讀回確認。
- 金額、總和、平均一律用工具（程式計算），不要自己算。
- 需要換算單位、預估期限、判斷快過期時，先 load_skill("inventory-rules")。
- 現在時間：{now}

{mode}

回覆一律用繁體中文。"""

_ANSWER_MODE = """## 這次的任務：回答問題（只讀）
查完用 answer 回覆，內容簡短、只講使用者問的事，數字要來自工具結果。"""

_DRAFT_MODE = """## 這次的任務：整理成寫入草稿
1. load_skill("inventory-rules")。
2. 每個品項用 normalize_unit 換成標準單位，並取得預估期限。
3. 品項、數量或金額不清楚 → 先用 ask_user 問，不要猜。
4. 用 submit_draft 提出草稿：
   - 買東西（kind=purchase）：每個品項一個 add_expense（金額＝該品項總價）＋一個 add_stock（附期限與期限來源）。
   - 煮完（kind=cooked）：用 get_recipe 查用量，每個非調味料食材一個 use_stock；使用者說了實際用量就用他的。
   - 丟掉（kind=discard）：discard。
   - 改期限（kind=adjust）：set_expiry，期限來源＝使用者確認。
   - 改過敏／不吃／喜歡／份量（kind=preference）：set_preference，value 是完整的新內容（含原本的，用逗號分隔）。
5. submit_draft 被退回時，照退回原因修正再送。"""


class InventoryAgent:
    NAME = "消費與食材"

    def __init__(self, registry: Registry, db: SheetsDB):
        self.registry, self.db = registry, db

    def _reads(self, names: list[str]) -> list[Tool]:
        return [self.registry.get(n) for n in names if self.registry.get(n)]

    def answer(self, ctx: Ctx, request: str) -> str:
        tools = self._reads(["get_inventory", "check_expiration", "get_price_history", "get_spending", "get_preferences"]) \
            + common_tools(ctx, self.NAME, ["inventory-rules"], can_ask=False) \
            + [Tool("answer", "回覆結果。", obj({"text": {"type": "string"}}, ["text"]), "meta", lambda text: {})]
        system = _SYSTEM.format(soul=soul(), now=now_text(), mode=_ANSWER_MODE)
        out = run_loop(ctx, self.NAME, system, request, tools,
                       {"answer": lambda a: (True, {"text": a.get("text", "")})}, SETTINGS.max_sub_steps)
        return out["text"]

    def draft(self, ctx: Ctx, request: str) -> dict:
        schema = inline_refs(WriteDraft.model_json_schema())
        tools = self._reads(["get_inventory", "get_preferences", "get_recipe", "normalize_unit", "get_price_history"]) \
            + common_tools(ctx, self.NAME, ["inventory-rules"]) \
            + [Tool("submit_draft", "提出寫入草稿（送程式檢查，再給使用者確認）。",
                    {"type": "object", "properties": {"draft": schema}, "required": ["draft"]}, "meta", lambda draft: {}),
               Tool("cannot_do", "無法整理成草稿（例如使用者不想記了）時說明原因。",
                    obj({"reason": {"type": "string"}}, ["reason"]), "meta", lambda reason: {})]

        def submit(args: dict):
            try:
                d = WriteDraft.model_validate(args.get("draft", {}))
            except ValidationError as e:
                return False, {"ok": False, "error": "invalid_draft", "detail": str(e)[:600]}
            res = policy.check_write(self.db, d)
            if res["violations"]:
                ctx.on_event("policy_reject", {"agent": self.NAME, "violations": res["violations"]})
                return False, {"ok": False, "error": "policy_violation", "violations": res["violations"]}
            return True, {"draft": d, "warnings": res["warnings"]}

        system = _SYSTEM.format(soul=soul(), now=now_text(), mode=_DRAFT_MODE)
        return run_loop(ctx, self.NAME, system, request, tools,
                        {"submit_draft": submit, "cannot_do": lambda a: (True, {"draft": None, "reason": a.get("reason", "")})},
                        SETTINGS.max_sub_steps + 4)
