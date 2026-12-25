# Paper2Run Windows x64 便携版

用户解压完整 ZIP 到可写目录，双击根目录的 [Start.cmd](Start.cmd)。工作台沿用项目入口和端口设置。首次打开和本地处理 PDF 均无需安装 Python、Node、Git 或 Docker。命令行选项和用户数据位置见随包的 [README.txt](README.txt)。

## 构建

在项目根目录使用装好项目依赖的 64 位 CPython 3.12 环境。当前版本还使用 NumPy 的 Windows wheel 中附带的微软 C++ 运行库。默认取工作树中的程序文件。

~~~powershell
.\.venv\Scripts\python.exe -B -X utf8 -m app.studio.portable
~~~

默认生成 artifacts/portable/Paper2Run.zip 和同名的可直接启动目录。重建时用 --label 换名以保留已有用户任务。也可将输出和整个临时构建过程放到其他有足够空间的目录。以下命令通过 git archive 读取受信任的本地团队提交，使用其中的核心代码、提示词和所需脚本，叠加当前工作区的 app/studio。构建过程不切换分支。

~~~powershell
.\.venv\Scripts\python.exe -B -X utf8 -m app.studio.portable --core-ref c94cf8f --output-dir 'D:\Paper2Run发布' --label Paper2Run
~~~

构建器从 [Python 官方发布页](https://www.python.org/downloads/release/python-31210/) 对应的 x64 嵌入包获取解释器。第一次构建需要网络或预先准备同名原始 ZIP。优先读取 artifacts/portable/python-3.12.10-embed-amd64.zip，缺少时使用指定输出目录的缓存。每次解压前比对 [官方 Sigstore 数据](https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip.sigstore) 所列 SHA-256，值为 4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3。这里核对的是发布校验值，未做独立的 Sigstore 信任链验证。

只按白名单收集在用的代码、界面资源、提示词及已安装 wheel 的运行文件。后者逐项核对 RECORD 中的 SHA-256。components.json 记录解释器来源、核心版本和依赖版本。app 直接指定外部 DSH 程序，故包中仅包含 SDK 所需的 Python 文件。PDF 使用文字提取和渲染接口，未携带布局模型。包内不含 .venv、安装器、个人配置、论文、评测快照、测试记录或旧任务。保留空的 artifacts/evaluation 供用户下载后复用。可选模型配置所需的 setup_dsh.ps1、configure.ps1 和 store.ps1 随包提供，构建和启动时均不执行。

## 验证记录

2026-12-25 在 Windows x64 本机验证了工作树和 c94cf8f 两种来源，压缩包均约 36.4 MiB。测试版本使用独立名称，验证结束后删除测试成品。发布时重新构建以取得最新界面。

- 各 ZIP 解压到含中文和空格的临时路径，以临时用户目录和仅含 System32 的 PATH 执行 Start.cmd --check。验证进程不继承开发机密钥或 Python 路径。
- 检查解释器搜索路径均在便携目录内，MSVCP140.dll、VCRUNTIME140.dll、VCRUNTIME140_1.dll 实际从包内加载。
- 在自动分配的本机端口打开首页、提交合成的单页 PDF、确认只导出分析报告，检查 PNG 封面、Word 文档内部 XML 和 Markdown。工作树另以 launch.py --no-open --port 0 启动，访问 /api/home 返回 HTTP 200。
- 新成品再次由干净 ZIP 解压，artifacts 中没有测试数据。两种构建均未安装系统软件、执行环境配置、访问真实凭据或发起模型调用。未在全新 Windows 虚拟机上验收，也未开启浏览器自动弹窗或验证可选外部服务。

~~~powershell
.\.venv\Scripts\python.exe -B -X utf8 -m pytest -q -p no:cacheprovider tests/test_studio_portable.py
.\.venv\Scripts\ruff.exe check --no-cache app/studio/portable tests/test_studio_portable.py
~~~

以上六项单元测试和静态检查通过。覆盖白名单、解释器校验失败、缺失运行文件、写权限不足、历史任务隔离和已有目标保护。
