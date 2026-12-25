# Windows 跨盘准备

## 空间与授权

Windows 组件和 Docker 安装是两次独立操作。每次确认前重新枚举本机固定卷、文件系统、容量和卷标识。自动安装只使用可用的本地 NTFS 磁盘，跳过只读、网络及可移动卷。预览不创建目标目录。写权限在实际创建时还会受系统策略和 ACL 限制。

程序目录、Linux 虚拟磁盘、下载与解压可分别选择盘符。选定位置统一放在各盘的 `Paper2RunData\Docker` 下，分别命名为 `Desktop`、`LinuxData`、`Setup`。拒绝重定向和非空程序、数据目标，不自动移动现有 Docker。保存位置只更新应用记录，不能代替系统授权。用户改选盘符、卷变化或空间下降后，服务重新核对并拒绝过期确认。

| 阶段 | 本工具的预留量 | 为什么分别计算 |
| --- | --- | --- |
| Windows 组件 | 系统盘 2 GiB，选定工作盘 1 GiB | Windows 维护和事务不能全部重定向。为 DISM 单独指定临时工作区，避免把所有临时空间都算到系统盘 |
| Docker 安装 | 系统盘继续保留 2 GiB，程序 4 GiB，解压及缓存 3 GiB，虚拟盘初始使用 6 GiB | 保留原有系统、程序和临时操作的保守估计，另列 Linux 数据增长。虚拟磁盘不是固定大小，真实实验还需要重新估算 |
| 安装包 | 固定 x64 4.103.0 为 619,714,480 字节，约 591 MiB | 使用相同版本且验证成功的缓存后不重复计算下载量 |
| 论文实验 | 大小随镜像、数据集、检查点和日志变化 | 任务目录在应用所在盘的 artifacts 下，当前方案不搬迁旧任务。余量偏紧时提醒，不把首个镜像预算当作后续实验上限 |

同盘合计，同一块硬盘的不同分区分别核算。先按缺口最小排序，再优先减少系统盘占用。两个阶段分开核对，不把同一个系统余量重复相加。**这些数字是工作台的预留策略，官方没有为这台电脑承诺上述最小值或峰值。** 不能由压缩包反推安装后的使用量。Windows Update、账户文件、提升权限后的系统缓存仍可能占用系统盘。

## 安装路径依据

- [Docker Desktop 的 Windows 安装参数](https://docs.docker.com/desktop/setup/install/windows-install/)支持程序安装目录和 WSL 数据根目录。工作台使用明确的全用户安装模式，申请管理员权限，指定 `--installation-dir`、`--wsl-default-data-root`、`--backend=wsl-2` 和 `--no-windows-containers`。不使用 `--accept-license`，不替用户接受许可或开启付费服务。选择全用户模式是为了避免假设 `--user` 可以改写固定的当前用户路径。升级可能替换安装目录，故数据和程序使用同级独立目录，见 [Docker 发布说明](https://docs.docker.com/desktop/release-notes/#4950)。
- [Docker 的 WSL 存储说明](https://docs.docker.com/desktop/features/wsl/)和[备份说明](https://docs.docker.com/desktop/settings-and-maintenance/backup-and-restore/)说明默认磁盘位置及调整途径。Linux 镜像、容器可写层与命名卷通常由该虚拟盘承载，绑定挂载的数据仍在宿主机。工作台对比可执行文件和 VHDX 位置。若实际路径不符，核对 Docker 设置，不自动搬移、注销或重置。仅看到文件不证明所有数据已迁移。
- [微软 WSL 命令](https://learn.microsoft.com/windows/wsl/basic-commands)中的发行版位置选项作用于相应发行版，不能移动 Windows 的虚拟机平台。已有可用 WSL 2 无须另装 Ubuntu。平台状态根据 [Win32_OptionalFeature](https://learn.microsoft.com/windows/win32/cimwin32prov/win32-optionalfeature) 核实，无法判定时给出提示，不再按服务存在推断。若 Python 无原生 WMI 接口，则可使用系统 PowerShell 只读查询。
- [微软 DISM 全局参数](https://learn.microsoft.com/windows-hardware/manufacture/desktop/dism-global-options-for-command-line-syntax)支持本地暂存目录。工作台只为相关子进程传递临时目录，不能保证提升权限后的所有 Windows 安装器都沿用。不会永久修改 TEMP 或 TMP。
- [Windows 10 Home 和 Pro 的服务周期](https://learn.microsoft.com/lifecycle/products/windows-10-home-and-pro)与 Docker 安装页的 Windows 版本要求需要同时核对。即使构建号匹配，也不能保证过了常规支持期的版本仍在正式支持范围内。

## 恢复路径

下载失败时使用有限重试，仅用于幂等的公开资料获取。可导入固定 x64 版本，大小与 [Docker 官方 SHA-256](https://desktop.docker.com/win/main/amd64/249122/checksums.txt) 一致后还要验证发布者签名。安装前再次核对。失效缓存保留原文件，备用位置单独验证。签名失败不允许直接运行。Windows 组件和安装包的状态独立。

检测到既有 Docker 时先检查连接。未启动则给出启动入口，用户确认后打开客户端，完成许可后重新检查 Linux 引擎。权限不足、无法确认平台状态、需要重启或固件虚拟化未开时，用户保留控制权。应用不会自行提权重试、修改固件或重启。

服务重开后检查点可以继续处理。已确认的实验在重新获得执行批准前不会自动重跑。无法恢复第三方训练内部状态。设置项独立于任务，不允许 AI 诊断绕过本地授权和空间检查。
