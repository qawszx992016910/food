"""Tools on top of Google Sheets.

Read tools are shared (each agent gets only the ones it needs).
Writes are NOT tools the LLM can call: the Inventory agent only drafts a WriteDraft;
after Policy + the user's confirmation, `Writer.execute` applies it and reads every row back.
"""
from __future__ import annotations

import datetime as dt
import time
from typing import Any

from .. import kitchen as k
from ..models import WriteDraft
from ..sheets import SheetsDB
from .registry import Registry, Tool, obj

S = {"type": "string"}
N = {"type": "number"}


def ok(data: Any) -> dict:
    return {"ok": True, "data": data}


class KitchenTools:
    def __init__(self, db: SheetsDB):
        self.db = db

    def _stock(self) -> dict[str, dict]:
        return {it["item"]: it for it in k.inventory(self.db)}

    # ── reads ──
    def get_inventory(self) -> dict:
        return ok({"today": k.today().isoformat(), "items": k.inventory(self.db),
                   "note": "期限來源為「預估」的是參考值，不代表食物一定還能吃"})

    def check_expiration(self) -> dict:
        return ok({"today": k.today().isoformat(), **k.expiring(self.db)})

    def get_preferences(self) -> dict:
        return ok(k.preferences(self.db))

    def get_price_history(self, item: str) -> dict:
        return ok(k.price_history(self.db, item))

    def get_spending(self, start: str, end: str) -> dict:
        try:
            dt.date.fromisoformat(start), dt.date.fromisoformat(end)
        except ValueError:
            return {"ok": False, "error": "bad_date", "detail": "日期格式要 YYYY-MM-DD"}
        return ok(k.spending(self.db, start, end))

    def normalize_unit(self, item: str, qty: float, unit: str) -> dict:
        r = k.normalize(item, float(qty), unit)
        days = k.shelf_life_days(r["item"])
        r["suggested_expiry"] = (k.today() + dt.timedelta(days=days)).isoformat() if days else None
        r["expiry_source"] = "預估" if days else "未知"
        return ok(r)

    def search_recipe(self, keyword: str = "", ingredient: str = "", taste: str = "", protein: str = "",
                      max_minutes: float = 0, max_cost_level: str = "") -> dict:
        stock = self._stock()
        staples = k.pantry()
        levels = {"低": 1, "中": 2, "高": 3}
        prefs = k.preferences(self.db)
        banned = set(prefs["allergies"]) | set(prefs["dislikes"])
        out = []
        for r in k.recipes(self.db):
            if keyword and keyword not in r["name"]:
                continue
            if ingredient and not any(ingredient in i["item"] for i in r["ingredients"]):
                continue
            if taste and taste not in r["taste"]:
                continue
            if protein and protein != r["protein"]:
                continue
            if max_minutes and r["minutes"] > max_minutes:
                continue
            if max_cost_level and levels.get(r["cost_level"], 9) > levels.get(max_cost_level, 9):
                continue
            missing = []
            for i in r["ingredients"]:
                if i["item"] in staples:
                    continue
                have = stock.get(i["item"])
                if not have or have["unit"] != i["unit"] or have["qty"] < i["qty"]:
                    missing.append(i["item"])
            out.append({"name": r["name"], "ingredients": "；".join(f"{i['item']} {i['qty']:g}{i['unit']}" for i in r["ingredients"]),
                        "minutes": r["minutes"], "cost_level": r["cost_level"], "taste": r["taste"],
                        "protein": r["protein"] or "無", "missing_from_stock": missing,
                        "contains_banned": [i["item"] for i in r["ingredients"] if any(b in i["item"] for b in banned)]})
        out.sort(key=lambda x: (len(x["contains_banned"]) > 0, len(x["missing_from_stock"]), x["minutes"]))
        return ok({"count": len(out), "recipes": out[:25]})

    def get_planning_context(self) -> dict:
        """Everything needed to draft a meal plan in ONE call (saves LLM calls)."""
        all_r = k.recipes(self.db)
        return ok({"today": k.today().isoformat(), "inventory": k.inventory(self.db), "expiring": k.expiring(self.db),
                   "preferences": k.preferences(self.db),
                   "recipes": [{"name": r["name"], "minutes": r["minutes"], "cost_level": r["cost_level"],
                                "taste": r["taste"], "protein": r["protein"] or "無",
                                "ingredients": "；".join(f"{i['item']} {i['qty']:g}{i['unit']}" for i in r["ingredients"])}
                               for r in all_r]})

    def get_recipe(self, name: str) -> dict:
        for r in k.recipes(self.db):
            if r["name"] == name:
                return ok(r)
        return {"ok": False, "error": "recipe_not_found", "detail": name}

    def find_substitute(self, item: str) -> dict:
        return ok({"item": item, "in_stock": [f"{i['item']} {i['qty']:g}{i['unit']}" for i in k.inventory(self.db)],
                   "pantry": sorted(k.pantry()),
                   "note": "只建議做法相近、手邊有的替代；口味會明顯不同時要說"})

    def register(self, reg: Registry) -> None:
        add = lambda name, desc, params, fn: reg.add(Tool(name, desc, params, "read", fn))  # noqa: E731
        add("get_inventory", "查冰箱庫存：食材、數量、單位、期限、期限來源、剩幾天。", obj(), self.get_inventory)
        add("check_expiration", "列出快過期（依 Skill 門檻）、已過紀錄期限、沒有期限的食材。", obj(), self.check_expiration)
        add("get_preferences", "使用者的過敏、不吃、喜歡、份量人數。", obj(), self.get_preferences)
        add("get_price_history", "某食材最近幾次的購買價格與平均單價；沒有紀錄會說「沒有購買紀錄」。",
            obj({"item": S}, ["item"]), self.get_price_history)
        add("get_spending", "某段期間（YYYY-MM-DD 到 YYYY-MM-DD，含頭尾）的花費總額與各品項金額，由程式計算。",
            obj({"start": S, "end": S}, ["start", "end"]), self.get_spending)
        add("normalize_unit", "把口語數量換成標準單位（例：雞蛋 1 盒 → 10 顆），並給出預估期限。記帳前每個品項都要用。",
            obj({"item": S, "qty": N, "unit": S}, ["item", "qty", "unit"]), self.normalize_unit)
        add("search_recipe", "搜尋食譜。可用關鍵字、食材、口味（清淡／重口味／湯品／下飯…）、主要蛋白質、最長時間、最高成本等級（低／中／高）篩選；"
            "回傳每道菜缺哪些庫存、是否含過敏或不吃的食材。全部參數都可省略。",
            obj({"keyword": S, "ingredient": S, "taste": S, "protein": S, "max_minutes": N, "max_cost_level": S}),
            self.search_recipe)
        add("get_planning_context", "排餐點用：一次取得庫存、快過期、偏好、全部食譜（含食材用量、成本等級、主要蛋白質）。排餐點時先用這個。",
            obj(), self.get_planning_context)
        add("get_recipe", "某道食譜的完整食材用量與步驟。", obj({"name": S}, ["name"]), self.get_recipe)
        add("find_substitute", "找替代食材時用：回傳目前庫存與基本調味料，讓你從手邊的東西建議替代。",
            obj({"item": S}, ["item"]), self.find_substitute)


class Writer:
    """Applies a confirmed WriteDraft to Sheets, then reads the rows back to verify."""

    def __init__(self, db: SheetsDB):
        self.db = db

    def execute(self, draft: WriteDraft, source: str = "打字") -> dict:
        now = dt.datetime.now()
        today = now.date().isoformat()
        stamp = now.strftime("%Y-%m-%d %H:%M")
        stock = {r["食材"]: r for r in self.db.fresh("庫存")}
        expected: dict[str, float] = {}
        new_stock: dict[str, dict] = {}
        expense_ids: list[str] = []
        expense_rows: list[dict] = []
        pref_updates: dict[str, str] = {}
        done: list[str] = []
        base_id = now.strftime("E%y%m%d%H%M%S")

        def cur_qty(item: str) -> float:
            if item in expected:
                return expected[item]
            if item in new_stock:
                return k.num(new_stock[item]["數量"])
            return k.num(stock[item]["數量"]) if item in stock else 0.0

        for i, op in enumerate(draft.ops):
            if op.op == "add_expense":
                rid = f"{base_id}-{i + 1}"
                expense_ids.append(rid)
                expense_rows.append({"紀錄編號": rid, "日期": today, "店家": op.store or "", "品項": op.item,
                                     "數量": op.qty, "單位": op.unit or "", "金額": op.amount, "來源": source})
                done.append(f"記帳：{op.item} {op.qty:g}{op.unit or ''} {op.amount:g} 元")
            elif op.op == "add_stock":
                q = cur_qty(op.item) + (op.qty or 0)
                if op.item in stock:
                    expected[op.item] = q
                    row = stock[op.item]
                    if op.expiry and (not row["期限"] or k.days_left(row["期限"]) is None or k.days_left(row["期限"]) < 0
                                      or k.num(row["數量"]) <= 0):
                        row["期限"], row["期限來源"] = op.expiry, op.expiry_source or "預估"
                    row["數量"], row["更新時間"] = q, stamp
                else:
                    new_stock[op.item] = {"食材": op.item, "數量": q, "單位": op.unit or "", "期限": op.expiry or "",
                                          "期限來源": op.expiry_source or ("預估" if op.expiry else "未知"), "更新時間": stamp}
                done.append(f"入庫：{op.item} +{op.qty:g}{op.unit or ''}（期限 {op.expiry or '未知'}）")
            elif op.op in ("use_stock", "discard"):
                if op.item not in stock:
                    continue  # Policy already rejects using stock that does not exist
                q = round(cur_qty(op.item) - (op.qty or 0), 4)
                expected[op.item] = q
                stock[op.item]["數量"], stock[op.item]["更新時間"] = q, stamp
                done.append(f"{'丟棄' if op.op == 'discard' else '使用'}：{op.item} -{op.qty:g}{op.unit or ''}，剩 {q:g}")
            elif op.op == "set_expiry":
                if op.item in stock:
                    stock[op.item]["期限"], stock[op.item]["期限來源"] = op.expiry or "", op.expiry_source or "使用者確認"
                    stock[op.item]["更新時間"] = stamp
                    expected.setdefault(op.item, k.num(stock[op.item]["數量"]))
                    done.append(f"期限：{op.item} → {op.expiry}")
            elif op.op == "set_preference":
                pref_updates[op.item] = op.value or ""
                done.append(f"偏好：{op.item} → {op.value or '（清空）'}")

        # apply
        for item in expected:
            if item in stock:
                self.db.update_row("庫存", stock[item]["_row"], stock[item])
        if new_stock:
            self.db.append("庫存", list(new_stock.values()))
        if expense_rows:
            self.db.append("消費紀錄", expense_rows)
            self.db.append("匯入紀錄", [{"紀錄編號": base_id, "時間": stamp,
                                         "品項摘要": "、".join(r["品項"] for r in expense_rows),
                                         "總金額": sum(k.num(r["金額"]) for r in expense_rows), "來源": source}])
        if pref_updates:
            prefs = {r["項目"]: r for r in self.db.fresh("偏好")}
            for key, val in pref_updates.items():
                if key in prefs:
                    self.db.update_row("偏好", prefs[key]["_row"], {"項目": key, "內容": val})
                else:
                    self.db.append("偏好", [{"項目": key, "內容": val}])

        # read back
        time.sleep(0.5)
        problems = []
        back = {r["食材"]: r for r in self.db.fresh("庫存")}
        for item, q in {**expected, **{i: k.num(r["數量"]) for i, r in new_stock.items()}}.items():
            got = k.num(back[item]["數量"]) if item in back else None
            if got is None or abs(got - q) > 1e-6:
                problems.append(f"庫存「{item}」預期 {q:g}，讀回 {got}")
        if expense_ids:
            have = {r["紀錄編號"] for r in self.db.fresh("消費紀錄")}
            problems += [f"消費紀錄 {rid} 讀回找不到" for rid in expense_ids if rid not in have]
        if pref_updates:
            back_p = {r["項目"]: r["內容"] for r in self.db.fresh("偏好")}
            problems += [f"偏好「{key}」讀回不一致" for key, val in pref_updates.items() if back_p.get(key) != val]
        return {"ok": not problems, "done": done, "verified": not problems, "problems": problems}

    def save_shopping(self, task_id: int, evaluation: dict) -> dict:
        stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
        rows = [{"建立時間": stamp, "任務編號": task_id, "食材": s["item"], "數量": s["buy"], "單位": s["unit"],
                 "預估價格": "" if s.get("cost") is None else s["cost"], "價格來源": s.get("price_source", "")}
                for s in evaluation.get("shopping", [])]
        if not rows:
            return {"ok": True, "done": ["不需要另外採購"], "verified": True, "problems": []}
        self.db.append("採購清單", rows)
        time.sleep(0.5)
        back = [r for r in self.db.fresh("採購清單") if r["任務編號"] == str(task_id)]
        ok_ = len(back) == len(rows)
        return {"ok": ok_, "done": [f"採購清單寫入 {len(rows)} 項"], "verified": ok_,
                "problems": [] if ok_ else [f"預期 {len(rows)} 項，讀回 {len(back)} 項"]}
