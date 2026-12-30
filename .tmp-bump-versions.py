from pathlib import Path

TARGETS = {
    'storage': ('0.4.6', '0.4.7'),
    'usbbackup': ('1.0.10', '1.0.11'),
    'events': ('0.2.6', '0.2.7'),
    'iscsi': ('1.0.16', '1.0.17'),
}

for app, (old, new) in TARGETS.items():
    base = Path('apps') / app
    for rel in ('plugin.json', 'ui/index.html', 'ui/app.js'):
        p = base / rel
        if not p.exists():
            continue
        s = p.read_text(encoding='utf-8')
        if old in s:
            p.write_text(s.replace(old, new), encoding='utf-8')
            print(app, rel, s.count(old))

    p = base / 'backend/engine.py'
    if p.exists():
        s = p.read_text(encoding='utf-8')
        needle = "VERSION = '%s'" % old
        assert needle in s, (app, 'VERSION')
        p.write_text(s.replace(needle, "VERSION = '%s'" % new, 1), encoding='utf-8')
        print(app, 'backend/engine.py', 1)

    p = base / 'README.md'
    s = p.read_text(encoding='utf-8')
    s2 = s.replace('当前版本 `%s`' % old, '当前版本 `%s`' % new)
    s2 = s2.replace('## 功能（%s' % old, '## 功能（%s' % new)
    if s2 != s:
        p.write_text(s2, encoding='utf-8')
        print(app, 'README.md', s.count(old) - s2.count(old))

    p = base / 'test.md'
    lines = p.read_text(encoding='utf-8').splitlines(True)
    out = []
    for line in lines:
        if line.startswith('| 当前版本 / Release |'):
            line = '| 当前版本 / Release | `%s` / `plugin-%s-v%s`（待发布） |\n' % (new, app, new)
        elif line.startswith('| 安装包 |'):
            line = '| 安装包 | `%s-%s.mihub`（待构建，哈希待发布后回填；历史 %s） |\n' % (
                app, new, line.split('| 安装包 |', 1)[1].strip().lstrip('`'))
        out.append(line)
    p.write_text(''.join(out), encoding='utf-8')
    print(app, 'test.md head', new)

# 在五个插件验收清单中补充本轮顶栏改动；nasbackup 另补运行记录汉化
CHECK_ITEMS = {
    'storage': '- [ ] 0.4.7 顶栏对齐上游：图标左侧新增「返回插件市场」，右上角新增通知中心铃铛（原刷新按钮左移），手机端按钮高度收敛至 34px、图标等比缩小（待发布与实机验收）\n',
    'usbbackup': '- [ ] 1.0.11 顶栏对齐上游：图标左侧新增「返回插件市场」，右上角新增通知中心铃铛（原刷新/新建任务左移），手机端按钮高度收敛至 34px、图标等比缩小（待发布与实机验收）\n',
    'nasbackup': '- [ ] 0.2.1 顶栏对齐上游：图标左侧新增「返回插件市场」，右上角新增通知中心铃铛，手机端按钮高度收敛至 34px、图标等比缩小（待发布与实机验收）\n',
    'events': '- [ ] 0.2.7 顶栏对齐上游：图标左侧新增「返回插件市场」，右上角新增通知中心铃铛，手机端按钮高度收敛至 34px、图标等比缩小（待发布与实机验收）\n',
    'iscsi': '- [ ] 1.0.17 顶栏对齐上游：图标左侧新增「返回插件市场」，右上角新增通知中心铃铛，手机端按钮高度收敛至 34px、图标等比缩小（待发布与实机验收）\n',
}
for app, item in CHECK_ITEMS.items():
    p = Path('apps') / app / 'test.md'
    s = p.read_text(encoding='utf-8')
    if item in s:
        continue
    lines = s.splitlines(True)
    idx = next((i for i, l in enumerate(lines) if l.startswith('- [ ] ')), len(lines))
    lines.insert(idx, item)
    p.write_text(''.join(lines), encoding='utf-8')
