# -*- coding: utf-8 -*-
"""
从 SQL 生成帆软 FineReport .cpt 模板。

为什么要有这个脚本：帆软 .cpt 的节点结构对应其内部 Java 对象图，写错不会报
XML 语法错误，而是反序列化时抛 ClassCastException，设计器把模板静默降级成
空白 WorkBook。手写这些节点实测反复失败，所以这里把设计器实际保存出来的
骨架固化下来，只让 SQL 决定表头和参数。

用法：
    python gen_cpt.py 报表_SQL.sql -o 报表.cpt --connection MY_DB

    # 参数控件类型推断不对时显式指定
    python gen_cpt.py x.sql -o x.cpt -c MY_DB --date-params query_month \\
        --text-params order_no,customer_name

    # 金额列的单位口径（决定小数位），不想要数字格式就 --no-format
    python gen_cpt.py x.sql -o x.cpt -c MY_DB --unit 万元

    # 跟随设计器保存过的文件（以它的样式表为准）
    python gen_cpt.py x.sql -o x.cpt -c MY_DB --template 设计器产物.cpt

自检：python gen_cpt.py --self-test
"""
import argparse
import os
import re
import sys
import xml.etree.ElementTree as ET

# ---------------------------------------------------------------- 单位与布局
UNIT_PER_PX = 34290          # 帆软列宽/行高单位per像素（2743200 单位 = 80px）
ROW_PX = 21                  # 单行文字高度
CHAR_PX = 16                 # 表头中文按 16px/字估算（加粗字体留余量）
PADDING_PX = 20              # 列宽左右留白
MIN_COL_PX = 70              # 列宽下限

# 参数面板控件布局
LABEL_W, WIDGET_W, BTN_W, GAP, X0, WIDGET_Y = 100, 140, 80, 16, 10, 12
PANEL_W, PANEL_H = 960, 45

# 字段类型基准宽度（px）。文本类通常较长，比率类内容短
TYPE_BASE_PX = {"文本": 110, "比率": 80, "金额": 95, "整数": 85, "人数": 90}

# 字段类型按表头关键词识别，用于列宽基准和数字格式。判断顺序很重要：
# 「回款完成率」同时含「回款」和「率」，必须先判比率，否则会被当成金额。
RATE_KW = ("率", "占比", "比例", "系数")
PERSON_KW = ("人数", "人次")
INT_KW = ("个数", "笔数", "件数", "数量", "台数", "份数", "天数")
# 「个月」故意不列入 INT_KW：账龄分段列（`0_6个月`、`六个月以内`、`7_12个月`）
# 是落在该区间里的金额而不是月数，而真正按月计数的列极少见。放进去会让这些
# 列按整数格式显示，在原值/亿元口径下丢掉两位小数。
# 命中 INT_KW 但其实是金额的列，如「账龄_件数」这种带单位词的分段列
AMOUNT_KW = ("账龄", "余额", "金额")
TEXT_KW = ("名称", "公司", "部门", "来源", "分类", "状态", "形式", "城市", "省份",
           "编号", "日期", "口径", "是否", "组织", "客户", "编码", "业务",
           "期间", "月份", "备注", "说明", "类型", "地区", "级别", "大区", "板块",
           # 转置型报表左侧的行标签列（见 ALIAS_MARK）
           "指标名", "子项", "分组", "行次",
           # 「金额」是兜底类型，所以文字列凡是不含上面任何词的都要在这里补齐，
           # 否则明细表的文字列会被套上千分位。下面三个是实测踩到的，它们都是
           # 名称/描述字段但列别名把「名称」简写掉了（见 out/mappings.json）：
           # 签约主体名称、财政资金拨付单位名称、两域工程（值是「新建工程/在役工程」）。
           # 「两域工程」必须写全不能只写「工程」：表8 有「专业公司_工程材料_年初」
           # 这类金额列，只写「工程」会把它们判成文本而丢掉数字格式
           "主体", "拨付单位", "两域工程")

# 单位口径 → 金额列的数字格式。万元/亿元口径的数已经被 SQL 缩小过，
# 亿元还要留两位小数，不然小额数据全被抹成 0
UNIT_FORMAT = {"原值": "#,##0.00", "万元": "#,##0", "亿元": "#,##0.00"}
DEFAULT_UNIT = "原值"

# 类型 → 帆软数字格式串。文本不设格式，保持原样输出；金额看 UNIT_FORMAT
TYPE_FORMAT = {"比率": "0.00%", "整数": "#,##0", "人数": "#,##0", "文本": None}

# 参数名含这些词时默认给日期控件
DATE_HINT = ("month", "date", "day", "year", "日期", "月份", "年月")

# 树控件要显示多选后的层级路径，比日期/文本控件宽得多
TREE_W = 350

DS_NAME = "ds_main"
# 多级表头的层级分隔符：列别名写成 `归属我方_本年回款`，生成时拆成两级表头。
# 用下划线而不是点：SQL 别名里点号要加反引号，写起来别扭，下划线是现成写法
LEVEL_SEP = "_"
# 层级文字里 `~` 之后的部分只用于区分列，不显示在表头。
# 转置型报表的左侧若干列共用一个表头（如「指标」跨 3 列，数据分别是
# 分类/指标名/子项），但帆软按列名绑定数据，列名又必须唯一，
# 于是写成 `指标~分类`、`指标~指标名`、`指标~子项`：显示都是「指标」并合并成一格
ALIAS_MARK = "~"
DEFAULT_DATE_FORMAT = "yyyyMM"
DEFAULT_DATE_VALUE = "=MONTHDELTA(TODAY(), -1)"
# 日期控件可选范围上限：默认当前月。数据仓库里没有未来月份的数据，
# 让用户能选到下个月只会查出空表，不如在控件上就挡住
DEFAULT_DATE_MAX = "=TODAY()"


# ---------------------------------------------------------------- SQL 解析
def strip_comments(sql):
    """去掉 /* */ 与 -- 注释，避免注释里的 AS/${} 干扰解析"""
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    return re.sub(r"--[^\n]*", " ", sql)


def split_top_level(text, sep=","):
    """按分隔符切分，但跳过括号内与引号内的分隔符"""
    parts, depth, quote, buf = [], 0, None, []
    for ch in text:
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        elif ch == sep and depth == 0:
            parts.append("".join(buf))
            buf = []
            continue
        buf.append(ch)
    parts.append("".join(buf))
    return parts


def extract_headers(sql):
    """取最外层 SELECT 的 AS 别名，顺序即列顺序。

    只认显式 AS 别名：帆软数据集的列名要和 SQL 输出列名对得上，
    没写 AS 的表达式列名由数据库决定，不可靠，所以要求显式声明。
    """
    body = strip_comments(sql)
    # 跳过 CTE：从最后一个顶层 SELECT ... FROM 里取
    best = None
    for m in re.finditer(r"\bSELECT\b", body, re.I):
        depth = body.count("(", 0, m.start()) - body.count(")", 0, m.start())
        if depth == 0:
            best = m
    assert best, "SQL 中未找到顶层 SELECT"
    tail = body[best.end():]
    # 找配对的 FROM（跳过子查询里的 FROM）
    depth, end = 0, None
    for m in re.finditer(r"[()]|\bFROM\b", tail, re.I):
        tok = m.group(0)
        if tok == "(":
            depth += 1
        elif tok == ")":
            depth -= 1
        elif depth == 0:
            end = m.start()
            break
    assert end is not None, "SQL 顶层 SELECT 后未找到 FROM"

    heads = []
    for col in split_top_level(tail[:end]):
        m = re.search(r"\bAS\s+([`\"\[]?)([^\s,`\"\]]+)\1\s*$", col.strip(), re.I)
        if m:
            heads.append(m.group(2))
    assert heads, "未解析到任何 AS 别名，请为每个输出列显式写 AS 中文别名"
    dup = [h for h in heads if heads.count(h) > 1]
    assert not dup, "列别名重复：%s（帆软按列名绑定，重复会取错列）" % sorted(set(dup))
    return heads


def extract_params(sql):
    """取 ${xxx} 占位符，按出现顺序去重（面板控件按这个顺序排布）。

    先去注释：SQL 头部通常有大段参数说明，里面写着 ${xxx} 举例，
    那些不是真占位符，混进来会在面板上多出没用的控件。
    """
    return list(dict.fromkeys(re.findall(r"\$\{(\w+)\}", strip_comments(sql))))


# ---------------------------------------------------------------- 宽度计算
def field_type(header):
    """按表头关键词猜字段类型。比率必须第一个判，见 RATE_KW 上方的注释。"""
    if any(k in header for k in RATE_KW):
        return "比率"
    if any(k in header for k in PERSON_KW):
        return "人数"
    if any(k in header for k in INT_KW) and not any(k in header for k in AMOUNT_KW):
        return "整数"
    if any(k in header for k in TEXT_KW):
        return "文本"
    return "金额"


def col_format(header, unit):
    """列的帆软数字格式串，文本列返回 None（不设格式）。

    金额列的小数位取决于单位口径：SQL 已经除成万元的数留整数就够，
    亿元口径必须保留两位，否则小额数据全显示成 0。
    """
    t = field_type(header)
    return UNIT_FORMAT[unit] if t == "金额" else TYPE_FORMAT[t]


def header_px(header):
    """表头文字所需宽度：中文按整宽，英文/数字按半宽"""
    w = sum(CHAR_PX if ord(ch) > 127 else CHAR_PX * 0.55 for ch in header)
    return int(w) + PADDING_PX


def col_px(header):
    """列宽 = max(类型基准, 表头所需, 下限)。

    不设上限：表头一行放不下就会换行，宁可宽一点。帆软的 textStyle=SINGLELINE
    看似能禁止换行，但设计器保存时不输出该属性，靠不住。
    """
    return max(TYPE_BASE_PX[field_type(header)], header_px(header), MIN_COL_PX)


# ---------------------------------------------------------------- XML 片段
def cd(text):
    """CDATA，按设计器写法让 ]]> 紧跟结束标签"""
    return "<![CDATA[%s]]>" % text


def label_widget(param, text, x):
    return """<Widget class="com.fr.form.ui.container.WAbsoluteLayout$BoundsWidget">
<InnerWidget class="com.fr.form.ui.Label">
<WidgetName name="label_%s"/>
<WidgetAttr aspectRatioLocked="false" aspectRatioBackup="0.0" description="">
<MobileBookMark useBookMark="false" bookMarkName="" frozen="false" index="-1" oldWidgetName=""/>
<PrivilegeControl/>
</WidgetAttr>
<widgetValue>
<O>
%s</O>
</widgetValue>
<LabelAttr verticalcenter="true" textalign="2" autoline="false"/>
<FRFont name="SimSun" style="0" size="72"/>
<border style="0">
<color>
<FineColor color="-723724" hor="-1" ver="-1"/>
</color>
</border>
</InnerWidget>
<BoundsAttr x="%d" y="%d" width="%d" height="%d"/>
</Widget>
""" % (param, cd(text + "："), x, WIDGET_Y, LABEL_W, ROW_PX)


def date_attr(fmt, min_date=None, max_date=None):
    """<DateAttr>：格式 + 可选的可选范围上下限。

    属性名取自 DateEditor.writeXML（fine-report-engine-11.0.jar）：
    字面量日期写 `start`/`end`，公式写 `startdatefm`/`enddatefm`，
    两者都设时字面量优先。帆软自带示例
    `reportlets/doc/Primary/FreeReport/日期控件查询天数控制.cpt` 里就是
    `<DateAttr enddatefm="=TODAY()"/>`，据此对齐。
    """
    attr = ' format="%s"' % fmt
    for value, lit, fm in ((min_date, "start", "startdatefm"),
                           (max_date, "end", "enddatefm")):
        if value:
            attr += ' %s="%s"' % ((fm, value) if value.startswith("=") else (lit, value))
    return "<DateAttr%s/>" % attr


def date_widget(param, label, x, fmt, default, required,
                min_date=None, max_date=None):
    """日期控件。

    必填校验的 <EMSG>/<allowBlank> 是独立子节点且排在 <DateAttr> 前面——
    写成 <DateAttr allowBlank="false"/> 属性不报错但完全不生效。
    不写 returnDate 时（默认 false）控件返回格式化后的字符串，
    所以 SQL 里 '${param}' 当字符串用是对的。
    max_date 给可选范围上限，月度报表常设 `=TODAY()` 挡住未来月份。
    """
    validate = ""
    if required:
        validate = "<EMSG>\n%s</EMSG>\n<allowBlank>\n%s</allowBlank>\n" % (
            cd("%s不允许为空" % label), cd("false"))
    if default.startswith("="):
        value = ('<O t="XMLable" class="com.fr.base.Formula">\n<Attributes>\n%s</Attributes>\n</O>'
                 % cd(default))
    else:
        value = "<O>\n%s</O>" % cd(default)
    return """<Widget class="com.fr.form.ui.container.WAbsoluteLayout$BoundsWidget">
<InnerWidget class="com.fr.form.ui.DateEditor">
<WidgetName name="%s"/>
<LabelName name="%s"/>
<WidgetAttr aspectRatioLocked="false" aspectRatioBackup="0.0" description="">
<MobileBookMark useBookMark="false" bookMarkName="" frozen="false" index="-1" oldWidgetName=""/>
<PrivilegeControl/>
</WidgetAttr>
%s%s
<widgetValue>
%s
</widgetValue>
</InnerWidget>
<BoundsAttr x="%d" y="%d" width="%d" height="%d"/>
</Widget>
""" % (param, label, validate, date_attr(fmt, min_date, max_date), value,
       x, WIDGET_Y, WIDGET_W, ROW_PX)


def text_widget(param, label, x, required):
    validate = ""
    if required:
        validate = "<EMSG>\n%s</EMSG>\n<allowBlank>\n%s</allowBlank>\n" % (
            cd("%s不允许为空" % label), cd("false"))
    return """<Widget class="com.fr.form.ui.container.WAbsoluteLayout$BoundsWidget">
<InnerWidget class="com.fr.form.ui.TextEditor">
<WidgetName name="%s"/>
<LabelName name="%s"/>
<WidgetAttr aspectRatioLocked="false" aspectRatioBackup="0.0" description="">
<MobileBookMark useBookMark="false" bookMarkName="" frozen="false" index="-1" oldWidgetName=""/>
<PrivilegeControl/>
</WidgetAttr>
%s<TextAttr/>
<Reg class="com.fr.form.ui.reg.NoneReg"/>
<widgetValue>
<O>
%s</O>
</widgetValue>
<MobileScanCodeAttr scanCode="true" textInputMode="0" isSupportManual="true" isSupportScan="true" isSupportNFC="false" nfcContentType="0"/>
<MobileTextEditAttr allowOneClickClear="true"/>
</InnerWidget>
<BoundsAttr x="%d" y="%d" width="%d" height="%d"/>
</Widget>
""" % (param, label, validate, cd(""), x, WIDGET_Y, WIDGET_W, ROW_PX)


def dictionary_node(ds_name, key_col, view_col):
    """下拉/树控件的取值字典：值取 kiName 列，显示 viName 列。

    指向的是数据集**名字**（NameTableData），不是内联 SQL——数据集本身
    要么在本模板的 TableDataMap 里，要么是服务端配好的公共数据集。
    """
    return """<Dictionary class="com.fr.data.impl.TableDataDictionary">
<FormulaDictAttr kiName="%s" viName="%s"/>
<TableDataDictAttr>
<TableData class="com.fr.data.impl.NameTableData">
<Name>
%s</Name>
</TableData>
</TableDataDictAttr>
</Dictionary>""" % (key_col, view_col, cd(ds_name))


def tree_widget(param, label, x, tree, required):
    """树形下拉控件。

    值来自 RecursionTableData 递归数据集（见 recursion_dataset），控件只认
    递归后的那个数据集名。多选时回传逗号拼接的字符串，SQL 侧要先拆成数组，
    不能直接塞进 IN。
    """
    validate = ""
    if required:
        validate = "<EMSG>\n%s</EMSG>\n<allowBlank>\n%s</allowBlank>\n" % (
            cd("%s不允许为空" % label), cd("false"))
    return """<Widget class="com.fr.form.ui.container.WAbsoluteLayout$BoundsWidget">
<InnerWidget class="com.fr.form.ui.TreeComboBoxEditor">
<WidgetName name="%s"/>
<LabelName name="%s"/>
<WidgetAttr aspectRatioLocked="false" aspectRatioBackup="-1.0" description="">
<MobileBookMark useBookMark="false" bookMarkName="" frozen="false" index="-1" oldWidgetName=""/>
<PrivilegeControl/>
</WidgetAttr>
%s<CustomData>
%s</CustomData>
<TreeAttr async="false" mutiSelect="%s" selectLeafOnly="%s"/>
%s
<isLayerBuild isLayerBuild="false"/>
<isAutoBuild autoBuild="true"/>
<isPerformanceFirst performanceFirst="false"/>
<widgetValue>
<O>
%s</O>
</widgetValue>
<ReturnTypeAttr delimiter="," startSymbol="" endSymbol="" returnString="true"/>
</InnerWidget>
<BoundsAttr x="%d" y="%d" width="%d" height="%d"/>
</Widget>
""" % (param, label, validate, cd("false"),
       "true" if tree["multi"] else "false",
       "true" if tree["leaf_only"] else "false",
       dictionary_node(tree["dataset"], tree["key"], tree["view"]),
       cd(""), x, WIDGET_Y, TREE_W, ROW_PX)


def combo_widget(param, label, x, combo, required):
    """下拉框控件。与树控件共用 Dictionary 机制，区别是没有 TreeAttr。

    databinding 让默认值取数据集第一行——月份下拉常用它自动定位最新月份。
    """
    validate = ""
    if required:
        validate = "<EMSG>\n%s</EMSG>\n<allowBlank>\n%s</allowBlank>\n" % (
            cd("%s不允许为空" % label), cd("false"))
    value = ("<databinding>\n%s</databinding>"
             % cd("{Name:%s,Key:%s}" % (combo["dataset"], combo["key"]))
             if combo["bind_first"] else "<O>\n%s</O>" % cd(""))
    return """<Widget class="com.fr.form.ui.container.WAbsoluteLayout$BoundsWidget">
<InnerWidget class="com.fr.form.ui.ComboBox">
<WidgetName name="%s"/>
<LabelName name="%s"/>
<WidgetAttr aspectRatioLocked="false" aspectRatioBackup="-1.0" description="">
<MobileBookMark useBookMark="false" bookMarkName="" frozen="false" index="-1" oldWidgetName=""/>
<PrivilegeControl/>
</WidgetAttr>
%s<DirectEdit>
%s</DirectEdit>
<CustomData>
%s</CustomData>
%s
<widgetValue>
%s
</widgetValue>
</InnerWidget>
<BoundsAttr x="%d" y="%d" width="%d" height="%d"/>
</Widget>
""" % (param, label, validate, cd("false"), cd("false"),
       dictionary_node(combo["dataset"], combo["key"], combo["view"]),
       value, x, WIDGET_Y, WIDGET_W, ROW_PX)


def recursion_dataset(name, source, key="id", parent="parent_id",
                      key_idx=0, parent_idx=2):
    """递归数据集：把拍平的 (id, name, parent_id) 变成树。

    它自己不写 SQL，数据来自 originalTableDataName 指向的数据集。
    下标与列名两套都要写且必须指同一列——写不一致不报错，但树建不出来。
    """
    return """<TableData name="%s" class="com.fr.data.impl.RecursionTableData">
<Desensitizations desensitizeOpen="false"/>
<markFields>
%s</markFields>
<parentmarkFields>
%s</parentmarkFields>
<markFieldsName>
%s</markFieldsName>
<parentmarkFieldsName>
%s</parentmarkFieldsName>
<originalTableDataName>
%s</originalTableDataName>
</TableData>
""" % (name, cd(str(key_idx)), cd(str(parent_idx)),
       cd(key), cd(parent), cd(source))


def submit_widget(x):
    return """<Widget class="com.fr.form.ui.container.WAbsoluteLayout$BoundsWidget">
<InnerWidget class="com.fr.form.parameter.FormSubmitButton">
<WidgetName name="formSubmit0"/>
<WidgetAttr aspectRatioLocked="false" aspectRatioBackup="0.0" description="">
<MobileBookMark useBookMark="false" bookMarkName="" frozen="false" index="-1" oldWidgetName=""/>
<PrivilegeControl/>
</WidgetAttr>
<Text>
%s</Text>
<Hotkeys>
%s</Hotkeys>
</InnerWidget>
<BoundsAttr x="%d" y="%d" width="%d" height="%d"/>
</Widget>
""" % (cd("查询"), cd("enter"), x, WIDGET_Y, BTN_W, ROW_PX)


STYLE_RE = re.compile(r"<Style\b.*?</Style>", re.S)


def strip_style_name(open_tag):
    """把 <Style> 开标签上的 style_name / full / border_source 去掉，转成匿名样式。

    full="true" 的语义是「完整套用 style_name 指定的预定义样式」，帆软会拿样式库/
    主题里的定义整块覆盖这里写的属性，居中与底色都会失效（见 DEFAULT_STYLELIST）。
    单元格靠下标 s="n" 引用样式，本来就不依赖名字。
    """
    for attr in ("style_name", "full", "border_source"):
        open_tag = re.sub(r'\s*%s="[^"]*"' % attr, "", open_tag)
    return open_tag


def format_style(base, fmt):
    """在默认样式基础上派生一个带数字格式的样式。

    `<Format>` 必须是 `<Style>` 的第一个子节点（在 `<FRFont>` 之前），
    位置放错帆软读不到格式。
    """
    m = re.match(r"(<Style\b[^>]*>)(.*)", base, re.S)
    assert m, "样式块格式不对：%s" % base[:60]
    # 派生样式一律匿名：带 style_name + full="true" 会被样式库定义整块覆盖
    # （详见 DEFAULT_STYLELIST 的说明），格式与对齐都会失效
    open_tag = strip_style_name(m.group(1))
    return '%s\n<Format class="com.fr.base.CoreDecimalFormat">\n%s</Format>%s' % (
        open_tag, cd(fmt), m.group(2))


def fine_color(rgb):
    """`RRGGBB` → 帆软 `<FineColor color="N">` 用的有符号 32 位 ARGB 整数。

    帆软把颜色存成 Java int，不透明色的高位是 0xFF，超过 2^31 要折成负数，
    所以 `#8CDDFA` 存出来是 -7545350 这种看着莫名的负值。
    """
    v = 0xFF000000 | (int(rgb.lstrip("#"), 16) & 0xFFFFFF)
    return v - (1 << 32) if v >= (1 << 31) else v


BG_RE = re.compile(r"<Background\b(?:[^>]*/>|.*?</Background>)", re.S)


def header_fill_style(base, rgb):
    """在表头样式基础上派生一个只换底色的样式，底色写 `RRGGBB`"""
    return header_fill_color(base, fine_color(rgb))


def header_fill_color(base, color):
    """同上，但底色直接给帆软的有符号颜色值。

    只替换 `<Background>`，字体（加粗）、前景色、居中、边框全部沿用表头样式——
    底色是表样额外要求，不该顺带改掉表头的其他外观。
    `fix_cpt.py --style` 重新派生底色样式时读到的就是这个颜色值，
    不必再折回 `RRGGBB`。
    """
    m = re.match(r"(<Style\b[^>]*>)(.*)", base, re.S)
    assert m, "样式块格式不对：%s" % base[:60]
    # 底色样式也必须匿名，否则「表头底色 #RRGGBB」这个名字在样式库里查不到，
    # 帆软回落主题默认样式，底色与居中一起丢（见 strip_style_name）
    open_tag = strip_style_name(m.group(1))
    # hor/ver 必须写 -1：非负值是主题配色盘的行列索引，帆软按索引取主题色而忽略
    # color 字面值，表样指定的底色被主题整片顶掉（见「颜色不要跟随主题」一节）
    bg = ('<Background name="ColorBackground">\n<color>\n'
          '<FineColor color="%s" hor="-1" ver="-1"/>\n</color>\n</Background>' % color)
    body = m.group(2)
    # 表头样式一般已带 ColorBackground（基准底色），换掉它即可；
    # 若基准是 NullBackground/没有背景节点，则在 </Style> 前补一个
    if BG_RE.search(body):
        body = BG_RE.sub(lambda _: bg, body, count=1)
    else:
        i = body.rfind("</Style>")
        body = body[:i] + bg + "\n" + body[i:]
    return open_tag + body


def append_fill_styles(stylelist, rgbs):
    """把表头底色样式追加到样式表末尾 → (新样式表, {rgb: 样式下标})。

    必须追加在最后：单元格靠下标 `s="n"` 引用样式，插在中间会让
    已算好的表头/默认/数字格式下标整体错位。
    """
    blocks = STYLE_RE.findall(stylelist)
    assert blocks, "样式表里没有 <Style>"
    idx, extra = {}, []
    for rgb in rgbs:
        key = rgb.lstrip("#").upper()
        if key in idx:
            continue
        idx[key] = len(blocks) + len(extra)
        extra.append(header_fill_style(blocks[0], key))
    if not extra:
        return stylelist, idx
    i = stylelist.rfind("</StyleList>")
    return stylelist[:i] + "\n".join(extra) + "\n" + stylelist[i:], idx


def header_look(block):
    """给单个样式块补加粗 + 水平居中，已经是这样就原样返回（幂等）。

    只补这两项，字体名/字号/底色/边框都不动。
    垂直居中不写：设计器从不输出 `vertical_alignment`，帆软单元格本身就是
    垂直居中，写了下次保存也会丢。
    """
    fixed = block
    # 水平居中：Constants.CENTER = 0
    if "horizontal_alignment=" in fixed:
        fixed = re.sub(r'horizontal_alignment="\d+"', 'horizontal_alignment="0"',
                       fixed, count=1)
    else:
        fixed = fixed.replace("<Style", '<Style horizontal_alignment="0"', 1)
    # 加粗：FRFont style 1=BOLD（2=斜体、3=粗斜体，都算加粗，不动）
    m = re.search(r'<FRFont\b[^>]*style="(\d+)"', fixed)
    if m and m.group(1) not in ("1", "3"):
        fixed = fixed[:m.start(1)] + "1" + fixed[m.end(1):]
    elif not m:
        fixed = re.sub(r"<FRFont\b", '<FRFont style="1"', fixed, count=1)
    return fixed


def enforce_header_look(stylelist):
    """表头样式（下标 0）兜底加粗 + 水平居中（无明确要求时的默认外观）。

    表头样式可能来自 `--template` 指定的设计器产物，那边不一定加粗居中。
    只动下标 0：底色样式是从它派生的，跟着一起就有了。
    """
    blocks = STYLE_RE.findall(stylelist)
    assert blocks, "样式表里没有 <Style>"
    head = blocks[0]
    fixed = header_look(head)
    return stylelist.replace(head, fixed, 1) if fixed != head else stylelist


def build_stylelist(headers, unit, stylelist, with_format=True,
                    sep=None, multi=False):
    """返回 (样式表 XML, 每列数据行用的样式下标)。

    下标 0 是表头样式、1 是默认样式，用到的数字格式各追加一个样式。
    追加在末尾而不是插在中间，是为了不打乱已有的 0/1 下标——单元格靠
    下标 `s="n"` 引用样式，插在中间会让所有引用错位。

    multi=True 时按末级文字判类型：多级表头的列名带着上级路径，
    `资金来源_预算_小计` 整串含「来源」会被误判成文本列而丢掉数字格式，
    而决定这一列是钱还是文字的只有末级。
    """
    stylelist = enforce_header_look(stylelist)
    blocks = STYLE_RE.findall(stylelist)
    assert len(blocks) >= 2, "样式表至少要有表头与默认两个样式，实际 %d 个" % len(blocks)

    fmts, col_style = [], []
    for h in headers:
        key = type_key_of(h, sep or LEVEL_SEP) if multi else h
        fmt = col_format(key, unit) if with_format else None
        if fmt is None:
            col_style.append(1)
            continue
        if fmt not in fmts:
            fmts.append(fmt)
        col_style.append(len(blocks) + fmts.index(fmt))

    if not fmts:
        return stylelist, col_style
    extra = "\n".join(format_style(blocks[1], f) for f in fmts)
    i = stylelist.rfind("</StyleList>")
    return stylelist[:i] + extra + "\n" + stylelist[i:], col_style


def param_nodes(params):
    """参数声明节点，数据集与报表两处共用同一份写法"""
    return "".join("<Parameter>\n<Attributes name=\"%s\"/>\n<O>\n%s</O>\n</Parameter>\n"
                   % (p, cd("")) for p in params)


# 样式一律写匿名（无 style_name / full / border_source），属性直接挂在 <Style> 上。
# full="true" 的语义是「完整套用 style_name 指定的预定义样式」，帆软会拿样式库/主题里
# 的定义整块覆盖 XML 上写的属性——多级表头里指向「表头」的格子会不居中，而指向匿名
# 样式的格子居中，表现成「一部分表头居中、另一部分没居中」。自编名字（表头底色 * 等）
# 样式库里根本查不到，回落主题默认样式，居中和底色一起丢。
# 设计器对自定义格式的写法就是匿名样式，见「设计器优先」一节。
# 颜色一律 hor="-1" ver="-1"：非负的 hor/ver 是主题配色盘的行列索引，帆软按索引取
# 主题色、忽略 color 字面值，字色与底色都会被当前主题顶掉（见「颜色不要跟随主题」）。
DEFAULT_STYLELIST = """<StyleList>
<Style horizontal_alignment="0" imageLayout="1">
<FRFont name="WenQuanYi Micro Hei" style="1" size="84">
<foreground>
<FineColor color="-12159859" hor="-1" ver="-1"/>
</foreground>
</FRFont>
<Background name="ColorBackground">
<color>
<FineColor color="-853505" hor="-1" ver="-1"/>
</color>
</Background>
<Border>
<Top style="1">
<color>
<FineColor color="-2500135" hor="-1" ver="-1"/>
</color>
</Top>
<Bottom style="1">
<color>
<FineColor color="-2500135" hor="-1" ver="-1"/>
</color>
</Bottom>
<Left style="1">
<color>
<FineColor color="-2500135" hor="-1" ver="-1"/>
</color>
</Left>
<Right style="1">
<color>
<FineColor color="-2500135" hor="-1" ver="-1"/>
</color>
</Right>
</Border>
</Style>
<Style imageLayout="1">
<FRFont name="WenQuanYi Micro Hei" style="0" size="72"/>
<Background name="NullBackground"/>
<Border/>
</Style>
</StyleList>"""


def strip_alias(text):
    """去掉层级文字里的去重后缀。`指标~分类` → `指标`（见 ALIAS_MARK）"""
    return text.split(ALIAS_MARK, 1)[0]


def split_levels(header, sep=LEVEL_SEP):
    """列名 → 层级列表（已去掉去重后缀）。

    `归属我方_本年回款` → ['归属我方', '本年回款']
    `指标~分类`         → ['指标']
    """
    return [strip_alias(p) for p in header.split(sep) if p] or [strip_alias(header)]


def leaf_of(header, sep=LEVEL_SEP):
    """列名的末级显示文字，多级表头下列宽只需容纳它"""
    return split_levels(header, sep)[-1]


def type_key_of(header, sep=LEVEL_SEP):
    """判类型用的末级文字，保留去重后缀。

    与 leaf_of 的区别只在共用表头的列上：`指标~分类` 显示是「指标」，
    但决定它是文字还是金额的是后缀「分类」——去重后缀正是为区分这些列而写的，
    剥掉再判会把左侧的文字列当成金额列套上数字格式。
    """
    parts = [p for p in header.split(sep) if p]
    return parts[-1] if parts else header


def header_depth(headers, sep=LEVEL_SEP):
    """表头级数 = 列名里最深的层级数"""
    return max(len(split_levels(h, sep)) for h in headers)


def header_matrix(headers, sep=LEVEL_SEP):
    """列名按分隔符拆成多级表头矩阵 → (行数, {(行,列): 文字})。

    末级不足的列向下补空：`板块` 只有 1 级而邻列有 3 级时，`板块` 要跨满
    3 行（靠 rs 合并），而不是只占第一行留下两个空格子。
    这里先摊平成矩阵，合并交给 merge_spans 算。
    """
    cols = [split_levels(h, sep) for h in headers]
    depth = max(len(c) for c in cols)
    grid = {}
    for i, parts in enumerate(cols):
        for r in range(depth):
            # 层数不足的列：末级文字向下延伸，后面会被 rs 合并成一格
            grid[(r, i)] = parts[r] if r < len(parts) else parts[-1]
    return depth, grid


def merge_spans(depth, grid, ncols):
    """把表头矩阵里相邻的同文字格子合并 → {(行,列): (cs, rs)}，被覆盖的格不收录。

    合并规则按帆软写法：cs/rs 含自身，被覆盖的格子完全不写节点。
    横向优先：同一行里连续同名且「父级也同名」才合并——否则两个不同分组下
    的同名子列（如 外部账龄.1年内 与 内部账龄.1年内）会被错误连成一片。
    纵向随后：本列在下一行文字相同（层数不足向下延伸的情形）才合并。
    """
    spans, covered = {}, set()
    for r in range(depth):
        c = 0
        while c < ncols:
            if (r, c) in covered:
                c += 1
                continue
            # 横向：父级路径相同且本级文字相同
            cs = 1
            while c + cs < ncols and (r, c + cs) not in covered \
                    and grid[(r, c + cs)] == grid[(r, c)] \
                    and all(grid[(k, c + cs)] == grid[(k, c)] for k in range(r)):
                cs += 1
            # 纵向：本级文字向下重复（该列层数不足，末级延伸下来的）
            rs = 1
            while r + rs < depth and all(
                    grid[(r + rs, c + j)] == grid[(r, c + j)] for j in range(cs)):
                rs += 1
            spans[(r, c)] = (cs, rs)
            for i in range(r, r + rs):
                for j in range(c, c + cs):
                    if (i, j) != (r, c):
                        covered.add((i, j))
            c += cs
    return spans


def build_cells(headers, col_style, sep=LEVEL_SEP, multi=False, head_style=None):
    """表头 + 数据行绑定。数据行紧跟在最后一级表头之下，纵向扩展。

    multi=False 时是传统两行报表（表头 r0、数据 r1）。multi=True 时按列名里的
    分隔符拆出多级表头，相邻同名格子合并（cs/rs 含自身，被覆盖的格不写节点），
    数据行落在 r=depth。

    数据行的样式按列取 col_style——数字列要带格式，文本列用默认样式。
    head_style 是 {(行, 列): 样式下标}，给表样指定了底色的表头格用；
    没登记的格子用样式 0（表头基准样式）。
    """
    head_style = head_style or {}
    out = []
    if multi:
        depth, grid = header_matrix(headers, sep)
        spans = merge_spans(depth, grid, len(headers))
        # 单元格必须按 r 后 c 的行主序排列，设计器就是这么保存的
        for (r, c) in sorted(spans):
            cs, rs = spans[(r, c)]
            attr = ' cs="%d"' % cs if cs > 1 else ""
            attr += ' rs="%d"' % rs if rs > 1 else ""
            out.append('<C c="%d" r="%d"%s s="%d">\n<O>\n%s</O>\n<PrivilegeControl/>\n'
                       '<Expand>\n<cellSortAttr/>\n</Expand>\n</C>\n'
                       % (c, r, attr, head_style.get((r, c), 0), cd(grid[(r, c)])))
    else:
        depth = 1
        for i, h in enumerate(headers):
            out.append('<C c="%d" r="0" s="%d">\n<O>\n%s</O>\n<PrivilegeControl/>\n'
                       '<Expand>\n<cellSortAttr/>\n</Expand>\n</C>\n'
                       % (i, head_style.get((0, i), 0), cd(h)))
    for i, h in enumerate(headers):
        out.append(
            '<C c="%d" r="%d" s="%d">\n<O t="DSColumn">\n'
            '<Attributes dsName="%s" columnName="%s"/>\n'
            '<Condition class="com.fr.data.condition.ListCondition"/>\n<Complex/>\n'
            '<RG class="com.fr.report.cell.cellattr.core.group.FunctionGrouper">\n'
            '<Attr divideMode="1"/>\n</RG>\n<Result>\n%s</Result>\n<Parameters/>\n'
            '<cellSortAttr>\n<sortExpressions/>\n</cellSortAttr>\n</O>\n'
            '<PrivilegeControl/>\n<Expand dir="0">\n<cellSortAttr/>\n</Expand>\n</C>\n'
            % (i, depth, col_style[i], DS_NAME, h, cd("$$$")))
    return "".join(out)


def build_panel(params, labels, date_params, fmt, default, optional,
                trees=None, combos=None, date_min=None, date_max=None):
    """参数面板：每个参数一个标签 + 一个输入控件，末尾一个查询按钮。

    所有控件都必须包在 WAbsoluteLayout$BoundsWidget 里，真实控件放 <InnerWidget>。
    WParameterLayout 继承 WAbsoluteLayout，会把每个 Widget 子节点强转成
    BoundsWidget，直接挂真实控件会抛 ClassCastException，模板降级为空白。
    """
    trees, combos = trees or {}, combos or {}
    blocks, x = [], X0
    for p in params:
        label = labels.get(p, p)
        blocks.append(label_widget(p, label, x))
        x += LABEL_W
        # 树控件优先：它比其他控件宽，x 推进的步长也不一样
        if p in trees:
            blocks.append(tree_widget(p, label, x, trees[p], p not in optional))
            x += TREE_W + GAP
            continue
        if p in combos:
            blocks.append(combo_widget(p, label, x, combos[p], p not in optional))
        elif p in date_params:
            blocks.append(date_widget(p, label, x, fmt, default, p not in optional,
                                      date_min, date_max))
        else:
            blocks.append(text_widget(p, label, x, p not in optional))
        x += WIDGET_W + GAP
    blocks.append(submit_widget(x))
    mobile = "".join('<Widget widgetName="%s"/>\n' % p for p in params + ["formSubmit0"])
    return "".join(blocks), mobile, max(x + BTN_W + X0, PANEL_W)


def build_param_attr(params, labels, date_params, fmt, default, optional,
                     trees=None, combos=None, date_min=None, date_max=None):
    """整个 <ReportParameterAttr>：参数面板 + 报表级参数节点。

    单独成函数是为了让 fix_cpt.py 能原地重建已有报表的参数面板——
    面板节点太细，手工补远不如整块换成这里验证过的版本。
    """
    widgets, mobile, panel_w = build_panel(
        params, labels, date_params, fmt, default, optional, trees, combos,
        date_min, date_max)
    return """<ReportParameterAttr>
<Attributes showWindow="true" delayPlaying="true" windowPosition="1" align="0" useParamsTemplate="true" currentIndex="0"/>
<PWTitle>
%(title)s</PWTitle>
<ParameterUI class="com.fr.form.main.parameter.FormParameterUI">
<Parameters/>
<Layout class="com.fr.form.ui.container.WParameterLayout">
<WidgetName name="para"/>
<WidgetAttr aspectRatioLocked="false" aspectRatioBackup="0.0" description="">
<MobileBookMark useBookMark="false" bookMarkName="" frozen="false" index="-1" oldWidgetName=""/>
<PrivilegeControl/>
</WidgetAttr>
<FollowingTheme borderStyle="false"/>
<Margin top="0" left="0" bottom="0" right="0"/>
<Border>
<border style="0" borderRadius="0" type="0" borderStyle="0">
<color>
<FineColor color="-723724" hor="-1" ver="-1"/>
</color>
</border>
<WidgetTitle>
<O>
%(newtitle)s</O>
<FRFont name="SimSun" style="0" size="72"/>
<Position pos="0"/>
</WidgetTitle>
<Alpha alpha="1.0"/>
</Border>
<Background name="ColorBackground">
<color>
<FineColor color="-526086" hor="-1" ver="-1"/>
</color>
</Background>
<LCAttr vgap="0" hgap="0" compInterval="0"/>
%(widgets)s<ShowBookmarks showBookmarks="false"/>
<Sorted sorted="false"/>
<MobileWidgetList>
%(mobile)s</MobileWidgetList>
<FrozenWidgets/>
<MobileBookMarkStyle class="com.fr.form.ui.mobile.impl.DefaultMobileBookMarkStyle"/>
<Display display="true"/>
<DelayDisplayContent delay="true"/>
<UseParamsTemplate use="true"/>
<paramFireStopEdit fireEvent="false"/>
<Position position="0"/>
<Design_Width design_width="%(panel_w)d"/>
<NameTagModified/>
<WidgetNameTagMap/>
<ParamAttr class="com.fr.report.mobile.DefaultMobileParamStyle"/>
<ParamStyle class="com.fr.form.ui.mobile.impl.DefaultMobileParameterStyle"/>
<FollowingTheme background="true"/>
</Layout>
<DesignAttr width="%(panel_w)d" height="%(panel_h)d"/>
</ParameterUI>
%(pnodes)s</ReportParameterAttr>""" % dict(
        title=cd("查询条件"), newtitle=cd("新建标题"), widgets=widgets,
        mobile=mobile, panel_w=panel_w, panel_h=PANEL_H,
        pnodes=param_nodes(params))


def column_widths(headers, sep=LEVEL_SEP, multi=False):
    """每列像素宽。多级表头下先按末级文字定宽，再补上级标题放不下的差额。

    末级定宽是因为上级标题横跨多列，宽度由整组分担；但只跨 1~2 列的长标题
    （如「1月-本月变动」跨 2 列）整组仍可能装不下，这时把差额按列均摊，
    否则表头换行——帆软的 textStyle=SINGLELINE 设计器保存时不输出，靠不住。
    """
    if not multi:
        return [col_px(h) for h in headers]
    # 类型基准按 type_key_of（含去重后缀，语义在那），显示宽度按末级文字
    widths = [max(TYPE_BASE_PX[field_type(type_key_of(h, sep))],
                  header_px(leaf_of(h, sep)), MIN_COL_PX) for h in headers]
    depth, grid = header_matrix(headers, sep)
    for (r, c), (cs, _rs) in sorted(merge_spans(depth, grid, len(headers)).items()):
        need = header_px(grid[(r, c)])
        avail = sum(widths[c:c + cs])
        if need <= avail:
            continue
        # 均摊差额，除不尽的余数给最后一列，保证总宽确实够
        add, rest = divmod(need - avail, cs)
        for j in range(cs):
            widths[c + j] += add + (rest if j == cs - 1 else 0)
    return widths


def col_letters(label):
    """Excel 列字母 → 0 基列号。`A` → 0、`AB` → 27"""
    n = 0
    for ch in label.upper():
        assert "A" <= ch <= "Z", "列号只能是字母：%s" % label
        n = n * 26 + ord(ch) - 64
    return n - 1


def parse_fill_spec(specs, depth, ncols):
    """解析 --head-fill 规格串 → (有序 rgb 列表, {rgb: [(行, 列), ...]})。

    规格：`RRGGBB=A1,C1:F2` —— 冒号是矩形区域，逗号分隔多处。
    行列号按表头矩阵本身从 1 计数（A1 = 表头第一行第一列），
    不跟 Excel 表样的绝对行号，免得表样起始行一变全要重写。
    """
    order, cells = [], {}
    for spec in specs:
        assert "=" in spec, "底色规格缺少 =：%s" % spec
        rgb, areas = spec.split("=", 1)
        rgb = rgb.strip().lstrip("#").upper()
        assert re.fullmatch(r"[0-9A-F]{6}", rgb), "颜色应为 6 位十六进制：%s" % rgb
        if rgb not in cells:
            order.append(rgb)
            cells[rgb] = []
        for area in areas.split(","):
            area = area.strip()
            if not area:
                continue
            ends = []
            for ref in area.split(":"):
                m = re.fullmatch(r"([A-Za-z]+)(\d+)", ref.strip())
                assert m, "单元格写法应形如 A1：%s" % ref
                ends.append((int(m.group(2)) - 1, col_letters(m.group(1))))
            (r1, c1), (r2, c2) = ends[0], ends[-1]
            for r in range(min(r1, r2), max(r1, r2) + 1):
                for c in range(min(c1, c2), max(c1, c2) + 1):
                    assert r < depth, "底色 %s 指到第 %d 行，表头只有 %d 行" % (
                        rgb, r + 1, depth)
                    assert c < ncols, "底色 %s 指到第 %d 列，报表只有 %d 列" % (
                        rgb, c + 1, ncols)
                    cells[rgb].append((r, c))
    return order, cells


def span_owner(headers, sep, multi):
    """{(行, 列): 该格所属合并区域的左上格}。

    被 cs/rs 覆盖的格子不写节点，样式只能挂在左上格上。有了这张表，
    底色规格就可以照表样整片刷（`8CDDFA=F1:G2`），不必先算哪些格被覆盖。
    """
    if multi:
        depth, grid = header_matrix(headers, sep)
        spans = merge_spans(depth, grid, len(headers))
    else:
        depth = 1
        spans = {(0, i): (1, 1) for i in range(len(headers))}
    owner = {}
    for (r, c), (cs, rs) in spans.items():
        for i in range(r, r + rs):
            for j in range(c, c + cs):
                owner[(i, j)] = (r, c)
    return depth, owner


def head_style_map(headers, sep, multi, fill_specs, stylelist):
    """底色规格 → (追加了底色样式的样式表, {(行, 列): 样式下标})。

    规格里的格子先归到所属合并区域的左上格再登记：整片刷过去，
    落在覆盖格上的部分自动并到左上格，不用手工避开合并区。
    同一格被两个色号指到会报错——那说明表样读错了，静默取后者会掩盖问题。
    """
    if not fill_specs:
        return stylelist, {}
    depth, owner = span_owner(headers, sep, multi)
    order, cells = parse_fill_spec(fill_specs, depth, len(headers))
    stylelist, idx = append_fill_styles(stylelist, order)
    out, src = {}, {}
    for rgb in order:
        for rc in cells[rgb]:
            top = owner[rc]
            assert src.get(top, rgb) == rgb, \
                "r%d c%d 被两个底色指到：%s 与 %s" % (
                    top[0] + 1, top[1] + 1, src[top], rgb)
            src[top] = rgb
            out[top] = idx[rgb]
    return stylelist, out


def build_cpt(sql, connection, headers, params, labels, date_params,
              fmt, default, optional, stylelist,
              unit=DEFAULT_UNIT, with_format=True, trees=None, combos=None,
              multi_header=False, sep=LEVEL_SEP, head_fills=None,
              date_min=None, date_max=DEFAULT_DATE_MAX):
    assert "]]>" not in sql, "SQL 含 ]]> 会截断 CDATA，请改写 SQL"
    stylelist, col_style = build_stylelist(headers, unit, stylelist, with_format,
                                           sep, multi_header)
    # 底色样式追加在数字格式样式之后，仍是「只追加不插入」，下标不会错位
    stylelist, head_style = head_style_map(headers, sep, multi_header,
                                           head_fills, stylelist)
    widths = ",".join(str(w * UNIT_PER_PX)
                      for w in column_widths(headers, sep, multi_header))
    # 行高：每级表头一行 + 数据行，多给几行默认高度，设计器里加行时不用重设
    depth = header_depth(headers, sep) if multi_header else 1
    heights = ",".join([str(ROW_PX * UNIT_PER_PX)] * (depth + 1 + 9))
    param_attr = build_param_attr(params, labels, date_params, fmt, default,
                                  optional, trees, combos, date_min, date_max)
    # 树控件的递归数据集：拍平的层级表由服务端/另一数据集提供，
    # 这里只声明「主键列 + 父键列」，控件认的是递归后的这个名字
    extra_ds = "".join(
        recursion_dataset(t["dataset"], t["source"], t["key"], t["parent"])
        for t in (trees or {}).values() if t.get("source"))
    # 数据集参数与报表级参数写法一样，但数据集那边要包在 <Parameters> 里
    pnodes = param_nodes(params)

    return """<?xml version="1.0" encoding="UTF-8"?>
<WorkBook xmlVersion="20211223" releaseVersion="11.5.0">
<TableDataMap>
<TableData name="%(ds)s" class="com.fr.data.impl.DBTableData">
<Desensitizations desensitizeOpen="false"/>
<Parameters>
%(pnodes)s</Parameters>
<Attributes maxMemRowCount="-1"/>
<Connection class="com.fr.data.impl.NameDatabaseConnection">
<DatabaseName>
%(conn)s</DatabaseName>
</Connection>
<Query>
%(sql)s</Query>
<PageQuery>
%(empty)s</PageQuery>
</TableData>
%(extra_ds)s</TableDataMap>
<Report class="com.fr.report.worksheet.WorkSheet" name="sheet1">
<ReportPageAttr>
<HR/>
<FR/>
<HC/>
<FC/>
<USE REPEAT="false" PAGE="false" WRITE="false"/>
</ReportPageAttr>
<ColumnPrivilegeControl/>
<RowPrivilegeControl/>
<RowHeight defaultValue="723900">
%(heights)s</RowHeight>
<ColumnWidth defaultValue="2743200">
%(widths)s</ColumnWidth>
<CellElementList>
%(cells)s</CellElementList>
<ReportAttrSet>
<ReportSettings headerHeight="0" footerHeight="0">
<PaperSetting/>
<FollowingTheme background="true"/>
<Background name="ColorBackground">
<color>
<FineColor color="-1" hor="-1" ver="-1"/>
</color>
</Background>
</ReportSettings>
</ReportAttrSet>
<PrivilegeControl/>
</Report>
%(param_attr)s
%(stylelist)s
<DesensitizationList/>
<DesignerVersion DesignerVersion="LAA"/>
<PreviewType PreviewType="0"/>
<StrongestControlAttr class="com.fr.widgettheme.control.attr.WidgetDisplayEnhanceMarkAttr">
<StrongestControlAttr widgetEnhance="false"/>
</StrongestControlAttr>
<StrategyConfigsAttr class="com.fr.esd.core.strategy.persistence.StrategyConfigsAttr">
<StrategyConfigs>
<StrategyConfig dsName="%(ds)s" enabled="false" useGlobal="true" shouldMonitor="true" shouldEvolve="false" scheduleBySchema="false" timeToLive="1500000" timeToIdle="86400000" updateInterval="1500000" terminalTime="" updateSchema="0 0 8 * * ? *" activeInitiation="false"/>
</StrategyConfigs>
</StrategyConfigsAttr>
<ForkIdAttrMark class="com.fr.base.iofile.attr.ForkIdAttrMark">
<ForkIdAttrMark forkId="00000000-0000-0000-0000-000000000000"/>
</ForkIdAttrMark>
<TemplateIdAttMark class="com.fr.base.iofile.attr.TemplateIdAttrMark">
<TemplateIdAttMark TemplateId="00000000-0000-0000-0000-000000000000"/>
</TemplateIdAttMark>
</WorkBook>
""" % dict(ds=DS_NAME, pnodes=pnodes, conn=cd(connection), sql=cd(sql),
           empty=cd(""), heights=cd(heights), widths=cd(widths),
           cells=build_cells(headers, col_style, sep, multi_header, head_style),
           extra_ds=extra_ds,
           param_attr=param_attr, stylelist=stylelist)


# ---------------------------------------------------------------- 控件规格解析
def parse_widget_spec(spec, is_tree):
    """解析 --tree-param / --combo-param 的规格串。

    树：  参数名=树数据集[:源数据集][,key=id][,view=name][,multi=true][,leaf=true]
    下拉：参数名=数据集[,key=列][,view=列][,bind-first=true]

    树的「源数据集」是拍平成 (id, name, parent_id) 的那张表；写了就在本模板里
    生成一个 RecursionTableData 把它递归成树，不写则认为树数据集已在服务端配好。
    """
    assert "=" in spec, "规格串缺少 =：%s" % spec
    param, rest = spec.split("=", 1)
    parts = [x.strip() for x in rest.split(",") if x.strip()]
    assert parts, "%s: 没有指定数据集" % param

    ds, source = parts[0], None
    if ":" in ds:
        assert is_tree, "%s: 只有树参数支持 数据集:源数据集 写法" % param
        ds, source = ds.split(":", 1)
    assert ds, "%s: 数据集名为空" % param

    opts = {}
    for kv in parts[1:]:
        assert "=" in kv, "%s: 选项要写成 key=value，实际 %s" % (param, kv)
        k, v = kv.split("=", 1)
        opts[k.strip().replace("-", "_")] = v.strip()

    def flag(key, dft):
        return opts.get(key, str(dft)).lower() in ("true", "1", "yes")

    out = dict(dataset=ds.strip(), key=opts.get("key", "id"),
               view=opts.get("view", "name"))
    if is_tree:
        out.update(source=(source or "").strip() or None,
                   parent=opts.get("parent", "parent_id"),
                   multi=flag("multi", True), leaf_only=flag("leaf", True))
    else:
        out.update(bind_first=flag("bind_first", False))
    bad = set(opts) - ({"key", "view", "parent", "multi", "leaf"} if is_tree
                       else {"key", "view", "bind_first"})
    assert not bad, "%s: 不认识的选项 %s" % (param, sorted(bad))
    return param.strip(), out


# ---------------------------------------------------------------- 自检
def self_test():
    sql = """-- 注释里的 AS 别名 与 ${fake} 不该被解析
SELECT
    t.order_no         AS 订单编号,
    m.dept_name        AS 所属部门名称,
    round(t.amt / 10000)        AS 本年累计销售收入,
    if(t.b > 0, t.a / t.b, 0)   AS 回款完成率
FROM tbl t
LEFT JOIN dim m ON t.no = m.no
    AND m.data_version = (SELECT max(data_version) FROM dim
                          WHERE data_version <= '${query_month}')
WHERE t.data_version LIKE concat('${query_month}', '%')
    AND (t.order_no LIKE '%${order_no}%' OR '${order_no}' = '')
;"""
    heads = extract_headers(sql)
    assert heads == ["订单编号", "所属部门名称", "本年累计销售收入", "回款完成率"], heads
    params = extract_params(sql)
    assert params == ["query_month", "order_no"], params

    # 注释里的占位符不该混进来，子查询里的 FROM 不该被当成顶层 FROM
    assert "fake" not in params, "注释中的 ${} 被误解析"
    # 长表头必须比短表头宽，且能放下自身文字
    assert col_px("本年累计销售收入") > col_px("是否新增"), "长表头未变宽"
    for h in heads:
        assert col_px(h) >= header_px(h), "%s: 列宽放不下表头" % h
    # 类型识别：比率优先于金额，人数/整数不能被当成金额
    assert field_type("回款完成率") == "比率", "含「率」应判为比率"
    assert field_type("期末应收款") == "金额"
    assert field_type("在册人数") == "人数" and field_type("订单笔数") == "整数"
    # 账龄分段列是区间内的金额，不是月数：判成整数会在亿元口径下丢掉两位小数
    for h in ("0_6个月", "7_12个月", "六个月以内", "账龄_1年以上"):
        assert field_type(h) == "金额", "%s: 账龄分段应判为金额" % h
        assert col_format(h, "亿元") == "#,##0.00", "%s: 亿元口径丢了小数位" % h
    # 数字格式随单位口径变化，文本列不设格式
    assert col_format("期末应收款", "万元") == "#,##0"
    assert col_format("期末应收款", "亿元") == "#,##0.00"
    assert col_format("回款完成率", "万元") == "0.00%"
    assert col_format("所属部门名称", "万元") is None

    cpt = build_cpt(sql, "TEST_CONN", heads, params,
                    {"query_month": "数据月份", "order_no": "订单编号"},
                    {"query_month"}, DEFAULT_DATE_FORMAT, DEFAULT_DATE_VALUE, set(),
                    DEFAULT_STYLELIST, unit="万元")
    root = ET.fromstring(cpt)   # 解析失败说明会降级成空白模板

    # 参数三方一致：SQL 占位符 == 数据集参数 == 报表参数，且不重复
    ds = cpt[: cpt.find("</TableDataMap>")]
    rp = cpt[cpt.find("</ParameterUI>"): cpt.find("</ReportParameterAttr>")]
    ds_p = re.findall(r'<Attributes name="(\w+)"/>', ds)
    rp_p = re.findall(r'<Attributes name="(\w+)"/>', rp)
    assert ds_p == rp_p == params, "参数不一致 数据集=%s 报表=%s SQL=%s" % (ds_p, rp_p, params)

    # 控件嵌套：Layout 下每个 Widget 都必须是 BoundsWidget 且带 InnerWidget
    layout = next(e for e in root.iter("Layout")
                  if e.get("class", "").endswith("WParameterLayout"))
    ws = layout.findall("Widget")
    assert len(ws) == 5, "2 参数应有 2标签+2控件+1按钮 = 5 个控件，实际 %d" % len(ws)
    for w in ws:
        assert w.get("class").endswith("WAbsoluteLayout$BoundsWidget"), w.get("class")
        assert w.find("InnerWidget") is not None and w.find("BoundsAttr") is not None

    # 必填校验必须是独立子节点（写成属性不报错但不生效）
    de = next(e for e in root.iter("InnerWidget")
              if e.get("class") == "com.fr.form.ui.DateEditor")
    ab = de.find("allowBlank")
    assert ab is not None and ab.text.strip() == "false", "allowBlank 节点缺失"
    assert de.find("DateAttr").get("format") == "yyyyMM"
    assert "MONTHDELTA" in de.find("widgetValue/O/Attributes").text

    # 可选范围：默认封顶当前月，公式走 *datefm、字面量走 start/end
    assert de.find("DateAttr").get("enddatefm") == "=TODAY()", \
        "日期控件默认应封顶当前月"
    assert de.find("DateAttr").get("end") is None, "公式不该写成字面量属性"
    assert date_attr("yyyyMM") == '<DateAttr format="yyyyMM"/>'
    assert date_attr("yyyyMM", "2026-01-01", "2026-12-31") == \
        '<DateAttr format="yyyyMM" start="2026-01-01" end="2026-12-31"/>'
    assert date_attr("yyyyMM", "=MONTHDELTA(TODAY(), -12)", "=TODAY()") == \
        '<DateAttr format="yyyyMM" startdatefm="=MONTHDELTA(TODAY(), -12)"' \
        ' enddatefm="=TODAY()"/>'
    # 空串取消限制，不能落成 end=""
    nolimit = build_cpt(sql, "TEST_CONN", heads, params, {}, {"query_month"},
                        DEFAULT_DATE_FORMAT, DEFAULT_DATE_VALUE, set(),
                        DEFAULT_STYLELIST, date_max="")
    assert '<DateAttr format="yyyyMM"/>' in nolimit, "--date-max 空串应取消限制"

    # 控件不重叠：按 x 排序后，前一个的右边界不超过后一个的左边界
    bounds = sorted((int(w.find("BoundsAttr").get("x")),
                     int(w.find("BoundsAttr").get("width"))) for w in ws)
    for (x1, w1), (x2, _) in zip(bounds, bounds[1:]):
        assert x1 + w1 <= x2, "控件重叠：x=%d w=%d 压到 x=%d" % (x1, w1, x2)

    # 列数与表头数一致
    widths = re.search(r'<ColumnWidth[^>]*>\s*<!\[CDATA\[(.*?)\]\]>', cpt, re.S)
    assert len(widths.group(1).split(",")) == len(heads)
    # 表头行统一用样式 0
    assert set(re.findall(r'<C c="\d+" r="0" s="(\d+)"', cpt)) == {"0"}

    # 数据行样式：两个文本列用默认样式 1，金额与比率各引用一个格式样式，
    # 且引用的下标必须真的有定义，否则显示会花
    styles = STYLE_RE.findall(cpt)
    data_s = [int(s) for s in re.findall(r'<C c="\d+" r="1" s="(\d+)"', cpt)]
    assert data_s == [1, 1, 2, 3], "数据行样式下标不对：%s" % data_s
    assert max(data_s) < len(styles), "样式下标越界：%s / %d 个样式" % (data_s, len(styles))
    # 样式全部匿名（带 style_name/full 会被样式库定义覆盖），格式靠 <Format> 认
    assert 'style_name=' not in cpt and 'full="true"' not in cpt, "样式表残留命名样式"
    assert [re.search(r"<!\[CDATA\[(.*?)\]\]>", s).group(1) for s in styles[2:]] \
        == ["#,##0", "0.00%"], styles[2:]
    # <Format> 必须是 <Style> 的第一个子节点，排在 <FRFont> 之前
    for st in re.findall(r"<Style\b.*?</Style>", cpt, re.S)[2:]:
        assert re.match(r'<Style\b[^>]*>\s*<Format ', st), "Format 不是第一个子节点"
    fmt_nodes = [e.text.strip() for e in root.iter("Format")]
    assert fmt_nodes == ["#,##0", "0.00%"], fmt_nodes

    # --no-format 时退回两个样式，全部数据列用默认样式
    plain = build_cpt(sql, "TEST_CONN", heads, params, {}, {"query_month"},
                      DEFAULT_DATE_FORMAT, DEFAULT_DATE_VALUE, set(),
                      DEFAULT_STYLELIST, with_format=False)
    assert "CoreDecimalFormat" not in plain, "--no-format 仍写了格式"
    assert set(re.findall(r'<C c="\d+" r="1" s="(\d+)"', plain)) == {"1"}

    # 设计器不输出 textStyle，写了下次保存就丢
    assert "textStyle" not in cpt
    # CDATA 按设计器写法紧跟结束标签
    assert not re.search(r"\]\]>\s*\n\s*</\w+>", cpt), "CDATA 结束标签应紧跟"

    # ---- 树形 / 下拉控件 ----
    p, tspec = parse_widget_spec("org_id=组织树:组织层级表,multi=true,leaf=false", True)
    assert p == "org_id" and tspec["dataset"] == "组织树", tspec
    assert tspec["source"] == "组织层级表" and tspec["key"] == "id"
    assert tspec["multi"] and not tspec["leaf_only"], tspec
    _, cspec = parse_widget_spec("period=期间表,key=ym,view=ym,bind-first=true", False)
    assert cspec["key"] == "ym" and cspec["bind_first"], cspec
    for bad in ("noequals", "x=", "x=ds,unknown=1", "x=a:b"):
        try:
            parse_widget_spec(bad, bad != "x=a:b")
        except AssertionError:
            continue
        raise AssertionError("坏规格串没被挡下：%s" % bad)

    tsql = ("SELECT t.a AS 订单编号, t.b AS 期末应收未收款\nFROM tbl t\n"
            "WHERE t.org_id IN (splitByString(',', '${org_id}'))\n"
            "  AND t.ym = '${period}'\n;")
    theads, tparams = extract_headers(tsql), extract_params(tsql)
    tcpt = build_cpt(tsql, "TEST_CONN", theads, tparams,
                     {"org_id": "组织", "period": "期间"}, set(),
                     DEFAULT_DATE_FORMAT, DEFAULT_DATE_VALUE, set(),
                     DEFAULT_STYLELIST, trees={"org_id": tspec},
                     combos={"period": cspec})
    troot = ET.fromstring(tcpt)

    # 递归数据集：下标与列名两套都要有，且指向源数据集
    rec = next((e for e in troot.iter("TableData")
                if e.get("class", "").endswith("RecursionTableData")), None)
    assert rec is not None, "树参数没有生成 RecursionTableData"
    assert rec.get("name") == "组织树"
    assert rec.find("markFieldsName").text.strip() == "id"
    assert rec.find("parentmarkFieldsName").text.strip() == "parent_id"
    assert rec.find("originalTableDataName").text.strip() == "组织层级表"
    assert rec.find("markFields").text.strip() == "0"

    # 树控件：字典指向递归数据集名，多选与仅选叶子按规格
    tw = next(e for e in troot.iter("InnerWidget")
              if e.get("class") == "com.fr.form.ui.TreeComboBoxEditor")
    assert tw.find("TreeAttr").get("mutiSelect") == "true"
    assert tw.find("TreeAttr").get("selectLeafOnly") == "false"
    assert tw.find("Dictionary/TableDataDictAttr/TableData/Name").text.strip() == "组织树"
    assert tw.find("Dictionary/FormulaDictAttr").get("kiName") == "id"
    assert tw.find("ReturnTypeAttr").get("delimiter") == ","

    # 下拉框：databinding 让默认值取数据集第一行
    cw = next(e for e in troot.iter("InnerWidget")
              if e.get("class") == "com.fr.form.ui.ComboBox")
    assert cw.find("Dictionary/FormulaDictAttr").get("viName") == "ym"
    assert "{Name:期间表,Key:ym}" in cw.find("widgetValue/databinding").text

    # 树控件比文本控件宽，且控件之间仍不重叠
    tlayout = next(e for e in troot.iter("Layout")
                   if e.get("class", "").endswith("WParameterLayout"))
    tws = tlayout.findall("Widget")
    for w in tws:
        assert w.get("class").endswith("WAbsoluteLayout$BoundsWidget"), w.get("class")
    tb = sorted((int(w.find("BoundsAttr").get("x")),
                 int(w.find("BoundsAttr").get("width"))) for w in tws)
    for (x1, w1), (x2, _) in zip(tb, tb[1:]):
        assert x1 + w1 <= x2, "树面板控件重叠：x=%d w=%d 压到 x=%d" % (x1, w1, x2)
    assert max(w for _, w in tb) == TREE_W, "树控件宽度应为 %d" % TREE_W

    # ---- 多级表头 ----
    # 造一组三级列名：板块只有 1 级（要跨满 3 行），归属下两个子组，
    # 账龄下的「1年内」在外部/内部两组里同名（不能被横向连成一片）
    mh = ["板块", "归属_我方_年初", "归属_我方_期末", "归属_合作方_年初",
          "外部_账龄_1年内", "内部_账龄_1年内"]
    assert header_depth(mh) == 3, header_depth(mh)
    depth, grid = header_matrix(mh)
    spans = merge_spans(depth, grid, len(mh))
    assert spans[(0, 0)] == (1, 3), "1 级列名应跨满 3 行：%s" % (spans[(0, 0)],)
    assert spans[(0, 1)] == (3, 1), "归属应横跨 3 列：%s" % (spans[(0, 1)],)
    assert spans[(1, 1)] == (2, 1), "我方应横跨 2 列：%s" % (spans[(1, 1)],)
    # 父级不同的同名末级列不合并：外部_账龄_1年内 与 内部_账龄_1年内 相邻
    assert spans[(2, 4)] == (1, 1) and spans[(2, 5)] == (1, 1), "同名子列被错误合并"
    assert spans[(1, 4)] == (1, 1) and (1, 5) in spans, "不同父级的账龄被并成一格"
    # 被覆盖的格子不能出现节点
    assert (1, 0) not in spans and (2, 0) not in spans, "被 rs 覆盖的格子仍写了节点"
    assert (0, 2) not in spans and (0, 3) not in spans, "被 cs 覆盖的格子仍写了节点"

    mcpt = build_cpt("SELECT a AS 板块, b AS 归属_我方_年初, c AS 归属_我方_期末,\n"
                     "  d AS 归属_合作方_年初, e AS 外部_账龄_1年内, f AS 内部_账龄_1年内\n"
                     "FROM t WHERE ym = '${query_month}'\n;",
                     "TEST_CONN", mh, ["query_month"], {}, {"query_month"},
                     DEFAULT_DATE_FORMAT, DEFAULT_DATE_VALUE, set(),
                     DEFAULT_STYLELIST, unit="万元", multi_header=True)
    mroot = ET.fromstring(mcpt)
    # 表头占 depth 行、数据行落在 r=depth，且表头全用样式 0
    hrows = {int(m.group(1)) for m in re.finditer(r'<C c="\d+" r="(\d+)" [^>]*s="0"', mcpt)}
    assert hrows == {0, 1, 2}, "多级表头行号应为 0/1/2：%s" % sorted(hrows)
    assert re.findall(r'<C c="\d+" r="3" s="\d+">\s*<O t="DSColumn">', mcpt), "数据行不在 r=3"
    assert not re.search(r'<C c="\d+" r="[012]"[^>]*t="DSColumn"', mcpt), "表头行混入数据绑定"
    # 行高要给够 depth+1 行
    mh_rows = next(mroot.iter("RowHeight")).text.strip().split(",")
    assert len(mh_rows) >= depth + 1, "行高只给了 %d 行" % len(mh_rows)
    # 数据列仍按完整列名绑定（拆级只影响显示，不能改绑定名）
    bound = [e.get("columnName") for e in mroot.iter("Attributes") if e.get("columnName")]
    assert bound == mh, bound

    # 多级表头的类型判定看末级：整串「资金来源_预算_小计」含「来源」会被判成
    # 文本列而丢掉数字格式，末级「小计」才是金额
    assert field_type("资金来源_预算_小计") == "文本", "整串未命中文本关键词，此断言失效"
    _, mcs = build_stylelist(["板块", "资金来源_预算_小计"], "万元",
                             DEFAULT_STYLELIST, True, LEVEL_SEP, True)
    assert mcs == [1, 2], "多级表头下金额列没拿到格式样式：%s" % mcs
    _, scs = build_stylelist(["板块", "资金来源_预算_小计"], "万元", DEFAULT_STYLELIST)
    assert scs == [1, 1], "单级表头仍应按整串判类型：%s" % scs

    # 列宽：末级定宽，但上级标题放不下时要把差额摊进这一组
    ws2 = column_widths(mh, LEVEL_SEP, True)
    assert len(ws2) == len(mh)
    for (r, c), (cs, _r2) in merge_spans(depth, grid, len(mh)).items():
        assert sum(ws2[c:c + cs]) >= header_px(grid[(r, c)]), \
            "表头「%s」放不下：%dpx < %dpx" % (grid[(r, c)], sum(ws2[c:c + cs]),
                                              header_px(grid[(r, c)]))
    # 长的跨列标题必须真的把子列撑宽，否则上面的断言是白过的
    wide = column_widths(["组_甲", "很长很长很长很长的分组标题_乙"], LEVEL_SEP, True)
    assert wide[1] > col_px("乙"), "跨 1 列的长标题没撑宽子列：%s" % wide

    # ---- 共用表头（转置型报表的左侧列）----
    # 帆软按列名绑定数据，列名必须唯一，但表头要显示成同一个跨列标题，
    # 于是用 `~` 后缀区分列、显示时去掉
    assert split_levels("指标~分类") == ["指标"], split_levels("指标~分类")
    tp = ["指标~分类", "指标~指标名", "指标~子项",
          "合并_1-4月", "合并_年初", "外部_1-4月", "外部_年初"]
    td, tg = header_matrix(tp)
    tsp = merge_spans(td, tg, len(tp))
    assert tsp[(0, 0)] == (3, 2), "共用表头应跨 3 列 2 行：%s" % (tsp[(0, 0)],)
    assert tg[(0, 0)] == "指标", "去重后缀没被剥掉：%r" % tg[(0, 0)]
    assert (0, 1) not in tsp and (1, 0) not in tsp, "被共用表头覆盖的格仍写了节点"
    # 不同分组下的同名期间列不能连片
    assert tsp[(1, 4)] == (1, 1) and (1, 6) in tsp, "同名期间列被错误合并"
    tpcpt = build_cpt("SELECT a AS `指标~分类`, b AS `指标~指标名`, c AS `指标~子项`,\n"
                      "  d AS `合并_1-4月`, e AS `合并_年初`, f AS `外部_1-4月`,\n"
                      "  g AS `外部_年初`\nFROM t WHERE ym = '${query_month}'\n;",
                      "TEST_CONN", tp, ["query_month"], {}, {"query_month"},
                      DEFAULT_DATE_FORMAT, DEFAULT_DATE_VALUE, set(),
                      DEFAULT_STYLELIST, unit="亿元", multi_header=True)
    ET.fromstring(tpcpt)
    # 类型判定看去重后缀：显示文字「指标」不含文本关键词，会被当成金额列
    assert field_type("指标") == "金额", "「指标」不该命中文本关键词，此断言失效"
    assert type_key_of("指标~分类") == "指标~分类"
    assert field_type(type_key_of("指标~分类")) == "文本", "共用表头的文字列被判成金额"
    _, tpcs = build_stylelist(tp, "亿元", DEFAULT_STYLELIST, True, LEVEL_SEP, True)
    assert tpcs[:3] == [1, 1, 1], "左侧三个文字列不该套数字格式：%s" % tpcs
    assert all(s > 1 for s in tpcs[3:]), "右侧金额列没拿到格式样式：%s" % tpcs

    # 表头格只显示「指标」，不含去重后缀（SQL 的 AS 与绑定名里当然还带着）
    tphead = [m.group(1) for m in re.finditer(
        r'<C c="\d+" r="\d+"[^>]*>\s*<O>\s*<!\[CDATA\[(.*?)\]\]>', tpcpt, re.S)]
    assert tphead[0] == "指标", tphead
    assert not any(ALIAS_MARK in h for h in tphead), "表头格里残留去重后缀：%s" % tphead
    tpbound = [e.get("columnName") for e in ET.fromstring(tpcpt).iter("Attributes")
               if e.get("columnName")]
    assert tpbound == tp, tpbound

    # ---- 表头默认加粗居中 ----
    # 表样没写要求时的兜底外观：来自 --template 的样式表可能既不加粗也不居中
    plain = ('<StyleList>\n<Style style_name="表头" imageLayout="1">\n'
             '<FRFont name="SimSun" style="0" size="72"/>\n'
             '<Background name="NullBackground"/>\n<Border/>\n</Style>\n'
             '<Style style_name="默认" imageLayout="1">\n'
             '<FRFont name="SimSun" style="0" size="72"/>\n'
             '<Background name="NullBackground"/>\n<Border/>\n</Style>\n</StyleList>')
    forced = enforce_header_look(plain)
    fb = STYLE_RE.findall(forced)
    assert 'horizontal_alignment="0"' in fb[0], "表头没补水平居中：%s" % fb[0]
    assert 'style="1"' in fb[0], "表头没补加粗：%s" % fb[0]
    assert 'style="0"' in fb[1] and "horizontal_alignment" not in fb[1], \
        "只该动表头样式，默认样式被改了：%s" % fb[1]
    # 已经加粗居中的样式表不该被改写（幂等，避免反复生成产生无谓差异）
    assert enforce_header_look(DEFAULT_STYLELIST) == DEFAULT_STYLELIST, \
        "基准样式表被 enforce_header_look 改动了"
    # 设计器从不输出 vertical_alignment，补了下次保存会丢，所以不能写
    assert "vertical_alignment" not in forced, "不应写 vertical_alignment"

    # ---- 表头底色 ----
    assert fine_color("8CDDFA") == -7545350, fine_color("8CDDFA")
    assert fine_color("#FFFF00") == -256, fine_color("#FFFF00")
    fsl, fidx = append_fill_styles(DEFAULT_STYLELIST, ["8CDDFA", "8CDDFA", "FFFF00"])
    fblocks = STYLE_RE.findall(fsl)
    assert len(fblocks) == 4, "重复色号没去重：%d 个样式" % len(fblocks)
    assert fidx == {"8CDDFA": 2, "FFFF00": 3}, fidx
    # 底色样式只换背景，加粗/居中/前景色/边框全部沿用表头样式
    assert 'color="-7545350"' in fblocks[2] and 'color="-853505"' not in fblocks[2], \
        "底色没替换掉基准背景：%s" % fblocks[2]
    for k in ('style="1"', 'horizontal_alignment="0"', 'color="-12159859"',
              'color="-2500135"'):
        assert k in fblocks[2], "底色样式丢了表头外观 %s" % k
    # 区域写法：冒号是矩形区、逗号分隔多处，行列按表头矩阵自身从 1 数
    order, fcells = parse_fill_spec(["8CDDFA=A1,C1:D2"], 3, 5)
    assert order == ["8CDDFA"] and set(fcells["8CDDFA"]) == {
        (0, 0), (0, 2), (0, 3), (1, 2), (1, 3)}, fcells
    # 越界与落在合并覆盖格上都要报错，别让写错的规格静默失效
    for bad, why in ((["8CDDFA=A9"], "行越界"), (["8CDDFA=Z1"], "列越界"),
                     (["XYZ=A1"], "非法色号"), (["8CDDFA"], "缺 =")):
        try:
            parse_fill_spec(bad, 3, 5)
        except AssertionError:
            pass
        else:
            raise AssertionError("%s 未被拦住：%s" % (why, bad))
    # 指到被合并覆盖的格子，自动归到左上格（照表样整片刷，不用避开合并区）
    _, hs = head_style_map(tp, LEVEL_SEP, True, ["8CDDFA=B1"], DEFAULT_STYLELIST)
    assert hs == {(0, 0): 2}, "覆盖格没归到合并区左上格：%s" % hs
    # 同一格被两个色号指到必须报错，静默取后者会掩盖表样读错
    try:
        head_style_map(tp, LEVEL_SEP, True, ["8CDDFA=A1", "FFFF00=B1"],
                       DEFAULT_STYLELIST)
    except AssertionError:
        pass
    else:
        raise AssertionError("同格双底色未被拦住")
    # 底色下标要落在真实单元格上，且不影响数字格式样式的下标
    fcpt = build_cpt("SELECT a AS `指标~分类`, b AS `指标~指标名`, c AS `指标~子项`,\n"
                     "  d AS `合并_1-4月`, e AS `合并_年初`, f AS `外部_1-4月`,\n"
                     "  g AS `外部_年初`\nFROM t WHERE ym = '${query_month}'\n;",
                     "TEST_CONN", tp, ["query_month"], {}, {"query_month"},
                     DEFAULT_DATE_FORMAT, DEFAULT_DATE_VALUE, set(),
                     DEFAULT_STYLELIST, unit="亿元", multi_header=True,
                     head_fills=["8CDDFA=F1:G2", "FFFF00=D2"])
    ET.fromstring(fcpt)
    # 样式全匿名，底色样式按 <Background> 的颜色值定位，不按名字
    fstyles = STYLE_RE.findall(fcpt)
    assert 'style_name=' not in fcpt and 'full="true"' not in fcpt, "样式表残留命名样式"

    def fill_idx(rgb):
        want = 'color="%d"' % fine_color(rgb)
        hit = [i for i, s in enumerate(fstyles)
               if "ColorBackground" in s and want in s.split("<Border")[0]]
        assert len(hit) == 1, "底色 %s 命中 %d 个样式" % (rgb, len(hit))
        return hit[0]

    # 底色样式追加在末尾，所以下标必然大于原有的样式
    assert fill_idx("8CDDFA") >= 2 and fill_idx("FFFF00") >= 2
    fcells2 = {(int(m.group(2)), int(m.group(1))): m.group(3) for m in re.finditer(
        r'<C c="(\d+)" r="(\d+)"[^>]*s="(\d+)"', fcpt)}
    # 「外部」跨 F:G，左上格在 r0 c5；其下两个期间子列各自一格
    assert fcells2[(0, 5)] == str(fill_idx("8CDDFA")), fcells2[(0, 5)]
    assert fcells2[(1, 5)] == fcells2[(0, 5)] and fcells2[(1, 6)] == fcells2[(0, 5)]
    assert fcells2[(1, 3)] == str(fill_idx("FFFF00")), fcells2[(1, 3)]
    assert fcells2[(0, 0)] == "0", "未指定底色的表头格应用样式 0"
    # 数据行样式仍指向数字格式样式（底色只追加在末尾，没挤掉已有下标）
    assert all(int(s) > 1 for (r, _c), s in fcells2.items() if r == 2 and _c >= 3), \
        "底色样式插入后数据行样式下标错位"

    print("self-test OK：解析 %d 列 / %d 参数，控件 %d 个，样式 %d 个，"
          "树形与下拉控件正常，多级表头 %d 级合并正确，"
          "表头加粗居中兜底 + 底色 %d 色，XML 可解析"
          % (len(heads), len(params), len(ws), len(styles), depth, len(fidx)))


# ---------------------------------------------------------------- 入口
def main():
    ap = argparse.ArgumentParser(
        description="从 SQL 生成帆软 .cpt 模板",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="SQL 的每个输出列都要显式写 AS 中文别名，帆软按列名绑定数据。")
    ap.add_argument("sql", nargs="?", help="输入 .sql 文件")
    ap.add_argument("-o", "--out", help="输出 .cpt 路径（默认与 sql 同名）")
    ap.add_argument("-c", "--connection", help="帆软数据连接名（必填）")
    ap.add_argument("--date-params", default="",
                    help="强制用日期控件的参数，逗号分隔")
    ap.add_argument("--text-params", default="",
                    help="强制用文本框的参数，逗号分隔")
    ap.add_argument("--labels", default="",
                    help="参数中文名，如 query_month=数据月份,order_no=订单编号")
    ap.add_argument("--unit", default=DEFAULT_UNIT, choices=sorted(UNIT_FORMAT),
                    help="金额列的单位口径，决定小数位，默认 %(default)s")
    ap.add_argument("--no-format", action="store_true",
                    help="不给数字列设格式（样式表只留表头与默认两个）")
    ap.add_argument("--optional", default="",
                    help="非必填参数，逗号分隔（默认全部必填）")
    ap.add_argument("--tree-param", action="append", default=[], metavar="SPEC",
                    help="树形下拉参数，可重复。格式："
                         "参数名=树数据集[:源数据集][,key=id][,view=name]"
                         "[,multi=true][,leaf=true]")
    ap.add_argument("--combo-param", action="append", default=[], metavar="SPEC",
                    help="下拉框参数，可重复。格式："
                         "参数名=数据集[,key=列][,view=列][,bind-first=true]")
    ap.add_argument("--date-format", default=DEFAULT_DATE_FORMAT,
                    help="日期控件格式，默认 %(default)s")
    ap.add_argument("--default", default=DEFAULT_DATE_VALUE,
                    help="日期控件默认值，默认 %(default)s（上月）")
    ap.add_argument("--date-max", default=DEFAULT_DATE_MAX,
                    help="日期控件可选上限，默认 %(default)s（当前月）；"
                         "写空串取消限制")
    ap.add_argument("--date-min", default="",
                    help="日期控件可选下限，默认不限制。"
                         "公式（以 = 开头）与字面量日期都可以")
    ap.add_argument("--multi-header", action="store_true",
                    help="按列别名里的分隔符拆多级表头（归属我方_本年回款 → 两级）")
    ap.add_argument("--level-sep", default=LEVEL_SEP,
                    help="多级表头的层级分隔符，默认 %(default)s")
    ap.add_argument("--head-fill", action="append", default=[], metavar="SPEC",
                    help="表头底色，可重复。格式：RRGGBB=A1,C1:F2"
                         "（行列号按表头矩阵自身从 1 数，不是 Excel 绝对行号）")
    ap.add_argument("--template",
                    help="跟随设计器保存过的 .cpt，以它的 StyleList 为准")
    ap.add_argument("--self-test", action="store_true", help="跑自检后退出")
    a = ap.parse_args()

    if a.self_test:
        self_test()
        return 0

    if not a.sql or not a.connection:
        ap.error("需要 sql 文件与 --connection（帆软数据连接名）")

    with open(a.sql, "r", encoding="utf-8") as f:
        sql = f.read().strip()

    headers = extract_headers(sql)
    params = extract_params(sql)

    def parse_list(s):
        return {x.strip() for x in s.split(",") if x.strip()}

    trees = {p: spec for p, spec in (parse_widget_spec(s, True)
                                     for s in a.tree_param)}
    combos = {p: spec for p, spec in (parse_widget_spec(s, False)
                                      for s in a.combo_param)}

    forced_date, forced_text = parse_list(a.date_params), parse_list(a.text_params)
    unknown = ((forced_date | forced_text | set(trees) | set(combos))
               - set(params))
    assert not unknown, "指定的参数不在 SQL 中：%s" % sorted(unknown)
    dup = set(trees) & set(combos)
    assert not dup, "同一参数不能既是树又是下拉框：%s" % sorted(dup)

    date_params = {p for p in params
                   if p not in trees and p not in combos
                   and (p in forced_date
                        or (p not in forced_text
                            and any(k in p.lower() for k in DATE_HINT)))}

    labels = {}
    for pair in a.labels.split(","):
        if "=" in pair:
            k, v = pair.split("=", 1)
            labels[k.strip()] = v.strip()

    stylelist = DEFAULT_STYLELIST
    if a.template:
        with open(a.template, "r", encoding="utf-8") as f:
            m = re.search(r"<StyleList>.*?</StyleList>", f.read(), re.S)
        assert m, "%s 中未找到 StyleList" % a.template
        stylelist = m.group(0)

    cpt = build_cpt(sql, a.connection, headers, params, labels, date_params,
                    a.date_format, a.default, parse_list(a.optional), stylelist,
                    unit=a.unit, with_format=not a.no_format,
                    trees=trees, combos=combos,
                    multi_header=a.multi_header, sep=a.level_sep,
                    head_fills=a.head_fill,
                    date_min=a.date_min, date_max=a.date_max)
    ET.fromstring(cpt)   # 生成即验证：解析不过的文件在设计器里是空白模板

    out = a.out or os.path.splitext(a.sql)[0] + ".cpt"
    # 统一 LF，与设计器一致，避免混合换行符
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(cpt)

    widths = column_widths(headers, a.level_sep, a.multi_header)
    print("%s  %d 列 / %d 参数（日期控件：%s）"
          % (out, len(headers), len(params), sorted(date_params) or "无"))
    if a.multi_header:
        print("   表头 %d 级" % header_depth(headers, a.level_sep))
    print("   总宽 %dpx，最宽列 %dpx" % (sum(widths), max(widths)))
    if not a.no_format:
        keys = ([leaf_of(h, a.level_sep) for h in headers] if a.multi_header
                else headers)
        used = sorted({f for h in keys if (f := col_format(h, a.unit))})
        print("   数字格式（%s 口径）：%s" % (a.unit, "、".join(used) or "无"))
    print("   接着跑：python check_cpt.py %s" % out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
