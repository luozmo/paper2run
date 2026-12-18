# Paper2Run 协作规范

## 一、模块边界

| 模块 | 目录 | 负责内容 |
| --- | --- | --- |
| 共享契约与流程集成 | `app/models.py`、`app/interfaces.py`、`app/approval.py`、`app/progress.py`、`app/pipeline/`、`app/reproduction/models.py`、`app/reproduction/workflow.py`、`scripts/run_paper.py` | 共享模型、Protocol、人工确认、插件装配和流水线集成 |
| 仓库发现 | `app/repo_discovery/` | GitHub 检索、仓库获取、候选排序和官方状态判断 |
| 仓库检查 | `app/repo_inspection/` | 依赖、入口、运行命令、源码参数解析和实验条件比较 |
| 复现环境 | `app/reproduction/agent.py`、`builder.py`、`preflight.py`、`docker_config.py`、`verifier.py` | 基础镜像预检、Dockerfile 修复 Agent、Docker 构建和验证 |
| 数据准备 | `app/reproduction/dataset.py` | `DatasetProvider` 实现：本地/HTTP 数据获取、路径安全、校验和放置 |
| 沙箱执行 | `app/reproduction/runner.py`、`runtime_agent.py` | `SandboxRunner` 实现：受控执行 Smoke Test 和实验命令 |
| 指标与判定 | `app/reproduction/metrics.py`、`evaluator.py`（待实现） | `MetricExtractor` 与 `ReproductionEvaluator` 实现 |
| 命令规格 | `app/reproduction/spec_builder.py` | `ExperimentSpecBuilder` 实现：把 `dataset_plan` 转为 `DatasetRequest` 并组装 `ExperimentSpec`，筛选已记录的 Python 命令 |
| 报告生成 | `app/reporting/` | 分析报告和复现结果报告渲染 |

每个人只修改自己负责的目录。跨目录修改必须先沟通，由对应负责人完成。

## 二、共享文件单写者规则

以下文件由集成负责人统一定义和维护：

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

其他成员需要增加模型字段、依赖、Prompt 或接口时，先提交 Issue，或在协作群中说明需求，由集成负责人先修改共享契约并合并，之后成员再同步最新 `main`。

## 三、分支和 PR

成员模块开发从最新的 `main` 创建独立分支：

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
feat/experiment-spec-builder
feat/experiment-runner
feat/metrics-evaluator
fix/<简短问题名>
docs/<文档主题>
```

完成一个可以独立评审的小功能后提交 Pull Request。PR 合并前需要：

1. 至少一位成员 Review；
2. GitHub Actions 测试通过；
3. 只包含当前模块相关修改；
4. 不提交 `.venv/`、`artifacts/`、API Key、模型凭据和测试运行产物。

集成负责人可以在本地测试通过后直接合并集成里程碑到 `main`，但成员功能模块仍建议走分支和 PR。

## 四、共享接口

模块之间只通过 `app/interfaces.py` 中的 Protocol 和 Pydantic 模型交互，不直接导入另一个业务模块的内部文件。

现有接口：

```text
RepoDiscoveryService
  → list[RepoCandidate]
  → Path

RepoInspectionService
  → RepoInspectionResult
  → ExperimentComparison

ReportRenderer
  → list[Path]

ExperimentSpecBuilder
  → ExperimentSpec

DatasetProvider
  → DatasetResult

SandboxRunner
  → RunResult

MetricExtractor
  → MetricObservation

ReproductionEvaluator
  → ReproductionVerdict

ReproductionReportRenderer
  → list[Path]
```

模型位置：

- 核心论文、仓库、报告模型：`app/models.py`
- 复现计划、环境、运行和结果模型：`app/reproduction/models.py`
- 审批和取消模型：`app/approval.py`

## 五、实验模块接入方式

实验执行主流程在 `app/reproduction/workflow.py` 中，通过 `ReproductionModules` 显式注入模块：

```python
ReproductionModules(
    spec_builder=MyExperimentSpecBuilder(),
    dataset=MyDatasetProvider(),
    runner=MySandboxRunner(),
    metric_extractor=MyMetricExtractor(),
    evaluator=MyReproductionEvaluator(),
    report_renderer=MyReproductionReportRenderer(),
)
```

装配入口是 `scripts/run_paper.py` 中的 `_build_reproduction_modules()`。接入步骤：

1. 在自己的模块文件中实现 `app/interfaces.py` 中对应的 Protocol；
2. 使用 `app/reproduction/models.py` 中已有的输入输出模型，不另建重复模型；
3. 编写正常输入、缺失数据和异常输入测试，使用 fake 模块，不依赖真实 GitHub、DSH、Docker 或 API Key；
4. 在 `_build_reproduction_modules()` 中注册实现；
5. 运行 `--run-experiment` 验证阶段状态和 `workspace/reproduction/result.json`。

未接入的模块返回 `not_configured`；阶段失败时，依赖它的后续阶段会标记为 `skipped`，不能伪造成功。

`DatasetProvider` 已实现于 `app/reproduction/dataset.py`，默认支持工作区内本地文件/目录校验、HTTP(S) 文件下载、SHA256 和 CSV/TSV 行列数记录；目录型数据集需提前准备好 `expected_files`，暂不自动下载归档。

`ReproductionPlan` 和 `ExperimentCandidate` 已支持 `dataset_plan`，由 DSH 声明 `download`、`local` 或 `repository` 三种数据准备方式。`DefaultExperimentSpecBuilder` 已实现于 `app/reproduction/spec_builder.py`，负责把 `dataset_plan` 转为 `DatasetRequest` 并组装基础 `ExperimentSpec`。命令筛选规则见 `commands.py`，同分候选需要人工选择。

## 六、测试要求

每个模块至少包含：

- 正常输入测试；
- 缺少信息时的测试；
- 非法或异常输入测试；
- 使用 fake 或 fixture，不依赖真实 GitHub、DSH 和 API Key。

提交 PR 前运行：

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

测试未通过时不要提交。

## 七、文档同步

以下文档需要和代码保持同步：

- 用户安装、命令和输出说明：`README.md`
- 模块分工、接口和协作流程：`CONTRIBUTING.md`
- 影响其他成员的接口变更：在 PR 描述中明确说明。

不要把生成报告、运行日志、测试临时目录或 `artifacts/` 中的内容提交到仓库。
