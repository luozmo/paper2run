# 在 Windows 上准备实验环境

打开工作台的环境设置，点击重新检查。检查本身不会启动 WSL、Docker 或安装程序。能直接使用现有 Docker 的电脑会优先显示“检查 Docker 连接”。连接成功仅代表当前能连到 Linux 服务，下载镜像、构建和运行实验仍要分别确认。

## 第一次准备

1. 根据页面提示启用或更新 Windows 运行组件。系统可能弹出管理员确认窗口。没有管理员权限时可以取消，请管理员协助后重新检查。需要重启时先保存工作，自行重启电脑，再打开工作台。具体操作见微软的 [WSL 安装说明](https://learn.microsoft.com/zh-cn/windows/wsl/install)和[虚拟机平台设置](https://learn.microsoft.com/zh-cn/windows/wsl/install-manual)。
2. 确认“安装 Docker Desktop”后，工作台会下载官方安装包、验证签名，再显示安装窗口。安装范围限当前用户，下载可能需要几百 MB。安装程序由 Docker 提供，Windows Arm 版本目前属于预览。安装前请查阅 [Docker 的系统要求、许可和安装范围](https://docs.docker.com/desktop/setup/install/windows-install/)。
3. 点击“打开 Docker Desktop”，在 Docker 自己的窗口中决定是否接受许可。工作台不会同意协议、创建账号或购买订阅。Docker 显示已启动后，回到工作台检查连接。
4. 如果使用学校或团队的其他电脑，请先核对现有 Docker 连接设置。检查会向当前配置的服务查询版本，可能联网。工作台不更改 [Docker 连接目标](https://docs.docker.com/engine/manage-resources/contexts/)，也不会在这个步骤下载镜像或运行实验。

## 中途遇到问题

| 页面提示 | 处理方法 |
| --- | --- |
| 需要重启 | 先保存工作，方便时自行重启，再打开工作台检查。 |
| 磁盘空间不足 | 请按提示腾出空间并重试。工作台不会替你清理文件。安装或更新 WSL 时为系统盘预留 2 GB、临时文件夹预留 1 GB。安装 Docker 时分别预留 2 GB、3 GB，另为当前用户的安装目录预留 4 GB。同盘合计分别是 3 GB 和 9 GB。这些是工作台的预留量，实际使用量取决于软件版本，后续实验另需空间。 |
| 无法核实签名 | 检查网络、系统时间和 Windows 安全更新。仍然失败时从官网下载，不跳过验证。 |
| 下载中断或等待超时 | 查看安装窗口是否还在进行。完成或取消当前操作后再检查，避免重复启动。 |
| 连接失败 | 确认 Docker 已启动，首次设置和许可提示已处理。使用其他电脑时检查网络和连接配置。 |
| 只能运行 Windows 容器 | 请在 Docker 菜单中切换到 Linux 容器，再次检查。 |
| 组件不完整 | 已发现部分安装记录。请通过官方安装程序修复，工作台不会卸载已有组件或删除数据。 |

## 开发与检查范围

- `probe()` 读取本地程序位置、WSL 安装记录、Windows 服务配置和 Docker 当前连接选择。WSL 系统启动器单独存在不能证明已安装。微软商店版本可通过 [GetPackagesByPackageFamily](https://learn.microsoft.com/en-us/windows/win32/api/appmodel/nf-appmodel-getpackagesbypackagefamily) 查询。虚拟机平台状态参考 vmcompute 服务配置，待重启状态参考 Windows 组件维护标记。两者都是初步判断，无法证明虚拟机真的能启动。工作台也无法确认 Windows 维护期限、企业策略或 Docker 授权是否满足要求。
- 服务端确认一次操作后方可调用 `perform(action, progress)`。它会重新检查当前步骤并拒绝并发。系统操作仅允许微软的 [WSL 安装及更新命令](https://learn.microsoft.com/zh-cn/windows/wsl/basic-commands)或启用 VirtualMachinePlatform 的 DISM 命令。安装 WSL 时不额外安装发行版，启用虚拟机平台时明确指定不重启。不会更改固件、用户组或系统服务启动方式。
- Docker 安装包来自 [Docker 官方文档中的下载地址](https://github.com/docker/docs/blob/main/content/manuals/desktop/setup/install/windows-install.md)，限定 x64 和 Arm64，禁止跳转，限 2 GiB。通过 [Windows 数字签名验证](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.security/get-authenticodesignature) 检查签名状态和发布者。若企业重新签名或客户端无 Docker 官方签名，工作台会停止自动执行。
- `docker_bin()` 供服务端查找可执行文件，支持已有路径和仅当前用户安装目录。不要将它的返回值发给浏览器。连接检查仅查询 [Docker 服务端类型](https://docs.docker.com/reference/cli/docker/version/)，成功结果最多保留两分钟。配置选择发生变化后需重新验证。
- 在项目根目录运行 `.venv\Scripts\python.exe -B -X utf8 -m pytest tests/test_studio_windows.py -q -p no:cacheprovider`。测试拦截进程与下载，模拟签名、安装、许可等待、重启提示和连接结果。本机真实证据仅限只读检测，见忽略目录 `artifacts/qa/windows/`。没有用真实安装、提权、重启、Docker 启动或远程连接验证上述动作。
