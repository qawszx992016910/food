"""Wiring: Sheets, tools, the four agents, and one entry point used by both the CLI and Discord."""
from __future__ import annotations

from dataclasses import dataclass

from .agents.base import AskFn, Ctx, EventFn
from .agents.checker import CheckerAgent
from .agents.inventory import InventoryAgent
from .agents.manager import Manager
from .agents.recipe import RecipeAgent
from .config import SETTINGS
from .llm import LLM
from .models import TaskResult
from .sheets import SheetsDB
from .skills import Skills
from .store import Store
from .tools.kitchen_tools import KitchenTools, Writer
from .tools.registry import Registry


@dataclass
class App:
    db: SheetsDB
    store: Store
    skills: Skills
    registry: Registry
    writer: Writer
    manager: Manager

    def new_llm(self) -> LLM:
        return LLM(SETTINGS.gemini_api_key, list(SETTINGS.gemini_models), SETTINGS.max_llm_calls_per_task,
                   SETTINGS.quota_path)

    def run_task(self, goal: str, on_event: EventFn, ask: AskFn) -> tuple[int, TaskResult, LLM]:
        task_id = self.store.new_task(goal)
        llm = self.new_llm()
        ctx = Ctx(task_id, llm, self.store, self.skills, on_event, ask, goal)
        on_event("task_start", {"task_id": task_id, "goal": goal})
        result = self.manager.run(ctx)
        result.llm_calls = llm.calls
        result.steps = len(self.store.steps(task_id))
        self.store.finish_task(task_id, result.status, result.model_dump())
        on_event("task_end", {"task_id": task_id, "status": result.status, "llm_calls": llm.calls,
                              "models": llm.used_models})
        return task_id, result, llm


def build_app() -> App:
    db = SheetsDB(str(SETTINGS.service_account_file), SETTINGS.sheet_id)
    reg = Registry()
    KitchenTools(db).register(reg)
    store = Store(SETTINGS.db_path)
    skills = Skills(SETTINGS.skills_dir)
    manager = Manager(InventoryAgent(reg, db), RecipeAgent(reg), CheckerAgent(db))
    return App(db, store, skills, reg, Writer(db), manager)
