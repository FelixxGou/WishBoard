---
name: eda-hardware-design
description: "This skill should be used when the user wants to design a circuit board, turn a hardware idea into testable requirements (硬件需求澄清、设计需求书), plan hardware tasks and dependencies (硬件任务规划、任务列表批准), or use 嘉立创EDA、立创EDA or EasyEDA Pro for 原理图、PCB、布线、网表、DRC、ERC、选型、BOM or project inspection."
license: MIT
---

# EDA 硬件设计

根据用户意图进入需求澄清、任务规划、器件选型与 BOM、工程探测或网表校验。只查料、查版本、查图页或核对已有清单时直接进入对应流程。
用用户的语言说清结论、影响和需要决定的事。避免反复介绍技能、脚本和内部流程，接受意思明确的自然回答，无需指定回复口令。

## 需求澄清

1. 用户描述板卡想法、提出设计变更或要求整理硬件需求时，读取[需求澄清指南](references/requirements.md)。只有构想时，先问最影响方案的 1～3 个问题。核心用途、交互和关键约束明确或已获授权后再出完整草稿。建议需经采纳才可列入需求或偏好。
2. 按[设计需求书模板](assets/design-requirements.template.json)整理需求和逐项验收条件。提交用户审阅前从 Skill 目录运行 `python scripts/requirements_check.py --requirements "<设计需求书路径>"`，也可用 `-` 从标准输入读取。
3. 校验通过后，展示带版本号的需求书和全部备注，保留原始 JSON 和脚本返回的 `brief_sha256`。等待用户明确确认这版需求书。变更时仅修改受影响内容，展示差异，重新校验并确认。

## 任务规划与批准

1. 仅使用用户确认的原版需求书和对应指纹。按[任务规划指南](references/task-planning.md)和[任务列表模板](assets/task-plan.template.json)生成任务。整板生产项目分开规划选型、引脚、原理图、PCB、各阶段检查和生产文件。
2. 从 Skill 目录运行 `python scripts/task_check.py --stdin`，传入含 `brief` 和 `plan` 的 JSON。指纹不一致时恢复已确认原文或重新确认变更，禁止直接替换指纹。校验通过后展示任务表、执行顺序、可并行项和阻塞原因。
3. 等待用户明确批准当前任务列表，再按依赖关系推进器件选型等工作。解除外部阻塞后重新计算顺序。任务范围、依赖或验收条件变更时，重新校验并申请批准。

## 器件选型与初版 BOM

1. 先按[选型指南](references/part-selection.md)读取用户提供的型号、BOM、规格书或报价。区分指定料与参考料，指定料有冲突时说明影响并请用户裁决，不自行替换。
2. 任务获批且前置条件满足后，对照需求比较候选。用 `python scripts/part_search.py --keyword "<关键词>"` 查库，再用 `--lcsc` 核对立创编号。记录厂商资料依据，价格和库存未知时保留未知。
3. 按[选型模板](assets/selection.template.json)整理单板位号、选型依据和报价。运行 `python scripts/bom.py --input -`，按需附精确查询快照和用户指定清单。报告初版 BOM、待核实项和风险。脚本通过后仍需复核电气与封装兼容性。

## 工程探测

1. 从 Skill 目录运行 `python scripts/probe.py --help` 查看参数。直接运行可查询桌面端版本。
2. 用户给出本地工程文件时，运行 `python scripts/probe.py --project "<工程文件路径>"` 读取图页。客户端未加入 `PATH` 时用 `--eda` 指定可执行文件。
3. 按退出码和 JSON 的 `ok` 判断探测是否成功。报告版本和图页，失败时报告具体错误。

查 CLI 命令和扩展 API 签名时读取 [API 速查](references/api-quickref.md)。

## 网表校验

1. 读取[网表校验指南](references/netlist-check.md)，使用已确认的连接要求 JSON。需要新建时，按同一导出范围整理完整位号、网络端点和 NC 引脚，请用户确认。仅有产品级设计需求书时，先取得实际的引脚映射。
2. 取得覆盖所需图页的原理图 `.enet` 导出文件。运行 `python scripts/netlist_check.py --requirements "<连接要求路径>" --netlist "<网表路径>"`。
3. 根据退出码和 JSON 报告位号与数量差异、引脚的预期和实际网络，以及无法核对的输入。跨页网络的端点写在同一个网络下。

## 后续阶段的约束

- 需求书确认、任务列表批准、交付签字是三个独立的人工作业卡点。
- DRC 与 ERC 之外，校验还应核对网表语义，包括引脚、跨页网络、NC 和器件数量。
- 工程路径仅在运行时提供。密钥、工程文件和生成产物保存在仓库外。
