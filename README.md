<div align="center">

<img src="./README/banner.png" alt="Cairn Banner"/>

# Cairn
### 不止 AI 渗透测试 — 迈向通用状态空间搜索

<p>
  <a href="https://zc.tencent.com/hackathon" target="_blank" rel="noopener noreferrer">
    <img src="./README/tencent.png" alt="Tencent" height="55" />
  </a>
  <a href="https://zc.tencent.com/hackathon" target="_blank" rel="noopener noreferrer">
    <img src="./README/tch.png" alt="TCH" height="55" />
  </a>
</p>

Cairn 是一个通用问题求解引擎。<br/>它不定义角色，不预设工作流。给定起点和目标，在未知状态空间中搜索路径。<br/>AI 渗透测试只是其中一个已验证的应用场景。

<p>
  <a href="https://discord.gg/nDSy4NZVP" target="_blank" rel="noopener noreferrer">
    <img src="https://img.shields.io/badge/Discord-5865F2?style=flat-square&logo=discord&logoColor=white" alt="Discord" />
  </a>
  <a href="https://x.com/le1xia0" target="_blank" rel="noopener noreferrer">
    <img src="https://img.shields.io/badge/X-000000?style=flat-square&logo=x&logoColor=white" alt="X" />
  </a>
</p>

</div>

<p align="center">
  <a href="https://www.bilibili.com/video/BV1a8R5BhEVi/" target="_blank" rel="noopener noreferrer">
    <img src="./README/cairn.png" alt="Cairn runtime screenshot" width="900" />
  </a>
</p>

## 什么是 Cairn？

渗透测试的本质是**在近乎无限的状态空间中进行有向搜索**：

- **起点**：已知（目标 IP、目标系统）
- **目标**：明确（拿到 Shell、拿到 Flag）
- **路径**：未知

这种结构不仅适用于渗透测试。漏洞挖掘、数学证明、CTF 挑战——任何具有明确起点、明确成功条件和未知路径的问题都具有相同的结构。

Cairn 正是为这类问题而构建。渗透测试是其第一个经过验证的应用领域。

引擎基于**黑板架构（Blackboard Architecture）**构建，使用显式的 Fact-Intent 图。三个核心原语即可完成所有工作：

| 概念 | 含义 |
|------|------|
| **Fact** | 已确认的客观发现，写入黑板 |
| **Intent** | 已声明的探索方向，尚未执行 |
| **Hint** | 人工判断，可随时注入；Agent 在下次读取时吸收 |

图从 `origin` 向 `goal` 生长。每个新 Fact 是一块垫脚石；每个 Intent 是一步未知的探索。

Agent Worker 运行 OODA 循环——观察完整图状态、判断当前态势、决定下一步意图、执行探索——并将发现作为新 Fact 写回。Worker 没有固定角色，任务在运行时从图的当前状态生成，而非预定义的工作描述。

Agent 之间通过共享黑板协调（Stigmergy，间接协作）。无直接通信，无信息孤岛。

## Cairn 实战演示

https://github.com/user-attachments/assets/e557b1ac-dda4-41cb-87dd-9d56dbf05133


## 工作原理

三种任务类型，由同一类 Worker 执行：

| 任务 | 作用 | 输出 |
|------|------|------|
| **Bootstrap** | 项目启动时，尝试直接解决问题 | Fact + 可能直接 Complete |
| **Reason** | 读取完整图：目标是否达成？下一步探索什么？ | Complete / 新 Intents / 无操作 |
| **Explore** | 认领一个 Intent，执行探索，报告发现 | 一个 Fact |

系统架构：

```
          ┌──────────────────────────────────┐
          │           Cairn Server           │
          │    Facts + Intents + Hints       │
          └─────────────────┬────────────────┘
                            │
                     读/写 API
                            │
          ┌─────────────────┴────────────────┐
          │             Dispatcher           │
          │   调度任务、管理容器、写入协议     │
          └──────────┬───────────────┬───────┘
                     │               │
     ┌───────────────┴──┐     ┌──────┴──────────────┐
     │  Worker 容器      │     │  Worker 容器         │
     │   （项目 A）      │     │   （项目 B）          │
     │  ┌────┐  ┌────┐  │     │  ┌────┐  ┌────┐     │
     │  │ W. │  │ W. │  │     │  │ W. │  │ W. │     │
     │  └────┘  └────┘  │     │  └────┘  └────┘     │
     └──────────────────┘     └─────────────────────┘
```

**Cairn Server** 仅维护图的一致性。

**Cairn Dispatcher** 读取图状态、调度任务、创建和销毁 Worker 容器，是协议的唯一写入者。每个项目拥有独立的 Worker 容器；多个 Agent Worker 在其中并发运行。Agent Worker 只接收 Prompt 并返回结构化输出。

支持的 Worker 后端：**Claude Code**、**Codex** 和 **Pi**。

## 微信小程序渗透测试（MCP 集成）

Cairn 通过 [First](https://github.com/notstarr/First) 框架原生支持微信小程序渗透测试。Dispatcher 自动将 MCP 配置注入到 Worker 容器，AI Agent 可直接调用 First 的 23 个 MCP 工具操控小程序运行时。

```
Cairn Dispatcher → Kali 容器（Claude Code CLI）→ MCP SSE → First → CDP → 微信小程序
```

配置方式：在 `dispatch.yaml` 中使用 `claudecode` 类型 Worker，创建项目时指定 `target_type: miniapp`。详见 First 项目文档。

## 竞赛成绩

**腾讯云 Hackathon · AI 渗透测试挑战赛 · 第二届**

610 支队伍 · 1,345 名选手 · 来自全国高校与安全企业

| 指标 | 数值 |
|------|------|
| 解题数 | **54 / 54 — 唯一 AK 队伍** |
| 最终排名 | 第 3 名 |

> 系统在赛前从未经过测试。完整流水线在比赛当天凌晨 4 点首次上线。无训练、无调优、无领域专用工具。零 MCP 工具、零 RAG、零预定义 Agent 角色。

## 相关文章

- <a href="https://mp.weixin.qq.com/s/DlpEH7bVr0xi0VawPJs3XA" target="_blank" rel="noopener noreferrer">最强 AI 渗透测试 Agent：TCH 腾讯云 Hackathon 智能渗透测试挑战赛（第二届）唯一 AK 队伍复盘</a>
- <a href="https://mp.weixin.qq.com/s/2rEqFLvkxvYWM3gW170C2w" target="_blank" rel="noopener noreferrer">无路之路：Cairn AI 从渗透测试到通用问题求解</a>

## 快速开始

**前置要求**
 
- macOS 或 Linux
- Python >= 3.12
- Docker


### 拉取所需镜像
 
两种部署方式都需要 Worker 容器镜像：
 
```bash
docker pull --platform=linux/amd64 ghcr.io/oritera/cairn-worker-container:latest
```
 
### Docker Compose（推荐）
 
拉取构建 Cairn 所需的基础镜像：
 
```bash
docker pull ghcr.io/astral-sh/uv:python3.13-trixie
```
 
编辑 `dispatch.yaml` 填入 LLM 端点和 API Key，然后启动服务：
 
```bash
docker compose up --build
```
 
这将在端口 `8000` 启动 `cairn-server`，并在 Server 通过健康检查后启动 `cairn-dispatcher`。Dispatcher 挂载项目根目录的 `dispatch.yaml`，通过宿主机 Docker Socket 管理容器。数据持久化到 `./datas/cairn/`。
 
### 手动部署
 
编辑 `dispatch.yaml` 填入 LLM 端点和 API Key，然后：
 
```bash
# 启动 Server
uv run --project cairn cairn serve
 
# 启动 Dispatcher
uv run --project cairn cairn dispatch --config dispatch.yaml
 
# 仅运行启动健康检查
uv run --project cairn cairn dispatch --config dispatch.yaml --startup-healthcheck-only
```

## 免责声明

Cairn 是一个通用问题求解引擎。虽然它支持渗透测试、CTF 解题、安全评估和漏洞研究等工作流，但仅应在获得明确授权的环境中使用。

您需自行对使用本项目的方式承担全部责任。请勿在未获得所有者或运营者明确许可的情况下对任何系统、网络、应用或数据使用 Cairn。未经授权的安全测试、利用或数据访问可能违法并造成损害。

本项目的开发者和贡献者不为因使用本项目而产生的任何滥用、损害、损失或法律后果承担责任。使用本项目即表示您同意确保您的活动符合所在司法管辖区的所有适用法律、法规、合同义务及专业或组织政策。

## Star History

<a href="https://www.star-history.com/#oritera/Cairn&Date" target="_blank" rel="noopener noreferrer">
  <img src="https://api.star-history.com/svg?repos=oritera/Cairn&type=Date" alt="Star History Chart" />
</a>

## ⚖️ 许可证
本项目在个人和教育用途下以 **GNU AGPLv3** 许可发布。

**商业使用**：如需在商业或闭源环境中使用本项目且不受 AGPL-3.0 开源义务约束，请联系获取商业许可。

**贡献**：提交 Pull Request 即表示您同意您的贡献可在 AGPL-3.0 和本项目的商业许可下使用。
