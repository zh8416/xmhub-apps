# xmhub-apps

面向 Xiaomi NAS Plugin Hub 的多应用仓库，每个 mihub 应用独立放在 `apps/<应用ID>/` 下，保留各自的 `plugin.json`、`backend/`、`ui/`、`icon.png` 与发布配置，便于统一维护与持续扩展。

上游插件市场项目：[zhao0349/xiaomi-nas-plugin-hub](https://github.com/zhao0349/xiaomi-nas-plugin-hub)（Hub 服务、SDK、打包签名工具与图标风格均源自该项目）。

## 目录结构

```text
apps/
├── iscsi/      iSCSI 存储（版本 1.0.26）
├── storage/    存储与重复文件治理（版本 0.4.17）
├── events/     事件通知中心(测试)（版本 0.4.1）
├── usbbackup/  USB备份（版本 1.0.20）
└── nasbackup/  多版本备份（版本 0.2.10）
```

## 已收录应用

| 目录 | 应用 | 说明 |
| --- | --- | --- |
| `apps/iscsi` | iSCSI 存储 | Target / LUN / CHAP / 在线会话管理，状态概览、使用限制检测、中文操作指引说明页 |
| `apps/storage` | 存储与重复文件治理 | 空间占用、重复文件（扫描记录持久化、忽略与删除局部更新）、查重文件类型、大文件、自建回收站、逐层目录选择、图片灯箱与原片直出视频预览 |
| `apps/events` | 事件通知中心(测试) | 系统日志与插件日志归集、消息提醒 / 系统日志分层、硬盘健康与任务记录、静默规则、按告警分类的提醒设置与多渠道通知（PushPlus / 通用 Webhook） |
| `apps/usbbackup` | USB备份 | 类群晖 USB Copy：USB/NAS 双向导入导出与方向锁定、逐层目录选择、插入即备份（仅运行期新接入触发）/定时/手动、多版本硬链接去重（exFAT/FAT32 自动降级全量）+ Smart Recycle 轮换、增量/镜像、实时进度与审计 |
| `apps/nasbackup` | 多版本备份 | 类群晖 Hyper Backup（部分）：只读内容寻址仓库、4 MiB 分块去重、多版本轮换与孤儿块回收、版本浏览器逐层预览、单文件下载与自选版本/单文件还原、完整性检查，支持本地 / WebDAV / rsync 仓库位置与增量同步 |

五个插件统一采用顶栏（从插件市场进入时的返回按钮、刷新、通知中心铃铛及清空已结束 / 清除操作）与独立「说明」页签，功能页仅保留关键操作提示，详细说明集中在说明页。

设备软件源：`https://raw.githubusercontent.com/zh8416/xmhub-apps/catalog/catalog.json`（由 Hub 读取 `catalog` 分支）。

## 新增应用约定

1. 在 `apps/` 下新建应用目录，目录名与 `plugin.json` 的 `id` 一致。
2. 每个应用自带 `plugin.json`、`backend/`、`ui/`、`icon.png`、`README.md`、`LICENSE`、`NOTICE.md`。
3. 发布时以应用目录为构建根，使用仓库统一签名密钥与 Actions 工作流（`scripts/publish_apps.py`）；Tag、Release 资产与 catalog 分支按应用名区分，避免多应用互相覆盖。
4. 持久数据放机主数据目录或 `/data/backup/plugins/<id>/`；不改系统 udev / syshotplug / 挂载配置，官方数据库与日志一律只读，不触碰官方回收站。

## 许可

本项目采用 **GPL-3.0-or-later** 许可：

- 许可全文见根目录 [`LICENSE`](LICENSE)（GNU General Public License v3.0）；按 GPLv3 第 14 条允许采用 GPL-3.0 或任何后续版本。
- 第三方组件、素材来源与上游项目说明见根目录 [`NOTICE.md`](NOTICE.md)。
- 各应用目录（`apps/<id>/`）随包附带自己的 `LICENSE` 与 `NOTICE.md`，单独说明该插件的第三方组件与素材（例如 iSCSI 随包的 tgt 与 musl 二进制）。
- 版权所有 Copyright (C) 2026 zh8416。
