"""Discord entry (one channel).

/ask <要做什麼>  - the Manager agent decides the path; each task gets its own thread showing
                   which agent is working, which Skill was loaded, Policy rejections and the check result.
                   Questions appear as buttons, plus a 「打字回答」 button that opens a text box.
                   Writes happen only after the user presses 確認.
/stock          - current inventory and what expires soon (no LLM).

    python -m agent.discord_bot
"""
from __future__ import annotations

import asyncio
import sys
import threading
from typing import Any

import discord
from discord import app_commands

from . import kitchen as k
from .app import build_app
from .config import SETTINGS

ASK_TIMEOUT = 600
CONFIRM_TIMEOUT = 1800
STOP_TEXT = "（使用者沒有回答）"


def allowed(member: Any) -> bool:
    role = SETTINGS.discord_user_role_id
    if not role:
        return True
    return any(str(r.id) == str(role) for r in getattr(member, "roles", []))


class Progress:
    """One message per task that is edited as the agents work (avoids flooding the thread)."""

    def __init__(self, thread: discord.Thread):
        self.thread, self.lines, self.msg, self.dirty = thread, [], None, False
        self.lock = asyncio.Lock()

    def add(self, line: str) -> None:
        self.lines.append(line)
        self.dirty = True

    async def flush(self, force: bool = False) -> None:
        async with self.lock:
            if (not self.dirty and not force) or not self.lines:
                return  # nothing to show yet (Discord rejects empty messages)
            self.dirty = False
            text = "\n".join(self.lines)
            if self.msg is None or len(text) > 1900:
                if self.msg is not None:  # start a new message for the overflow
                    self.lines = self.lines[-1:]
                    text = self.lines[0]
                self.msg = await self.thread.send(text[:1990])
            else:
                await self.msg.edit(content=text[:1990])


class AnswerModal(discord.ui.Modal, title="回答"):
    answer = discord.ui.TextInput(label="你的回答", style=discord.TextStyle.paragraph, max_length=500)

    def __init__(self, view: "ChoiceView"):
        super().__init__(timeout=ASK_TIMEOUT)
        self.choice = view

    async def on_submit(self, inter: discord.Interaction):
        text = str(self.answer.value).strip()
        if not self.choice.fut.done():
            self.choice.fut.set_result(text)
        self.choice.stop()
        await inter.response.edit_message(content=f"{inter.message.content}\n➡️ **{text[:200]}**", view=None)


class ChoiceView(discord.ui.View):
    """Option buttons + a 「打字回答」 button that opens a text box (no privileged intent needed)."""

    def __init__(self, fut: asyncio.Future, options: list[str]):
        super().__init__(timeout=ASK_TIMEOUT)
        self.fut = fut
        for opt in options[:4]:
            b = discord.ui.Button(label=opt[:80], style=discord.ButtonStyle.primary)
            b.callback = self._make(opt)
            self.add_item(b)
        t = discord.ui.Button(label="✍️ 打字回答", style=discord.ButtonStyle.secondary)
        t.callback = self._typing
        self.add_item(t)

    async def _typing(self, inter: discord.Interaction):
        if not allowed(inter.user):
            return await inter.response.send_message("你沒有權限。", ephemeral=True)
        await inter.response.send_modal(AnswerModal(self))

    def _make(self, opt: str):
        async def cb(inter: discord.Interaction):
            if not allowed(inter.user):
                return await inter.response.send_message("你沒有權限。", ephemeral=True)
            if not self.fut.done():
                self.fut.set_result(opt)
            self.stop()
            await inter.response.edit_message(content=f"{inter.message.content}\n➡️ **{opt}**", view=None)
        return cb


class ConfirmView(discord.ui.View):
    def __init__(self, fut: asyncio.Future):
        super().__init__(timeout=CONFIRM_TIMEOUT)
        self.fut = fut

    async def _done(self, inter: discord.Interaction, value: bool, label: str):
        if not allowed(inter.user):
            return await inter.response.send_message("你沒有權限。", ephemeral=True)
        if not self.fut.done():
            self.fut.set_result(value)
        self.stop()
        await inter.response.edit_message(content=f"{inter.message.content}\n➡️ **{label}**".strip(), view=None)

    @discord.ui.button(label="確認", style=discord.ButtonStyle.success)
    async def yes(self, inter: discord.Interaction, _):
        await self._done(inter, True, "已確認")

    @discord.ui.button(label="取消", style=discord.ButtonStyle.secondary)
    async def no(self, inter: discord.Interaction, _):
        await self._done(inter, False, "已取消，沒有寫入任何資料")


GREEN, BLUE, RED, GOLD = 0x57F287, 0x5865F2, 0xED4245, 0xFEE75C
_HIDDEN = {"finish", "answer", "report", "load_skill", "ask_user", "ask_inventory_agent", "ask_recipe_agent",
           "check_plan", "record_change", "submit_plan", "submit_draft", "set_user_price"}


def short(text: str, n: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def fmt_event(kind: str, p: dict) -> str | None:
    """Progress lines. Agent hand-offs are headers; what that agent does is a list under it."""
    if kind == "delegate":
        return f"**➜ {p['to']} Agent**　{short(p['request'], 60)}"
    if kind == "skill":
        return f"- 📘 載入 Skill `{p['name']}`"
    if kind == "tool_call" and p["name"] in ("submit_plan", "submit_draft"):
        return "- 📝 提出草案"
    if kind == "tool_call" and p["name"] not in _HIDDEN:
        args = "、".join(f"{v}" for v in p["args"].values() if v not in ("", None, 0))
        return f"- 🔧 `{p['name']}`" + (f"　{short(args, 40)}" if args else "")
    if kind == "policy_reject":
        return "\n".join(f"- 🛡 Policy 退回：{short(v, 90)}" for v in p["violations"])
    if kind == "check_result":
        ev = p["evaluation"]
        mark = {"pass": "✅ 通過", "fail": "❌ 不通過", "budget_unconfirmed": "❔ 有食材價格未知"}[p["status"]]
        budget = "未設定" if ev["budget"] is None else f"{ev['budget']:g} 元"
        lines = [f"**🔍 檢查結果　{mark}**",
                 f"- 程式重算：{ev['estimated_cost']:g} 元（含緩衝 {ev['estimated_cost_with_buffer']:g} 元）",
                 f"- 預算：{budget}"]
        lines += [f"- ❌ {short(v, 90)}" for v in p["violations"]]
        return "\n".join(lines)
    if kind == "task_end":
        return f"-# 結束・LLM 呼叫 {p['llm_calls']} 次"
    return None


def plan_embed(res) -> discord.Embed:
    ev = res.evaluation["evaluation"]
    e = discord.Embed(title=f"🍽 {res.plan.days} 天餐點計畫", description=short(res.message, 300), color=GREEN)
    days: dict[int, list] = {}
    for m in res.plan.meals:
        days.setdefault(m.day, []).append(m)
    for d in sorted(days):
        rows = []
        for m in days[d]:
            n = "" if m.servings == 1 else f" ×{m.servings}"
            rows.append(f"- **{m.recipe}**{n}\n  - {short(m.reason, 70)}")
        e.add_field(name=f"第 {d} 天", value="\n".join(rows)[:1024], inline=False)
    if ev["shopping"]:
        rows = [f"- {s['item']} {s['buy']:g}{s['unit']}　"
                + ("價格未知" if s.get("cost") is None else f"約 {s['cost']:g} 元") for s in ev["shopping"]]
        e.add_field(name="🛒 需要採購", value="\n".join(rows)[:1024], inline=False)
    budget = "未設定" if ev["budget"] is None else f"{ev['budget']:g} 元"
    e.add_field(name="💰 花費", value=f"預估 **{ev['estimated_cost']:g} 元**（含 {int(ev['buffer'] * 100)}% 緩衝 "
                                     f"{ev['estimated_cost_with_buffer']:g} 元）\n預算：{budget}", inline=False)
    if res.evaluation.get("concerns"):
        e.add_field(name="提醒", value="\n".join(f"- {short(c, 90)}" for c in res.evaluation["concerns"])[:1024],
                    inline=False)
    e.set_footer(text="已通過檢查 Agent 的獨立重算。按「確認」把採購清單寫入 Google Sheets。")
    return e


_OP_GROUP = {"add_expense": "💰 記帳", "add_stock": "📦 入庫", "use_stock": "🍳 扣庫存", "discard": "🗑 丟棄",
             "set_expiry": "📅 改期限", "set_preference": "⚙️ 改偏好"}


def draft_embed(res) -> discord.Embed:
    e = discord.Embed(title="📝 寫入預覽", description=short(res.message, 300), color=GOLD)
    groups: dict[str, list[str]] = {}
    for op in res.draft.ops:
        u = op.unit or ""
        if op.op == "add_expense":
            row = f"- {op.item} {op.qty:g}{u}　{op.amount:g} 元" + (f"（{op.store}）" if op.store else "")
        elif op.op == "add_stock":
            row = f"- {op.item} +{op.qty:g}{u}　期限 {op.expiry or '未知'}"
        elif op.op in ("use_stock", "discard"):
            row = f"- {op.item} -{op.qty:g}{u}"
        elif op.op == "set_expiry":
            row = f"- {op.item} → {op.expiry}"
        else:
            row = f"- {op.item} → {op.value or '（清空）'}"
        groups.setdefault(_OP_GROUP[op.op], []).append(row)
    for name, rows in groups.items():
        e.add_field(name=name, value="\n".join(rows)[:1024], inline=False)
    if res.draft.questions:
        e.add_field(name="還不確定", value="\n".join(f"- {short(q, 90)}" for q in res.draft.questions)[:1024],
                    inline=False)
    e.set_footer(text="期限為預估值。按「確認」才會寫入 Google Sheets，寫入後會讀回核對。")
    return e


def answer_embed(res) -> discord.Embed:
    if res.status == "blocked":
        return discord.Embed(title="⚠️ 先停下來", description=res.message[:4000], color=RED)
    return discord.Embed(description=(res.message or "（沒有回覆）")[:4000], color=BLUE)


class Bot(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self)
        self.app = build_app()
        self.busy = threading.Lock()

    async def setup_hook(self) -> None:
        ch = await self.fetch_channel(int(SETTINGS.discord_channel_id))
        guild = discord.Object(id=ch.guild.id)
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)

    async def on_ready(self) -> None:
        print(f"logged in as {self.user}; channel {SETTINGS.discord_channel_id}", flush=True)

    # ── task runner ──
    async def run_task(self, thread: discord.Thread, goal: str) -> None:
        loop = asyncio.get_running_loop()
        prog = Progress(thread)

        def on_event(kind: str, p: dict) -> None:
            line = fmt_event(kind, p)
            if line:
                prog.add(line)
                asyncio.run_coroutine_threadsafe(prog.flush(), loop)

        def ask(question: str, options: list[str]) -> str:
            async def _ask() -> str:
                await prog.flush(force=True)
                fut = loop.create_future()
                await thread.send(f"❓ **{question}**", view=ChoiceView(fut, options))
                try:
                    return await asyncio.wait_for(fut, ASK_TIMEOUT)
                except asyncio.TimeoutError:
                    return STOP_TEXT
            answer = asyncio.run_coroutine_threadsafe(_ask(), loop).result()
            prog.add(f"- 💬 你回答：{short(answer, 80)}")
            return answer

        task_id, res, _ = await asyncio.to_thread(self.app.run_task, goal, on_event, ask)
        await prog.flush(force=True)

        if res.status == "plan_ready" and res.plan:
            if await self.confirm(thread, plan_embed(res)):
                out = await asyncio.to_thread(self.app.writer.save_shopping, task_id, res.evaluation["evaluation"])
                await thread.send(embed=self.write_result(out))
        elif res.status == "write_ready" and res.draft:
            if await self.confirm(thread, draft_embed(res)):
                out = await asyncio.to_thread(self.app.writer.execute, res.draft)
                await thread.send(embed=self.write_result(out))
        else:
            await thread.send(embed=answer_embed(res))

    async def confirm(self, thread: discord.Thread, embed: discord.Embed) -> bool:
        fut = asyncio.get_running_loop().create_future()
        await thread.send(embed=embed, view=ConfirmView(fut))
        try:
            return await asyncio.wait_for(fut, CONFIRM_TIMEOUT)
        except asyncio.TimeoutError:
            await thread.send("等候逾時，沒有寫入任何資料。")
            return False

    @staticmethod
    def write_result(out: dict) -> discord.Embed:
        if out["verified"]:
            return discord.Embed(title="✅ 已寫入並讀回確認", color=GREEN,
                                 description="\n".join(f"- {d}" for d in out["done"])[:4000])
        return discord.Embed(title="⚠️ 寫入後讀回不一致，請到試算表確認", color=RED,
                             description="\n".join(f"- {p}" for p in out["problems"])[:4000])


bot = Bot()


def in_channel(inter: discord.Interaction) -> bool:
    return str(inter.channel_id) == str(SETTINGS.discord_channel_id)


@bot.tree.command(name="ask", description="跟管家說要做什麼：記帳、問冰箱、排餐點、改偏好…")
@app_commands.describe(text="例：幫我排三天晚餐，預算 300 元／今天買了雞蛋一盒 75 元／冰箱有什麼快壞了")
async def ask_cmd(inter: discord.Interaction, text: str):
    if not in_channel(inter):
        return await inter.response.send_message("請在指定的頻道使用。", ephemeral=True)
    if not allowed(inter.user):
        return await inter.response.send_message("你沒有權限使用這個指令。", ephemeral=True)
    if not bot.busy.acquire(blocking=False):
        return await inter.response.send_message("上一個任務還在進行，請稍候。", ephemeral=True)
    try:
        await inter.response.send_message(f"🧑‍🍳 收到：{text}")
        msg = await inter.original_response()
        thread = await msg.create_thread(name=text[:90], auto_archive_duration=60)
        await bot.run_task(thread, text)
    except Exception as e:  # noqa: BLE001
        print("task error:", repr(e), file=sys.stderr, flush=True)
        try:
            await inter.followup.send(f"⚠️ 發生錯誤：{type(e).__name__}", ephemeral=True)
        except discord.HTTPException:
            pass
    finally:
        bot.busy.release()


@bot.tree.command(name="stock", description="看冰箱庫存與快過期的食材（不使用 AI）")
async def stock_cmd(inter: discord.Interaction):
    if not in_channel(inter):
        return await inter.response.send_message("請在指定的頻道使用。", ephemeral=True)
    await inter.response.defer()
    inv, exp = await asyncio.to_thread(lambda: (k.inventory(bot.app.db), k.expiring(bot.app.db)))
    soon = {i["item"] for i in exp["soon"]}
    past = {i["item"] for i in exp["past_date"]}
    groups = {"🔴 已超過紀錄期限（請自行確認）": [], f"🟡 {exp['expiring_within_days']} 天內到期": [],
              "🟢 其他": [], "⚪ 沒有期限": []}
    keys = list(groups)
    for it in sorted(inv, key=lambda x: (x["days_left"] is None, x["days_left"] or 0)):
        left = "" if it["days_left"] is None else (
            f"已過 {-it['days_left']} 天" if it["days_left"] < 0 else f"剩 {it['days_left']} 天")
        row = f"- {it['item']} {it['qty']:g}{it['unit']}" + (f"　{left}" if left else "")
        key = keys[0] if it["item"] in past else keys[1] if it["item"] in soon else \
            keys[3] if it["days_left"] is None else keys[2]
        groups[key].append(row)
    e = discord.Embed(title="🧊 冰箱庫存", description=f"{k.today().isoformat()}・共 {len(inv)} 項", color=BLUE)
    for name, rows in groups.items():
        if rows:
            e.add_field(name=name, value="\n".join(rows)[:1024], inline=False)
    e.set_footer(text="期限多為依保存天數推估的參考值，請以實際狀況為準。")
    await inter.followup.send(embed=e)


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    bot.run(SETTINGS.discord_token, log_handler=None)


if __name__ == "__main__":
    main()
