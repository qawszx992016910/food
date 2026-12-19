"""Terminal entry (testing). Questions are answered with input(); confirmations too.

    python -m agent.cli "冰箱還有什麼快壞了？"
"""
from __future__ import annotations

import json
import sys

from .app import build_app


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    goal = " ".join(sys.argv[1:]) or input("要做什麼？ ")
    app = build_app()

    def on_event(kind: str, p: dict) -> None:
        if kind == "delegate":
            print(f"  ➜ 交給【{p['to']}】：{p['request'][:80]}")
        elif kind == "tool_call" and p["name"] not in ("finish", "answer", "report"):
            print(f"    [{p['agent']}] {p['name']}({json.dumps(p['args'], ensure_ascii=False)[:100]})")
        elif kind == "skill":
            print(f"    [{p['agent']}] 📘 載入 Skill：{p['name']}")
        elif kind == "policy_reject":
            print("    🛡 Policy 退回：" + "；".join(p["violations"]))
        elif kind == "check_result":
            ev = p["evaluation"]
            print(f"  🔍 檢查：{p['status']}｜預估 {ev['estimated_cost']} 元（含緩衝 {ev['estimated_cost_with_buffer']}）"
                  f"｜預算 {ev['budget']}｜違規 {len(p['violations'])}")
        elif kind == "task_end":
            print(f"  （LLM 呼叫 {p['llm_calls']} 次，模型 {p['models']}）")

    def ask(q: str, options: list[str]) -> str:
        print(f"\n❓ {q}" + (f"  選項：{' / '.join(options)}" if options else ""))
        return input("> ")

    task_id, res, _ = app.run_task(goal, on_event, ask)
    print(f"\n=== {res.status} ===\n{res.message}")
    if res.status == "plan_ready" and res.plan:
        for m in res.plan.meals:
            print(f"  第{m.day}天 {m.recipe} ×{m.servings}：{m.reason}")
        for s in res.evaluation["evaluation"]["shopping"]:
            print(f"  🛒 {s['item']} {s['buy']:g}{s['unit']}  {s.get('cost', '?')} 元（{s['price_source']}）")
        if input("\n確認並寫入採購清單？(y/n) ").lower().startswith("y"):
            print(app.writer.save_shopping(task_id, res.evaluation["evaluation"]))
    elif res.status == "write_ready" and res.draft:
        for op in res.draft.ops:
            print("  ", op.model_dump(exclude_none=True))
        if input("\n確認寫入？(y/n) ").lower().startswith("y"):
            print(app.writer.execute(res.draft))


if __name__ == "__main__":
    main()
