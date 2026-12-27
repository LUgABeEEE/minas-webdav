# minas-webdav

[![PyPI](https://img.shields.io/pypi/v/minas-webdav.svg)](https://pypi.org/project/minas-webdav/) [![CI](https://github.com/LUgABeEEE/minas-webdav/actions/workflows/ci.yml/badge.svg)](https://github.com/LUgABeEEE/minas-webdav/actions/workflows/ci.yml) [![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE) [![LUgABeEEE/minas-webdav MCP server](https://glama.ai/mcp/servers/LUgABeEEE/minas-webdav/badges/score.svg)](https://glama.ai/mcp/servers/LUgABeEEE/minas-webdav)

小米智能存储（Xiaomi Smart Storage / MINAS）**WebDAV 控制工具箱**——不挂盘、不依赖 Samba，直接通过设备的 HTTPS WebDAV 端点（`:5000`）控制整个 `/pool0/data` 存储池。

三条能力线：

| 入口 | 作用 |
|---|---|
| `python -m minas_webdav <cmd>` | 文件 CLI：列目录、统计、上传下载、移动复制、删除 |
| `python -m minas_webdav probe` | 协议能力探测：读写全链路 + 认证 + 锁 |
| `python -m minas_webdav proxy` | 本机反向代理（`127.0.0.1:8899`），供 Windows `net use` / Linux `davfs2` 挂盘 |

### 命令参考

<!-- command-table:start -->
| 命令 | 作用 | 主要参数 |
|---|---|---|
| `anchor` | 查看/重新钉住设备证书锚点（证书轮换后必跑，`--repin` 现场重钉） | `--json` `--repin` |
| `cat` | 把远端文件打印到 stdout | — |
| `cp` | 复制（`-f` 覆盖） | `--force` |
| `df` | 存储池容量（走 mTLS 的 LuCI API，需要客户端证书） | `--json` |
| `du` | 统计子目录体积（`--max-depth`，默认 2） | `--max-depth` `--json` |
| `find` | 按名字通配查找（`--name` `--max-depth` `--files/--dirs`） | `--name` `--max-depth` `--files` `--dirs` `--json` |
| `get` | 下载文件到本地 | — |
| `ls` | 列目录（`--json` 便于 agent 解析；`--self-only` 只 stat 自身） | `--json` `--self-only` |
| `mkdir` | 创建目录（自动建父级） | — |
| `mv` | 移动/改名（`-f` 覆盖） | `--force` |
| `put` | 上传本地文件（带校验与失败回退） | — |
| `rm` | 删除文件/目录（`-r` 递归需谨慎） | `--recursive` `--json` `--force` |
| `stat` | 查看单个路径的属性（大小/时间等） | `--json` |
| `tree` | 打印目录树（`--max-depth`，默认 2） | `--max-depth` |
<!-- command-table:end -->

退出码：`0` 成功、`1` 用法/一般错误、`2` 路径不存在、`3` 认证、网络或证书校验错误。
所有列出/统计类子命令都支持 `--json`，输出可直接喂给 agent。

## 安装

```bash
pipx install minas-webdav            # CLI（推荐）
pip install "minas-webdav[mcp]"      # 需要 MCP server 时加 extra
```

要求 Python ≥ 3.10。除 `[mcp]` extra 外**无第三方依赖**（只用标准库）。
不装也可以：`PYTHONPATH=. python3 -m minas_webdav --help`。

## 前置条件

配套环境、设备版本与兼容性说明见 **[docs/ENVIRONMENT.md](docs/ENVIRONMENT.md)**（Windows 11 与 Linux 均实测；Python 3.10+ / 小米智能存储官方客户端 **1.0.10.237** / `mcp` 2.x；NAS 服务面：nginx/1.24.0 + DAV:1,2）。

1. NAS 与本机同一局域网（默认 `192.168.1.103:5000`）
2. 官方客户端已登录过，拿到 mTLS 证书三件套（`*_cert.pem` / `*_private_key.pem` / `ca_chain.pem`，**必须同目录**）
   —— 设备证书**约 18 天轮换一次**，而且**不能手动刷新**：只有官方客户端会换发新的三件套；
   换发后本机的**信任锚点**要重钉一次（已安装包用 `minas-webdav anchor --repin`；源码 checkout 用 `python scripts/repin-anchor.py`，见下）
3. 凭据一般不用手工准备（设备经 mTLS 下发）；需要固定账密时才放 `credentials.env`，且在**仓库外**

证书目录与凭据文件的默认位置**按平台自动选择**（可用 `MINAS_CERT_HOME` / `MINAS_CRED_FILE` 覆盖）：

| | Windows | Linux / macOS |
|---|---|---|
| 证书目录 | `%LOCALAPPDATA%\minasCert\` | `$DSH_HOME/minasCert/`（未设则 `~/.dsh/minasCert/`） |
| 凭据文件 | `%LOCALAPPDATA%\minasCred\credentials.env` | `$DSH_HOME/minasCred/credentials.env`（同上回退） |

```text
MINAS_USER=...
MINAS_PASS=...
```

> Linux 上没有官方客户端，需把证书三件套从 Windows 机器复制过来再用 `cert_home` 指过去。

4. 非机密配置：复制 `minas_webdav/minas_config.example.json` 为
   `minas_webdav/minas_config.json`（已 gitignore），填入真实 `host` / `cn`

### 信任锚点（证书轮换必读）

设备只发自己的**叶子证书**，客户端给的 `ca_chain.pem` 在 OpenSSL 3 上验不过
（*"Basic Constraints of CA cert not marked critical"*）。所以本项目把设备叶子证书
**钉成锚点**，默认校验是**开**的：

```bash
# 已安装包（pip / pipx；任意目录）
minas-webdav anchor --repin              # 首次 / 客户端换发证书后：重钉
minas-webdav anchor --json               # 看状态（--json 给 agent；等价入口 python -m minas_webdav anchor）

# 仅源码 checkout（从 v0.5.0 仓库根目录运行；wheel / pipx 安装不包含 scripts/）
python scripts/repin-anchor.py
```

- 锚点文件：`<证书目录>/server-anchor.pem`（0600）
- 缺锚点或证书三件套时都不会静默降级：`client_ctx()` / `_make_ctx()` / CN 探测一律走
  `verified_ctx()`。找到锚点（`MINAS_CA` / 配置 `ca_file` / `<证书目录>/server-anchor.pem` 等）时按锚点校验；
  完全没有锚点时退回**系统信任库**做默认校验（不会自动关闭校验；设备自签/私有 CA 证书通常不在系统信任库中，
  因而常见结果是证书校验失败），并非「缺锚点一律无条件报错」。`MINAS_TLS_INSECURE=1` 是**仅在未找到任何锚点时**
  可显式开启的诊断开关（0.5.0 起已移除无证书时的 unverified 回落）
- 单证书锚点需要 `X509_V_FLAG_PARTIAL_CHAIN`（`client_ctx()` 已处理）；主机名校验保持开启
- **换发后自动恢复**：一次连接因证书校验失败时，客户端会重钉一次并重试一次
  （`MINAS_NO_AUTO_REPIN=1` 可关掉这个行为）
- 设备名来自**本地客户端证书**（`nas.<uid>.<hash>.<非0>` → 服务端 `<...>.0`），
  不从对端自报的证书取身份；`scripts/run-minas.py` 与 proxy 在锚点缺失或 ≤3 天到期时先重钉

## 快速开始

推荐用仓库自带的包装脚本：它会先确认信任锚点是最新的，再把参数原样交给 CLI。
直接 `python -m minas_webdav` 也能用，只是证书轮换后要自己先 `anchor --repin`。

```bash
# 列目录（JSON 输出适合 agent）
python scripts/run-minas.py ls /pool0/data --json

# 存储池容量
python scripts/run-minas.py df

# 上传 / 下载（中文路径直接写）
python scripts/run-minas.py put ./local.txt "/pool0/data/agent操作区/a.txt"
python scripts/run-minas.py get "/pool0/data/agent操作区/a.txt" ./back.txt

# 整理
python scripts/run-minas.py mkdir /pool0/data/work
python scripts/run-minas.py mv /pool0/data/a.txt /pool0/data/work/a.txt
python scripts/run-minas.py cp /pool0/data/a.txt /pool0/data/a-copy.txt
python scripts/run-minas.py rm /pool0/data/work -r      # 递删前务必确认！

# 证书锚点（客户端换发证书后）
python scripts/run-minas.py anchor --repin

# 能力探测（写测试用唯一路径，自动清理）
python scripts/run-minas.py probe

# 本地代理（供挂 N 盘 / Explorer 使用）
python scripts/run-minas.py proxy
```

也可以直接用模块（脚本内部就是这条路径）：

```bash
python -m minas_webdav ls /pool0/data --json
python -m minas_webdav anchor
```

也可 `pip install -e .` 后直接用 `minas-webdav` / `minas-webdav-proxy` / `minas-webdav-probe` 命令。

### Linux / macOS

CLI 只依赖标准库，**无需安装**——只要在仓库根目录下运行即可：

```sh
cd /path/to/minas-webdav
python3 -m minas_webdav ls /pool0/data --json
python3 -m minas_webdav probe
```

嫌切目录麻烦就用仓库自带的包装脚本（自动切目录 + 选解释器）：

```sh
scripts/minas-webdav ls /pool0/data --json
MIMO_PYTHON=/usr/bin/python3 scripts/minas-webdav df
```

#### 证书到期后怎么办（Linux）

证书约 21 天过期，而且**没有「手动刷新」这个操作**：续签只会在证书到期后由官方客户端自动完成，没法提前触发，也不是在 Linux 上发生的。所以 Linux 这一侧要做的事只有一件——**等新的三件套出现，然后把它收下来、校验、装好**。仓库自带这个搬运脚本：
它读一个「中转目录」（已挂载的共享 / 同步盘都行），发现有新证书包就校验 sha256、`0600` 安装、**真连一次设备验证**，通过后才清理中转包；需要人工时用你指定的命令发通知（到期前提醒你「客户端还没换发」也是它要干的事）。

```sh
./scripts/minas-cert-refresh.sh --check --json          # 还剩几天？新包到了吗？
MINAS_STAGE_DIR=/mnt/nas/_incoming \
  ./scripts/minas-cert-refresh.sh --auto                # 有包就装（它不能催客户端续签）
```

细节（包里要有哪些文件、systemd timer 怎么配、失败怎么排查）见 **[docs/CERT-REFRESH.md](docs/CERT-REFRESH.md)**。

### 挂盘（可选）

代理会把 `/pool0/data` 映射成盘符根目录（`PROPFIND /` 不再打回 451），所以挂上就能看到整个存储池。

Windows（映射为 N 盘）：

```powershell
net start WebClient            # 一次性：WebDAV 重定向器服务（需要管理员）
.\scripts\挂载NAS为N盘.ps1     # 自动拉起代理 + net use N:
.\scripts\删除N盘文件.ps1 <路径> # 删掉资源管理器删不动的文件
```

Windows 侧两个前置条件（否则 `net use` 报 **System error 67**）：

- `WebClient` 服务必须是 **Running**（`Get-Service WebClient`；默认 Manual，需管理员启动）
- `HKLM\SYSTEM\CurrentControlSet\Services\WebClient\Parameters\BasicAuthLevel` 必须是 **2**（允许明文 HTTP），默认 1 只允许 HTTPS

Linux（需要 `davfs2`，仓库不负责安装）：

```sh
python3 -m minas_webdav proxy &          # 127.0.0.1:8899
sudo mount -t davfs http://127.0.0.1:8899/ /mnt/nas-n
```

实测（2026-11-05，`Microsoft-WebDAV-MiniRedir/10.0.26300`）：40 MB / 300 MB 拷贝、改名、删除、建目录全部通过，
拷贝期间代理进程常驻内存约 **25 MB**（不随文件大小增长）；大文件上限由
`FileSizeLimitInBytes`（默认约 4 GB）决定。排查客户端行为时设 `MINAS_PROXY_DEBUG=1`，
代理会把每个请求的方法、路径与请求头打到 stderr。

不挂盘不影响任何 CLI/MCP 功能。

## 命令一览

| 命令 | 作用 |
|---|---|
| `ls` `stat` `tree` `find` | 浏览（`--max-depth` 防全盘递归） |
| `du` `df` | 目录体积 / 存储池容量 |
| `get` `put` `cat` | 传输 / 查看文本 |
| `mkdir` `mv` `cp` `rm` | 整理（`rm -r` 需用户确认） |

退出码：`0` 成功 · `1` 错误 · `2` 不存在 · `3` 认证/网络。

## 项目结构

```text
minas_webdav/
  config.py    # 配置与凭据加载（跨平台默认路径 + minas_config.json + credentials.env）
  cli.py       # argparse 入口（build_parser / main）+ 历史导入面的再导出
  client.py    # mTLS 上下文、设备 CN 探测、MinasWebDAV 连接层
  commands.py  # 每个子命令一个 cmd_*（含安全 PUT 覆盖）
  davxml.py    # PROPFIND multistatus 解析（不认 namespace 前缀）
  paths.py     # 路径规整 / data-root 沙箱 / 体积格式化 / 通配符转换
  probe.py     # 能力探测
  proxy.py     # 本机反向代理（平台中立；Windows 给 net use，Linux 给 davfs2）
scripts/       # 包装脚本（POSIX `minas-webdav`）+ 证书取回（Linux）+ 挂盘/清理脚本（Windows .ps1）
docs/          # ENVIRONMENT.md / webdav-surface.md 实测结论 / CERT-REFRESH.md 证书取回
tests/         # 离线单测：paths / safe_put / commands / mcp / 文档副本一致性
```

## 协议要点（详见 [docs/webdav-surface.md](docs/webdav-surface.md)）

- `Host`/SNI 必须用**设备 CN**（`nas.<uid>.<hash>`），不能裸用 IP
- `PROPFIND Depth: infinity` 被拒（403），递归必须逐层 `Depth: 1`
- `MOVE`/`COPY` 的 `Destination` 用**百分号编码的纯路径**；IP 形式的 URL 会 400
- 无认证访问返回 451——那是**缺账密**，不是缺客户端证书
- **WebDAV（:5000）不需要 mTLS**：只带 Basic 账密就能 207（2026-11-01 实测）
- 客户端证书只有 :443 的 LuCI 池信息 API（`df` / 凭据自动发现）才必需：不带 → 400

## 已知问题：PUT 覆盖已存在的文件**不截断**（2026-10-15 定位并规避）

设备的 WebDAV 在覆盖一个**已存在**的资源时**不做截断**：新内容从偏移 0 写进去，旧文件
的尾巴原样留着。于是文件变成「新内容 + 旧尾巴」的混合体，服务端报告的长度仍是**旧长度**，
而 PUT 照样返回 **204**——调用方以为写成功了。

实测（**与文件大小无关**，只要新内容比旧内容**短哪怕 1 字节**就触发）：

| 场景 | PUT | 服务端报告 size | 回读内容 |
|---|---|---|---|
| 24 MB 覆盖成 2 MB | 204 | 25165824（旧值） | 新头 + 旧尾，sha256 既非新版也非旧版 |
| 6 MB 覆盖成 6 MB−1 | 204 | 6291456（旧值） | 同上 |
| 同尺寸覆盖 / 由小变大 / 新建 | 204 | 正确 | 正确 |

这解释了历史上「大文件覆盖后内容还是旧的、但 stat 的 modified 更新了」的怪现象
（待办 t-f0df70f0）。**当时的应急办法（先 `mv` 改名再用原名上传）之所以有效，是因为
改名后目标是新名字，不存在旧尾巴。**

**已内置规避**：`cli.safe_put()` 从不直接 PUT 到已存在的名字——先 PUT 到同目录的
临时名（`.minas-uploading` 后缀，全新创建），再 `MOVE` 覆盖到目标名；MOVE 不可用时
退回 `DELETE` + `PUT`。写完**核对**：长度必须一致（长度不符正是这个 bug 的形状），
再用哈希核一遍。核对不过就返回失败，绝不静默成功。CLI 的 `put` 与 MCP 的
`nas_put` 都已走这条路。

**两步校验（0.4.0）**：

1. **设备 XXH3**（默认）：`POST /cgi-bin/luci/filemgr/xxHashsum`，让设备自己算它存下的那份。
   一次 RPC，不用把文件下载回来；`code 1110` 表示设备正在后台算，自动轮询。
2. **回读 sha256**（兜底）：设备不答时（老固件、接口变更）才读回整份比较。

失败重试也改了：`MOVE` 失败或超时属于**结果不确定**，先用「临时名还在不在」判断
它到底做没做——临时名消失说明改名已发生，直接进入核对，不再盲目 DELETE 目标；
只有临时名确实还在、且目标原本存在时，才做 `DELETE` + `PUT`。

> 直接用别的客户端（资源管理器挂盘、`curl -T`、其他库）往设备同一路径覆盖**更短**的内容
> 时，仍然会踩到这个问题——WebDAV 侧只有本仓库的工具做了规避。校验强度开关：
> `MINAS_PUT_VERIFY=xxh3`（只认设备哈希，设备不答就判失败）、`sha`（默认，设备哈希优先、
> 回读兜底）、`size`（只核长度）、`off`。

## 安全约束

- 凭据与设备 CN 不进 Git（`.gitignore` 已挡 `minas_config.json` / `*.env`）
- 不写日志、不打印密码；不碰 SSH/Docker/固件
- 递归删除、批量动照片/备份目录前必须征得用户同意

## Agent 接入

本项目同时提供两种 agent 接入方式（设计见 [docs/agent-integration-design.md](docs/agent-integration-design.md)）：

| 方式 | 位置 | 说明 |
|---|---|---|
| **Skill** | 仓库 `skill/` → 拷到 `~/.dsh/skills/minas-webdav/`（DSH）或 `~/.config/mimocode/skills/minas-webdav/`（MiMoCode） | SKILL.md 触发 + 调本 CLI；全局可用 |
| **MCP** | `mcp_server.py` + 宿主注册 `minas-webdav` | 14 个 `nas_*` 工具（stdio）；`nas_rm` 递归必须 `confirm=true` |

MCP 工具注解按**最坏情况**声明：`nas_get` / `nas_put` / `nas_cp` / `nas_mv` / `nas_rm`
带 `destructiveHint=true`（存在覆盖已有文件或删名/删除的路径）；`nas_get` 会创建并覆盖
调用方指定的**本机**路径，`nas_put` 会读取调用方指定的**本机**文件，两者的权限面都同时
包含本机文件系统与 NAS `/pool0/data`。`nas_mkdir` 为增量写入（非破坏）；`nas_probe` 会写
唯一临时路径并清理，因此不是 readOnly（`destructiveHint=false`、`idempotentHint=false`）。

### 装 Skill

把仓库 `skill/` 下的内容拷成技能目录即可，**目录名必须等于 SKILL.md 里的 `name`**：

```sh
# DSH（SER8 上跑的就是这个）
cp -r skill/. ~/.dsh/skills/minas-webdav/
```

```powershell
# MiMoCode（Windows 常用）
Copy-Item -Recurse skill "$HOME\.config\mimocode\skills\minas-webdav"
```

### 注册 MCP

任意 MCP 客户端都走 stdio，先让 `minas-webdav-mcp` 可执行：

```bash
pipx install 'minas-webdav[mcp]'   # 提供 minas-webdav-mcp
```

```jsonc
// 通用 mcpServers 形式
"minas-webdav": {
  "command": "minas-webdav-mcp",
  "args": []
}
```

<details>
<summary>DeepSeek Harness 写法</summary>

```yaml
# ~/.dsh/profiles/web/cordis.patch.yml
- insert:
    - id: mcp-minas
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: minas
        transport: stdio
        command: minas-webdav-mcp
```

</details>

或者一行装完（DSH 插件，会替你插入同样的那行配置）：

```bash
dsh plugin add dsh-minas-webdav
```

装完可用 `dsh plugin` 的补丁关掉它（`- id: mcp-minas-webdav` + `disabled: true`）。

证书与凭据只放本机（默认位置按平台推导，见[前置条件](#前置条件)的对照表；可用
`MINAS_CERT_HOME` / `MINAS_CRED_FILE` 覆盖），MCP 配置里不出现任何凭据。

<details>
<summary>从本仓库源码启动（MiMo Desktop / 本地 venv）</summary>

用仓库自带启动器，确保拿到带 `mcp` 依赖的解释器（避免宿主误用无 `mcp` 的 Python）：

```jsonc
// Windows
"minas-webdav": {
  "type": "local",
  "command": ["cmd", "/c", "<仓库路径>\\scripts\\launch-mcp.cmd"],
  "environment": {},
  "enabled": true
}
```

也可以直接指向解释器 + `PYTHONPATH`（Windows 写 `.venv\\Scripts\\python.exe`，Linux 写 `.venv/bin/python` 或 `/usr/bin/python3`）：

```jsonc
"minas-webdav": {
  "type": "local",
  "command": ["<python>", "-m", "minas_webdav.mcp_server"],
  "environment": { "PYTHONPATH": "<本仓库路径>" },
  "enabled": true
}
```

</details>

MCP 依赖装在项目 venv（`pip install "mcp>=2,<3"`，2.x）；Linux 下 venv 解释器在 `.venv/bin/python`，Windows 在 `.venv\Scripts\python.exe`。改 CLI 后请同步更新 SKILL.md 命令表与 MCP 工具签名。

## 测试

```powershell
# Windows：离线单测（路径安全 / WebDAV XML 解析，不触网）
.venv\Scripts\python.exe -m pytest tests/ -q
```

```sh
# Linux / macOS
python3 -m pytest tests/ -q
```

## License

Apache-2.0，见 [LICENSE](LICENSE) 与 [NOTICE](NOTICE)。

**声明**

- 本项目是面向小米智能存储（MINAS）的**第三方** WebDAV 工具箱，**不是**小米官方产品，与 Xiaomi 无隶属、赞助或背书关系。
- Xiaomi、小米智能存储及相关商标归其各自权利人所有；此处仅用于指明兼容目标设备。
- 软件按“现状”提供，不附带任何明示或默示担保。使用本工具访问你自己的 NAS 的风险自负；请遵守当地法律法规与厂商服务条款。
- 请勿将本工具用于未授权访问他人存储设备。

**社区**

| 文档 | 说明 |
|---|---|
| [CONTRIBUTING.md](CONTRIBUTING.md) | 贡献流程与开发约定 |
| [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) | 社区行为准则 |
| [SECURITY.md](SECURITY.md) | 安全问题私报渠道 |
| [CHANGELOG.md](CHANGELOG.md) | 版本更新日志 |

## 相关

- 挂 N 盘可选 [rclone](https://rclone.com)（官方下载；仓库不打包二进制）
- Samba 通道（仅 Z: 备份共享）是另一套：[`minas-skill`](https://github.com/LUgABeEEE/minas-skill)（SMB 445）
