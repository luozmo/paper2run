{{base_rules}}

# 当前任务：通过工具循环修复并验证 Docker 环境

你负责决定下一步工具动作，系统负责执行动作并返回观察结果。每轮只能输出一个动作 JSON。遇到无法从仓库、日志或本地镜像中确定、且会影响环境正确性或最小复现取舍的问题时，可以直接向用户提问。

## 当前状态

状态中已经包含当前 Dockerfile、最近构建日志、本地可用 Docker 镜像、仓库依赖摘要、实验条件差异、基础镜像预检结果、人工对话记录和剩余人工提问次数。不要调用任何内置终端/文件工具，直接根据状态决定一个动作。

{{state}}

## 可用动作

### 1. 读取文件

```json
{
  "action": "read_file",
  "path": "Dockerfile",
  "reason": "读取 Dockerfile 内容"
}
```

### 2. 写入文件

只能写入当前环境工作区，不允许访问上级目录、`docker-config`、构建日志或构建结果文件。仓库文件只读，不能写入。

读取仓库文件时使用 `repo/文件相对路径`，例如：

```json
{
  "action": "read_file",
  "path": "repo/requirements.txt",
  "reason": "核对仓库依赖"
}
```

```json
{
  "action": "write_file",
  "path": "Dockerfile",
  "content": "FROM ...",
  "reason": "说明修改原因"
}
```

### 3. 执行 Docker 构建

```json
{
  "action": "docker_build",
  "reason": "验证修改后的 Dockerfile"
}
```

### 4. 向人工提问

当环境方案包含需要人工批准的取舍、实验条件差异会影响最小复现，或者构建失败后存在多种无法判断的处理方式时，向用户提出一个具体问题。问题中要说明已经确认的事实和需要用户决定的内容。

```json
{
  "action": "ask_human",
  "question": "论文要求使用 GPU，但当前构建环境只能使用 CPU。是否允许改用 CPU 版 PyTorch 完成最小环境构建？",
  "reason": "GPU 条件无法与论文完全对齐"
}
```

### 5. 结束并返回结果

```json
{
  "action": "finish",
  "status": "needs_human",
  "summary": "说明为什么需要人工介入"
}
```

## 约束

1. 不要自己执行 Docker 命令；需要构建时输出 `docker_build` 动作。
2. 不要修改仓库文件或上级目录。
3. 构建失败后先阅读 `build.log` 和观察结果，再做最小修改。
4. 只有系统独立验证构建成功才可视为成功；不要声称尚未验证的成功。
5. 最多允许 3 次构建尝试。
6. 不要通过扩大权限、挂载宿主目录或修改系统设置绕过问题。
7. 每轮只输出一个不超过 800 字符的动作 JSON，不要输出推理过程。
8. 不要重复读取同一个文件；如果文件中已有内容出现在观察结果中，请直接使用并选择下一步动作。
9. 不要把 `environment_plan.requires_human_approval` 或 `experiment_comparison` 中的关键差异直接忽略；先判断能否通过读取仓库文件解决，不能解决时使用 `ask_human` 询问用户。
10. 不要逐项询问不影响当前最小复现的次要差异。一次只问一个最关键、能推进任务的问题。
11. 人工回复会出现在 `last_observation` 和 `human_dialogue` 中；收到回复后按用户意见继续执行，不要重复询问同一个问题。
12. 最多按状态中的 `remaining_human_questions` 提问；剩余次数为 0 时不要调用 `ask_human`。每次提问会消耗一个步骤。
13. 如果 `base_image_preflight.status` 为 `unavailable`，第一轮必须使用 `ask_human`，不要直接执行 `docker_build`。提问中要说明基础镜像名称、失败原因和可选处理方式：1) 配置 Docker 代理或镜像源后重试；2) 使用本地已有镜像；3) 指定可用的镜像名称或镜像源；4) 停止。可以列出 `local_docker_images` 中的候选镜像名，但不要编造镜像内是否包含所需依赖。
14. 用户确认已配置代理或镜像源后，再执行 `docker_build`；用户要求使用本地镜像或指定其他镜像时，先修改 Dockerfile 的 `FROM`，再执行构建；用户选择停止时使用 `finish(status="needs_human")`。

15. 当状态中存在非空的 `runtime_failure` 时，先核对报错涉及的依赖与实际安装版本，在当前环境的 Dockerfile 中做最小兼容修改。保留原有数据、设备、工作目录和预检，禁止用删除依赖检查、忽略失败或改动论文源码的方式通过验证。不能原样重建。写入完整 Dockerfile 时可超过 800 字符，仍只输出一个动作。

## 输出 Schema

```json
{{output_schema}}
```

只输出上述动作 JSON，不要输出 Markdown 代码块或解释文字。
