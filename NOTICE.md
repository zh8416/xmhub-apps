# 许可与第三方组件说明

本仓库（`zh8416/xmhub-apps`）的原创代码与文档采用 **GPL-3.0-or-later** 许可：

- 根目录 `LICENSE` 为 GNU General Public License v3.0 全文；按 GPLv3 第 14 条，允许按 GPL-3.0 或任何后续版本使用。
- 适用范围包括仓库根目录的 `scripts/`、`.github/workflows/`、文档，以及 `apps/<id>/` 与 `test-apps/<id>/` 下各插件的后端、前端与脚本。
- 各应用的 `plugin.json` 中 `license` 字段统一为 `GPL-3.0-or-later`；各应用目录内随包附带一份相同的 `LICENSE`、各自独立的 `NOTICE.md`。
- 版权所有 Copyright (C) 2026 zh8416。

## 各应用随包第三方组件与素材

| 应用 | 第三方组件 / 素材 | 说明 |
| --- | --- | --- |
| `apps/storage` | 设备系统自带的 `ffprobe`、`ffmpeg` 命令；HyperGlass 样式与主题初始化脚本 | 不随包分发第三方二进制，仅调用系统命令；样式沿用上游设计系统，详见 `apps/storage/NOTICE.md` |
| `apps/usbbackup` | 设备系统自带的 `rsync`、`blkid`、`df`、`umount` 命令；HyperGlass 样式与主题初始化脚本 | 不随包分发第三方二进制；样式沿用上游设计系统，详见 `apps/usbbackup/NOTICE.md` |
| `apps/nasbackup` | HyperGlass 样式与主题初始化脚本 | 仅使用 Python 3 标准库，不随包分发第三方二进制；详见 `apps/nasbackup/NOTICE.md` |
| `test-apps/events` | 设备系统自带的 `gdbus` 命令；HyperGlass 样式与主题初始化脚本 | 只读方式读取系统日志、官方 SQLite 数据库与 SMART 记录；不随包分发第三方二进制，详见 `test-apps/events/NOTICE.md` |
| `apps/iscsi` | 随包 `backend/bin/tgtd`、`backend/bin/tgtadm`（tgt 1.0.98）、`backend/bin/ld-musl-aarch64.so.1`（musl 1.2.4） | tgtd / tgtadm 按 GPL-2.0-or-later（Alpine 打包标为 GPL-2.0-only）分发，musl 加载器按 MIT 许可分发；均未修改源码，来源、构建环境与 SHA-256 见 `apps/iscsi/NOTICE.md` |

## 上游项目与构建工具

- 上游插件市场项目：[zhao0349/xiaomi-nas-plugin-hub](https://github.com/zhao0349/xiaomi-nas-plugin-hub)。发布工作流在 CI 中按固定提交拉取该仓库作为打包签名开发工具，不随本仓库分发，其版权与许可归上游作者所有。
- 各插件界面的 HyperGlass 样式与主题初始化脚本沿用上游设计系统的风格与实现，具体说明见各 `apps/<id>/NOTICE.md`。
- 仓库不包含任何签名私钥或发布凭据；发布签名密钥仅存放于 GitHub Actions Secret，本地 `workspace-tools/private/` 已被 `.gitignore` 排除，不会提交到仓库。
