# Cairn 架构文档

## 概述

Cairn 是一个通用的**状态空间搜索引擎**，以 AI 渗透测试为主要应用场景。核心思想：给定起点（Origin）和目标（Goal），在未知状态空间中搜索路径。

架构基于**黑板模型（Blackboard Architecture）**，所有 Agent 通过共享黑板协调，无直接通信，无预定义角色。

---

## 系统总览

```
┌──────────────────────────────────────┐
│           Cairn Server               │
│   FastAPI + SQLite                   │
│   维护 Fact-Intent 图（黑板）         │
│   对外暴露 REST API                  │
└──────────────────┬───────────────────┘
                   │ HTTP REST
┌──────────────────┴───────────────────┐
│           Cairn Dispatcher           │
│   调度主循环（DispatcherLoop）        │
│   读图 → 选 Worker → 分配任务 → 写图  │
│   管理 Docker 容器生命周期            │
└──────┬──────────────────┬────────────┘
       │ docker exec       │ docker exec
┌──────┴──────┐     ┌──────┴──────┐
│ Container A │     │ Container B │
│ (Project A) │     │ (Project B) │
│  Worker W1  │     │  Worker W1  │
│  Worker W2  │     │  Worker W2  │
└─────────────┘     └─────────────┘
```

---

## 核心数据模型（黑板）

| 概念 | 含义 |
|------|------|
| **Fact** | 确认的客观发现，写入黑板后不可变 |
| **Intent** | 尚未执行的探索方向（声明式，待认领） |
| **Hint** | 人类随时注入的判断，下次读取时被 Agent 吸收 |
| **Project** | 一个问题实例，拥有独立的 Fact-Intent 图和 Docker 容器 |

图从 `origin` 出发向 `goal` 生长。每个新 Fact 是一块垫脚石；每个 Intent 是迈向未知的一步。

---

## 组件详解

### 1. Cairn Server

**路径**：`cairn/src/cairn/server/`

- 技术栈：FastAPI + SQLite
- 监听端口：`8000`
- 内置 Web UI（`server/static/`）

**路由模块**：

| 模块 | 职责 |
|------|------|
| `projects` | 项目的增删查改 |
| `intents` | Intent 的认领、写入、状态更新 |
| `hints` | Hint 的注入 |
| `export` | 导出图状态 |
| `api_tokens` | API Token 管理 |
| `settings` | 全局配置 |

**唯一职责**：维护图的一致性，不执行任何 AI 逻辑。

---

### 2. Cairn Dispatcher

**路径**：`cairn/src/cairn/dispatcher/`

每隔 `runtime.interval` 秒执行一次主循环：

```
1. 拉取所有 Project 状态（CairnClient → Server REST API）
2. 对每个活跃 Project，按规则选择 Worker（scheduler/worker_select.py）
3. 通过 ContainerManager 确保 Project 对应容器已启动
4. 向目标 LLM API 发送健康检查请求
5. 通过 docker exec 在容器内运行 Worker 进程（ThreadPoolExecutor 并发）
6. 解析结构化 JSON 输出（output_parser.py + contracts.py）
7. 将 Fact / Intent / Complete 写回 Server
```

**并发控制**（`dispatch.yaml` 中配置）：

| 参数 | 含义 |
|------|------|
| `max_workers` | 全局并发上限（跨所有 Project） |
| `max_running_projects` | 同时活跃的 Project 数量上限 |
| `max_project_workers` | 单个 Project 的 Worker 并发上限 |

**子模块结构**：

```
dispatcher/
├── config.py            # 配置结构（DispatchConfig）
├── contracts.py         # 输出结构的合约验证
├── models.py            # 运行时内部数据结构
├── output_parser.py     # JSON 输出解析
├── prompting.py         # Prompt 构建与渲染
├── prompts/             # Prompt 模板（按 prompt_group 加载）
├── protocol/
│   └── client.py        # CairnClient（封装 Server HTTP 调用）
├── runtime/
│   ├── containers.py    # Docker 容器生命周期管理
│   ├── process.py       # docker exec 进程管理
│   ├── heartbeat.py     # 心跳租约（防止任务被重复认领）
│   ├── cancellation.py  # 任务取消信号
│   └── startup_healthcheck.py  # 启动时 Worker 健康检查
├── scheduler/
│   ├── loop.py          # DispatcherLoop（主调度循环）
│   └── worker_select.py # Worker 选择算法
├── tasks/
│   ├── bootstrap.py     # Bootstrap 任务执行逻辑
│   ├── reason.py        # Reason 任务执行逻辑
│   ├── explore.py       # Explore 任务执行逻辑
│   └── common.py        # 任务公共工具函数
└── workers/
    ├── base.py          # Worker 驱动基类
    ├── registry.py      # 驱动注册表
    └── adapters/
        ├── claudecode.py  # Claude Code 驱动
        ├── codex.py       # OpenAI Codex 驱动
        ├── pi.py          # Pi（OpenAI 兼容）驱动
        └── mock.py        # Mock 驱动（测试用）
```

---

### 3. Worker Container

**路径**：`container/`

- 每个 Project 对应一个长生命周期 Docker 容器（`cairn-dispatch-{project_id}`）
- 容器启动命令：`sleep infinity`（持续运行）
- 实际任务通过 `docker exec` 注入执行
- 多个 Worker 进程在同一容器内并发运行

容器完成后的行为由 `completed_action` 控制：

| 值 | 行为 |
|----|------|
| `stop` | 保留容器，可事后检查状态 |
| `remove` | 立即清理，更干净 |

---

## 三种任务类型

所有任务由同一种 Worker 执行，任务类型决定 Prompt 内容：

| 任务 | 触发时机 | Agent 动作 | 输出 |
|------|----------|-----------|------|
| **Bootstrap** | Project 启动，首次尝试直接解题 | 直接攻击目标 | Fact + 可能直接 Complete |
| **Reason** | 读取全图后判断 | 是否达成目标？下一步探索方向？ | Complete / 新 Intent / 无操作 |
| **Explore** | 认领一个 Intent | 执行具体探索 | 一个 Fact |

---

## Worker 后端

Dispatcher 通过适配层支持多种 LLM 工具后端，在 `dispatch.yaml` 中配置：

| 类型 | 底层工具 | 关键环境变量 |
|------|----------|-------------|
| `claudecode` | Claude Code CLI | `ANTHROPIC_MODEL`, `ANTHROPIC_BASE_URL`, `ANTHROPIC_AUTH_TOKEN` |
| `codex` | OpenAI Codex CLI | `CODEX_MODEL`, `CODEX_BASE_URL`, `OPENAI_API_KEY` |
| `pi` | Pi（OpenAI 兼容接口） | `PI_MODEL`, `PI_BASE_URL`, `PI_API_KEY`, `PI_PROVIDER_API` |

多个 Worker 可混合配置，通过 `priority`（升序，数值越小优先级越高）和 `max_running`（单 Worker 并发上限）调控。

---

## dispatch.yaml 配置结构

```yaml
server: "http://cairn-server:8000"      # Server 地址

common_env:                              # 注入所有 Worker 的公共环境变量
  TSEC_SERVER_HOST: "..."               # 靶机地址
  TSEC_AGENT_TOKEN: "..."               # 靶机 Token

runtime:
  interval: 3                           # 调度循环间隔（秒）
  max_workers: 8                        # 全局并发上限
  max_running_projects: 3               # 同时活跃 Project 数
  max_project_workers: 4                # 单 Project Worker 并发上限
  healthcheck_timeout: 60               # 健康检查超时（秒）
  prompt_group: "default"               # Prompt 模板组

tasks:
  bootstrap:
    timeout: 300
    conclude_timeout: 90
  reason:
    timeout: 300
    max_intents: 2
  explore:
    timeout: 300
    conclude_timeout: 90

container:
  image: "ghcr.io/oritera/cairn-worker-container:latest"
  network_mode: "host"
  completed_action: "stop"

workers:
  - name: "claudecode_deepseek-v4-pro"
    type: "claudecode"
    task_types: [bootstrap, reason, explore]
    max_running: 2
    priority: 0
    env:
      ANTHROPIC_MODEL: "..."
      ANTHROPIC_BASE_URL: "..."
      ANTHROPIC_AUTH_TOKEN: "sk-..."
```

---

## Agent 协调机制

Agent 间**不直接通信**，通过黑板实现间接协调（stigmergy）：

```
Agent Worker 的 OODA 循环：

  Observe  → 读取完整 Fact-Intent 图
  Orient   → 理解当前状态和目标差距
  Decide   → 确定下一步 Intent
  Act      → 执行探索，写入新 Fact
      ↑__________________________________↓
```

心跳租约（`HeartbeatLease`）防止同一 Intent 被多个 Worker 重复认领。

---

## 部署结构

```
docker-compose.yaml
├── cairn-server     (FastAPI, port 8000)
└── cairn-dispatcher (调度进程，挂载 Docker socket)
    └── [动态创建] cairn-dispatch-{project_id}  (Worker 容器)
```

Dispatcher 需要挂载宿主机 Docker socket（`/var/run/docker.sock`）以管理 Worker 容器。
