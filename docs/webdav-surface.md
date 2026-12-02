# 小米智能存储 WebDAV 能力面 · 实测结论

> 实测日期：**2026-09-27**（复测）；首测 2026-09-23/26；**2026-12-02 复测**（客户端 1.0.10.237）
> 端点：`https://<NAS_IP>:5000`，SNI / `Host` = 设备 CN
> 后端：`nginx/1.24.0`
> 复现：`python -m minas_webdav probe`

## 1. 事实（当日实测可复现）

### 端点与认证

| 项 | 结果 |
|---|---|
| `OPTIONS` | 200；`DAV: 1,2`；`Allow: GET,HEAD,PUT,DELETE,MKCOL,COPY,MOVE,PROPFIND,OPTIONS,LOCK,UNLOCK` |
| Basic 认证 | `PROPFIND` → 207 ✓（账密来自 `get_pool_info` 或 credentials.env） |
| 无认证 | → **451**（缺的是 Basic 认证，不是客户端证书） |
| mTLS | **WebDAV 不需要**：不带客户端证书、甚至 CA 不校验也照样 207（2026-11-01 实测 A/B/C 三组均 207）；证书只对 :443 的 LuCI 池信息 API 必需 |
| Host/SNI | 必须为设备 CN（`nas.<uid>.<hash>.0`）；MKCOL 返回的 `Location` 头也用 CN 形式 |

#### 设备 CN 从哪来（2026-12-02 更正）

服务端证书和**客户端**证书共用一个命名空间 `nas.<uid>.<hash>.<role>`：

| 证书 | CN 末位 |
|---|---|
| 服务端（设备出示） | `.0`（实测 `nas.<uid>.<hash>.0`） |
| 客户端（官方客户端签发） | 非 0（本次实测 `.2`） |

所以服务端名字应当**由本地客户端证书推导**（末位改写为 `.0`），而不是信任对端在握手时自报的 CN
——对端未经验证时，它自报什么都作数。本项目 0.4.0 起这样做（`client.server_name_from_client_cn()`），
探测降为无证书时的兜底。这条约定来自社区项目 XiaomiNasGateway 的实测注释（*"paired client
certificate namespace, server role 0"*），与本机观测一致。

#### 跨栈注意：末位是数字的 CN 不能当 SNI

CN 末段是纯数字（`.0`），**rustls 会直接拒绝**把它构造成 `ServerName`（RFC 6066 不允许把 IP 当 SNI；
XiaomiNasGateway 有专门的负向测试 `numeric_final_label_cannot_be_used_as_current_rustls_sni`）。
Python/OpenSSL 这边不拒绝：本机实测把它作为 `server_hostname` 能正常握手并通过主机名校验。
用 Rust/Go 重写、或换更严格的 TLS 栈时要提前处理（手动设 SNI 或不发 SNI，身份靠证书校验兜住）。


### 读

| 操作 | 结果 |
|---|---|
| `PROPFIND Depth: 0` | 207 ✓ |
| `PROPFIND Depth: 1` | 207 ✓ |
| `PROPFIND Depth: infinity` | **403**（nginx 拒绝，递归必须逐层） |
| `GET` 文件 | 200 ✓（字节原样） |
| `GET Range: bytes=0-1` | **206** ✓ |
| `GET` 目录 | 200，返回 **HTML 索引**（不可当程序列表用，列目录走 PROPFIND） |

### 写

| 操作 | 结果 |
|---|---|
| `PUT` 新建 | 204 ✓ |
| `PUT` 覆盖 | 204 ✓ |
| `MKCOL` | 201 ✓（`Location` 头为 CN 完整 URL） |
| `MOVE`（`Destination` = 百分号编码纯路径） | **204** ✓ |
| `COPY`（同上） | **204** ✓ |
| `MOVE/COPY`（`Destination` = `https://<IP>:5000/...`） | **400** ✗ |
| `DELETE` 文件/目录 | 204 ✓；不存在 → 404；被锁 → **423** |
| `LOCK` | 200/201 ✓（返回 `lockdiscovery`，token 在 `<D:locktoken><D:href>`） |
| `UNLOCK` | 204 ✓（`Lock-Token: <opaquelocktoken:...>`，带尖括号） |

### 锁的坑（2026-09-27 发现）

- `LOCK Timeout: Second-60` 后，**即使文件已被 DELETE，同路径上的锁仍存活到超时**（423 持续约 60 秒）。
- 因此：连续两次 probe 若用同一路径，第二次会全程 423。`probe` 已改为**每次生成唯一路径**（pid+时间戳）。
- `DELETE` 整个目录返回 204 时会连同被锁子文件一起清掉（实测），但子文件单独 `DELETE` 仍是 423。

### 中文路径

- 请求行按段百分号编码（`cli.enc_path`）即可，`agent操作区` 等实测通过。
- **`Destination` 头必须先编码**：header 值对 `http.client` 是 latin-1，裸中文会抛
  `UnicodeEncodeError`（本项目已修复：`dest_header()` → `enc_path(norm(...))`）。

### 机密发现（LuCI，:443，**mTLS 必需**）

- `POST /cgi-bin/luci/filemgr/get_pool_info`（`:443` 或本机隧道 `127.0.0.1:51087`）
  返回 `data.webDAV.username/password` 与 `data.internal_pool`（`df` 命令数据源）。
- 2026-11-01 实测：**带客户端证书 → 200；不带 → HTTP 400**（TLS 握手本身能过，
  是请求被拒）。所以 `df` / 自动发现依赖那张 21 天证书，WebDAV 文件操作不依赖。

### 写入校验：设备侧 XXH3（2026-12-02 实测）

设备自己会算 XXH3-64，这比「下载回来比 sha256」便宜一个数量级：

```http
POST /cgi-bin/luci/filemgr/xxHashsum
{"file": "<alias_root>/pool0/data/agent操作区/x.txt"}

200 {"result":"成功","data":{"xxhashsum":"b233da0e139f2c5b"},"code":0}
200 {"result":...,"code":1110,"data":{"timeout":...}}   # 正在后台计算，稍后轮询
200 {"result":"源文件/文件夹不存在","code":1105}
```

三个要点：

1. **路径根是 `alias_root`**（`get_pool_info` 的 `data.webDAV.alias_root`，形如 `/home/u<uid>`），
   不是 WebDAV 的 `/pool0/data`。传 `/pool0/data/...` 会得到 `1105`。
2. `code 1110` 是「正在算」，官方客户端同样轮询；`safe_put` 最多重试 6 次、间隔递增。
3. 哈希是标准 **XXH3-64、seed 0**，小写 16 位十六进制。本仓库用纯标准库实现了它
   （`minas_webdav/xxh3.py`），并用设备返回值做过交叉验证。

本项目 `PUT` 的默认校验顺序：**设备 XXH3 → （设备不答时）回读 sha256**；
`MINAS_PUT_VERIFY=xxh3|sha|size|off` 可显式选择。

## 2. 推测（未验证，仅供参考）

| 观察 | 推测 |
|---|---|
| `Depth: infinity` 403 | nginx `dav_ext` 模块默认 `dav_methods` 限制或厂商主动关闭，防全盘遍历 |
| 451 状态码 | 实测：不带 `Authorization` 头即 451（缺 Basic 认证）；nginx 用 451 而不是 401/403 是小米定制 |
| 锁删除后残留 | 锁表按路径 key 存储、与 inode 脱钩；也可能是实现简化 |
| 目录 GET 出 HTML 索引 | nginx `autoindex` 对 WebDAV collection 生效，非 WebDAV 特性 |
| PUT 204 而非 201 | 服务端对新建/覆盖统一回 204，不区分（RFC 允许） |

## 3. 与其它通道的关系

| | Samba（445） | WebDAV（5000，本项目） |
|---|---|---|
| 范围 | 仅官方发布的共享（现仅 Z: 备份） | `/pool0/data` 全池 |
| 认证 | Windows SMB 会话 | Basic（不需要 mTLS） |
| 用途 | 资源管理器 / 备份 | agent 自动化、远程、挂 N 盘 |

两者独立，不要混用路径语法（UNC ≠ WebDAV 路径）。
