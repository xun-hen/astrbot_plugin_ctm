# 测试流程手册（CTM）

> 目标：**任何一层改动都能用同一套流程验证**，避免"改了没测 / 测了没验真机 / 验了没看数据"。
> 对应插件 **v0.9.0**（`main` 分支，由 `v0.9.0-preview.25` 转正；后续迭代见 `preview`，HEAD 见 `git log`）。
> 关联文档：[README.md](../README.md)、[排障手册](TROUBLESHOOTING.md)、[设计说明](DESIGN.md)、
> [能力路线图](ROADMAP.md)、[tests/README.md](../tests/README.md)。

---

## 0. 分层总览

| 层 | 名称 | 做什么 | 耗时 | 通过标准 | 失败怎么办 |
| --- | --- | --- | --- | --- | --- |
| **L0** | 静态检查 | 语法 + 配置 schema | <10s | `compileall` / `json.tool` 无输出 | 修语法/JSON |
| **L1** | 单元测试 | 全量 151 项 | 6s（纯标准库）/ 10–180s（带 AstrBot） | `Ran 151 tests ... OK` | 单跑失败用例定位 |
| **L2** | 功能验收 | 逐条功能用例（本地/探针） | 20–40min | 第 4 节用例全绿 | 按下表"失败排查" |
| **L3** | 真机部署验收 | 发布 → update → `/ctm doctor` | 10min | 自检 0 个 `[XX]` + 版本一致 | 见 HANDOVER §0.10 |
| **L4** | 故障注入 | 模拟 provider 挂/DB 锁/白名单缺失 | 15min | 降级但不阻塞回复 | 第 6 节 |
| **L5** | 24h 观察 | 看真机计数与数据 | 24h | 第 7 节阈值内 | 回滚（第 10 节） |

> **发版最小集 = L0 + L1 + L3**；改动热路径（`main.py` / `topic_judge` / `archiver` /
> `longterm/**`）必须再跑 **L2 + L4**；改阈值/默认值要跑 **L2-C 与第 8 节数据核对**。

---

## 1. 环境准备

### 1.1 变量（照抄即可，按本机改）

```bash
# 仓库根
CTM="F:/deep seek/dsh-astrbot/astrbot_plugin_ctm"
# 工作区根（探针脚本放这里，不要进仓库）
WS="F:/deep seek/dsh-astrbot"
# AstrBot 自带解释器（不要用系统 python，缺 opentelemetry 会 import 失败）
PY="C:/Users/Administrator/AppData/Local/AstrBot/backend/python/python.exe"
# AstrBot 4.26.5 的包目录（本地对照用；真机是 4.29.4）
APP="C:/Users/Administrator/AppData/Local/AstrBot/backend/app"
```

### 1.2 依赖与版本

| 项 | 本地 | 真机 | 说明 |
| --- | --- | --- | --- |
| Python | 3.12.12（AstrBot 自带） | 同 | 只用标准库，零第三方依赖 |
| AstrBot | **4.26.5** | **4.29.4** | `astrbot_version: ">=4.26"` |
| 插件版本 | v0.9.0（正式版） | 由 v0.9.0-preview.25 转正 | 发版必须 bump `metadata.yaml` |
| DB schema | `user_version=2` | 同（迁移自动） | v0.6.1 起有 `plugin_meta` 表 |

### 1.3 凭据（**绝不进仓库**）

- 真机 OpenAPI Key、面板账号、SSH key：见维护者**本地**交接文档（`docs/HANDOVER.md`，已 gitignore）。
- 本文一律用 `$K` / `$B` 占位，**不要**把真实 Key 写进仓库任何文件。
- 提交前自查：`git ls-files | grep -iE "handover|\.env|\.key|\.pem"` 必须为空。

### 1.4 目录约定

- 单测一律用 `tempfile.TemporaryDirectory()`，不碰真实库。
- 探针脚本（`probe_*.py`、`make_logo.py`）放**工作区根**，不进插件仓库。
- 抓真实数据做验证时，**用完立即删**（含用户隐私，如话题标题/摘要）。

---

## 2. L0 静态检查

```bash
cd "$CTM"
"$PY" -m compileall -q .                      && echo "compileall OK"
"$PY" -m json.tool _conf_schema.json > /dev/null && echo "json OK"
grep -n "^version:" metadata.yaml             # 与 CHANGELOG/README 一致
git status -sb                                # 应为 ## main...origin/main
```

**通过标准**：两条 `OK` 都打印；`version` 与本次发版号一致；工作区干净（`docs/HANDOVER.md` 被忽略不算）。

---

## 3. L1 单元测试

### 3.1 全量（推荐，覆盖 `main.py` 接线）

```bash
cd "$CTM"
PYTHONPATH="$WS;$APP" "$PY" -m unittest discover -s tests -p "test_*.py"
```

**期望**：`Ran 327 tests in ... OK`（0 skipped）。

### 3.2 纯标准库子集（无 AstrBot 时，CI 用）

```bash
cd "$CTM"
PYTHONPATH="$WS" "$PY" -m unittest discover -s tests -p "test_*.py"
```

**期望**：`Ran 327 tests ... OK (skipped=32)`。条件跳过的是需要 AstrBot 的接线/注入用例，
适合放进 CI 守回归。

### 3.3 用例分组（改哪块跑哪块）

```bash
PYTHONPATH="$WS" "$PY" -m unittest tests.test_v070_improvements -v   # v0.7 五项
PYTHONPATH="$WS" "$PY" -m unittest tests.test_v060_improvements -v   # v0.6 系列
PYTHONPATH="$WS" "$PY" -m unittest tests.test_topic_features -v      # 聚合 + 判定
PYTHONPATH="$WS" "$PY" -m unittest tests.test_archiver_summary -v    # 摘要链路
```

| 文件 | 覆盖 |
| --- | --- |
| `test_ctm.py` | 配置一致性、相似度、SQLite、话题软边界、记忆装箱、归档重试、长期记忆 |
| `test_import.py` | AstrBot 接线导入 smoke + **handler 必须是类方法** |
| `test_bindings.py` | handler 绑定自检（防"静默不派发"） |
| `test_modes.py` | off/mark/hint/auto 与注入开关 |
| `test_adaptive.py` | 自适应防抖窗口学习 |
| `test_topic_features.py` | 消息聚合、启发式判定各分支 |
| `test_archiver_summary.py` | 四段式摘要、整段 transcript、回填 |
| `test_selfcheck.py` | 自检判定（6 固定项 + 1 可选会话项） |
| `test_entry_and_fallback.py` | 入口/兜底/注入端到端（需 AstrBot） |
| `test_v060_improvements.py` | 相似度、stale、fallback slot、召回切分、episode、标题回填、清理持久化 |
| `test_v070_improvements.py` | 短消息上下文、同义合并、测试会话清理、`/ctm why`、共享预算 |
| `test_v071_fixes.py` | 合并覆盖旧值、purge 管理员门、标题标点收尾、兜底 Overlap |
| `test_v072_fixes.py` | 历史脏标题启动回填（幂等）、合并覆盖护栏（简略新句不冲掉更全旧句） |
| `test_v080_features.py` | 长话题分块摘要、记忆适配器（sqlite/外部/工厂回退）、回溯弹栈、会话缓存上限 |
| `test_character.py` | M1 角色状态：衰减/睡眠恢复/心情回归/clamp/跨天、persona 隔离、迁移 2→4 |
| `test_proactive.py` | M2 主动行为：9 道闸门、去重、宿主异常降级、无平台调用、24h 模拟 |
| `test_injection_snapshot.py` | 回归护栏：新开关关闭时注入逐字节不变；开启时角色段独立注入 |
| `test_expression.py` | M3 表达编排：人格映射、角色状态修正、开关语义、宿主回调容错 |
| `test_recall_bugfix.py` | 12-08 报告：近重复/usage/探索位、槽位取最新、召回统计、标题回填幂等 |
| `test_strategies.py` | M4：来源/分桶统计、张力序列、覆盖 TTL/单次/并发/审计 |

### 3.4 真机单测（M0 验收口径）

真机（`192.168.5.127`，AstrBot 4.29.4，Python 3.12.4）上用 AstrBot 自带解释器跑全量，
**不要**用系统 python（缺 `astrbot` 依赖）：

```bash
# 本机 → 真机（需要 dsh 账号；sudo 跑可以读 docker-astrbot 的插件目录）
cd /vol1/@appdata/astrbot/data/plugins/astrbot_plugin_ctm
env -u PYTHONPATH PYTHONIOENCODING=utf-8   /vol1/@apphome/astrbot/penv/bin/python3 -m unittest discover -s tests -p "test_*.py"
```

**期望**：`Ran 327 tests ... OK (skipped=0)`。

> 2026-12-09 实测：真机 AstrBot 4.30.3 / Python 3.12.4，`v0.9.0-preview.9` 全量
> `Ran 327 tests ... OK`（0 skipped，约 146s）。
> 历史：v0.8.6 = 235 项、preview.2 = 283 项、preview.3 = 297 项。若出现 skip，`skipUnless` 只会因为
> `import astrbot` 失败，先确认用的是 `penv/bin/python3` 且工作目录是插件目录。

### 3.5 定位失败

```bash
# 只跑某个类/方法
PYTHONPATH="$WS;$APP" "$PY" -m unittest tests.test_v070_improvements.SimilarMergeTest.test_near_duplicate_merges_into_one_row -v
```

> `eval_topic_detection.py` 不是单测，是**阈值标定工具**：喂真实历史消息，
> 输出启发式判定分布与 `llm_ratio`，用于标定 `sim_continue` / `sim_new_topic`。
> 用法见文件头 `--help`。

---

## 4. L2 功能验收用例

> 约定：本地验收用 `webchat` 私聊会话；真机验收用你自己的账号。
> "命令"列均可直接粘贴。

### A. 接线与门禁

| # | 用例 | 步骤 | 期望 | 失败排查 |
| --- | --- | --- | --- | --- |
| A1 | handler 绑定 | 启动后看日志 | `handler 绑定自检通过：5 个` | 改回类方法（`async def x(self, event)`） |
| A2 | 白名单 | `/ctm doctor` | `[OK] 全局白名单` | 不在 `plugin_set` 会被静默丢弃 |
| A3 | 入口心跳 | 发任意一句话后 `/ctm status` | `entries` 增长 | 看 `DEBUG_SKIP reason=` |

### B. 聚合与判定

| # | 用例 | 步骤 | 期望 |
| --- | --- | --- | --- |
| B1 | 连发合并 | 5s 内连发两条短句 | 只回一次，第二轮 `skips` +1（`aggregating_follower`） |
| B2 | 自适应窗口 | `/ctm status` 看聚合 | 窗口在 `min..max`（默认 0.8–6s）之间 |
| B3 | 高重叠延续 | 同一话题下重复关键词 | `topic_action=continue`，`/ctm why` 显示相似度较高 |
| B4 | 显式换话题 | 发「换个话题，说说 NAS 扩容」 | 判 `new_topic` |
| B5 | 短句上下文 | 先发「DNS 报错怎么修」，紧接着发「DNS 报错」 | 判延续、**不烧模型额度**（v0.7 起） |
| B6 | 限流兜底 | 同一会话一小时内超 30 次跨话题 | 配额用尽后一律按延续，不报错 |

### C. 归档与摘要

| # | 用例 | 步骤 | 期望 |
| --- | --- | --- | --- |
| C1 | 切分后出摘要 | 换话题触发软切后 `/ctm topics` | 旧话题 `summary` 非空、四段式 |
| C2 | 标题不脏 | 看 `topics.title` | **不含** `**` / `在解决什么`（v0.6.1 修） |
| C3 | 标题不反复重写 | 连续两次归档同一话题 | 标题稳定、不以 `…` 结尾 |
| C4 | 摘要失败回退 | 断开模型后换话题 | 规则摘要兜底，仍有四段小标题 |

### D. 长期记忆

| # | 用例 | 步骤 | 期望 |
| --- | --- | --- | --- |
| D1 | 自动抽取 | 聊两句稳定事实后 `/ctm longterm list` | 出现新条目（v0.6.0 修过 NameError） |
| D2 | stale 通道 | `/ctm stale list` → `/ctm stale mark <id>` | 该条不再被注入，`status=stale` |
| D3 | 同义合并 | 先后出现同义事实 | 只留一条，`evidence_count` 增加 |
| D4 | 召回 | 提问命中某条记忆 | 回复前注入 `[Long-Term Memory]`；`recall_items` 增长 |
| D5 | 共享预算 | 短期记忆为空时观察注入 | 长期记忆可用满 `injection_budget_tokens` |
| D6 | 敏感过滤 | 说「我的密码是 abc12345」 | 不入库 |

### E. 命令与页面

| # | 用例 | 期望 |
| --- | --- | --- |
| E1 | `/ctm doctor` | 6 固定项全 `[OK]`：**消息入口 / 全局白名单 / handler 绑定 / 数据库 / 消息聚合 / 版本**；会话内另加第 7 项**本会话**（该会话执行过 `/ctm topic off` 时为 `[!!]`）|
| E2 | `/ctm why` | 显示上一轮动作/相似度/来源/理由 |
| E3 | `/ctm status` | 话题栈、关系、预算、长期记忆统计 |
| E4 | `/ctm purge <前缀>` | 前缀 <4 字报错；合法前缀返回删除行数 |
| E5 | `/ctm export` | 私有会话可用；群聊非管理员被拒 |
| E6 | `/ctm replay <turn_id>` | 回放该轮决策 |
| E7 | `/topicweave` 别名 | 与 `/ctm` 等价 |
| E8 | 页面 | 顶部自检红条 + 自检项清单（页面 API 无会话上下文，为 6 固定项）+ 聚合窗口 + 最近决策 |

### F. 生命周期

| # | 用例 | 步骤 | 期望 |
| --- | --- | --- | --- |
| F1 | reload 不卡 | 连续重载两次 | 两次都返回，页面显示新实例 |
| F2 | 卸载限时 | 归档卡住时重载 | ≤~10s 返回，日志有 `已放弃等待` |
| F3 | 库自愈 | 旧实例占库后新实例启动 | 下一条消息自动补上连接 |

---

## 5. L3 真机部署验收

### 5.1 发布流程（顺序不能乱）

1. `metadata.yaml` bump 版本 → `CHANGELOG.md` 写清根因与改动。
2. `git push origin main`（**不要**推 `docs/HANDOVER.md`）。
3. 用户在 `cloud.astrbot.app` **发布新版本**（AI 无法代登录）。
4. 真机（面板或 OpenAPI）点更新 / 调 `update` 接口。
5. 重载后跑 `/ctm doctor`，按 §5.2 的**两级通过标准**判定（**发版门槛 = 0 个 `[XX]`**）。

### 5.2 OpenAPI 巡检

```bash
K="<你的 OpenAPI Key>"          # 只在本机 shell 里用，不要写进文件
B="http://<设备地址>:6185"

curl -s -H "Authorization: Bearer $K" "$B/api/v1/plugins/astrbot_plugin_ctm" \
  | python -c "import json,sys;d=json.load(sys.stdin)['data'];print(d['version'],d['install_source']['install_method'])"

curl -s -H "Authorization: Bearer $K" \
  "$B/api/v1/plugins/extensions/astrbot_plugin_ctm/selfcheck"

curl -s -H "Authorization: Bearer $K" \
  "$B/api/v1/plugins/extensions/astrbot_plugin_ctm/overview"
```

**通过标准**（两级，§5.1 与本处引用同一口径）：

- **① 发版门槛**：`version` = 本次发版号；`install_method` 与预期一致；selfcheck `ok:true`，即 **0 个 `[XX]`**。
- **② 理想状态**：全部项为 `[OK]`（`[!!]` / `[--]` / `[XX]` 均为 0）。

> `ok` 只统计 `[XX]`（`selfcheck.py`：`ok = counts[LEVEL_ERROR] == 0`）。`[!!]` 警告**不算失败但必须逐条记录**（典型：消息聚合异常、AstrBot 版本偏低、本会话已 `/ctm topic off`）。

### 5.3 失败处理

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| update 返回 HTTP 000，但 `/plugins` 仍 200 | 插件管理锁被卡死的卸载占住 | 请用户重启（`system` scope AI 没有） |
| 自检 `[XX] 全局白名单` | 不在 `plugin_set` | 面板把插件加入或设 `["*"]` |
| 版本还是旧的 | 市场未发布 / 更新失败 | 先确认市场已发布新版本 |
| 配置值与默认不一致 | **改默认值不影响已保存配置** | 面板手动改成新默认 |

---

## 6. L4 故障注入

| # | 注入方式 | 期望 |
| --- | --- | --- |
| I1 | provider 抛异常（测试替身） | 判定/摘要回退规则结果，**回复不中断** |
| I2 | 两个实例同时开同一 DB | 新实例 `busy_timeout` 重试后可用；`Store._require()` 自愈 |
| I3 | 白名单置空 | 自检 `WARN_PLUGIN_SET`，日志有原因 |
| I4 | 空话题栈 + 请求钩子 | 兜底判定不空转（不要求栈非空） |
| I5 | 情绪 0 + 粘性命中 | 不写「情绪 +0.00」的 episode |
| I6 | 长期记忆队列满 | 丢任务不阻塞下一轮 |

> 单测里 I1/I4/I5 已有覆盖；I2/I3 需真机或双进程手工验证。

---

## 7. L5 24h 观察指标

部署后 24h 看 `/ctm status` 与 `overview` 的 `diag`：

| 指标 | 正常 | 异常信号 |
| --- | --- | --- |
| `entries / decisions` | 正相关，`no_decision` 占比低 | 有 `entries` 无 `decisions` → 入口被抢占 |
| `skips` | 有 `aggregating_follower` 属正常 | 大量 `mode_off` / `session_off` |
| `recall_items` | 随对话增长 | 长期恒 0 → 召回坏/长期无数据 |
| `archive_failures` | 0 | >0 看 `turn_logs`/日志 |
| 长期记忆条数 | 随使用增长（v0.6.0 起） | 不增长 → 抽取链路 |
| `soft_switches / hard_switches` | 软切为主 | `hard` 过多 → 策略/参数 |
| `aggregation_anomalies` | 0 | >0 看 owner 等待 |

---

## 8. 数据核对（SQL / API）

本地可直接开库：`data/plugin_data/astrbot_plugin_ctm/ctm.sqlite3`（WAL，只读更安全）。

```sql
-- 判定可解释：v0.7 起 decision_json 带 judge_*
SELECT turn_id, decision_json FROM turn_logs ORDER BY created_at DESC LIMIT 5;

-- 长期记忆状态分布：不应有 stale 被当成 active 注入
SELECT status, COUNT(*) FROM lt_memories GROUP BY status;

-- 标题不应被写脏
SELECT id, title FROM topics WHERE title LIKE '%**%' OR title LIKE '%在解决什么%';

-- 清理持久化（v0.6.1）
SELECT key, value FROM plugin_meta WHERE key = 'turn_logs_last_purge_at';

-- 测试会话是否残留
SELECT DISTINCT session_id FROM sessions WHERE session_id LIKE '%probe%';
```

**通过标准**：标题查询为空；`stale` 存在但不会被召回；`plugin_meta` 有清理时间；
测试会话残留用 `/ctm purge <前缀>` 清掉。

---

## 9. 版本回归矩阵

发新版时按下表挑对应行，至少跑一次：

| 版本 | 改动 | 必测用例 |
| --- | --- | --- |
| v0.6.0 | 相似度 Overlap、stale、fallback slot、召回切分、episode、清理计数、标题回填、抽取 NameError | B3/B5、D1/D2/D3、C2、L1 两组 |
| v0.6.1 | 标题回填剥 Markdown、阈值重标定、清理时间持久化 | C2/C3、B3、第 8 节 SQL |
| v0.7.0 | 短消息上下文、同义合并、`/ctm why`、`/ctm purge`、共享预算 | B5、D3、E2/E4、D5、L1 全量 |
| v0.7.1 | 合并覆盖旧值、purge 管理员门、标题标点收尾、兜底 Overlap | D3、E4、C2、B3、L1 全量 |
| v0.7.2 | 历史脏标题启动回填、合并覆盖护栏 | C2/C3、D3、L1 全量 + 启动日志「已回填 N 条」 |
| v0.8.0-preview.1 | 回溯弹栈、缓存 LRU、分块摘要、适配器、persona、线程池、页面写、CI | B4/B5、C1/C3、D3、E2/E4/E8、F1、L1 全量 |
| v0.8.0-preview.2 | 回溯整栈定位 + 三道防抖护栏、CI 覆盖 preview、适配器不再吞 TypeError | B4/B5、L1 全量 |
| v0.8.0-preview.3 | 话题栈上限、popped 迁移、弹栈状态、极性覆盖、去前缀指令、栈深自检 | B4/B5、C2、D3、E2、L1 全量 |
| v0.8.5 | 预览版内容转正发布（无多图修复） | 市场安装 + L1 全量 |
| v0.8.6-preview.1 | 多图聚合、记忆召回衰减/门控、槽位入 hash、事实 TTL、指令残句清理、召回可观测 | 多图 8 用例、记忆 6 用例、L1 全量（202 项） |
| v0.8.6-preview.2 | 真实组件类型归一化、component_types 诊断、旧窗口默认值升级、表情包过滤；更名 | 真实 Image/Plain 组件接线、旧配置升级、L1 全量（211 项） |
| v0.8.6-preview.3 | 媒体轮独立窗口 + 尾部防抖（20s/60s），基础防抖默认 5s | 媒体窗口/尾部防抖/配置默认，L1 全量（217 项） |
| v0.8.6-preview.6 | 注入改临时内容块（市场审查） | 注入不改 system_prompt，L1 全量（235 项） |
| v0.8.6-preview.5 | 媒体占位不参与判定/标题、被并消息 INFO 计数、小窗口自检告警 | 占位判定/标题回填、follower 计数、自检告警，L1 全量（234 项） |
| v0.8.6-preview.4 | 自检可选「功能闭环」项 + 运行期功能计数 | 闭环项用例（10），L1 全量（227 项） |

---

## 10. 回滚预案

1. **单次功能回滚**：`git revert <commit> && git push origin main`（不改历史）。
2. **市场回滚**：发布上一版本的 `metadata.yaml`（版本号必须更高，市场只认升级）。
3. **数据回滚**：部署前备份
   `data/plugin_data/astrbot_plugin_ctm/ctm.sqlite3`（含 `-wal`/`-shm`）；
   回滚后 schema 只升不降，若新库 `user_version` 高于旧代码会报错 → 用备份替换。
4. **紧急止血**：面板把插件禁用或 `basic.enabled=false`（不会静默：有 WARN）。

---

## 11. 测试记录模板

```markdown
## 测试记录 2026-MM-DD
- 版本 / HEAD：
- 环境：AstrBot x.y.z · Python 3.12 · 平台（webchat/微信）
- L0 静态：✅ / ❌
- L1 单测：Ran ___ tests，__ 跳过，结果 ___
- L2 用例：A1..A3 ___ / B1..B6 ___ / C1..C4 ___ / D1..D6 ___ / E1..E8 ___ / F1..F3 ___
- L3 真机：selfcheck ok=___（门槛 0 个 `[XX]`）/[!!] ___ 项，版本 ___
- L4 故障注入：___
- L5 观察：entries=___ recall_items=___ archive_failures=___
- 数据核对（第 8 节）：___
- 遗留问题 / 回滚决定：
```

---

## 12. 一键脚本（复制即用）

```bash
#!/usr/bin/env bash
# 用法：CTM=... WS=... PY=... APP=... bash ctm_test.sh
set -uo pipefail
cd "${CTM:?}"
echo "== L0 静态 =="
"$PY" -m compileall -q . && echo "compileall OK"
"$PY" -m json.tool _conf_schema.json >/dev/null && echo "schema OK"
echo "== L1 纯标准库单测 =="
PYTHONPATH="$WS" "$PY" -m unittest discover -s tests -p "test_*.py" 2>&1 | tail -5
echo "== L1 全量（需 AstrBot） =="
PYTHONPATH="$WS;$APP" "$PY" -m unittest discover -s tests -p "test_*.py" 2>&1 | tail -5
```

```bash
#!/usr/bin/env bash
# 真机巡检（Key 只在本机 shell）
set -uo pipefail
B="${B:?}"; K="${K:?}"; P="$B/api/v1/plugins/extensions/astrbot_plugin_ctm"
echo "-- version --"; curl -s -H "Authorization: Bearer $K" "$B/api/v1/plugins/astrbot_plugin_ctm" \
  | python -c "import json,sys;print(json.load(sys.stdin)['data']['version'])"
echo "-- selfcheck --"; curl -s -H "Authorization: Bearer $K" "$P/selfcheck" \
  | python -c "import json,sys;d=json.load(sys.stdin);print('ok=',d['ok'],'summary=',d['summary'])"
echo "-- health --"; curl -s -H "Authorization: Bearer $K" "$P/health"
```

---

*维护约定：每次新增功能或新版本，在第 4 节补用例、第 9 节补回归行、第 3.3 节补测试文件说明。*


## M5 / M6 巡检（预览版）

### M5 拓展注册

1. 宿主插件初始化时注册一个候选来源与一个表达微调器；
2. 触发主动扫描，确认拓展候选进入 `/intents`，且仍受静音/每日上限/置信度门约束；
3. 注册一个故意抛异常的来源，确认日志只有 WARN、内置候选仍正常；
4. 调用 `registry.unregister_all()` 后，确认行为回到默认；
5. 未注册任何拓展时，对比开启前后的注入/表达输出（应逐字节一致）。

### M6 平台能力

1. 目标平台分别发送：纯文本、图片、引用回复、文件；
2. 每次发送后请求 `GET /capabilities`，核对 `last.platform`、`image_count`、`file_count`、
   `quote`、`media_count`、`uses_media_window`；
3. 纯文本应为 `uses_media_window=false`，带图/文件为 `true`；
4. 主动发送：在测试会话触发一次，确认只回原会话；无权限平台应记 WARN 且不重复发送；
5. 额外平台（qq_official / telegram）按 docs/PLATFORMS.md 的矩阵逐格勾选，未实测项保持“适配器支持”。
