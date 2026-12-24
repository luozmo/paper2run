# 多论文评测

四篇真实 PDF，每篇三轮。项目在三篇有链接的论文中首选命中作者仓库，另一篇 ResNet 没附作者仓库链接，离线模式三轮都找不到它。**首选准确性为 3/4，候选排名的重复一致性为 4/4。** 这个小样本仅验证从 PDF 文字和链接出发的离线流程。它无法估计 GitHub 联网检索质量或论文实验复现率。

## 重跑与查证

在已装好项目依赖的源代码根目录运行。首次带 `--fetch` 下载固定版 arXiv PDF 和 GitHub 代码快照。之后离线执行第二条命令即可。两条命令都会运行评测，每次保留独立批次。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m app.studio.evaluation --fetch
.\.venv\Scripts\python.exe -X utf8 -m app.studio.evaluation --repeats 3
```

默认目录为 `artifacts/evaluation/`，可用 `--root` 改到另一目录。资料和生成物均留在本机。每轮重新读取 PDF、从链接生成候选、排序，解压相同版本的源代码快照做静态检查。程序不会把参考仓库注入候选，也不运行第三方仓库代码。命中后，模拟用户选中已知作者仓库，调用真实分析管线完成检查与报告导出。

- `papers/<id>.pdf` 与 `sources/<id>-<commit>.zip` 为固定输入。论文 SHA-256、仓库提交、实验与参考指标定义见 [cases.py](cases.py)。
- `summary.json` 是最新汇总。各轮 `evidence` 指向 `batches/<批次>/<id>/<轮次>/`。每批另存一份汇总，记录输入及分析代码指纹、Python 和 PyMuPDF 版本。
- 每轮有 `candidates.json` 与 `check.json`。完成检查的案例另有 `result.json`、`report/report.md` 和 `report/report.docx`。如 `inspection_error` 非空，请检查该轮未完成原因。
- 评测以论文为单位。每阶段只对有独立参考答案且可判断的案例计分。三轮全对才记正确，任一轮出错记错。缺失且无法独立判断的轮次单列。重复一致指同一案例至少两次可判，且该阶段观察值和状态完全相同。仓库发现比较完整候选顺序。

## 样本、依据与结果

初始样本均明确提供代码链接，先得到 3/3。为检验无直接链接时的行为，再加入 ResNet。以下参考数值全部来自原文，不是本地实测。

| 案例 | 仓库参考依据 | 选定实验与论文目标 | 本地观察 |
| --- | --- | --- | --- |
| [NDP](https://arxiv.org/pdf/2103.12413v2) | 第 2 页 [crisbodnar/ndp](https://github.com/crisbodnar/ndp/tree/42f6a5a33364d5c8fe01d984260ee67057ffb26e) | 第 7 页表 1，NDP 的 Sine 回归，MSE 为 0.0209，表值 2.09 需乘 10⁻² | 首选命中。提取 10 个依赖、10 条命令、1 个入口 |
| [Attention](https://arxiv.org/pdf/1706.03762v7) | 第 10 页 [tensorflow/tensor2tensor](https://github.com/tensorflow/tensor2tensor/tree/bafdc1b67730430d38d6ab802cbd51f9d053ba2e) | 第 8 页表 2，Transformer big 在 WMT 2014 英译德的 BLEU 为 28.4 | 首选命中。提取 28 个依赖、5 条命令、2 个入口 |
| [BERT](https://arxiv.org/pdf/1810.04805v2) | 第 2 页 [google-research/bert](https://github.com/google-research/bert/tree/eedf5716ce1268e56f0a50264a88cafad334ac61) | 第 7 页表 2，BERT Base 单模型在 SQuAD 1.1 开发集的 F1 为 88.5 | 首选命中。提取 1 个依赖、9 条命令、4 个入口 |
| [ResNet](https://arxiv.org/pdf/1512.03385v1) | 论文未给仓库链接。[第一作者仓库说明](https://github.com/KaimingHe/deep-residual-networks/blob/a7026cb6d478e131b765b898c312e25f9f6dc031/README.md)列有对应论文及模型 | 第 6 页表 3，ResNet-50 十裁剪 ImageNet 验证集 Top-5 错误率为 6.71% | 三轮都未命中，未自动下载或分析错误仓库 |

四篇共 12 次 PDF 分析，9 次完成静态检查和报告导出。命令数量仅表示解析输出。**数据集计划、实验执行、指标提取与复现判定四阶段各有 4 个待评案例，当前可判断数均为 0。** 离线流程没有调用 DSH，也未启动 Docker、下载训练集或实际训练这些模型。首批还发现 Attention 误取版权文字及 BERT 标题截断，工作台改进标题选择后，同一批输入已通过复查。

## 补评团队实际记录

复制脱敏的工作区到独立目录，按 `<目录>/<案例 id>/<轮次>/` 整理。案例 id 为 `ndp`、`attention`、`bert` 或 `resnet`。每轮保留 `result.json`、`planning/reproduction_plan.json`、`reproduction/result.json` 中实际存在的文件。评测程序只读固定文件，不执行 JSON 内的命令或访问其中的路径。

每轮放一份独立标注的 `reference.json`。以下仅为**字段示例**，其中实验名称、日志内容、实测值、容差均须按独立证据填写，不可照用或直接复制待评分程序的判断。

```json
{
  "case": "ndp",
  "evidence": "已人工核对的命令记录、测试集与日志行位置",
  "experiment": "NDP Sine",
  "dataset": "Sines",
  "mode": "repository",
  "tolerance": 0.05,
  "run": "success",
  "execution_verified": true,
  "unit": null,
  "value": 0.021,
  "line": "test MSE=0.021"
}
```

```powershell
.\.venv\Scripts\python.exe -X utf8 -m app.studio.evaluation --review artifacts/evaluation/manual
```

输出 `external-summary.json` 与离线汇总分开。标注前核对原论文版本、仓库、模型、数据集划分、指标统计方式与单位。同一目录只放条件一致的重复运行。无实测时省略 `run`、`execution_verified`、`unit`、`value` 和 `line`。参考值用上述统一量纲，百分制按 88.5 或 6.71 记录。该入口按单项指标比较，原论文多次平均不能用任一轮训练值代替。

| 阶段 | 打分依据 |
| --- | --- |
| 仓库发现 | 优先按工作区 `discovery.json` 的自动候选数组评分，空数组记未命中。没有该文件时读取 `result.json` 的 `repo_candidates`。不按用户最终选择计分 |
| 数据集计划 | 仓库、实验名、数据集名与准备方式。评分采用精确名称，评测前统一命名，划分和配置需另核 |
| 实验执行 | 人工核对真实命令、数据和产物后填 `execution_verified`。检查实际状态及成功时的退出码 |
| 指标提取 | 仅在核对同名实验、成功状态与退出码为零后，比较指标名、独立实测值、单位、来源类型与完整日志行。失败执行、缺少执行记录和未接入阶段不计入后续分母 |
| 复现判定 | 按原文目标、独立实测值及预设相对容差重算。再次检查比较项引用的指标名称、数值、单位及原始日志行，并核对分项和总判定。指标提取错误导致的连带误判仍按整条链路计错 |

## 合成日志回放

这组受控输入专门检验第二部分指标提取与判定的边界。必须提供含第二部分实现的可信项目副本。使用独立命令执行，避免和当前分支加载到同一个 Python 进程。

```powershell
.\.venv\Scripts\python.exe -B app/studio/evaluation/replay.py <含第二组模块的仓库目录>
```

在提交 `c94cf8f` 上，以 5% 相对容差检查 6 条模拟日志。普通测试值、缺失指标和明确未达标三例通过。另三例暴露了训练集与评测集混淆。两例测试值先出现，训练值在末尾，提取到了末行训练值，导致达标被判成未达标。一例只有训练行，竟被判定达标。回放输入、提取原文、预期和实际判定、模块指纹见 `artifacts/evaluation/synthetic/summary.json`。**这三处是指标来源错误引起的连带判定差异，不能据此推断判定器本身的独立错误率。** 建议第二组加入数据划分识别与歧义处理后重跑这六例。
