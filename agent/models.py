"""Structured outputs passed between agents (validated with Pydantic)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class Meal(BaseModel):
    day: int = Field(ge=1, le=14, description="第幾天（1 起算）")
    recipe: str = Field(description="食譜名稱，必須是 search_recipe 找得到的名稱")
    servings: int = Field(default=1, ge=1, le=10, description="份數")
    reason: str = Field(description="為什麼選這道（例：番茄 2 天內到期先用）")


class MealPlan(BaseModel):
    days: int = Field(ge=1, le=14)
    budget: float | None = Field(default=None, description="這次額外採購的預算（元）；使用者沒說就是 null")
    meals: list[Meal] = Field(description="每天可以有多道（例：番茄炒蛋＋白飯）")
    summary: str = Field(description="一兩句話說明這份計畫的想法")


class WriteOp(BaseModel):
    op: Literal["add_stock", "use_stock", "discard", "set_expiry", "add_expense", "set_preference"]
    item: str = Field(description="食材名稱；set_preference 時是偏好項目：過敏／不吃／喜歡／份量人數")
    qty: float | None = Field(default=None, description="數量（標準單位）；add_expense、add_stock、use_stock、discard 必填")
    unit: str | None = Field(default=None, description="標準單位（見 inventory-rules 的 units 表）")
    amount: float | None = Field(default=None, description="add_expense：這個品項的總金額（元）")
    store: str | None = Field(default=None, description="add_expense：店家，可空")
    expiry: str | None = Field(default=None, description="期限 YYYY-MM-DD；add_stock、set_expiry 用")
    expiry_source: Literal["預估", "使用者確認", "未知"] | None = None
    value: str | None = Field(default=None, description="set_preference：新的內容（逗號分隔）")
    note: str | None = None


class WriteDraft(BaseModel):
    kind: Literal["purchase", "cooked", "discard", "adjust", "preference"]
    ops: list[WriteOp]
    summary: str = Field(description="給使用者看的一句話預覽")
    questions: list[str] = Field(default_factory=list, description="還不確定、需要使用者確認的地方")


class TaskResult(BaseModel):
    status: Literal["done", "blocked", "plan_ready", "write_ready"]
    message: str
    plan: MealPlan | None = None
    evaluation: dict | None = None
    draft: WriteDraft | None = None
    steps: int = 0
    llm_calls: int = 0
