# xmhub-apps

面向 Xiaomi NAS Plugin Hub 的多应用仓库，稳定插件统一维护在 `apps/` 目录，使用独立签名密钥发布到 `catalog` 分支。每个插件保留自己的 `plugin.json`、`backend/`、`ui/`、`icon.png` 与验收记录，便于统一维护与持续扩展。

上游插件市场项目：[zhao0349/xiaomi-nas-plugin-hub](https://github.com/zhao0349/xiaomi-nas-plugin-hub)（Hub 服务、SDK 与打包签名工具源自该项目）；本仓库稳定源已收录于上游[社区扩展目录](https://github.com/zhao0349/xiaomi-nas-plugin-hub/blob/main/docs/COMMUNITY_EXTENSIONS.md)。

协作与交付规范见 [`AGENTS.md`](AGENTS.md)：先实机验收再发版、四问准入与不立项清单、提交前完整文案检查、公开脱敏红线、批量优化轮。

## 目录结构与软件源

```text
apps/                     稳定源（catalog 分支）
├── iscsi/                iSCSI 块存储（1.0.28）
├── storage/              存储分析（0.4.18）
├── usbbackup/            移动备份（1.0.21）
└── nasbackup/            多版本备份（0.2.12）
```

| 软件源 | 订阅地址 | 公钥指纹（DER SHA-256） |
| --- | --- | --- |
| 稳定源 `zh8416 社区插件` | `https://raw.githubusercontent.com/zh8416/xmhub-apps/catalog/catalog.json` | `371e1235ffea5dfe417d0283982101810efb2c0b8a3496c97d744f2386249375` |

订阅自定义源需先在插件市场右上角「自定义安装」中通过 root SSH 批准开启开发者模式，再逐字核对软件源名称、清单地址与公钥指纹无误后信任并添加；添加完成后可关闭开发者模式，已启用的源仍可正常安装与在线更新。

## 已收录应用

| 目录 | 应用 | 说明 |
| --- | --- | --- |
| `apps/iscsi` | iSCSI 块存储 | Target / LUN / CHAP / 在线会话管理，状态概览、使用限制检测、中文操作指引说明页 |
| `apps/storage` | 存储分析 | 空间占用、重复文件（扫描记录持久化、忽略与删除局部更新）、查重文件类型、大文件、自建回收站、逐层目录选择、图片灯箱与原片直出视频预览 |
| `apps/usbbackup` | 移动备份 | 类群晖 USB Copy：USB/NAS 双向导入导出与方向锁定、逐层目录选择、插入即备份（仅运行期新接入触发）/定时/手动、多版本硬链接去重（exFAT/FAT32 自动降级全量）+ Smart Recycle 轮换、增量/镜像、实时进度与审计 |
| `apps/nasbackup` | 多版本备份 | 类群晖 Hyper Backup（部分）：只读内容寻址仓库、4 MiB 分块去重、多版本轮换与孤儿块回收、版本浏览器逐层预览、单文件下载与自选版本/单文件还原、完整性检查，支持本地 / WebDAV / rsync 仓库位置与增量同步 |

四款插件统一采用顶栏（从插件市场进入时的返回按钮、刷新、通知中心铃铛及清空已结束 / 清除操作）与独立「说明」页签，功能页仅保留关键操作提示，详细说明集中在说明页。

## 新增应用与发布约定

1. 稳定插件在 `apps/` 下新建目录，目录名与 `plugin.json` 的 `id` 一致；`id`、`pluginId`、`port` 全局唯一。
2. 每个应用自带 `plugin.json`、`backend/`、`ui/`、`icon.png`、`README.md`、`LICENSE`、`NOTICE.md` 与 `test.md`。
3. 发布走仓库根目录 `.github/workflows/release.yml`，选择 `source=stable`；`scripts/publish_apps.py` 使用固定提交的 Hub SDK 构建、签名、发布中文说明的 Release 并更新 `catalog` 分支，Tag 与 Release 资产按应用名区分，避免多应用互相覆盖。
4. 持久数据放机主数据目录或 `/data/backup/plugins/<id>/`；不改系统 udev / syshotplug / 挂载配置，官方数据库与日志一律只读，不触碰官方回收站。
5. 每次提交 GitHub 前须完成一次全仓文案类完整检查（详见 `AGENTS.md` 第 2 节），覆盖显示名、版本号、路径与链接、公开脱敏以及文档与签名清单的一致性。

## 许可

本项目采用 **GPL-3.0-or-later** 许可：

- 许可全文见根目录 [`LICENSE`](LICENSE)（GNU General Public License v3.0）；按 GPLv3 第 14 条允许采用 GPL-3.0 或任何后续版本。
- 第三方组件、素材来源与上游项目说明见根目录 [`NOTICE.md`](NOTICE.md)。
- 各应用目录（`apps/<id>/`）随包附带自己的 `LICENSE` 与 `NOTICE.md`，单独说明该插件的第三方组件与素材（例如 iSCSI 随包的 tgt 与 musl 二进制）。
- 版权所有 Copyright (C) 2026 zh8416。
