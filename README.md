# NodeScope

NodeScope 是面向 Windows 和 macOS 的中文桌面应用，用于在同一个局域网里查看 Jetson、树莓派和其他 Linux 设备，并从系统终端登录设备。

## 开始使用

1. Windows 用户双击 `dist/NodeScope.exe`。macOS 用户安装带 Tk 的 Python 3.11 或以上版本，解压 `dist/NodeScope-macOS.zip`，再双击其中的 `NodeScope.command`。首次启动需联网，在用户的应用支持目录内建立独立环境。也可使用下方构建流程生成原生 `.app`。
2. 在设备上启用 SSH 服务，并准备可通过密码登录的普通账户。点击「添加设备」，填入 IP、用户名、密码和 SSH 端口，端口默认为 22。可为设备取一个容易辨认的名称。
3. 首次采集会显示 SSH 主机公钥的 SHA256 指纹。在设备控制台或其他可信渠道核对指纹后，回到应用确认。重装系统或更换设备后，主机密钥可能变化，应用会要求再次核对。
4. 在列表查看设备状态，选中设备查看硬件与负载。电脑打开应用时开始检测，默认每 10 秒刷新一次，也可手动刷新。
5. 选择「打开终端」登录，或将 SSH 命令复制到自己的终端。Windows 需要在系统可选功能中安装 OpenSSH 客户端。macOS 首次打开终端时可能会请求「自动化」权限。

## 读取设备状态

| 显示项 | 含义 |
| --- | --- |
| 绿色 | 最近一次 ping 收到了设备回复 |
| 红色 | 最近一次 ping 未收到设备回复。设备关机、网络不可达或防火墙禁用 ICMP 都可能出现红色 |
| SSH 采集状态 | 独立于 ping。绿灯也可能伴随账户认证失败。如果设备禁用了 ICMP，但允许 SSH，仍可采集资源 |
| CPU 与内存 | 显示系统可读取的 CPU 型号、在线核心数和使用率，以及已用与总内存。已用内存按总量减可用量计算 |
| GPU | Jetson 可使用系统已有的 `tegrastats` 获取 GPU 使用率。树莓派根据板型兼容信息识别 VideoCore，缺少可靠负载数据时显示缺失。其他 NVIDIA 设备可通过已有的 `nvidia-smi` 读取第一块 GPU |

远端采集使用普通 SSH 会话，无需在设备安装常驻程序。设备系统和账户权限决定可读的指标。Jetson 的 CPU 与集成 GPU 共享系统内存，因此共享内存只计一次。

## 账户与配置

密码由 Windows 凭据管理器或 macOS 钥匙串保存，用于应用的后台采集。设备名称、地址、用户名、端口和已确认的主机指纹写入当前用户的配置目录。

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

Windows 产物为 `dist/NodeScope.exe`。macOS 产物为 `dist/NodeScope.app`，可用下列命令保留应用包的目录结构。

```sh
ditto -c -k --keepParent dist/NodeScope.app dist/NodeScope-macOS-native.zip
```

任何开发平台均可执行 `python scripts/package_macos_source.py`，生成 `dist/NodeScope-macOS.zip`。其中包含可双击的源码启动脚本、所需模块和 macOS 使用说明。

仓库包含 GitHub Actions 工作流「Build NodeScope」，可手动运行或通过推送 `v*` 标签触发。它分别构建 Windows x64、Apple Silicon 和 Intel Mac 版本，执行单元测试与打包启动自检，然后将文件保存到对应运行记录的 Artifacts 中。macOS 的本机钥匙串授权、终端自动化权限和到真实设备的连接需在目标 Mac 上验证。
