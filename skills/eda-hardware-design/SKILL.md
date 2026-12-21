---
name: eda-hardware-design
description: "This skill should be used when the user wants to design a circuit board, turn a hardware idea into testable requirements (硬件需求澄清、设计需求书), plan hardware tasks and dependencies (硬件任务规划、任务列表批准), or use 嘉立创EDA、立创EDA or EasyEDA Pro for 原理图、PCB、布线、网表、DRC、ERC、选型、BOM or project inspection."
license: MIT
---

# EDA 硬件设计

根据用户意图进入需求澄清、任务规划、器件选型与 BOM、工程探测或网表校验。只查料、查版本、查图页或核对已有清单时直接进入对应流程。
用用户的语言说清结论、影响和需要决定的事。避免反复介绍技能、脚本和内部流程，接受意思明确的自然回答，无需指定回复口令。

## 接续设计项目

在仓库外的项目目录按[项目状态与换版](references/design-state.md)管理设计。开始或恢复工作先运行 `python scripts/design_state.py --project "<项目目录>" status`，核对当前版本、待决项和失效文件。只用 `current` 中有效的文件推进设计。只做咨询、独立校验或对话草稿时无需建档。

## 需求澄清

1. 用户描述板卡想法、提出设计变更或要求整理硬件需求时，读取[需求澄清指南](references/requirements.md)。只有构想时，先问最影响方案的 1～3 个问题。核心用途、交互和关键约束明确或已获授权后再出完整草稿。建议需经采纳才可列入需求或偏好。
2. 按[设计需求书模板](assets/design-requirements.template.json)整理需求和逐项验收条件。提交用户审阅前从 Skill 目录运行 `python scripts/requirements_check.py --requirements "<设计需求书路径>"`，也可用 `-` 从标准输入读取。
3. 将明确的数量、器件形态、接口和按键用途等约束写入 `hardware`，逐项对照原文。用 `propose` 展示版本、全部备注、规则变化、受影响任务和位号。用户明确确认此版后才执行 `confirm`。即使在降本或选型中提出，改变已确认条件也须走此流程，重新规划和批准。

## 任务规划与批准

1. 仅使用用户确认的原版需求书和对应指纹。按[任务规划指南](references/task-planning.md)和[任务列表模板](assets/task-plan.template.json)生成任务。整板生产项目分开规划选型、引脚、原理图、PCB、各阶段检查和生产文件。
2. 从 Skill 目录运行 `python scripts/task_check.py --stdin`，传入含 `brief` 和 `plan` 的 JSON。指纹不一致时恢复已确认原文或重新确认变更，禁止直接替换指纹。校验通过后展示任务表、执行顺序、可并行项和阻塞原因。
3. 等待用户明确批准当前任务列表，再用 `approve` 记录此版，按依赖关系推进。解除外部阻塞后重新计算顺序。任务范围、依赖或验收条件变更时，重新校验并申请批准。

## 器件选型与初版 BOM

1. 先按[选型指南](references/part-selection.md)读取用户提供的型号、BOM、规格书或报价。区分指定料与参考料，指定料有冲突时说明影响并请用户裁决，不自行替换。
2. 任务获批且前置条件满足后，对照需求比较候选。用 `python scripts/part_search.py --keyword "<关键词>"` 查库，再用 `--lcsc` 核对立创编号。记录厂商资料依据，价格和库存未知时保留未知。
3. 按[选型模板](assets/selection.template.json)整理单板位号、角色、实测或资料支持的属性、来源和报价。禁止修改查库原始快照。所有项目版本通过 `design_state.py` 的 `bom` 生成，有待决项或仅讨论替代时使用 `--candidate`。禁止手写 CSV 充当有效 BOM。
4. 报告生效版和候选版、报价覆盖、单板及整批差价、受影响位号、外设与配套器件增减和兼容风险。核对电气、引脚、封装、结构与供货。资料不全时明确说明尚不能得出的结论。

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
- 当前尚无自动绘图和 PCB 布线能力。用 `record` 登记已复核的实际文件，探测成功、草稿或脚本执行完成都不能证明已完成设计。
- DRC 与 ERC 之外，校验还应核对网表语义，包括引脚、跨页网络、NC 和器件数量。
- 工程路径仅在运行时提供。密钥、工程文件和生成产物保存在仓库外。
