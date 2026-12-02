# 配套环境与设备版本 · 实测记录

> 记录日期：**2026-09-27**（初测）· **2026-10-26**（固件更新后复测）· **2026-12-02**（客户端 1.0.10.237 + DSH 0.2.2 复测）
> 用途：说明跑通本项目需要的环境，以及实测过的 NAS 服务面版本
> 脱敏：不含凭据、设备 UID、CN、IP

## 1. 客户端环境（实测）

| 项 | 值 | 说明 |
|---|---|---|
| 操作系统（Windows） | Windows 11（build 26300） | `scripts/挂载NAS为N盘.*` / `删除N盘文件.ps1` 为 Windows 专用 |
| 操作系统（Linux） | Ubuntu 24.04 | CLI/probe/proxy 纯标准库，Linux 可用；**无需挂盘** |
| Python | **3.13.9**（Windows 实测）/ 3.10+ 均可 | CLI/探测/代理仅用标准库，**零第三方依赖** |
| 主机工具 | DeepSeek Harness **0.2.2**（桌面端 / ACP） | agent 侧通过 skill + 可选 MCP 接入；见 §5 |
| MCP 依赖 | `mcp>=2,<3`（2.x） | 仅 MCP server 需要；装在项目 `.venv`，勿污染系统 Python |
| 官方客户端 | **小米智能存储 1.0.10.237**（Windows / Electron） | 产生 mTLS 证书与 WebDAV 凭据的唯一来源；**Linux 无客户端** |
| 证书目录 | Windows `%LOCALAPPDATA%\minasCert\`；Linux `$DSH_HOME/minasCert/`（未设 `DSH_HOME` 则 `~/.dsh/minasCert/`） | cert / private_key / ca_chain，**三者必须同目录**；可用 `MINAS_CERT_HOME` 覆盖 |
| 凭据文件 | Windows `%LOCALAPPDATA%\minasCred\credentials.env`；Linux `$DSH_HOME/minasCred/credentials.env`（同上回退） | `MINAS_USER` / `MINAS_PASS`，仓库外；可用 `MINAS_CRED_FILE` 覆盖。**通常不需要它**：凭据由设备经 mTLS 下发（见 §2） |
| 网络 | 与 NAS 同一局域网 | 需可达 `:5000`（WebDAV）与 `:443`（LuCI API，`df`/自动发现用）；`:80` 提供 LuCI 网页 |

> **Linux 部署方式**：从 Windows 机器把证书三件套复制过来（例如 `~/.dsh/minasCert/`），
> 再跑一次 `python3 scripts/repin-anchor.py` 钉住设备证书（见 §4），然后
> `python3 -m minas_webdav probe`。

安装 Python 依赖（仅 MCP）：

```powershell
# Windows
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install "mcp>=2,<3"
```

```sh
# Linux / macOS
python3 -m venv .venv
.venv/bin/python -m pip install "mcp>=2,<3"
```

## 2. NAS 设备侧（实测 2026-12-02）

| 项 | 值 |
|---|---|
| 产品 | **小米智能存储**（Xiaomi Smart Storage / MINAS） |
| 固件版本号 | 官方 API 未直接暴露；请在官方客户端「设备信息」查看。本工具**不依赖具体固件号**，只依赖下方协议面 |
| HTTP 服务 | `nginx/1.24.0`（:5000 WebDAV 与 :443 管理接口同栈） |
| 管理接口 | LuCI on **Lua 5.1**（错误栈可见 `NasStorage.lua`），`/cgi-bin/luci/...` |
| WebDAV | HTTPS **:5000**；`DAV: 1,2`；`Allow: GET,HEAD,PUT,DELETE,MKCOL,COPY,MOVE,PROPFIND,OPTIONS,LOCK,UNLOCK` |
| 认证 | WebDAV :5000 只需 Basic 账密（无认证 → 451；**不需要客户端证书**）；:443 的 LuCI 池信息 API 才要 mTLS（无证书 → 400）。**Host/SNI 必须用设备 CN** |
| 凭据来源 | `POST :443/cgi-bin/luci/filemgr/get_pool_info`（mTLS）返回 `data.webDAV.username/password`——CLI 的自动发现走这条路，因此**一般不需要** `credentials.env` |
| 存储池 | `pool_type=cfs`；数据根 `/pool0/data` |
| 只读自检 | `python -m minas_webdav probe`（读写全链路 + 锁） |

已验证的管理 API（mTLS）：

| 路径 | 用途 |
|---|---|
| `POST /cgi-bin/luci/filemgr/get_pool_info` | 存储池 + WebDAV 凭据 + `alias_root`（`df`、自动发现与 xxHashsum 路径根） |
| `POST /cgi-bin/luci/filemgr/xxHashsum` | 设备算的 XXH3-64（`{"file": "<alias_root>/pool0/data/..."}`）；`code 1110` = 正在算，轮询 |
| `POST /cgi-bin/luci/filemgr/list_directory` 等 filemgr 系 | 官方客户端使用，本项目未依赖 |

其余猜测路径实测 403/500，**不要依赖未列入的接口**。

## 3. 证书轮换（1.0.10 实测）

客户端 1.0.10.237 下观察到的三条事实，决定了 §4 的锚点设计：

| 事实 | 实测值 |
|---|---|
| 设备**服务端**证书 CN | `nas.<uid>.<hash>.0`（末位是角色：服务端固定 `0`） |
| **客户端**证书 CN | 同一命名空间，末位非 0（本次 `.2`）；**不能拿它当 Host/SNI** |
| 服务端名字的来法 | 由本地客户端证书 CN 推导（末位改写为 `.0`），不信任对端自报；探测仅作无证书时的兜底 |
| 服务端证书有效期 | 短（本次实测 2026-12-10 到期，签发 2026-11-22 前后，约 18 天） |
| 客户端 mTLS 证书有效期 | 与服务端证书独立（本次 2026-12-12 到期） |
| 轮换方式 | 官方客户端自动续签；**没有可手动触发的接口** |
| 跨栈坑 | CN 末段是纯数字，**rustls 拒绝把它当 SNI**（Python/OpenSSL 可以） |

设备只发自己的叶子证书，`ca_chain.pem` 在 OpenSSL 3 上会因
*"Basic Constraints of CA cert not marked critical"* 验不过。因此本项目的做法是
**把设备叶子证书钉成锚点**（`server-anchor.pem`），而不是信任整条链。

## 4. 信任锚点

```text
<cert_home>/server-anchor.pem   # 钉住的设备叶子证书，0600
```

- 生成/刷新：`python scripts/repin-anchor.py [ip] [port]`
- 查看状态：`python -m minas_webdav anchor`（`--json` 给 agent）；`--repin` 现场重钉
- 自动兜底：`scripts/run-minas.py`（及其包装的 proxy）在锚点缺失或 **≤3 天到期** 时先重钉
- 单证书锚点需要 `X509_V_FLAG_PARTIAL_CHAIN`，否则 Python 报 *unable to get issuer certificate*
  （同一文件给 `curl --cacert` 却能过——这是最容易误判的一处）
- 主机名校验是**开**的：`server_hostname` 用设备真实 CN，证书 CN 与之相符

锚点过期后的典型症状是 `SSL: CERTIFICATE_VERIFY_FAILED` / `Hostname mismatch`，
看起来像凭据问题，实际只需要重钉。

## 5. 与 DeepSeek Harness 的配合（0.2.2 实测）

| 项 | 说明 |
|---|---|
| Skill 安装位置 | `~/.dsh/skills/<name>/SKILL.md`（用户级）或 `<项目>/.dsh/skills/`；目录名必须等于 `name` |
| Skill 内容 | `skill/` 目录整体拷过去（`SKILL.md` + `references/` + `locales/`） |
| MCP 注册 | 仓库 `dsh/` 是 DSH bundle（`cordis.patch.yml` 插入 `@deepseek-ai/dsh-mcp-client`），需先 `pipx install 'minas-webdav[mcp]'` |
| 已废弃 | 旧版 RPC（`ctx.rpc`）接入方式已移除 |

## 6. 版本兼容性说明

- 本项目的能力基线是 **WebDAV 协议面**（上表 Allow/DAV），不绑定固件号；OTA 若改协议面，排查顺序：
  1. `python -m minas_webdav probe` 看能力表变化
  2. `references/webdav-surface.md`（skill）/ `docs/webdav-surface.md`（仓库）的已知坑
  3. `python -m minas_webdav anchor` 看锚点是否还指向当前设备证书
  4. 客户端重新登录以刷新凭据；**证书续签不可手动触发**，只在到期前由官方客户端换发
- `mcp` 2.x 与 1.x API 不同（`FastMCP` → `MCPServer`）；本仓库按 **2.x** 编写，若装 1.x 会导入失败
- 客户端 **1.0.10.237** 为当前实测版本；1.0.8 时代的协议结论仍然成立（协议面未变）

## 7. 快速验证清单

```powershell
# 1) 锚点（证书轮换后第一件事）
python -m minas_webdav anchor

# 2) CLI 连通
python -m minas_webdav df

# 3) 协议能力
python -m minas_webdav probe

# 4) MCP 工具（注册后新会话可见；或本地直测）
.\.venv\Scripts\python.exe -c "import asyncio,sys; sys.path.insert(0,'.'); from minas_webdav.mcp_server import mcp; print([t.name for t in asyncio.run(mcp.list_tools())])"
```

四步全绿即环境就绪。
