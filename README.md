# Investment Bot — 轻量级 Lark / 飞书个人美股量化助手

运行在 Mac 个人服务器上的极简长连接机器人：无需公网 IP（也不依赖 Tailscale），支持每日美股盘前执行卡片（含市场事件雷达）、收盘后复盘总结（复用当日盘前上下文）、每周投资周报、治理日历提醒、`/idea` 灵感收集箱，以及手机端多轮追问（内置 `copilot_cli` ↔ `deepseek` 一键切换开关）。

## 1. 配置 `.env`

```bash
cd /Volumes/Work/Projects/Investment/investment-bot
cp .env.example .env
# 用编辑器打开 .env，填入 LARK_APP_ID 和 LARK_APP_SECRET（严禁提交 .env 至 Git）
```

如果使用 `LLM_PROVIDER=copilot_cli`，首次需要在终端登录一次 Copilot CLI：

```bash
copilot login
```

## 2. 定时推送计划（自动适配美东夏令时/冬令时与纽交所节假日）

- **盘前执行卡片**：周一至周五 美东 `09:10`（含确定性日历 + 免费财经 RSS 事件雷达，以及 T-3 / T-0 治理日历提醒）
- **盘后收盘总结**：周一至周五 美东 `16:30`（复用同日盘前上下文，对比计划 vs 实盘成交与偏差第一性原理归因；无操作日输出持仓日结与明日信号预告）
- **每周投资周报**：每周六 美东 `10:00`（汇总一周市场、成交与 Lab 纸面策略进度）

## 3. 常用指令

- `/brief` / `/brief force`：立即生成盘前执行卡片（含事件雷达；加 `force` 强制深度审计）
- `/summary` / `/summary force`（别名 `/aftermarket`）：立即生成今日收盘复盘总结（补录成交后可重跑）
- `/radar`：立即查看今日市场事件雷达（四巫日/FOMC/非农/SGOV 除息 + QQQ/SPY 头条 RSS）
- `/weekly`：立即生成过去 7 天每周投资周报
- `/idea <内容>` / `/idea list`：记录策略灵感（自动检索 `Research/` 去重，留待解冻复核日统一评估）
- `/status` / `/holdem` / `/tmt` / `/pp` / `/lab`：免 Tailscale 秒查净值、策略信号与 Lab 快照（零 LLM）
- `/refresh`：清理本地行情缓存（等同 Dashboard 的 Refresh prices）
- `/open <holdem|tmt> <标的> <股数> <价格> [日期] [备注]`：新增开仓（仅限本人会话，预览后 `/confirm` 写入并写前自动备份）
- `/close <holdem|tmt> <标的> <价格> [日期] [备注]`：平仓并自动计算 PnL 与 Return %（预览后 `/confirm`）
- `/pp_trade <buy|sell|drip> <标的> <股数> <价格> [日期] [备注]`：记录 Permanent Portfolio 买卖或红利再投（预览后 `/confirm`）
- `/dividend <holdem|tmt|pp> <标的> <金额> [日期] [备注]`（简写 `/div`）：记录现金分红并自动去重（预览后 `/confirm`）
- `/balance <总资产> [日期]`：更新账户总资产（预览后 `/confirm`）
- `/confirm` / `/cancel`：确认或取消待写入的记账操作
- `/svc [status|restart|start|stop] [bot|dashboard|all]`：通过 Lark 运维本机 `com.personal.*` 后台服务
- `/provider` / `/provider deepseek` / `/provider copilot_cli`：查看或实时切换 LLM 后端
- `/reset`：清空当前会话的追问历史
- 直接发任何问题：基于今日盘前/盘后快照 + `Research/` 进行多轮追问

## 4. 设置 24/7 开机自启与统一运维（macOS launchd + `svc`）

所有自建服务采用统一命名 `com.personal.<name>`，日志统一存放在 `~/Library/Logs/personal/<name>.log`：

```bash
mkdir -p ~/Library/Logs/personal
cp scripts/com.personal.bot.plist.example ~/Library/LaunchAgents/com.personal.bot.plist
cp scripts/com.personal.dashboard.plist.example ~/Library/LaunchAgents/com.personal.dashboard.plist
ln -sf /Volumes/Work/Projects/Investment/investment-bot/scripts/svc.sh /opt/homebrew/bin/svc
svc start all
```

全局统一管理指令（任意目录可直接运行）：
- `svc status` — 一览所有 `com.personal.*` 服务状态、PID 与日志路径
- `svc restart bot` / `svc restart all` — 单个或全部重启
- `svc logs bot` / `svc logs dashboard` — 实时查看日志
- `svc stop <name|all>` / `svc start <name|all>` — 启停服务

以后新增任何本地后台服务，只需在 `~/Library/LaunchAgents/` 下放置 `com.personal.<name>.plist`，`svc` 会自动发现并纳管。
