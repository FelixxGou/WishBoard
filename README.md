# WishBoard
一个由大模型驱动的硬件设计 Agent：用户用自然语言描述需求，系统通过对话澄清需求，生成结构化任务列表，驱动嘉立创EDA专业版完成器件选型、原理图绘制、PCB Layout，并在每个环节执行机器校验与人工复核，最终交付可生产文件。

## Skill 骨架

各客户端均从 [skills/eda-hardware-design/SKILL.md](skills/eda-hardware-design/SKILL.md) 所在目录安装 Skill，并保留相对目录结构。本版支持 EDA 探测和原理图网表语义校验。

> This skill should be used when the user wants to use 嘉立创EDA、立创EDA or EasyEDA Pro for hardware design or project inspection involving 原理图、PCB、布线、网表、DRC、ERC、选型 or BOM.

### Codex

将 `skills/eda-hardware-design/` 整个目录安装到项目根目录的 `.agents/skills/eda-hardware-design/`，然后在项目中打开 Codex。输入 `$eda-hardware-design` 可显式调用。

- Tested on：Windows、Codex CLI `0.178.0-alpha.5`。临时安装后，Codex 从仓库级目录发现并启用 Skill。用本地测试端点确认显式调用会将 `SKILL.md` 正文交给模型。
- 用户已在登录后的 Codex 会话中验收自然语言自动触发。

## EDA 探测

- Python 3.10+，仅使用标准库。
- [嘉立创 EDA 专业版桌面客户端](https://prodocs.lceda.cn/cn/api/guide/cli.html) V4.1.70+。将 `lceda-pro`（国内版）或 `easyeda-pro`（国际版）放入 `PATH`，也可用 `--eda` 指定可执行文件。
- Tested on：Windows、Python 3.11、嘉立创 EDA 专业版 V4.1.128（半离线模式、本地 `.eprj3`）。

```shell
python skills/eda-hardware-design/scripts/probe.py --help
python skills/eda-hardware-design/scripts/probe.py
python skills/eda-hardware-design/scripts/probe.py --project "<工程文件路径>"
```

成功时标准输出为 JSON，包含 `ok`、`version`、`project` 和 `pages`。`--project` 接受本地 `.eprj`、`.eprj2` 或 `.eprj3` 工程文件。探测会临时打开工程并列出原理图图页、PCB 和拼板。只查询版本时 `project` 为 `null`，`pages` 为空。失败时返回非零退出码，运行错误以 JSON 写入标准错误。

实机验收覆盖版本查询，以及用 EDA 自建的空白 `.eprj3` 工程核对工程标识和三类图页。旧版等待分支、国际版以及 `.eprj`、`.eprj2` 工程未实机验证。

## 网表语义校验

需要 Python 3.10+、已确认的需求书 JSON 和嘉立创 EDA 专业版导出的原理图 `.enet`（网表格式 `2.0.0`）。校验脚本可离线运行。需求书格式和导出范围见[网表校验指南](skills/eda-hardware-design/references/netlist-check.md)。

```shell
python skills/eda-hardware-design/scripts/netlist_check.py --help
python skills/eda-hardware-design/scripts/netlist_check.py --requirements "<需求书路径>" --netlist "<网表路径>"
```

Tested on Windows 和 Python 3.11。已通过嘉立创官方简单网表和复杂样例的连接数据校验，复杂样例覆盖 496 个器件和 214 个 NC 引脚。实际双页工程从 EDA 导出到 Codex 报告的流程待实机验收。
