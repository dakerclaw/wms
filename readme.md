# WMS 物料管理系统

> 轻量级仓库物料收发管理系统 —— Flask + SQLite + 原生 JS，单文件后端、零前端构建、一条命令部署。

一个面向**中小型仓库 / 车间物料流转**场景的收发存管理系统。无需 Docker、无需 Node 构建，
后端只有 `app.py` 一个文件，前端是原生 JS，数据库是零依赖的 SQLite——克隆下来就能跑。

---

## 目录

- [项目介绍](#项目介绍)
- [项目功能](#项目功能)
  - [核心业务流程](#核心业务流程)
  - [功能清单](#功能清单)
  - [技术特性](#技术特性)
- [Linux 服务器部署](#linux-服务器部署)
  - [方式一：Root 一键脚本](#方式一root-一键脚本)
  - [方式二：普通用户一键脚本](#方式二普通用户一键脚本)
  - [升级](#升级)
  - [卸载](#卸载)
  - [两种方式对比](#两种方式对比)
  - [部署后配置](#部署后配置)
- [数据备份与恢复](#数据备份与恢复)
- [目录结构](#目录结构)
- [改动记录](#改动记录)
- [私有版权](#私有版权)

---

## 项目介绍

WMS（Warehouse Management System）物料管理系统用于管理仓库物料的**入库、出库、库存与查询**全流程。

系统围绕「物料批号 + 设备 + 包号」这一组唯一标识设计：每一次入库生成一条唯一的清单包号
（`批号-设备-包号`），出库时以此校验库存是否存在，避免重复出库与账实不符。

设计取向是**简单、可控、可自托管**：

- 单文件后端 `app.py`，无 ORM、无迁移框架、无前端构建链
- SQLite + WAL 模式，单机零运维，备份就是复制一个文件
- 权限只有两级（管理员 / 普通用户），够用且不易出错
- 所有操作留审计日志，事后可追溯
- 部署只需一条 `curl` 命令

适用场景：中小型仓库、车间物料周转、临时收发存台账、内网小规模团队协作。

---

## 项目功能

### 核心业务流程

```
        ┌──────────┐         ┌──────────┐         ┌──────────┐
        │   入库   │  ────▶  │   库存   │  ────▶  │   出库   │
        └──────────┘         └──────────┘         └──────────┘
        生成清单包号         可查可改可导出        校验库存后扣减
        (批号-设备-包号)                                │
                                                        ▼
                                                  ┌──────────┐
                                                  │ 审计日志 │
                                                  └──────────┘
```

### 功能清单

#### 📥 入库管理

- 选择仓库、设备、包装形式（标包 / 非标包）录入物料明细
- 支持一次录入多条明细（批号、设备、包号、重量）
- 每条明细自动生成唯一**清单包号**（`批号-设备-包号`）
- 入库前弹出确认预览，显示分组汇总（包数 / 总重量）
- 生成唯一入库单号，记录操作员与时间

#### 📤 出库管理

- 按批号 / 设备 / 包号录入出库明细，或直接选择库存
- 出库前自动**校验库存**，不存在的物料会明确列出
- 提交时再次原子校验，**并发下也不会重复出库**（唯一索引 + 事务保证）
- 生成唯一出库单号，记录车次、操作员与时间
- 支持出库明细查看与导出

#### 📦 库存管理

主菜单「库存管理」为统一页面，普通用户与管理员均可使用。筛选条件包含入库开始/结束日期、仓库、设备、清单包号；操作按钮包含清空、统计、查询、导入库存。统计结果与库存列表分别提供导出 Excel 按钮。

**库存统计**

- 按仓库、物料批次、设备分组统计当前在库物料的质量合计与数量（包数）
- 支持按入库日期区间、仓库、设备、清单包号筛选，留空表示不限；默认隐藏统计结果且不统计，点击「统计」按钮后按当前条件统计并只显示统计结果（隐藏库存列表）
- 结果表格显示仓库、物料批次、设备、数量（包）、质量合计（kg），支持导出 Excel（`.xlsx`）
- 点击统计结果中的任意一行，可查看该分组对应的在库明细（同一日期/仓库/设备/清单包号筛选口径）；明细列为序号、清单包号、质量（kg）、仓库、包装形式、入库时间，支持导出 Excel
- 已出库物料不计入

**库存查询**

- 按入库日期区间、仓库、设备、清单包号条件查询当前在库明细，默认隐藏库存列表且不查询，点击「查询」按钮后按当前条件查询并只显示库存列表（隐藏统计结果）
- 查询结果支持一键导出为 Excel（`.xlsx`）
- 支持从 Excel（`.xlsx` / `.xls`）或 CSV 批量导入库存；导入模板仅需「清单包号、质量（kg）、仓库」三列，系统按「物料批次-设备-包号」自动识别并补全物料批次、设备、包号，校验失败整批不导入
- 可编辑单条库存明细（批号 / 设备 / 包号 / 重量 / 仓库）
- 修改包号时自动同步更新清单包号，冲突时明确报错

#### 🔍 数据查询

- **入库查询**：按时间范围、仓库、设备、批号组合查询；操作按钮为清空、汇总、查询。点击「汇总」按仓库、物料批次、设备分组汇总包数与质量合计；点击「查询」显示入库明细；汇总结果与查询列表默认隐藏，只显示最新按钮结果
- **出库查询**：按日期、仓库、车次、批号组合查询；操作按钮为清空、汇总、查询。点击「汇总」按仓库、车次、物料批次分组汇总包数与质量合计；点击「查询」显示出库单列表；汇总结果与查询列表默认隐藏，只显示最新按钮结果
- 入库/出库汇总结果均显示分组数、合计包数与合计质量；点击汇总结果任意一行可查看对应明细（入库明细列为序号、清单包号、质量（kg）、仓库、包装形式、入库时间；出库明细列为序号、清单包号、质量（kg）、仓库、车次、出库时间）
- 汇总结果、汇总明细与查询结果均支持一键导出为 Excel（`.xlsx`）

#### ⚙️ 系统管理

主菜单「系统管理」对所有登录用户可见，进入后默认显示「账号设置」页签：

- **个人用户名修改**：输入新用户名保存即可（内置超级管理员 `admin` 不允许改名）；用户名不能为空、不超过 64 个字符且不能与已有用户重名；修改后旧用户名立即失效，当前会话保持有效
- **个人密码修改**：校验原密码、新密码至少 6 位且不能与原密码相同，新密码两次输入需一致；修改后其他旧会话立即失效
- 管理员登录后在系统管理页额外显示「账号管理」「仓库管理」「数据库备份」「审计日志」四个页签，原主菜单管理员专属入口已合并至此，切换页签时按需加载数据；普通用户看不到管理员页签

#### 👥 账号管理（管理员，系统管理 → 账号管理）

- 新增 / 修改 / 删除系统账号
- 两级权限：管理员（可管理仓库、账号、备份、审计日志）与普通用户（仅收发存操作与个人账号设置）
- 支持批量导入账号（CSV，限制 1MB / 200 个账号）
- 密码使用 werkzeug 加盐哈希存储，旧 MD5 密码在登录时自动透明升级
- **首次登录强制改密**：新库默认 admin、新建账号、导入账号、被管理员重置密码的账号，首次登录必须修改密码（至少 6 位）后才能使用系统
- 修改密码、重置密码、改角色、删除账号后，该账号旧的登录会话立即失效

#### 🏭 仓库管理（管理员，系统管理 → 仓库管理）

- 新增 / 修改 / 删除仓库
- 所有页面的仓库选项从接口动态加载，全局缓存、改动即时生效
- 默认初始化两个仓库：`仓库1`、`仓库2`

#### 💾 数据库备份（管理员，系统管理 → 数据库备份）

- 手动创建数据库备份（`sqlite3.backup()`，WAL 模式下安全一致）
- 查看备份列表、删除旧备份
- 升级前自动备份
- **备份文件最多保留 7 天**：启动、创建、查看、删除时自动清理超过 7 天的 `backup/wms_*.db`，并写入审计日志

#### 📋 审计日志（管理员，系统管理 → 审计日志）

- 记录登录/登出/登录失败、修改用户名、改密、账号增删改导入、仓库增删改、入库、出库、库存修改/导入、备份创建/删除/自动清理等操作
- 包含操作人、角色、时间、操作类型、对象、详情、IP
- 管理员可按模块、操作人、日期范围、关键字筛选并分页查看

### 技术特性

#### 数据安全

| 特性 | 说明 |
|---|---|
| **原子出库** | `BEGIN IMMEDIATE` + `INSERT..SELECT WHERE NOT EXISTS`，配合 `list_no` 唯一索引，并发也不会重复出库 |
| **会话密钥** | 首次启动自动生成随机 `.secret_key`（0600），绝不硬编码；支持环境变量注入；不写进 systemd unit |
| **密码存储** | werkzeug scrypt 加盐哈希，旧 MD5 密码登录时自动升级；首次登录强制改密 |
| **会话校验** | 每次请求查库校验用户存在、角色与 `session_ver`；改密/重置密码/改角色/删号后旧会话立即失效 |
| **CSRF 防护** | 所有写接口校验同源 `Origin`/`Referer` 或 `X-Requested-With` 请求头，拒绝外部来源与 `Origin: null` |
| **安全响应头** | CSP（脚本仅允许本地 `'self'`）、`X-Frame-Options: DENY`、`nosniff`、`Referrer-Policy`；`/api/` 响应 `no-store` |
| **请求限制** | 请求体最大 5MB；入库/出库单次最多 500 条；库存查询默认 5000 条、上限 20000 条并提示截断 |
| **WAL 模式** | 读写并发友好，备份使用 `sqlite3.backup()` 保证一致性；数据库与备份文件权限 0600 |
| **外键约束** | 数据库层面保证关联数据完整性；被单据引用的仓库禁止删除 |
| **审计留痕** | 所有关键操作落库，可追溯 |
| **统一时区** | 全部时间使用北京时间（UTC+8） |
| **XSS 防护** | 前端事件委托 + 所有动态输出经 HTML 转义；导出库 SheetJS 本地托管 |
| **登录限速** | 同一来源+用户名 5 分钟内连续失败 5 次即锁定（SQLite 持久化，多 worker 共享），返回 429 |
| **非 root 运行** | Root 安装脚本创建专用系统用户 `wms` 运行服务，密钥等环境变量放 0600 的 `/etc/wms/wms.env` |
| **备份保留** | 备份文件最多保留 7 天，自动清理并记审计 |

#### 性能与运维

- 全部高频查询列已建索引，库存校验使用 `NOT EXISTS` 批量判断（避免 N+1）
- 静态资源走 ETag 协商缓存（内容未变返回 304）
- gunicorn 多 worker，模块加载时自动建表迁移，多进程安全（文件锁）
- 服务崩溃自动重启（systemd `Restart=always`）

#### 技术栈

| 层 | 选型 |
|---|---|
| 后端 | Python 3.11+ / Flask 3.x |
| 数据库 | SQLite 3（WAL 模式） |
| WSGI | gunicorn |
| 前端 | 原生 HTML / CSS / JavaScript（无构建） |
| 部署 | systemd（系统级或用户级）/ 可选 nginx 反代 |
| 依赖 | 仅 3 个：`Flask`、`flask-cors`、`gunicorn` |

---

## Linux 服务器部署

提供两个一键脚本，按**你想要的运行身份**选择：

| 脚本 | 适用场景 |
|---|---|
| `install.sh` | 有 root 权限，装到 `/opt/wms`，系统级 systemd，**推荐用于生产** |
| `install-user.sh` | 没有 root 或不想动系统目录，装到 `~/apps/wms`，systemd --user |

两个脚本都支持 **安装 / 升级 / 卸载**，且：

- 自动安装系统依赖（python3 / venv / git / curl）
- 自动克隆源码、创建虚拟环境、安装 Python 依赖（优先国内镜像）
- 自动生成随机会话密钥并固化，重启不失效
- 升级前自动备份数据库
- 重复执行 `install` 会自动转为升级流程（幂等）
- 目标目录非空且不是本项目时**拒绝执行**，避免误覆盖

**前置要求**：Linux（Debian / Ubuntu 等 apt 系）+ systemd。

---

### 方式一：Root 一键脚本

装到 `/opt/wms`，服务名 `wms`，系统级 systemd 管理。

#### 安装

```bash
curl -fsSL https://raw.githubusercontent.com/dakerclaw/wms/main/install.sh | sudo bash -s -- install
```

自定义端口和目录：

```bash
curl -fsSL https://raw.githubusercontent.com/dakerclaw/wms/main/install.sh | sudo bash -s -- install --port 8080 --app-dir /opt/wms
```

也可以先下载再执行：

```bash
curl -fsSLO https://raw.githubusercontent.com/dakerclaw/wms/main/install.sh
chmod +x install.sh
sudo ./install.sh install
```

安装完成后访问 `http://<服务器IP>:5000`，默认管理员 **admin / admin001**（首次登录会强制要求修改密码，至少 6 位）。

服务由专用系统用户 `wms`（非 root）运行，监听参数与会话密钥写入 `/etc/wms/wms.env`（0600，仅 root 可读）；应用目录 `/opt/wms` 归属 `wms`。可用 `WMS_SERVICE_USER=xxx` 自定义该用户名。

#### 常用参数

| 参数 | 说明 | 默认值 |
|---|---|---|
| `--port N` | 监听端口 | `5000` |
| `--app-dir P` | 应用目录 | `/opt/wms` |

#### 服务管理

```bash
sudo systemctl start wms        # 启动
sudo systemctl stop wms         # 停止
sudo systemctl restart wms      # 重启
sudo systemctl status wms       # 状态
journalctl -u wms -f            # 实时日志
```

---

### 方式二：普通用户一键脚本

装到 `~/apps/wms`，服务用 **systemd --user** 守护，不写 `/etc`。除安装系统依赖外无需 root。

#### 安装

```bash
curl -fsSL https://raw.githubusercontent.com/dakerclaw/wms/main/install-user.sh | bash -s -- install
```

自定义端口和目录：

```bash
curl -fsSL https://raw.githubusercontent.com/dakerclaw/wms/main/install-user.sh | bash -s -- install --port 8080 --app-dir ~/apps/wms
```

#### 服务管理

```bash
systemctl --user start wms      # 启动
systemctl --user stop wms       # 停止
systemctl --user restart wms    # 重启
systemctl --user status wms     # 状态
journalctl --user -u wms -f     # 实时日志
```

#### ⚠️ 必须了解：关于 linger

普通用户的 `systemd --user` 实例**默认只在登录会话期间存在**——SSH 断开后服务会停止。

希望服务在退出登录后继续运行、并能开机自启，需要启用 linger：

```bash
sudo loginctl enable-linger $USER
```

脚本会自动尝试启用（失败时只告警不中断）。若脚本报错
「当前没有可用的 systemd --user 实例」，按下面处理：

1. 执行 `sudo loginctl enable-linger $USER`
2. **重新登录**服务器
3. 再次运行安装命令

> 长期运行的生产环境，建议直接用 root 版 `install.sh`——系统级 systemd 没有这个限制。

---

### 升级

升级会自动：**备份数据库** → 拉取最新代码 → 更新依赖 → 重启服务 → 健康检查。
若已是最新版本则直接跳过，不做无谓重启。

**Root 方式：**

```bash
curl -fsSL https://raw.githubusercontent.com/dakerclaw/wms/main/install.sh | sudo bash -s -- update
```

**普通用户方式：**

```bash
curl -fsSL https://raw.githubusercontent.com/dakerclaw/wms/main/install-user.sh | bash -s -- update
```

若本地有未提交改动，脚本会自动 `git stash` 后继续，不会因冲突卡住。

### 卸载

默认**保留数据库**（导出到独立目录后删除应用），避免误删生产数据。

**Root 方式：**

```bash
# 保留数据库（备份到 /root/wms_data_<时间戳>/）
curl -fsSL https://raw.githubusercontent.com/dakerclaw/wms/main/install.sh | sudo bash -s -- uninstall

# 彻底删除（含数据库与备份，不可恢复）
curl -fsSL https://raw.githubusercontent.com/dakerclaw/wms/main/install.sh | sudo bash -s -- uninstall --purge
```

**普通用户方式：**

```bash
# 保留数据库（备份到 ~/wms_data_<时间戳>/）
curl -fsSL https://raw.githubusercontent.com/dakerclaw/wms/main/install-user.sh | bash -s -- uninstall

# 彻底删除
curl -fsSL https://raw.githubusercontent.com/dakerclaw/wms/main/install-user.sh | bash -s -- uninstall --purge
```

### 两种方式对比

| 项目 | Root 脚本 `install.sh` | 普通用户脚本 `install-user.sh` |
|---|---|---|
| 安装目录 | `/opt/wms` | `~/apps/wms` |
| 服务类型 | 系统级 systemd | systemd --user |
| 服务名 | `wms.service` | `wms.service`（用户级） |
| 管理命令 | `systemctl ... wms` | `systemctl --user ... wms` |
| 服务运行身份 | 专用系统用户 `wms`（非 root） | 当前普通用户 |
| 日志 | `journalctl -u wms -f` | `journalctl --user -u wms -f` |
| 需要 root | 全程 | 仅装系统依赖时 |
| 退出登录后运行 | ✅ 默认 | ⚠️ 需 enable-linger |
| 开机自启 | ✅ 默认 | ⚠️ 需 enable-linger |
| 安装配置 | `/etc/wms/install.conf` + `/etc/wms/wms.env` | `<app-dir>/.install.conf` |
| 推荐场景 | 生产环境 | 个人测试 / 无 root 环境 |

### 部署后配置

#### 修改默认密码

默认管理员为 `admin / admin001`。**首次登录会强制弹出不可关闭的改密窗口**，新密码至少 6 位且不能与原密码相同；改密完成前不能访问其他业务接口。
新建账号、批量导入账号、管理员重置密码后的账号同样在首次登录时强制改密。密码使用强哈希存储，管理员可在「系统管理 → 账号管理」中重置（重置后旧会话立即失效）。

#### 反向代理（可选）

如需用 80/443 端口或绑定域名，用 nginx 反代到应用端口。全部流量挂在根路径时：

```nginx
server {
    listen 80;
    server_name wms.example.com;
    client_max_body_size 10M;

    location / {
        proxy_pass http://127.0.0.1:5000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 120s;
    }
}
```

```bash
sudo nginx -t && sudo systemctl reload nginx
```

反代后建议同时设置 `WMS_TRUST_PROXY=1`，让应用信任 `X-Forwarded-For` / `X-Forwarded-Proto`（登录限速按真实来源 IP 计数、HTTPS 场景识别协议）。**不要**在未经过可信反代时开启该变量，否则客户端可伪造来源 IP。

```bash
# Root 方式
sudo systemctl edit wms
# 添加：
[Service]
Environment=WMS_TRUST_PROXY=1

sudo systemctl daemon-reload && sudo systemctl restart wms

# 普通用户方式
systemctl --user edit wms   # 同样添加 Environment=WMS_TRUST_PROXY=1
systemctl --user daemon-reload && systemctl --user restart wms
```

> 应用已对写接口做同源 CSRF 校验：浏览器跨站表单/脚本无法携带自定义请求头，跨站请求会被 403 拒绝。
> 若确需跨域调用 API，需同时设置 `WMS_CORS_ORIGINS=https://a.example,https://b.example`（逗号分隔，默认空即仅同源）；直接调用 API 的脚本在无 `Origin`/`Referer` 时需带 `X-Requested-With: XMLHttpRequest`。

#### 挂载到子路径（如 example.com/wms/）

若域名根路径已被其他站点占用，可把 WMS 挂到子路径下。应用内置子路径支持，
只需在 nginx 去掉前缀，并设置 `WMS_BASE_PATH`：

**nginx 配置：**

```nginx
location = /wms { return 301 /wms/; }

location /wms/ {
    rewrite ^/wms/(.*)$ /$1 break;      # 去掉 /wms 前缀再转发
    proxy_pass http://127.0.0.1:5000;
    proxy_http_version 1.1;
    proxy_set_header Host              $host;
    proxy_set_header X-Real-IP         $remote_addr;
    proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    client_max_body_size 20m;
    proxy_read_timeout   300s;
}
```

**应用设置**（让页面生成的静态资源与 API 地址带上 `/wms/` 前缀）：

```bash
# Root 方式
sudo systemctl edit wms
# 添加：
[Service]
Environment=WMS_BASE_PATH=/wms/

sudo systemctl daemon-reload && sudo systemctl restart wms

# 普通用户方式
systemctl --user edit wms   # 同样加 Environment=WMS_BASE_PATH=/wms/
systemctl --user daemon-reload && systemctl --user restart wms
```

配置后访问 `https://example.com/wms/` 即可。`WMS_BASE_PATH` 不设置时默认 `/`，即根路径部署。

#### 启用 HTTPS

部署 HTTPS（如 nginx 终止 TLS 后反代到本机 5000 端口）后，让会话 Cookie 带上 `Secure` 标记，并信任反代协议头：

```bash
# Root 方式
sudo systemctl edit wms
# 添加：
[Service]
Environment=WMS_HTTPS=1
Environment=WMS_TRUST_PROXY=1

# 普通用户方式
systemctl --user edit wms   # 同样添加以上两行 Environment=
```

> 说明：Root 安装脚本把监听地址/worker 数/HTTPS 开关/会话密钥放在 `/etc/wms/wms.env`（0600，仅 root 可读）；`update` 会按安装配置重写该文件，长期自定义变量请用 `systemctl edit wms` 的 drop-in 或修改 `/etc/wms/install.conf` 中的安装参数。

#### 环境变量

| 变量 | 说明 | 默认值 |
|---|---|---|
| `WMS_BIND` | 监听地址 | `0.0.0.0:5000` |
| `WMS_WORKERS` | gunicorn 进程数 | `2` |
| `WMS_SECRET_KEY` | 会话密钥（不设则自动生成到 0600 的 `.secret_key` 文件，不写入 unit） | 自动生成 |
| `WMS_HTTPS` | 设为 `1` 时 Cookie 带 Secure | `0` |
| `WMS_TRUST_PROXY` | 设为 `1` 时信任反代 `X-Forwarded-*` 头（需在可信反代后开启） | `0` |
| `WMS_DB_PATH` | 数据库路径 | `<app-dir>/wms.db` |
| `WMS_BACKUP_DIR` | 备份目录 | `<app-dir>/backup` |
| `WMS_BASE_PATH` | 子路径部署时的挂载前缀，如 `/wms/` | `/` |
| `WMS_CORS_ORIGINS` | 跨域白名单（逗号分隔；默认空即仅允许同源） | 空 |
| `WMS_MAX_BODY_BYTES` | 请求体大小上限（字节），超出返回 413 | `5242880`（5MB） |
| `WMS_SERVICE_USER` | 仅 `install.sh` 使用：服务运行系统用户 | `wms` |

---

## 数据备份与恢复

### 备份

两种方式：

1. **系统内手点**：管理员登录 →「系统管理 → 数据库备份」→ 创建备份
2. **升级自动**：每次 `update` 前自动备份到 `backup/wms_pre_upgrade_<时间戳>.db`

> ⚠️ 不要直接用 `cp` 复制 `wms.db`——WAL 模式下可能有未落盘数据。
> 系统使用 `sqlite3.backup()`，能保证快照一致性。

> 📌 **自动保留期限**：`backup/` 下的 `wms_*.db`（含升级前的 `wms_pre_upgrade_*.db`）最多保留 **7 天**。
> 服务启动、创建备份、查看备份列表、删除备份时都会按文件修改时间自动清理超过 7 天的文件，并写入 `backup_cleanup` 审计日志。
> 如需长期归档，请在到期前将备份文件复制到其他位置。

### 恢复

```bash
# 1. 停止服务
sudo systemctl stop wms          # 或 systemctl --user stop wms

# 2. 备份当前库（以防万一）
mv /opt/wms/wms.db /opt/wms/wms.db.bak

# 3. 拷入备份文件
cp /opt/wms/backup/wms_20260101_120000.db /opt/wms/wms.db

# 4. 启动服务
sudo systemctl start wms
```

---

## 目录结构

```
/opt/wms/                     # 或 ~/apps/wms
├── app.py                    # 后端主程序（含建表与迁移）
├── requirements.txt          # Python 依赖
├── gunicorn.conf.py          # gunicorn 配置
├── install.sh                # Root 一键脚本
├── install-user.sh           # 普通用户一键脚本
├── .secret_key               # 自动生成的会话密钥（0600，勿提交）
├── wms.db                    # SQLite 数据库（0600，自动生成）
├── wms.db-wal / -shm         # WAL 临时文件
├── venv/                     # Python 虚拟环境
├── logs/                     # gunicorn 日志
├── backup/                   # 数据库备份（0700，最多保留 7 天）
├── static/
│   ├── css/style.css
│   └── js/
│       ├── app.js
│       └── vendor/
│           └── xlsx.full.min.js  # SheetJS 0.20.3 本地副本（无外链 CDN）
└── templates/
    └── index.html
```

Root 方式额外生成 `/etc/wms/wms.env`（0600）存放监听地址、worker 数、HTTPS 开关与会话密钥；服务以专用系统用户 `wms` 运行。

---

## 改动记录

### 2027-01-02 精简出库单详情与库存查询结果列

- 出库单详情表格仅保留「序号 / 出库单号 / 清单包号 / 重量（kg）」四列，移除物料批号、设备、包号列；详情导出同步为这四列。
- 库存管理「库存查询」结果表格不再显示「设备」「包号」列（保留物料批次、清单包号、质量、仓库、包装形式、入库时间、操作），导出查询结果同步移除这两列；空数据占位列数改为 7。筛选条件、修改弹窗和库存统计页签不受影响。

### 2027-01-02 修复登录密码输入被强制大写

- 登录页与所有密码输入框（登录密码、账号设置原密码/新密码/确认密码、账号管理密码、编辑账号密码、首次登录强制改密弹窗）统一加上 `no-uppercase` 类。
- `static/css/style.css` 新增 `input[type="password"] { text-transform: none !important; }`，彻底禁止全局 `.form-control` 的大写样式作用于密码框。
- `tools/check_system_manage_ui.mjs` 增加密码框不被大写的回归断言。

### 2027-01-01 去掉数据概览并新增系统管理页面

- 移除「数据概览」主菜单入口与 `page-overview` 页面，后端 `/api/overview` 接口一并移除，清理对应前端逻辑与样式。
- 新增「系统管理」页面（`page-system-manage`），所有登录用户可见：普通用户默认进入「账号设置」，可修改个人用户名与登录密码。
- 管理员在系统管理页额外拥有「账号管理」「仓库管理」「数据库备份」「审计日志」四个页签，原主菜单管理员专属卡片、独立页面与备份弹窗全部合并进系统管理页；切换页签时按需加载数据，普通用户不显示管理员页签。
- 后端新增 `POST /api/change-username`：校验非空、长度、重名与可选当前密码；禁止修改内置超级管理员 `admin` 的用户名；成功后更新当前会话用户名，旧用户名立即无法登录；写入审计动作 `username_change`（模块 auth，动作名「修改用户名」）。
- 新增 `tools/check_system_manage.py`、`tools/check_system_manage_ui.mjs`，`tools/test_app.py` 改为验证 `/api/overview` 已返回 404，`tools/verify-139.sh` 更新页面/脚本/接口部署检查项。

### 2027-01-01 入库查询与出库查询增加汇总按钮和汇总结果

- 入库查询、出库查询新增「汇总」按钮及「清空」按钮，汇总结果卡片与查询列表卡片默认隐藏；点击「汇总」只显示汇总结果（隐藏查询列表），点击「查询」只显示查询列表（隐藏汇总结果），与库存管理页面交互一致。
- 入库汇总按仓库、物料批次、设备分组统计包数与质量合计；出库汇总按仓库、车次、物料批次分组统计包数与质量合计；卡片显示分组数、合计包数与合计质量，支持导出汇总 Excel。
- 点击汇总结果任意一行可查看对应明细（精确匹配分组字段并沿用日期筛选），支持导出明细 Excel。
- 后端新增 `/api/inbound/summary`、`/api/inbound/summary/details`、`/api/outbound/summary`、`/api/outbound/summary/details`，复用查询过滤逻辑；结果超过上限时截断并保留完整分组数与合计。
- 新增 `tools/check_query_summary.py`、`tools/check_query_summary_ui.mjs`，并在 `tools/verify-139.sh` 增加部署检查项。

### 2026-12-31 库存导入模板精简为三项并自动识别清单包号

- 导入模板精简为「清单包号、质量（kg）、仓库」三列；包装形式仍作为可选列（默认「标包」），入库时间按导入时刻记录。
- 导入时自动识别清单包号（格式：物料批次-设备-包号，批次可含短横线时从右侧拆分），补全物料批次、设备、包号后写入库存；前端解析与后端接口均支持仅提供清单包号。
- 保留对旧格式（物料批次、设备、包号、质量、仓库）导入文件的兼容；格式错误的清单包号会逐行提示「清单包号格式错误（应为 物料批次-设备-包号）」。
- `static/js/app.js` 新增 `splitInventoryListNo`，`downloadInventoryTemplate` 输出三列模板；`templates/index.html` 导入弹窗说明同步更新。
- `app.py` 新增 `_parse_list_no`，`/api/inventory/import` 在存在 `list_no` 时以其为准自动补全并校验格式；`tools/check_inventory_import.py`、`tools/check_inventory_ui.mjs` 补充三列模板、清单包号拆分与错误提示用例。

### 2026-12-31 库存管理结果区默认隐藏，只显示最新按钮结果

- 统计结果卡片与库存列表卡片默认隐藏，进入页面只显示条件与按钮。
- 点击「统计」后只显示统计结果卡片（隐藏库存列表卡片）；点击「查询」后只显示库存列表卡片（隐藏统计结果卡片）；点击「清空」或重新进入页面时隐藏两个结果卡片并重置内容。
- 导入库存或修改保存后自动刷新库存列表时只显示库存列表卡片。

### 2026-12-31 库存管理统一页面：并入库存查询功能并增加清单包号筛选

- 「库存管理」页面去掉页签，统一为一页：条件区包含入库开始/结束日期、仓库、设备、清单包号；操作按钮为清空、统计、查询、导入库存；统计结果与库存列表同页展示并各自提供导出 Excel 按钮。
- 库存查询全部功能并入该页：查询、导出查询结果、导入库存、库存列表修改；`/api/inventory` 新增 `date_start`/`date_end` 可选筛选（按入库时间，日期端点补全），与统计条件口径一致。
- `/api/inventory/stats` 新增 `list_no` 模糊筛选；`/api/inventory/stats/details` 同步支持 `list_no`，统计结果点击行查看明细时沿用统计时的清单包号条件。
- 库存查询与统计默认均不自动执行，点击对应按钮后按当前条件请求；清空按钮重置全部条件与两个结果区。
- 移除页签样式 `.inv-tabs` / `.inv-tab`；`tools/check_inventory_stats.py`、`tools/check_inventory_filter.py`、`tools/verify-139.sh` 同步补充用例与检查。

### 2026-12-31 库存查询与库存统计合并为「库存管理」

- 主菜单原「库存查询」「库存统计」两张卡片合并为「库存管理」入口。
- 库存管理页通过页签切换「库存查询」（仓库/设备/清单包号筛选、修改、导入、导出）与「库存统计」（入库日期区间、仓库、设备筛选，统计与导出）；进入页面默认显示库存查询，统计页签默认不自动统计。
- 移除独立页面 `page-inventory-stats`，`/api/inventory` 与 `/api/inventory/stats` 接口保持不变。
- 新增页签样式 `.inv-tabs` / `.inv-tab`（含移动端适配）。
- 统计结果行支持点击查看对应明细：新增 `GET /api/inventory/stats/details`（按统计时的日期区间与仓库/物料批次/设备精确匹配在库明细，返回总数、总质量与截断信息），前端新增明细弹窗并支持导出 `库存统计明细_YYYY-MM-DD.xlsx`；明细列表与导出仅显示序号、清单包号、质量（kg）、仓库、包装形式、入库时间；`tools/check_inventory_stats.py` 与 `tools/check_inventory_ui.mjs` 补充明细接口与导出用例。

### 2026-12-30 库存统计页调整：日期区间、去掉汇总卡片

- 统计时间区间改为日期区间（`type="date"`，按入库日期筛选，开始日 00:00:00 至结束日 23:59:59）。
- 去掉中间的库存数量、质量合计、分组数汇总卡片，只保留下方统计结果表格。
- `readme.md` 同步说明。

### 2026-12-30 新增库存统计模块（普通用户可用）

- 新增 `GET /api/inventory/stats`：统计当前在库物料（排除已出库），按仓库、物料批次、设备分组返回数量（包）与质量合计，并返回总计数量、总质量与分组数；支持 `date_start`/`date_end`（按入库时间，日期/分钟端点补全）、`factory`、`equipment`（模糊）过滤，超限截断提示。
- 主菜单新增「库存统计」入口（普通用户与管理员均可见）；新增统计页：时间区间、仓库、设备筛选，汇总卡片（库存数量、质量合计、分组数），结果表格与导出 Excel；进入页面默认不统计，点击「统计」按钮后按条件统计，清空仅重置条件与结果。
- 新增测试 `tools/check_inventory_stats.py`，`tools/check_inventory_ui.mjs` 补充库存统计导出用例。

### 2026-12-30 移除数据清理功能

- 移除管理员菜单「数据清理」入口及清理弹窗（`openCleanModal` / `previewClean` / `doClean`）。
- 移除后端 `/api/records/preview`（GET）与 `/api/records/delete`（POST）接口，以及 `records_delete` 审计动作与「数据」模块筛选项；历史审计日志仍保留可查。
- 数据清理会连带影响实时计算的库存，移除后入库/出库历史只能通过修改或恢复数据库备份处理。

### 2026-12-28 安全加固、首次登录强制改密与备份 7 天清理

#### 认证与会话
- 首次登录强制改密：`users.must_change_pwd` 标记，默认 `admin`（初始密码仍为 `admin001`）、新建账号、批量导入账号、管理员重置密码后的账号均需首次登录改密（不可关闭弹窗，至少 6 位且不能与原密码相同）；未改密前除改密/登出/会话查询外接口均返回 403。
- 会话失效：新增 `users.session_ver`，每次请求查库校验用户存在、角色与版本；改密、重置密码、修改角色、删除账号后旧会话立即失效（401）。
- 密码校验时序防护：不存在的用户名也执行一次等价哈希校验；旧 MD5 密码登录后透明升级为加盐哈希。
- 登录限速从进程内字典迁移到 SQLite `login_throttle` 表，多 worker 共享、支持代理真实 IP，返回 429。
- 修复：普通用户登出、登录失败审计的操作人记录更准确；未登录调用登出不再写审计。

#### CSRF、响应头与请求限制
- 所有 `/api/` 写方法强制同源校验：`Origin`/`Referer` 必须为当前 Host 或 `WMS_CORS_ORIGINS` 白名单，拒绝 `Origin: null`；无来源时必须携带 `X-Requested-With: XMLHttpRequest`（前端 `api()` 统一附带）。
- 增加安全响应头：CSP（脚本仅允许本地 `'self'`）、`X-Frame-Options: DENY`、`X-Content-Type-Options: nosniff`、`Referrer-Policy: same-origin`；`/api/` 响应 `Cache-Control: no-store`。
- 请求体上限 5MB（`WMS_MAX_BODY_BYTES`，超出返回 413）；入库/出库单次最多 500 条；账号导入限制 1MB / 200 行。
- 静态资源改用本地托管的 SheetJS 0.20.3（`static/js/vendor/xlsx.full.min.js`），移除第三方 CDN，离线/内网可用。
- 可选信任反向代理头：`WMS_TRUST_PROXY=1` 时启用 `ProxyFix`（配合 `WMS_HTTPS=1` 与 nginx 反代）。

#### 数据校验与一致性
- 统一质量校验：入库/出库/修改库存/导入库存均拒绝 `NaN`、`Infinity`、非数字、≤0；修改库存校验仓库存在；出库非法质量返回 400。
- `items` 非数组或元素非对象返回 400（不再 500）；导入库存非法 `row` 优雅处理。
- 入库提交内重复清单包号、历史重复清单包号返回 409/400；数据库增加 `inbound_items(list_no)` 与 `outbound_items(list_no)` 唯一索引，出库保持事务 + 唯一索引双重防重。
- 修改库存：已出库物料禁止修改（409）；修改清单包号同时检查入库与出库冲突。
- 仓库：排序号必须为整数；改名级联更新历史单据仓库名；被单据引用的仓库禁止删除。
- 账号：角色白名单校验，缺省角色沿用原值；用户名/密码长度校验。
- 查询：入库/出库查询日期终点补全到分钟末尾（`datetime-local` 不再漏掉结束分钟内记录）；出库查询改用范围条件走索引；入库/出库查询上限 5000 条（`limit` 可调，硬上限 20000），库存查询默认 5000 条，超限返回 `truncated` 并在前端提示缩小范围。
- 审计查询 `username`/`keyword` 转义 `%`、`_` 通配符；审计详情/target 截断入库；新增 `password_change`、`backup_cleanup` 动作及动作/用户索引。
- 修复 `escHtml(0)` 返回空、前端多处动态内容补转义（仓库、账号、备份、入库/出库/库存重量等）。
- 前端提交按钮补防重复提交（登录、改密、入库/出库、账号导入、仓库/账号/库存修改）；查询截断提示；导出文件名使用本地日期；导出组件缺失时友好提示。
- 导入库存模板去掉不参与导入的「清单包号/入库时间」列，避免误导。

#### 备份与部署
- 备份文件（`backup/wms_*.db`，含升级前备份）最多保留 7 天：启动、创建、列表、删除时按 mtime 自动清理超期文件并写入审计日志；备份目录 0700、备份文件 0600；创建/列表接口返回 `keep_days` 与清理数量。
- 数据库文件权限 0600；会话密钥 `.secret_key` 权限 0600；空密钥自动生成。
- `install.sh`（Root）：创建专用系统用户 `wms`（`WMS_SERVICE_USER` 可改）运行服务，不再以 root 运行；监听地址/worker/HTTPS 开关/会话密钥写入 0600 的 `/etc/wms/wms.env`（`EnvironmentFile=`），不再写入 unit；升级时迁移用户与权限；卸载清理 env 文件。
- `install-user.sh`（普通用户）：unit 不再写 `WMS_SECRET_KEY`，应用自动读取 0600 的 `.secret_key`；unit 文件权限 0600；安装提示首次登录强制改密与备份 7 天保留。
- 文档同步更新安全特性、环境变量、反代/HTTPS 说明、备份保留期限与目录结构。

#### 回归验证
- 离线自动化：`tools/test_app.py`（98 项）、`tools/review_probe.py`（16 项）、`tools/check_inventory_import.py`、`tools/check_audit_log.py`、`tools/check_inventory_filter.py`、`tools/check_inventory_stats.py`、`tools/check_inventory_ui.mjs`、`tools/test_migrate.py`（旧库副本迁移与强制改密流程）全部通过。

---

## 私有版权

本项目为**私有软件**，保留所有权利。

- **著作权**：Copyright © 2026 dakerclaw. All rights reserved.
- **授权范围**：仅限著作权人明确授权的内部使用。未经书面许可，不得复制、分发、
  修改、公开发布、商业使用，或用于任何衍生作品。
- **无担保声明**：本软件按「现状」提供，不附带任何明示或暗示的担保，包括但不限于
  适销性、特定用途适用性与非侵权担保。在任何情况下，著作权人均不对因使用本软件
 而产生的任何索赔、损害或其他责任负责。
- **数据责任**：使用者应自行建立并维护数据备份机制。仓储数据属于关键业务数据，
  建议至少保留每日备份。
- **第三方组件**：本项目依赖 Flask（BSD-3-Clause）、flask-cors（MIT）、
  gunicorn（MIT），其授权条款各自适用。

如需商业授权或定制开发，请联系著作权人。

---

<div align="right">
<sub>WMS 物料管理系统 · 私有软件</sub>
</div>
