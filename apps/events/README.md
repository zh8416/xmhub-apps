# 事件通知中心（xmhub-events）

只读聚合 NAS 上的系统日志、消息中心事件、任务历史、硬盘 SMART 状态与网络状态，按级别与模板去重展示，支持静默时段与标签静默，并提供默认关闭的 Webhook 手动测试通道。

## 功能

- 概览：活跃告警数量、级别分布、来源可用性、网络状态与最新告警。
- 事件：从 `/log/messages.log` 按 `[级别]` 提取警告及以上记录，相似内容合并计数；可筛选级别、来源与关键词。
- 任务：只读展示 `/nas/sys/system/data/taskcenter/taskcenter.db` 的最近任务记录。
- 硬盘：从 `/etc/nas/smart.db` 读取每块盘最新健康状态，异常时标记为「需关注」。
- 规则与外发：最低记录级别、去重窗口、静默时段、静默标签；Webhook 默认关闭，仅支持手动测试发送一条 JSON 消息，不做后台自动推送。

## 安全边界

- 官方日志与 SQLite 库全部只读，不写入 `/nas/sys`、`/etc/nas` 或 `/log`。
- 配置与缓存仅存放在 `/data/backup/plugins/events/state/`。
- 不修改系统通知设置、不删除任何原始记录、不自动外发消息。
- 遵循单绑定机主模型，通过 `REMOTE_USER` 确定身份，不做多用户适配。

## 许可

GPL-3.0-or-later；`ui/styles.css` 与 `ui/theme-init.js` 沿用小米 NAS Plugin Hub 上游 HyperGlass 设计系统，详见 `NOTICE.md`。
