# 许可与第三方组件说明

本扩展的原创代码（后端 `backend/*.py`、前端 `ui/*`）采用 **GPL-3.0-or-later**（随包 `LICENSE` 为 GPL-3.0 全文，按第 14 条允许采用后续版本）。

## 随包二进制

无。本插件仅调用设备系统自带命令（`df`、`smartctl`、`ffmpeg`）并以只读方式查询官方 SQLite 索引库，不分发任何第三方二进制。

## 上游样式

`ui/styles.css` 与 `ui/theme-init.js` 沿用小米 NAS Plugin Hub 上游 HyperGlass 设计系统。
