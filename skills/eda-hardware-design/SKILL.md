---
name: eda-hardware-design
description: "This skill should be used when the user wants to design a circuit board, turn a hardware idea into testable requirements (硬件需求澄清、设计需求书), plan hardware tasks and dependencies (硬件任务规划、任务列表批准), review hardware project progress or pin assignments (硬件项目进度、引脚分配、引脚冲突), or use 嘉立创EDA、立创EDA or EasyEDA Pro for 原理图、PCB、布线、网表、DRC、ERC、选型、BOM or project inspection."
license: MIT
---

# EDA 硬件设计

根据用户意图进入需求澄清、任务规划、器件选型与 BOM、引脚分配、原理图工程初始化、工程探测或网表校验。只查料、查版本、查图页或核对已有清单时直接进入对应流程。
用用户的语言说清结论、影响和需要决定的事。避免反复介绍技能、脚本和内部流程，接受意思明确的自然回答，无需指定回复口令。

## 接续设计项目

先确定项目归属。新设计只用本轮材料，按[项目状态与换版](references/design-state.md)在仓库外以 `init` 创建独立目录。禁止按相似名称搜索、读取或沿用其他项目的需求与指定料。仅在用户指明接续或本会话已绑定根目录时，运行 `python scripts/design_state.py --project "<项目目录>" status`。用户要求继续但项目不明确时先问清。只做咨询、独立校验或对话草稿时无需建档。

- 一个项目始终使用同一根目录。先查资料索引，收到图纸、PDF 或供应商回复时运行 `sources` 更新出处、页码和冲突。先复查已提供的资料再追问。
- 用户说「继续」时按状态和依赖推进。问进度时执行 `report`，优先报告全部当前阻塞项，再分列候选、已有证据、未完成和实机验证。禁止用手写文档替代登记或补录批准。旧版提示 `review_legacy` 时先重新审阅。
- **每版每个环节只审阅一次。** 聊天用于澄清和摘要，不在开窗前后索取同一确认。给出脚本返回的 `review` 链接，分别以前台命令运行 `confirm --dialog` 和 `approve --dialog`。只让用户操作，禁止代点、模拟输入或批量执行。
- **留在当前轮次等待窗口结果。** 命令仍在运行时继续等待同一进程，不分离进程、不重复开窗、不以「请点完回复继续」结束。返回成功且 `recorded=true` 时简报结果并按 `next` 直接推进已授权工作。若会话中断，先核对 `status` 中同版指纹和 `decision`，已保存则继续。拒绝、关闭、失败或无交互环境时不得推进。

## 需求澄清

1. 用户描述板卡想法、提出设计变更或要求整理硬件需求时，读取[需求澄清指南](references/requirements.md)。只有构想时，先问最影响方案的 1～3 个问题。核心用途、交互和关键约束明确或已获授权后再出完整草稿。建议需经采纳才可列入需求或偏好。
2. 按[设计需求书模板](assets/design-requirements.template.json)整理需求和逐项验收条件。提交用户审阅前从 Skill 目录运行 `python scripts/requirements_check.py --requirements "<设计需求书路径>"`，也可用 `-` 从标准输入读取。
3. 将明确的数量、器件形态、接口和按键用途写入 `hardware`。用户指定料逐位号写入需求书 `specified`。有按键先用 `controls` 列出状态、触发方式、动作、禁用和恢复条件，缺口先问。用 `propose` 展示版本、备注、变更及影响。未决问题逐项澄清，禁止为了通过校验自行清空。确认此版后才规划。降本或选型改变需求时也须重新确认和批准。

## 任务规划与批准

1. 仅使用用户确认的原版需求书和对应指纹。按[任务规划指南](references/task-planning.md)和[任务列表模板](assets/task-plan.template.json)生成任务。整板生产项目分开规划选型、引脚、原理图、PCB、各阶段检查和生产文件。
2. 用 `design_state.py` 的 `plan` 生成审阅表，保留所有前置验证、并行任务和阻塞。指纹不符先恢复原文或重新确认。仅可摘要说明原表，禁止另编计划。
3. 同一字段先交叉核对全部资料，区分手册规格、参考板接法、未定位项和实测。默认冲突阻塞设计 BOM。仅用户明确选择样机验证时，按[验证指南](references/verification.md)在计划中逐项列明风险和验证任务。批准后仍须保留生产阻塞。
4. 用户批准后，依赖实际产出推进。用 `complete` 记录普通任务的证据，不能自报完成。任务范围、依赖或验收条件变更时，重新校验并申请批准。

## 器件选型与初版 BOM

1. 先按[选型指南](references/part-selection.md)读取用户提供的型号、BOM、规格书或报价。区分指定料与参考料，指定料有冲突时说明影响并请用户裁决，不自行替换。
2. 任务获批且前置条件满足后，对照需求比较候选。用 `python scripts/part_search.py --keyword "<关键词>"` 查库，再用 `--lcsc` 核对立创编号。记录厂商资料依据，价格和库存未知时保留未知。
3. 按[选型模板](assets/selection.template.json)整理单板位号、角色、实测或资料支持的属性、来源和报价。禁止修改查库原始快照。所有项目版本通过 `design_state.py` 的 `bom` 生成，有待决项或仅讨论替代时使用 `--candidate`。禁止手写 CSV 充当有效 BOM。
4. 报告生效版和候选版、报价覆盖、单板及整批差价、受影响位号、外设与配套器件增减和兼容风险。核对电气、引脚、封装、结构与供货。资料不全时明确说明尚不能得出的结论。

## 引脚分配与后续阶段

1. 关键器件查库不等于完成选型。整板发布设计 BOM 需检查配套料。缺有效 BOM、存在候选或前置任务未完成时，停在当前阶段，不编制正式引脚表。
2. 读取[分级、资料与引脚校验](references/verification.md)。按实际器件手册整理焊盘、资源、保留脚和网络，运行 `record pinout` 并使用生成的表格。列明校验范围和未核实项。
3. 整板项目进入 `schematic` 且需要新工程时，按[原理图初始化指南](references/schematic.md)核对当前引脚表版本和已有工程。用 `scripts/schematic.py` 创建并复查空白图页。已有工程只探测，失败保留现场。初始化不得登记为原理图完成。
4. 原理图和生产 BOM 还需核对网表及已登记文件。仅以相应等级已通过的记录报告进度，交付签字需单独取得。

## 工程探测

1. 从 Skill 目录运行 `python scripts/probe.py --help` 查看参数。直接运行可查询桌面端版本。
2. 用户给出本地工程文件时，运行 `python scripts/probe.py --project "<工程文件路径>"` 读取图页。客户端未加入 `PATH` 时用 `--eda` 指定可执行文件。
3. 依赖原理图的工程操作加 `--require-schematic`。检查退出码、`ok`、工程标识和目标图页。失败后报告错误、已保留的成果及恢复操作，停止相关操作。不得自行切换 KiCad 等工具或将替代格式计作嘉立创 EDA 成果。切换需用户明确授权。

查 CLI 命令和扩展 API 签名时读取 [API 速查](references/api-quickref.md)。

## 网表校验

1. 读取[网表校验指南](references/netlist-check.md)，使用已确认的连接要求 JSON。需要新建时，按同一导出范围整理完整位号、网络端点和 NC 引脚，请用户确认。仅有产品级设计需求书时，先取得实际的引脚映射。
2. 取得覆盖所需图页的原理图 `.enet` 导出文件。运行 `python scripts/netlist_check.py --requirements "<连接要求路径>" --netlist "<网表路径>"`。
3. 根据退出码和 JSON 报告位号与数量差异、引脚的预期和实际网络，以及无法核对的输入。跨页网络的端点写在同一个网络下。

## 后续阶段的约束

- 需求书确认、任务列表批准、交付签字是三个独立的人工作业卡点。
- 当前可创建空白图页，尚不自动放置器件、接线或进行 PCB 布线。用 `record` 登记已复核的实际文件，探测成功、草稿或脚本执行完成都不能证明已完成设计。
- DRC 与 ERC 之外，校验还应核对网表语义，包括引脚、跨页网络、NC 和器件数量。
- 工程路径仅在运行时提供。密钥、工程文件和生成产物保存在仓库外。
