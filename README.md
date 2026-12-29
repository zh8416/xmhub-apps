# xmhub-apps

面向 Xiaomi NAS Plugin Hub 的多应用仓库，每个 mihub 应用独立放在 `apps/<应用ID>/` 下，保留各自的 `plugin.json`、`backend/`、`ui/`、`icon.png` 与发布配置，便于统一维护与持续扩展。

上游插件市场项目：[zhao0349/xiaomi-nas-plugin-hub](https://github.com/zhao0349/xiaomi-nas-plugin-hub)（Hub 服务、SDK、打包签名工具与图标风格均源自该项目）。

## 目录结构

```text
apps/
├── iscsi/      iSCSI 存储（版本 1.0.16）
├── storage/    存储与重复文件治理（版本 0.4.3）
├── events/     事件通知中心(测试)（版本 0.2.6）
├── usbbackup/  USB备份（版本 1.0.10）
└── nasbackup/  多版本备份（版本 0.2.0）
```

## 已收录应用

| 目录 | 应用 | 说明 |
| --- | --- | --- |
| `apps/iscsi` | iSCSI 存储 | Target / LUN / CHAP / 在线会话管理 |
| `apps/storage` | 存储与重复文件治理 | 空间占用、重复文件、大文件、自建回收站、逐层目录选择与 NAS VPU 硬解预览 |
| `apps/events` | 事件通知中心(测试) | 日志中文归纳、活跃告警、PushPlus 与 Webhook 通知渠道 |
| `apps/usbbackup` | USB备份 | 类群晖 USB Copy：USB/NAS 双向导入导出与方向锁定、逐层目录选择、插入即备份（仅运行期新接入触发）/定时/手动、多版本硬链接去重（exFAT/FAT32 自动降级全量）+ Smart Recycle 轮换、增量/镜像、实时进度与审计 |
| `apps/nasbackup` | 多版本备份 | 类群晖 Hyper Backup（部分）：只读内容寻址仓库、4 MiB 分块去重、多版本轮换与孤儿块回收、版本浏览器逐层预览、单文件下载与自选版本/单文件还原、完整性检查，支持本地 / WebDAV / rsync 仓库位置与增量同步 |

设备软件源：`https://raw.githubusercontent.com/zh8416/xmhub-apps/catalog/catalog.json`（由 Hub 读取 `catalog` 分支）。

## 新增应用约定

1. 在 `apps/` 下新建应用目录，目录名与 `plugin.json` 的 `id` 一致。
2. 每个应用自带 `plugin.json`、`backend/`、`ui/`、`icon.png`、`README.md`、`LICENSE`、`NOTICE.md`。
3. 发布时以应用目录为构建根，使用仓库统一签名密钥与 Actions 工作流（`scripts/publish_apps.py`）；Tag、Release 资产与 catalog 分支按应用名区分，避免多应用互相覆盖。
4. 持久数据放机主数据目录或 `/data/backup/plugins/<id>/`；不改系统 udev / syshotplug / 挂载配置，官方数据库与日志一律只读，不触碰官方回收站。
