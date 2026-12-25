# WishBoard
面向 Codex 的嘉立创 EDA 专业版硬件设计 Skill，支持自然语言需求澄清、任务规划与批准、资料索引、器件选型与分级 BOM、引脚分配校验、进度报告、工程探测、原理图工程初始化、自动排版、器件放置、原理图布线、ERC、网表语义校验、PCB 初始化、原理图同步、PCB 顶层器件布局、多层本地寻路和 DRC。

#嘉立创EDA AI生态热身赛

参与开发请先阅读 [开发约定](AGENTS.md)。换电脑或接续开发时，查看 [开发交接](HANDOFF.md) 中的进度、复测命令和待验收项。

## Skill 骨架

各客户端均从 [skills/eda-hardware-design/SKILL.md](skills/eda-hardware-design/SKILL.md) 所在目录安装 Skill，并保留相对目录结构。

> This skill should be used when the user wants to design a circuit board, turn a hardware idea into testable requirements (硬件需求澄清、设计需求书), plan hardware tasks and dependencies (硬件任务规划、任务列表批准), review hardware project progress or pin assignments (硬件项目进度、引脚分配、引脚冲突), or use 嘉立创EDA、立创EDA or EasyEDA Pro for 原理图、原理图自动排版、器件放置、位号避让、网络标签、原理图布线、自动接线、NC 非连接标记、PCB、PCB 自动布局、元器件布局、PCB 本地布线、走线、布线、网表、DRC、ERC、选型、BOM or project inspection.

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

新设计使用独立目录，只引用当前项目的资料。首次建档可用下面的命令创建新目录。若目录已存在，命令会停止。接续已有项目时使用 `status`，不按产品名称猜测要打开的工程。

```shell
python skills/eda-hardware-design/scripts/design_state.py --project "<尚未创建的设计目录>" init
```

正式设计用同一个项目根目录。Skill 从需求和任务 JSON 生成审阅表，不需要用户手写文件。需求提案和计划提案分别经 `propose`、`plan` 归档，确认和批准只读取对应版本。未解决的问题会保留在草稿里。指定型号从需求书的 `specified` 开始核对。

本机审阅窗口用目录和分组正文展示需求、验收、器件约束及任务依赖。含实体键的项目用 `controls` 逐个核对各状态下的短按、长按和禁用行为，见[按键与互斥状态](skills/eda-hardware-design/references/requirements.md)。

需求确认和任务批准各操作一次。Skill 在当前会话等待弹窗结果，写入并回读成功后直接按依赖继续，无需在聊天中再次确认同一版。中断后可凭同版指纹读取审批记录。关闭、拒绝或保存失败时不推进。窗口使用 Python 标准库 Tkinter 并需系统安装 Tk。无图形环境时可在本地交互终端审阅。不接受管道自动通过。审批记录用于追踪版本，不能认证用户身份。交付签字单独进行。

旧项目出现 `review_legacy` 时，先核对旧版资料，补齐指定料与硬件规则，再重新审阅需求和计划。保留历史版本，不能沿用旧版自动登记的批准。

用自然语言说明修改意图即可。例如「保留现在的双麦，先比较四麦方案的成本」。Skill 会保留生效版，单独列出候选与冲突。明确的数量、接口、按键用途和指定料按结构化规则核对。改变已确认要求时，先展示受影响的任务和位号。确认新版后，旧计划、BOM 及已登记的下游文件失效，需重新批准计划。

项目状态保存在仓库外的 `design-state.json` 和 `.wishboard/`，换电脑时连同设计文件一起迁移。下面的命令用于查看状态。提案、确认、批准、候选和文件登记见[项目状态与换版](skills/eda-hardware-design/references/design-state.md)。

```shell
python skills/eda-hardware-design/scripts/design_state.py --project "<设计目录>" status
python skills/eda-hardware-design/scripts/design_state.py --project "<设计目录>" report
```

## 器件选型与分级 BOM（完整流程未测试）

**真实项目全流程未测试。** 尚未用用户提供的实际清单、规格书和报价完成从选型对话到 BOM 导出的验收。

可以直接提供型号、旧 BOM、规格书或报价，说明哪些必须沿用、哪些仅供参考。例如「U1 必须用我指定的芯片，屏幕自购，其余按已批准的任务选型，按两套汇总」。Skill 会整理候选与依据。指定料冲突时会列出差异，等待你裁决。

使用 Python 3.10+ 标准库。查库需要桌面客户端，支持 `--eda`。用精确查询快照校验商城料，非商城件可离线整理。选型和文件格式见[选型指南](skills/eda-hardware-design/references/part-selection.md)和[选型模板](skills/eda-hardware-design/assets/selection.template.json)。

```shell
python skills/eda-hardware-design/scripts/part_search.py --keyword ESP32-S3 --limit 5
python skills/eda-hardware-design/scripts/part_search.py --lcsc C1523 C2913192 --output "<新查库结果路径>"
python skills/eda-hardware-design/scripts/design_state.py --project "<设计目录>" bom "<选型文件>" --catalog "<查库结果路径>" --provided "<指定料 CSV>" --coverage "<覆盖检查 JSON>"
```

已记录需求确认、任务批准和前置任务证据后运行。收到图纸先用 `sources` 登记版本、页码和冲突。整板设计 BOM 还需核对供电、外围、保护、连接器和装配。核心候选、初版设计、原理图、生产四个等级的输入见[校验指南](skills/eda-hardware-design/references/verification.md)。加 `--candidate` 可独立比较候选，`--provided` 可选，用于按位号锁定指定料。校验通过后自动归档 JSON 和 CSV。保留带指纹的原始查库快照，在选型文件单列补充来源。缺价只报已报价小计和覆盖情况，库存不足会告警。价格和库存需另附带日期与来源的资料。结果用于设计复核，不下单、不修改工程。独立 `bom.py` 用于预检和旧版回放。

Windows、Python 3.11.15、Codex CLI `0.180.0-alpha.5` 已验证仓库版 Skill 发现、启用和描述解析。89 项常规测试和 6 项显式启用的 EDA 实机测试分批通过。已在 Windows 上用示例数据检查 Tk 审阅窗口显示。登录后的 Codex 弹窗续接与真实整板流程未实机验证。嘉立创 EDA V4.1.128 已实测精确查库和快照指纹。脚本只能核对录入的规则与属性，仍需人工核对资料、兼容性和实际设计。

已有局部验证记录。在 Windows、Python 3.11、嘉立创 EDA 专业版 V4.1.128 上核对了关键词搜索和两个 C 编号的精确查询，并用真实查询结果与模拟定制件检查了数量合并、JSON 和 CSV 导出。

## 引脚校验与进度

有效设计 BOM 发布后，按[引脚模板](skills/eda-hardware-design/assets/pinout.template.json)整理实际封装、手册出处、资源、功能、网络和引脚方向。脚本检查已声明范围内的焊盘、GPIO、保留脚、功能和网络冲突。正式登记时再次校验并生成引脚表。原理图和生产阶段继续比对实际网表。仍需人工核对手册、电气兼容性及装配。

```shell
python skills/eda-hardware-design/scripts/pinout_check.py --bom "<当前 bom.json>" --pinout "<引脚 JSON>"
python skills/eda-hardware-design/scripts/design_state.py --project "<设计目录>" record pinout "<项目内引脚 JSON>"
```

每次有效状态更新都会归档 `progress.md`。同一资料问题合并列出候选和资料索引两个来源。未解决的差异默认阻塞设计 BOM。仅在明确选择试制方案后，可在任务计划中按问题和资料版本提交 `prototype_checks`，列出风险与验证条件。经单独批准的试制例外只适用于样机设计，仍会阻止生产 BOM。资料变更后需重新核对。用 `report` 查看当前阶段、已登记证据、阻塞和失效文件。只有候选 BOM 时不能登记正式引脚表。

## 新建原理图工程

整板计划已批准、设计 BOM 和引脚表生效且 `status` 显示 `next=schematic` 后，可从仓库根目录运行以下命令。`--project` 指向仓库外的 WishBoard 项目目录。

```shell
python skills/eda-hardware-design/scripts/schematic.py --project "<项目目录>" --name "采集板" --page "电源" --page "主控"
```

依赖 Python 3.10+ 和支持 `mode query`、`format validate` 的嘉立创 EDA 专业版桌面客户端。使用 PATH 或 `--eda` 指定程序。已在 Windows V4.1.128 半离线模式实测双页新建、关闭后重开和图页格式校验。初始化方式依赖该版本实测行为，其他版本、全离线及国际版未实机验证。

每个引脚表版本只新建一个 `eda-rNNNN` 目录，保留同名目录和已有工程。成功仅表示空白图页已保存，仍需完成器件放置、接线与复核。详见[初始化与失败恢复](skills/eda-hardware-design/references/schematic.md)。

## 原理图自动排版

初始化默认横向 A4 图页后，可以说「按功能分区自动排版，把电源部分放在电源页，右下角留白」。Skill 根据有效设计 BOM、引脚表和实时库符号几何计算图页、锚点和朝向，报告跨页网络及缺少网络信息的位号。使用嘉立创 EDA 专业版桌面客户端半离线系统库。排版阶段只生成方案。

```shell
python skills/eda-hardware-design/scripts/layout.py --project "<项目目录>" --output "layout.json"
```

可加 `--rules "<规则文件路径>"` 指定图页分组、区域、禁放区、网格与间距。输出在项目根目录，不覆盖旧文件。确认排版符合要求后，下一节的放置命令直接使用返回的 `output` 路径。详见[自动排版指南](skills/eda-hardware-design/references/layout.md)。Windows V4.1.128 半离线已实测四颗 C1523 分两页排版、旋转和回读。复杂整板、自定义图框尚未实机验证。

## 原理图器件放置

可使用自动排版结果，也可依据当前设计 BOM 和引脚表，按[放置模板](skills/eda-hardware-design/assets/placement.template.json)整理单板全部位号、图页、坐标、旋转和镜像。仅支持半离线模式下可唯一匹配的立创系统库单部件器件。无需改动原查库快照。

```shell
python skills/eda-hardware-design/scripts/place.py --project "<项目目录>" --layout "<放置表 JSON>"
```

脚本在新副本中放置器件，筛查同页重叠，关闭后重开核对实际位号、物料、朝向和引脚坐标。Windows 嘉立创 EDA 专业版 V4.1.128 半离线模式已用两张图页、两颗 C1523 实测。回执 `wishboard-placement.json` 保留库映射和引脚信息。详见[器件放置指南](skills/eda-hardware-design/references/placement.md)。封装与手册对应关系、图框边界和文字遮挡仍需人工复核。

## 原理图自动布线

放置核验通过后，Skill 根据完整的[连接要求](skills/eda-hardware-design/references/netlist-check.md)和实际引脚坐标规划直角走线，支持分支和跨页同名网络。每个引脚都需要明确所属网络或 NC。走线避开非连接标记，并为明确声明的 NC 设置引脚属性。依赖 Python 3.10+、半离线系统库和默认横向 A4 图页。

```shell
python skills/eda-hardware-design/scripts/wire.py --project "<项目目录>" --connections "<连接要求 JSON>" --plan-only
python skills/eda-hardware-design/scripts/wire.py --project "<项目目录>" --connections "<连接要求 JSON>"
```

第一条预览走线、NC 清单 `nc_markers` 和逐页标注 `labels`。第二条在新副本中布线、调整标注、标记 NC、等待落盘，重开核对导线、文字与标记，再导出 `verified.enet` 并逐引脚比较。成功回执 `wishboard-wiring.json` 含实际标记的图页、位号、引脚号、坐标与引脚 ID。设置 NC 需要支持原理图源数据写入、画布同步和落盘等待的客户端，已在 V4.1.128 实测。仍需复核图面、NC 标记和 ERC。详见[原理图布线指南](skills/eda-hardware-design/references/wiring.md)。

### 密集网络分段标注

默认同页同网连续布线。需要给电源或地就近标注时，可重复指定 `--label-net`。例如下列命令只预览，核对后去掉 `--plan-only` 执行。

```shell
python skills/eda-hardware-design/scripts/wire.py --project "<项目目录>" --connections "<连接要求 JSON>" --label-net GND --label-net 3V3 --label-net VBUS --plan-only
```

仅对连接要求中已存在的指定网络生效。检查回执的 `label_nets`、各页导线和标签，重开后再用网表核对每个引脚。空间不足时短线可以延长或转弯，为相邻标签留出位置。

### 图面可读性

可直接说「电源和主控按功能分区，右下角留白，布线时让位号和网名避开导线」。新版自动排版将分区和禁放区传到布线阶段。横向器件上方放位号、下方放名称，竖向二端器件优先将两行文字放在同一侧。多引脚器件优先在上下方标注。网名沿线段放置。走线受阻时仅在规划阶段调整网络顺序。字号和位置会写入并重开核对，文字边界由脚本估算，仍需目视复核。手工坐标表与旧排版表没有记录的分区、留白不会自动恢复。

Windows V4.1.128 半离线实测双页样例，含 4 颗 C1523 电容、2 颗 C17414 电阻、三端分支和跨页网络。重开后网表差异为零，严格 ERC 通过。另在该样例的独立副本上检查竖向器件的同侧文字和图面渲染。另用[双页多引脚测试](tests/test_complex_schematic.py)验证 48 引脚 STM32、AP2112 稳压器、Micro-USB 接口、电容和电阻，共 11 个器件、7 个网络、80 个引脚。引脚、NC 和网表比对一致，严格 ERC 通过。该样例使用模拟需求和引脚分配，仅验证绘图与连接，未验证供电、USB 通信或可生产性。

## 原理图 ERC

对已完成图面复核的自动布线工程，先登记布线回执中的工程文件，再运行检查。需要 Python 3.10+ 和支持原理图规则明细的专业版桌面客户端。Windows V4.1.128 半离线已实测，其他版本未实机验证。

```shell
python skills/eda-hardware-design/scripts/design_state.py --project "<项目目录>" record schematic "<回执中的工程路径>"
python skills/eda-hardware-design/scripts/erc.py --project "<项目目录>"
python skills/eda-hardware-design/scripts/design_state.py --project "<项目目录>" report
```

已有登记时跳过第一条。脚本打开临时副本，检查整份原理图，重新导出网表并核对全部引脚、保留脚和已声明的驱动方向。退出码 0 表示严格通过，1 表示有差异或警告，2 表示检查受阻。若只有与 NC 清单逐脚吻合的悬空警告，保留严格检查未通过的结果，在原理图检查任务中提供人工复核证据。详见[ERC 指南](skills/eda-hardware-design/references/erc.md)。

## PCB 初始化与同步

按 [PCB 初始化指南](skills/eda-hardware-design/references/pcb.md)准备并复核矩形板框、可选板边矩形开槽、铜层数、默认走线宽度与走线间距。在已登记原理图检查和规则证据的整板项目中运行。依赖 Python 3.10+、半离线桌面端和系统库。

```shell
python skills/eda-hardware-design/scripts/pcb.py --check-rules "<规则 JSON 路径>"
python skills/eda-hardware-design/scripts/pcb.py --project "<项目目录>" --plan-only
python skills/eda-hardware-design/scripts/pcb.py --project "<项目目录>"
```

已有初始化副本时，执行 `python skills/eda-hardware-design/scripts/pcb.py --project "<项目目录>" --recheck`，在临时副本上重开核验。新报告输出至标准输出，保留原工程和回执。

Windows V4.1.128 实测两层和四层矩形板，保存重开后核对 11 个器件、7 个网络和 80 个焊盘，含 37 个 NC。该版本原生保存的文件在严格模式下有 4 个元数据缺字段错误。脚本精确匹配这 4 条记录后用官方兼容模式复验，实测 0 错误、4 警告，严格报告保留在 `format.strict`。V4.1.140 仅在文档头版本也为 4.1.140 且同样四条元数据诊断精确匹配时进行兼容复验。混合版本的严格错误仍阻塞。

可在规则中填写 `edge_notches_mm`，按已确认的槽口尺寸生成一条闭合板框。槽区会自动用于器件、各信号层铜线和过孔避让。板边相对定位见[布局约束](skills/eda-hardware-design/references/pcb-layout.md)。当前支持四边直角矩形槽。单个沉板连接器可按明确指定的槽口拼接 U 形轮廓，刀具圆角及装配适用性需人工确认。Windows V4.1.128 半离线实测 30 × 20 mm 双层板，上边开槽宽 4 mm、深 8 mm，重开回读 14 段铜线、0 过孔，4 条飞线清零，DRC 通过。多边多槽仅在离线测试覆盖。

### 物理层叠与阻抗估算

在仓库根目录运行以下示例，无需启动 EDA。

```shell
python skills/eda-hardware-design/scripts/pcb.py --check-rules skills/eda-hardware-design/assets/pcb-impedance.template.json
```

[填写板厚、铜厚、介质和阻抗目标](skills/eda-hardware-design/references/pcb-impedance.md)后，检查 `physical_plan`。支持外层单端和差分微带线估算、线宽与间距反算。初始化会读取 EDA 实际层叠，发现差异返回 `pcb_stack_review` 并暂停布局。脚本不写入物理参数，存在控阻目标时普通寻路暂停。Windows V4.1.128 半离线实测，四层样例的 8 项差异在复检中复现，布局被拦截。匹配的合成对照样例通过布局预览。生产前仍需板厂确认。

支持 2 至 32 的偶数铜层。用 [`inner_layers`](skills/eda-hardware-design/references/pcb.md#多层板规划) 按顺序声明内层信号、参考地、电源或预留用途。未指定的内层默认预留。布线规则可用 `routing_layer_ids` 限制信号层。六层和八层样例已通过从双页初始化到布线登记的完整桌面测试。八层板选层 `[1, 18]`，分阶段实测重开后 22 段线、4 个通孔，15 和 20 层各一个填充，零飞线且 DRC 通过。十层至三十二层仅做离线校验。

四层板可选填 `inner_planes`，给两层内层指定参考地网和电源网。初始化前核对网名，回执中的 `stack_plan` 记录用途，`stack` 记录实测铜层。在布线规则中增加 `"plane_inset_mm": 0.6` 并填写 `via_mm` 可启用[内层铺铜](skills/eda-hardware-design/references/pcb-routing.md#内层铺铜)。数值仅供测试。限无槽口、无禁布区的矩形板，未启用时只在选定信号层寻路。阻抗和回流路径另行复核。

## PCB 元器件自动布局

可以说「将 USB 接口放到指定位置，电源和主控分区，去耦电容靠近主控，避开安装孔」。先按[布局指南](skills/eda-hardware-design/references/pcb-layout.md)核实机械尺寸与方向，准备[布局约束](skills/eda-hardware-design/assets/pcb-layout.template.json)。需要当前初始化副本、Python 3.10+ 和支持封装边界查询的专业版桌面端。

```shell
python skills/eda-hardware-design/scripts/pcb_layout.py --project "<项目目录>" --rules "<布局约束路径>" --plan-only
python skills/eda-hardware-design/scripts/pcb_layout.py --project "<项目目录>" --rules "<布局约束路径>"
```

Windows V4.1.128 半离线实测 60 × 40 mm 四层板，11 个顶层器件。支持固定锚点、按外框边定位、直角旋转、功能分区、矩形禁放区、板边与封装间距、按网络和就近要求选位。保存新副本后重开核对坐标、外包框、80 个焊盘与 7 个网络。预览列出封装自带板框。布局重开后检查 DRC，单列待布线的未连接项。遇到 `pcb_layout_review` 时暂停登记并核对机械图。通过检查并经人工复核后用返回的 `receipt` 登记布局任务。仅验证几何和连接，接口可用性、丝印、散热、去耦路径和装配仍需复核。

## PCB 布线

从已复核并登记的布局副本开始。按[本地布线指南](skills/eda-hardware-design/references/pcb-routing.md)确认网络分组、走线顺序、线宽、间距、禁布区及过孔。使用 Python 3.10+ 标准库实现八方向 A*，支持顶层走线和通孔换至其他选定信号层。嘉立创 EDA 负责读取板图、按指定坐标逐段写入、保存重开和 DRC。预览也需要桌面端。

默认 `engine` 为 `local`。可在布线 JSON 中指定 `"engine": "native"` 交给嘉立创，或指定 `"engine": "hybrid", "local_nets": ["N0", "N1"]` 保留所列网络的自主布线。网名仅作示例。先核对[规则限制与完整示例](skills/eda-hardware-design/references/pcb-routing.md#引擎选择)。原生作业 API 为 Beta，预览不启动作业，不预测原生路径。Windows V4.1.140 半离线四层板顶层四网样板两种模式均已重开验证，零飞线，DRC 通过。尚未对比复杂工程耗时。

```shell
python skills/eda-hardware-design/scripts/pcb_route.py --project "<项目目录>" --rules "<布线规则路径>" --plan-only
python skills/eda-hardware-design/scripts/pcb_route.py --project "<项目目录>" --rules "<布线规则路径>"
```

可在布线规则中启用 [参考平面检查](skills/eda-hardware-design/references/pcb-routing.md#参考平面与换层回流) `reference_check`，按指定网络核对相邻地层、实际铺铜缺口和最近回流地孔距离。预览只检查计划，写入和重开后分别检查填充轮廓。差分对可用 `max_fanout_mm` 限制最长端部扇出。未配置时保留原流程。Windows V4.1.140 四层样板实测两条顶层信号的地层覆盖和重开登记通过。换层回流距离和扇出上限仅通过离线测试。

[差分对布线](skills/eda-hardware-design/references/pcb-pairs.md)使用 [differential_pairs 模板](skills/eda-hardware-design/assets/pcb-pair.template.json)明确配对。支持两端对齐的水平或竖直主干、45° 扇出、成对通孔、主干间距及长度差检查。双层四电容样板实测底层平行段 6.8072 mm，每线约 20.285 mm，各 2 个过孔，中心线长度差为 0，重开后零飞线且 DRC 通过。只验证几何，未实测信号质量。可用 `max_detour_mm` 启用最多四段成对 45° 绕障，用 `max_tuning_mm` 启用短线多段梯形补偿。两项可联合使用。最短耦合长度按最长连续平行段验收。Windows V4.1.140 半离线实测，绕障样板最长连续段 4.3688 mm。独立补长样板的短线向外偏移 0.1016 mm 后两条中心线等长，最长连续段 6.096 mm。

Windows V4.1.128 半离线实测，六层交叉网络样板重开后在顶层和内层 16 共核对 22 段线、4 个通孔，15 和 18 层各一块填充，飞线 4 → 0，DRC 通过。四电容四层板重开后 15、16 层各有一块实心填充，14 段导线、2 个过孔，飞线从 4 降至 0，DRC 通过。格式检查保留严格模式错误，兼容模式 0 错误、4 警告。四电容双层板从 4 条飞线降至 0，重开后 12 段导线、0 个过孔，DRC 通过。STM32 四层样例的 J1 通过 [`recessed` 布局规则](skills/eda-hardware-design/references/pcb-layout.md#沉板连接器)对齐下板边，重开后外框与封装轮廓接合。9 项焊盘间距违规仍会阻塞登记。旧布局也会在布线前返回 1，保留 36 条待布飞线，未写铜。两个样例的文件格式均为兼容通过。实际阻抗、时延、回流路径及生产交付仍需另行验证。

## EDA 会话与超时

原理图初始化和画布写入前，脚本在同一会话中先只读核对工程 ID、文档树和就绪状态。就绪检查每次最多等待 30 秒，若 `--timeout` 更短则取该值，另有 CLI 通信余量。只读检查超时或未就绪时，仅在原会话成功关闭后允许换一次新会话。各阶段单独计时，`--timeout` 不代表整条流程的总时长。

2026-12-24 在 Windows V4.1.128 半离线模式下依次完成八层板和双层开槽板的桌面测试。历史超时原因仍待确认。

遇到 `Write not sent` 表示业务写入尚未发送，打开工程仍可能生成默认文件。遇到 `Outcome unknown` 表示写入已发出，客户端可能仍在执行。保留副本并检查落盘情况，不重放写入，也不要用未验证文件登记任务。关闭会话失败时停止，勿强制关闭用户窗口。

## EDA 探测

- Python 3.10+，仅使用标准库。
- [嘉立创 EDA 专业版桌面客户端](https://prodocs.lceda.cn/cn/api/guide/cli.html) 从 V4.1.70 起内置 CLI。新环境建议 V4.1.138 或更高版本，本轮实测 V4.1.140。V4.1.138 本身未实机验证。功能可用性和文件格式需逐项核验。将 `lceda-pro`（国内版）或 `easyeda-pro`（国际版）放入 `PATH`，也可用 `--eda` 指定可执行文件。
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

Tested on Windows 和 Python 3.11。已通过嘉立创官方简单网表和复杂样例的连接数据校验，复杂样例覆盖 496 个器件和 214 个 NC 引脚。Windows V4.1.128 半离线已用双页样例实测布线、重开和导出校验，覆盖 4 颗 C1523、跨页网络及 NC。ERC 实测全连接样例严格通过。双页样例的 C18.2 和 C20.1 加标记后，重开回读一致，严格 ERC 通过。复杂整板和登录后的 Codex 对话流程未实机验证。
