# -*- coding: utf-8 -*-
"""
帆软 .cpt 交付自检：断言式，任何一条不过就抛 AssertionError 并指出具体问题。

为什么需要它：.cpt 写坏了设计器不一定报错，而是静默降级成空白模板，或者
参数面板不弹、必填校验不生效——这些都要打开设计器才发现。这个脚本把这些
坑变成可自动化的断言。

用法：
    python check_cpt.py 报表.cpt                    # 单个
    python check_cpt.py out/*.cpt                   # 批量
    python check_cpt.py out/ --connection MY_DB      # 指定目录并校验连接名
    python check_cpt.py out/ --sql-dir out --exclude 示例.cpt

自检：python check_cpt.py --self-test
"""
import argparse
import glob
import os
import re
import sys
import xml.etree.ElementTree as ET

UNIT_PER_PX = 34290
BOUNDS_WIDGET = "com.fr.form.ui.container.WAbsoluteLayout$BoundsWidget"
INPUT_CLASSES = ("com.fr.form.ui.TextEditor", "com.fr.form.ui.DateEditor",
                 "com.fr.form.ui.ComboBox", "com.fr.form.ui.NumberEditor",
                 "com.fr.form.ui.ComboCheckBox", "com.fr.form.ui.TreeEditor",
                 "com.fr.form.ui.TreeComboBoxEditor")
# 靠数据集取值的控件：字典必须指向一个真实存在的数据集，否则下拉是空的
DICT_CLASSES = ("com.fr.form.ui.ComboBox", "com.fr.form.ui.ComboCheckBox",
                "com.fr.form.ui.TreeEditor", "com.fr.form.ui.TreeComboBoxEditor")
CHAR_PX, PADDING_PX = 16, 20


def header_need_px(text):
    """表头文字所需宽度，与 gen_cpt.py 同一口径"""
    return int(sum(CHAR_PX if ord(c) > 127 else CHAR_PX * 0.55 for c in text)) + PADDING_PX


def check(path, connection=None, sql_dir=None, strict_width=True):
    """校验单个 .cpt，返回摘要 dict。任何问题抛 AssertionError。"""
    name = os.path.basename(path)[:-4]
    with open(path, "r", encoding="utf-8", newline="") as f:
        text = f.read()

    # 1. XML 必须可解析。解析不过的文件设计器会降级成空白模板，
    #    而且不会明确告诉你是哪一行坏了，所以先在这里挡住。
    root = ET.fromstring(text)

    # 2. 数据连接：必须是真实连接，不能残留帆软自带示例连接
    dbs = [e.text.strip() for e in root.iter("DatabaseName") if e.text]
    assert dbs, "%s: 未找到 DatabaseName（数据集没配数据连接）" % name
    for db in dbs:
        assert not db.startswith("FRDemo"), \
            "%s: 数据连接为示例连接 %s，会报「驱动器未找到」" % (name, db)
        if connection:
            assert db == connection, "%s: 数据连接为 %s，应为 %s" % (name, db, connection)

    # 3. 内嵌 SQL 与同名 .sql 文件一致（防止改了 SQL 忘了同步进模板）
    queries = [e.text for e in root.iter("Query") if e.text]
    assert queries, "%s: 数据集没有 SQL" % name
    query = queries[0]
    if sql_dir:
        sql_file = os.path.join(sql_dir, name + "_SQL.sql")
        if os.path.exists(sql_file):
            with open(sql_file, "r", encoding="utf-8") as f:
                assert query.strip() == f.read().strip(), \
                    "%s: 内嵌 SQL 与 %s 不一致，需重新同步" % (name, os.path.basename(sql_file))

    # 4. 参数一致性。每个数据集单独比自己的 SQL 与自己的 <Parameters>：
    #    一张树形报表通常有多个数据集，把它们的参数并成一个列表比，
    #    「A 的参数」会被当成「B 少了参数」，全是假报警。
    def params_in(sql):
        body = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
        body = re.sub(r"--[^\n]*", " ", body)
        return list(dict.fromkeys(re.findall(r"\$\{(\w+)\}", body)))

    sql_params, ds_all = [], []
    for e in root.iter("TableData"):
        q = e.find("Query")
        if q is None or not (q.text or "").strip():
            continue          # 递归数据集/公共数据集没有内联 SQL
        want = params_in(q.text)
        got = [a.get("name") for a in e.findall("Parameters/Parameter/Attributes")]
        dsn = e.get("name")
        # 名字必须一一对应，顺序不比：设计器保存时不保留 SQL 里的出现顺序。
        # 重复节点由上面的 set 长度单独挡，所以这里用集合比是安全的。
        assert len(set(got)) == len(got), "%s: 数据集「%s」参数重复 %s" % (name, dsn, got)
        assert set(got) == set(want), \
            "%s: 数据集「%s」参数 %s 与它的 SQL 占位符 %s 不一致（SQL 取不到值）" % (
                name, dsn, sorted(got), sorted(want))
        for p in want:
            if p not in sql_params:
                sql_params.append(p)
        ds_all.extend(got)

    # 报表级参数在 </ParameterUI> 之后、</ReportParameterAttr> 之前，无 <Parameters> 包装。
    # 设计器允许一个都不写（由数据集参数隐式推导），所以缺失只提示、不判失败；
    # 写了就必须不重复、且都是 SQL 里真用到的名字。
    i, j = text.find("</ParameterUI>"), text.find("</ReportParameterAttr>")
    assert i != -1 and j != -1, "%s: 缺少 ParameterUI / ReportParameterAttr" % name
    rp_params = re.findall(r'<Attributes name="(\w+)"/>', text[i:j])
    assert len(set(rp_params)) == len(rp_params), "%s: 报表参数重复 %s" % (name, rp_params)
    for p in rp_params:
        assert p in sql_params, \
            "%s: 报表参数 %s 在任何数据集的 SQL 里都没用到（面板会多一个没用的参数）" % (name, p)
    missing_rp = [p for p in sql_params if p not in rp_params]

    # 5. 参数面板控件嵌套。WParameterLayout 继承 WAbsoluteLayout，它的每个
    #    Widget 子节点都会被强转成 BoundsWidget；直接挂真实控件会抛
    #    ClassCastException，设计器把模板降级成空白 WorkBook。
    layout = next((e for e in root.iter("Layout")
                   if e.get("class", "").endswith("WParameterLayout")), None)
    widgets, overlap, nowidget = [], [], []
    if sql_params:
        assert layout is not None, "%s: 有参数但缺少 WParameterLayout（面板不会弹）" % name
        widgets = layout.findall("Widget")
        assert widgets, "%s: 参数面板里没有控件" % name
        for w in widgets:
            assert w.get("class") == BOUNDS_WIDGET, \
                "%s: 控件外层是 %s，应为 BoundsWidget，否则设计器打开是空白" % (name, w.get("class"))
            inner = w.find("InnerWidget")
            assert inner is not None, "%s: BoundsWidget 缺少 InnerWidget" % name
            assert w.find("BoundsAttr") is not None, "%s: BoundsWidget 缺少 BoundsAttr" % name

        # 每个 SQL 参数都要有一个输入控件，否则用户没处填，SQL 拿不到值。
        # 反向不强求：面板上可以有不进 SQL 的辅助控件（联动、切换口径等）。
        editors = [w.find("InnerWidget").find("WidgetName").get("name")
                   for w in widgets
                   if w.find("InnerWidget").get("class") in INPUT_CLASSES]
        assert len(set(editors)) == len(editors), "%s: 控件名重复 %s" % (name, editors)
        # 参数没有控件通常是漏了，但也可能是由 URL / 上级报表钻取传入的，
        # 模板里分不出来，所以列出来提示，不判失败。
        # 反向不强求：面板上可以有不进 SQL 的辅助控件（联动、切换口径等）。
        nowidget = [p for p in sql_params if p not in editors]
        assert any(w.find("InnerWidget").get("class", "").endswith("FormSubmitButton")
                   for w in widgets), "%s: 缺少查询按钮，用户改了参数没法提交" % name

        # 控件重叠只警告不失败：设计器支持多套参数模板（Attributes currentIndex
        # 切换），不同模板的控件坐标本来就会重合，静态判定分不出来。
        bounds = sorted((int(w.find("BoundsAttr").get("x")),
                         int(w.find("BoundsAttr").get("width")),
                         int(w.find("BoundsAttr").get("y")),
                         w.find("InnerWidget").find("WidgetName").get("name"))
                        for w in widgets)
        for (x1, w1, y1, n1), (x2, _, y2, n2) in zip(bounds, bounds[1:]):
            if x1 + w1 > x2 and y1 == y2:
                overlap.append("%s×%s" % (n1, n2))

        # 必填校验必须是独立子节点。写成 <DateAttr allowBlank="false"/> 属性
        # 不报错，但校验完全不生效——属于最难发现的错。
        # 只在没有独立节点时才判失败：设计器保存后两处都写（节点 + 属性），
        # 那是正常产物，属性只是冗余，校验实际走的是节点。
        for w in widgets:
            inner = w.find("InnerWidget")
            if inner.get("class") not in INPUT_CLASSES:
                continue
            if inner.find("allowBlank") is not None:
                continue
            for attr in ("DateAttr", "TextAttr", "NumberAttr", "TreeAttr"):
                node = inner.find(attr)
                assert node is None or node.get("allowBlank") is None, \
                    "%s: %s 的 allowBlank 写成了 %s 的属性，应为独立子节点 <allowBlank>" % (
                        name, inner.find("WidgetName").get("name"), attr)

    # 5b. 下拉/树控件的取值字典。字典指错名字不报错，用户看到的是一个空下拉，
    #     但数据集也可能配在服务端（模板里根本查不到），所以模板里找不到的名字
    #     只作为「待人工确认」列出，不判失败；能在模板内判定的错才断言。
    ds_names = {e.get("name") for e in root.iter("TableData") if e.get("name")}
    # 递归数据集 → 它拍平的源表。树控件必须指前者，指后者树就没有层级。
    recursion = {}
    for e in root.iter("TableData"):
        src = e.find("originalTableDataName")
        if e.get("class", "").endswith("RecursionTableData") and src is not None:
            recursion[e.get("name")] = (src.text or "").strip()
    external = []
    for inner in root.iter("InnerWidget"):
        if inner.get("class") not in DICT_CLASSES:
            continue
        wname = inner.find("WidgetName").get("name")
        dic = inner.find("Dictionary")
        assert dic is not None, "%s: 控件 %s 缺少 <Dictionary>，下拉取不到值" % (name, wname)
        # 自定义字典（CustomDictionary，键值写死在模板里）没有 FormulaDictAttr，
        # 也不指数据集，下面两项都不适用
        if dic.get("class", "").endswith("CustomDictionary"):
            assert dic.find("CustomDictAttr/Dict") is not None, \
                "%s: 控件 %s 是自定义字典但没有任何 <Dict>，下拉是空的" % (name, wname)
            continue
        kv = dic.find("FormulaDictAttr")
        assert kv is not None and kv.get("kiName") and kv.get("viName"), \
            "%s: 控件 %s 的字典缺少 kiName/viName（实际值列与显示列）" % (name, wname)
        ref = dic.find("TableDataDictAttr/TableData/Name")
        if ref is None or not (ref.text or "").strip():
            continue          # 用的是公式字典，不做数据集校验
        ref = ref.text.strip()
        if inner.get("class").endswith(("TreeEditor", "TreeComboBoxEditor")):
            for tn, src in recursion.items():
                assert ref != src, \
                    "%s: 树控件 %s 的字典指向拍平表「%s」，应指向递归数据集「%s」，否则树没有层级" % (
                        name, wname, ref, tn)
        if ref not in ds_names:
            external.append("%s→%s" % (wname, ref))

    # 5c. 递归数据集（树）的下标与列名必须成对且指向同一列，
    #     写不一致不报错，但树建不出来。
    for e in root.iter("TableData"):
        if not e.get("class", "").endswith("RecursionTableData"):
            continue
        tn = e.get("name")
        for tag in ("markFields", "parentmarkFields", "markFieldsName",
                    "parentmarkFieldsName", "originalTableDataName"):
            node = e.find(tag)
            assert node is not None and (node.text or "").strip(), \
                "%s: 递归数据集「%s」缺少 <%s>" % (name, tn, tag)
        ki = e.find("markFields").text.strip()
        pi = e.find("parentmarkFields").text.strip()
        assert ki.isdigit() and pi.isdigit(), \
            "%s: 递归数据集「%s」的 markFields/parentmarkFields 应为列下标" % (name, tn)
        assert ki != pi, \
            "%s: 递归数据集「%s」主键与父键指向同一列（下标 %s），树会自己指向自己" % (
                name, tn, ki)
        src = e.find("originalTableDataName").text.strip()
        assert src != tn, \
            "%s: 递归数据集「%s」的源数据集是自己，会无限递归" % (name, tn)

    # 6. 样式：引用的样式索引都要有定义，同一行样式统一
    #    样式数量不固定——带数字格式的报表会在表头/默认之外多出格式样式，
    #    所以这里只校验下标有效，不写死样式个数。
    style_blocks = re.findall(r"<Style\b.*?</Style>", text, re.S)
    # full="true" 的语义是「完整套用 style_name 指定的预定义样式」，帆软会拿
    # 样式库/主题里的定义整块覆盖 XML 上写的属性。表现是指向命名样式的表头格
    # 不居中、指向匿名样式的格子居中，也就是「一部分表头居中、另一部分没居中」；
    # 自编名字（表头底色 * 之类）样式库里查不到，回落主题默认样式，底色一起丢。
    # 设计器给自定义格式写的就是匿名样式，所以样式一律不带名字。
    # 分两档：自编名字（样式库里根本没有）必挡——底色/居中一定丢；内置名
    # （表头/默认）在单级表头上往往看不出差别（表头样式恰好与主题一致），
    # 纯设计器产物就是这么写的，所以只作 ⚠ 提示，避免把能用的文件判成坏文件。
    named = [m.group(1) for m in re.finditer(
        r'<Style\b[^>]*style_name="([^"]*)"[^>]*full="true"', text)]
    BUILTIN_STYLE_NAMES = ("表头", "默认")
    custom = [n for n in named if n not in BUILTIN_STYLE_NAMES]
    assert not custom, \
        "%s: 自编名字的样式 %s 带 full=\"true\"，样式库里查不到会回落主题样式，" \
        "底色与居中一起丢；改成匿名样式（去掉 style_name/full/border_source）" % (
            name, custom)
    full_named = sorted(set(named))
    # cs/rs 写在 s 之前，中间那段属性要放过去——写成 `r="\d+" s=` 会漏掉所有
    # 合并过的表头格，多级表头下正是它们承载着分组标题和表样指定的底色
    cells = re.findall(r'<C c="(\d+)" r="(\d+)"[^>]*? s="(\d+)"', text)
    assert cells, "%s: 没有单元格" % name
    if style_blocks:
        for _, _, s in cells:
            assert int(s) < len(style_blocks), \
                "%s: 单元格引用样式 %s，但只定义了 %d 个样式" % (name, s, len(style_blocks))
    # 多级表头：数据绑定行以上全是表头行。取第一个绑定数据列的行号作为分界，
    # 不写死 r=1——三级表头的数据行在 r=3
    data_rows = sorted({int(m.group(1)) for m in re.finditer(
        r'<C c="\d+" r="(\d+)"[^>]*>\s*<O t="DSColumn">', text)})
    assert data_rows, "%s: 没有绑定数据集列的单元格，报表查不出数据" % name
    # 横向扩展的表头行也绑数据集（列头由数据铺出来，如「组织 × 期间」动态列），
    # 但它们是表头不是数据行——判据是 <Expand dir="1"，纵向扩展是 dir="0"。
    # 不排掉的话数据行会连表头一起算进来，误判成「绑定分散在多行」
    dyn_head_rows = sorted({int(m.group(1)) for m in re.finditer(
        r'<C c="\d+" r="(\d+)"[^>]*>(?:(?!</C>).)*?<Expand dir="1"', text, re.S)})
    if dyn_head_rows and len(data_rows) > len(dyn_head_rows):
        data_rows = [r for r in data_rows if r not in dyn_head_rows]
    data_row = data_rows[0]
    # 行式折叠树的数据区本来就是连续 N 行（每层一个树格 + 一套指标格），
    # 靠 <Expand left="A<行>"> 纵向嵌套，不是「扩展方向打架」。
    # 判据是这些行里有树格：取递归集的 FR_GEN_* 虚拟列
    is_row_tree = 'columnName="FR_GEN_0"' in text
    # 固定指标行的数据区也是连续 N 行：行标签写死成字面量、数字格逐格按关联键
    # 过滤取自己那一行（一格一值），同样不是「扩展方向打架」。
    # 判据按结构而不按报表名：数据行里绑数据集的格子全部用 SummaryGrouper
    # （纵向扩展的报表用的是 FunctionGrouper），且带字面量比较的过滤条件。
    ncols_all = max(int(c) for c in re.findall(r'<C c="(\d+)"', text)) + 1
    data_binds = [(int(a_c), b) for a_c, b in re.findall(
        r'<C c="(\d+)" r="(?:%s)"[^>]*>(.*?)</C>'
        % "|".join(str(r) for r in data_rows), text, re.S)
        if '<O t="DSColumn">' in b]
    is_fixed_rows = (
        not is_row_tree and len(data_rows) > 1 and bool(data_binds)
        and all("SummaryGrouper" in b for _c, b in data_binds)
        and all(re.search(r'<Compare op="\d+">\s*<O>\s*<!\[CDATA\[', b, re.S)
                for _c, b in data_binds))
    # 行标签列 = 数据行里最左边那个数字格之前的列数（表7/表8 是 A~C 共 3 列）
    n_label_cols = min((c for c, _b in data_binds), default=0) if is_fixed_rows else 0
    if is_row_tree:
        # 一张表里可以有多块并列的树（每块一棵结构相同的树，只差一个过滤口径）。
        # 块与块之间隔一行块合计行——它的 A 列是块名文本，右侧各列却是绑数据集的
        # 合计格（Excel 上那一行是有值的），所以它也在 data_rows 里，
        # 不能拿 data_rows 直接除层数。判据改成「A 列是不是树格」：
        # 挑出树行后按行号连续段切块，每段就是一棵树。
        levels = len(set(re.findall(r'columnName="(FR_GEN_\d+)"', text)))
        assert levels, "%s: 折叠树没有 FR_GEN_* 树格" % name
        tree_lv = {}
        for m in re.finditer(r'<C c="0" r="(\d+)"[^>]*>(.*?)</C>', text, re.S):
            lv = re.search(r'columnName="FR_GEN_(\d+)"', m.group(2))
            if lv:
                tree_lv[int(m.group(1))] = int(lv.group(1))
        assert tree_lv, "%s: A 列没有绑 FR_GEN_* 的树格" % name
        segs, cur = [], [min(tree_lv)]
        for r in sorted(tree_lv)[1:]:
            if r == cur[-1] + 1:
                cur.append(r)
            else:
                segs.append(cur)
                cur = [r]
        segs.append(cur)
        for bi, seg in enumerate(segs, start=1):
            got = [tree_lv[r] for r in seg]
            assert got == list(range(levels)), \
                "%s: 第 %d 棵折叠树的层号为 %s，应为 0..%d 连续 %d 行" % (
                    name, bi, got, levels - 1, levels)
    elif is_fixed_rows:
        # 固定指标行报表：Excel 表样把行标签写死（行次与合并区域都是定的），
        # 数字格逐格按一个关联键过滤 + SummaryGrouper 取值，一格一值不扩展。
        # 数据绑定因此铺满这 N 行，同样不是「扩展方向打架」。
        # 判据见 is_fixed_rows：数据行的格子全是 SummaryGrouper + 字面量过滤条件。
        assert data_rows == list(range(data_row, data_row + len(data_rows))), \
            "%s: 固定指标行的行号不连续 %s" % (name, data_rows)
        n_num = ncols_all - n_label_cols
        # 动态列报表：模板上的数字列 = 写死的几列 + 1 个动态列，渲染时动态列
        # 靠横向扩展铺成多列。列数按模板算（每行格子数一致），不按渲染结果
        codes = []
        for r in data_rows:
            row_cells = [(int(c), b) for c, b in
                         re.findall(r'<C c="(\d+)" r="%d"[^>]*>(.*?)</C>' % r, text, re.S)]
            # 标签列不能绑数据集，否则会纵向扩展顶掉固定行次
            for c, b in row_cells:
                if c < n_label_cols:
                    assert "DSColumn" not in b, \
                        "%s: r%d c%d 行标签格绑了数据集，应为字面量文本" % (name, r, c)
            num = [(c, b) for c, b in row_cells if c >= n_label_cols]
            assert len(num) == n_num, "%s: r%d 数字格 %d 个，应为 %d 个" % (
                name, r, len(num), n_num)
            rc = set()
            for c, b in num:
                assert "SummaryGrouper" in b and "SumFunction" in b, \
                    "%s: r%d c%d 数字格未用 SummaryGrouper，会纵向扩展" % (name, r, c)
                # 数字格自己不能带扩展方向（会顶掉固定行次），但可以只带 up=
                # 挂在横向扩展的表头父格下——那是跟着列头铺开，行次不受影响
                assert "<Expand dir=" not in b, \
                    "%s: r%d c%d 数字格带扩展方向，会顶掉固定行次" % (name, r, c)
                cd = re.search(r"<CNAME>\s*<!\[CDATA\[(.*?)\]\]></CNAME>\s*"
                               r'<Compare op="\d+">\s*<O>\s*<!\[CDATA\[(.*?)\]\]>', b, re.S)
                assert cd, "%s: r%d c%d 数字格缺字面量过滤条件" % (name, r, c)
                rc.add((cd.group(1), cd.group(2)))
            keys = {k for k, _ in rc}
            assert len(keys) == 1, "%s: r%d 的数字格过滤了不同的列 %s" % (name, r, sorted(keys))
            vals = {v for _, v in rc}
            assert len(vals) == 1, "%s: r%d 的数字格过滤了多个值 %s" % (name, r, sorted(vals))
            codes.append(vals.pop())
        assert len(set(codes)) == len(codes), \
            "%s: 固定行的过滤值重复 %s" % (name, [c for c in codes if codes.count(c) > 1])
    else:
        assert len(data_rows) == 1, \
            "%s: 数据绑定分散在 %s 多行，扩展方向会打架" % (name, data_rows)

    # 数据行以上不全是表头行：Excel 表样常在最上面放大标题、「单位：万元」、
    # 「公式说明」这类行，它们本来就不跟表头一个外观（标题字号更大、单位右对齐）。
    # 判据两条，命中任一条就不算表头行：
    #   1. 这一行没盖满所有列——表头必须每列都有标签（上层靠 rs 跨下来也算覆盖），
    #      「单位：万元」只贴在末尾一两列，盖不满；
    #   2. 格子数 <= 2 且有格子跨过半张表——大标题（1 格跨满整表）、
    #      标题+单位同行（2 格）都是这样。
    # 只判「跨过半张表」是不够的：多级表头的分组标题也可能跨过半张表
    # （某张表 r0 的「专业公司」跨 18/29 列），但它同行还有别的分组标题，
    # 且整行盖满——所以要跟格子数、覆盖度一起看。
    ncol = max(int(c) for c, _r, _s in cells) + 1
    own, cover, wide = {}, {}, {}
    for m in re.finditer(r"<C ([^>]*)>", text):
        a = dict(re.findall(r'\b(c|r|cs|rs|s)="(\d+)"', m.group(1)))
        r, c = int(a.get("r", 0)), int(a["c"])
        cs, rs = int(a.get("cs", 1)), int(a.get("rs", 1))
        own[r] = own.get(r, 0) + 1
        wide[r] = max(wide.get(r, 1), cs)
        for rr in range(r, r + rs):     # 跨行合并的格子给下面几行也算覆盖
            cover.setdefault(rr, set()).update(range(c, c + cs))
    banner_rows = {r for r in range(data_row)
                   if len(cover.get(r, ())) < ncol
                   or (own.get(r, 0) <= 2 and wide.get(r, 1) * 2 > ncol)}
    head_rows = [r for r in range(data_row) if r not in banner_rows]
    assert head_rows, "%s: 数据行以上全是标题/说明行，没有表头行" % name

    # 多级表头上 full="true" 一定出问题：没指定底色的格子指向命名样式（被
    # 样式库定义覆盖，不居中），指定了底色的格子指向派生出来的匿名样式（居中），
    # 一张表裂成两半。单级表头看不出来，所以只在多级表头上判失败。
    # 表头级数按真表头行数算，不拿 data_row——有标题行的单级表头 data_row
    # 也大于 1，那种模板的表头样式仍然只有一个，不会裂。
    assert not (full_named and len(head_rows) > 1), \
        "%s: 多级表头模板的样式 %s 带 full=\"true\"，帆软会用样式库定义覆盖 XML " \
        "属性，表现为一部分表头居中、另一部分不居中；改成匿名样式" \
        "（去掉 style_name/full/border_source）" % (name, full_named)

    # 表头样式：允许多个（表样常给某几组列单独指定底色），但每个都必须是
    # 表头系样式——即与样式 0 同一套字体/对齐，只换背景色。混进数据行样式
    # （不加粗、无底色）就会看出一块「陷下去」的表头。
    head_idx = sorted({int(s) for _, r, s in cells if int(r) in head_rows})
    assert head_idx, "%s: 没有表头行单元格" % name
    assert head_idx[0] == 0, \
        "%s: 表头行未引用表头样式 0，实际 %s" % (name, head_idx)
    if style_blocks:
        def look(st):
            """样式的表头外观特征：加粗、水平对齐、前景色"""
            f = re.search(r'<FRFont\b[^>]*style="(\d+)"', st)
            ha = re.search(r'horizontal_alignment="(\d+)"', st)
            fg = re.search(r"<foreground>.*?color=\"(-?\d+)\"", st, re.S)
            return (f.group(1) if f else None, ha.group(1) if ha else None,
                    fg.group(1) if fg else None)
        base = look(style_blocks[0])
        # 表头默认要加粗（1=粗体、3=粗斜体）且水平居中（0=CENTER）
        assert base[0] in ("1", "3"), \
            "%s: 表头样式未加粗（FRFont style=%s）" % (name, base[0])
        assert base[1] == "0", \
            "%s: 表头样式未水平居中（horizontal_alignment=%s）" % (name, base[1])
        for s in head_idx[1:]:
            assert look(style_blocks[s]) == base, \
                "%s: 表头引用的样式 %d 与表头样式外观不一致（加粗/对齐/字色）" % (name, s)
            assert "CoreDecimalFormat" not in style_blocks[s], \
                "%s: 表头引用了带数字格式的样式 %d" % (name, s)
    # 数据行不该引用表头样式：那会让数据带上表头底色
    data_idx = sorted({int(s) for _, r, s in cells if int(r) == data_row})
    assert 0 not in data_idx, "%s: 数据行引用了表头样式 0" % name

    # 数字格式节点必须是 <Style> 的第一个子节点（在 <FRFont> 之前），
    # 放到后面帆软读不到，单元格看着就是没设格式
    for st in style_blocks:
        if "CoreDecimalFormat" in st:
            assert re.match(r'<Style\b[^>]*>\s*<Format ', st), \
                "%s: <Format> 不是 <Style> 的第一个子节点，数字格式不生效" % name
    fmt_nodes = [e.text.strip() for e in root.iter("Format") if e.text]
    for f in fmt_nodes:
        assert f, "%s: 有空的 <Format> 节点" % name

    # 设计器保存时不输出 textStyle，写了也会丢，所以别依赖它防换行
    assert "textStyle" not in text, \
        "%s: 含 textStyle，设计器保存后会丢失；表头不换行应靠加宽列宽" % name

    # 7. 列宽必须放得下完整表头，否则表头文字换行或被截断
    cw = re.search(r'<ColumnWidth defaultValue="\d+">\s*<!\[CDATA\[(.*?)\]\]>', text, re.S)
    assert cw, "%s: 未找到 ColumnWidth" % name
    widths = [int(x) // UNIT_PER_PX for x in cw.group(1).split(",")]
    # 表头行全部纳入校验，而不只看 r=0：多级表头下真正放不下的常是末级子列。
    # 跨列标题按合并宽度算——「本年累计完成」跨 2 列，拿它跟单列宽比会误报
    narrow = []
    for m in re.finditer(r'<C c="(\d+)" r="(\d+)"([^>]*)>\s*<O>\s*<!\[CDATA\[(.*?)\]\]>',
                         text, re.S):
        col, row, attr, h = int(m.group(1)), int(m.group(2)), m.group(3), m.group(4)
        if row >= data_row:
            continue
        csm = re.search(r'\bcs="(\d+)"', attr)
        span = int(csm.group(1)) if csm else 1
        assert col + span <= len(widths), \
            "%s: 第%d列有表头但没有列宽定义" % (name, col)
        avail, need = sum(widths[col:col + span]), header_need_px(h)
        if avail < need:
            narrow.append("r%dc%d「%s」（跨%d列）%dpx<%dpx"
                          % (row, col, h, span, avail, need))
    if strict_width:
        assert not narrow, "%s: 列宽放不下表头，会换行：%s" % (name, "; ".join(narrow))

    # 8. SQL 常见问题
    assert "AS AS" not in query, "%s: SQL 里有 AS AS" % name
    assert not re.search(r"divide\(\s*,", query), "%s: SQL 里有空 divide(" % name
    # JOIN/WHERE 里裸写 ${param}：参数为空时会拼出 AND  BETWEEN 之类的语法错。
    # 例外是库名/表名前缀 ${ds}.表名 —— 它是标识符的一部分，加引号 SQL 反而报错
    for m in re.finditer(r"(?<!')\$\{(\w+)\}(?!')", query):
        if query[m.end():m.end() + 1] == ".":
            continue
        ctx = query[max(0, m.start() - 40): m.end() + 10]
        assert "'" in ctx or "%" in ctx, \
            "%s: ${%s} 没加引号，参数为空时 SQL 语法报错，建议 COALESCE(NULLIF('${%s}',''), 兜底)" % (
                name, m.group(1), m.group(1))

    trees = sorted(e.get("name") for e in root.iter("TableData")
                   if e.get("class", "").endswith("RecursionTableData"))
    # 列数按数据行的格数算：多级表头下 r=0 的格子被 cs 合并过，数出来偏少
    ncols = len([1 for _c, r, _s in cells if int(r) == data_row])
    return dict(name=name, params=rp_params, widgets=len(widgets),
                cols=ncols, widest=max(widths) if widths else 0,
                narrow=narrow, connection=dbs[0], styles=len(style_blocks),
                formats=sorted(set(fmt_nodes)), trees=trees,
                external=sorted(external), sql_params=sql_params,
                missing_rp=missing_rp, overlap=overlap, nowidget=nowidget,
                full_named=full_named)


def self_test():
    """用临时文件验证：好文件通过，各类坏文件都能被抓住"""
    import tempfile
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import gen_cpt

    sql = ("SELECT t.a AS 订单编号, t.b AS 期末应收未收款, t.c AS 回款完成率\n"
           "FROM tbl t\n"
           "WHERE t.data_version LIKE concat('${query_month}', '%')\n;")
    heads, params = gen_cpt.extract_headers(sql), gen_cpt.extract_params(sql)
    good = gen_cpt.build_cpt(sql, "MY_CONN", heads, params, {"query_month": "数据月份"},
                            {"query_month"}, "yyyyMM", "=MONTHDELTA(TODAY(), -1)",
                            set(), gen_cpt.DEFAULT_STYLELIST, unit="万元")

    d = tempfile.mkdtemp()

    def write(text, fn="t.cpt"):
        p = os.path.join(d, fn)
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        return p

    r = check(write(good), connection="MY_CONN")
    assert r["params"] == ["query_month"] and r["widgets"] == 3, r
    assert not r["narrow"], r
    # 数字格式要被识别出来：金额千分位 + 比率百分比
    assert r["formats"] == ["#,##0", "0.00%"], r["formats"]

    # 每种坏法都必须被抓住，否则这个校验器就是摆设
    cases = [
        ("BoundsWidget 被拆掉",
         good.replace('<Widget class="%s">' % BOUNDS_WIDGET, "<Widget>", 1)
             .replace("</InnerWidget>\n<BoundsAttr", "</InnerWidget><!--x--><BoundsAttr", 1)),
        ("残留示例连接", good.replace("MY_CONN", "FRDemo Database")),
        ("报表参数被删", good[: good.find("</ParameterUI>")]
            + good[good.find("</ParameterUI>"): good.find("</ReportParameterAttr>")]
            .replace('<Attributes name="query_month"/>', '<Attributes name="other"/>')
            + good[good.find("</ReportParameterAttr>"):]),
        # 按标签名而不是整段属性去改：DateAttr 上还可能有可选范围
        # （start/end/startdatefm/enddatefm），写死属性列表会让这条坏法悄悄失效
        ("allowBlank 写成属性",
         re.sub(r'<DateAttr\b([^/>]*)/>', r'<DateAttr\1 allowBlank="false"/>',
                good.replace("<allowBlank>\n<![CDATA[false]]></allowBlank>\n", ""))),
        # 样式全匿名，所以按第一个 <Style> 改，不能按 style_name="表头" 找
        ("残留 textStyle", good.replace("<Style ", '<Style textStyle="1" ', 1)),
        # 自编名字 + full="true"：样式库里查不到，回落主题样式，底色居中全丢。
        # 内置名（表头/默认）在单级表头上只作 ⚠ 提示，不在这里测
        ("自编名字的样式带 full=\"true\"",
         good.replace("<Style ", '<Style style_name="表头底色 #FFFF00" full="true"'
                      ' border_source="-1" ', 1)),
        ("列宽不够放表头",
         re.sub(r'(<ColumnWidth defaultValue="\d+">\s*<!\[CDATA\[)[^\]]*',
                lambda m: m.group(1) + ",".join([str(70 * UNIT_PER_PX)] * 3), good)),
        ("样式下标越界（增删样式没同步改单元格 s=）",
         good.replace('r="1" s="2"', 'r="1" s="99"', 1)),
        ("Format 不是第一个子节点",
         re.sub(r'(<Style\b[^>]*>)\s*(<Format class="com.fr.base.CoreDecimalFormat">\s*'
                r'<!\[CDATA\[[^\]]*\]\]></Format>)',
                lambda m: m.group(1) + "\n<Background name=\"NullBackground\"/>\n"
                + m.group(2), good, count=1)),
        ("参数节点重复",
         good.replace("</ParameterUI>\n<Parameter>\n<Attributes name=\"query_month\"/>",
                      "</ParameterUI>\n<Parameter>\n<Attributes name=\"query_month\"/>\n"
                      "<O>\n<![CDATA[]]></O>\n</Parameter>\n<Parameter>\n"
                      "<Attributes name=\"query_month\"/>")),
        ("SQL 参数没加引号",
         good.replace("concat('${query_month}', '%')", "${query_month}")),
    ]
    for label, bad in cases:
        try:
            check(write(bad, "bad.cpt"), connection="MY_CONN")
        except (AssertionError, ET.ParseError):
            continue
        raise AssertionError("自检失败：「%s」这种坏法没被抓住" % label)

    # ---- 顶部合并标题行：跨满整表的标题/说明行不算表头行 ----
    # 标题样式字号更大、「单位：万元」右对齐，本来就与表头不同外观；把它们当成
    # 表头行会误报「表头引用的样式与表头样式外观不一致」，而 skill 里的
    # 「顶部合并标题行」正是这么写的——那等于自己的产物过不了自己的校验。
    ncol = max(int(m) for m in re.findall(r'<C c="(\d+)"', good)) + 1
    title_sl = good.replace(
        "</StyleList>",
        '<Style horizontal_alignment="0" imageLayout="1">\n'
        '<FRFont name="SimSun" style="1" size="128"/>\n'
        '<Background name="NullBackground"/>\n<Border/>\n</Style>\n'
        '<Style horizontal_alignment="4" imageLayout="1">\n'
        '<FRFont name="SimSun" style="0" size="72"/>\n'
        '<Background name="NullBackground"/>\n<Border/>\n</Style>\n</StyleList>')
    nstyle = len(re.findall(r"<Style\b", title_sl.split("</StyleList>")[0]))
    # 原有单元格整体下移一行，最上面插标题行（跨满）与单位行（右对齐、跨过半）
    shifted = re.sub(r'(<C c="\d+" r=")(\d+)',
                     lambda m: m.group(1) + str(int(m.group(2)) + 2), title_sl)
    shifted = re.sub(r'(<ColumnRow column="\d+" row=")(\d+)',
                     lambda m: m.group(1) + str(int(m.group(2)) + 2), shifted)
    shifted = re.sub(r'(left="A)(\d+)',
                     lambda m: m.group(1) + str(int(m.group(2)) + 2), shifted)
    banner = ('<C c="0" r="0" cs="%d" s="%d">\n<O>\n<![CDATA[应收回款情况表]]></O>\n'
              '<PrivilegeControl/>\n<Expand/>\n</C>\n'
              '<C c="0" r="1" cs="%d" s="%d">\n<O>\n<![CDATA[单位：万元]]></O>\n'
              '<PrivilegeControl/>\n<Expand/>\n</C>\n'
              % (ncol, nstyle - 2, ncol, nstyle - 1))
    shifted = shifted.replace("<CellElementList>", "<CellElementList>\n" + banner, 1)
    # 行高列表补两条，否则行数与单元格对不上
    shifted = re.sub(r'(<RowHeight defaultValue="(\d+)">\s*<!\[CDATA\[)',
                     lambda m: m.group(1) + m.group(2) + "," + m.group(2) + ",",
                     shifted, count=1)
    r = check(write(shifted, "title.cpt"), connection="MY_CONN")
    assert r["cols"] == ncol, r
    # 带标题行的单级表头：内置名 full="true" 只该 ⚠，不该判失败（表头仍只有一档）
    named_title = shifted.replace("<Style ", '<Style style_name="表头" full="true"'
                                  ' border_source="-1" ', 1)
    r = check(write(named_title, "title_named.cpt"), connection="MY_CONN")
    assert r["full_named"] == ["表头"], r

    # ---- 树形报表：好文件通过，树特有的坏法也要被抓住 ----
    tsql = ("SELECT t.a AS 订单编号, t.b AS 期末应收未收款\nFROM tbl t\n"
            "WHERE t.org_id IN (splitByString(',', '${org_id}'))\n;")
    th, tp = gen_cpt.extract_headers(tsql), gen_cpt.extract_params(tsql)
    tree = dict(dataset="组织树", source="组织层级表", key="id", view="name",
                parent="parent_id", multi=True, leaf_only=False)
    tgood = gen_cpt.build_cpt(tsql, "MY_CONN", th, tp, {"org_id": "组织"}, set(),
                              "yyyyMM", gen_cpt.DEFAULT_DATE_VALUE, set(),
                              gen_cpt.DEFAULT_STYLELIST, unit="万元",
                              trees={"org_id": tree})
    r = check(write(tgood, "tree.cpt"), connection="MY_CONN")
    assert r["params"] == ["org_id"] and r["trees"] == ["组织树"], r
    assert r["widgets"] == 3, r
    assert not r["external"], r      # 树控件指向的递归数据集就在模板里

    tree_cases = [
        ("树控件字典指向拍平表而不是递归数据集（树没有层级）",
         tgood.replace("<![CDATA[组织树]]></Name>", "<![CDATA[组织层级表]]></Name>")),
        ("树控件字典缺 kiName/viName",
         tgood.replace('<FormulaDictAttr kiName="id" viName="name"/>',
                       '<FormulaDictAttr/>')),
        ("递归数据集主键与父键指向同一列",
         tgood.replace("<parentmarkFields>\n<![CDATA[2]]>",
                       "<parentmarkFields>\n<![CDATA[0]]>")),
        ("递归数据集的源是自己（无限递归）",
         tgood.replace("<![CDATA[组织层级表]]></originalTableDataName>",
                       "<![CDATA[组织树]]></originalTableDataName>")),
        ("递归数据集缺列名声明",
         re.sub(r"<markFieldsName>\s*<!\[CDATA\[[^\]]*\]\]></markFieldsName>\s*",
                "", tgood)),
        ("树控件缺 Dictionary（下拉是空的）",
         re.sub(r"<Dictionary .*?</Dictionary>\s*", "", tgood, flags=re.S)),
        # 属性形式要连独立节点一起删才算「写成属性」：两者并存是设计器正常产物，
        # 校验实际走独立节点，那种情况不判失败
        ("allowBlank 写成 TreeAttr 的属性",
         tgood.replace("<allowBlank>\n<![CDATA[false]]></allowBlank>\n", "")
              .replace("<TreeAttr async=\"false\"",
                       "<TreeAttr allowBlank=\"false\" async=\"false\"")),
    ]
    for label, bad in tree_cases:
        try:
            check(write(bad, "badtree.cpt"), connection="MY_CONN")
        except (AssertionError, ET.ParseError):
            continue
        raise AssertionError("自检失败：「%s」这种坏法没被抓住" % label)

    # ---- 固定行报表：行标签写死、数字格按关联键过滤，数据绑定铺满连续 N 行 ----
    # 拿单级表头的好文件改造：把数据行复制成 3 行，A 列换成字面量标签，
    # 其余列换成 SummaryGrouper + 字面量过滤条件的数字格
    fx_data_row = min(int(m.group(1)) for m in re.finditer(
        r'<C c="\d+" r="(\d+)"[^>]*>\s*<O t="DSColumn">', good))
    fx_cells = re.findall(r'<C c="(\d+)" r="%d"[^>]*>(.*?)</C>' % fx_data_row,
                          good, re.S)
    fx_cols = {int(c): re.search(r'columnName="([^"]*)"', b).group(1)
               for c, b in fx_cells if 'columnName="' in b}
    FX_ROWS = [("FX_A", "年初余额"), ("FX_B", "本年新增"), ("FX_C", "本年回款")]

    def fx_metric(c, r, col, code):
        return ('<C c="%d" r="%d" s="2">\n<O t="DSColumn">\n'
                '<Attributes dsName="ds_main" columnName="%s"/>\n'
                '<Condition class="com.fr.data.condition.ListCondition">\n'
                '<JoinCondition join="0">\n'
                '<Condition class="com.fr.data.condition.CommonCondition">\n'
                '<CNUMBER>\n<![CDATA[0]]></CNUMBER>\n'
                '<CNAME>\n<![CDATA[指标编码]]></CNAME>\n'
                '<Compare op="0">\n<O>\n<![CDATA[%s]]></O>\n</Compare>\n'
                '</Condition>\n</JoinCondition>\n</Condition>\n<Complex/>\n'
                '<RG class="com.fr.report.cell.cellattr.core.group.SummaryGrouper">\n'
                '<FN>\n<![CDATA[com.fr.data.util.function.SumFunction]]></FN>\n</RG>\n'
                '<Result>\n<![CDATA[$$$]]></Result>\n<Parameters/>\n</O>\n'
                '<PrivilegeControl/>\n<Expand/>\n</C>' % (c, r, col, code))

    fx_new = []
    for i, (code, label) in enumerate(FX_ROWS):
        r = fx_data_row + i
        fx_new.append('<C c="0" r="%d" s="1">\n<O>\n<![CDATA[%s]]></O>\n'
                      '<PrivilegeControl/>\n<Expand/>\n</C>' % (r, label))
        for c, col in sorted(fx_cols.items()):
            if c == 0:
                continue
            fx_new.append(fx_metric(c, r, col, code))
    # 删掉原数据行，插入固定行；行高补到表头行数 + 固定行数
    fixed = re.sub(r'<C c="\d+" r="%d"[^>]*>.*?</C>\n?' % fx_data_row, "",
                   good, flags=re.S)
    fixed = fixed.replace("</CellElementList>",
                          "\n".join(fx_new) + "\n</CellElementList>", 1)
    fixed = re.sub(r'(<RowHeight defaultValue="(\d+)">\s*<!\[CDATA\[)([^\]]*)',
                   lambda m: m.group(1) + ",".join(
                       m.group(3).split(",")[:fx_data_row]
                       + [m.group(2)] * len(FX_ROWS)), fixed, count=1)
    r = check(write(fixed, "fixed.cpt"), connection="MY_CONN")
    assert r["cols"] == len(fx_cols), r

    fixed_cases = [
        # 改回 FunctionGrouper：行次又变成由数据决定
        ("固定行的数字格改回 FunctionGrouper",
         fixed.replace(
             '<RG class="com.fr.report.cell.cellattr.core.group.SummaryGrouper">\n'
             '<FN>\n<![CDATA[com.fr.data.util.function.SumFunction]]></FN>\n</RG>',
             '<RG class="com.fr.report.cell.cellattr.core.group.FunctionGrouper">\n'
             '<Attr divideMode="1"/>\n</RG>')),
        # 同一行过滤了两个编码：一行里混了几个指标的数
        ("固定行同一行过滤多个编码",
         fixed.replace("<![CDATA[FX_A]]>", "<![CDATA[FX_ZZ]]>", 1)),
        # 编码重复：两行取同一个值
        ("固定行的编码重复",
         fixed.replace("<![CDATA[FX_B]]>", "<![CDATA[FX_A]]>")),
        # 行标签绑数据集：会纵向扩展顶掉固定行次
        ("固定行的行标签格绑了数据集",
         fixed.replace(
             '<C c="0" r="%d" s="1">\n<O>\n<![CDATA[年初余额]]></O>' % fx_data_row,
             '<C c="0" r="%d" s="1">\n<O t="DSColumn">\n'
             '<Attributes dsName="ds_main" columnName="%s"/>'
             % (fx_data_row, fx_cols[0]), 1)),
        # 数字格带扩展方向
        ("固定行的数字格带扩展方向",
         fixed.replace("<PrivilegeControl/>\n<Expand/>\n</C>",
                       '<PrivilegeControl/>\n<Expand dir="0"/>\n</C>')),
        # 少一个数字格：某行某列空着
        ("固定行少一个数字格",
         re.sub(r'<C c="%d" r="%d"[^>]*>.*?</C>\n?' % (max(fx_cols), fx_data_row),
                "", fixed, count=1, flags=re.S)),
    ]
    for label, bad in fixed_cases:
        try:
            check(write(bad, "badfixed.cpt"), connection="MY_CONN")
        except (AssertionError, ET.ParseError):
            continue
        raise AssertionError("自检失败：「%s」这种坏法没被抓住" % label)

    print("self-test OK：好文件（含树形、固定行）通过，%d 种坏法全部拦下"
          % (len(cases) + len(tree_cases) + len(fixed_cases)))


def main():
    ap = argparse.ArgumentParser(description="帆软 .cpt 交付自检")
    ap.add_argument("paths", nargs="*", help=".cpt 文件或目录")
    ap.add_argument("-c", "--connection", help="期望的数据连接名")
    ap.add_argument("--sql-dir", help="存放 报表名_SQL.sql 的目录，用于比对内嵌 SQL")
    ap.add_argument("--exclude", default="", help="跳过的文件名，逗号分隔")
    ap.add_argument("--no-width-check", action="store_true",
                    help="列宽不足只警告不失败")
    ap.add_argument("--self-test", action="store_true", help="跑自检后退出")
    a = ap.parse_args()

    if a.self_test:
        self_test()
        return 0
    if not a.paths:
        ap.error("需要指定 .cpt 文件或目录")

    skip = {x.strip() for x in a.exclude.split(",") if x.strip()}
    files = []
    for p in a.paths:
        files.extend(sorted(glob.glob(os.path.join(p, "*.cpt"))) if os.path.isdir(p) else [p])
    files = [f for f in files if os.path.basename(f) not in skip]
    assert files, "没有要检查的 .cpt"

    failed = []
    for p in files:
        try:
            r = check(p, a.connection, a.sql_dir, strict_width=not a.no_width_check)
        except (AssertionError, ET.ParseError) as e:
            failed.append((os.path.basename(p), e))
            print("FAIL  %s" % e)
            continue
        warn = "  ⚠ 列宽偏窄: %s" % "; ".join(r["narrow"]) if r["narrow"] else ""
        # 字典指向模板外的数据集：可能是服务端公共数据集（正常），也可能是名字打错
        # （下拉是空的）。模板里无从判断，所以列出来让人确认一眼。
        if r["external"]:
            warn += "  ⚠ 字典指向模板外数据集，需确认服务端存在: %s" % "; ".join(r["external"])
        if r["missing_rp"]:
            warn += "  ⚠ 未声明报表级参数: %s" % ", ".join(r["missing_rp"])
        if r["overlap"]:
            warn += "  ⚠ 控件坐标重叠（多套参数模板则正常）: %s" % "; ".join(r["overlap"])
        if r["nowidget"]:
            warn += "  ⚠ 无控件的参数（若非钻取传入则是漏了）: %s" % ", ".join(r["nowidget"])
        # 单级表头上 full="true" 往往看不出差别，但改样式或加多级表头就会翻车
        if r["full_named"]:
            warn += "  ⚠ 样式 %s 带 full=\"true\"，帆软会用样式库定义覆盖 XML 属性；" \
                    "现在单级表头看不出，加多级表头/底色就会只居中一半，建议转匿名" \
                    % ", ".join(r["full_named"])
        print("OK    %-28s %2d列  控件%d个  参数=%s%s"
              % (r["name"], r["cols"], r["widgets"], r["params"], warn))

    print()
    if failed:
        print("%d/%d 未通过" % (len(failed), len(files)))
        return 1
    print("OK  %d/%d 全部通过" % (len(files), len(files)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
