# Paper2Run 本地复现工作台

从项目源码目录运行，浏览器打开 [127.0.0.1:8765](http://127.0.0.1:8765/)。Windows 已安装项目依赖时，双击 [start.cmd](start.cmd) 即可。终端中 Ctrl+C 结束。若端口有人使用，选另一个端口，如 `--port 8768`。一个工作目录只启动一个服务实例。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m app.studio --open
```

本机验证环境为 Python 3.12。前端使用浏览器原生模块及本地 [Lucide 图标](LUCIDE-LICENSE.txt)。页面运行不需要 Node 构建、CDN、前端开发服务器或另一个 API 服务。

## 第一次使用

1. 在工作台右侧打开“选择实验”。选择 B，检查数据来源和相对容差，再点“确认并运行 B”。右侧文件栏可以下载原始观测、已选计划、规格、计算明细和结果。
2. 再选 D，将指标改成决定系数 R²，容差改为 0.001%。检查新版本仍选择 D。四组数据的拟合系数相近，分布差异很大，是否达到本次目标取决于指标与精度。
3. 拖入一份有文字层的 PDF。默认仅在本机读取标题和候选链接，可校正标题或仅导出分析报告。需要联网时再点 GitHub 搜索或获取。系统不会执行仓库文件中的命令来做静态检查。
4. 导入已有的 `planning/reproduction_plan.json` 可复核并导出选择。导入论文分析 `result.json` 可重建报告。导入 `reproduction/result.json` 可直接查看实验状态、原始指标和判定。导入不会执行任何命令，原件可下载。
5. 在“任务记录”中按标题或状态筛选，打开历史结果或等待中的任务。一个服务同一时刻处理一个任务。重启服务会把未结束的任务标成已中断，可以使用原文件新建任务。

PDF 限 32 MB、250 页。没有文字层的扫描件要先做 OCR。JSON 限 5 MB。浏览器刷新不会重复提交，修改团队计划会重新要求确认。外部操作只能在当前调用返回后停止。文件保留在 `artifacts/studio/<任务编号>/`。这里可能包含论文、数据、模型输出和个人路径，分享前请先复核。

## 准备评测案例

工作台自带的本地实算无需下载。输入是 [Anscombe 原刊第 19 页](https://www.sjsu.edu/faculty/gerstman/StatPrimer/anscombe1973.pdf#page=4) 中四组各 11 对观测，数据结构也可参阅 [R 数据说明](https://stat.ethz.ch/R-manual/R-devel/library/datasets/html/anscombe.html)。使用 Python 标准库在 CPU 上拟合，保留截距。原文没有设定容差，默认 0.1% 是本工作台的比较选项。结果只描述该组数据在指定指标上的核对，不代表完整论文复现。

首次联网执行下列命令可取得评测论文和固定提交的源码快照。此后可离线重复评测。工作台刷新后会加载最新汇总。相同仓库的本地静态检查优先采用固定快照，界面展示提交编号。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m app.studio.evaluation --fetch
.\.venv\Scripts\python.exe -X utf8 -m app.studio.evaluation --repeats 3
```

详见[评测协议与真实结果补评方法](evaluation/README.md)。输入快照、运行输出与截图均留在忽略目录，未随 Git 源码分发。

## 团队流程

[联调说明](TEAM.md)记录了三个版本可用的能力。工作台沿用项目的 [DSH 和 Docker 配置](../../README.md)。本地环境菜单只检查运行文件和模块是否存在。上传时选择 DSH 并确认后，模型会接收论文内容，可能产生费用。没有 DSH 时可以完成本地分析、导入和内置实算。

启用模型时依次核对论文、仓库、候选实验、数据集、环境和命令。实验开始前可给出计划修改意见。Dockerfile 改变后要重新确认。仅对已核实的项目同意构建和运行。单个本地数据文件可通过页面选取或更换，最大 64 MB。目录或更大文件按页面标明的位置准备。工作台使用 CPU，未启用自动修复或自动重建。

团队判定按已选计划的容差装配。同名指标可能来自训练输出，查看原始行、数据划分和单位后再引用。执行成功、指标达标和报告成功是独立状态。

## 开发与验证

- `jobs.py` 用任务目录保存状态和事件，后台线程在条件变量上等待有编号的问题。旧问题、重复确认和第二个运行请求均会被拒绝。
- `server.py` 仅监听本机回环地址。前端用同源 JSON 接口、受限的文件下载清单和短轮询。原始文件通过请求体上传。
- `papers.py` 复用 PDF、仓库发现、检查与报告模块。自动排名与用户最终选择分开保存。`team.py` 适配 CLI 装配和共享模型，`quartet.py` 提供独立的本地计算。
- `web/` 包含浏览器页面、样式和图标。图直接使用观测数组和实际拟合值绘制。修改后刷新即可。

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -X utf8 -m app.studio.check_reference
.\.venv\Scripts\python.exe -m pip install playwright
.\.venv\Scripts\python.exe -X utf8 -m app.studio.browser_check
.\app\studio\check-versions.ps1
```

浏览器检查使用已安装的 Chrome 和临时任务库，产物在 `artifacts/studio-browser`。有本地评测集时还会验证 BERT、ResNet、仓库排名和报告下载。跨版本脚本需要本地可解析的三个提交。它在 `artifacts/versions` 中解包独立副本，放入当前模块和测试，逐版运行。不会切换、合并或推送开发分支。
