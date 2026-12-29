# xmhub-apps

面向 Xiaomi NAS Plugin Hub 的多应用仓库,每个 mihub 应用独立放在 `apps/<应用ID>/` 下，保留各自的 `plugin.json`、`backend/`、`ui/`、签名与发布配置，便于统一维护与持续扩展。

## 目录结构

```text
apps/
├── iscsi/     iSCSI 存储（原样迁入自 zh8416/xmhub-iscsi，版本 1.0.14）
└── ...        后续新增的 mihub 应用
```

## 已收录应用

| 目录 | 应用 | 说明 |
| --- | --- | --- |
| `apps/iscsi` | iSCSI 存储 | Target / LUN / CHAP / 在线会话管理，原仓库工作树内容原样保留 |

## 新增应用约定

1. 在 `apps/` 下新建应用目录，目录名与 `plugin.json` 的 `id` 一致。
2. 每个应用自带 `plugin.json`、`backend/`、`ui/`、`icon.png`、`README.md`、`LICENSE`、`NOTICE.md`。
3. 发布时以应用目录为构建根，使用各应用自己的签名密钥与 Actions 工作流；Tag、Release 资产与 catalog 分支需按应用名区分，避免多应用互相覆盖。
4. 持久数据放机械盘机主目录，运行状态与兜底脚本放 `/data/backup/plugins/<id>/`；不修改 `/etc/dhcpcd.conf`、不桥接宿主物理网卡、不改动 nginx 主配置。
