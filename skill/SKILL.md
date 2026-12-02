---
name: minas-webdav
description: 小米 NAS / 小米智能存储（MINAS）的 WebDAV 文件操作助手。用户提到小米NAS、智能存储、MINAS、NAS 上的文件、WebDAV、/pool0、挂 N 盘、往 NAS 传文件/下载/整理 NAS 目录，或 WebDAV 报证书/认证错误时使用。只做文件层；不碰 SSH/Docker/固件；Z: 盘 Samba 共享请改用 minas skill。
---

# minas-webdav · 小米 NAS WebDAV 文件助手

通过设备 WebDAV（HTTPS :5000）操作 `/pool0/data` 整个存储池：列目录、统计、上传下载、移动复制、删除。不挂盘、不走 Samba。

## 何时使用 / 不用

**使用**：小米 NAS / 智能存储 / MINAS 文件操作、`/pool0` 路径、WebDAV、挂 N 盘、NAS 上的照片/文档/下载目录、`CERTIFICATE_VERIFY_FAILED` 这类证书报错。

**不要用**：
- Samba 共享与 **Z: 盘**备份（→ skill `minas`）
- SSH / root / Docker / 固件 / 系统分区
- 挂载以外的设备设置类操作

## 前置条件

1. NAS 与本机同一局域网（默认 `192.168.1.103:5000`，可用 `minas_config.json` / `MINAS_IP` 覆盖）
2. 官方客户端登录过（证书 `%LOCALAPPDATA%\minasCert\`；Linux 拷到 `$DSH_HOME/minasCert/`）
3. 已钉信任锚点 `<证书目录>\server-anchor.pem`（首次或客户端续签后跑一次 `scripts\repin-anchor.py`）
4. 凭据一般**不需要**手工准备：设备经 mTLS 下发（`credentials.env` 仅在需要固定账密时才用，且放仓库外）

自检：`anchor` 看证书 + `probe` 验证读写链路（见下）。

## 调用方式（必须遵守）

**用包装脚本 `scripts/run-minas.py`**：它先确保信任锚点是最新的，再把参数原样交给 CLI。
直接 `python -m minas_webdav` 也能用，但证书轮换后会不明原因地验不过。

```powershell
$home = $env:MINAS_WEBDAV_HOME
if (-not $home) { $home = "E:\tools\minas-webdav" }   # 本机默认；别处用环境变量指
Set-Location $home
& $py scripts\run-minas.py <命令> [参数]
```

`$py` 的取值顺序：`$env:MIMO_PYTHON` → 仓库 `.venv\Scripts\python.exe` → `python`。
（POSIX 用 `python3 scripts/run-minas.py ...`。）

## 命令表

| 命令 | 作用 | 示例 |
|---|---|---|
| `ls` | 列目录 | `ls /pool0/data --json` |
| `stat` | 单条元数据 | `stat /pool0/data/test.txt --json` |
| `tree` | 树形一览 | `tree /pool0/data --max-depth 1` |
| `find` | 通配查找 | `find /pool0/data --name "*.mp4" --max-depth 3` |
| `du` | 目录体积 | `du /pool0/data/我的照片 --max-depth 2` |
| `df` | 存储池容量 | `df --json` |
| `get` | 下载到本地 | `get /pool0/data/a.txt ./a.txt` |
| `put` | 本地上传 | `put ./a.txt /pool0/data/agent操作区/a.txt` |
| `cat` | 打印文本 | `cat /pool0/data/test.txt` |
| `mkdir` | 建目录（含父级） | `mkdir /pool0/data/work` |
| `mv` | 移动/改名 | `mv /pool0/data/a.txt /pool0/data/work/a.txt` |
| `cp` | 复制 | `cp src dst` |
| `rm` | 删除 | `rm /pool0/data/work -r` |
| `anchor` | 证书锚点状态 / 重钉 | `anchor --json`、`anchor --repin` |
| `probe` | 协议能力探测（写测试，自动清理） | `probe` |
| `proxy` | 本机 8899 代理（挂 N 盘用） | `proxy`（常驻，需时单独起） |

路径约定：
- 完整路径 `/pool0/data/...`；简写 `/我的照片` 自动补成 `/pool0/data/我的照片`
- 中文路径 CLI 内部编码，**不要**自己 URL 编码后再传

退出码：`0` 成功 · `1` 错误 · `2` 不存在 · `3` 认证/网络/证书。

## Agent 行为约束（硬规则）

1. **先探后动**：先 `ls` / `du --max-depth`，看清结构再写。
2. **禁止无深度递归**：`du` / `find` / `tree` 必须带 `--max-depth`（大目录如「百度网盘/我的资源」可达数百 GB）。
3. **删除必须征得用户同意**：任何 `rm -r`、批量删照片/备份目录，先问再执行。
4. **批量重处理拉到本地**：`get` → 本地处理 → `put` 回去，不在 WebDAV 上反复随机读。
5. **敏感信息不落盘**：密码、证书、设备 CN 不写入对话、日志、项目文件。
6. **路径只限 `/pool0/data`**：不越池、不碰系统目录。
7. **结构化输出优先 `--json`**，避免解析中文表格。
8. **证书错误先查锚点**：见到 `CERTIFICATE_VERIFY_FAILED` / `Hostname mismatch`，CLI 会自动重钉一次并重试；仍失败再手动 `anchor --repin`。**不要**去改账密或关掉校验。

## 故障排查

| 现象 | 处理 |
|---|---|
| `CERTIFICATE_VERIFY_FAILED` / `Hostname mismatch` | 锚点不是当前设备证书（客户端换发过）。CLI 会自动重钉一次再重试；仍失败就 `anchor` 看状态、`anchor --repin` 手动重钉 |
| `unable to get issuer certificate` | 单证书锚点缺 `PARTIAL_CHAIN`——用本仓库的 TLS 上下文，别自己 `ssl.wrap_socket` |
| 451 | 缺 Basic 账密（不是缺证书）→ 设备经 mTLS 下发失败多半是证书问题，先 `anchor` |
| `df` 报 400 / 证书错误 | :443 的 LuCI 池信息 API 要客户端证书：证书缺失或已过期（**不能手动续签**，等客户端到期自动换发） |
| 423 Locked | 路径锁（文件删除后仍存活 ≤60s）；等约 1 分钟或换路径重试 |
| 403（PROPFIND） | `Depth: infinity` 被拒，必须 `Depth: 1` 逐层（CLI 已处理） |
| MOVE/COPY 400 | Destination 必须是编码纯路径；**用 CLI，勿手拼** |
| 代理/挂 N 盘问题 | `proxy` 起在 8899；`scripts\挂载NAS为N盘.ps1`；详见 references/webdav-surface.md |
| PUT 后内容不对 | 设备对**更短的覆盖写**不截断；CLI 的 `put`/`safe_put` 已规避并回读校验，别绕过它 |

协议细节（事实/推测分档）见 `references/webdav-surface.md`。

## 证书与锚点（1.0.10 起）

- 设备服务端证书 CN 形如 `nas.<uid>.<hash>.0`（末位是角色，服务端固定 `0`）；**客户端**证书 CN 末位不同，别拿它当 Host
- 服务端名字由**本地客户端证书**推导，不信任对端自报；探测只是无证书时的兜底
- 服务端证书约 18 天轮换一次，由官方客户端自动完成；**没有手动续签接口**
- 本项目把**设备叶子证书**钉成 `server-anchor.pem`（`ca_chain.pem` 在 OpenSSL 3 上验不过）
- `scripts/run-minas.py` 在锚点缺失/≤3 天到期时先重钉；连接遇到校验失败也会重钉一次并重试
- `anchor --repin` 随时手动重钉；`MINAS_NO_AUTO_REPIN=1` 关掉自动重钉

## 与 minas（Samba）的边界

| | `minas` | `minas-webdav`（本 skill） |
|---|---|---|
| 通道 | SMB 445 | WebDAV 5000 |
| 范围 | 仅已发布共享（现仅 Z: 备份盘） | `/pool0/data` 全池 |
| 路径 | `//host/share`、UNC | `/pool0/data/...` |

Z: 盘备份读写 → `minas`；池内其它文件 → 本 skill。两套路径语法不可混用。

## 安全边界

- 仅操作用户自己的 NAS 数据
- 本 skill 与项目仓库不含任何 IP、账号、密码、证书
- `rm -r`、`.temp_upload_dir`、照片/备份目录的删除必须用户点头
