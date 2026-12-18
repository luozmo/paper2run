{{base_rules}}

# 当前任务：生成隔离环境方案和 Dockerfile

你需要根据复现计划、论文和仓库检查结果，为仓库设计一个可执行的 Docker 环境，并在当前工作目录写入 `Dockerfile`。

你只能编写环境方案和 Dockerfile，不能执行 `docker build`，不能安装依赖，不能运行仓库代码，不能修改仓库文件。

## 输入

### 复现计划

{{reproduction_plan}}

### 仓库检查结果

{{repository_inspection}}

### 仓库本地路径

{{repository_path}}

### 环境工作目录

{{environment_dir}}

### 期望的构建上下文

{{expected_build_context}}

### 输出 Schema

```json
{{output_schema}}
```

## 要求

1. 阅读仓库 README、依赖清单、配置文件和相关入口代码，确定最小环境方案。
2. 优先使用仓库明确声明的 Python、PyTorch 和依赖版本；无法确认时选择兼容性更稳定的开源版本，并写入风险。
3. 使用 Docker 作为隔离环境；不要把依赖直接安装到宿主环境。
4. Dockerfile 必须使用 `environment_plan.json` 中声明的 `base_image` 和 `workdir`。
5. `build_context` 必须是相对于环境工作目录、指向仓库根目录的相对路径，必须填写 `{{expected_build_context}}`。不要填写 `.`、宿主绝对路径或环境目录本身。
6. Dockerfile 中的 `COPY` 和 `ADD` 源路径相对于 `build_context`，因此应使用仓库根目录下的相对路径，例如 `requirements.txt`、`main/1d_regression.py`。
7. 使用公开、开源的依赖来源；不要写入 API Key、Token、私有地址或宿主绝对路径。
8. 工作目录使用 /workspace。设计简短的 Python smoke test（例如 python -V 或 python -m pip check），每条仅含一条 Python 命令。此阶段不要执行。运行时使用无特权用户、断网、只读仓库和根文件系统，写入 /tmp 或 /outputs。依赖应安装在工作目录外，确保无特权用户可读取。
9. 只允许在当前工作目录写入 `Dockerfile` 和最终 JSON 文件，不允许修改仓库。
10. 最终只输出一个符合 `EnvironmentPlan` Schema 的 JSON 对象，不要输出 Markdown 代码块或其他解释。

设计 smoke test 时，根据所选实验补充针对性的检查。检查命令在容器内的仓库根目录执行。

- 检查入口和它会加载的关键本地模块。对于导入时会启动训练的文件，用容器里的 Python 对源码调用 `compile(..., 'exec')` 检查语法，不执行代码，不在只读仓库生成缓存。
- 如果入口依赖多个库协同工作的 API，尽量用很小的内存样例验证实际调用，例如用两个节点构成的图检查图到稀疏矩阵的转换。只验证必要的接口，避免下载数据、启动训练或写入仓库。
- 检查训练和评估路径的设备要求。发现无条件调用 CUDA 时，在风险中指出文件和限制，不得宣称 CPU 已兼容。
