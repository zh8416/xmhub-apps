# SSH客户端（xmhub-apps/sshterm）

面向 [Xiaomi NAS Plugin Hub](https://github.com/zhao0349/xiaomi-nas-plugin-hub) 的独立扩展：把 NAS 变成一个多会话 SSH 终端，类似 Pc 上的终端客户端工具，支持会话管理、密码与私钥登录，适合在内网或经小米智能存储 App 远程管理路由器、交换机、群晖等设备。

遵循 Hub 独立扩展契约（bundle-v1 / `.mihub` / ECDSA P-256 独立软件源），收录在 `zh8416/xmhub-apps` 仓库。

## 功能

- **解锁**：进入插件必须输入插件市场的「局域网管理密码」；本地 PBKDF2-HMAC-SHA256（20 万次迭代，与插件市场一致）校验 `lan-auth.json`，不修改插件市场设置、不重启其服务；Hub 改密后自动跟随。支持多台设备同时解锁（默认 5 台，可在「设置」调整），单个设备锁定或无操作自动锁定时只断开该设备的连接，不影响其它设备
- **会话管理**：新增 / 编辑 / 复制参数 / 删除会话；支持名称、主机（IP 或域名）+ 端口、用户名、认证方式（密码 / 私钥 / 无需认证）、连接后自动执行的命令、分组与备注；内置不可删除的「本机 SSH」快捷会话（127.0.0.1:22）
- **多标签终端**：基于 xterm.js（随包打包，无 CDN），多标签并行、窗口尺寸自适应、断线状态显示、复制粘贴、滚动回放；顶栏「− / ＋」调节终端字体大小（10–24px，本地记住）
- **文本选择与复制**：状态栏「选择文本」或终端内长按/右键打开文本选择面板，把整个回滚内容放进系统可选文本框，安卓端也能长按自由选择并复制，支持「复制全部」「复制选中」
- **预设命令按钮**：类似 SecureCRT 按钮栏；在「预设命令」页配置多组按钮（名称 + 一组命令），终端标签栏下方显示按钮条，点击向当前终端发送。命令支持 <code>\r</code> 或 <code>/r</code> 回车、<code>\n</code> 或 <code>/n</code> 换行、<code>\t</code> 或 <code>/t</code> Tab、<code>\e</code> 或 <code>/e</code> Esc、<code>\c</code> 或 <code>/c</code> Ctrl+C、<code>\d</code> 或 <code>/d</code> Ctrl+D、<code>\z</code> 或 <code>/z</code> Ctrl+Z、<code>\l</code> 或 <code>/l</code> Ctrl+L，<code>\\</code> 为反斜杠本身；斜杠转义后跟字母数字时不生效，避免误伤 `/etc` 等路径
- **移动端快捷键条**：`Esc` `Tab` `Ctrl` `Alt` `Shift`（粘滞修饰键）方向键；`Ctrl+C/D/Z/L` `Enter` `Backspace` `Home` `End` `|` `~` `/` `-`；可展开 `F1–F12`
- **密钥库**：文本框粘贴或文件上传导入私钥（OpenSSH / 传统 PEM RSA，导入时转换为 Dropbear 格式）；生成新 Ed25519 密钥；复制公钥（粘贴到目标设备 `authorized_keys`）；删除密钥（被会话引用时阻止）
- **凭据保存**：登录密码使用 AES-GCM 加密落盘（密钥单独存 `state/secret.key`，0600），接口只返回是否已保存
- **安全边界**：目标 IP 需落在「设置」中的允许网段（默认 `127.0.0.0/8`、`10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16`）；域名 + 端口默认允许，可在设置中关闭；支持设置同时连接上限、同时解锁设备数、无交互自动断开、保活间隔
- **审计**：解锁成功 / 失败、锁定、会话增删改、连接 / 断开、密钥导入 / 生成 / 删除均写入 `state/audit.log`

## 已知限制

- 系统自带 SSH 客户端为 Dropbear v2022.83：私钥需为其支持的 Dropbear 格式，插件在导入时自动用 `dropbearconvert` 转换；PKCS#8 与带口令私钥暂不支持（请先转换 / 移除口令）
- 暂不支持跳板机、端口转发、SFTP / 文件传输；会话密码按字段保存，不支持交互式键盘挑战认证
- 终端数据经插件 HTTP 接口长轮询转发（非 WebSocket），内网延迟约 10–100ms；按键逐字回显受网络往返影响，远程链路下会感觉输入偏慢

## 目录布局

| 用途 | 路径 |
|---|---|
| 程序与前端资源 | `/data/plugin/sshterm/current/`（Hub 托管） |
| 会话、密钥库、设置、审计、日志 | `XMHUB_STATE_DIR` = `/data/backup/plugins/sshterm/state/` |
| 已知主机记录（Dropbear 客户端） | `state/ssh-home/.ssh/` |

## API

全部为 `POST /plugin/<owner>/sshterm/api/<action>`（JSON）：

`status`、`auth_status`、`auth_unlock`、`auth_lock`；解锁后需在 body 中携带 `token`：`sessions`、`save_session`、`delete_session`、`keys`、`import_key`、`generate_key`、`delete_key`、`presets`、`save_presets`、`settings`、`save_settings`、`connect`、`poll`、`input`、`resize`、`disconnect`、`connections`、`audit`。

## 许可

GPL-3.0-or-later；随包 xterm.js / addon-fit 为 MIT，详见 `NOTICE.md`。
