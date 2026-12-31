# iSCSI 存储验收报告

> 用途：按 `zhao0349/xiaomi-nas-plugin-hub` 的 `docs/VALIDATION.md` 验收口径，记录本插件适配上游 Hub 契约的实机验收结果与截图证据。

---

## 仓库与软件源信息

| 项目 | 内容 |
|---|---|
| 源码仓库 | https://github.com/zh8416/xmhub-apps（目录 `apps/iscsi`，原样迁入自 `zh8416/xmhub-iscsi`） |
| 软件源地址（catalog） | https://raw.githubusercontent.com/zh8416/xmhub-apps/catalog/catalog.json |
| sourceId | `605beceaf5879c3d6d7ca5699ff108a0cf0b47cd4e638a7932c2d7019fa0dc45` |
| 签名算法与公钥指纹 | ECDSA P-256，SHA-256 指纹 `371e1235ffea5dfe417d0283982101810efb2c0b8a3496c97d744f2386249375` |
| 当前版本 / Release | `1.0.24` / `plugin-iscsi-v1.0.24` |
| 安装包 | `iscsi-1.0.24.mihub`（1,302,467 bytes）；包体 `package.zip` SHA-256 `8ba56dff0bfbbbda8507bf402905df94b4157b007abee51011195fbd644b9a53`（外层 `.mihub` 含 ECDSA 随机签名，每次打包哈希不同） |
| 契约与架构 | bundle-v1 / `.mihub`、`pluginId=59103`、`port=19890`、`architecture=linux-arm64`、`minHubVersion=1.3.4`、`dataVersion=1` |
| 许可 | GPL-3.0-or-later（原创代码）；随包二进制出处与许可见仓库 `NOTICE.md` |

发布流程使用仓库内 `.github/workflows/release.yml`，固定提交 Hub SDK 执行 `publish`，自动签名、发 Release 并更新 `catalog` 分支；私钥仅存于 GitHub Actions Secret。

## 功能简介

把 NAS 的存储空间作为标准 iSCSI Target 提供给电脑，在 Windows 里显示为一块「本地磁盘」，可分区、格式化并直接分配盘符。支持多 Target、自选目录的稀疏 LUN、CHAP 认证、按 initiator IQN 的访问控制、在线会话查看与一键断开、操作记录。界面沿用 Hub 现有的 HyperGlass 样式与分通道滚动契约（桌面端内部滚动容器、手机端原生页面滚动），和扩展市场 / WebDAV 文件桥保持同一套视觉语言。

## 与 Hub 契约的对齐

- [x] 遵循 `plugin.json` + WSGI `backend/app.py` + HyperGlass `ui/` 的独立扩展结构，通过官方 SDK `check` 与 `publish`
- [x] 状态与缓存分层：配置 / 生效状态 / 审计放 `XMHUB_STATE_DIR`（`/data/backup/plugins/iscsi/state/`），锁与一次性断开命令放 `/run/xmhub-iscsi/`（tmpfs），用户 LUN 镜像放机主自选的 `/nas/pool0/<用户>/<目录>/`，不动用户既有文件
- [x] 卸载默认保留状态与 LUN 数据；`README.md` 说明额外注册的 systemd 服务与开机 drop-in 的彻底清理方式
- [x] 有在线会话时后端阻止自动更新重启服务，避免中断电脑上的磁盘连接
- [x] `ui/styles.css` 与上游逐字节一致（无自定义滚动条、无 wheel 劫持）；外壳按上游分通道契约仅在桌面微应用使用 `.hg-desktop-scrollport`，手机端沿用原生页面滚动；仅 `index.html` 内联少量 ≤640px 窄屏重排规则，让 Target 概览行与上游面板标题行对齐；说明页用通俗语言面向初次使用者，专有名词集中在说明页词典
- [x] `NOTICE.md` 已补齐随包 3 个二进制的 SHA-256、源码出处（tgt v1.0.98 + Alpine 3.19 aports 配方）与 musl 加载器版本、许可信息
- [x] `minHubVersion=1.3.4` 为 SDK 在声明 `dataVersion=1` 时要求的最低合法值（外部扩展契约自 Hub 1.3.2 起生效，声明 `dataVersion` 须不低于 1.3.4）；实机在当前 Hub `1.6.1` 上完成验证
- [x] 图标 `icon.png` 与 `ui/icon.png` 同步，采用浅色系光泽立体底版 + 原创「磁盘靶盘 + 网络节点」主体

## 新用户安装路径

1. 安装 Hub `v1.3.4` 及以上（实机验证版本 `1.6.1`），开启并批准开发者模式
2. 在「自定义源」填入上述 catalog 地址，核对 ECDSA P-256 公钥指纹后信任并添加
3. 在扩展市场安装「iSCSI 存储」，按说明页在机主数据目录新建 `ISCSI` 文件夹，然后创建 Target 与 LUN

## 实机验收记录

环境：小米智能存储 RP05（linux-arm64），Hub `1.6.1`，客户端 Windows 11。以下按上游 `docs/VALIDATION.md` 的四级分级区分「已实机验收」与「待验」。

**当前交付级别**：后端界面与 Windows 客户端连接、目标发现 `实机验收通过`；Windows 初始化、分配盘符与真实读写回归 `待实机验收`。

- [x] 自定义源添加、指纹核对、签名包安装与启动
- [x] 原生入口投影开启，桌面 APP 与手机端页签切换、分页、滚动、样式与上游一致（含手机端 Target 概览行窄屏重排验收）
- [x] 全局开关、IO 线程数（1–16，默认 4）、多 Target 新建 / 编辑 / 删除、自定义名称与 TID、随机 IQN 后缀
- [x] 在线目录选择器浏览 / 新建文件夹，稀疏 LUN 创建（默认 `data/ISCSI`、`pool0`，LUN 0 保留给 controller，数据 LUN 从 1 开始）
- [x] 单向 CHAP 认证（密码不明文回显）、按 initiator IQN 白名单
- [x] 在线会话查看与一键断开、操作记录
- [x] 服务监听 3260、开机自启；卸载后状态与 LUN 数据保留
- [x] Windows 11「iSCSI 发起程序」快速连接 / 发现目标 / 收藏的目标实测：目标正常发现并处于「已连接」状态（见下图）
- [x] 多应用仓库统一源下的在线升级（从旧签名源迁移时先备份、卸载重装并恢复桌面投影）
- [ ] 1.0.26 功能页小字精简：删除说明性副标题，保留精简后的操作提醒，停用/性能/断开说明并入说明页（已部署实机，待用户验收）
- [ ] 1.0.25 顶栏刷新按钮统一为图标 +「刷新」；通知中心增加「清空已结束」与单条「清除」（已部署实机，待用户验收）
- [ ] 1.0.22 按上游 `$y()` 实现多 realm 适配器注册（globalThis/window/rawWindow/proxyWindow）并补齐会话 meta（已发布，待实机验收）
- [ ] 1.0.21 修复市场内联挂载 `Invalid base URL`：API_BASE 与图标 URL 归一化为绝对地址，适配器注册同时挂 globalThis/window（已发布，待实机验收）
- [ ] 1.0.20 修复内联挂载 API 基址与图标路径、按上游条件显示返回按钮（已发布，待实机验收）
- [x] 1.0.24 顶栏与通知中心对齐上游：修复顶栏多余闭合标签导致的布局错位；铃铛改为上游同款（18px / 1.75 线宽 / 双色填充），弹窗改为「通知中心」简洁样式并读取 Hub 原生通知接口（空态「暂无通知」、无关闭按钮）；电脑 APP 单独打开插件隐藏「返回插件市场」，从市场打开与手机端仍显示（实机双通道验证通过）
- [ ] 1.0.19 第一行对齐上游：恢复内联挂载并注册 `XiaomiNasPluginUI` 适配器、补齐 `plugin-market-path`、内联样式移入插件壳、返回与提醒键按上游样式显示且可正常跳转（已发布，待实机验收）
- [ ] 1.0.18 修复 PC 客户端「插件界面入口未注册」：移除 `plugin-inline-selector` 统一走 Hub iframe 挂载；返回按钮按上游条件（非桌面微应用 + 市场路径匹配）显示（已发布，待实机验收）
- [ ] 1.0.17 顶栏对齐上游：图标左侧新增「返回插件市场」，右上角新增通知中心铃铛（原右上角按钮左移），手机端按钮高度收敛至 34px、图标等比缩小（已发布，待实机验收）
- [ ] Windows 磁盘管理初始化、新建卷、分配盘符与真实读写回归（待接线实测）

### Windows 客户端实测截图

![Windows iSCSI 发起程序实测截图：已发现目标、已连接目标与收藏的目标](screenshots/windows-iscsi-initiator.png)

图中依次为「已发现的目标（已连接）」「收藏的目标（已连接）」「收藏的目标（收藏并自动连接）」；IQN 中的机主账号已打码脱敏。

### 共存底线核对

- [x] 官方市场与原厂应用可正常打开
- [x] 社区市场与各第一方插件可用
- [x] 卸载单款不影响其余应用与用户数据
- [ ] 重启恢复后已卸载项不复活（随后续整机回归一并确认）

### 界面截图（待补充）

<!-- 请在此处继续补充截图，注意脱敏：不得出现真实机主账号、IP、密码、Token、私钥或私人文件路径。 -->

1. 【待补】Windows「磁盘管理」中出现 iSCSI 虚拟磁盘
2. 【待补】初始化、新建卷并分配盘符后的「此电脑」
3. 【待补】插件「在线会话」页显示已连接客户端
4. 【待补】桌面端与手机端插件首页样式对照

## 已知限制与待办（如实说明）

- 内核无 LIO，采用随包用户态 tgt 1.0.98；服务端口固定 3260；本机实测吞吐约 100 MB/s
- 同一 LUN 不支持多台主机同时写入（无集群文件系统），说明页已提示
- Windows 初始化、分配盘符与真实读写回归、OTA 升级路径、长时间稳定性仍需更多机主实测
- 插件 `summary` 目前偏技术表述，文案风格留待后续按需调整

## 交付声明（依据上游 `docs/VALIDATION.md`）

1. **当前交付级别**：后端与界面、Windows 客户端连接与目标发现 `实机验收通过`；Windows 初始化、分配盘符与真实读写 `待实机验收`；打包与在线升级 `发行产物闭环`
2. **用户操作入口、路径与最终可观察结果**：扩展市场安装「iSCSI 存储」→ 创建 Target 与稀疏 LUN → 可选配置 CHAP / IQN 白名单 → Windows 发起连接后在「iSCSI 发起程序」显示已连接目标、「磁盘管理」出现新磁盘，插件「在线会话」页显示已连接 initiator，断开后会话消失
3. **Mock、跳过与绕过范围**：无 Mock；离线单测仅覆盖 LUN 编号、配置解析与路径安全，不能替代 Windows 客户端实机连接；Windows 侧初始化、分配盘符与读写尚未执行
4. **运行前置依赖与未闭环项**：需机主开启开发者模式并信任自定义源；Windows 读写回归、OTA 升级路径、长时间稳定性待接线实测
