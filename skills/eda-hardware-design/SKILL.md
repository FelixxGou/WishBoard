---
name: eda-hardware-design
description: "This skill should be used when the user wants to design a circuit board, turn a hardware idea into testable requirements (硬件需求澄清、设计需求书), or use 嘉立创EDA、立创EDA or EasyEDA Pro for 原理图、PCB、布线、网表、DRC、ERC、选型、BOM or project inspection."
license: MIT
---

# EDA 硬件设计

根据用户意图进入需求澄清、工程探测或网表校验。只查版本、图页或已有网表时直接进入对应流程。

## 需求澄清

1. 用户描述板卡想法、提出设计变更或要求整理硬件需求时，读取[需求澄清指南](references/requirements.md)。从已有材料提取场景和约束，每轮只追问最影响设计的 1～3 个缺口。有充分信息时直接出草稿。
2. 按[设计需求书模板](assets/design-requirements.template.json)整理需求和逐项验收条件。提交用户审阅前从 Skill 目录运行 `python scripts/requirements_check.py --requirements "<设计需求书路径>"`，也可用 `-` 从标准输入读取。
3. 解决校验问题后，用用户的语言展示完整需求书，等待用户明确确认当前版本。变更后重新校验并确认。需求书确认后才可进入任务规划。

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
