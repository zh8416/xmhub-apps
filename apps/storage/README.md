# 存储与重复文件治理（xmhub-storage）

小米 NAS Plugin Hub 扩展。在机主自己的数据目录内做空间分析、重复文件合并与回收站管理，不改动任何官方数据库或官方回收站。

## 功能（0.2.0 用户数据治理版）

- 概览：存储池与挂载容量、按文件类型占用、重复文件可释放空间、本插件回收站统计。
- 重复文件：按组卡片展示，行首为固定长度相对路径（点击弹窗查看完整路径与绝对路径）；图片/视频由 ffmpeg 按需生成缩略图并缓存；点击缩略图可弹出图片灯箱或视频迷你播放器；支持勾选保留项、智能合并与「未勾选移入回收站」。
- 大文件排行：读取官方 findex 全文索引，按体积排序，路径相对用户数据目录显示。
- 回收站：本插件独立回收站可勾选还原到原位置或经二次确认永久删除；系统回收站仅作只读统计；保留操作记录。
- 硬盘健康：`smartctl` 实时摘要 + 系统 SMART 历史记录。

## 安全边界

- 所有官方 SQLite 库以 `mode=ro` 只读打开，绝不写入 `/nas/sys` 或 `/etc/nas`。
- 扫描范围以 `/home/<机主ID>/pool0/data/` 为绝对路径根，界面只提供向下的相对路径（不限层数，如 `ISCSI/备份/2026`）；系统目录一律排除。
- 缩略图、媒体预览、移动与删除均经严格的路径校验（含符号链接解析），拒绝越界、`..` 与回收站自身路径。
- 删除类操作只经过本插件自建的 `.xmhub-trash/`，不触碰官方 `.#trash` 与 `trashinfo.db`；永久删除必须二次确认；所有写操作记入 `operations-<owner>.jsonl`。
- 机主 ID 严格校验为 `u<数字>`，表名仅由该 ID 拼接，SQL 参数一律绑定。
- 扫描结果缓存 5 分钟，点「重新扫描」可强制刷新。

## 数据与接口

- 后端：`backend/app.py`（WSGI），`backend/engine.py`（扫描、缩略图、媒体分段、回收站）。
- 只读 API：`status`、`get_scope`、`scan`、`duplicates`、`largest`、`trash`、`smart`、`operations`；媒体：`thumb`、`media`（支持 `range` 分段参数）。
- 写入 API：`set_scope`、`move_to_trash`、`restore`、`purge`。
- 无随包二进制；仅调用系统自带 `df`、`smartctl` 与 `ffmpeg`。

## 许可

GPL-3.0-or-later，详见 `LICENSE` 与 `NOTICE.md`。
