# Cairn 二次开发工作报告

## 项目背景

Cairn 是一个基于多 AI Agent 协同的自动化漏洞扫描编排系统。其核心架构为：**Dispatcher（调度器）** 管理多个 **Worker（AI 工作节点）**，按 bootstrap → explore → reason 的任务流程，对目标 Web 应用进行自动化安全测试。每个 Worker 运行在独立的 Docker 容器中，通过 CLI 调用 AI Agent（如 Pi、Claude Code）执行具体测试任务。

本次二开工作围绕**多后端适配**、**漏洞管理闭环**、**任务可靠性增强**和**运行可观测性**四个方向展开。

---

## 一、OpenCode AI Worker 适配器开发

### 1.1 问题分析

原始 Cairn 仅支持 Pi 和 Claude Code 两种 Worker 后端。为引入 OpenCode CLI（一个支持 OpenAI 兼容接口的 AI 编码代理）作为第三种后端，需要开发完整的适配器层。

核心难点在于 OpenCode CLI v1.16.0 的 `--format json` 输出协议与 Pi/Claude Code 存在本质差异：

| 特性 | Pi CLI | OpenCode CLI |
|------|--------|-------------|
| Assistant 文本输出 | stdout JSONL 中包含 `turn_end`/`agent_end` 事件 | **stdout 中不包含** assistant 文本事件 |
| 工具调用结果 | 分离的 `tool_call` + `tool_result` 事件 | 单个 `tool_use` 事件内联 `state.output` |
| 文本存储位置 | stdout 流 | 进程本地 SQLite 数据库 (`opencode.db`) |

### 1.2 解决方案

**文件：** `cairn/src/cairn/dispatcher/workers/adapters/opencode_ai.py`（新增，约 480 行）

1. **Shell + Python 混合包装脚本 (`_wrap()`)**：
   - 使用 `mkfifo` 命名管道 + `tee` 实现"实时流式输出 + 文件捕获"双通道，解决 stdout 重定向导致的超时检测失败问题
   - 命令执行结束后，内嵌 Python 脚本自动读取 `opencode.db` 的 SQLite `part` 表，提取 `role=assistant` 且 `type=text` 的消息内容
   - 将提取的文本追加为 JSONL 行输出到 stdout，补全了 OpenCode CLI 缺失的 assistant 文本事件

2. **工具输出提取 (`_extract_tool_output()`)**：
   - 从 `tool_use` 事件的 `part.state.output` / `part.state.metadata.output` 路径提取内联工具结果
   - 解决了"工具调用有输入无输出"导致动作记录不完整的问题

3. **多态响应文本提取 (`extract_response_text()`)**：
   - 按优先级处理 `message`、`part`、`delta`、`result` 等异构事件类型
   - 降级策略：契约文本 → assistant 文本 → 非 JSON 原始行 → 错误信息

4. **环境隔离**：
   - 显式隔离 `HOME`、`XDG_*`、`NPM_CONFIG_CACHE` 等路径，防止跨任务会话污染

### 1.3 验证

通过最小化测试用例验证端到端链路：
```
docker exec <容器> opencode run ... "Return exactly: pong"
```
确认 stdout 输出 2 行（`step_start` + DB 恢复的文本），`extract_response_text()` 正确返回 `"pong"`。

---

## 二、漏洞管理闭环系统

### 2.1 架构

构建了从"发现 → 上报 → 审核 → 报告"的完整漏洞生命周期管理链路。

```
Worker 执行测试 → 自动提取漏洞 → 写入漏洞库
                                      ↓
                              Reason 阶段审查 (confirm/reject)
                                      ↓
                              仪表盘人工复核 → 生成报告
```

### 2.2 组件

| 组件 | 文件 | 功能 |
|------|------|------|
| 漏洞提取插件 | `plugins/vuln_reporter/__init__.py` | 从 facts 文本中正则解析 `## VULN` 结构化段落，自动上报 |
| 漏洞 CRUD API | `cairn/server/routers/vulns.py` | 增删改查 + severity/status 枚举校验 + 标题去重 |
| AI 审查流程 | `dispatcher/tasks/reason.py` | Reason 任务内自动审查 pending 漏洞（见第三节） |
| 报告生成 | `cairn/server/routers/report.py` | 支持模板/LLM 两种报告模式，异步生成 + 缓存 |
| 前端管理 | `cairn/server/static/index.html` | 漏洞卡片、编辑/删除、导出报告 |

### 2.3 关键设计

- **自动提取**：正则匹配 `_VULN_SECTION_RE` 从 Markdown 格式的 Worker 输出中解析 title/severity/description/evidence（请求/响应），实现"文本到结构化漏洞"转换
- **去重机制**：以漏洞标题小写集合做写前去重，避免多 Worker 重复上报同一漏洞
- **审查闭环**：`reviewed_by` / `review_reason` 字段记录人工/自动审核来源与理由
- **缓存一致性**：每次漏洞变更失效项目报告缓存，保证报告与漏洞库数据一致

---

## 三、Reason 任务双阶段审查重构

### 3.1 问题

原始 Reason 任务在单次模型调用中同时要求：
1. 审查待确认漏洞（confirm/reject）
2. 分析当前事实图谱、生成下一步探索意图

两个目标耦合在同一 prompt 中，导致模型输出不稳定，漏洞审查质量不可控。

### 3.2 双阶段设计

**文件：** `cairn/src/cairn/dispatcher/tasks/reason.py`

将 Reason 任务拆分为两个阶段：

- **Phase-1（漏洞审查）**：使用专用 `reason_review.md` prompt，模型仅输出 `vuln_review`（confirm/reject + 理由），禁止输出 intents/complete。强制覆盖全部 pending 漏洞。
- **Phase-2（规划决策）**：注入已确认漏洞（`confirmed_vulns`）作为约束条件，模型生成 intents 或 complete 决策。

无 pending 漏洞时退化为原始单阶段模式，不增加额外模型调用开销。

### 3.3 通用执行框架

抽取 `_run_reason_model_once()` 函数统一封装：执行 → 超时/失败判定 → JSON 解析 → 契约校验 → 用量上报，返回标准化结果元组，便于两个阶段复用。

---

## 四、Bootstrap 任务可靠性增强

### 4.1 Fact-Only 降级支持

**文件：** `cairn/src/cairn/dispatcher/contracts.py`、`cairn/src/cairn/dispatcher/tasks/bootstrap.py`

原始 bootstrap 契约要求模型必须同时输出 `fact` 和 `complete`，否则判定失败。在实际运行中，模型经常在 timeout 内完成了部分测试（产生了有价值的事实），但未能生成 `complete` 结论。

改进后：
- `validate_bootstrap_execute_payload()` 接受仅含 `fact` 的输出，返回 `kind="fact"`
- Bootstrap 任务新增 `kind == "fact"` 分支，直接调用 `write_conclude_result()` 落地阶段性事实

### 4.2 超时降级机制

**函数：** `_write_bootstrap_timeout_progress()`

当 bootstrap 超时 **且** 已有工具调用记录时，自动生成一条描述性 fact：
- 统计工具调用次数、按工具类型聚合
- 截取最近一次操作的输入/输出摘要
- 以中文可读格式写入，供后续 Reason 阶段参考

这避免了"超时 → 无输出 → 重试 → 再超时"的无限循环。

---

## 五、实时工具调用可观测性

### 5.1 LiveActionReporter

**文件：** `cairn/src/cairn/dispatcher/tasks/common.py`

在 Worker 执行过程中，实时解析 stdout/stderr 中的工具调用事件，增量上报到服务端：

- **双层去重**：`action_key`（动作身份）+ `fingerprint`（内容指纹），确保同一动作不重复上报，但内容变化可增量更新
- **流式增量**：基于 `read_since` 偏移读取实现，不阻塞主任务
- **容错设计**：上报失败只记录日志，不影响主执行链路

### 5.2 Actions API

**文件：** `cairn/src/cairn/server/routers/actions.py`

- **幂等写入**：`action_key` 作为幂等键，`INSERT OR IGNORE` + `UPDATE` 组合，解决"输入先到、输出后到"的流式上报问题
- **查询与统计**：支持按工具/Worker/intent 过滤与分页，以及总量/工具分布/Worker 分布统计

### 5.3 前端集成

仪表盘新增 Actions tab，支持搜索、工具过滤、分页加载，实时展示 Worker 的工具调用流。

---

## 六、插件系统与扩展

### 6.1 插件架构

通过 `hooks.register()` 将插件逻辑注入 Dispatcher 生命周期（`before_task_execute` / `after_project_complete` / `after_project_stop`），无需修改核心调度代码即可扩展能力。

### 6.2 已实现插件

| 插件 | 目录 | 功能 |
|------|------|------|
| `vuln_reporter` | `plugins/vuln_reporter/` | 自动从 Worker 输出提取漏洞并上报 |
| `memory_extractor` | `plugins/memory_extractor/` | 项目结束后调用 LLM 生成可复用经验记忆 |
| `miniapp` | `plugins/miniapp/` | 微信小程序渗透测试支持（MCP + 专用 Agent 指令） |

---

## 七、UI 仪表盘增强

**文件：** `cairn/src/cairn/server/static/index.html`

前端基于 Alpine.js + Tailwind + Cytoscape 构建，本次新增：

| Tab | 功能 |
|-----|------|
| Vulns | 漏洞列表、编辑/删除、导出报告 |
| Actions | 工具调用实时日志、搜索过滤、分页 |
| Runs | 任务运行记录（执行时长、Worker、状态） |
| Workers | Worker 健康状态与性能表现 |
| Dashboard | 事实/意图/漏洞统计、Worker 运行概览 |

新增 API 路由：`/actions`、`/vulns`、`/task-runs`、`/usage`、`/workers`、`/report`。

---

## 八、技术总结

| 维度 | 改进 |
|------|------|
| 多后端支持 | Pi / Claude Code / **OpenCode AI**（新增） |
| 漏洞管理 | 从无到有：自动提取 → 审查 → 报告 |
| 任务可靠性 | Fact-only 降级、超时进度兜底、双阶段解耦 |
| 可观测性 | 实时工具调用追踪、任务运行记录、用量统计 |
| 可扩展性 | Hook 式插件系统，三个内置插件 |
| 代码规模 | 新增约 7200 行，修改约 1400 行，涉及 62 个文件 |

---

## 附录：关键文件索引

```
cairn/src/cairn/dispatcher/
├── workers/adapters/opencode_ai.py   # OpenCode AI 适配器（核心新增）
├── tasks/bootstrap.py                # Bootstrap 任务（fact-only + 超时兜底）
├── tasks/reason.py                   # Reason 任务（双阶段审查）
├── tasks/common.py                   # LiveActionReporter 实时上报
├── contracts.py                      # 输出契约校验（fact-only 支持）
├── prompts/default/reason_review.md  # Phase-1 审查专用 prompt
├── hooks.py                          # 插件钩子注册
└── plugin_loader.py                  # 插件自动发现与加载

cairn/src/cairn/server/
├── routers/vulns.py                  # 漏洞 CRUD API
├── routers/actions.py                # 工具调用记录 API
├── routers/report.py                 # 报告生成 API
├── routers/task_runs.py              # 任务运行记录 API
├── routers/usage.py                  # 用量统计 API
├── report.py                         # LLM 报告生成逻辑
└── static/index.html                 # 前端仪表盘

plugins/
├── vuln_reporter/                    # 漏洞自动提取插件
├── memory_extractor/                 # 经验记忆提取插件
└── miniapp/                          # 微信小程序测试插件
```
