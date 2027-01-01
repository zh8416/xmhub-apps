# 许可与第三方组件说明

本扩展的原创代码（后端 `backend/*.py`、前端 `ui/app.js`、`ui/styles.css` 自写部分等）采用 **GPL-3.0-or-later**（随包 `LICENSE` 为 GPL-3.0 全文，按第 14 条允许采用后续版本）。Copyright (C) 2026 zh8416。

## 随包前端库

| 文件 | 版本 | 许可 | 来源 |
|---|---|---|---|
| `ui/vendor/xterm.js` | @xterm/xterm 5.5.0 | MIT | https://www.npmjs.com/package/@xterm/xterm |
| `ui/vendor/addon-fit.js` | @xterm/addon-fit 0.10.0 | MIT | https://www.npmjs.com/package/@xterm/addon-fit |
| `ui/styles.css` 中合并的 xterm 样式段 | 同上 | MIT | 同上 |

xterm.js 的 MIT 许可原文见 `ui/vendor/LICENSE.xterm`。

## 系统组件（不随包分发）

| 组件 | 用途 | 许可 | 来源 |
|---|---|---|---|
| `/usr/bin/ssh`（Dropbear SSH client v2022.83） | 建立 SSH 连接 | Dropbear 许可（MIT 风格） | 随小米 NAS 固件提供 |
| `/usr/sbin/dropbearconvert` | 导入私钥时把 OpenSSH / PEM 格式转为 Dropbear 格式 | Dropbear 许可 | 随小米 NAS 固件提供 |
| `/usr/sbin/dropbearkey` | 生成密钥、读取公钥与指纹 | Dropbear 许可 | 随小米 NAS 固件提供 |
| Python `cryptography` | 保存的登录密码采用 AES-GCM 加密（系统 Python 自带） | Apache-2.0 / BSD | 随小米 NAS 固件提供 |

上述组件仅在本机调用，均未随本扩展打包分发；若系统缺少 `cryptography`，插件将拒绝保存登录密码（不落盘）。
