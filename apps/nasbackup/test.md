# 多版本备份验收报告

## 仓库与软件源信息

| 项目 | 内容 |
|---|---|
| 源码仓库 | https://github.com/zh8416/xmhub-apps（目录 `apps/nasbackup`） |
| 软件源地址（catalog） | https://raw.githubusercontent.com/zh8416/xmhub-apps/catalog/catalog.json |
| sourceId | `605beceaf5879c3d6d7ca5699ff108a0cf0b47cd4e638a7932c2d7019fa0dc45` |
| 签名算法与公钥指纹 | ECDSA P-256，SHA-256 指纹 `371e1235ffea5dfe417d0283982101810efb2c0b8a3496c97d744f2386249375` |
| 当前版本 / Release | `0.2.7` / `plugin-nasbackup-v0.2.7`（待发布） |
| 契约与架构 | bundle-v1 / `.mihub`、`pluginId=59108`、`port=19898`、`architecture=linux-arm64`、`minHubVersion=1.3.4`、`dataVersion=1` |
| 许可 | GPL-3.0-or-later（原创代码）；无随包二进制，见 `NOTICE.md` |

发布流程使用仓库内 `.github/workflows/release.yml`，固定提交 Hub SDK 执行 `publish`，自动签名、发 Release 并更新 `catalog` 分支；私钥仅存于 GitHub Actions Secret。

## 功能简介

对标群晖 Hyper Backup 的部分多版本能力：

- **只读内容寻址仓库**：每个任务对应 `任务ID.nbk` 目录，顶层为 `repo.json`、`bucketID.conf` 及 `Config/`、`Control/`、`Guard/`、`Versionlog/`、`Pool/`；不呈现原始目录树，外部看到的是版本清单与 4 MiB 内容寻址数据块。仓库平时设为只读（目录 0555、文件 0444），仅能通过版本浏览器浏览与还原；格式开放，可脱离插件手工恢复
- **分块去重与增量**：文件按 4 MiB 分块，每块 SHA-256 命名；未变化块跨版本、跨文件复用，修改大文件只新增变化块
- **多版本与轮换**：每次执行生成 17 位时间戳版本清单（完整文件树、大小、mtime、新增/修改摘要）；支持 Smart Recycle + 最大份数、仅按份数轮换、保留全部；轮换后自动回收无引用索引与数据块
- **版本浏览器与自选还原**：按时间点查看版本，点击版本后弹窗展示备份日期时间与文件夹树形结构（逐级展开/折叠、全部展开/折叠，不将所有文件平铺），下载单个文件（≤ 64 MB），勾选文件或目录还原到指定目录、还原整个版本，或在二次确认后删除该版本；逐块 SHA-256 校验，冲突可选跳过 / 覆盖 / 改名
- **本地 / WebDAV / rsync 仓库位置**：新建任务先选「本地」「WebDAV」或「rsync」，再点「路径选择」逐层浏览对应位置（本地可新建文件夹，远程逐层只读浏览并支持「测试连接」）。WebDAV 使用标准 `MKCOL / PUT / PROPFIND / DELETE`，rsync 使用 daemon 协议（密码经临时 0600 文件传递，不出现在命令行）；两者按内容寻址块增量同步，仅上传新增/变化块与版本清单，并清理轮换后失效的远端块；本地保留 `repos/任务ID.nbk` 缓存用于浏览与还原。群晖 Hyper Backup Vault 为私有协议，无法由第三方写入 `.hbk`，故不走 Vault
- **目录内新建文件夹**：备份源、本地仓库存放目录与还原目标目录的逐层选择器内可直接新建文件夹，无需退出弹窗；创建后归属机主并自动刷新列表，非法名称与越界路径拒绝，写入审计日志（`mkdir_dir`）
- **过滤、定时与完整性检查**：包含 / 排除后缀、大小范围、隐藏文件开关，每日 / 每周定时；全量校验数据块与索引；审计日志记录配置变更、执行、还原与检查结果
- **安全边界**：源目录、本地仓库目录与还原目标均限定在机主数据目录内，拒绝符号链接与 `..` 越界，备份源与仓库不能相互包含；远程主机、模块与路径严格校验，密码不回传前端

## 与 Hub 契约的对齐

- [x] 遵循 `plugin.json` + WSGI `backend/app.py` + HyperGlass `ui/` 的独立扩展结构，通过官方 SDK `check` 与 `publish`
- [x] 配置、任务与审计仅存放在 `XMHUB_STATE_DIR`（`/data/backup/plugins/nasbackup/state/`）；仓库位于机主数据目录
- [x] 所有读写路径严格限定在机主数据目录 `/home/<owner>/pool0/data/` 内，拒绝符号链接与 `..` 越界
- [x] `ui/styles.css` 与上游逐字节一致；弹窗使用 `.hg-modal-overlay` / `.hg-modal-dialog`；目录选择器沿用逐层浏览交互
- [x] `NOTICE.md` 说明无随包二进制，主体仅使用 Python 3 标准库；rsync 模式调用设备系统自带 `/usr/bin/rsync`
- [x] `minHubVersion=1.3.4`、`dataVersion=1`；实机 Hub `1.6.1` 完成安装验证
- [x] 图标 `icon.png` 与 `ui/icon.png` 同步，采用浅色系光泽立体底版 + 原创「三层版本卡片 + 回退弧线」主体

## 新用户安装路径

1. 安装 Hub `v1.3.4` 及以上，开启并批准开发者模式
2. 在「插件市场 → 软件源」添加 `https://raw.githubusercontent.com/zh8416/xmhub-apps/catalog/catalog.json`
3. 刷新软件源，找到「多版本备份」并安装
4. 打开插件，新建任务时逐层选择备份源目录，在「备份仓库位置」选择本地 / WebDAV / rsync 并逐层选择路径，点击「立即备份」生成第一个版本
5. 在「版本浏览器」选择历史版本逐层预览文件结构，下载单文件或自选版本 / 单文件还原

## 验收结果

### 本地引擎冒烟测试（已完成）

使用模拟机主数据目录执行完整链路，全部通过：

- 新建任务，初始化 `Config / Control / Guard / Versionlog / Pool` 仓库结构，仓库目录只读
- 首次全量备份：2 个文件（含 5 MiB 随机二进制，跨 2 个 4 MiB 块），`addedBytes=5252880`
- 二次执行（内容未变）：`addedBytes=0`、`reusedBytes=5252880`，版本数 2
- 修改文件并新增文件：仅新增 10013 字节，5 MiB 二进制块完全复用
- 版本浏览：根目录与子目录逐层返回文件树、目录文件数与大小
- 下载 v1 的 `a.txt`：内容与原始一致
- 从 v2 还原单文件、从 v1 还原整版本：文件数、字节数与原版本一致
- 完整性检查：3 个版本、5 个数据块、4 个块索引全部通过，无错误
- 轮换（最大份数改 2）：删除 2 个旧版本并回收无引用块，剩余版本完整性检查通过

### 实机验收（2026-12-29，Hub 1.6.1 / 10.20.3.10）

- [x] 安装包签名与安装：使用仓库源密钥签名，公钥指纹 `371e1235...` 与实机一致；安装后 `xmhub-nasbackup.service` 正常启动，`state/nasbackup.json` 记录 `signatureStatus=thirdParty`、`sourceId=605bece...`
- [x] 前端资源：通过插件 Unix socket 验证 `index.html`、`app.js`、`styles.css`、`icon.png` 均返回 200，目录选择器 `browse_dir` 正常返回机主数据目录 13 个子目录
- [x] 首次全量与仓库只读：2 个文件（含 5 MiB 随机二进制，跨 2 个 4 MiB 块）共 5,242,900 字节，0.1 秒完成；仓库顶层为 `bucketID.conf / Config / Control / Guard / Pool / Versionlog / repo.json`，`Pool` 下为 `chunk_index / file_pool`，目录权限 `555`
- [x] 二次增量：内容未变再次执行，新增 0 字节、复用 5,242,900 字节；修改 `a.txt` 并新增 `new.txt` 后仅新增 38 字节，5 MiB 二进制块完全复用
- [x] 版本浏览、下载与还原：逐层浏览根目录与 `sub/`，从 v1 下载 `a.txt` 内容一致；v1 单文件还原与整版本还原均成功，文件数与字节数一致
- [x] 完整性与轮换：3 个版本、5 个数据块、4 个块索引校验全部通过；最大份数调为 2 后删除 2 个旧版本，剩余 2 个版本完整性检查通过
- [x] 审计日志：`operations` 正常记录 `create_task / update_task / run_task / restore / verify / delete_version` 等事件（测试任务与测试目录已清理）
- [x] 0.1.1 目录内新建文件夹（`mkdir_dir`）实机验证：在机主数据目录根与子层创建测试目录均成功、属主与机主一致、目录选择器立即可见；重复名称与非法名称（含 `../`）均被拒绝；测试目录已清理，服务 active、桌面投影保留
- [x] 0.1.2 版本详情弹窗与文件夹树形展示（`version_tree`）实机验证：点击历史版本弹窗显示备份日期时间、来源与摘要；多级测试目录 `docs/`、`photos/2026/` 层级完整保留，可展开/折叠；前端 `versionModal` 与树形样式资源返回 200；真实备份版本（391 MB、3 个文件）树形接口 0.005 s 返回，服务 active、桌面投影保留
- [x] 0.1.3 界面调整：版本详情弹窗增加「删除该版本」与二次确认（复用 `delete_version`）；新建任务或编辑且源目录变化后 1 秒弹出「是否立刻备份」是 / 否确认框；概览页移除进度卡仅保留状态，实时进度改在任务条目底部显示；已核对前端资源与接口正常
- [x] 0.2.0 本地 / WebDAV / rsync 仓库位置：任务弹窗顶部新增「本地 / WebDAV / rsync」选择，原「仓库存放目录」改为「路径选择」并逐层浏览对应位置；任务卡片「仓库只读」标签改显示任务类型与远程同步状态；参数校验拒绝主机、模块、路径注入，密码不回传前端
- [x] 0.2.0 群晖 10.20.2.2 只读探测：`test_remote` 与 `browse_remote` 对 rsync daemon（873，模块 `NetBackup`）及 WebDAV（5005）均连接成功、目录列表正常；本地引擎冒烟测试覆盖本地任务全量/增量/树形浏览及远程任务配置、同步调用与状态脱敏
- [x] 0.2.0 实机安装 0.2.0：`xmhub-nasbackup.service` active、桌面投影保留、原有本地任务未受影响；前端五个资源 200，`status` 返回 `version=0.2.0` 且不含远程密码；实机 `test_remote` / `browse_remote` 对群晖两条通道均只读通过
- [ ] 0.2.6 按上游 `$y()` 实现多 realm 适配器注册（globalThis/window/rawWindow/proxyWindow）并补齐会话 meta（已发布，待实机验收）
- [ ] 0.2.5 修复市场内联挂载 `Invalid base URL`：API_BASE 与图标 URL 归一化为绝对地址，适配器注册同时挂 globalThis/window（已发布，待实机验收）
- [ ] 0.2.4 修复内联挂载 API 基址与图标路径、按上游条件显示返回按钮（已发布，待实机验收）
- [ ] 0.2.3 第一行对齐上游：恢复内联挂载并注册 `XiaomiNasPluginUI` 适配器、补齐 `plugin-market-path`、内联样式移入插件壳、返回与提醒键按上游样式显示且可正常跳转（已发布，待实机验收）
- [ ] 0.2.2 修复 PC 客户端「插件界面入口未注册」：移除 `plugin-inline-selector` 统一走 Hub iframe 挂载；返回按钮按上游条件（非桌面微应用 + 市场路径匹配）显示（已发布，待实机验收）
- [ ] 0.2.1 顶栏对齐上游：图标左侧新增「返回插件市场」，右上角新增通知中心铃铛（原右上角按钮左移），手机端按钮高度收敛至 34px、图标等比缩小（已发布，待实机验收）
- [ ] 0.2.0 远程实际写入同步（待用户确认后在群晖 `NetBackup` 下做端到端写入与还原验证）
- [ ] 0.2.1 运行记录汉化：前端将事件名与字段键映射为中文并格式化字节数/耗时/结果，已有英文历史记录同步中文显示；后端 `engine.log` 日志行改中文（已发布，待实机验收）
- [ ] 定时执行与桌面端 / 手机端界面截图（待补）

## 截图证据

> 实机截图待补（`screenshots/` 目录预留），提交前请对账号与路径做脱敏处理。
