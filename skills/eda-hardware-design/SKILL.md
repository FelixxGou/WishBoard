---
name: eda-hardware-design
description: "This skill should be used when the user wants to use 嘉立创EDA、立创EDA or EasyEDA Pro for hardware design or project inspection involving 原理图、PCB、布线、网表、DRC、ERC、选型 or BOM."
license: MIT
---

# EDA 硬件设计

本 Skill 提供嘉立创 EDA 专业版工程探测和原理图网表语义校验。

## 工程探测

1. 从 Skill 目录运行 `python scripts/probe.py --help` 查看参数。直接运行可查询桌面端版本。
2. 用户给出本地工程文件时，运行 `python scripts/probe.py --project "<工程文件路径>"` 读取图页。客户端未加入 `PATH` 时用 `--eda` 指定可执行文件。
3. 按退出码和 JSON 的 `ok` 判断探测是否成功。报告版本和图页，失败时报告具体错误。

查 CLI 命令和扩展 API 签名时读取 [API 速查](references/api-quickref.md)。

## 网表校验

1. 读取[网表校验指南](references/netlist-check.md)，将用户的连接要求整理为 JSON。用同一导出范围的完整器件位号，以及待核对的网络端点和 NC 引脚，请用户确认需求书。
2. 取得覆盖所需图页的原理图 `.enet` 导出文件。运行 `python scripts/netlist_check.py --requirements "<需求书路径>" --netlist "<网表路径>"`。
3. 根据退出码和 JSON 报告位号与数量差异、引脚的预期和实际网络，以及无法核对的输入。跨页网络的端点写在同一个网络下。

## 后续阶段的约束

- 需求书确认、任务列表批准、交付签字是三个独立的人工作业卡点。
- DRC 与 ERC 之外，校验还应核对网表语义，包括引脚、跨页网络、NC 和器件数量。
- 工程路径仅在运行时提供。密钥、工程文件和生成产物保存在仓库外。
