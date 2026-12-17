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
