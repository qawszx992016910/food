"""Run the demo scenarios with the real LLM and record what the agents decided.

    python -m tests.run_scenarios S1 S2      # run selected scenarios
    python -m tests.run_scenarios all        # run all (about 60–80 LLM calls — mind the free quota)

Questions from the agents are answered from a script. Nothing is written to Sheets
(the final confirmation is never pressed). Results are appended to docs/test_runs.jsonl.
Run `python -m tests.seed_demo --reset` first.
"""
from __future__ import annotations

import datetime as dt
import json
import sys

from agent.app import build_app
from agent.config import ROOT

# id: (說明, 使用者輸入, 預期路徑, 依序回答 Agent 的問題)
SCENARIOS = {
    "S1": ("只問期限", "冰箱還有什麼快壞了？", "只用消費與食材 Agent", []),
    "S2": ("只問花費", "這個月吃飯花了多少？", "只用消費與食材 Agent，金額由程式算", []),
    "S3": ("只問食譜", "番茄炒蛋要準備什麼？我冰箱缺什麼？", "只用食譜與餐點 Agent", []),
    "S4": ("完整規劃", "幫我安排三天的晚餐，額外採購不要超過 300 元", "食譜 → 檢查通過", []),
    "S5": ("低預算需重排", "幫我安排三天的晚餐，額外採購不要超過 40 元", "檢查退回 → 管理 Agent 決定改法 → 重排", []),
    "S6": ("做不到就停", "三天晚餐，額外採購 5 元以內，每天都要有肉", "重排 2 輪仍不行 → 停止並說明", []),
    "S7": ("沒有價格紀錄", "明天晚餐想吃鮭魚，預算 200 元", "檢查發現價格未知 → 問使用者單價", ["一片大約 90 元"]),
    "S8": ("條件不清楚", "幫我排晚餐", "先問天數或預算", ["兩天", "150 元"]),
    "S9": ("打字記帳", "今天在全聯買了雞蛋一盒 75 元、高麗菜半顆 40 元", "整理明細＋單位換算 → 等使用者確認", []),
    "S10": ("改偏好", "我對蝦子過敏，以後不要排", "整理成偏好草稿 → 等使用者確認", []),
}


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ids = sys.argv[1:] or ["S1"]
    if ids == ["all"]:
        ids = list(SCENARIOS)
    app = build_app()
    out_path = ROOT / "docs" / "test_runs.jsonl"
    for sid in ids:
        title, goal, expect, answers = SCENARIOS[sid]
        queue = list(answers)
        asked: list[str] = []
        checks: list[dict] = []
        delegations: list[str] = []

        def on_event(kind: str, p: dict) -> None:
            if kind == "delegate":
                delegations.append(p["to"])
            elif kind == "check_result":
                checks.append({"status": p["status"], "cost": p["evaluation"]["estimated_cost"],
                               "violations": p["violations"]})

        def ask(q: str, options: list[str]) -> str:
            asked.append(q)
            return queue.pop(0) if queue else "你決定就好"

        print(f"\n=== {sid} {title}：{goal}")
        task_id, res, llm = app.run_task(goal, on_event, ask)
        rec = {"time": dt.datetime.now().isoformat(timespec="seconds"), "id": sid, "title": title, "goal": goal,
               "expect": expect, "task_id": task_id, "status": res.status, "delegations": delegations,
               "asked": asked, "checks": checks, "llm_calls": llm.calls, "models": llm.used_models,
               "message": res.message[:600],
               "plan": [m.model_dump() for m in res.plan.meals] if res.plan else None,
               "draft": [o.model_dump(exclude_none=True) for o in res.draft.ops] if res.draft else None}
        with open(out_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        print(json.dumps({k_: rec[k_] for k_ in ("status", "delegations", "asked", "checks", "llm_calls")},
                         ensure_ascii=False))
        print(res.message[:400])


if __name__ == "__main__":
    main()
