# 工程探测 API 速查

官方文档核实日期为 2026-12-17。官方 CLI 最低版本为 EDA V4.1.70，`waitForReady` 从 V4.1.79 提供。其余方法沿用所引官方文档的签名。文档核对与客户端运行测试分别记录。

## 桌面版 CLI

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

## 系统器件库

2026-12-18 核实并在 Windows 嘉立创 EDA 专业版 V4.1.128 实测。以下接口均为 Beta，其他版本未实机验证。

- [关键词检索](https://prodocs.lceda.cn/cn/api/reference/pro-api.lib_device.search.html) 使用 `eda.lib_Device.search(key: string, libraryUuid?: string, classification?: ILIB_ClassificationIndex | Array<string>, symbolType?: ELIB_SymbolType, itemsOfPage?: number, page?: number): Promise<Array<ILIB_DeviceSearchItem>>`。仅用于寻找候选。
- [属性检索](https://prodocs.lceda.cn/cn/api/reference/pro-api.lib_device.searchbyproperties.html) 使用 `eda.lib_Device.searchByProperties(properties: ILIB_DevicePropertiesForSearch, libraryUuid?: string, classification?: Array<string>, symbolType?: ELIB_SymbolType, itemsOfPage?: number, page?: number): Promise<Array<ILIB_DeviceSearchItem>>`。传入 `{supplierId: "C1523"}` 后再检查 `otherProperty["Supplier Part"]`。检索回退时过滤条件可能改变。

实测关键词结果含 `footprintName`、`footprintUuid`，按编号检索时还需处理 `footprint.name`、`footprint.uuid`。订货型号和封装取 `otherProperty` 中的 `Manufacturer Part` 和 `Supplier Footprint`。库初始化时仅对 `DOCUMENT_NOT_READY` 有限重试。实测样本未带库存和单价。另见[官方 BOM 预览与价格说明](https://prodocs.lceda.cn/cn/schematic/bom-preview-and-price/)。
