# PCB 初始化与原理图同步

## 准备

仅支持单板、单份原理图、同板自带一张空白 PCB 的文件夹式 `.eprj3`。需已登记的自动布线回执、原理图级 BOM、当前 ERC 及复核证据。先用 `design_state.py --project "<项目目录>" report` 查看计划、任务 ID 和阻塞项。满足 `board_flow.placement` 的全部依赖才能执行。

向用户核实外形、尺寸、连接器位置、层叠方案和板厂工艺能力。按[模板](../assets/pcb-rules.template.json)在项目目录整理已确认的规则。示例值仅供测试。当前可设置矩形板框宽高（mm）、2 或 4 个铜层、默认走线最小/首选/最大宽度（mm）与默认走线之间的间距（mm）。板框左下角为原点。实际板厚、铜厚、介质、阻抗、过孔、异形边界、安装孔及网络专属规则另行核对。计划要求超出支持范围时停止，列出缺项。禁止用模板默认值补齐用户要求。

## 执行

从 Skill 目录运行。先检查文件，仅在规则任务验收条件全部满足且已经复核后，用计划中的真实任务 ID 登记原文件。已有同版登记时跳过登记。若已登记的任务证据不兼容，保留原记录，通过换版更新。

```shell
python scripts/pcb.py --check-rules "<项目目录>/pcb-rules.json"
python scripts/design_state.py --project "<项目目录>" complete "<board_flow.rules 对应的任务 ID>" pcb-rules.json
python scripts/pcb.py --project "<项目目录>" --plan-only
python scripts/pcb.py --project "<项目目录>"
```

前两种检查模式均可离线运行。正式同步使用半离线桌面客户端，可选 `--eda`、`--timeout`。仅在新建的 `pcb-rNNNN` 副本中导入同板原理图，保存后重开。核对实际位号、立创编号、封装名、工程内封装标识、逐焊盘网络与 NC、PCB 网表、板框、铜层和规则。仅支持焊盘编号唯一且与原理图一一对应的器件。

## 复检已有副本

已有 `wishboard-pcb.json` 且 `sync_verified` 为真时，运行 `python scripts/pcb.py --project "<项目目录>" --recheck`。脚本核对当前版本、规则、原理图图页、工程、PCB 和网表指纹，在临时副本中重开核对，针对原 PCB 文件执行格式检查。复检 JSON 通过标准输出返回，包含 `rechecked: true`。保留原回执，使用本次复检结果报告当前状态。文件已变化或缺少完整回执时停止。

## 处理结果

- 退出 0 表示相应操作通过。正式同步时查看 `wishboard-pcb.json` 和 `pcb.enet`。仍需人工复核板框、层叠和工艺适用性。
- `format.mode` 为 `editor_4.1.128` 时明确报告兼容通过。严格校验在编辑器偏好和三条颜色记录上报告缺字段，兼容检查产生 4 条警告。保留 `format.strict` 和 `format.problems`。具体匹配条件见 [API 速查](api-quickref.md)。
- 退出 1 表示 `pcb_format_review`。即使 `sync_verified` 为真，仍须报告 `format.problems`、保留副本并暂停布局。禁止手改源文件消除提示。
- 退出 2 时报告错误和保留目录。已有副本拒绝覆盖，失败写入不得重放。上游变更后按当前版本重新核对依赖。

初始化副本仅供核对。禁止用其登记已完成的布局、布线、PCB 检查或生产交付。
