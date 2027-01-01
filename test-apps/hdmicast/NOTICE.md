# NOTICE（HDMI 大屏投放）

本插件为 `xmhub-apps` 仓库（https://github.com/zh8416/xmhub-apps）的一部分，
整体以 **GPL-3.0-or-later**（GNU 通用公共许可证第 3 版或更新版本）发布。

## 第三方组件与系统服务

| 组件 / 服务 | 来源 | 用途 | 许可 |
|---|---|---|---|
| 小米存储 HDMI 服务（`com.minas.hdmisrv` / `miplayer`） | 小米 NAS 固件自带 | 经系统 D-Bus 接口控制 HDMI 播放（播放列表、进度、音量等） | 随固件分发，本插件不修改、不复制其代码 |
| GStreamer / Realtek 硬解元素（`rtkhse` 等） | 小米 NAS 固件自带 | 由 `miplayer` 内部调用完成硬解与 HDMI 输出 | 随固件分发，本插件不直接调用 |
| FFmpeg（`ffprobe`） | 小米 NAS 固件自带（LGPL/GPL 构建） | 投放前读取视频流信息做规格预检 | LGPL-2.1+ / GPL（以固件构建为准） |
| `busctl` / `amixer`（systemd / alsa-utils） | 小米 NAS 固件自带 | D-Bus 方法调用与 ALSA 音量控制 | LGPL-2.1+ / GPL-2.0 |
| `/etc/codec-spec.json` 解码规格白名单 | 小米 NAS 固件自带 | 只读读取，用于投放前预检提示 | 数据文件，仅读取 |

本插件与小米公司无隶属关系，仅调用设备固件自带的公开系统接口。
