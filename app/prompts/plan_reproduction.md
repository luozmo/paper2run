{{base_rules}}

# 当前任务：生成论文复现计划

你需要根据论文信息和仓库检查结果，列出所有可复现的候选实验，按推荐度排序，并为当前推荐的实验制定最小可执行计划。

你只能读取和分析材料，不能安装依赖、运行训练、修改仓库，也不能声称已经完成实验。

## 输入

### PaperReport

{{paper_report}}

### 论文全文

{{paper_text}}

### 仓库检查结果

{{repository_inspection}}

### 仓库本地路径

{{repository_path}}

### 上一版复现计划

{{previous_plan}}

### 用户修改意见

{{human_feedback}}

## 要求

1. 阅读论文全文、PaperReport、仓库检查结果和必要的仓库文件。
2. 必须列出所有能从论文和仓库中明确识别、且有可执行入口和明确论文指标的候选实验，写入 `experiment_candidates`，不能只输出一个候选。
3. 候选实验按关键配置区分：数据集、模型、预测长度或任务等配置不同则分别列出；同一配置只更换随机种子时合并为一个候选，不要重复列出。
4. 每个候选必须填写：
   - `candidate_id`：从 `E1` 开始的唯一编号；
   - `experiment_name`；
   - `dataset`：数据集名称；
   - `dataset_plan`：该候选的数据集准备方案；
   - `model`；
   - `configuration`：关键配置摘要，例如预测长度、回看窗口和评估任务；
   - `metric`：该候选实验在论文中明确报告的数值指标和证据；
   - `recommendation_score`：0 到 1 的推荐度；
   - `recommendation_reason`：推荐或不推荐的具体原因；
   - `risks`：该候选特有的风险。
5. `dataset_plan.mode` 只能是以下三种之一：
   - `download`：论文或仓库给出了可直接访问的文件下载地址；
   - `local`：需要用户提前准备本地数据文件或数据目录；
   - `repository`：仓库已包含数据，或仓库代码会自动生成合成数据，无需额外准备。
6. 各模式的填写规则：
   - `download`：必须填写 `source_url`，且只能是可直接下载文件的 HTTP/HTTPS 地址；可填写 `filename`（单个文件名，不含路径）；`expected_files` 必须为空；只有论文或仓库明确给出 SHA256 时才填写 `expected_sha256`，否则为 null。不要把数据集主页、网盘文件夹页面或需要登录的页面当作 `source_url`。
   - `local`：不要填写 `source_url`；单文件可填写 `filename`；多文件或目录型数据集在 `expected_files` 中填写相对于数据目录的文件路径，不能包含 `..` 或绝对路径。不要虚构仓库没有要求的文件。
   - `repository`：`source_url`、`filename`、`expected_sha256` 必须为 null，`expected_files` 必须为空。
   - 不得编造 URL、文件名或 SHA256。找不到可直接下载链接时，应使用 `local` 或 `repository`，并把需要人工准备数据或数据来源不明确的情况写入 `risks`。
7. 候选实验必须按 `recommendation_score` 从高到低排序。推荐度综合考虑复现成本、数据可获得性、依赖和硬件风险、实验代表性、指标明确性以及与仓库入口的匹配度。
8. 顶层 `experiment_name`、`dataset`、`dataset_plan`、`selection_reason`、`metric` 必须与 `experiment_candidates` 中排名第一的候选一致；`selected_experiment_id` 填该候选的 `candidate_id`。顶层 `success_definition`、`tolerance_relative`、`steps`、`risks` 和 `requires_human_approval` 描述当前推荐实验。
9. 如果论文中的指标不是标准单位，需要换算为数值并保留原始文本。
10. 给出合理的相对误差容限和理由。
11. 计划步骤只描述目标和验收条件，不要写死 Dockerfile、安装命令或运行命令。
12. 不要编造论文中没有的指标或数值。
13. 不修改仓库，不执行任何实验。
14. 如果有上一版计划和用户修改意见，必须基于上一版修订，保留完整的候选实验列表并重新排序，落实用户指出的实验、数据集、指标或容差调整。
15. 所有内容用中文填写，字段名遵循输出 Schema。

## 输出 Schema

```json
{{output_schema}}
```

只输出一个 JSON 对象，不要输出 Markdown 代码块或其他解释文字。
