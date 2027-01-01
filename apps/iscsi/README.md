# iSCSI 块存储（xmhub-apps/iscsi）

面向 [Xiaomi NAS Plugin Hub](https://github.com/zhao0349/xiaomi-nas-plugin-hub) 的独立扩展，把小米智能存储 RP05 变成标准 iSCSI Target，供 Windows / 群晖 / 飞牛等 iSCSI Initiator 挂载为本地磁盘。

遵循 Hub 独立扩展契约（bundle-v1 / `.mihub` / ECDSA P-256 独立软件源），与其他插件统一收录在 `zh8416/xmhub-apps` 仓库，由原 `zh8416/xmhub-iscsi` 迁入。

## 功能

- 全局开关、IO 线程数 1–16（默认 4，实测较单线程吞吐翻倍）
- 多 Target 管理：自定义名称、TID（1–64）、IQN；新建默认 IQN 自动附加 8 位随机后缀
- 稀疏文件 LUN（Thin Provisioning，1–16384 GB），通过在线目录选择器在机主数据目录内浏览/新建文件夹
- 单向 CHAP 认证（用户名 + 12–16 位字母数字密码），密码不明文回显
- 按 initiator IQN 的访问控制（允许所有主机 / 白名单）
- 在线会话查看与一键断开；操作记录

技术限制：内核无 LIO，使用用户态 tgt 1.0.98；服务端口固定 **3260**；LUN 0 由 tgtd controller 保留，数据 LUN 从 1 开始；实测吞吐约 100 MB/s；切勿让多台主机同时写同一无集群文件系统的 LUN。

## 安装前提

1. 设备已安装 Xiaomi NAS Plugin Hub `v1.3.4` 及以上（实机验证 `1.6.1`），并已获取 root SSH。
2. 在 Hub 右上角「自定义安装」开启开发者模式并通过 root SSH 批准；在「自定义源」添加统一软件源 `https://raw.githubusercontent.com/zh8416/xmhub-apps/catalog/catalog.json`，核对 ECDSA P-256 公钥指纹 `371e1235ffea5dfe417d0283982101810efb2c0b8a3496c97d744f2386249375` 后信任并添加（sourceId `605beceaf5879c3d6d7ca5699ff108a0cf0b47cd4e638a7932c2d7019fa0dc45`）。
3. 开发调试时也可在开发者模式下手动上传未签名 `.mihub` 开发包试装。

## 目录布局

| 用途 | 路径 |
|---|---|
| 程序与随包二进制 | `/data/plugin/iscsi/current/`（Hub 托管） |
| 配置、生效状态、审计 | `XMHUB_STATE_DIR` = `/data/backup/plugins/iscsi/state/` |
| 锁、一次性断开命令、IO 线程参数 | `/run/xmhub-iscsi/`（RuntimeDirectory，tmpfs，重启清空） |
| tgtd 服务与开机 drop-in | `/etc/systemd/system/iscsi-target.service`、`/etc/systemd/system/minas.boot_check.service.d/90-iscsi-target.conf` |
| LUN 稀疏镜像 | 机主自选 `/nas/pool0/<用户>/<目录>/*.img`（默认 `data/ISCSI`） |

默认卸载保留状态与 LUN 数据；`--clean-config` 仅清 `state/`；`--clean-all` 连同清除 `data/`。Hub 永不删除 `/nas/pool0` 用户文件。由于本扩展额外注册了 `iscsi-target.service` 与开机 drop-in，彻底卸载后如需清理可在设备上执行：

```sh
systemctl stop iscsi-target.service 2>/dev/null || true
systemctl disable iscsi-target.service 2>/dev/null || true
rm -f /etc/systemd/system/iscsi-target.service \
      /etc/systemd/system/minas.boot_check.service.d/90-iscsi-target.conf
systemctl daemon-reload
```

若设备上有在线 iSCSI 会话，后端通过 `defer_update()` 阻止自动更新重启服务，避免中断 PC 磁盘连接。

## 本地开发与发布

```sh
python download_plugin_sdk.py 1.6.1 --output xmhub-plugin.pyz
python xmhub-plugin.pyz check .
python xmhub-plugin.pyz dev . --port 8000
python xmhub-plugin.pyz pack . --unsigned --out ./dist
```

正式发布：统一签名私钥仅存于 GitHub Actions Secret `PLUGIN_SOURCE_SIGNING_KEY`，触发仓库的 `.github/workflows/release.yml`（如 `-f apps=iscsi`）；工作流调用 `scripts/publish_apps.py` 与固定提交的 Hub SDK，自动打包签名、发布 `plugin-iscsi-v<版本>` Release 并更新 `catalog` 分支。

## 许可

原创代码采用 GPL-3.0-or-later；随包 `tgtd`/`tgtadm`（GPL-2.0-or-later）与 `ld-musl-aarch64.so.1`（MIT）的第三方声明见 [NOTICE.md](NOTICE.md)。
