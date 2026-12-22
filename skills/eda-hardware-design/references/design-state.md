# 项目状态与换版

## 恢复工作

新项目使用仓库外尚未占用的目录名。执行 `python scripts/design_state.py --project "<新目录>" init`，仅创建当前目录，不扫描其他工程。已有同名目录时不得自动接续。用户明确指定已有目录时才在该处运行 `status`，同一会话后续沿用选定目录。从 Skill 根目录执行以下命令。项目目录与 EDA 工程文件分开传入。由 Skill 整理 JSON 和执行命令，用户只需审阅设计与做决定。

```shell
python scripts/design_state.py --project "<项目目录>" status
python scripts/design_state.py --project "<项目目录>" report
```

- 每次继续设计先读 `current`、`pending`、`blockers`、`specified`、`stale` 和 `next`。`review_sources` 表示资料差异阻塞设计 BOM，需核实资料，或按[试制验证规则](verification.md)把适用的试制例外提交计划审阅。报告当前需求、任务、BOM 各自的版本号、候选、阻塞和下一步。版本号是项目操作序号，各文件可不同。`next` 仅提示阶段，仍需核对任务依赖和实物进度。
- `design-state.json` 索引当前版本，`.wishboard/rNNNN/` 保存当次输入、结果和状态。一起备份或迁移，保留相对路径。每次执行检查当前文件摘要，缺失或被编辑时停止并从备份恢复。摘要用于发现内容变化，无法证明操作者身份或资料真实。
- 首次用项目现有工作目录作为根，后续不得另开平行目录绕过阻塞。原始资料、证据、工程与输入按版本存放在此目录。`status` 返回当前 `progress` 路径，`report` 从已校验的状态实时生成 Markdown。项目目录仅存放设计资料，勿写入对话、凭据和私密环境配置。
- 旧版状态返回 `legacy_review_required`，只可查看旧记录或重新审阅。旧项目没有状态文件时，先找出确认原文与指定料，逐条补录硬件规则，展示差异，重新确认和批准。旧 CSV 仅作比对。不要把空状态当作用户授权。

## 需求与任务

以下示例中的每条命令分别在满足对应条件后运行。不要连续自动执行。

```shell
python scripts/design_state.py --project "<项目目录>" propose "<需求书 JSON>"
python scripts/design_state.py --project "<项目目录>" confirm "<本次 brief_sha256>" --dialog
python scripts/design_state.py --project "<项目目录>" plan "<任务列表 JSON>"
python scripts/design_state.py --project "<项目目录>" approve "<本次 plan_sha256>" --dialog
```

1. 顶层 `specified` 按位号记录所有指定件，至少提供型号或 C 编号，例如 `{"LCD1":{"mpn":"示例完整型号"}}`。尚无位号时分配临时位号并展示。无指定件时填 `{}`。每条需求写 `hardware`。将可核实的数量、功能和接口与原文一起给用户审阅。例如两颗同型号数字麦可写成以下规则。独立录音键可用单独的角色和用途属性，复用键不能算作独立键。

```json
[{"role":"mic","count":2,"same_model":true,"attributes":{"output":"digital"}}]
```

2. `role` 在同一条需求内唯一。`count` 是单板位号数，正整数代表精确数量，`null` 代表至少一个。`same_model` 可选，要求厂商和型号一致。`attributes` 是字符串键值表，按原值精确比较。型号等身份字段直接取自选型项。无适用硬件规则时写 `[]`，说明仍需人工验收的项目。脚本不从自由文本推断电气事实。
3. `propose` 校验草稿，变更时返回 `impact`，包含变化字段、需求、关联及依赖任务、直接关联位号。并列原值和新值，另核对外围、引脚和板级影响。草稿待确认期间暂停执行。用户撤回时用 `cancel`，保留原版。
4. `open_questions` 非空时返回 1，保留草稿、问题及审阅表，禁止确认。下次提交时逐条说明原问题的结论和依据。用户撤回可用 `cancel`。更改指定料时在新版需求写明变更，并在 **propose** 加 `--release MIC1`（可重复）。审阅表会显示释放位号和生效后的约束，其余指定料沿用。
5. `confirm` 只读已归档的需求提案。通过后旧计划、BOM、候选与下游文件失效。根据[任务规划](task-planning.md)整理完整任务 JSON，用 `plan` 生成同版 Markdown，展示 `review` 路径和执行顺序。用户用 `approve` 单独批准该归档版本。批准时不再传入计划文件。重排或修改任务须另行提交计划。
6. `--dialog` 从已归档 JSON 展示带目录的分组审阅页，用户点击确认或暂不通过。由 Skill 代填指纹。无 Tk 时用户可在自己的交互终端省略该选项审阅，输入 y 接受。重定向输入无效。未通过时状态不推进。记录包括时间、方式、版本和文档摘要，不作身份认证。前台等待进程退出，工具超时返回会话编号时继续轮询同一会话，不能将启动进程视作批准。成功写入且回读校验后返回 `recorded`、`decision`、`next` 和 `blockers`。同一份已生效指纹重复请求时只读回执，不开窗、不写新版本。用户拒绝、关闭或写入出错时不得继续。
7. 普通任务完成后用 `python scripts/design_state.py --project "<项目目录>" complete TASK-1 "<项目内证据文件>"` 登记独立证据。按实际编号执行。证据必须非空，先检查前置和阻塞。选型、引脚和原理图里程碑走专用命令。`completed` 不能超出已登记范围。

## BOM 与候选

```shell
python scripts/design_state.py --project "<项目目录>" bom "<选型 JSON>" --catalog "<原始精确快照>" --provided "<指定料 CSV>" --candidate --pending "待核对封装图"
python scripts/design_state.py --project "<项目目录>" bom "<选型 JSON>" --catalog "<原始精确快照>" --provided "<指定料 CSV>" --coverage "<覆盖检查 JSON>" --resolved "已按厂商封装图复核"
```

- 先按[分级、资料与引脚校验](verification.md)核对资料及覆盖情况。整板发布设计 BOM 要附 `--coverage`。首次通过校验的候选中新增的用户指定料也会持续锁定，撤回候选不会解除指定料。
- 输入见[选型指南](part-selection.md)。没有指定清单或商城件时分别省略对应选项。每版重新校验。存在候选时先处理候选，不能登记下游成果。未决问题用可重复的 `--pending` 记录，采纳前用 `--resolved` 说明解决依据。无未决项时省略这两个参数。撤回使用 `cancel`，同时有需求草稿时先撤回草稿。
- 候选独立归档，冲突的候选仅保存输入和问题清单。有效候选也不能替换当前版。用户明确采纳、全部问题解决且不改变需求后，去掉 `--candidate` 重新生成。改变需求时必须先回到需求变更。校验失败不能发布有效版。
- 读 `comparison` 核对上版和本版的数量、报价覆盖、未报价项和变更位号。只有同需求、同计划、同任务、同套数且两版报价完整才计算差价（新版减旧版）。另核对报价日期、税费、采购批量、焊接和外围成本，避免误报降本。缺报价只报已报价小计。物料、角色、属性或封装变更使已登记的下游文件失效。仅调价保留原有引脚与设计成果。
- 退出码 0 表示操作完成，仍须看阶段和警告。1 表示校验冲突或阻塞，2 表示输入、状态或文件错误。用 `status` 核对实际生效的版本与路径。

## 下游文件和故障

```shell
python scripts/design_state.py --project "<项目目录>" record pinout "<项目内引脚分配 JSON>"
python scripts/probe.py --project "<EDA 工程文件>" --require-schematic
```

按引脚、原理图、PCB 顺序，用 `record pinout`、`record schematic`、`record pcb` 登记已人工复核、按版本另存的文件。引脚表需通过冲突校验。原理图和 PCB 登记检查文件类型、存在性及摘要，内容需另行核对。不同阶段另存快照以保留字节级记录。更新上游后重新检查下游。交付签字另行取得。

依赖原理图时，工程树暂不可用或缺少原理图页会额外只读探测一次。失败后保留最后有效版本，报告具体错误和未完成阶段。检查客户端、工程文件、目标图页是否已保存，再重试。不得反复创建工程、重复写入或擅自换用其他 EDA。用户另行授权的替代格式单独标明，不能登记为本项目的嘉立创 EDA 交付物。
