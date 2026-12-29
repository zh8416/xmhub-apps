# 事件通知中心(测试)（xmhub-events）

只读聚合 NAS 上的系统日志、消息中心事件、任务历史、硬盘 SMART 状态与网络状态，按中文事件种类归纳并去重展示，支持静默时段、标签静默与 PushPlus 等多通知渠道的手动测试发送。

## 功能

- 概览：活跃告警数量、级别分布、中文事件分类分布、来源可用性、网络状态与最新告警；点击分类可直接筛选。
- 事件：从 `/log/messages.log` 提取告警，按标签与消息模板归为「米家互联 · 设备发现 / 身份认证 / 连接传输」「网络连通 · 检查通过 / 链路异常」「系统服务 · 单元配置」「网页接口 · 认证」「管理界面 · 收藏」「云端账号 · 令牌」「远程登录 · SSH」等中文类别，并给出简短中文摘要；固件误以 ERR 级别打印的成功日志自动降级为信息，避免噪音。点击任意条目可查看完整原始日志。
- 任务：只读展示 `/nas/sys/system/data/taskcenter/taskcenter.db` 的最近任务记录，状态转为中文。
- 硬盘：从 `/etc/nas/smart.db` 读取每块盘最新健康状态，异常时标记为「需关注」。
- 规则与静默：最低记录级别、去重窗口、静默时段、静默标签。
- 通知渠道：渠道列表化管理，支持新增、编辑、启用/停用、删除与测试发送；当前内置「PushPlus 推送加」与「通用 Webhook」两种类型，渠道默认全部关闭，只做手动测试发送，不做后台自动推送。

## 安全边界

- 官方日志与 SQLite 库全部只读，不写入 `/nas/sys`、`/etc/nas` 或 `/log`。
- 配置与缓存仅存放在 `/data/backup/plugins/events/state/`，旧版单一 Webhook 配置会自动迁移为渠道列表中的一条记录。
- 通知渠道 Token 以脱敏形式展示，编辑时保留掩码即沿用原值。
- 不修改系统通知设置、不删除任何原始记录、不自动外发消息。
- 遵循单绑定机主模型，通过 `REMOTE_USER` 确定身份，不做多用户适配。

## 接口

`status`、`config`、`set_config`、`scan`、`events`、`channels`、`test_channel`、`test_webhook`。

## 许可

GPL-3.0-or-later；`ui/styles.css` 与 `ui/theme-init.js` 沿用小米 NAS Plugin Hub 上游 HyperGlass 设计系统，详见 `NOTICE.md`。
