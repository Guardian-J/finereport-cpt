# -*- coding: utf-8 -*-
"""
就地改造已有 .cpt：列宽、数字格式、样式表、参数面板，逐项可选。

为什么不直接重新生成：用户在设计器里调过的东西（合并单元格、条件属性、
图表、页面设置）重新生成会全丢。实际工作里改报表远多于新建报表，所以
这里只动被指定的那部分，其余字节不碰。

四件事各自独立，按需组合：

    --width          按表头文字长度加宽列宽，让表头一行显示完整
    --format         给数字列加帆软数字格式（千分位 / 百分比）
    --style TPL.cpt  样式表对齐到设计器保存过的模板
    --panel          用已验证的写法重建参数面板（修空白模板、必填不生效）

用法：
    python fix_cpt.py 报表.cpt --width
    python fix_cpt.py 报表.cpt --format --unit 万元
    python fix_cpt.py out/ --width --format --style 设计器产物.cpt
    python fix_cpt.py 报表.cpt --panel --labels query_month=数据月份
    python fix_cpt.py out/ --all --style 设计器产物.cpt --exclude 示例.cpt

    # 先看会改什么，不落盘
    python fix_cpt.py out/ --all --dry-run

改完跑 check_cpt.py。自检：python fix_cpt.py --self-test
"""
import argparse
import glob
import os
import re
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gen_cpt as G

STYLELIST_RE = re.compile(r"<StyleList>.*?</StyleList>", re.S)
PARAM_ATTR_RE = re.compile(r"<ReportParameterAttr>.*?</ReportParameterAttr>", re.S)
COLWIDTH_RE = re.compile(r'(<ColumnWidth defaultValue="\d+">\s*<!\[CDATA\[)(.*?)(\]\]>)', re.S)
ROWHEIGHT_RE = re.compile(r'(<RowHeight defaultValue="\d+">\s*<!\[CDATA\[)(.*?)(\]\]>)', re.S)
CDATA_NL_RE = re.compile(r"\]\]>\s*\n\s*(</\w+>)")
# 单元格开标签。cs/rs 写在 s 之前，所以中间那段属性必须单独捕获后原样写回，
# 否则合并过的表头格子（<C c="0" r="0" cs="3" rs="3" s="0">）会漏掉不被改
CELL_RE = re.compile(r'<C c="(\d+)" r="(\d+)"([^>]*?) s="(\d+)"')
# 文字单元格：表头格与手填格都是 <O> + CDATA，数据格是 <O t="DSColumn">
TEXT_CELL_RE = re.compile(
    r'<C c="(\d+)" r="(\d+)"([^>]*)>\s*<O>\s*<!\[CDATA\[(.*?)\]\]>', re.S)
# 样式一律匿名（无 style_name / full / border_source），所以派生样式只能按属性
# 认，不能按名字认：
#   数字格式样式 → 带 <Format class="com.fr.base.CoreDecimalFormat">
#   表头底色样式 → 背景色与表头样式（下标 0）不同的表头系样式
# 名字为什么不能用：full="true" 会让帆软拿样式库/主题里的定义整块覆盖 XML 上
# 写的属性，居中和底色一起失效（详见 gen_cpt.strip_style_name）。
FMT_NODE = "CoreDecimalFormat"
BG_COLOR_RE = re.compile(r'<Background name="ColorBackground">\s*<color>\s*'
                         r'<FineColor color="(-?\d+)"', re.S)


# ---------------------------------------------------------------- 读取现状
def data_row_of(cpt):
    """数据绑定行号 = 表头级数。取第一个绑定数据集列的单元格行号。

    不能写死 r=1：多级表头的数据行在 r=2 或 r=3，按 r=1 分界会把下面几行
    表头当成数据行——列宽会按跨列的分组标题去撑，样式会被降级成数据样式。
    """
    rows = [int(m.group(1)) for m in re.finditer(
        r'<C c="\d+" r="(\d+)"[^>]*>\s*<O t="DSColumn">', cpt)]
    assert rows, "未找到绑定数据集的单元格，这不像一张查询报表"
    return min(rows)


def col_aliases(cpt, data_row):
    """数据行各列绑定的数据集列名 → {列号: 列名}。

    列名就是 SQL 别名，多级表头下它带着完整层级路径和去重后缀（`指标~分组`），
    是判断列类型的唯一可靠依据——表头显示文字被合并、被向下延伸过，
    拿它判类型会把左侧的文字列当成金额列套上千分位。
    """
    out = {}
    for m in re.finditer(r'<C c="(\d+)" r="%d"[^>]*>\s*<O t="DSColumn">\s*'
                         r'<Attributes dsName="[^"]*" columnName="([^"]*)"' % data_row,
                         cpt):
        out[int(m.group(1))] = m.group(2)
    assert out, "数据行 r=%d 上没有绑定数据集的列" % data_row
    return out


def header_cells(cpt, data_row):
    """表头区所有文字格 → ({(行,列): (cs, rs, 文字)}, {(行,列): 左上角})。

    第二个映射把被合并覆盖的位置指回它所属格子的左上角：帆软对被覆盖的格
    完全不写节点，要判断某一列末级显示什么文字，只能靠这张归属表。
    """
    cells, owner = {}, {}
    for m in TEXT_CELL_RE.finditer(cpt):
        col, row, attr, text = int(m.group(1)), int(m.group(2)), m.group(3), m.group(4)
        if row >= data_row:
            continue
        csm, rsm = re.search(r'\bcs="(\d+)"', attr), re.search(r'\brs="(\d+)"', attr)
        cs = int(csm.group(1)) if csm else 1
        rs = int(rsm.group(1)) if rsm else 1
        cells[(row, col)] = (cs, rs, text)
        for i in range(row, row + rs):
            for j in range(col, col + cs):
                owner[(i, j)] = (row, col)
    assert cells, "未找到表头行（数据行 r=%d 之上没有文字格）" % data_row
    return cells, owner


def leaf_headers(cells, owner, data_row, ncols):
    """每列末级表头文字 → {列号: 文字}。列宽只需容纳末级，上级标题跨列分担"""
    out = {}
    for c in range(ncols):
        o = owner.get((data_row - 1, c))
        if o:
            out[c] = cells[o][2]
    return out


def banner_rows(cpt, data_row, ncols):
    """数据行以上哪几行是标题/说明行（大标题、「单位：万元」、公式说明）。

    判据与 check_cpt.py 同口径，命中任一条即算：
      1. 这一行没盖满所有列——真表头每列都要有标签（上层靠 rs 跨下来也算覆盖），
         贴在末尾一两列的单位行盖不满；
      2. 格子数 <= 2 且有格子跨过半张表——大标题、标题+单位同行都是这样。

    只判「跨过半张表」不够：多级表头的分组标题（如跨 18/29 列的「专业公司」）
    也跨过半张表，但它同行还有别的标题、整行盖满，所以要跟格子数、覆盖度一起看。
    """
    own, cover, wide = {}, {}, {}
    for m in re.finditer(r"<C ([^>]*)>", cpt):
        a = dict(re.findall(r'\b(c|r|cs|rs|s)="(\d+)"', m.group(1)))
        r, c = int(a.get("r", 0)), int(a["c"])
        cs, rs = int(a.get("cs", 1)), int(a.get("rs", 1))
        own[r] = own.get(r, 0) + 1
        wide[r] = max(wide.get(r, 1), cs)
        for rr in range(r, r + rs):     # 跨行合并的格子给下面几行也算覆盖
            cover.setdefault(rr, set()).update(range(c, c + cs))
    return {r for r in range(data_row)
            if len(cover.get(r, ())) < ncols
            or (own.get(r, 0) <= 2 and wide.get(r, 1) * 2 > ncols)}


def read_state(cpt, name):
    """一次读全改造要用的现状：表头级数、各列绑定列名、表头格、末级文字。

    四项改造都得先知道表头到哪一行结束——写死 r=1 会把多级表头的下半截
    当成数据行，列宽按跨列的分组标题去撑（总宽翻几倍），样式被降级。
    """
    try:
        data_row = data_row_of(cpt)
        cells, owner = header_cells(cpt, data_row)
        alias = col_aliases(cpt, data_row)
    except AssertionError as e:
        raise AssertionError("%s: %s" % (name, e))
    ncols = max(alias) + 1
    # 多级表头才按分隔符取末级：单级表头的列名里 `_` 是名字的一部分，
    # `0_6个月` 拆成 `6个月`、`合同编码_财务` 拆成 `财务` 都会改掉判类型的依据。
    #
    # 级数要按**真表头行数**算，不能用 data_row > 1：补过大标题或单位行之后，
    # 单级表头的报表 data_row 也会 > 1，于是被当成多级表头按末级判类型——
    # 实测三张明细表补完单位行后 `合同编码_财务` 被判成金额列套上了千分位。
    n_head = data_row - len(banner_rows(cpt, data_row, ncols))
    return dict(data_row=data_row, cells=cells, owner=owner, alias=alias,
                multi=n_head > 1, ncols=ncols,
                leaf=leaf_headers(cells, owner, data_row, ncols))


def type_of(state, col):
    """列的判类型依据：多级表头取末级（保留去重后缀），单级表头用整个列名"""
    alias = state["alias"].get(col, state["leaf"].get(col, ""))
    return G.type_key_of(alias) if state["multi"] else alias


def anonymize(stylelist):
    """整张样式表转匿名：去掉每个 <Style> 上的 style_name / full / border_source。

    `full="true"` 的语义是「完整套用 style_name 指定的预定义样式」，帆软会拿
    样式库/主题里的定义整块覆盖 XML 上写的属性——表现是指向命名样式的表头格
    不居中、指向匿名样式的格子居中，即「一部分表头居中、另一部分没居中」。
    自编名字（表头底色 * 之类）样式库里查不到，回落主题默认样式，底色一起丢。
    单元格靠下标 s="n" 引用样式，本来就不依赖名字，删掉是安全的。
    """
    return G.STYLE_RE.sub(
        lambda m: G.strip_style_name(
            re.match(r"<Style\b[^>]*>", m.group(0)).group(0))
        + m.group(0)[m.group(0).index(">") + 1:], stylelist)


def style_fmt(block):
    """样式块里的数字格式串，没有数字格式则 None"""
    m = re.search(r'<Format class="com\.fr\.base\.\w*%s">\s*<!\[CDATA\[(.*?)\]\]>'
                  % FMT_NODE, block, re.S)
    return m.group(1) if m else None


def style_fill(block):
    """样式块的背景色值（有符号 ARGB 整数），非纯色背景则 None。

    只看 <Background>，不能整块 search 颜色：<Border> 与 <foreground> 里
    也有 FineColor，一起匹配会把边框色当成底色。
    """
    body = block.split("<Border", 1)[0]
    m = BG_COLOR_RE.search(body)
    return m.group(1) if m else None


def derived_styles(stylelist):
    """样式表里由脚本派生出来的样式 → {下标: ('fmt', 格式串) | ('fill', 色值)}。

    表头/默认这两个基准样式不算派生：--style 会用模板的版本整块替换它们。
    底色样式认的是「背景色与表头样式不同」——底色本就是照表样给某几组表头
    单独指定的，与基准底色相同的那些格子引用样式 0 就够了，不会单独派生。
    """
    blocks = G.STYLE_RE.findall(stylelist)
    assert len(blocks) >= 2, "样式表至少要有表头与默认两个样式，实际 %d 个" % len(blocks)
    base_fill = style_fill(blocks[0])
    out = {}
    for i, b in enumerate(blocks[2:], start=2):
        fmt = style_fmt(b)
        fill = style_fill(b)
        if fmt:
            out[i] = ("fmt", fmt)
        elif fill is not None and fill != base_fill:
            out[i] = ("fill", fill)
    return out


def dataset_params(cpt):
    """从数据集 <Parameters> 读参数名，顺序即 SQL 里的出现顺序。

    以数据集为准而不是报表级：数据集参数由 SQL 占位符决定，是源头；
    报表级参数恰恰是容易缺、容易重的那一处，不能拿它当基准。
    """
    end = cpt.find("</TableDataMap>")
    assert end != -1, "未找到 TableDataMap"
    return re.findall(r'<Attributes name="(\w+)"/>', cpt[:end])


def widget_classes(cpt, params):
    """读出文件里每个参数现用的控件类名 → {参数名: 类名简称}"""
    out = {}
    for m in re.finditer(r'<InnerWidget class="com\.fr\.form\.ui\.(\w+)">\s*'
                         r'<WidgetName name="(\w+)"/>', cpt):
        if m.group(2) in params:
            out[m.group(2)] = m.group(1)
    return out


def date_params_of(cpt, params):
    """沿用文件里现有的控件类型，避免改造时把日期控件换成文本框"""
    cls = widget_classes(cpt, params)
    keep = {p for p, c in cls.items() if c == "DateEditor"}
    # 文件里没有面板（或面板已坏）时退回按名字推断
    if not cls:
        keep = {p for p in params if any(k in p.lower() for k in G.DATE_HINT)}
    return keep


def dict_widget_of(cpt, params):
    """把现有的树形/下拉控件原样读出来，重建面板时不能把它们降级成文本框。

    树控件还要连带记住它的递归数据集名——控件认的是那个名字，
    重建时指错就变成空下拉。
    """
    trees, combos = {}, {}
    for m in re.finditer(
            r'<InnerWidget class="com\.fr\.form\.ui\.(TreeComboBoxEditor|ComboBox)">'
            r'(.*?)</InnerWidget>', cpt, re.S):
        kind, body = m.group(1), m.group(2)
        nm = re.search(r'<WidgetName name="(\w+)"/>', body)
        if not nm or nm.group(1) not in params:
            continue
        ds = re.search(r'<TableDataDictAttr>\s*<TableData[^>]*>\s*<Name>\s*'
                       r'<!\[CDATA\[(.*?)\]\]>', body, re.S)
        kv = re.search(r'<FormulaDictAttr kiName="([^"]*)" viName="([^"]*)"', body)
        if not (ds and kv):
            continue
        spec = dict(dataset=ds.group(1), key=kv.group(1), view=kv.group(2))
        if kind == "TreeComboBoxEditor":
            ta = re.search(r'<TreeAttr[^>]*mutiSelect="(\w+)"[^>]*'
                           r'selectLeafOnly="(\w+)"', body)
            spec.update(source=None,      # 递归数据集已在模板里，不要重复生成
                        parent="parent_id",
                        multi=ta.group(1) == "true" if ta else True,
                        leaf_only=ta.group(2) == "true" if ta else True)
            trees[nm.group(1)] = spec
        else:
            spec["bind_first"] = "<databinding>" in body
            combos[nm.group(1)] = spec
    return trees, combos


def labels_of(cpt, params):
    """沿用现有控件的 LabelName 作为参数中文名"""
    out = {}
    for m in re.finditer(r'<WidgetName name="(\w+)"/>\s*<LabelName name="([^"]+)"/>', cpt):
        if m.group(1) in params:
            out[m.group(1)] = m.group(2)
    return out


def date_range_of(cpt, params):
    """沿用现有日期控件的可选范围，返回 (下限, 上限)。

    不沿用的话 --panel 会把用户设的「最多选到当前月」抹掉。字面量日期在
    start/end，公式在 startdatefm/enddatefm，两种都读，原样写回。
    文件里没设上限时退回 gen_cpt 的默认（封顶当前月）——与 date_params_of
    在面板缺失时退回按名字推断同一个思路。
    """
    def attr_of(attr, keys):
        # 字面量在前：writeXML 里两者都设时字面量优先，读也按同一优先级
        for k in keys:
            v = re.search(r'\b%s="([^"]*)"' % k, attr)
            if v and v.group(1):
                return v.group(1)
        return None

    lo = hi = None
    for p in params:
        m = re.search(r'<WidgetName name="%s"/>(.*?)</InnerWidget>' % re.escape(p),
                      cpt, re.S)
        d = re.search(r'<DateAttr\b([^/>]*)/>', m.group(1)) if m else None
        if not d:
            continue
        lo = lo or attr_of(d.group(1), ("start", "startdatefm"))
        hi = hi or attr_of(d.group(1), ("end", "enddatefm"))
    return lo, (hi or G.DEFAULT_DATE_MAX)


def optional_of(cpt, params):
    """沿用现有的必填设置：控件块里没有 <allowBlank> 的算可选"""
    out = set()
    for p in params:
        m = re.search(r'<WidgetName name="%s"/>(.*?)</InnerWidget>' % re.escape(p), cpt, re.S)
        if m and "<allowBlank>" not in m.group(1):
            out.add(p)
    return out


# ---------------------------------------------------------------- 四种改造
def target_widths(state, old):
    """算出各列目标宽度（像素）。与 gen_cpt.column_widths 同一套口径。

    先按末级表头文字定宽（上级标题横跨多列，宽度由整组分担），再逐个跨列
    标题检查整组够不够，不够就把差额均摊——余数给最后一列，保证总宽确实够。
    没有表头的尾部空列保持原值，不动用户可能特意留的宽度。
    """
    px = []
    for i, v in enumerate(old):
        if i not in state["leaf"]:
            px.append(int(v) // G.UNIT_PER_PX)
            continue
        # 类型基准按数据集列名判，显示宽度按末级表头文字
        px.append(max(G.TYPE_BASE_PX[G.field_type(type_of(state, i))],
                      G.header_px(state["leaf"][i]), G.MIN_COL_PX))
    for (r, c), (cs, _rs, text) in sorted(state["cells"].items()):
        if cs == 1:
            continue
        need, avail = G.header_px(text), sum(px[c:c + cs])
        if need <= avail:
            continue
        add, rest = divmod(need - avail, cs)
        for j in range(cs):
            px[c + j] += add + (rest if j == cs - 1 else 0)
    return px


def fix_width(cpt, state):
    """按表头文字长度加宽列宽，并把表头各行行高恢复成单行。

    表头不换行只能靠列宽：textStyle="1" 虽然是 SINGLELINE，但设计器保存
    时不输出该属性，用户存一次就丢。
    """
    m = COLWIDTH_RE.search(cpt)
    assert m, "未找到 ColumnWidth"
    old = [x.strip() for x in m.group(2).split(",")]
    new = [str(p * G.UNIT_PER_PX) for p in target_widths(state, old)]
    cpt = cpt[: m.start(2)] + ",".join(new) + cpt[m.end(2):]

    r = ROWHEIGHT_RE.search(cpt)
    assert r, "未找到 RowHeight"
    rows = [x.strip() for x in r.group(2).split(",")]
    # 表头有几级就恢复几行：多级表头下只改 rows[0] 会留下几行被压扁的表头
    for i in range(min(state["data_row"], len(rows))):
        rows[i] = str(G.ROW_PX * G.UNIT_PER_PX)
    cpt = cpt[: r.start(2)] + ",".join(rows) + cpt[r.end(2):]

    changed = sum(1 for a, b in zip(old, new) if a != b)
    return cpt, "列宽 %d/%d 列调整（%d 级表头）" % (changed, len(new), state["data_row"])


def fix_format(cpt, state, unit):
    """给数字列加数字格式：在样式表末尾追加格式样式，改数据行的 s= 引用。

    追加而非插入：单元格靠下标 s="n" 引用样式，插在中间会让所有引用错位。
    判类型用数据集列名而不是表头显示文字——多级表头的显示文字被合并、被
    向下延伸过，`指标~分组` 这种共用表头的列只能靠列名区分。
    """
    m = STYLELIST_RE.search(cpt)
    assert m, "未找到 StyleList"
    # 先清掉本脚本以前加过的格式样式，避免反复执行越加越多。
    # 表头底色样式（gen_cpt --head-fill 加的）必须留着：表头格正引用着它们。
    # 格式样式排在底色之前，摘掉它们会让底色的下标往前挪，所以要同时算出
    # 存活样式的新下标，把表头格的引用一起改过去——否则指定了底色的那几组
    # 表头会串成别的样式。
    derived = derived_styles(m.group(0))
    drop = {i for i, (kind, _v) in derived.items() if kind == "fmt"}
    old_blocks = G.STYLE_RE.findall(m.group(0))
    base = m.group(0)
    for i in sorted(drop, reverse=True):
        base = re.sub(re.escape(old_blocks[i]) + r"\s*", "", base, count=1)
    blocks = G.STYLE_RE.findall(base)
    assert len(blocks) >= 2, "样式表至少要有表头与默认两个样式，实际 %d 个" % len(blocks)
    shift = {}
    for i in range(len(old_blocks)):
        if i not in drop:
            shift[str(i)] = len(shift)

    cols = sorted(state["alias"])
    ordered = [state["alias"][i] for i in cols]
    new_list, col_style = G.build_stylelist(ordered, unit, base,
                                            multi=state["multi"])
    cpt = cpt[: m.start()] + new_list + cpt[m.end():]

    # 数据行按列换成格式样式；其余行只跟着存活样式的下标平移
    idx = {c: col_style[k] for k, c in enumerate(cols)}
    data_row = state["data_row"]

    def repl(mm):
        col, row, attr, cur = int(mm.group(1)), int(mm.group(2)), mm.group(3), mm.group(4)
        if row == data_row and col in idx:
            s = idx[col]
        else:
            # 摘掉的格式样式只可能被数据行引用，上面已经改过；这里兜底给 0
            s = shift.get(cur, 0)
        return '<C c="%d" r="%d"%s s="%d"' % (col, row, attr, s)

    cpt = CELL_RE.sub(repl, cpt)
    used = sorted({f for c in cols if (f := G.col_format(type_of(state, c), unit))})
    return cpt, "数字格式（%s）：%s" % (unit, "、".join(used) or "无")


def fix_style(cpt, state, tpl_stylelist, n_base):
    """样式表对齐到设计器模板，并把单元格 s= 重映射到新下标。

    模板通常只有「表头 / 默认」两个样式，而被改造的文件可能引用了更多下标，
    所以表头行统一映射到 0、数据行统一映射到 1，越界引用一并消掉。

    两类派生样式要保住，不能一起换掉（都按属性识别，样式全匿名所以没有名字）：
      - 底色样式（--head-fill 加的）：表样对某几组列指定了底色，
        替换掉整张样式表会让这些列退回基准底色，是可见的交付回退
      - 数字格式样式（--format 加的）：删掉数据行就丢了千分位/百分比
    做法是把它们从原样式表里摘出来、按模板的表头/默认样式重新派生，
    追加到模板样式表末尾，再把旧下标映射到新下标。
    """
    m = STYLELIST_RE.search(cpt)
    assert m, "未找到 StyleList"
    derived = derived_styles(m.group(0))
    # 模板可能是带 full="true" 命名样式的设计器产物，照搬过来会让样式库定义
    # 覆盖 XML 属性（表头不居中、底色丢失），所以先统统转成匿名样式
    tpl_stylelist = anonymize(tpl_stylelist)
    # 模板的表头样式也要兜底加粗居中，否则派生出来的底色样式跟着不居中
    tpl_stylelist = G.enforce_header_look(tpl_stylelist)
    tpl_blocks = G.STYLE_RE.findall(tpl_stylelist)
    assert len(tpl_blocks) >= 2, "模板样式表至少要有表头与默认两个样式"

    # 原样式表里要保留的派生样式：底色按色号重新派生，数字格式按格式串重新派生
    keep, extra = {}, []
    for i in sorted(derived):
        kind, val = derived[i]
        if kind == "fill":
            block = G.header_fill_color(tpl_blocks[0], val)
        else:
            block = G.format_style(tpl_blocks[1], val)
        keep[str(i)] = len(tpl_blocks) + len(extra)
        extra.append(block)

    new_list = tpl_stylelist
    if extra:
        i = new_list.rfind("</StyleList>")
        new_list = new_list[:i] + "\n".join(extra) + "\n" + new_list[i:]
    cpt = cpt[: m.start()] + new_list + cpt[m.end():]

    data_row = state["data_row"]

    def remap(mm):
        row, cur = int(mm.group(2)), mm.group(4)
        if cur in keep:
            s = keep[cur]
        else:
            s = 0 if row < data_row else 1
        return '<C c="%s" r="%s"%s s="%d"' % (mm.group(1), mm.group(2), mm.group(3), s)

    cpt = CELL_RE.sub(remap, cpt)
    # CDATA 结束标签贴紧，与设计器写法一致
    cpt, n = CDATA_NL_RE.subn(lambda mm: "]]>" + mm.group(1), cpt)
    return cpt, "样式表对齐模板（%d 个样式%s），CDATA 规整 %d 处" % (
        n_base, "，保留派生 %d 个" % len(extra) if extra else "", n)


def fix_panel(cpt, params, labels, date_params, optional, fmt, default,
              trees=None, combos=None, date_min=None, date_max=None):
    """整块重建 <ReportParameterAttr>。

    面板节点太细（BoundsWidget 嵌套、EMSG/allowBlank 顺序、报表级 Parameter
    不带 Parameters 包装），手工补哪一处都容易再错，整块换成生成器的版本
    最省事，也是「打开是空白模板」「必填不生效」这两个故障的修法。

    树形/下拉控件按原样保留（含它们指向的数据集），只换外层结构；
    日期控件的可选范围（如「最多选到当前月」）也一并沿用。
    """
    assert params, "数据集里没有参数，无需重建面板"
    seg = G.build_param_attr(params, labels, date_params, fmt, default, optional,
                             trees, combos, date_min, date_max)
    m = PARAM_ATTR_RE.search(cpt)
    if m:
        cpt = cpt[: m.start()] + seg + cpt[m.end():]
    else:
        # 原文件连 ReportParameterAttr 都没有：按骨架顺序插在 StyleList 之前
        s = STYLELIST_RE.search(cpt)
        assert s, "未找到 StyleList，无法确定插入位置"
        cpt = cpt[: s.start()] + seg + "\n" + cpt[s.start():]
    return cpt, "参数面板重建：%s（日期控件 %s）" % (params, sorted(date_params) or "无")


# ---------------------------------------------------------------- 主流程
def fix(path, width=False, fmt=False, style=None, panel=False,
        unit=G.DEFAULT_UNIT, labels=None, date_format=G.DEFAULT_DATE_FORMAT,
        default=G.DEFAULT_DATE_VALUE, dry_run=False):
    """按开关改造单个文件，返回 (报表名, 变更说明列表)"""
    name = os.path.basename(path)[:-4]
    with open(path, "r", encoding="utf-8", newline="") as f:
        orig = f.read()
    cpt = orig

    state = read_state(cpt, name)

    notes = []
    # 顺序有讲究：style 会把 s= 重映射成 0/1，必须在 format 之前做，
    # 否则刚设好的格式样式引用会被冲掉。
    if style:
        cpt, note = fix_style(cpt, state, style[0], style[1])
        notes.append(note)
    if width:
        cpt, note = fix_width(cpt, state)
        notes.append(note)
    if fmt:
        cpt, note = fix_format(cpt, state, unit)
        notes.append(note)
    if panel:
        params = dataset_params(cpt)
        lb = dict(labels_of(cpt, params))
        lb.update(labels or {})
        trees, combos = dict_widget_of(cpt, params)
        dmin, dmax = date_range_of(cpt, params)
        cpt, note = fix_panel(cpt, params, lb, date_params_of(cpt, params),
                              optional_of(cpt, params), date_format, default,
                              trees, combos, dmin, dmax)
        notes.append(note)

    if cpt == orig:
        return name, []
    ET.fromstring(cpt)   # 改完即验证：解析不过的文件在设计器里是空白模板
    if not dry_run:
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(cpt.replace("\r\n", "\n"))
    return name, notes


def load_style_template(path):
    """取模板的 StyleList，顺带确认它没有 textStyle（设计器不输出该属性）"""
    with open(path, "r", encoding="utf-8", newline="") as f:
        m = STYLELIST_RE.search(f.read())
    assert m, "%s 中未找到 StyleList" % path
    seg = m.group(0)
    assert "textStyle" not in seg, "%s 的样式表含 textStyle，不像设计器产物" % path
    # 按 <Style> 出现次序数，不能只数命名样式：设计器给自定义格式写的是匿名
    # 样式（无 style_name），只数命名的会漏掉它们，而 s= 是位置下标
    n = len(G.STYLE_RE.findall(seg))
    assert n >= 2, "%s 只有 %d 个样式，至少要有表头与默认" % (path, n)
    return seg, n


# ---------------------------------------------------------------- 自检
def self_test():
    import tempfile
    import check_cpt

    sql = ("SELECT t.a AS 订单编号, t.b AS 期末应收未收款, t.c AS 回款完成率\n"
           "FROM tbl t\nWHERE t.data_version LIKE concat('${query_month}', '%')\n;")
    heads, params = G.extract_headers(sql), G.extract_params(sql)

    d = tempfile.mkdtemp()

    def write(text, fn):
        p = os.path.join(d, fn)
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        return p

    # 起点：一张没有数字格式、列宽全默认 80px 的报表
    plain = G.build_cpt(sql, "MY_CONN", heads, params, {"query_month": "数据月份"},
                        {"query_month"}, "yyyyMM", G.DEFAULT_DATE_VALUE, set(),
                        G.DEFAULT_STYLELIST, with_format=False)
    plain = COLWIDTH_RE.sub(
        lambda m: m.group(1) + ",".join([str(80 * G.UNIT_PER_PX)] * 3) + m.group(3),
        plain, count=1)

    # 1. --width：窄列被加宽，且加宽后校验器认为放得下表头
    p = write(plain, "w.cpt")
    before = check_cpt.check(p, strict_width=False)
    assert before["narrow"], "起点应有放不下的表头，否则测不出效果"
    fix(p, width=True)
    assert not check_cpt.check(p)["narrow"], "--width 后仍有列放不下表头"

    # 2. --format：金额列千分位、比率列百分比，文本列不设格式
    fix(p, fmt=True, unit="万元")
    r = check_cpt.check(p)
    assert r["formats"] == ["#,##0", "0.00%"], r["formats"]
    text = open(p, encoding="utf-8").read()
    s = [int(x) for x in re.findall(r'<C c="\d+" r="1" s="(\d+)"', text)]
    assert s == [1, 2, 3], "数据行样式引用不对：%s" % s

    # 幂等：再改一次不应该越加越多样式
    fix(p, fmt=True, unit="万元")
    assert check_cpt.check(p)["styles"] == r["styles"], "重复 --format 样式数变了"

    # 3. --format 换单位口径：亿元要留两位小数
    fix(p, fmt=True, unit="亿元")
    assert check_cpt.check(p)["formats"] == ["#,##0.00", "0.00%"], "换单位后格式没跟着变"

    # 4. --style：字体/底色/边框换成模板的，但 --format 加的数字格式样式要留下
    #    （把它一起换掉等于悄悄撤销上一步的改造，数据行会丢千分位）
    tpl = write(G.build_cpt(sql, "MY_CONN", heads, params, {}, {"query_month"},
                            "yyyyMM", G.DEFAULT_DATE_VALUE, set(),
                            G.DEFAULT_STYLELIST, with_format=False), "tpl.cpt")
    before_fmt = check_cpt.check(p)["formats"]
    fix(p, style=load_style_template(tpl))
    text = open(p, encoding="utf-8").read()
    assert check_cpt.check(p)["formats"] == before_fmt, "--style 把数字格式冲掉了"
    # 文本列仍用默认样式 1，数字列指向重新派生出来的格式样式
    s1 = [int(m.group(4)) for m in CELL_RE.finditer(text) if m.group(2) == "1"]
    assert s1[0] == 1 and s1[1] > 1, "数据行样式引用不对：%s" % s1
    check_cpt.check(p)

    # 5. --panel：拆坏的面板能被修回来
    broken = plain.replace('<Widget class="%s">' % check_cpt.BOUNDS_WIDGET,
                           "<Widget>").replace("</InnerWidget>\n<BoundsAttr",
                                               "</InnerWidget>\n<!--x-->\n<BoundsAttr")
    bp = write(broken, "p.cpt")
    try:
        check_cpt.check(bp)
        raise AssertionError("坏面板本该校验失败")
    except AssertionError as e:
        assert "BoundsWidget" in str(e), e
    fix(bp, panel=True)
    # 这份起点的列宽是故意压到 80px 的，此处只关心面板，列宽不参与判定
    r = check_cpt.check(bp, strict_width=False)
    assert r["params"] == ["query_month"] and r["widgets"] == 3, r
    # 原有的中文标签与日期控件类型要被沿用，不能退化成文本框
    text = open(bp, encoding="utf-8").read()
    assert '<LabelName name="数据月份"/>' in text, "LabelName 没沿用"
    assert 'com.fr.form.ui.DateEditor' in text, "日期控件退化成了文本框"
    assert "<allowBlank>" in text, "必填校验丢了"
    # 可选范围要沿用，不能把用户设的「最多选到当前月」抹掉
    assert 'enddatefm="=TODAY()"' in text, "日期控件可选上限丢了"

    # 5b. 文件里设的是自定义范围（字面量上限 + 公式下限）时按原样沿用
    cust = re.sub(r'<DateAttr\b[^/>]*/>',
                  '<DateAttr format="yyyyMM"'
                  ' startdatefm="=MONTHDELTA(TODAY(), -12)"'
                  ' end="2026-12-31"/>', broken)
    assert cust != broken, "自检样本里没找到 DateAttr"
    cp = write(cust, "p2.cpt")
    fix(cp, panel=True)
    ctext = open(cp, encoding="utf-8").read()
    assert 'end="2026-12-31"' in ctext, "字面量上限没沿用"
    assert 'startdatefm="=MONTHDELTA(TODAY(), -12)"' in ctext, "公式下限没沿用"
    assert "enddatefm=" not in ctext, "字面量上限不该同时写成公式"

    # 6. --dry-run 不落盘
    snap = open(p, encoding="utf-8").read()
    fix(p, width=True, fmt=True, dry_run=True)
    assert open(p, encoding="utf-8").read() == snap, "--dry-run 改了文件"

    # 7. --panel 不能把树形/下拉控件降级成文本框
    tsql = ("SELECT t.a AS 订单编号, t.b AS 期末应收未收款\nFROM tbl t\n"
            "WHERE t.org_id IN (splitByString(',', '${org_id}'))\n"
            "  AND t.ym = '${year_month}'\n;")
    th, tp = G.extract_headers(tsql), G.extract_params(tsql)
    tree = dict(dataset="组织树", source="组织层级表", key="id", view="name",
                parent="parent_id", multi=True, leaf_only=False)
    combo = dict(dataset="年月表", key="ym", view="ym", bind_first=True)
    tp_cpt = G.build_cpt(tsql, "MY_CONN", th, tp, {"org_id": "组织", "year_month": "年月"},
                         set(), "yyyyMM", G.DEFAULT_DATE_VALUE, set(),
                         G.DEFAULT_STYLELIST, trees={"org_id": tree},
                         combos={"year_month": combo})
    tpp = write(tp_cpt.replace('<Widget class="%s">' % check_cpt.BOUNDS_WIDGET,
                               "<Widget>", 1), "t.cpt")
    fix(tpp, panel=True)
    text = open(tpp, encoding="utf-8").read()
    assert "com.fr.form.ui.TreeComboBoxEditor" in text, "树控件被降级了"
    assert "com.fr.form.ui.ComboBox" in text, "下拉控件被降级了"
    assert text.count("RecursionTableData") == 1, "递归数据集被重复生成"
    assert "<![CDATA[{Name:年月表,Key:ym}]]>" in text, "下拉的 databinding 丢了"
    r = check_cpt.check(tpp, connection="MY_CONN")
    assert r["params"] == ["org_id", "year_month"] and r["trees"] == ["组织树"], r

    # 8. 多级表头：三项改造都不能把 r>0 的表头行当成数据行
    msql = ("SELECT t.a AS `指标~分组`, t.b AS `指标~指标名`,\n"
            "  t.c AS `本年累计_回款额`, t.d AS `本年累计_回款率`,\n"
            "  t.e AS `下属单位_甲公司_回款额`, t.f AS `下属单位_甲公司_回款率`\n"
            "FROM tbl t\nWHERE t.ym = '${query_month}'\n;")
    mh = G.extract_headers(msql)
    mcpt = G.build_cpt(msql, "MY_CONN", mh, G.extract_params(msql),
                       {"query_month": "数据月份"}, {"query_month"}, "yyyyMM",
                       G.DEFAULT_DATE_VALUE, set(), G.DEFAULT_STYLELIST,
                       multi_header=True, unit="万元",
                       head_fills=["FFFF00=E1:F3"])
    mp = write(mcpt, "m.cpt")
    base = check_cpt.check(mp)
    assert base["cols"] == 6, base
    st = read_state(mcpt, "m")
    assert st["data_row"] == 3, "三级表头的数据行应在 r=3，实际 r=%d" % st["data_row"]
    # 「指标」只有 1 级，末级文字要沿 rs 向下延伸到 r2，不能是空
    assert st["leaf"][0] == "指标" and st["leaf"][2] == "回款额", st["leaf"]
    # 判类型走数据集列名：`指标~分组` 是文本列，剥掉后缀会被当成金额列
    assert G.col_format(type_of(st, 0), "万元") is None, "共用表头列被判成金额"
    # 单级表头不能按分隔符拆末级：`0_6个月` 是列名整体，拆了判类型的依据就变了
    flat = read_state(plain, "w")
    assert not flat["multi"] and type_of(flat, 0) == "订单编号", type_of(flat, 0)

    # 派生样式按属性认，不按名字：样式全匿名，名字根本不存在
    fills = [v for _i, (kind, v) in sorted(
        derived_styles(STYLELIST_RE.search(mcpt).group(0)).items()) if kind == "fill"]
    assert fills == [str(G.fine_color("FFFF00"))], fills

    def fill_refs(text):
        """引用底色样式的表头格坐标"""
        dv = derived_styles(STYLELIST_RE.search(text).group(0))
        want = {str(i) for i, (kind, _v) in dv.items() if kind == "fill"}
        return sorted((int(m.group(2)), int(m.group(1)))
                      for m in CELL_RE.finditer(text) if m.group(4) in want)

    before_fill = fill_refs(mcpt)
    assert before_fill, "底色样式没有被任何表头格引用"

    # --width：多级表头下总宽不该被跨列标题撑爆，且校验器认为放得下
    w_before = [int(x) for x in COLWIDTH_RE.search(mcpt).group(2).split(",")]
    fix(mp, width=True)
    mtext = open(mp, encoding="utf-8").read()
    w_after = [int(x) for x in COLWIDTH_RE.search(mtext).group(2).split(",")]
    assert sum(w_after) <= sum(w_before) * 1.2, \
        "多级表头列宽被跨列标题撑爆：%d -> %d" % (sum(w_before), sum(w_after))
    assert not check_cpt.check(mp)["narrow"], "--width 后多级表头仍有列放不下"
    # 表头三行都要是单行高，不能只恢复 rows[0]
    rows = ROWHEIGHT_RE.search(mtext).group(2).split(",")
    assert rows[:3] == [str(G.ROW_PX * G.UNIT_PER_PX)] * 3, rows[:3]

    # --format：格式只落在 r=3 的数据行，表头底色引用一个不动
    fix(mp, fmt=True, unit="万元")
    mtext = open(mp, encoding="utf-8").read()
    assert fill_refs(mtext) == before_fill, "--format 动了表头底色的引用"
    ds = [int(m.group(4)) for m in CELL_RE.finditer(mtext) if m.group(2) == "3"]
    assert ds[0] == 1 and ds[2] != 1, "数据行样式没按列区分：%s" % ds
    # 表头行不该引用数字格式样式
    check_cpt.check(mp)

    # --style：底色与数字格式样式都要按模板重新派生后保留下来
    fix(mp, style=load_style_template(tpl))
    mtext = open(mp, encoding="utf-8").read()
    mstyles = STYLELIST_RE.search(mtext).group(0)
    dv = derived_styles(mstyles)
    assert [v for _i, (k, v) in sorted(dv.items()) if k == "fill"] \
        == [str(G.fine_color("FFFF00"))], dv
    assert [v for _i, (k, v) in sorted(dv.items()) if k == "fmt"], \
        "数字格式样式被 --style 冲掉了"
    # 样式表不该出现命名样式：full="true" 会让样式库定义覆盖 XML 属性
    assert "style_name=" not in mstyles and 'full="true"' not in mstyles, mstyles[:200]
    assert fill_refs(mtext) == before_fill, "--style 后表头底色跑到别的格子上了"
    r = check_cpt.check(mp)
    assert r["cols"] == 6 and not r["narrow"], r

    # 幂等：三项连着再跑一遍不应有任何变化
    snap = open(mp, encoding="utf-8").read()
    fix(mp, width=True, fmt=True, unit="万元")
    fix(mp, style=load_style_template(tpl))
    assert open(mp, encoding="utf-8").read() == snap, "多级表头上重复改造不幂等"

    # 9. --style 用的模板是带 full="true" 命名样式的设计器产物时，要转成匿名。
    #    照搬 full="true" 会让帆软拿样式库定义整块覆盖 XML 属性，表现为
    #    「一部分表头居中、另一部分没居中」（指向命名样式的那部分不居中）
    named = re.sub(r"<Style\b", '<Style style_name="表头" full="true"'
                   ' border_source="-1"', open(tpl, encoding="utf-8").read())
    assert 'full="true"' in named, "自检样本没造出命名样式"
    ntpl = write(named, "tpl_named.cpt")
    fix(mp, style=load_style_template(ntpl))
    ntext = open(mp, encoding="utf-8").read()
    nstyles = STYLELIST_RE.search(ntext).group(0)
    assert "style_name=" not in nstyles and 'full="true"' not in nstyles, \
        "命名模板的 full=\"true\" 被照搬进来了"
    assert fill_refs(ntext) == before_fill, "转匿名后表头底色引用错位"
    check_cpt.check(mp)

    print("self-test OK：列宽/数字格式/样式对齐/面板重建四项均生效且幂等，"
          "树形与下拉控件在重建后保持原样，三级表头的表头行不被当成数据行、"
          "表头底色与数字格式样式在样式对齐后保留")


# ---------------------------------------------------------------- 入口
def main():
    ap = argparse.ArgumentParser(
        description="就地改造已有 .cpt 的列宽 / 数字格式 / 样式表 / 参数面板",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="只动指定的部分，设计器里做过的其他调整不受影响。改完跑 check_cpt.py。")
    ap.add_argument("paths", nargs="*", help=".cpt 文件或目录")
    ap.add_argument("--width", action="store_true", help="按表头文字加宽列宽")
    ap.add_argument("--format", dest="fmt", action="store_true", help="给数字列加数字格式")
    ap.add_argument("--style", metavar="TPL.cpt", help="样式表对齐到设计器产物")
    ap.add_argument("--panel", action="store_true", help="重建参数面板")
    ap.add_argument("--all", action="store_true", help="等于 --width --format --panel")
    ap.add_argument("--unit", default=G.DEFAULT_UNIT, choices=sorted(G.UNIT_FORMAT),
                    help="金额列单位口径，决定小数位，默认 %(default)s")
    ap.add_argument("--labels", default="",
                    help="参数中文名，如 query_month=数据月份（默认沿用文件里的）")
    ap.add_argument("--date-format", default=G.DEFAULT_DATE_FORMAT,
                    help="重建面板时日期控件格式，默认 %(default)s")
    ap.add_argument("--default", default=G.DEFAULT_DATE_VALUE,
                    help="重建面板时日期控件默认值，默认 %(default)s")
    ap.add_argument("--exclude", default="", help="跳过的文件名，逗号分隔")
    ap.add_argument("--dry-run", action="store_true", help="只打印会改什么，不写文件")
    ap.add_argument("--self-test", action="store_true", help="跑自检后退出")
    a = ap.parse_args()

    if a.self_test:
        self_test()
        return 0
    if not a.paths:
        ap.error("需要指定 .cpt 文件或目录")

    width, fmt, panel = a.width, a.fmt, a.panel
    if a.all:
        width = fmt = panel = True
    if not (width or fmt or panel or a.style):
        ap.error("至少要指定一项：--width / --format / --style / --panel / --all")

    style = load_style_template(a.style) if a.style else None
    labels = {}
    for pair in a.labels.split(","):
        if "=" in pair:
            k, v = pair.split("=", 1)
            labels[k.strip()] = v.strip()

    skip = {x.strip() for x in a.exclude.split(",") if x.strip()}
    if a.style:
        skip.add(os.path.basename(a.style))
    files = []
    for p in a.paths:
        files.extend(sorted(glob.glob(os.path.join(p, "*.cpt"))) if os.path.isdir(p) else [p])
    files = [f for f in files if os.path.basename(f) not in skip]
    assert files, "没有要改造的 .cpt"

    for p in files:
        name, notes = fix(p, width, fmt, style, panel, a.unit, labels,
                          a.date_format, a.default, a.dry_run)
        print("%-28s %s" % (name, "；".join(notes) if notes else "无需改动"))

    print()
    if a.dry_run:
        print("dry-run：以上改动未写入文件")
    print("接着跑：python check_cpt.py %s" % a.paths[0])
    return 0


if __name__ == "__main__":
    sys.exit(main())
