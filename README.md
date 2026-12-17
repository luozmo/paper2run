# Paper2Run

Paper2Run 是一个面向计算机学生的论文复现信息助手。输入论文 PDF 后，系统会使用 DeepSeek Harness（DSH）Agent 抽取论文信息，检索并获取 GitHub 仓库，解析依赖与运行入口，比较论文和仓库的实验条件，生成经过 Pydantic 校验的 JSON、Markdown 和 Word 报告、复现计划与环境方案，并在受控 Docker 构建流程中提供进度回显、人工确认和可插拔的实验执行工作流接口。

# 一、安装与使用

## 1. 获取代码

```bash
git clone https://github.com/luozmo/paper2run.git
cd paper2run
```

## 2. 环境要求

- Python 3.10+
- Git
- Node.js 24.9+
- Docker Desktop
- DeepSeek API Key
- DeepSeek Harness SDK
- GitHub 网络访问
- 可选：`GITHUB_TOKEN`，用于提高 GitHub API 速率限制
- Windows x64、Linux 或 macOS

当前开发环境为 Windows x64。

### 首次使用配置清单

1. 准备 Python 3.10+、Git 和可以运行 `docker info` 的 Docker Desktop；Node.js 24.9+ 可由 `scripts/setup_runtime.ps1` 自动下载。
2. 执行 `.\scripts\setup_runtime.ps1` 安装项目虚拟环境、本地 Node 和 DSH runtime。
3. 创建 `artifacts/dsh-home-sdk/.credentials.yaml`，填写自己的 DeepSeek API Key（见第 4.3 节）。
4. 如果 Docker 无法直接访问 Docker Hub，按“Docker 镜像拉取与网络配置”设置代理或镜像源。
5. 可选：设置 `GITHUB_TOKEN` 提高 GitHub API 限额；路径、模型或运行时不在默认位置时，设置下方“项目路径配置”表中的对应环境变量。

### 安装 Git 和 Docker Desktop（Windows）

如果尚未安装，可以使用 WinGet：

```powershell
winget install -e --id Git.Git
winget install -e --id Docker.DockerDesktop
```

也可以从官方页面安装：

- Git：https://git-scm.com/downloads
- Docker Desktop：https://www.docker.com/products/docker-desktop/

安装完成后启动 Docker Desktop，并重新打开 PowerShell，验证：

```powershell
git --version
docker --version
docker info
```

`docker info` 能正常返回信息才表示 Docker Engine 已启动。

### Docker 镜像拉取与网络配置

不同网络环境可以选择以下方式之一：

1. **Docker 可以直接访问 Docker Hub**：无需额外配置，验证即可：

```powershell
docker pull hello-world
```

2. **通过本机代理访问外网**：在 Docker Desktop 中单独配置代理：

```text
Settings → Resources → Proxies → Manual proxy configuration
```

HTTP 和 HTTPS 代理填写本机代理客户端实际提供的地址，例如：

```text
http://127.0.0.1:<你的代理端口>
```

端口以本机代理客户端为准，不要直接照抄示例端口。点击 `Apply & restart` 后验证：

```powershell
docker pull hello-world
```

如果 `127.0.0.1` 不可用，可以改为 `http://host.docker.internal:<端口>` 或本机局域网 IP。

3. **使用可访问的 registry mirror**：在 Docker Desktop 的 `Settings → Docker Engine` 中配置，例如：

```json
{
  "registry-mirrors": ["https://你的可达镜像源"]
}
```

镜像源通常只解决基础镜像拉取；Dockerfile 中的 `pip install` 仍需要能访问 PyPI 或相应依赖源。

4. **完全离线**：提前 `docker save` 基础镜像，再在目标机器 `docker load`，或者直接使用已经包含依赖的本地预构建镜像。

环境构建前，Paper2Run 会先检查 `environment_plan.json` 指定的基础镜像：本地存在则直接继续；不存在则尝试 `docker pull`；仍然失败时，会把结果写入 `environment/preflight.json`，由环境 Agent 向用户给出配置代理、使用本地镜像、指定镜像或停止等选项，不再盲目重复构建。

### 按本机实际路径配置 Git 和 Docker

如果 Git 和 Docker 已在 PATH 中，可以直接取得实际路径：

```powershell
$gitPath = (Get-Command git.exe).Source
$dockerPath = (Get-Command docker.exe).Source

Write-Output "Git=$gitPath"
Write-Output "Docker=$dockerPath"
```

为当前 PowerShell 窗口配置：

```powershell
$env:PAPER2RUN_GIT_BIN = $gitPath
$env:PAPER2RUN_DOCKER_BIN = $dockerPath
```

如果可执行文件不在 PATH，直接填写自己的实际路径，例如：

```powershell
$env:PAPER2RUN_GIT_BIN = "你的Git安装目录\cmd\git.exe"
$env:PAPER2RUN_DOCKER_BIN = "你的Docker安装目录\resources\bin\docker.exe"
```

需要永久保存到当前 Windows 用户时，执行：

```powershell
[Environment]::SetEnvironmentVariable(
    "PAPER2RUN_GIT_BIN",
    $gitPath,
    "User"
)
[Environment]::SetEnvironmentVariable(
    "PAPER2RUN_DOCKER_BIN",
    $dockerPath,
    "User"
)
```

设置后重新打开 PowerShell。验证 Paper2Run 读取到了这些路径：

```powershell
.\.venv\Scripts\python.exe -c "from app.config import GIT_BIN, DOCKER_BIN; print('Git:', GIT_BIN); print('Docker:', DOCKER_BIN)"
```

如果 Docker 不在 PATH，也可以手动查找：

```powershell
Get-ChildItem "$env:ProgramFiles\Docker" -Recurse -Filter docker.exe -ErrorAction SilentlyContinue |
    Select-Object -ExpandProperty FullName
```

### Paper2Run 自身 Python 依赖

| 依赖 | 要求 | 用途 |
| --- | --- | --- |
| `deepseek-harness-sdk` | `>=0.2.1rc2,<0.3` | 调用 DSH Agent |
| `pydantic` | `>=2.12,<3` | 数据模型和校验 |
| `PyMuPDF` | `>=1.24` | 读取论文 PDF |
| `httpx` | `>=0.27` | GitHub API 请求 |
| `python-docx` | `>=1.1` | 生成 Word 报告 |
| `pytest` | `>=8.0` | 开发测试 |

### 项目路径配置

路径统一由 `app/config.py` 管理，可用环境变量覆盖：

| 配置项 | 默认路径/值 | 环境变量 |
| --- | --- | --- |
| Node | Windows: `artifacts/dsh-runtime/node/node.exe`；Linux/macOS: `artifacts/dsh-runtime/node/bin/node` | `PAPER2RUN_NODE_BIN` |
| DSH | Windows: `artifacts/dsh-runtime/node_modules/.bin/dsh.cmd`；Linux/macOS: `artifacts/dsh-runtime/node_modules/.bin/dsh` | `PAPER2RUN_DSH_BIN` |
| DSH 凭据目录 | `artifacts/dsh-home-sdk` | `PAPER2RUN_DSH_HOME` |
| DSH Provider | `deepseek-official` | `PAPER2RUN_DSH_PROVIDER` |
| DSH 模型 | `deepseek-v4-flash` | `PAPER2RUN_DSH_MODEL` 或 `--model` |
| DSH Profile | `sdk` | `PAPER2RUN_DSH_PROFILE` |
| DSH 最大输出 Token | `32768` | `PAPER2RUN_DSH_MAX_TOKENS` |
| 请求超时（秒） | `300` | `PAPER2RUN_REQUEST_TIMEOUT_SECONDS` |
| Git | `git`（PATH 中） | `PAPER2RUN_GIT_BIN` |
| Docker | PATH 中 `docker`；Windows 找不到时回退到 `$env:ProgramFiles\Docker\Docker\resources\bin\docker.exe` | `PAPER2RUN_DOCKER_BIN` |
| GitHub API | `https://api.github.com` | `PAPER2RUN_GITHUB_API_URL` |
| GitHub Token | 不写入仓库 | `GITHUB_TOKEN` |

Docker CLI 上下文默认读取 `DOCKER_CONFIG`（未设置时使用 `~/.docker`）；Paper2Run 只复制上下文元数据，不复制登录凭据。

首次运行 DSH 前必须按第 4.3 节创建 `artifacts/dsh-home-sdk/.credentials.yaml`，填入自己的 DeepSeek API Key。该文件和整个 `artifacts/` 目录都不会提交到 Git。

DSH 启动时会自动把项目 Node 目录注入子进程 PATH，不依赖系统 PATH 或 Codex 注入的 Node。

## 3. 准备项目运行环境

### 3.1 一键安装（推荐）

在项目根目录执行：

```powershell
.\scripts\setup_runtime.ps1
```

如果系统没有 Node，脚本会自动下载 Node.js 24.9 到项目内。已有 Node 时可以指定：

```powershell
.\scripts\setup_runtime.ps1 -NodePath "C:\path\to\node.exe"
```

脚本会创建 `.venv`（如果不存在）、安装 Python 依赖、配置项目本地 Node、安装 DSH，并检查 Git 和 Docker。默认目录都相对于项目根目录解析，因此项目克隆到任何路径都可以直接使用；需要自定义 Python 或 Node 时传 `-PythonPath` / `-NodePath`。之后无需激活虚拟环境，直接调用 `.\.venv\Scripts\python.exe`。

### 3.2 手动安装 Python 环境

Windows PowerShell：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

macOS / Linux：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
```

网络较慢时可以使用国内镜像：

```powershell
python -m pip install -e ".[dev]" --index-url https://pypi.tuna.tsinghua.edu.cn/simple
```

## 4. 准备 DSH

DSH 仍在 Developer Preview 阶段。

### 4.1 使用安装脚本

在项目根目录执行：

```powershell
.\scripts\setup_dsh.ps1 -NodePath "C:\path\to\node.exe"
```

脚本会自动完成（默认目录相对于项目根目录，可用 `-InstallDir`、`-DshHome`、`-WorkspaceDir`、`-NodePath` 覆盖）：

- 将 Node.js 24.9+ 配置到 `artifacts/dsh-runtime/node/`
- 创建本地 DSH 目录
- 查找 `pnpm`、`corepack` 或 `npx`
- 安装 `@deepseek-ai/dsh@0.2.1-rc.5`
- 批准原生模块构建
- 重建原生依赖
- 执行 `dsh --version` 验证安装

成功后应看到：

```text
DSH setup completed successfully.
DSH version: 0.2.1-rc.5
```

### 4.2 手动安装

> 创建 `artifacts/dsh-runtime` 用于安装 DSH，创建 `artifacts/dsh-home-sdk` 用于保存本地凭据，并进入 runtime 目录执行后续命令。

```powershell
New-Item -ItemType Directory -Force artifacts\dsh-runtime
New-Item -ItemType Directory -Force artifacts\dsh-home-sdk
New-Item -ItemType Directory -Force artifacts\dsh-workspace
Set-Location artifacts\dsh-runtime
```

在 `artifacts\dsh-runtime\package.json` 创建：

```json
{
  "private": true,
  "type": "module"
}
```

在 `artifacts\dsh-runtime\pnpm-workspace.yaml` 创建：

```yaml
allowBuilds:
  '@deepseek-ai/dsh-subprocess-local': true
  '@google/genai': true
  koffi: true
  node-pty: true
  protobufjs: true
```

安装并验证：

```powershell
pnpm add @deepseek-ai/dsh@0.2.1-rc.5
pnpm rebuild
$env:DSH_HOME = (Resolve-Path ..\dsh-home-sdk).Path
.\node_modules\.bin\dsh.cmd --version
Set-Location ..\..
```

### 4.3 配置凭据

在项目根目录创建：

```text
artifacts/dsh-home-sdk/.credentials.yaml
```

内容：

```yaml
version: 1
refs:
  DEEPSEEK_API_KEY: "sk-你的真实Key"
```

注意：

- `artifacts/` 已被 `.gitignore` 忽略
- 不要提交 API Key
- DSH 使用标准 `sdk` profile
- `sdk-minimal` 不读取 `.credentials.yaml`

## 5. 运行一次完整论文分析

在项目根目录执行：

```powershell
.\.venv\Scripts\python.exe scripts\run_paper.py path\to\paper.pdf
```

指定任务 ID：

```powershell
.\.venv\Scripts\python.exe scripts\run_paper.py `
  path\to\paper.pdf `
  --job-id demo-paper-001
```

指定模型：

```powershell
.\.venv\Scripts\python.exe scripts\run_paper.py `
  path\to\paper.pdf `
  --job-id demo-paper-001 `
  --model deepseek-v4-flash
```

手动指定 GitHub 仓库，覆盖自动发现结果：

```powershell
.\.venv\Scripts\python.exe scripts\run_paper.py `
  path\to\paper.pdf `
  --job-id demo-paper-001 `
  --repo-url https://github.com/owner/repository
```

生成复现计划、环境方案并执行环境构建：

```powershell
.\.venv\Scripts\python.exe scripts\run_paper.py `
  path\to\paper.pdf `
  --job-id demo-paper-001 `
  --build-environment
```

启用实验执行主流程：

```powershell
.\.venv\Scripts\python.exe scripts\run_paper.py `
  path\to\paper.pdf `
  --job-id demo-paper-001 `
  --run-experiment
```

查看帮助：

```powershell
.\.venv\Scripts\python.exe scripts\run_paper.py --help
```

命令会依次完成论文抽取、仓库发现与获取、仓库检查、参数比较和报告生成；启用后会继续生成复现计划与环境方案，并运行受控的环境构建 Agent。环境构建会读取 `environment_plan.json` 中的 `build_context`；生成环境计划时会自动将其校正为相对于环境目录、指向仓库根目录的路径，并通过 `--file` 指定环境目录中的 `Dockerfile`。

候选仓库排序会综合考虑论文标题相似度、官方实现声明、作者匹配和显式 URL 证据；论文脚注中的低相关数据或工具仓库不会仅凭显式 URL 压过匹配度更高的代码仓库。

默认会在标准错误实时回显关键阶段，完成后在标准输出打印简洁摘要，不再输出完整 JSON。完整运行记录保存在 `workspace/logs/cli.log`。需要机器可读结果时添加 `--json`：

```powershell
.\.venv\Scripts\python.exe scripts\run_paper.py `
  path\to\paper.pdf `
  --job-id demo-paper-001 `
  --json
```

使用 `--json` 时，标准输出只包含完整 `PaperReport` JSON，进度与错误仍输出到标准错误。

启用环境构建后，环境 Agent 可以调用 `ask_human` 直接向用户提问。交互终端会显示 DSH 的问题并等待输入；用户的回复会交回下一轮 Agent 继续执行，输入 `/stop` 或直接回车可终止本次环境修复。非交互终端不会阻塞等待，而是暂停并输出待人工处理的问题。DSH 与用户的问答会记录在 `workspace/logs/cli.log` 和 `environment/agent_events.jsonl`。

在交互式终端中还有两个人工确认节点：

1. **仓库选择确认**：自动发现候选仓库后、克隆之前显示前 10 个候选及其状态和置信度。即使 DSH 从论文中识别到了仓库地址，也仍会进入确认；只有显式传入 `--repo-url` 才跳过。输入 `y` 使用推荐仓库，输入编号选择其他候选，输入 `n` 停止。
2. **复现计划确认**：DSH 会把所有可复现候选实验写入 `experiment_candidates`，按推荐度从高到低排序。命令行默认只显示简洁的一行候选列表（编号、推荐度和实验名）。输入编号只查看该候选详情（数据集、数据准备、模型、配置、论文指标与证据、推荐理由和风险），不会直接确认；输入 `b` 返回候选列表，输入 `y` 在列表页确认第 1 个推荐实验、在详情页确认当前查看的实验，输入 `n` 停止，或直接输入修改意见；系统会把上一版计划和意见交回 DSH 重新生成，最多修订 3 次。选择结果会更新 `reproduction_plan.json` 中的 `selected_experiment_id` 和顶层实验字段。

### 非交互模式

Paper2Run 会根据标准输入是否为交互终端自动判断是否进入非交互模式，不需要额外参数。在 CI、管道或标准输入被重定向的环境中运行下面命令时会进入非交互模式：

```powershell
.\.venv\Scripts\python.exe scripts\run_paper.py `
  path\to\paper.pdf `
  --job-id demo-paper-001 `
  --json
```

如果同一条命令在普通交互式终端运行，系统仍会等待仓库选择和复现计划确认。非交互模式下的行为：

- 仓库选择：自动使用候选列表中排名第一的推荐仓库，不等待输入；
- 复现计划：自动使用按推荐度排序后的第一个候选实验，不等待确认；
- 环境 Agent：不阻塞等待 `ask_human`；如果需要人工回答，流程会暂停并返回 `needs_human`；
- 机器输出：配合 `--json` 时，标准输出只包含完整 JSON，进度仍输出到标准错误；
- 日志记录：在 `workspace/logs/cli.log` 中写明自动选择仓库和自动接受复现计划。

如果是在交互式终端中显式传入 `--repo-url`，则跳过仓库选择提示。


启用 `--run-experiment` 后，环境构建成功会继续进入 `ReproductionWorkflow`，固定执行以下阶段：

```text
数据集准备 → Smoke Test → 最小实验 → 指标提取 → 论文指标判定 → 复现结果报告
```

各阶段通过 `ExperimentSpecBuilder`、`DatasetProvider`、`SandboxRunner`、`MetricExtractor`、`ReproductionEvaluator`、`ReproductionReportRenderer` 协议接入。当前已接入以下上游与数据模块：

- 计划层：DSH 在 `reproduction_plan.json` 的 `experiment_candidates[].dataset_plan` 和顶层 `dataset_plan` 中声明数据准备方式：
  - `download`：直接从 HTTP(S) 地址下载单文件，填写 `source_url` 和可选 `filename`；
  - `local`：使用本地预置文件或目录，填写 `filename` 或 `expected_files`；
  - `repository`：仓库自带数据或代码会自动生成数据，无需额外准备。
- 规格层：`DefaultExperimentSpecBuilder`（`app/reproduction/spec_builder.py`）把 `dataset_plan` 转为安全的 `DatasetRequest`，并组装 `ExperimentSpec`。
- 数据层：`DefaultDatasetProvider`（`app/reproduction/dataset.py`）完成本地文件/目录检查或 HTTP 下载、SHA256 校验、大小限制和 CSV/TSV 行列数统计。

其余尚未接入具体实现的阶段会标记为 `not_configured` 并写入 `workspace/reproduction/result.json`。模块装配入口是 `scripts/run_paper.py` 中的 `_build_reproduction_modules()`。`DefaultExperimentSpecBuilder` 目前已经能生成数据集请求、仓库挂载和基础执行规格；`experiment_command` 的自动筛选仍待实现。

未传入 `--repo-url` 时系统自动发现仓库；传入后使用指定仓库覆盖自动选择结果。同一个 `job_id` 下如果报告文件已存在，渲染器会拒绝覆盖，请使用新的任务 ID 或清理对应任务目录。

## 6. 输出文件

每次任务会生成：

```text
artifacts/dsh-workspace/jobs/<job_id>/
├─ workspace/
│  ├─ paper_text.json
│  ├─ prompt.md
│  ├─ result.json
│  ├─ logs/
│  │  └─ cli.log
│  ├─ report/
│  │  ├─ report.md
│  │  └─ report.docx
│  ├─ planning/、environment/            # 启用复现计划或环境构建时生成
│  └─ reproduction/result.json          # 启用 --run-experiment 时生成
└─ repositories/
   └─ owner--repo/
```

| 文件                     | 说明                                      |
| ------------------------ | ----------------------------------------- |
| `paper_text.json`      | 按页提取的论文文本和 PDF 元数据           |
| `prompt.md`            | 实际发送给 DSH 的完整中文 Prompt          |
| `result.json`          | 包含仓库检查与参数比较的最终报告          |
| `logs/cli.log`         | CLI 阶段进度、Agent 动作与输出路径记录     |
| `report/report.md`     | Markdown 格式分析报告                     |
| `report/report.docx`   | Word 格式分析报告                         |
| `planning/`            | 复现计划与环境方案（按需生成）            |
| `repositories/`        | 自动获取的仓库缓存，不提交 Git            |

## 7. 运行测试

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

当前预期：

```text
140 passed
```

测试覆盖数据模型、PDF 解析、Prompt 安全、DSH Agent、流水线接口、仓库检查、报告生成、数据集准备、实验规格转换和 CLI 串联。仓库发现模块目前通过真实 GitHub 获取和克隆冒烟测试验证。

## 8. 当前已验证能力

已在 RTLScout 论文上完成真实端到端测试：

- 15 页 PDF 全部可解析，约 5.1 万字符
- 自动定位官方仓库 `huawei-csl/rtlscout`，置信度 0.99
- 解析 9 项仓库依赖
- 发现 16 个入口脚本和 20 条运行命令
- 生成 32 项论文与仓库参数对照
- 成功输出 `result.json`、`report.md` 和 `report.docx`
- 完整测试 140 项通过

旧版比较器曾将 32 项 RTLScout 参数全部标记为仓库缺失；当前版本已增加 `run_commands`、argparse 默认值、源码局部变量和中文参数名映射，并将“仓库存在但未解析”与“仓库缺失”分开显示，最新对照结果以重新运行后的报告为准。

# 二、项目与文件说明

## 1. 当前项目结构

```text
paper2run/
├─ app/
│  ├─ __init__.py
│  ├─ config.py
│  ├─ models.py
│  ├─ interfaces.py
│  ├─ approval.py
│  ├─ progress.py
│  ├─ pdf_loader.py
│  ├─ prompt_loader.py
│  ├─ dsh_agent.py
│  ├─ prompts/
│  │  ├─ base_rules.md
│  │  ├─ extract_paper.md
│  │  ├─ plan_reproduction.md
│  │  ├─ plan_environment.md
│  │  └─ reproduction_agent.md
│  ├─ pipeline/
│  │  ├─ __init__.py
│  │  └─ orchestrator.py
│  ├─ repo_discovery/
│  │  ├─ github.py
│  │  ├─ ranking.py
│  │  ├─ service.py
│  │  └─ urls.py
│  ├─ repo_inspection/
│  │  ├─ comparison.py
│  │  ├─ dependencies.py
│  │  ├─ entrypoints.py
│  │  ├─ files.py
│  │  ├─ manifests.py
│  │  ├─ parameter_names.py
│  │  ├─ source_parameters.py
│  │  └─ service.py
│  ├─ reproduction/
│  │  ├─ __init__.py
│  │  ├─ models.py
│  │  ├─ preflight.py
│  │  ├─ builder.py
│  │  ├─ docker_config.py
│  │  ├─ verifier.py
│  │  ├─ agent.py
│  │  └─ workflow.py
│  └─ reporting/
│     └─ __init__.py
├─ scripts/
│  ├─ run_paper.py
│  ├─ setup_runtime.ps1
│  └─ setup_dsh.ps1
├─ tests/
├─ artifacts/                 # 本地运行产物，不提交 Git
├─ data/
├─ pyproject.toml
├─ README.md
├─ CONTRIBUTING.md
└─ .gitignore
```

## 2. 当前处理流程

```text
论文 PDF
  → 按页提取文本
  → DSH Agent 抽取论文信息
  → Pydantic 校验 PaperReport
  → GitHub 仓库发现与候选排序
  → 仓库选择人工确认（交互终端）
  → 获取仓库
  → 解析依赖、入口、运行命令和源码参数
  → 比较论文与仓库实验条件
  → 生成 Markdown/Word 分析报告
  → DSH 生成复现计划
  → 复现计划人工确认或修改
  → DSH 生成环境方案和 Dockerfile
  → 基础镜像预检
  → 环境修复 Agent 与 Docker 构建
  → 可选：ReproductionWorkflow 实验执行主流程
       → 数据集准备
       → Smoke Test
       → 最小实验
       → 指标提取
       → 论文指标比较
       → 复现结果报告
```

`--run-experiment` 启用最后一段实验执行主流程。当前该流程的模块都通过 `ReproductionModules` 注入；`DefaultExperimentSpecBuilder` 和 `DefaultDatasetProvider` 已接入，尚未接入具体实现的阶段会返回 `not_configured`，并写入 `workspace/reproduction/result.json`，不会伪造成功结果。

## 3. 文件说明

| 文件或目录                       | 作用                                                           |
| -------------------------------- | -------------------------------------------------------------- |
| `app/config.py`                  | 管理路径、DSH、Git、Docker 和模型配置                           |
| `app/models.py`                  | 定义 PDF、仓库、依赖、实验参数、证据和报告模型                   |
| `app/interfaces.py`              | 定义仓库发现、检查、运行和复现工作流的跨模块 Protocol            |
| `app/approval.py`                | 定义人工审核取消异常和复现计划审核结果                           |
| `app/progress.py`                | 命令行阶段进度回显和 `logs/cli.log` 日志                         |
| `app/pdf_loader.py`              | 按页读取 PDF 文本、页码和元数据                                 |
| `app/prompt_loader.py`           | 加载中文 Prompt、替换变量并阻止路径穿越                          |
| `app/dsh_agent.py`               | 串联 PDF、Prompt、DSH 调用、计划修订和结果校验                   |
| `app/pipeline/`                  | 串联论文分析、仓库发现、仓库检查和报告生成                       |
| `app/repo_discovery/`            | GitHub 检索、仓库获取、候选排序和官方状态判断                    |
| `app/repo_inspection/`           | 依赖、入口、运行命令、源码参数解析和实验条件比较                 |
| `app/reproduction/`              | 复现环境预检、Docker 构建、环境修复 Agent 和插件化工作流         |
| `app/reproduction/models.py`     | 复现计划（含 `dataset_plan`）、环境方案、RunRequest/RunResult 和 ReproductionResult 模型 |
| `app/reproduction/dataset.py`    | 本地/HTTP 数据集准备、路径安全、SHA256 和 CSV/TSV 行列数校验    |
| `app/reproduction/spec_builder.py` | 将复现计划和 `dataset_plan` 转换为 `ExperimentSpec` / `DatasetRequest` |
| `app/reproduction/workflow.py`   | `ReproductionWorkflow` 和可插拔模块容器 `ReproductionModules`    |
| `app/reporting/`                 | 生成 Markdown 和 Word 分析报告                                  |
| `app/prompts/`                   | 存放论文抽取、复现计划、环境计划和环境 Agent 的中文 Prompt       |
| `scripts/run_paper.py`           | 命令行入口、模块装配、人工确认和主流程编排                       |
| `scripts/setup_runtime.ps1`      | 安装项目本地 Python 环境、Node runtime 和 DSH                    |
| `scripts/setup_dsh.ps1`          | 安装并验证本地 DSH runtime                                      |
| `tests/`                         | 覆盖模型、接口、流程、CLI、仓库检查和复现工作流的测试             |

# 三、协作说明

完整的协作规范见 [CONTRIBUTING.md](CONTRIBUTING.md)。所有成员开始开发前应先阅读该文件。

## 1. 模块边界

| 模块 | 主要目录 | 负责内容 |
| --- | --- | --- |
| 共享契约与流程集成 | `app/models.py`、`app/interfaces.py`、`app/approval.py`、`app/progress.py`、`app/pipeline/`、`app/reproduction/models.py`、`app/reproduction/workflow.py`、`scripts/run_paper.py` | 共享模型、Protocol、人工确认、插件装配和主流程 |
| 仓库发现 | `app/repo_discovery/` | GitHub 检索、仓库获取、候选排序和官方状态判断 |
| 仓库检查 | `app/repo_inspection/` | 依赖、入口、运行命令、源码参数和实验条件比较 |
| 复现环境 | `app/reproduction/` | 基础镜像预检、Dockerfile 修复 Agent、Docker 构建和验证 |
| 数据准备 | `app/reproduction/dataset.py` | 本地文件/HTTP 数据准备、路径安全、SHA256 与 CSV/TSV 行列数校验 |
| 沙箱执行 | `app/reproduction/runner.py` | Smoke Test 和受控沙箱执行（待实现） |
| 指标与判定 | `app/reproduction/metrics.py`、`app/reproduction/evaluator.py` | 指标提取、容差比较和复现判定（待实现） |
| 实验规格 | `app/reproduction/spec_builder.py` | 把复现计划（含 `dataset_plan`）转换为 `ExperimentSpec` 和 `DatasetRequest`（实验命令筛选待补） |
| 报告生成 | `app/reporting/` | 分析报告和复现结果报告渲染 |

每个人应只修改自己负责的模块目录。需要跨模块修改时，先与对应负责人确认。

## 2. 分支与 PR

不要把所有人的修改都直接堆到 `main` 分支。每个模块功能从最新的 `main` 创建独立分支：

```powershell
git switch main
git pull origin main
git switch -c feat/<模块名>
```

推荐分支名：

```text
feat/repo-discovery
feat/repo-inspection
feat/reproduction-workflow
feat/experiment-runner
feat/metrics-evaluator
fix/<问题名>
docs/<文档主题>
```

完成一个可独立评审的小功能后提交 Pull Request。PR 合并前应满足：

1. 只包含当前模块的修改；
2. 不提交 `.venv/`、`artifacts/`、API Key 和运行产物；
3. 单元测试通过；
4. 跨模块改动已经通过共享接口完成。

集成里程碑可以由集成负责人在本地测试通过后直接合并到 `main`，但成员模块开发仍建议通过独立分支和 PR。

## 3. 共享文件单写者规则

以下共享契约和集成文件由集成负责人统一维护：

- `app/models.py`
- `app/interfaces.py`
- `app/approval.py`
- `app/progress.py`
- `app/pipeline/`
- `app/reproduction/models.py`
- `app/reproduction/workflow.py`
- `scripts/run_paper.py`
- `app/prompts/`
- `pyproject.toml`
- `.github/`
- 根目录 `README.md`、`CONTRIBUTING.md`

其他成员需要增加字段、依赖或协议时，先说明需求，由集成负责人修改共享契约并合并后，成员再同步最新 `main`。

## 4. 模块接口与插件接入

模块之间只通过 `app/interfaces.py` 中的协议和 Pydantic 模型交互：

```text
RepoDiscoveryService  → list[RepoCandidate] / Path
RepoInspectionService → RepoInspectionResult / ExperimentComparison
ReportRenderer        → list[Path]
ExperimentSpecBuilder → ExperimentSpec
DatasetProvider       → DatasetResult
SandboxRunner         → RunResult
MetricExtractor       → MetricObservation
ReproductionEvaluator → ReproductionVerdict
ReproductionReportRenderer → list[Path]
```

业务模块不要直接导入另一个业务模块的内部文件。实验执行模块通过 `ReproductionModules` 注入，装配入口在 `scripts/run_paper.py` 的 `_build_reproduction_modules()` 中，业务模块不需要修改主流程。

`DefaultExperimentSpecBuilder` 已实现计划到 `ExperimentSpec` 的转换（包括 `dataset_plan` 到 `DatasetRequest`），但 `experiment_command` 的自动命令筛选仍待后续模块实现。

## 5. 提交前检查

同步主分支：

```powershell
git fetch origin
git rebase origin/main
```

运行完整测试：

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

测试未通过时不要提交。

# 四、待完成工作

## 1. 实验执行链路

- 完善 `ExperimentSpecBuilder` 的实验命令筛选：结合 `RepoInspectionResult.run_commands` 和所选实验配置补齐 `experiment_command`。
- 实现 `SandboxRunner`：受控 `docker run`、挂载限制、超时、日志和退出码收集。
- 执行 Smoke Test 和最小实验，串通 `ReproductionWorkflow`。
- 增加运行时失败后的 Agent 诊断循环，处理环境或实验失败后的自动诊断与修复。

## 2. 指标比较、判定与复现报告

- 实现 `MetricExtractor`：从实验输出或日志中提取要比较的本地指标。
- 实现 `ReproductionEvaluator`：按容差比较本地指标与论文目标，给出复现判定。
- 实现 `ReproductionReportRenderer`：输出复现结果 JSON、Markdown 报告和论文/本地结果对比报告。

## 3. 图形界面与评测

- 实现图形界面，用于论文上传、计划确认、运行进度查看和结果浏览。
- 构建多论文评测集，评估仓库发现、数据集计划、实验执行、指标提取和复现判定的准确性与稳定性。
