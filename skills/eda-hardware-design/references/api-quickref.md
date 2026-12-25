# 工程探测 API 速查

官方文档核实日期为 2026-12-17。官方 CLI 最低版本为 EDA V4.1.70，`waitForReady` 从 V4.1.79 提供。其余方法沿用所引官方文档的签名。文档核对与客户端运行测试分别记录。

## 桌面版 CLI

2026-12-24 对照[官方 CLI 指南](https://prodocs.lceda.cn/cn/api/guide/cli.html)与 Windows V4.1.128 的 `invoke --help` 核实。`--timeout` 单位为毫秒，`REQUEST_TIMEOUT` 只说明客户端放弃等待，渲染进程可能继续执行。写入前单独调用 `eda.dmt_Project.getCurrentProjectInfo()` 核对目标 UUID 和文档树，再调用下表的 `waitForReady`。只有只读检查超时或尚未就绪且会话回收成功时，才重新打开一次。写入及重开回读分阶段报告，禁止超时后重放写入。

| 命令 | 探测用途 |
| --- | --- |
| `open --headless true [--path <file>]` | 创建临时会话，从 JSON 的 `value.sessionId` 取得会话 ID。提供路径时，在会话内调用 `openProject`，再确认工程树就绪。 |
| `invoke --session <id> --code <source> --args <json> --timeout <ms>` | 执行异步 JavaScript 函数体，从 `__CLI__.args` 读取参数。 |
| `session close --session <id> --destroy` | 回收探测脚本创建的会话。 |

来源为[官方命令行客户端指南](https://prodocs.lceda.cn/cn/api/guide/cli.html)。

## 扩展 API

| 调用 | 返回值与用途 |
| --- | --- |
| [`eda.sys_Environment.getEditorCurrentVersion()`](https://prodocs.lceda.cn/cn/api/reference/pro-api.sys_environment.geteditorcurrentversion.html) | `string \| undefined`，当前编辑器版本。 |
| [`eda.dmt_Project.openProject(projectUuid: string)`](https://prodocs.lceda.cn/cn/api/reference/pro-api.dmt_project.openproject.html) | `Promise<boolean>`，在探测会话中打开指定工程。桌面版可传工程文件路径。 |
| [`eda.dmt_Project.waitForReady(projectUuid?: string, timeoutMs?: number)`](https://prodocs.lceda.cn/cn/api/reference/pro-api.dmt_project.waitforready.html) | `Promise<boolean>`，等待目标工程及其文档树就绪。桌面版可传工程文件路径。 |
| [`eda.dmt_Project.getCurrentProjectInfo()`](https://prodocs.lceda.cn/cn/api/reference/pro-api.dmt_project.getcurrentprojectinfo.html) | `Promise<IDMT_ProjectItem \| undefined>`，读取当前工程的属性及文档树。 |

[`IDMT_ProjectItem.data`](https://prodocs.lceda.cn/cn/api/reference/pro-api.idmt_projectitem.html) 包含板子、原理图、PCB 和面板。板子持有 `schematic` 和 `pcb`，原理图的 `page` 数组包含实际图页。节点类型见 [`EDMT_ItemType`](https://prodocs.lceda.cn/cn/api/reference/pro-api.edmt_itemtype.html)。

在 Windows V4.1.128 半离线模式实测中，临时会话建立后，本地工程仍需等待客户端发现。`probe.py` 在超时预算内重试打开。实测 `.eprj3` 工程 UUID 为其工程目录原生绝对路径的 UTF-8 SHA-256。脚本也会尝试按文件路径打开。

## 本地工程与原理图图页

2026-12-22 对照[官方 CLI 指南](https://prodocs.lceda.cn/cn/api/guide/cli.html)、在线参考和 Windows 嘉立创 EDA 专业版 V4.1.128 的 `doc api --class-name DMT_Schematic --method-name <方法>` 核实。以下图页接口均为 Beta。该版本半离线实测通过，其他版本未实机验证。

| 调用 | 返回值与用途 |
| --- | --- |
| [`eda.dmt_Schematic.getSchematicInfo(schematicUuid: string)`](https://prodocs.lceda.cn/cn/api/reference/pro-api.dmt_schematic.getschematicinfo.html) | `Promise<IDMT_SchematicItem \| undefined>`，回读所属工程、板名、图页和图页的父原理图。 |
| [`eda.dmt_Schematic.createSchematicPage(schematicUuid: string)`](https://prodocs.lceda.cn/cn/api/reference/pro-api.dmt_schematic.createschematicpage.html) | `Promise<string \| undefined>`，新图页 UUID。 |
| [`eda.dmt_Schematic.modifySchematicPageName(schematicPageUuid: string, schematicPageName: string)`](https://prodocs.lceda.cn/cn/api/reference/pro-api.dmt_schematic.modifyschematicpagename.html) | `Promise<boolean>`，改名后须等待工程树刷新并回读，英文名可能大小写归一。 |

`mode query` 读取当前模式。`open --headless true --path <file>` 打开新目录中仅含 `{}` 的 `.eprj3` 时，实测客户端会逐步生成默认板、首页、PCB 和拼板。这是特定客户端行为，官方未承诺该初始化格式。它与 [`createProject`](https://prodocs.lceda.cn/cn/api/reference/pro-api.dmt_project.createproject.html) 的空工程语义不同。仅供新建使用，禁止对已有文件写入空对象。过早操作首页可能改名失败。写操作不重试，使用 `waitForReady` 和限时回读，再以新会话复核。对每张已保存图页调用 `format validate --file <页.esch2>`，同时检查外层及返回值中的 `ok`。格式校验不覆盖电气连接。

## 原理图器件放置与回读

2026-12-22 对照[调用说明](https://prodocs.lceda.cn/cn/api/guide/invoke-apis.html)、[扩展 API 参考](https://prodocs.lceda.cn/cn/api/reference/pro-api.html)和嘉立创 EDA V4.1.128 的 `doc api --class-name <类名> --method-name <方法名>` 核实。在 Windows 半离线模式实测。以下均省略 `eda.`，表内给出脚本使用的重载。CLI 采用 `invoke --code-file <临时脚本> --args <JSON>`，以免整板参数超出命令行长度限制。

| 调用 | 返回值及实测说明 |
| --- | --- |
| [`lib_Device.getByLcscIds(lcscIds: string, libraryUuid?: string, allowMultiMatch?: T)`](https://prodocs.lceda.cn/cn/api/reference/pro-api.lib_device.getbylcscids.html) | 传单个编号、`undefined`、`true` 后为 `Promise<ILIB_DeviceSearchItem[]>`，筛选精确匹配并检查唯一性。全离线无系统库。 |
| [`lib_Symbol.getGeometry(symbolUuid: string, libraryUuid: string, subPartName?: string)`](https://prodocs.lceda.cn/cn/api/reference/pro-api.lib_symbol.getgeometry.html) | `Promise<ILIB_SymbolGeometry \| undefined>`，读取符号与引脚编号。必须有库 UUID。 |
| `dmt_EditorControl.openDocument(documentUuid: string, splitScreenId?: string)`、`activateDocument(tabId: string)`、[`waitForDocumentReady(documentUuidOrTabId: string, timeoutMs?: number)`](https://prodocs.lceda.cn/cn/api/reference/pro-api.dmt_editorcontrol.waitfordocumentready.html) | 前者返回 `Promise<string \| undefined>`，后两者返回 `Promise<boolean>`。逐页打开、激活并等待就绪。 |
| `dmt_SelectControl.getCurrentDocumentInfo()` | 异步读取 `IDMT_EditorDocumentItem`，核对 `uuid` 和 `parentProjectUuid`。 |
| `sch_PrimitiveComponent.create(component: ILIB_DeviceSearchItem, x: number, y: number, subPartName?: string, rotation?: number, mirror?: boolean, addIntoBom?: boolean, addIntoPcb?: boolean)` | 异步取得 `ISCH_PrimitiveComponent`，失败停止。系统库查找结果须有库标识。实测传入 90° 和 270° 时，画布分别回读 270° 和 90°，放置表按画布角度填写，脚本转换。 |
| [`sch_PrimitiveComponent.modify(primitiveId: string, property: ISCH_PrimitiveComponentModifyOptions)`](https://prodocs.lceda.cn/cn/api/reference/pro-api.sch_primitivecomponent.modify.html) | `Promise<ISCH_PrimitiveComponent \| undefined>`，用 `designator` 指定位号，修改后重新获取。 |
| `sch_PrimitiveComponent.getAll(componentType?: ESCH_PrimitiveComponentType, allSchematicPages?: boolean)` | `Promise<ISCH_PrimitiveComponent[]>`。逐页传 `"part", false`，不假设未打开的页已加载。 |
| [`sch_PrimitiveComponent.getAllPinsByPrimitiveId(primitiveId: string)`](https://prodocs.lceda.cn/cn/api/reference/pro-api.sch_primitivecomponent.getallpinsbyprimitiveid.html) | 异步取得引脚数组。保留 `pinNumber`、`pinName`、`pinType`、`x`、`y` 和 `rotation`，缺失引脚阻塞。 |
| [`sch_Document.checkComponentOverlaps()`](https://prodocs.lceda.cn/cn/api/reference/pro-api.sch_document.checkcomponentoverlaps.html) | `Promise<ISCH_DocumentComponentOverlapResult>`，V4.1.118 起提供。检查当前页包围盒相交和漏检项。 |
| [`sch_Document.save()`](https://prodocs.lceda.cn/cn/api/reference/pro-api.sch_document.save.html) | `Promise<boolean>`，无头会话中返回成功仍需独立重开核对落盘。 |

`ISCH_PrimitiveComponent` 的无参 getter 使用 `getState_` 前缀。字符串字段有 `PrimitiveId`、`Designator`、`ManufacturerId`、`SupplierId`，后三者需检查缺失。数值字段为 `X`、`Y`、`Rotation`，布尔字段为 `Mirror`、`AddIntoBom`、`AddIntoPcb`。通过 `Component`、`Symbol`、`Footprint` 读取库对象标识。来源库 UUID 与工程库 UUID 可能不同，分别记录并对比同一工程保存前后结果。

## 原理图导线与网表回读

2026-12-23 核实[官方指南](https://prodocs.lceda.cn/cn/api/guide/)、[调用说明](https://prodocs.lceda.cn/cn/api/guide/invoke-apis.html)、[API 参考](https://prodocs.lceda.cn/cn/api/reference/pro-api.html)与桌面版 `doc api --class-name SCH_PrimitiveWire --method-name create`。以下调用已在 Windows 嘉立创 EDA 专业版 V4.1.128 半离线模式实测。

- `eda.sch_PrimitiveWire.create(line: number[] | number[][], net?: string, color?: string | null, lineWidth?: number | null, lineType?: ESCH_PrimitiveLineType | null)` 异步返回导线对象，取得失败时停止。同页同网的相连折线作为一组传入，端点使用实际引脚坐标。交叉本身无法证明连通。分支落在主干上时需回读拆段和导出结果。
- `eda.sch_PrimitiveWire.getAll(net?: string | string[]): Promise<ISCH_PrimitiveWire[]>` 读取当前页。用 `getState_Net(): string`、`getState_Line(): number[] | number[][]` 核对网络及线段。实测连续拐角和分支可能返回分别成对的起止坐标，按同一页、网络和轴合并区间比较。
- [`eda.sch_ManufactureData.getNetlistFile(fileName?: string, netlistType?: ESYS_NetlistType): Promise<File | undefined>`](https://prodocs.lceda.cn/cn/api/reference/pro-api.sch_manufacturedata.getnetlistfile.html) 在新会话中打开全部目标图页后传 `"JLCEDA"`，用 `File.text()` 读取专业版网表。实测为 JSON 2.0.0。使用画布重建结果，必须验证位号、引脚、网络和 NC。

2026-12-23 补测 Windows V4.1.128 同页同名网络。分别调用 `eda.sch_PrimitiveWire.create(lines, net)` 创建互不接触的同名导线，各自返回独立的图元 ID 和可见 `Name` 属性。重开后 `getState_Line()` 可按线段检查标签锚点，专业版导出网表将同名端点列在相同网络。仅凭图面或同名文本无法证明实际连接，必须核对网表。跨版本行为未实机验证。

## 原理图文字与网络标签

2026-12-23 复核官方指南、调用说明、API 参考和国内桌面专业版 V4.1.128 的 `doc api --class-name SCH_PrimitiveAttribute`。以下均为 Beta，其他版本未实机验证。

- [`eda.sch_PrimitiveAttribute.getAll(parentPrimitiveId?: string): Promise<Array<ISCH_PrimitiveAttribute>>`](https://prodocs.lceda.cn/cn/api/reference/pro-api.sch_primitiveattribute.getall.html) 不传参数时查询当前页。用 `getState_ParentPrimitiveId()` 匹配器件或导线，`getState_PrimitiveId()` 取得属性 ID。读取 `getState_Key()`、`getState_Value()`、`getState_KeyVisible()` 和 `getState_ValueVisible()`。实测器件名称可能是 `={Value}`，保留表达式，估宽时引用同一器件的属性值。
- [`eda.sch_PrimitiveAttribute.modify(primitiveId: string | ISCH_PrimitiveAttribute, property: ISCH_PrimitiveAttributeModifyOptions): Promise<ISCH_PrimitiveAttribute | undefined>`](https://prodocs.lceda.cn/cn/api/reference/pro-api.sch_primitiveattribute.modify.html) 仅传 `x`、`y`、`rotation`、`fontSize` 和 [`alignMode`](https://prodocs.lceda.cn/cn/api/reference/pro-api.esch_primitivetextalignmode.html)。坐标和字号单位为 10 mil。对齐枚举按左、中、右分列，每列按上、中、下排列，取值 1 至 9。修改后重新查询，核对 `getState_X()`、`getState_Y()`、`getState_Rotation()`、`getState_FontSize()`、`getState_AlignMode()`。
- V4.1.128 实测创建具名导线会自动生成可见 `Name` 属性。保存前 `sch_PrimitiveWire.getAll()` 可能仍为空，使用 `create` 返回对象的 `getState_PrimitiveId()` 匹配该属性。此时额外调用 `eda.sch_PrimitiveAttribute.createNetLabel(x: number, y: number, net: string)` 会重复显示标签。
- 实验性图面复核可用 [`eda.sch_Document.renderRegion(options: ISCH_DocumentRenderRegionOptions): Promise<TSCH_SourceResult<File>>`](https://prodocs.lceda.cn/cn/api/reference/pro-api.sch_document.renderregion.html)。已打开的工程用 `projectId`、`schematicName`、`pageName`、`region`、`width` 和 `format` 指定区域，文件在会话内读取。仅用于开发核对，不作为生产验收依据。

## 原理图非连接标记

2026-12-23 核对官方指南、调用说明、API 参考及 Windows 专业版 V4.1.128 的 `doc api`。以下为 Beta 接口，其他版本未实机验证。

- [器件引脚](https://prodocs.lceda.cn/cn/api/reference/pro-api.isch_primitivecomponentpin.html)由上表的 `getAllPinsByPrimitiveId` 返回。本机回读 `primitiveId` 为完整引脚 ID，`noConnected` 为布尔值。不要按引脚号拼接 ID。
- [`eda.sch_SourcePin.setNoConnect(options: ISCH_SourcePinNoConnectOptions): Promise<TSCH_SourceResult<ISCH_SourcePinNoConnectResult>>`](https://prodocs.lceda.cn/cn/api/reference/pro-api.sch_sourcepin.setnoconnect.html) 自 V4.1.116 提供。传 `projectId`、`schematicName`、`pageName`、器件的 `primitiveId`、引脚的 `pinId` 和 `noConnect: true`。标记是引脚属性。核对 `ok`、`value.primitiveId`、`value.pinId` 和 `value.noConnect`，写入成功仍需等落盘和画布同步。
- [`eda.sch_SourceDocument.waitForPersistReady(options: ISCH_SourceIdentity & ISCH_SourceDocumentWaitPersistOptions): Promise<TSCH_SourceResult<{ waitedMs: number, pendingDocs: string[] } | { notApplicable: true, waitedMs: number }>>`](https://prodocs.lceda.cn/cn/api/reference/pro-api.sch_sourcedocument.waitforpersistready.html) 自 V4.1.106 提供。版本差异记录（2026-12-23）　网页签名如上，V4.1.128 本机 CLI 将标识参数列为 `{ projectId: string }`，本机实测传 `projectId` 和 `timeoutMs` 可等待整个工程落盘。检查 `ok`，本流程只处理文件夹工程，不接受 `value.notApplicable` 或仍有待落盘文档。
- [`eda.sch_Document.waitForAllDocsConsistent(params?: ISCH_DocumentWaitForAllDocsConsistentParams): Promise<ISCH_DocumentWaitForAllDocsConsistentResult>`](https://prodocs.lceda.cn/en/api/reference/pro-api.sch_document.waitforalldocsconsistent.html) 自 V4.1.118 提供。原理图画布激活时传 `{timeoutMs}`。所有写入完成后等待一次，要求 `ok` 为真，再回读画布。与磁盘等待分别检查。

## 原理图 ERC

2026-12-23 核对[原理图规则检查类](https://prodocs.lceda.cn/cn/api/reference/pro-api.sch_drc.html)、[违规图元](https://prodocs.lceda.cn/cn/api/reference/pro-api.isch_drcerrorprimitive.html)和 Windows 专业版 V4.1.128 的 `doc api --class-name SCH_Drc --method-name check`。原理图电气检查使用 Beta 接口 `eda.sch_Drc`。

- `eda.sch_Drc.check(strict: boolean, userInterface: boolean, includeVerboseError: true): Promise<Array<ISCH_DrcError>>`。传 `true, false, true` 读取整份当前原理图的违规组。保留 `type`、`rule` 和 `primitives`。实测 `CHECKFLOATPIN` 以 `sheet` 标识图页，`designator` 是位号，`name` 是引脚号。
- `eda.sch_Drc.check(strict: boolean, userInterface: boolean, includeVerboseError: false): Promise<boolean>`。传 `true, false, false`，有警告也返回 false。依赖画布，使用新会话打开所有目标图页后检查，再复用上文的网表导出接口。
- 版本差异记录（2026-12-23）　[英文详细模式文档](https://prodocs.lceda.cn/en/api/reference/pro-api.sch_drc.check_1.html)标注 V4.2，国内版 V4.1.128 本机文档和双页实测已提供明细。其他版本未实机验证。明细缺失或与布尔结果矛盾时停止，不降级为仅检查网表。

## PCB 同步、板框与默认规则

2026-12-23 核对[官方参考](https://prodocs.lceda.cn/cn/api/reference/pro-api)、[调用说明](https://prodocs.lceda.cn/cn/api/guide/invoke-apis)及 Windows 专业版 V4.1.128 的 `doc api --class-name <类名> --method-name <方法名>`。以下省略 `eda.`。板框及规则字段按该版本实测，其他版本未实机验证。

- 版本差异记录　[在线 importChanges](https://prodocs.lceda.cn/cn/api/reference/pro-api.pcb_document.importchanges.html) 列出 `pcb_Document.importChanges(uuid?: string): Promise<boolean>`。V4.1.128 随附 CLI 文档另列可选第二参数 `force?: boolean`。仅在新副本的空 PCB 上执行 `importChanges(undefined, true)`，导入同板原理图并等待完成。检查 `pcb_Document.save(): Promise<boolean>` 后在新会话重开核对，失败不得重放。
- `pcb_PrimitiveComponent.getAll(layer?: TPCB_LayersOfComponent, primitiveLock?: boolean): Promise<Array<IPCB_PrimitiveComponent>>`。对每个实例调用 `getState_Designator()`、`getState_SupplierId()`、`getState_Footprint()`、`getState_Pads()`。封装 UUID 比对同一工程的原理图网表，封装名与物料号比对 BOM。另用 [pcb_Net.getNetlist(type?: ESYS_NetlistType): Promise<string>](https://prodocs.lceda.cn/cn/api/reference/pro-api.pcb_net.getnetlist.html) 传入 `"JLCEDA"` 复核。
- `pcb_Layer.getAllLayers(): Promise<Array<IPCB_LayerItem>>`、[setTheNumberOfCopperLayers(numberOfLayers: TPCB_NumberOfCopperLayers): Promise<boolean>](https://prodocs.lceda.cn/cn/api/reference/pro-api.pcb_layer.setthenumberofcopperlayers.html) 和 [getStackup(): Promise<IPCB_Stackup>](https://prodocs.lceda.cn/cn/api/reference/pro-api.pcb_layer.getstackup.html)。四层样例写入后首次读取仍为两层，重开后按铜层顺序核对。
- 2026-12-24 对照 [EPCB_LayerId](https://prodocs.lceda.cn/cn/api/reference/pro-api.epcb_layerid.html) 与 Windows V4.1.128 的 `doc api` 核实，`TPCB_NumberOfCopperLayers` 接受 2 到 32 的偶数。顶层 1、底层 2，INNER_1 至 INNER_30 对应 15 至 44。对 N 层板按 1、连续 N−2 个内层、2 的顺序检查，走线回读覆盖全部铜层 ID。
2026-12-24 对照[官方多边形接口](https://prodocs.lceda.cn/cn/api/reference/pro-api.pcb_mathpolygon.createpolygon.html)及 Windows V4.1.128 的 `doc api`。开槽板框用 `[x0, y0, "L", x1, y1, …, x0, y0]` 显式闭合，不支持 Z。该客户端可能在保存时反转路径方向。官方网页允许返回 undefined，客户端文档的返回类型仅列 IPCB_Polygon，备注也提及无效输入返回 undefined。写入前检查返回值。

- `pcb_MathPolygon.createPolygon(polygon: TPCB_PolygonSourceArray): IPCB_Polygon | undefined` 使用 `["R", x, y, width, height, 0, 0]`，起点为左上角，单位 mil。板框层 11 使用 `pcb_PrimitivePolyline.create(net: string, layer: TPCB_LayersOfLine, polygon: IPCB_Polygon, lineWidth?: number, primitiveLock?: boolean): Promise<IPCB_PrimitivePolyline>`。CLI 明示该层不适用单段 Line。通过 `pcb_PrimitivePolyline.getAll(net?: string, layer?: TPCB_LayersOfLine, primitiveLock?: boolean): Promise<Array<IPCB_PrimitivePolyline>>` 和 `getState_Polygon().getSource()` 回读。
- [pcb_Drc.getCurrentRuleConfiguration(): Promise<Record<string, any> | undefined>](https://prodocs.lceda.cn/cn/api/reference/pro-api.pcb_drc.getcurrentruleconfiguration.html) 返回当前配置。仅调整以 mm 表示的单一默认走线宽度和 Track 对 Track 间距，传 `config` 给 [overwriteCurrentRuleConfiguration(ruleConfiguration: Record<string, any>): Promise<boolean>](https://prodocs.lceda.cn/cn/api/reference/pro-api.pcb_drc.overwritecurrentruleconfiguration.html)。确认重开后的实际值。规则写入与 DRC 检查分开。

2026-12-24 核实 [getStackup()](https://prodocs.lceda.cn/cn/api/reference/pro-api.pcb_layer.getstackup.html) 从 V4.1.93 提供，签名为 `eda.pcb_Layer.getStackup(): Promise<IPCB_Stackup>`。Windows V4.1.128 实测 `unit` 为 mil。`layers` 按层序排列，用 `kind` 区分 copper、dielectric 和 other，读取 `thickness`，介质另读 `permittivity`。保留 `totalThickness`，它与只计算铜层和介质的口径可能不同。当前脚本仅读取这些物理参数。

### PCB 文件格式兼容记录

2026-12-23 核实 Windows 专业版 V4.1.128 本机 `format validate --help`、`doc format --class-name TPreference` 和 `TPrimitive`。格式定义要求 `preferenceConfig` 和 `display`。该版原生 PCB 保存时会省略前者，并输出三条仅含颜色的 PRIMITIVE 记录（DRC、PROHIBITEDREGION、PARTITION，层号 0）。`eda.sys_Environment.getEditorCurrentVersion(onlySemantic?: boolean): string` 读取当前编辑器版本。

2026-12-25 对照[官方 CLI 指南](https://prodocs.lceda.cn/cn/api/guide/cli.html)和 `format validate --help`，在 Windows V4.1.140 半离线新建样例验证相同四条元数据诊断。V4.1.140 打开旧版样例仍可能保留 V4.1.128 文档头，此时禁止兼容放行。

先执行 `format validate --file <PCB>`。仅当编辑器版本和 PCB 文档头同为 4.1.128 或同为 4.1.140、实际 PCB 标识和诊断位置匹配、仅有上述 4 项 SCHEMA_REQUIRED 且无其他警告时，追加 `--lenient true` 再校验同一文件。该参数对所有缺字段全局生效，须核对两次文件摘要、文档列表、诊断条目及总数，唯一允许的变化是这 4 项从错误转成警告。保留严格报告。不得使用 `--no-schema`。

### PCB 器件几何与移动

2026-12-23 核对在线文档和 Windows V4.1.128 的 `doc api`，在半离线桌面端实测以下调用。坐标为 mil，旋转角为度。

- [PCB_Primitive.getPrimitivesBBox](https://prodocs.lceda.cn/cn/api/reference/pro-api.pcb_primitive.getprimitivesbbox.html) 为 Beta。调用 `eda.pcb_Primitive.getPrimitivesBBox(primitiveIds: Array<string | IPCB_Primitive>): Promise<IPCB_PrimitiveBBox | undefined>`，每次传单个器件 ID，读取 `minX/minY/maxX/maxY`。无有效外包框时停止。
- [PCB_PrimitiveComponent.modify](https://prodocs.lceda.cn/cn/api/reference/pro-api.pcb_primitivecomponent.modify.html) 对应 `eda.pcb_PrimitiveComponent.modify(primitiveId: string | IPCB_PrimitiveComponent, property: IPCB_PrimitiveComponentModifyOptions): Promise<IPCB_PrimitiveComponent | undefined>`。传入器件 ID 与 `{x, y, rotation}`。重新调用 `getAll()` 读取新实例，再核对保存重开结果。
- 组件实例的 `getState_PrimitiveId(): string`、`getState_Layer(): TPCB_LayersOfComponent`、`getState_PrimitiveLock(): boolean` 标识器件、层和锁定状态。`getState_X(): number`、`getState_Y(): number` 为器件锚点，`getState_Rotation(): number` 为绝对朝向。偏心封装按锚点旋转外包框。顶层标识为 1。

布局预览实验（2026-12-23，Windows V4.1.128）　随附 CLI 核实 `eda.pcb_ManufactureData.getInteractiveBomFile(fileName?: string): Promise<File | undefined>` 与 Beta 接口 `eda.sys_FileSystem.saveFileToFileSystem(uri: string, fileData: File | Blob, fileName?: string): Promise<boolean>`。仅在独立样例上试验。交互 BOM 超过 CLI 返回大小限制，直接输出到临时目录后可显示物料列表，无头浏览器中板图区域为空。脚本以重开后的实测坐标和器件外包框验收布局。

2026-12-24 在 Windows V4.1.128 用 `doc api` 复核下节的 `pcb_Drc.checkDetailed`（V4.1.93 起，beta）。布局重开也传 `{includeGroups:true}`。检查失败或明细数量不符时停止。V4.1.128 样例中，封装内图元的 DRC 对象 ID 为器件实例 ID 与嵌入封装图元 ID 拼接值。按 `.epcb2` 中的 FOOTPRINT 文档 UUID 匹配，板框层为 11。该映射为样例实测，未匹配的违规保留原始记录并阻塞。其他版本未实机验证。

2026-12-24 对照[修改折线的官方参考](https://prodocs.lceda.cn/cn/api/reference/pro-api.pcb_primitivepolyline.modify.html)和 Windows V4.1.128 的 `doc api` 核实 `eda.pcb_PrimitivePolyline.modify(primitiveId: string | IPCB_PrimitivePolyline, property: IPCB_PrimitivePolylineModifyOptions): Promise<IPCB_PrimitivePolyline | undefined>`。该版本标为 beta，客户端返回类型仅列折线实例，按官方网页同时检查空值和异常。实测传入单个外框实例与 `{polygon, primitiveLock:true}`，保留封装图元。保存重开后重新调用 `getAll` 及 `getState_Polygon().getSource()` 核对外框路径，独立检查嵌入封装与 DRC。

### PCB 逐段写入与回读

2026-12-23 对照[官方参考](https://prodocs.lceda.cn/cn/api/reference/pro-api)和 Windows V4.1.128 的 `doc api` 核实。以下省略 `eda.`。实测半离线模式，坐标和长度单位为 mil。寻路仅在 Python 本地执行。

- `IPCB_PrimitiveComponent.getAllPins(): Promise<Array<IPCB_PrimitiveComponentPad>>` 读取实际器件焊盘。使用 `getState_PadNumber()`、`getState_Net()`、`getState_X()`、`getState_Y()`、`getState_Layer()`、`getState_Pad()`、`getState_Rotation()`、`getState_Hole()`。实测层 1 为顶层，2 为底层，12 为多层。
- [PCB_PrimitiveLine.create](https://prodocs.lceda.cn/cn/api/reference/pro-api.pcb_primitiveline.create.html) 使用 `pcb_PrimitiveLine.create(net: string, layer: TPCB_LayersOfLine, startX: number, startY: number, endX: number, endY: number, lineWidth?: number, primitiveLock?: boolean): Promise<IPCB_PrimitiveLine | undefined>`。用 `pcb_PrimitiveLine.getAll()` 读取网络、层、线宽及起止坐标，编辑器可能拆分或合并共线段。
- `pcb_PrimitiveVia.create(net: string, x: number, y: number, holeDiameter: number, diameter: number, viaType?: EPCB_PrimitiveViaType, designRuleBlindViaName?: string | null, solderMaskExpansion?: IPCB_PrimitiveSolderMaskAndPasteMaskExpansion | null, primitiveLock?: boolean): Promise<IPCB_PrimitiveVia | undefined>`。使用前五个参数创建通孔。`pcb_PrimitiveVia.getAll()` 回读网络、坐标、孔径和外径，实测精度 0.1 mil。
- `pcb_Document.getRatlines(options?: IPCB_RatlineQueryOptions): Promise<{items: Array<IPCB_Ratline>, nextCursor?: string, hasMore: boolean, total?: number}>` 返回飞线。默认单页 200 条，当前拒绝未完整返回的结果。`pcb_Drc.checkDetailed(options?: IPCB_DrcCheckDetailedOptions): Promise<IPCB_DrcResult>` 传 `{includeGroups:true}`。检查 state、failedItems、totalCount 和 violations。V4.1.93 起提供两接口。违规位置为 mil，明细中的 minDistance 和 clearance 为 10 mil。

### 嘉立创 PCB 原生布线作业

2026-12-25 对照官方参考和 Windows V4.1.140 的 `doc api` 核实。以下为 `eda.pcb_Document` 的 Beta 接口，客户端注明 V4.1.79 起提供。仅在已激活的目标 PCB 副本执行。

- [startAutoRouting](https://prodocs.lceda.cn/cn/api/reference/pro-api.pcb_document.startautorouting.html) 的签名为 `startAutoRouting(props?: IPCB_AutoRoutingProps): Promise<ISYS_JobHandle>`。[参数](https://prodocs.lceda.cn/cn/api/reference/pro-api.ipcb_autoroutingprops.html)使用 `RoutingNets` 指定网名数组、`layers` 指定启用的信号层、`existingPrimitiveMode: "keep"` 保留已有走线和过孔、`optimization: 0` 速度优先。禁用会忽略该网络和层范围的极速模式。
- [getAutoJobStatus](https://prodocs.lceda.cn/cn/api/reference/pro-api.pcb_document.getautojobstatus.html) 的签名为 `getAutoJobStatus(jobId: string): Promise<ISYS_JobStatus | undefined>`。轮询 queued、running，仅接受同一作业 completed 且无错误及部分提交标志。状态缺失或失败时阻塞。
- [cancelAutoJob](https://prodocs.lceda.cn/cn/api/reference/pro-api.pcb_document.cancelautojob.html) 的签名为 `cancelAutoJob(jobId: string): Promise<boolean>`。返回 true 只表示已发起取消。取消分支未实机验证。

### PCB 内层铺铜

2026-12-24 对照官方参考和 Windows V4.1.128 的 `doc api` 核实，省略 `eda.`。以下 beta 接口在半离线模式实测。

- [创建边框](https://prodocs.lceda.cn/cn/api/reference/pro-api.pcb_primitivepour.create.html) 使用 `pcb_PrimitivePour.create(net: string, layer: TPCB_LayersOfCopper, complexPolygon: IPCB_Polygon, pourFillMethod?: EPCB_PrimitivePourFillMethod, preserveSilos?: boolean, pourName?: string, pourPriority?: number, lineWidth?: number, primitiveLock?: boolean): Promise<IPCB_PrimitivePour | undefined>`。矩形由 `pcb_MathPolygon.createPolygon` 生成，传入 `'solid', false`。
- [重建](https://prodocs.lceda.cn/cn/api/reference/pro-api.pcb_primitivepour.rebuildallcopperregions.html) 使用 `pcb_PrimitivePour.rebuildAllCopperRegions(): Promise<Array<IPCB_PrimitivePoured>>`。仅在无既有铺铜的新布线副本中执行。
- `pcb_PrimitivePour.getAll(net?: string, layer?: TPCB_LayersOfCopper, primitiveLock?: boolean): Promise<Array<IPCB_PrimitivePour>>` 枚举边框。回读 `getState_Net()`、`getState_Layer()`、`getState_ComplexPolygon().getSource()`、`getState_PourFillMethod()`、`getState_PreserveSilos()`。
- 2026-12-25 核对 V4.1.140 目标环境的[填充区域](https://prodocs.lceda.cn/cn/api/reference/pro-api.ipcb_primitivepouredpourfill.html)。`IPCB_PrimitivePouredPourFill` 提供 `fill: boolean`、`lineWidth: number`、`path: IPCB_ComplexPolygon`。[getSource()](https://prodocs.lceda.cn/cn/api/reference/pro-api.ipcb_complexpolygon.getsource.html) 返回 `TPCB_PolygonSourceArray | Array<TPCB_PolygonSourceArray>`，单个轮廓会省略最外层数组。仅启用参考平面检查时读取轮廓。
- [单多边形源数组](https://prodocs.lceda.cn/cn/api/reference/pro-api.tpcb_polygonsourcearray.html)通用说明采用 SVG 坐标。2026-12-25 Windows V4.1.140 半离线四层矩形样板的实际填充路径与此处其他图元 Y 同向，坐标乘 10 后与 mil 对齐，四边各内缩 4 mil。两段同向 180° ARC 组成圆形避空，圆心与异网过孔重合。仅适用于该填充读数，勿套用到其他接口。
- [关联填充](https://prodocs.lceda.cn/cn/api/reference/pro-api.ipcb_primitivepour.getcopperregion.html) 使用 `IPCB_PrimitivePour.getCopperRegion(): Promise<IPCB_PrimitivePoured | undefined>`。核对层号及 `getState_PourPrimitiveId()` 与边框 ID，再用 [getState_PourFills()](https://prodocs.lceda.cn/cn/api/reference/pro-api.ipcb_primitivepoured.getstate_pourfills.html) 读取 `Array<IPCB_PrimitivePouredPourFill>`。

## 自动排版几何

2026-12-22 复核[符号几何接口](https://prodocs.lceda.cn/cn/api/reference/pro-api.lib_symbol.getgeometry.html)并在 V4.1.128 半离线模式实测。排版复用上表两个查库接口。`getGeometry` 自 V4.1.91 提供，读取 `fullBBox.minX/minY/maxX/maxY`，各引脚的 `pinNumber`、`x`、`y` 和 `side` 均相对符号锚点解释。排版只旋转不镜像，画布回读角为 90° 时局部偏移 `(x,y)` 转为 `(-y,x)`。引脚偏移不取整。图框工作区是针对默认 A4 的预留区域，未从 API 自动识别任意图框。

## 系统器件库

2026-12-18 核实并在 Windows 嘉立创 EDA 专业版 V4.1.128 实测。以下接口均为 Beta，其他版本未实机验证。

- [关键词检索](https://prodocs.lceda.cn/cn/api/reference/pro-api.lib_device.search.html) 使用 `eda.lib_Device.search(key: string, libraryUuid?: string, classification?: ILIB_ClassificationIndex | Array<string>, symbolType?: ELIB_SymbolType, itemsOfPage?: number, page?: number): Promise<Array<ILIB_DeviceSearchItem>>`。仅用于寻找候选。
- [属性检索](https://prodocs.lceda.cn/cn/api/reference/pro-api.lib_device.searchbyproperties.html) 使用 `eda.lib_Device.searchByProperties(properties: ILIB_DevicePropertiesForSearch, libraryUuid?: string, classification?: Array<string>, symbolType?: ELIB_SymbolType, itemsOfPage?: number, page?: number): Promise<Array<ILIB_DeviceSearchItem>>`。传入 `{supplierId: "C1523"}` 后再检查 `otherProperty["Supplier Part"]`。检索回退时过滤条件可能改变。

实测关键词结果含 `footprintName`、`footprintUuid`，按编号检索时还需处理 `footprint.name`、`footprint.uuid`。订货型号和封装取 `otherProperty` 中的 `Manufacturer Part` 和 `Supplier Footprint`。库初始化时仅对 `DOCUMENT_NOT_READY` 有限重试。实测样本未带库存和单价。另见[官方 BOM 预览与价格说明](https://prodocs.lceda.cn/cn/schematic/bom-preview-and-price/)。
