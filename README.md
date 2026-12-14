# NodeScope

NodeScope 是面向 Windows 和 macOS 的中文桌面应用，用于在同一个局域网里查看 Jetson、树莓派和其他 Linux 设备，并从系统终端登录设备。

V1.3 的「硬盘」列汇总整台设备的本地硬盘，包含系统盘和数据盘。列表显示已挂载文件系统的已用空间与整盘总容量，详情区显示硬盘数量和占比。详见 [V1.3 更新说明](docs/releases/V1.3.md)。

V1.1 加入用户名、明文密码和逐行复制。Windows 重复启动中位耗时从 2.316 秒降到 0.459 秒。测试环境、输入响应结果、逐次样本及复测命令见 [V1.1 性能报告](docs/performance-v1.1.md)；核心代码和前后流程图见 [改进方法报告](docs/v1.1-improvement-methods.md)。

## 开始使用

1. 从 [Releases](https://github.com/yang6296/NodeScope/releases) 下载对应系统的文件。Windows 请将 `NodeScope-Windows-x64.zip` **完整解压**，保留同目录下的 `_internal` 文件夹，双击 `NodeScope/NodeScope.exe`。macOS 按芯片选择 Apple Silicon 或 Intel 压缩包，解压后打开 `NodeScope.app`。另外提供 `NodeScope-macOS-source.zip`，内含双击启动脚本，需要带 Tk 的 Python 3.11 或以上版本及首次联网安装依赖。
2. 在设备上启用 SSH 服务，并准备可通过密码登录的普通账户。点击「添加设备」，填入 IP、用户名、密码和 SSH 端口，端口默认为 22。可为设备取一个容易辨认的名称。
3. 首次采集会显示 SSH 主机公钥的 SHA256 指纹。在设备控制台或其他可信渠道核对指纹后，回到应用确认。重装系统或更换设备后，主机密钥可能变化，应用会要求再次核对。
4. 在列表查看设备状态。IP 地址左边是 SSH 用户名，右边直接显示设备密码。点击密码旁的「复制」可复制该行的完整密码。选中设备可查看硬件与负载。应用打开时开始检测，每 10 秒刷新一次，也可手动刷新。
5. 选择「打开终端」登录，或将 SSH 命令复制到自己的终端。Windows 需要在系统可选功能中安装 OpenSSH 客户端。macOS 首次打开终端时可能会请求「自动化」权限。

## 读取设备状态

| 显示项 | 含义 |
| --- | --- |
| 绿色 | 最近一次 ping 收到了设备回复 |
| 红色 | 最近一次 ping 未收到设备回复。设备关机、网络不可达或防火墙禁用 ICMP 都可能出现红色 |
| SSH 采集状态 | 独立于 ping。绿灯也可能伴随账户认证失败。如果设备禁用了 ICMP，但允许 SSH，仍可采集资源 |
| CPU 与内存 | 显示系统可读取的 CPU 型号、在线核心数和使用率，以及已用与总内存。已用内存按总量减可用量计算 |
| 硬盘 | 已挂载的本地文件系统用量 / 本地整盘总容量，单位为 GiB。详情中的占比按这两项计算。出现 `≥` 表示只读取到部分卷的用量，`— / 总容量` 表示已识别硬盘但用量未知 |
| GPU | Jetson 可使用系统已有的 `tegrastats` 获取 GPU 使用率。树莓派根据板型兼容信息识别 VideoCore，缺少可靠负载数据时显示缺失。其他 NVIDIA 设备可通过已有的 `nvidia-smi` 读取第一块 GPU |

远端采集使用普通 SSH 会话，无需在设备安装常驻程序。设备系统和账户权限决定可读的指标。Jetson 的 CPU 与集成 GPU 共享系统内存，因此共享内存只计一次。

硬盘统计通过 `lsblk` 读取整盘大小与挂载关系，支持 NVMe、SATA、eMMC、SD 卡和本地 USB 硬盘。每块盘的容量计一次，挂载在 `/`、`/data` 等位置的同一个卷也只计一次。用量取自文件系统的已用字节数，旧版 `lsblk` 缺少用量字段时通过 `df -kPl` 按挂载点匹配。网络共享、内存盘、loop 设备及交换空间均排除在已用量之外。设备缺少可用的 `lsblk` 时显示「未提供」。

例如，一块 256 GB SSD 在 Linux 下约为 238.4 GiB。若根分区使用 18 GiB、独立数据分区使用 80 GiB，其他分区无文件用量，列表显示 `98.0 / 238.4 GiB`。整盘容量包括未分配空间，具体目录还能写入多少数据取决于所在文件系统的可用空间。RAID 冗余和文件系统压缩也会使逻辑用量与硬件占用产生差异。

## 账户与配置

密码由 Windows 凭据管理器或 macOS 钥匙串保存。使用同一系统账户从旧版本升级时可以直接读取原设备。设备列表会明文显示密码，分享屏幕或截图时请注意这一列。点击复制后，完整密码会进入系统剪贴板。设备名称、地址、用户名、端口和已确认的主机指纹写入当前用户的配置目录。

- Windows 使用 `%LOCALAPPDATA%\NodeScope`。
- macOS 使用 `~/Library/Application Support/NodeScope`。

系统终端使用本机 OpenSSH 的主机密钥和认证设置，首次连接可能会提示确认指纹并输入密码。复制的 SSH 命令可直接分享给有权限的同事，其中只包含地址、用户名以及需要指定的端口。

## 从源码运行

使用带 Tk 的 Python 3.11 或更高版本。可用 `python -m tkinter` 检查当前 Python 是否能打开 Tk 窗口。以下命令均在项目根目录执行。

**Windows PowerShell**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

**macOS**

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python main.py
```

## 构建应用

请在目标操作系统和目标芯片架构上构建。下列命令中的 `python` 指上面虚拟环境中的解释器。

```sh
python -m pip install "pyinstaller>=6.17,<7"
python -m unittest discover -s tests
python -m PyInstaller --noconfirm NodeScope.spec
```

Windows 运行 `python scripts/package_windows.py` 生成 `dist/NodeScope-Windows-x64.zip`，本地启动入口为 `dist/NodeScope/NodeScope.exe`。macOS 产物为 `dist/NodeScope.app`，可用下列命令保留应用包的目录结构。

```sh
ditto -c -k --keepParent dist/NodeScope.app dist/NodeScope-macOS-native.zip
```

任何开发平台均可执行 `python scripts/package_macos_source.py`，生成 `dist/NodeScope-macOS-source.zip`。其中包含可双击的源码启动脚本、所需模块和 macOS 使用说明。

GitHub Actions 工作流「Build NodeScope」支持手动构建。推送以 `V` 或 `v` 开头的版本标签，会触发 Windows x64、Apple Silicon 和 Intel Mac 构建，执行测试和启动自检，并在成功后将各平台的压缩包附到对应 Release。钥匙串授权、终端自动化权限和到实际设备的连接取决于使用环境。
