# AI 自主食材與消費管理 Agent（food-expense-agent）

在 Discord 用一句話交代：「今天買了雞蛋一盒 75 元」「冰箱有什麼快壞了」「幫我排三天晚餐，300 元以內」。
四個 Agent 分工：自己去 Google Sheets 查庫存與消費紀錄、排餐點、由不參與排餐點的 Agent 獨立重算花費與過敏，
不合格就重排；所有寫入都要使用者按「確認」，寫完再讀回核對。

![架構](deliverables/arch.png)

## 四個 Agent

| Agent | 權限 | 做什麼 |
|---|---|---|
| 管理 | 不讀資料、不寫資料 | 理解需求，決定叫誰、要不要先問人、檢查不過時怎麼改、什麼時候停 |
| 消費與食材 | 讀庫存／期限／價格／花費；**唯一能提出寫入草稿** | 回答庫存與花費問題；把「買了／煮好了／丟掉了」整理成寫入草稿 |
| 食譜與餐點 | 讀食譜、庫存、偏好 | 回答食譜問題；排餐點草案 |
| 餐點檢查 | 只讀 | 不採信草案，由程式重算需要量、採購、花費、過敏、多樣性，再說明問題與改法 |

同一個系統，問題不同，被叫到的 Agent 就不同：

![不同問題走不同路徑](deliverables/routes.png)

## Soul、Skill、Policy

- **Soul**（`SOUL.md`）：四個 Agent 共用的 6 條原則：安全優先、有根據才說、不猜就問、尊重使用者的條件、寫入前確認、減少浪費但不勉強。
- **Skill**（`skills/`，Agent 需要時才載入）
  - `inventory-rules`：單位換算、保存天數參考、快過期門檻、基本調味料
  - `recipe-selection`：挑菜優先順序、多樣性、預算不夠時怎麼換
  - `plan-check`：價格怎麼估、檢查項目
  - 裡面的數字由程式讀取，改 Skill 就會改變行為（例：快過期 2 天改 3 天）。
- **Policy**（`agent/policy.py`）：不能違反的規則由程式檢查，違反就退回給 Agent 修正。例如過敏食材、超過預算、扣成負數、記帳沒有金額、自己減少天數、重排超過 2 次。

## 安裝與啟動

需要 Python 3.11 以上。

```bash
pip install -r requirements.txt
cp .env.example .env        # 填入下面的值
```

| `.env` | 說明 |
|---|---|
| `GEMINI_API_KEY` | Google AI Studio 的 API key（免費版即可） |
| `GEMINI_MODELS` | 模型備援順序，逗號分隔（可省略） |
| `DISCORD_TOKEN` | Discord Bot token |
| `DISCORD_CHANNEL_ID` | 指令頻道 ID（只在這個頻道可用） |
| `DISCORD_USER_ROLE_ID` | 可下指令的身分組 ID（空白＝所有人） |
| `GOOGLE_SERVICE_ACCOUNT_FILE` | 服務帳號 JSON 路徑（預設 `secrets/service_account.json`） |
| `GOOGLE_SHEET_ID` | 試算表 ID（要把試算表分享給服務帳號的 email，權限「編輯者」） |

Discord Bot 需要的權限：傳送訊息、建立公開討論串、在討論串中傳送訊息、嵌入連結。不需要開啟 Message Content 權限。

```bash
python -m tests.check_connections   # 檢查 Discord、Gemini、Sheets 是否都接通（不耗 Gemini 額度）
python -m agent.setup_sheets        # 建立 6 張工作表＋38 道食譜＋偏好
python -m tests.seed_demo --reset   # （選用）放範例庫存與購買紀錄
python -m agent.discord_bot         # 啟動 Bot
```

## 使用

| 指令 | 例子 |
|---|---|
| `/ask` | `冰箱有什麼快壞了`、`這個月吃飯花了多少`、`番茄炒蛋要準備什麼`、`今天買了雞蛋一盒 75 元`、`番茄炒蛋煮好了`、`我對蝦子過敏`、`幫我排三天晚餐，300 元以內` |
| `/stock` | 看庫存與快過期的食材（不用 AI） |

每個 `/ask` 會開一個討論串，顯示哪個 Agent 在做什麼、載入了哪份 Skill、Policy 退回什麼、檢查結果；
Agent 有問題會用按鈕問你（也可以按「✍️ 打字回答」）；要寫入資料時會先給你看預覽，按「確認」才寫。

終端機也可以測：`python -m agent.cli "冰箱有什麼快壞了"`

## 測試

```bash
python -m tests.offline_checks        # 不用 LLM：程式計算、Policy、改 Skill 數字（13 項）
python -m tests.run_scenarios S1 S5   # 用 LLM 跑情境（S1–S10），結果存 docs/test_runs.jsonl
```

測試結果見 `docs/04_測試紀錄.md`。

## 額度

Gemini 免費版每個模型每天約 20 次，台灣時間下午 4 點重置。問答約 4–7 次、記帳 4–9 次、排餐點 5–10 次。
某個模型用完時會自動換下一個，並記在 `data/quota.json`。

## 檔案

| 路徑 | 內容 |
|---|---|
| `SOUL.md`、`skills/` | Soul 與 3 份 Skill |
| `agent/agents/` | 四個 Agent（`base.py` 是共用迴圈） |
| `agent/kitchen.py` | 所有計算（單位、期限、價格、花費、計畫評估） |
| `agent/policy.py` | Policy |
| `agent/tools/kitchen_tools.py` | 讀取工具，以及寫入＋讀回（Writer） |
| `agent/sheets.py` | Google Sheets 讀寫 |
| `agent/discord_bot.py`、`agent/cli.py` | 入口 |
| `agent/store.py` | SQLite 執行紀錄（`data/agent.db`） |
| `docs/` | 規格、使用者問題對照表、測試紀錄 |
