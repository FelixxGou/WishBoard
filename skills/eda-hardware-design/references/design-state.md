# 项目状态与换版

## 恢复工作

使用仓库外已有的设计目录。从 Skill 根目录执行以下命令。项目目录与 EDA 工程文件分开传入。由 Skill 整理 JSON 和执行命令，用户只需审阅设计与做决定。

```shell
python scripts/design_state.py --project "<项目目录>" status
```

- 每次继续设计先读 `current`、`pending`、`specified`、`stale` 和 `next`。报告当前需求、任务、BOM 各自的版本号、候选、阻塞和下一步。版本号是项目操作序号，各文件可不同。`next` 仅提示阶段，仍需核对任务依赖和实物进度。
- `design-state.json` 索引当前版本，`.wishboard/rNNNN/` 保存当次输入、结果和状态。一起备份或迁移，保留相对路径。每次执行检查当前文件摘要，缺失或被编辑时停止并从备份恢复。摘要用于发现内容变化，无法证明操作者身份或资料真实。
- 已有旧项目但无状态文件时，先找出确认原文与指定料，逐条补录硬件规则，展示差异，重新确认和批准。旧 CSV 仅作比对。不要把空状态当作用户授权。

## 需求与任务

以下示例中的每条命令分别在满足对应条件后运行。不要连续自动执行。

```shell
python scripts/design_state.py --project "<项目目录>" propose "<需求书 JSON>"
python scripts/design_state.py --project "<项目目录>" confirm "<本次 brief_sha256>"
python scripts/design_state.py --project "<项目目录>" approve "<任务列表 JSON>" "<本次 plan_sha256>"
```

1. 每条需求写 `hardware`。将可核实的数量、功能和接口与原文一起给用户审阅。例如两颗同型号数字麦可写成以下规则。独立录音键可用单独的角色和用途属性，复用键不能算作独立键。

```json
[{"role":"mic","count":2,"same_model":true,"attributes":{"output":"digital"}}]
```

2. `role` 在同一条需求内唯一。`count` 是单板位号数，正整数代表精确数量，`null` 代表至少一个。`same_model` 可选，要求厂商和型号一致。`attributes` 是字符串键值表，按原值精确比较。型号等身份字段直接取自选型项。无适用硬件规则时写 `[]`，说明仍需人工验收的项目。脚本不从自由文本推断电气事实。
3. `propose` 校验草稿，变更时返回 `impact`，包含变化字段、需求、关联及依赖任务、直接关联位号。并列原值和新值，另核对外围、引脚和板级影响。草稿待确认期间暂停执行。用户撤回时用 `cancel`，保留原版。
4. 明确确认后用 `confirm` 记录对应指纹，旧计划、BOM、候选和下游文件转入失效清单。指定料默认沿用。仅当用户明确更改某指定位号且新版需求已写明时，确认命令加 `--release MIC1` 解除该位号旧约束，多项重复传入。新指定值写入新版清单。
5. 用 [任务校验](task-planning.md) 取得指纹，展示任务表，用户单独批准后执行 `approve`。更换计划同样使 BOM 和下游文件失效。确认和批准命令记录对话决定，不可代替实际审阅。

## BOM 与候选

```shell
python scripts/design_state.py --project "<项目目录>" bom "<选型 JSON>" --catalog "<原始精确快照>" --provided "<指定料 CSV>" --candidate --pending "待核对封装图"
python scripts/design_state.py --project "<项目目录>" bom "<选型 JSON>" --catalog "<原始精确快照>" --provided "<指定料 CSV>" --resolved "已按厂商封装图复核"
```

- 输入见[选型指南](part-selection.md)。没有指定清单或商城件时分别省略对应选项。每版重新校验。存在候选时先处理候选，不能登记下游成果。未决问题用可重复的 `--pending` 记录，采纳前用 `--resolved` 说明解决依据。无未决项时省略这两个参数。撤回使用 `cancel`，同时有需求草稿时先撤回草稿。
- 候选独立归档，冲突的候选仅保存输入和问题清单。有效候选也不能替换当前版。用户明确采纳、全部问题解决且不改变需求后，去掉 `--candidate` 重新生成。改变需求时必须先回到需求变更。校验失败不能发布有效版。
- 读 `comparison` 核对上版和本版的数量、报价覆盖、未报价项和变更位号。只有同需求、同计划、同任务、同套数且两版报价完整才计算差价（新版减旧版）。另核对报价日期、税费、采购批量、焊接和外围成本，避免误报降本。缺报价只报已报价小计。物料、角色、属性或封装变更使已登记的下游文件失效。仅调价保留原有引脚与设计成果。
- 退出码 0 表示操作完成，仍须看阶段和警告。1 表示校验冲突或阻塞，2 表示输入、状态或文件错误。用 `status` 核对实际生效的版本与路径。

## 下游文件和故障

```shell
python scripts/design_state.py --project "<项目目录>" record pinout "<项目内引脚表相对路径>"
python scripts/probe.py --project "<EDA 工程文件>" --require-schematic
```

按引脚、原理图、PCB 顺序，用 `record pinout`、`record schematic`、`record pcb` 登记已人工复核、按版本另存的文件。登记只校验存在性和摘要，不能证明内容正确。更新上游后重新检查下游。交付签字另行取得。

依赖原理图时，工程树暂不可用或缺少原理图页会额外只读探测一次。失败后保留最后有效版本，报告具体错误和未完成阶段。检查客户端、工程文件、目标图页是否已保存，再重试。不得反复创建工程、重复写入或擅自换用其他 EDA。用户另行授权的替代格式单独标明，不能登记为本项目的嘉立创 EDA 交付物。
