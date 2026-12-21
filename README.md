# WishBoard
面向 Codex 的嘉立创 EDA 专业版硬件设计 Skill，支持自然语言需求澄清、任务规划与批准、器件选型与初版 BOM、工程探测和原理图网表语义校验。

#嘉立创EDA AI生态热身赛

参与开发请先阅读 [开发约定](AGENTS.md)。换电脑或接续开发时，查看 [开发交接](HANDOFF.md) 中的进度、复测命令和待验收项。

## Skill 骨架

各客户端均从 [skills/eda-hardware-design/SKILL.md](skills/eda-hardware-design/SKILL.md) 所在目录安装 Skill，并保留相对目录结构。

> This skill should be used when the user wants to design a circuit board, turn a hardware idea into testable requirements (硬件需求澄清、设计需求书), plan hardware tasks and dependencies (硬件任务规划、任务列表批准), or use 嘉立创EDA、立创EDA or EasyEDA Pro for 原理图、PCB、布线、网表、DRC、ERC、选型、BOM or project inspection.

### Codex

将 `skills/eda-hardware-design/` 整个目录安装到项目根目录的 `.agents/skills/eda-hardware-design/`，或安装到用户目录的 `~/.agents/skills/eda-hardware-design/`。选一个位置即可，避免多份同名 Skill 版本不一致。然后在项目中打开 Codex。输入 `$eda-hardware-design` 可显式调用。

- Tested on：Windows、Codex CLI `0.178.0-alpha.5`。临时安装后，Codex 从仓库级目录发现并启用 Skill。用本地测试端点确认显式调用会将 `SKILL.md` 正文交给模型。
- 用户已在登录后的 Codex 会话中验收工程探测的自然语言自动触发。

## 硬件需求澄清

在 Codex 里输入「我要做一块 USB 供电的温湿度采集板，帮我梳理需求」。Skill 先问清影响方案的关键问题，再整理目标、优先级和验收条件。你采纳的建议才会写入需求书。可以直接从想法开始，工程文件和位号在后续阶段提供。

设计需求书校验使用 Python 3.10+ 标准库。可在对话中审阅，或按[模板](skills/eda-hardware-design/assets/design-requirements.template.json)将 JSON 保存到仓库外，详见[需求澄清指南](skills/eda-hardware-design/references/requirements.md)。

```shell
python skills/eda-hardware-design/scripts/requirements_check.py --help
python skills/eda-hardware-design/scripts/requirements_check.py --requirements "<设计需求书路径>"
python skills/eda-hardware-design/scripts/requirements_check.py --requirements "<新版需求书路径>" --previous "<上一版需求书路径>"
```

校验通过后，脚本返回完整需求书的 SHA-256 指纹 `brief_sha256`。Skill 将版本、原文和指纹一起记录，等你明确确认。修订时保留上一版，使用 `--previous` 可列出增删的需求编号及变更字段。指纹用于检查内容一致性，确认仍由你决定。

在 Windows、Python 3.11 和 Codex CLI `0.179.0-alpha.5.1` 上，已验证 Skill 发现、描述解析和需求书脚本。独立 Codex 会话中以 AI 电子吧唧为例，已实测自然语言自动触发、澄清、需求确认和新增裸芯片约束后的再次确认。

## 任务规划与批准

确认设计需求书后，可以说「按这版需求列出硬件任务，告诉我哪些能并行、哪些还缺资料」。Skill 会按[任务列表模板](skills/eda-hardware-design/assets/task-plan.template.json)整理任务及验收条件，校验需求覆盖和依赖，展示执行顺序与阻塞原因，等你批准后再开展选型。

任务列表须带确认时的 `brief_sha256`。整板项目用 `board_flow` 分列选型、引脚、原理图、原理图校验、叠层与规则、布局、布线、PCB 复核和生产文件九项工作。局部任务将该字段设为 `null`。旧任务列表需核对原版需求书后补齐这两个字段，重新校验并提请批准。

脚本使用 Python 3.10+ 标准库，支持文件或标准输入。退出码 `0` 表示计划可供审阅，`1` 表示需求或任务有待解决的问题，`2` 表示输入错误。指纹不符时停止排程，外部阻塞会沿依赖传递。详见[任务规划指南](skills/eda-hardware-design/references/task-planning.md)。

```shell
python skills/eda-hardware-design/scripts/task_check.py --help
python skills/eda-hardware-design/scripts/task_check.py --requirements "<设计需求书路径>" --plan "<任务列表路径>"
```

电子吧唧实测中，首次计划覆盖 7 条需求。增加裸芯片约束并确认后，Skill 重新校验了覆盖 8 条需求的计划，等待用户另行批准，未提前选型。需求书确认、任务列表批准和交付签字分别进行。

本次优化后用上述两轮输入回放，脚本均能拦截规划阶段改写的需求书。运行 `python -B -m unittest discover -s tests -v` 可复测版本一致性和整板依赖。新版对话体验、整板任务拆解与批准后的实际执行尚未在独立会话中实机验证。

## 项目版本与变更

用自然语言说明修改意图即可。例如「保留现在的双麦，先比较四麦方案的成本」。Skill 会保留生效版，单独列出候选与冲突。明确的数量、接口、按键用途和指定料按结构化规则核对。改变已确认要求时，先展示受影响的任务和位号。确认新版后，旧计划、BOM 及已登记的下游文件失效，需重新批准计划。

项目状态保存在仓库外的 `design-state.json` 和 `.wishboard/`，换电脑时连同设计文件一起迁移。下面的命令用于查看状态。提案、确认、批准、候选和文件登记见[项目状态与换版](skills/eda-hardware-design/references/design-state.md)。

```shell
python skills/eda-hardware-design/scripts/design_state.py --project "<设计目录>" status
```

## 器件选型与初版 BOM（完整流程未测试）

**真实项目全流程未测试。** 尚未用用户提供的实际清单、规格书和报价完成从选型对话到 BOM 导出的验收。

可以直接提供型号、旧 BOM、规格书或报价，说明哪些必须沿用、哪些仅供参考。例如「U1 必须用我指定的芯片，屏幕自购，其余按已批准的任务选型，按两套汇总」。Skill 会整理候选与依据。指定料冲突时会列出差异，等待你裁决。

使用 Python 3.10+ 标准库。查库需要桌面客户端，支持 `--eda`。用精确查询快照校验商城料，非商城件可离线整理。选型和文件格式见[选型指南](skills/eda-hardware-design/references/part-selection.md)和[选型模板](skills/eda-hardware-design/assets/selection.template.json)。

```shell
python skills/eda-hardware-design/scripts/part_search.py --keyword ESP32-S3 --limit 5
python skills/eda-hardware-design/scripts/part_search.py --lcsc C1523 C2913192 --output "<新查库结果路径>"
python skills/eda-hardware-design/scripts/design_state.py --project "<设计目录>" bom "<选型文件>" --catalog "<查库结果路径>" --provided "<指定料 CSV>"
```

已记录需求确认和任务批准后运行。加 `--candidate` 可独立比较候选，`--provided` 可选，用于按位号锁定指定料。校验通过后自动归档 JSON 和 CSV。保留带指纹的原始查库快照，在选型文件单列补充来源。缺价只报已报价小计和覆盖情况，库存不足会告警。价格和库存需另附带日期与来源的资料。结果用于设计复核，不下单、不修改工程。独立 `bom.py` 用于预检和旧版回放。

Windows、Python 3.11.15、Codex CLI `0.179.0-alpha.5.1` 已验证新版 Skill 发现、启用和描述解析。27 项回归测试通过。嘉立创 EDA V4.1.128 已实测精确查库和快照指纹。脚本只能核对录入的规则与属性，仍需人工核对资料、兼容性和实际设计。

已有局部验证记录。在 Windows、Python 3.11、嘉立创 EDA 专业版 V4.1.128 上核对了关键词搜索和两个 C 编号的精确查询，并用真实查询结果与模拟定制件检查了数量合并、JSON 和 CSV 导出。

## EDA 探测

- Python 3.10+，仅使用标准库。
- [嘉立创 EDA 专业版桌面客户端](https://prodocs.lceda.cn/cn/api/guide/cli.html) V4.1.70+。将 `lceda-pro`（国内版）或 `easyeda-pro`（国际版）放入 `PATH`，也可用 `--eda` 指定可执行文件。
- Tested on：Windows、Python 3.11、嘉立创 EDA 专业版 V4.1.128（半离线模式、本地 `.eprj3`）。

```shell
python skills/eda-hardware-design/scripts/probe.py --help
python skills/eda-hardware-design/scripts/probe.py
python skills/eda-hardware-design/scripts/probe.py --project "<工程文件路径>"
python skills/eda-hardware-design/scripts/probe.py --project "<工程文件路径>" --require-schematic
```

成功时标准输出为 JSON，包含 `ok`、`version`、`project` 和 `pages`。`--project` 接受本地 `.eprj`、`.eprj2` 或 `.eprj3` 工程文件。探测会临时打开工程并列出原理图图页、PCB 和拼板。只查询版本时 `project` 为 `null`，`pages` 为空。失败时返回非零退出码，运行错误以 JSON 写入标准错误。

实机验收覆盖版本查询，以及用 EDA 自建的空白 `.eprj3` 工程核对工程标识和三类图页。需要原理图时加 `--require-schematic`，图页不可用时有限重试并报告阻塞。新增故障处理已通过模拟测试，旧版等待分支、国际版以及 `.eprj`、`.eprj2` 工程未实机验证。

## 网表语义校验

需要 Python 3.10+、已确认的连接要求 JSON（`components`、`nets`、`nc`）和嘉立创 EDA 专业版导出的原理图 `.enet`（网表格式 `2.0.0`）。校验脚本可离线运行。连接要求格式和导出范围见[网表校验指南](skills/eda-hardware-design/references/netlist-check.md)。

```shell
python skills/eda-hardware-design/scripts/netlist_check.py --help
python skills/eda-hardware-design/scripts/netlist_check.py --requirements "<连接要求路径>" --netlist "<网表路径>"
```

Tested on Windows 和 Python 3.11。已通过嘉立创官方简单网表和复杂样例的连接数据校验，复杂样例覆盖 496 个器件和 214 个 NC 引脚。实际双页工程从 EDA 导出到 Codex 报告的流程待实机验收。
