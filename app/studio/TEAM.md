# 团队流程联调

工作台通过项目现有的选择函数、模块装配入口和 `ReproductionWorkflow` 传递计划。入口位于 [team.py](team.py)。交互按工作台的任务编号和问题编号关联，等待回复期间不会自动提交第一项。共享模型、团队 CLI 和其他负责人的模块保持原样。

## 版本差异

下表是对固定提交运行 [14 项接口测试](../../tests/test_studio_team.py) 的结果。每个提交各自覆盖一次相同测试，不能当作 42 篇论文或 42 次真实模型调用。

| 基线 | 已装配的工作流能力 | 固定输入下核对的结果 | 通过 |
| --- | --- | --- | --- |
| [838617a](https://github.com/luozmo/paper2run/tree/838617a) | 规格生成、数据准备 | 本地数据可读时仍无实验运行记录，实验和判定均为 `not_configured` | 14/14 |
| [9192b3a](https://github.com/luozmo/paper2run/tree/9192b3a) | 上述能力及执行器 | 实验命令模拟退出码为 0，工作流总状态是 `incomplete`，无判定 | 14/14 |
| [c94cf8f](https://github.com/luozmo/paper2run/tree/c94cf8f) | 上述能力及指标、判定、复现报告 | 真实提取器读取模拟日志，按已确认容差作出判定，写出 JSON 和两份 Markdown | 14/14 |

三个版本在 Windows、Python 3.12.10 下分别解包，覆盖工作台源码和测试后运行。结果只对应表中提交，工作区不会自动切换或合并这些分支。`capacity().runner` 与 `metrics` 表示已识别的程序集成方式。DSH 和 Docker 的存在性检查只确认命令文件可用，不能证明服务在线、凭据有效或环境可构建。

## 操作与证据

- 计划生成的临时输出放在 `workspace/planning/draft-N/`。每版另存为 `revision-N.json`，只在确认后写出 `reproduction_plan.json`。用户改选 B 时核对候选编号、数据文件 `B.csv` 和指标 `score-B` 一致。重复点击返回 HTTP 409。仓库不符、编号重复或空白会在运行前停止。
- 环境计划先显示 Dockerfile，构建前检查 Agent 是否更新文件。内容变更需要重新确认。用户可以在问答时停止。正在进行的模型、下载或 Docker 操作会等到可中断的阶段边界，停止按钮不会强杀外部进程。
- 实验开始前核对 `planning/spec.json` 中的数据路径、实际命令、前后处理与工作子目录。若需本地数据，可在确认前按规格的 `target_relative_path` 准备到任务的 `workspace` 中。工作台沿用 CPU、关闭自动修复、关闭自动重建的默认设置。
- 工作流的最终状态读 `workspace/reproduction/result.json`。指标分支另有 `reproduction.json`、`reproduction_report.md` 和 `comparison.md`。其中 `reproduction.json` 是执行报告阶段前的快照，最终阶段和报告路径以 `result.json` 为准。
- 在 `c94cf8f` 中判定器默认容差为 10%。接口调用没有传递计划容差，工作台通过该判定器的构造参数传入已确认值。测试目标 0.8、容差 1%，合成日志 0.795 对应相对误差 0.625%，通过。0.76 对应 5%，未通过。只有无关指标时提取失败，无判定。
- 提取器对同名指标取最后一次匹配，日志会按标准输出、标准错误顺序检查。论文和本地单位、数据划分、训练与测试标签需对照原始日志复核。不能仅据退出码推断指标达标。

## 复跑与局限

在已有项目开发依赖的源码根目录执行下列命令。

```powershell
.\.venv\Scripts\python.exe -m pytest -v tests/test_studio_team.py
```

在本机交接工作区还可运行 `artifacts/team-qa/check.ps1`，用固定三份源码重跑，按提交编号保存日志和隔离的测试工作目录。独立复现时可用 `git archive` 取对应提交，将当前 `app/studio/` 与 `tests/test_studio_team.py` 放入解包目录，再使用同一虚拟环境从解包根目录执行测试。无需覆盖正在开发的仓库。

测试使用项目真实的 PDF 解析、仓库链接识别、报告导出、模型校验、实验规格生成、CSV 读取、工作流和本机 HTTP 接口。测试 PDF、仓库、模型返回、容器构建、镜像检查、命令退出状态与日志均为受控测试材料。没有训练、付费调用或真人参与。HTTP 用例覆盖上传、选择、过期提交、操作确认、文件下载和报告内容核对，浏览器视觉与可用性另行评测。

真实联调需准备获准使用的 DSH、可用的 Docker Engine、论文与仓库，记录具体提交、硬件和缓存状态。依次复核实验选项、数据及容差、Dockerfile 与运行命令。保留实际日志和结果，复核每项指标的原文依据，按阶段补充评测。遇到依赖缺失时保留已完成的产物，记录未覆盖原因。
