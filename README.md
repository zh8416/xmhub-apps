# xmhub-apps

面向 Xiaomi NAS Plugin Hub 的多应用仓库，按「稳定源 / 测试源」分为 `apps/` 与 `test-apps/` 两个目录，各自独立签名、独立发布到 `catalog` 与 `catalog-test` 分支。每个插件保留自己的 `plugin.json`、`backend/`、`ui/`、`icon.png` 与发布配置，便于统一维护与持续扩展。

上游插件市场项目：[zhao0349/xiaomi-nas-plugin-hub](https://github.com/zhao0349/xiaomi-nas-plugin-hub)（Hub 服务、SDK、打包签名工具与图标风格均源自该项目）。

协作与交付规范见 [`AGENTS.md`](AGENTS.md)：先实机验收再发版、四问准入与不立项清单、公开脱敏红线、批量优化轮。

## 目录结构与两个软件源

```text
apps/                     稳定源（catalog 分支）
├── iscsi/                iSCSI 存储（1.0.26）
├── storage/              存储与重复文件治理（0.4.17）
├── usbbackup/            USB备份（1.0.20）
└── nasbackup/            多版本备份（0.2.10）

test-apps/                测试源（catalog-test 分支，独立签名密钥）
├── events/               事件通知中心(测试)（0.4.2）
├── sshterm/              SSH客户端（0.1.0，待验收）
└── hdmicast/             HDMI大屏投放（0.3.1，待验收）
```

| 软件源 | 订阅地址 | 公钥指纹（DER SHA-256） |
| --- | --- | --- |
| 稳定源 `zh8416 社区插件` | `https://raw.githubusercontent.com/zh8416/xmhub-apps/catalog/catalog.json` | `371e1235ffea5dfe417d0283982101810efb2c0b8a3496c97d744f2386249375` |
| 测试源 `zh8416 测试插件源` | `https://raw.githubusercontent.com/zh8416/xmhub-apps/catalog-test/catalog.json` | `de1885fa12dbb0b84f2f9d8a2c6a6e4427cf2bb471acd967ffec93f6f4cbf76f` |

订阅自定义源需先在插件市场右上角「自定义安装」中通过 root SSH 批准开启开发者模式，再核对仓库地址、发布者名称与公钥指纹后信任并添加。同一插件 ID 不得同时出现在两个已启用源中；切换来源时先按默认方式卸载原插件（保留配置与业务数据），再从新源安装。

## 已收录应用

| 目录 | 应用 | 说明 |
| --- | --- | --- |
| `apps/iscsi` | iSCSI 存储 | Target / LUN / CHAP / 在线会话管理，状态概览、使用限制检测、中文操作指引说明页 |
| `apps/storage` | 存储与重复文件治理 | 空间占用、重复文件（扫描记录持久化、忽略与删除局部更新）、查重文件类型、大文件、自建回收站、逐层目录选择、图片灯箱与原片直出视频预览 |
| `apps/usbbackup` | USB备份 | 类群晖 USB Copy：USB/NAS 双向导入导出与方向锁定、逐层目录选择、插入即备份（仅运行期新接入触发）/定时/手动、多版本硬链接去重（exFAT/FAT32 自动降级全量）+ Smart Recycle 轮换、增量/镜像、实时进度与审计 |
| `apps/nasbackup` | 多版本备份 | 类群晖 Hyper Backup（部分）：只读内容寻址仓库、4 MiB 分块去重、多版本轮换与孤儿块回收、版本浏览器逐层预览、单文件下载与自选版本/单文件还原、完整性检查，支持本地 / WebDAV / rsync 仓库位置与增量同步 |
| `test-apps/events` | 事件通知中心(测试) | 系统日志与插件日志归集、消息提醒 / 系统日志分层、硬盘健康与任务记录、静默规则、按告警分类的提醒设置与多渠道通知（PushPlus / 通用 Webhook） |
| `test-apps/sshterm` | SSH客户端 | 多会话 SSH 终端：会话管理、密码与私钥登录、IP/域名连接、本机快捷会话、预设命令、多设备解锁与局域网管理密码门禁（待实机最终验收） |
| `test-apps/hdmicast` | HDMI大屏投放 | 视频目录浏览与连播、手机遥控、播放规格预检、自定义待机初始页、CEC 预配置、NAS 监控看板与常驻实时看板（待实机最终验收） |

已正式发版的四个插件统一采用顶栏（从插件市场进入时的返回按钮、刷新、通知中心铃铛及清空已结束 / 清除操作）与独立「说明」页签，功能页仅保留关键操作提示，详细说明集中在说明页。

## 新增应用与发布约定

1. 稳定插件在 `apps/` 下新建目录，测试或验收中插件在 `test-apps/` 下新建目录，目录名与 `plugin.json` 的 `id` 一致；`id`、`pluginId`、`port` 全局唯一。
2. 每个应用自带 `plugin.json`、`backend/`、`ui/`、`icon.png`、`README.md`、`LICENSE`、`NOTICE.md`。
3. 发布走 `.github/workflows/release.yml`，选择 `source=stable` 或 `source=test`；`scripts/publish_apps.py` 使用对应源目录、目标分支与签名密钥构建、签名并更新清单，Tag 与 Release 资产按应用名区分，避免多应用互相覆盖。
4. 持久数据放机主数据目录或 `/data/backup/plugins/<id>/`；不改系统 udev / syshotplug / 挂载配置，官方数据库与日志一律只读，不触碰官方回收站。

## 许可

本项目采用 **GPL-3.0-or-later** 许可：

- 许可全文见根目录 [`LICENSE`](LICENSE)（GNU General Public License v3.0）；按 GPLv3 第 14 条允许采用 GPL-3.0 或任何后续版本。
- 第三方组件、素材来源与上游项目说明见根目录 [`NOTICE.md`](NOTICE.md)。
- 各应用目录（`apps/<id>/`、`test-apps/<id>/`）随包附带自己的 `LICENSE` 与 `NOTICE.md`，单独说明该插件的第三方组件与素材（例如 iSCSI 随包的 tgt 与 musl 二进制）。
- 版权所有 Copyright (C) 2026 zh8416。
