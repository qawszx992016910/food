"""Kitchen logic in plain Python: units, inventory, prices, spending, plan evaluation.

The LLM never does arithmetic. Every quantity, price and total the agents report comes from here.
Tables (units, shelf life, pantry, thresholds) are read from the Skill files on every call,
so editing a Skill changes behaviour without touching code.
"""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from typing import Any

from .config import SETTINGS
from .sheets import SheetsDB

_BLOCK = re.compile(r"```(\w+)\s*\n(.*?)```", re.S)


# ── skill tables ──
def skill_block(skill: str, block: str) -> list[str]:
    path: Path = SETTINGS.skills_dir / f"{skill}.md"
    for name, body in _BLOCK.findall(path.read_text(encoding="utf-8")):
        if name == block:
            return [ln.split("#", 1)[0].strip() for ln in body.splitlines() if ln.split("#", 1)[0].strip()]
    return []


def kv_block(skill: str, block: str) -> dict[str, str]:
    out = {}
    for ln in skill_block(skill, block):
        if ":" in ln:
            k, v = ln.split(":", 1)
            out[k.strip()] = v.strip()
    return out


def num_block(skill: str, block: str) -> dict[str, float]:
    return {k: float(v) for k, v in kv_block(skill, block).items()}


def unit_table() -> dict[str, tuple[str, dict[str, float]]]:
    out = {}
    for item, spec in kv_block("inventory-rules", "units").items():
        base, _, aliases = spec.partition("|")
        conv = {}
        for a in aliases.split(","):
            if "=" in a:
                u, f = a.split("=", 1)
                conv[u.strip()] = float(f)
        out[item] = (base.strip(), conv)
    return out


def pantry() -> set[str]:
    lines = skill_block("inventory-rules", "pantry")
    return {x.strip() for ln in lines for x in ln.split(",") if x.strip()}


def shelf_life_days(item: str) -> int | None:
    v = kv_block("inventory-rules", "shelf_life").get(item)
    return int(float(v)) if v else None


def normalize(item: str, qty: float, unit: str) -> dict[str, Any]:
    """Convert to the standard unit from the Skill table. Unknown items are kept as given."""
    table = unit_table()
    if item not in table:
        return {"item": item, "qty": qty, "unit": unit, "known": False}
    base, conv = table[item]
    if unit == base:
        return {"item": item, "qty": qty, "unit": base, "known": True}
    if unit in conv:
        return {"item": item, "qty": round(qty * conv[unit], 2), "unit": base, "known": True,
                "converted_from": f"{qty:g} {unit}"}
    if unit == "公斤" and base == "公克":
        return {"item": item, "qty": qty * 1000, "unit": base, "known": True, "converted_from": f"{qty:g} 公斤"}
    return {"item": item, "qty": qty, "unit": unit, "known": True, "unit_mismatch": f"標準單位是「{base}」"}


# ── parsing helpers ──
def num(v: Any) -> float:
    try:
        return float(str(v).replace(",", "").strip() or 0)
    except ValueError:
        return 0.0


def parse_ingredients(text: str) -> list[dict[str, Any]]:
    """'番茄 2 顆; 雞蛋 3 顆' -> [{'item': '番茄', 'qty': 2, 'unit': '顆'}, ...]"""
    out = []
    for part in re.split(r"[;；、\n]", text or ""):
        part = part.strip()
        if not part:
            continue
        m = re.match(r"^(.+?)\s+([\d.]+)\s*(\S+)$", part)
        if m:
            out.append({"item": m.group(1).strip(), "qty": float(m.group(2)), "unit": m.group(3)})
        else:
            out.append({"item": part, "qty": 0.0, "unit": ""})
    return out


def today() -> dt.date:
    return dt.date.today()


def days_left(expiry: str) -> int | None:
    try:
        return (dt.date.fromisoformat(expiry.strip()) - today()).days
    except ValueError:
        return None


# ── reads ──
def inventory(db: SheetsDB) -> list[dict[str, Any]]:
    out = []
    for r in db.rows("庫存"):
        q = num(r["數量"])
        if q <= 0:
            continue
        out.append({"item": r["食材"], "qty": q, "unit": r["單位"], "expiry": r["期限"] or "未知",
                    "expiry_source": r["期限來源"] or ("未知" if not r["期限"] else ""),
                    "days_left": days_left(r["期限"]) if r["期限"] else None})
    return out


def expiring(db: SheetsDB) -> dict[str, Any]:
    limit = int(num_block("inventory-rules", "thresholds").get("expiring_days", 2))
    soon, expired, unknown = [], [], []
    for it in inventory(db):
        d = it["days_left"]
        if d is None:
            unknown.append(it["item"])
        elif d < 0:
            expired.append({**it, "note": f"紀錄上已超過期限 {-d} 天，請自行確認狀態"})
        elif d <= limit:
            soon.append(it)
    soon.sort(key=lambda x: x["days_left"])
    return {"expiring_within_days": limit, "soon": soon, "past_date": expired, "no_date": unknown}


def preferences(db: SheetsDB) -> dict[str, Any]:
    p = {r["項目"]: r["內容"] for r in db.rows("偏好")}
    split = lambda s: [x.strip() for x in re.split(r"[,，、]", s or "") if x.strip()]  # noqa: E731
    return {"allergies": split(p.get("過敏")), "dislikes": split(p.get("不吃")),
            "likes": split(p.get("喜歡")), "servings": int(num(p.get("份量人數")) or 1)}


def price_history(db: SheetsDB, item: str, unit: str | None = None) -> dict[str, Any]:
    n = int(num_block("plan-check", "pricing").get("recent_purchases", 3))
    rows = [r for r in db.rows("消費紀錄") if r["品項"] == item and num(r["數量"]) > 0
            and (unit is None or r["單位"] == unit)]
    rows.sort(key=lambda r: r["日期"], reverse=True)
    recent = rows[:n]
    if not recent:
        return {"item": item, "unit_price": None, "source": "沒有購買紀錄"}
    prices = [num(r["金額"]) / num(r["數量"]) for r in recent]
    return {"item": item, "unit": recent[0]["單位"], "unit_price": round(sum(prices) / len(prices), 2),
            "source": f"最近 {len(recent)} 次購買平均",
            "purchases": [{"date": r["日期"], "qty": num(r["數量"]), "unit": r["單位"], "amount": num(r["金額"])}
                          for r in recent]}


def spending(db: SheetsDB, start: str, end: str) -> dict[str, Any]:
    rows = [r for r in db.rows("消費紀錄") if start <= r["日期"] <= end]
    by_item: dict[str, float] = {}
    for r in rows:
        by_item[r["品項"]] = by_item.get(r["品項"], 0) + num(r["金額"])
    top = sorted(by_item.items(), key=lambda kv: -kv[1])
    return {"start": start, "end": end, "total": round(sum(by_item.values()), 2), "records": len(rows),
            "by_item": [{"item": k, "amount": round(v, 2)} for k, v in top]}


def recipes(db: SheetsDB) -> list[dict[str, Any]]:
    out = []
    for r in db.rows("食譜"):
        out.append({"name": r["名稱"], "ingredients": parse_ingredients(r["食材"]),
                    "minutes": int(num(r["時間分鐘"])), "cost_level": r["成本等級"], "taste": r["口味"],
                    "protein": r["主要蛋白質"], "steps": r["步驟"]})
    return out


# ── plan evaluation (used by the Checker; never trusts the Recipe agent's numbers) ──
def evaluate_plan(db: SheetsDB, meals: list[dict[str, Any]], budget: float | None,
                  user_prices: dict[str, float] | None = None) -> dict[str, Any]:
    """user_prices: unit prices the user told us during this task (used only when there is no history)."""
    user_prices = user_prices or {}
    book = {r["name"]: r for r in recipes(db)}
    prefs = preferences(db)
    banned = set(prefs["allergies"]) | set(prefs["dislikes"])
    staples = pantry()
    stock = {it["item"]: it for it in inventory(db)}
    exp = expiring(db)
    expiring_items = {it["item"] for it in exp["soon"]}

    unknown_recipes, banned_hits = [], []
    need: dict[tuple[str, str], float] = {}
    proteins: list[tuple[int, str]] = []
    dishes: list[tuple[int, str]] = []
    for m in meals:
        name, day = m.get("recipe", ""), int(m.get("day", 0))
        servings = max(1, int(m.get("servings", prefs["servings"]) or 1))
        r = book.get(name)
        if r is None:
            unknown_recipes.append(name)
            continue
        if "主食" not in r["taste"]:  # staples (白飯) are exempt from the no-repeat rule
            dishes.append((day, name))
        proteins.append((day, r["protein"]))
        for ing in r["ingredients"]:
            if any(b and b in ing["item"] for b in banned):
                banned_hits.append({"day": day, "recipe": name, "item": ing["item"]})
            if ing["item"] in staples:
                continue
            key = (ing["item"], ing["unit"])
            need[key] = need.get(key, 0) + ing["qty"] * servings

    pricing = num_block("plan-check", "pricing")
    buffer = pricing.get("budget_buffer", 0.1)
    missing, unknown_prices, used_expiring = [], [], []
    total = 0.0
    for (item, unit), qty in need.items():
        have = stock.get(item)
        have_qty = have["qty"] if have and have["unit"] == unit else 0.0
        if item in expiring_items:
            used_expiring.append(item)
        short = round(qty - have_qty, 2)
        if short <= 0:
            continue
        ph = price_history(db, item, unit)
        row = {"item": item, "unit": unit, "need": qty, "have": have_qty, "buy": short}
        if have and have["unit"] != unit:
            row["note"] = f"庫存單位是「{have['unit']}」，無法比對"
        if ph["unit_price"] is None and item in user_prices:
            ph = {"unit_price": user_prices[item], "source": "使用者提供的單價"}
        if ph["unit_price"] is None:
            row.update(cost=None, price_source="價格未知")
            unknown_prices.append(item)
        else:
            cost = round(short * ph["unit_price"], 1)
            row.update(cost=cost, unit_price=ph["unit_price"], price_source=ph["source"])
            total += cost
        missing.append(row)

    variety = num_block("recipe-selection", "variety")
    max_same = int(variety.get("max_same_protein_in_row", 2))
    no_repeat = int(variety.get("no_repeat_dish_days", 3))
    variety_issues = []
    proteins.sort()
    run_p, run_n = None, 0
    for day, p in proteins:
        run_n = run_n + 1 if p == run_p else 1
        run_p = p
        if p and run_n > max_same:
            variety_issues.append(f"「{p}」連續 {run_n} 天（上限 {max_same}）")
    last_seen: dict[str, int] = {}
    for day, name in sorted(dishes):
        if name in last_seen and day - last_seen[name] < no_repeat:
            variety_issues.append(f"「{name}」在 {no_repeat} 天內重複（第 {last_seen[name]}、{day} 天）")
        last_seen[name] = day

    total = round(total, 1)
    with_buffer = round(total * (1 + buffer), 1)
    return {
        "meals": len(meals), "budget": budget,
        "estimated_cost": total, "estimated_cost_with_buffer": with_buffer, "buffer": buffer,
        "over_budget_by": round(with_buffer - budget, 1) if budget is not None and with_buffer > budget else 0,
        "within_budget": None if unknown_prices else (budget is None or with_buffer <= budget),
        "shopping": missing, "unknown_prices": unknown_prices,
        "banned_hits": banned_hits, "unknown_recipes": unknown_recipes,
        "used_expiring": sorted(set(used_expiring)),
        "unused_expiring": sorted(expiring_items - set(used_expiring)),
        "variety_issues": variety_issues,
    }
