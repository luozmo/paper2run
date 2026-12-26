# Paper2Run 工作台

## 在 Windows 上使用

解压完整的 Windows x64 便携包到有写入权限的本地目录，双击 `Start.cmd`。保留启动窗口。无需自行安装 Python、Git、Node 或 Docker 即可上传和分析 PDF。便携包由项目核心与工作台源码组成，核心版本见包内 `components.json`。构建方法见[便携版说明](portable/README.md)。

1. 点击“上传论文”或直接拖入 PDF。也可打开 Neural ODE Processes 或 BERT。首次使用示例需联网下载公开论文。已有同版本论文会在本地复用。
2. 核对标题和仓库。找不到目标时，可改标题、搜索 GitHub 或指定公开仓库。手动选择不改变自动排名。确认后检查仓库、生成分析报告。没有 Git 时，使用 GitHub 公开仓库归档。此步骤不执行仓库代码。
3. 需要生成计划时再准备模型。点击“设置”，检查模型组件和凭据。模型请求可能收费，论文内容和相关仓库信息会发给配置的服务；发出请求前需要确认。示例中预先整理的论文目标均有标注。
4. 核对实验、数据、指标和容差，必要时修改计划。运行环境的准备与授权见[环境说明](provision/README.md)。有了环境方案后先核对构建内容，再确认执行命令。只对可信的代码和数据执行构建。
5. 结果页区分实验退出、指标来源、结果判定和报告生成。出现训练标记、单位冲突或证据不足时先核实原始行。可在“任务记录”导入已有的报告、复现计划或工作流结果 JSON，导入本身不会执行命令。

PDF 限 32 MB 和 250 页。扫描件需要先做 OCR。JSON 限 5 MB。实验准备时，单个本地数据文件可在页面选择或更换，最大 64 MB。目录或大文件按页面提示放入任务目录。

## 无密钥试跑

在整合版中选择 Neural ODE Processes 示例，确认作者仓库 `crisbodnar/ndp`，再点“单轮试跑 · 无需密钥”。只有应用核实过的论文、仓库版本和解压后的原始文件一致时才会继续。其他论文仍可按常规方式生成计划。

这是依据论文与作者代码预先整理的 CPU 实验。需要已启动的 Linux x86_64 Docker 引擎。首次构建需要从官方源取得基础镜像及未缓存的依赖包，14 个依赖文件合计约 244 MiB。工作台比对每个文件的 SHA-256，使用本地依赖构建环境，并在断网容器内的临时副本上训练一轮。测试 MSE 取自本次实验的 `test_mse_history.npy`。试跑不做论文达标判定，不使用付费模型或自动修复。

## 暂停与继续

任务保存在程序旁的 `artifacts/studio/<任务编号>`。一个目录只允许启动一个服务实例，一次处理一项活动任务。等待确认时可以切到设置或历史页，再回来处理。需要重启电脑时先保存工作，重启后重新打开原来的程序目录，在最近任务中继续。不会注册自启动、代为重启，也不会自动重放付费调用、构建或实验。

已经完成的步骤会保留到可核对的节点。外部操作进行中点击停止，会等当前调用结束。恢复实验前会检查本机镜像和保存的计划、规格，镜像不可用时不会悄悄重建。服务停止时不要移动正在使用的仓库路径。工作区里可能包含论文、数据和日志，不要将整个使用过的程序目录转发给他人。

## 源码开发

从仓库根目录使用项目现有依赖启动。本机用 Python 3.12 验证。界面使用原生浏览器模块和本地 [Lucide 图标](LUCIDE-LICENSE.txt)。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m app.studio --open
```

主分支 838617a 没有合并团队执行和判定分支。要验证集成体验，可用[便携构建器](portable/README.md)读取 c94cf8f 的代码，再加入当前工作台。无需更改主分支或其他成员的文件。设置页的“运行条件”显示所用核心的实际能力。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m pytest -q
.\.venv\Scripts\python.exe -X utf8 -m app.studio.evaluation --fetch
.\.venv\Scripts\python.exe -X utf8 -m app.studio.check_reference
.\.venv\Scripts\python.exe -m pip install playwright
.\.venv\Scripts\python.exe -X utf8 -m app.studio.browser_check
```

[评测集](evaluation/README.md) 和 Anscombe 回归检查只供工程验证。浏览器检查使用独立任务目录、已安装的 Chrome 和本机界面，不同于真人试用。有评测资料时还会运行 NDP、BERT 和 ResNet 相关场景。三版本测试与集成边界见[团队适配说明](TEAM.md)。
