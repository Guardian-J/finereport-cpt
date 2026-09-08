# 帆软 .cpt XML 结构参考

实测环境：FineReport 11.5.9（`releaseVersion="11.5.0"`、`xmlVersion="20211223"`）。
下面的节点原文都取自设计器自己保存的文件或帆软安装目录里的示例模板，常量取自 jar 反编译。

## 目录

- [顶层骨架](#顶层骨架)
- [数据集 TableDataMap](#数据集-tabledatamap)
- [单元格 CellElementList](#单元格-cellelementlist)
- [参数面板 ReportParameterAttr](#参数面板-reportparameterattr)
- [控件节点原文](#控件节点原文)
- [树形组织与下拉数据集](#树形组织与下拉数据集)
- [行式折叠树](#行式折叠树报表体里按层级展开的行)
- [顶部合并标题行](#顶部合并标题行)
- [冻结表头与冻结列](#冻结表头与冻结列)
- [样式 StyleList](#样式-stylelist)
- [常量表](#常量表)
- [单位换算](#单位换算)
- [动态表头](#动态表头)
- [自己查证的方法](#自己查证的方法)

## 顶层骨架

节点顺序不是随意的，帆软按顺序反序列化：

```xml
<?xml version="1.0" encoding="UTF-8"?>
<WorkBook xmlVersion="20211223" releaseVersion="11.5.0">
<TableDataMap>          <!-- 数据集：SQL、数据连接、数据集参数 -->
<Report class="com.fr.report.worksheet.WorkSheet" name="sheet1">
  <RowHeight/> <ColumnWidth/>   <!-- 行高列宽，逗号分隔的 CDATA 列表 -->
  <CellElementList/>            <!-- 单元格 -->
  <ReportAttrSet/>
</Report>
<ReportParameterAttr>   <!-- 参数面板 + 报表级参数 -->
<StyleList/>            <!-- 样式表，单元格 s="n" 按下标引用 -->
<!-- 后面还有 DesignerVersion / StrategyConfigsAttr 等杂项 -->
</WorkBook>
```

**顶级节点顺序与根属性避坑**：
- 根节点 `<WorkBook>` 必须带 `xmlVersion` 和 `releaseVersion` 属性（如 `xmlVersion="20170720" releaseVersion="11.0.0"`）。使用通用 XML 库（如 Python ElementTree）序列化时若丢弃了根属性，设计器解析根节点失败会**静默降级为空白 WorkBook**。
- `ReportParameterAttr` 必须在 `Report` 之后、`StyleList` 之前，不能插在 `TableDataMap` 与 `Report` 之间，否则会导致参数面板覆盖或样式表 `StyleList` 无法加载绑定。
- `StyleList` 在 `Report` 之后，但单元格靠下标 `s="0"` 引用它——所以增删样式必须同步改所有单元格的 `s`，否则引用错位，显示会花。

## 数据集 TableDataMap

```xml
<TableDataMap>
<TableData name="ds_main" class="com.fr.data.impl.DBTableData">
<Desensitizations desensitizeOpen="false"/>
<Parameters>
<Parameter>
<Attributes name="query_month"/>
<O>
<![CDATA[]]></O>
</Parameter>
</Parameters>
<Attributes maxMemRowCount="-1"/>
<Connection class="com.fr.data.impl.NameDatabaseConnection">
<DatabaseName>
<![CDATA[MY_DB]]></DatabaseName>
</Connection>
<Query>
<![CDATA[SELECT ...]]></Query>
<PageQuery>
<![CDATA[]]></PageQuery>
</TableData>
</TableDataMap>
```

`NameDatabaseConnection` 指的是帆软服务端配置好的连接名，不是 JDBC 串。连接的实际配置存在服务端 finedb 里，本地拿不到。设计器最近用过的连接名可以在 `<用户目录>/.FineReport115/FineReportEnv.xml` 的 `recentSelectedConnection` 看到。

SQL 里不能出现 `]]>`，会截断 CDATA。

## 单元格 CellElementList

`c` 是列号，`r` 是行号，`s` 是 StyleList 下标，都从 0 开始。

表头（静态文字）：

```xml
<C c="0" r="0" s="0">
<O>
<![CDATA[订单编号]]></O>
<PrivilegeControl/>
<Expand>
<cellSortAttr/>
</Expand>
</C>
```

数据列绑定：`<Expand dir="0">` 是纵向扩展，明细表靠它把数据行铺开。`<Result>` 里的 `$$$` 表示显示本单元格的值。

```xml
<C c="0" r="1" s="1">
<O t="DSColumn">
<Attributes dsName="ds_main" columnName="订单编号"/>
<Condition class="com.fr.data.condition.ListCondition"/>
<Complex/>
<RG class="com.fr.report.cell.cellattr.core.group.FunctionGrouper">
<Attr divideMode="1"/>
</RG>
<Result>
<![CDATA[$$$]]></Result>
<Parameters/>
<cellSortAttr>
<sortExpressions/>
</cellSortAttr>
</O>
<PrivilegeControl/>
<Expand dir="0">
<cellSortAttr/>
</Expand>
</C>
```

`columnName` 必须和 SQL 的输出列名（`AS` 别名）完全一致，帆软按名字取列。

`divideMode="1"` 是分组（相同值合并），明细表要列出每一行。实测设计器对明细列也写 `divideMode="1"`，因为主键列值本身不重复，效果等同列表。真要强制不分组，用 `<RG class="com.fr.report.cell.cellattr.core.group.RecordGrouper"/>`。

## 参数面板 ReportParameterAttr

```xml
<ReportParameterAttr>
<Attributes showWindow="true" delayPlaying="true" windowPosition="1" align="0" useParamsTemplate="true" currentIndex="0"/>
<PWTitle>
<![CDATA[查询条件]]></PWTitle>
<ParameterUI class="com.fr.form.main.parameter.FormParameterUI">
<Parameters/>
<Layout class="com.fr.form.ui.container.WParameterLayout">
  <WidgetName name="para"/>
  ...布局属性...
  <Widget class="...BoundsWidget">...</Widget>   <!-- 每个控件一个 -->
  <MobileWidgetList>...</MobileWidgetList>
  <Design_Width design_width="960"/>
  ...
</Layout>
<DesignAttr width="960" height="45"/>
</ParameterUI>
<Parameter>                    <!-- 报表级参数：在 </ParameterUI> 之后，无 <Parameters> 包装 -->
<Attributes name="query_month"/>
<O>
<![CDATA[]]></O>
</Parameter>
</ReportParameterAttr>
```

两个易错点：

1. **报表级 `<Parameter>` 没有 `<Parameters>` 包装**，和数据集那边写法不同。加了包装设计器读不到，面板不弹。
2. **`Layout` 下的每个 `<Widget>` 都必须是 `WAbsoluteLayout$BoundsWidget`**。`WParameterLayout` 继承 `WAbsoluteLayout`，反序列化时对每个子 Widget 做强转。直接挂真实控件 → `ClassCastException` → 整个模板降级成空白 WorkBook。日志长这样：

```
com.fr.form.ui.Label cannot be cast to com.fr.form.ui.container.WAbsoluteLayout$BoundsWidget
```

`Layout` 自己也有 `<WidgetName name="para"/>`，用正则找控件名时会把它也匹配进来，注意区分。

## 控件节点原文

### 标签 Label

文字放 `<widgetValue>`，不是 `<Label text="">`：

```xml
<Widget class="com.fr.form.ui.container.WAbsoluteLayout$BoundsWidget">
<InnerWidget class="com.fr.form.ui.Label">
<WidgetName name="label_query_month"/>
<WidgetAttr aspectRatioLocked="false" aspectRatioBackup="0.0" description="">
<MobileBookMark useBookMark="false" bookMarkName="" frozen="false" index="-1" oldWidgetName=""/>
<PrivilegeControl/>
</WidgetAttr>
<widgetValue>
<O>
<![CDATA[数据月份：]]></O>
</widgetValue>
<LabelAttr verticalcenter="true" textalign="2" autoline="false"/>
<FRFont name="SimSun" style="0" size="72"/>
<border style="0">
<color>
<FineColor color="-723724" hor="-1" ver="-1"/>
</color>
</border>
</InnerWidget>
<BoundsAttr x="10" y="12" width="100" height="21"/>
</Widget>
```

`<WidgetName name="..."/>` 的属性名是 `name`，不是 `widgetName`（`MobileWidgetList` 里才用 `widgetName`）。

### 日期控件 DateEditor

```xml
<InnerWidget class="com.fr.form.ui.DateEditor">
<WidgetName name="query_month"/>
<LabelName name="数据月份"/>
<WidgetAttr aspectRatioLocked="false" aspectRatioBackup="0.0" description="">
<MobileBookMark useBookMark="false" bookMarkName="" frozen="false" index="-1" oldWidgetName=""/>
<PrivilegeControl/>
</WidgetAttr>
<EMSG>
<![CDATA[数据月份不允许为空]]></EMSG>
<allowBlank>
<![CDATA[false]]></allowBlank>
<DateAttr format="yyyyMM"/>
<widgetValue>
<O t="XMLable" class="com.fr.base.Formula">
<Attributes>
<![CDATA[=MONTHDELTA(TODAY(), -1)]]></Attributes>
</O>
</widgetValue>
</InnerWidget>
```

- `<EMSG>` + `<allowBlank>` 是**独立子节点**，排在 `<DateAttr>` 之前。`allowBlank` 定义在 `FieldEditor`（`TextEditor`/`DateEditor` 的父类）上，但序列化成子元素，不是属性。写成 `<DateAttr allowBlank="false"/>` 不报错、也不生效。
- 不写 `returnDate` 时默认 `false`，控件返回**格式化后的字符串**（`format="yyyyMM"` → `"202608"`）。所以 SQL 里 `'${query_month}'` 当字符串用是对的，从文本框换成日期控件不需要改 SQL。要返回真正的日期对象才加 `returnDate="true"`。
- 默认值走公式时用 `<O t="XMLable" class="com.fr.base.Formula">`；常量值直接 `<O><![CDATA[值]]></O>`。
- `MONTHDELTA`/`TODAY` 在 `com/fr/function/` 下确认存在。

### 文本框 TextEditor

```xml
<InnerWidget class="com.fr.form.ui.TextEditor">
<WidgetName name="order_no"/>
<LabelName name="订单编号"/>
<WidgetAttr .../>
<TextAttr/>
<Reg class="com.fr.form.ui.reg.NoneReg"/>
<widgetValue>
<O>
<![CDATA[]]></O>
</widgetValue>
<MobileScanCodeAttr scanCode="true" textInputMode="0" isSupportManual="true" isSupportScan="true" isSupportNFC="false" nfcContentType="0"/>
<MobileTextEditAttr allowOneClickClear="true"/>
</InnerWidget>
```

### 查询按钮 FormSubmitButton

类在 `com.fr.form.parameter` 包下，不是 `com.fr.form.ui`：

```xml
<InnerWidget class="com.fr.form.parameter.FormSubmitButton">
<WidgetName name="formSubmit0"/>
<WidgetAttr .../>
<Text>
<![CDATA[查询]]></Text>
<Hotkeys>
<![CDATA[enter]]></Hotkeys>
</InnerWidget>
```

（`com.fr.form.ui.QuerySubmitButton` 这个类名是不存在的，写了会反序列化失败。）

## 树形组织与下拉数据集

组织架构、成本分期、项目层级这类「按树选择」的参数，帆软的做法是**两个数据集叠一层**：一个普通 `DBTableData` 把层级拍平成 `(id, name, parent_id)` 三列，再由一个 `RecursionTableData` 把它递归成树，控件只认后者。

```
DBTableData（SQL: UNION ALL 每一层） ──► RecursionTableData（递归成树） ──► TreeComboBoxEditor
```

### 递归数据集 RecursionTableData

它自己不写 SQL，只声明「哪一列是主键、哪一列是父键」，数据来自 `originalTableDataName` 指向的另一个数据集：

```xml
<TableData name="分期树" class="com.fr.data.impl.RecursionTableData">
<Desensitizations desensitizeOpen="false"/>
<markFields>
<![CDATA[0]]></markFields>
<parentmarkFields>
<![CDATA[2]]></parentmarkFields>
<markFieldsName>
<![CDATA[id]]></markFieldsName>
<parentmarkFieldsName>
<![CDATA[parent_id]]></parentmarkFieldsName>
<originalTableDataName>
<![CDATA[分期层级表]]></originalTableDataName>
</TableData>
```

| 节点 | 含义 |
|------|------|
| `markFields` | 主键列的**下标**（从 0 开始） |
| `parentmarkFields` | 父键列的下标 |
| `markFieldsName` / `parentmarkFieldsName` | 对应的列名，要和源数据集的输出列名一致 |
| `originalTableDataName` | 源数据集名（可以是本模板里的 `DBTableData`，也可以是服务端的公共数据集） |

下标和列名两套都要写，且必须指同一列——`markFields=0` 就得配 `markFieldsName=id`（第 0 列是 id）。写不一致不报错，但树建不出来。

### 拍平层级的 SQL 写法

源数据集每一层一个 `SELECT`，用 `UNION ALL` 摞起来，输出统一的 `(id, name, parent_id)`。最上层的 `parent_id` 给一个固定的哨兵值（任意不与真实 id 冲突的常量），递归就从它开始：

下面是一棵四层树（一级组织 → 三级组织 → 项目 → 分期）的写法，`v_period_list` 是一张
每行一个分期、同时带着它各级上级 id 的宽视图：

```sql
-- 第 4 层（叶子）：分期，父节点是项目
select v.period_id id, v.period_name name, v.project_id parent_id,
       'period_id' id_type, v.period_sort_no sort_no
  from v_period_list v
union all
-- 第 3 层：项目，父节点是三级组织
select v.project_id id, v.project_name name, v.three_level_org_id parent_id,
       'project_id' id_type, v.project_sort_no sort_no
  from v_period_list v
 group by v.project_id, v.project_name, v.three_level_org_id, v.project_sort_no
union all
-- 第 2 层：三级组织。同一 id 既可能挂二级也可能挂一级，用 case 判
select v.three_level_org_id id, v.company_name name,
       case when v.three_level_org_id = v.two_level_org_id
            then v.one_level_org_id else v.two_level_org_id end parent_id,
       'three_level_org_id' id_type, v.company_sort_no sort_no
  from v_period_list v
 group by v.three_level_org_id, v.company_name, v.two_level_org_id,
          v.company_sort_no, v.one_level_org_id
union all
-- 第 1 层（根）：一级组织，parent_id 给固定哨兵值
select v.one_level_org_id id, org.name name,
       'ROOT_SENTINEL' parent_id,
       'one_level_org_id' id_type, org.sort_no sort_no
  from v_period_list v
  left join dim_org_unit org on org.id = v.one_level_org_id
 group by v.one_level_org_id, org.name, org.sort_no
```

几个实测要点：

- **非叶子层要 `group by`**：一个项目下有多个分期，不去重树上会出现重复节点。
- **`id_type` 列很有用**：同一棵树里不同层的 id 来自不同维表，取值空间可能重叠；带上层级标识便于回查，也方便单元格里按层级做条件显示。
- **组织层级不整齐时用 `case`**：有的三级组织直接挂在一级下面（二级为空或等于自身），父键要按情况选，否则那一支会断链、整个子树不显示。
- **哨兵根值**：给一个不可能与真实 id 冲突的常量。多棵树共用一个源表时，用不同哨兵区分。

### 树下拉控件 TreeComboBoxEditor

```xml
<Widget class="com.fr.form.ui.container.WAbsoluteLayout$BoundsWidget">
<InnerWidget class="com.fr.form.ui.TreeComboBoxEditor">
<WidgetName name="costPeriodId"/>
<LabelName name="成本分期："/>
<WidgetAttr aspectRatioLocked="false" aspectRatioBackup="-1.0" description="">
<MobileBookMark useBookMark="false" bookMarkName="" frozen="false" index="-1" oldWidgetName=""/>
<PrivilegeControl/>
</WidgetAttr>
<CustomData>
<![CDATA[false]]></CustomData>
<TreeAttr async="false" mutiSelect="true" selectLeafOnly="true"/>
<Dictionary class="com.fr.data.impl.TableDataDictionary">
<FormulaDictAttr kiName="id" viName="name"/>
<TableDataDictAttr>
<TableData class="com.fr.data.impl.NameTableData">
<Name>
<![CDATA[分期树]]></Name>
</TableData>
</TableDataDictAttr>
</Dictionary>
<isLayerBuild isLayerBuild="false"/>
<isAutoBuild autoBuild="true"/>
<isPerformanceFirst performanceFirst="false"/>
<widgetValue>
<O>
<![CDATA[]]></O>
</widgetValue>
<ReturnTypeAttr delimiter="," startSymbol="" endSymbol="" returnString="true"/>
</InnerWidget>
<BoundsAttr x="232" y="20" width="350" height="21"/>
</Widget>
```

关键属性：

| 节点/属性 | 作用 |
|-----------|------|
| `TreeAttr mutiSelect` | 是否多选。多选时值是逗号拼接的字符串 |
| `TreeAttr selectLeafOnly` | 只允许选叶子节点（选到组织层不算） |
| `TreeAttr async` | 异步加载。树很大时设 `true`，配合 `isLayerBuild` 分层建树 |
| `Dictionary` → `FormulaDictAttr` | `kiName` 是**回传给 SQL 的列**（实际值），`viName` 是**显示的列** |
| `TableDataDictAttr` → `NameTableData` | 指向递归数据集的**名字**，不是内联 SQL |
| `ReturnTypeAttr` | 多选值的拼接方式：`delimiter` 分隔符，`returnString="true"` 返回字符串 |
| `isPerformanceFirst` | 性能优先模式，牺牲部分功能换加载速度 |

树控件比日期/文本控件宽得多（示例是 350px），因为要显示多选后的层级路径。

### SQL 侧怎么接多选值

多选树回传的是 `"id1,id2,id3"` 这样一个字符串，不能直接写进 `IN`。ClickHouse 的做法是先拆成数组：

```sql
with '${costPeriodId}' as costPeriodId,
     splitByString(',', costPeriodId) as costPeriodIds
select ...
 where if(costPeriodId = '' or costPeriodId = 'NULL', 1 = 1,
          cp.id in (costPeriodIds))
```

两个细节值得抄：

1. **空值兜底用 `if(param='', 1=1, ...)`**：用户不选就是全选，比在应用层拼 SQL 干净。注意还要挡 `'NULL'` 字符串——控件在某些路径下传的是字面量 `NULL`，不是空串。
2. **`with` 里先接一次参数**：`'${param}'` 只在 `with` 里出现一次，后面全用别名。同一个参数在 SQL 里出现十几次时，这样改口径只改一处，也避免漏加引号。

MySQL/Oracle 没有 `splitByString`，用 `FIND_IN_SET(cp.id, '${costPeriodId}')` 或 `instr(','||'${p}'||',', ','||id||',')` 代替。

### 下拉框 ComboBox（同一套字典机制）

`ComboBox` 和树控件共用 `Dictionary` 结构，区别只是没有 `TreeAttr`，且默认值可以走 `databinding` 绑到数据集第一行：

```xml
<InnerWidget class="com.fr.form.ui.ComboBox">
<WidgetName name="yearAndMonth"/>
<LabelName name="截止年月:"/>
<WidgetAttr .../>
<EMSG>
<![CDATA[截止年月必填]]></EMSG>
<allowBlank>
<![CDATA[false]]></allowBlank>
<DirectEdit>
<![CDATA[false]]></DirectEdit>
<CustomData>
<![CDATA[false]]></CustomData>
<Dictionary class="com.fr.data.impl.TableDataDictionary">
<FormulaDictAttr kiName="yearMonth" viName="yearMonth"/>
<TableDataDictAttr>
<TableData class="com.fr.data.impl.NameTableData">
<Name>
<![CDATA[截止年月列表]]></Name>
</TableData>
</TableDataDictAttr>
</Dictionary>
<widgetValue>
<databinding>
<![CDATA[{Name:截止年月列表,Key:yearMonth}]]></databinding>
</widgetValue>
</InnerWidget>
```

注意这里 `<EMSG>` + `<allowBlank>` 仍然是独立子节点、排在其他属性节点之前——和日期控件同一个规则，`ComboBox` 也不例外。`DirectEdit=false` 是禁止手输，只能从下拉里选。

`databinding` 的写法是 `{Name:数据集名,Key:列名}`，效果是默认选中该数据集第一行的值——月份下拉常用它自动定位到最新月份。

## 行式折叠树（报表体里按层级展开的行）

数据集叠法与树形参数完全相同（`DBTableData` → `RecursionTableData`），区别只在单元格：A 列自上而下堆 N 个格，每格取递归集的一个 `FR_GEN_*` 虚拟列，靠 `<Expand>` 的 `left` 纵向嵌套。

```xml
<C c="0" r="3" s="7">
<O t="DSColumn">
<Attributes dsName="组织树_树" columnName="FR_GEN_1"/>
<Condition class="com.fr.data.condition.ListCondition"/>
<Complex/>
<RG class="com.fr.report.cell.cellattr.core.group.FunctionGrouper"/>
<Result>
<![CDATA[$$$]]></Result>
<Parameters/>
</O>
<PrivilegeControl/>
<Widget class="com.fr.report.web.button.form.TreeNodeToggleButton">
<WidgetAttr aspectRatioLocked="false" aspectRatioBackup="-1.0" description="">
<MobileBookMark useBookMark="false" bookMarkName="" frozen="false" index="-1" oldWidgetName=""/>
<PrivilegeControl/>
</WidgetAttr>
<Hotkeys>
<![CDATA[]]></Hotkeys>
</Widget>
<HighlightList>
<Highlight class="com.fr.report.cell.cellattr.highlight.DefaultHighlight">
<Name>
<![CDATA[层级不足时收行]]></Name>
<Condition class="com.fr.data.condition.FormulaCondition">
<Formula>
<![CDATA[len($$$) = 0]]></Formula>
</Condition>
<HighlightAction class="com.fr.report.cell.cellattr.highlight.RowHeightHighlightAction"/>
</Highlight>
</HighlightList>
<Present class="com.fr.base.present.DictPresent">
<Dictionary class="com.fr.data.impl.TableDataDictionary">
<FormulaDictAttr kiName="id" viName="name"/>
<TableDataDictAttr>
<TableData class="com.fr.data.impl.NameTableData">
<Name>
<![CDATA[组织树_树]]></Name>
</TableData>
</TableDataDictAttr>
</Dictionary>
</Present>
<Expand dir="0" leftParentDefault="false" left="A3"/>
</C>
```

第 0 层是树根，`<Expand dir="0"/>` 不写 `left`。

**`left` 用帆软 1 基的显示行名**：内部 `r="3"` 的格子写 `left="A3"`，指的是显示名 A3 即内部第 2 行（上一层）。别按 0 基推。

三个节点各管一件事，缺哪个坏哪个：`TreeNodeToggleButton` 是折叠按钮（缺了树展开着但点不动）；`DictPresent` 把组织编码换成名称（缺了界面上一列编码）；`len($$$) = 0` + `RowHeightHighlightAction` 在该层无数据时把行高压 0（缺了浅层组织下面留一堆空行）。

指标格用 `SummaryGrouper` + `SumFunction` 让该格不再纵向扩展，只出一个汇总值，过滤条件把关联键比到本行树格：

```xml
<C c="1" r="3" s="2">
<O t="DSColumn">
<Attributes dsName="ds_main" columnName="期末应收款"/>
<Condition class="com.fr.data.condition.ListCondition">
<JoinCondition join="0">
<Condition class="com.fr.data.condition.CommonCondition">
<CNUMBER>
<![CDATA[0]]></CNUMBER>
<CNAME>
<![CDATA[板块编码]]></CNAME>
<Compare op="0">
<ColumnRow column="0" row="3"/>
</Compare>
</Condition>
</JoinCondition>
</Condition>
<Complex/>
<RG class="com.fr.report.cell.cellattr.core.group.SummaryGrouper">
<FN>
<![CDATA[com.fr.data.util.function.SumFunction]]></FN>
</RG>
<Result>
<![CDATA[$$$]]></Result>
<Parameters/>
</O>
<PrivilegeControl/>
<Expand/>
</C>
```

三个实测踩出来的点：

1. **每一层都要放满指标格**，不能只在最深一层放。组织层级深浅不一，无下级的板块那行会被 `len($$$)=0` 的收行条件属性连数字一起收掉。
2. **父节点/根节点的汇总交给 SQL，不要用帆软跨行 `SUM`。** 在 SQL 里加组织闭包 CTE（每个组织 → 自己 + 各级上级），明细同时计入自身与所有上级，这样每个树节点直接对应数据集里的一行，各层指标格的写法完全相同。
3. **SQL 必须输出关联键列**（组织编码）。树格取到的是编码，指标格靠它过滤；只有名称列就关联不上，整片空白。

## 顶部合并标题行

Excel 表样 A1 的跨表大标题。要连带四处一起改：

```xml
<C c="0" r="0" cs="29" s="6">
<O>
<![CDATA[集团账面应收款（含合同资产）情况表]]></O>
<PrivilegeControl/>
<Expand/>
</C>
```

1. 标题格本身，`cs` = 真实列数
2. `CellElementList` 里原有单元格的 `r=` 全部 +1，**同时 `left="A<n>"` 与 `<ColumnRow column="0" row="n"/>` 的行号也要 +1**（它们指的都是行）
3. `RowHeight` 的 CDATA 是逐行高度列表，开头插一条（标题行一般给默认高的 2 倍）
4. 标题样式单独派生：加粗 + 居中 + 字号大于表头（表头 `size="84"` → 标题 `size="128"`），背景 `NullBackground`

**真实列数按 `max(<C c=...>) + 1` 算**，不能数 `ColumnWidth` 条数——设计器保存时会在末尾补一条等于 `defaultValue`、没有任何单元格的空列宽，标题就会少跨一列。

## 冻结表头与冻结列

帆软的冻结在不同预览模式下走不同节点，**必须两处配合配置**：

```
分页预览 (op=view / 默认)  ──► <ReportPageAttr>: <HR>/<HC> + <UPFCR>
填报/数据分析预览 (op=write) ─► <ReportSettings>: <FrozenColumnRow>
```

### 1. 分页预览冻结：ReportPageAttr

默认 web 打开走分页预览模式。在 `<Report>` 下的 `<ReportPageAttr>` 配置（0 基下标）：

```xml
<ReportPageAttr>
<HR F="0" T="4"/>                     <!-- 重复表头行 0~4 行 -->
<FR/>
<HC F="0" T="2"/>                     <!-- 重复表头列 0~2 列（即 A~C 列） -->
<FC/>
<UPFCR COLUMN="true" ROW="true"/>    <!-- 冻结开关：ROW 冻结行，COLUMN 冻结列 -->
<USE REPEAT="false" PAGE="false" WRITE="false"/>
</ReportPageAttr>
```

- `<HR F="0" T="N"/>`：重复/冻结表头行 0~N。
- `<HC F="0" T="M"/>`：重复/冻结表头列 0~M。若不冻结列写 `<HC/>`。
- `<UPFCR COLUMN="true/false" ROW="true/false"/>`：**冻结总开关**。`ROW="true"` 启用行冻结，`COLUMN="true"` 启用列冻结。若 `COLUMN="false"` 或未写 `<HC F=...>`，分页预览下**列冻结完全不生效**。

### 2. 填报/数据分析预览冻结：ReportSettings

在 `<ReportSettings>` 中配置（1 基行列，表示非冻结区首个单元格）：

```xml
<ReportSettings headerHeight="0" footerHeight="0">
<FrozenColumnRow columnrow="D6"/>     <!-- 冻结 A~C 列与 1~5 行，D6 是非冻结区首格 -->
<PaperSetting/>
...
</ReportSettings>
```

- 如只冻结表头 1~5 行：`columnrow="A6"`。
- 如同时冻结 A~C 列与 1~5 行：`columnrow="D6"`。
- **必须是 `<ReportSettings>` 的首个子标签**（位于 `<PaperSetting>` 之前）。

## 样式 StyleList

单元格用下标引用，所以顺序不能乱动。`<Format>` 是第一个子节点，在 `<FRFont>` 之前。

**样式一律写匿名——不带 `style_name` / `full` / `border_source`**：

```xml
<Style horizontal_alignment="0" imageLayout="1">
<FRFont name="SimSun" style="1" size="72">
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
<Top style="1"><color><FineColor color="-2500135" hor="-1" ver="-1"/></color></Top>
...
</Border>
</Style>
```

### 颜色不要跟随主题（`hor` / `ver` 必须写 -1）

`<FineColor color="N" hor="H" ver="V"/>` 里的 **`hor`/`ver` 是主题配色盘的行列
索引**：任一为非负时帆软按索引去当前主题取色，`color` 那个字面值只作离线兜底。
于是表样指定的底色、表头字色被主题配色整片顶掉，而**文件里明明写着正确的颜色值**，
只看 XML 完全看不出问题。两者都是 `-1` 才真正用 `color`。

实测现象：专2.1 表头的蓝底 `#8CDDFA`、绿底 `#EAFAF1` 在预览里全变成主题灰
（主题是「经典浅灰」），而样式表、单元格 `s=` 引用、`full="true"` 三项都没问题。
起因是脚本派生底色时写了 `hor="0" ver="1"`、派生字色时写了 `hor="0" ver="3"`。

判据来自设计器产物：`ai解析格式使用.cpt`、`数仓实时月结切换查询示例.cpt` 里的
`FineColor` **无一例外都是 `hor="-1" ver="-1"`**，包括它们自己的自定义底色。
所以规矩是——**手写或派生样式时，颜色一律 `hor="-1" ver="-1"`**。

底色与字色要一起解绑：同一个机制的两个出口，只改底色的话字色仍跟主题走，
下次就变成「表头字色不是深蓝」的另一份故障报告。纠正脚本
`fix_theme_color.py`（幂等，只改 `<StyleList>` 段内这两个属性，`color` 值与样式
顺序一律不碰——顺序一变后面所有 `s=` 就错位）。

与 `full="true"` 的区别：`full="true"` 是**整块**套用样式库定义（对齐、字号一起丢），
这里只是**颜色**按主题取（对齐字号都还在）。表现不同，得分开查。

数字格式（百分比、千分位）：

```xml
<Style imageLayout="1">
<Format class="com.fr.base.CoreDecimalFormat" roundingMode="6"><![CDATA[#0.00%]]></Format>
<FRFont name="SimSun" style="0" size="72"/>
<Background name="NullBackground"/>
<Border/>
</Style>
```

常用格式串：`#,##0`（千分位整数）、`#,##0.00`（两位小数）、`0.00%`（百分比）、`#,##0.0`（一位小数）、`0%`（整数百分比）。
比率类字段的惯例是 SQL 输出小数（`0.1234`），格式用 `0.00%` 显示成 `12.34%`。

六个容易出错的点：

1. **别写 `full="true"`。** 它的语义是「**完整**套用 `style_name` 指定的预定义样式」，帆软会拿样式库/主题里那个名字的定义**整块覆盖 XML 上写的属性**。内置名（`表头`/`默认`）被样式库版本覆盖 → 指向它的表头格不居中；自编名（`表头底色 #8CDDFA`/`标题`/`树节点`）样式库里查不到 → 回落主题默认样式，居中、底色、字号一起丢。典型现象是**一部分表头居中、另一部分没居中**：没指定底色的格子指向 `s=0`（命名样式，不居中），指定了底色的格子指向派生出来的匿名样式（居中）。单级表头的模板看不出来——它的表头样式恰好与主题一致，所以不能拿「我那张单级表头报表也居中了」当反证。设计器给自定义格式写的正是匿名样式。
2. **`<Format>` 必须是 `<Style>` 的第一个子节点**，在 `<FRFont>` 之前。放到后面帆软读不到，单元格看着就是没设格式，也不报错。
3. **`<Format>` 声明 `roundingMode="6"` 且 CDATA 不换行**。写成 `<Format class="..." roundingMode="6"><![CDATA[#,##0]]></Format>`，若 `<Format>` 与 `<![CDATA[` 之间带有换行符，换行符会被 `DecimalFormat` 解析进格式串导致格式器静默失效。
4. **文字层级缩进使用 `paddingLeft`**。帆软在渲染单元格文本时会自动合并折叠行首空格与 Tab。在模板中实现层级文字缩进必须在 `<Style>` 上声明 `paddingLeft`（如 `paddingLeft="16"` 代表 1 个 Tab 宽度），子指标样式配置 padding，父级大类指标保持无 padding 顶格。
5. **金额的小数位取决于单位口径。** SQL 已经除成万元的数用 `#,##0` 就够；亿元口径必须 `#,##0.00`，否则小额数据全被抹成 0。
6. **加样式要追加在末尾，不能插在中间。** 单元格靠下标 `s="n"` 引用样式，插在中间会让后面所有引用错位——表头套上数字格式、数据行套上表头底色这类「显示花了」基本都是这个原因。

样式没有名字之后，**识别样式只能按属性**：表头系 = `<FRFont style="1|3">` + `horizontal_alignment="0"`；数字格式 = 含 `CoreDecimalFormat`；表头底色 = `<Background>` 颜色值与样式 0 不同（先按 `<Border` 截断再取色，`<Border>` 和 `<foreground>` 里也有 `FineColor`）。

数样式个数按 `<Style>` 出现次序数，**匿名样式也占下标**；读单元格的 `s=` 要按词边界匹配属性名，裸写 `s="(\d+)"` 会把 `rs="3"`、`cs="28"` 的数字也当成样式下标。

别把 `<Format>` 和图表里的 `newHotTooltipStyle` 之类节点搞混：那些也带 `Format`，但属于图表配置，跟单元格样式无关。

`FRFont` 的 `size="72"` 是 9pt（帆软按 8 倍存），`size="84"` 是 10.5pt。`style="0"` 常规、`style="1"` 加粗。

### 设计器会重写样式表

设计器保存时会重写整个文件，这些地方跟手写的不一样：

| 项 | 设计器行为 |
|----|-----------|
| 语义等价的样式 | 合并去重（内容完全相同的两个样式留一个） |
| 自定义格式 | 写成匿名样式（无 `style_name`/`full`/`border_source`） |
| 字体 | 换成当前主题字体，如 `WenQuanYi Micro Hei` |
| `textStyle` | 不输出 |
| `vertical_alignment` | 不输出（帆软单元格本身垂直居中） |
| CDATA | `]]></Tag>` 紧跟，不换行 |
| 换行符 | 统一 LF |

所以用户在设计器里存过的文件就是格式基准，跟它对齐比坚持自己的写法划算。

但它的重写不都是无害的，实测见过这些附带损伤：

- **套用「兼容主题」后整张样式表被重解析**：命名样式被压缩合并、部分变匿名，表头底色/大标题/树节点这些自编名字的样式直接消失。修复要拿同构的兄弟模板作基准，**按 (行, 列) 把 `s=` 逐格搬过来**（不能按下标平移），并且只改 `<StyleList>` 与 `s=` 两处，取数逻辑不碰。搬之前先断言两张表单元格坐标集合相同。
- **「兼容主题」不认样式表里的 `horizontal_alignment`**：`<StyleList>` 明明写了居中、预览仍是左对齐。把 `<TemplateThemeAttrMark name="兼容主题">` 换成正常主题（如「经典浅灰」），`<FollowingTheme background="false"/>` 一并放开为 `true`，底色才跟随主题渲染。
- **末尾多出一条等于 `defaultValue` 的空 `ColumnWidth`**（没有任何单元格）：所以报表列数要按 `max(<C c=...>) + 1` 算，数列宽条数会多一列，跨列标题的 `cs` 就写错了。
- 多出的空 `<cellSortAttr/>`、`TemplateThemeAttrMark`、`ElementCaseMobileAttr` 是设计器正常输出，保留不动。

## 常量表

从 jar 反编译查证，不是猜的：

`textStyle`（`com/fr/base/Style.class`，在 `fine-core-11.0.jar`）：

| 值 | 常量 | 含义 |
|----|------|------|
| 0 | `TEXTSTYLE_WRAPTEXT` | 自动换行（**省略该属性时的默认值**） |
| 1 | `TEXTSTYLE_SINGLELINE` | 单行不换行 |
| 2 | `TEXTSTYLE_SINGLELINEADJUSTFONT` | 单行自适应字体 |
| 3 | `TEXTSTYLE_MULTILINEADJUSTFONT` | 多行自适应字体 |

注意：`textStyle="1"` 能禁止换行，但**设计器保存时不输出这个属性**，用户存一次就没了。所以表头不换行要靠加宽列宽，别依赖它。

`horizontal_alignment`（`com/fr/stable/Constants.class`，在 `fine-cbb-11.0.jar`）：

| 值 | 常量 |
|----|------|
| 0 | `CENTER` |
| 2 | `LEFT` |
| 4 | `RIGHT` |

省略即用帆软默认（文本左对齐、数值右对齐）。想让文本右对齐必须显式写 `horizontal_alignment="4"`——只建一个名叫「文本右对齐」的样式但不写这个属性，等于什么都没做（实测踩过）。

## 单位换算

列宽、行高、坐标的单位不一样，容易搞混：

| 项 | 单位 | 换算 |
|----|------|------|
| `ColumnWidth` / `RowHeight` | 内部单位 | `34290` 单位 = 1px（默认列宽 `2743200` = 80px，默认行高 `723900` = 21px） |
| `BoundsAttr` x/y/width/height | 像素 | 直接就是 px |
| `FRFont` size | pt × 8 | `72` = 9pt，`84` = 10.5pt |

表头宽度估算：中文按 16px/字（9pt 加粗留余量），英文数字按半宽，再加 20px 左右留白。

## 动态表头

表头里的「1-4 月」这类月份数通常不是固定值，而是查询月份的月份数。做法是 SQL 多输出一个 `数据月份` 字段，表头单元格用公式：

```
="1-" + TOINTEGER(RIGHT(数据月份, 2)) + "月"
```

公式单元格的 `<O>` 换成 Formula 形式，跟日期控件默认值同一个写法：

```xml
<O t="XMLable" class="com.fr.base.Formula">
<Attributes>
<![CDATA[="1-" + TOINTEGER(RIGHT(A2, 2)) + "月"]]></Attributes>
</O>
```

同理，要在一张报表里并列「本期」「上期」这类多个期间时，让 SQL 一次输出全部期间、加一个 `期间类型` 字段区分，再让帆软按该字段横向扩展分列，比在 cpt 里写多个数据集省事。

## 自己查证的方法

遇到本文没写的节点，去示例模板里找现成的比猜可靠。帆软装完自带一批 demo：

```bash
# 找哪个示例模板用了某个类
grep -rl "com.fr.form.ui.ComboBox" --include=*.cpt \
  "<帆软安装目录>/webapps/webroot/WEB-INF/reportlets/"

# 看它的写法
python -c "
import re
c=open('<找到的文件>',encoding='utf-8',errors='replace').read()
m=re.search(r'<InnerWidget class=\"com.fr.form.ui.ComboBox\">.*?</InnerWidget>',c,re.S)
print(m.group(0))
"
```

常量直接从 jar 查：

```bash
unzip -o -q "<帆软安装目录>/webapps/webroot/WEB-INF/lib/fine-core-11.0.jar" "com/fr/base/Style.class"
javap -p -constants com/fr/base/Style.class | grep -i textstyle

# 类在哪个 jar 里不确定时先扫一遍
for j in "<帆软安装目录>/webapps/webroot/WEB-INF/lib"/*.jar; do
  unzip -l "$j" 2>/dev/null | grep -q "com/fr/stable/Constants.class" && echo "$j"
done
```

帆软的 XML 没有公开 schema，写错了设计器只会给你一个空白模板，不会告诉你哪个节点不对。所以「去示例模板和 jar 里查证」这个习惯比任何记忆都可靠。
