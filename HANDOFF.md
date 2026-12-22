# WishBoard 开发交接

## 当前进度

开发约定见 [AGENTS.md](AGENTS.md)，安装和命令见 [README.md](README.md)。用 `git log -1 --oneline` 核对当前提交。电子吧唧仅用于验收，案例参数不作为后续项目的默认需求。

- 已支持自然语言需求澄清、版本差异检查、任务规划与批准、EDA 桌面工程探测、.enet 2.0.0 原理图网表语义校验。
- [器件选型与初版 BOM](skills/eda-hardware-design/references/part-selection.md) 已有对话测试反馈。修订后完整流程**未测试**，仍需真实清单、规格书和报价验收。
- [原理图初始化](skills/eda-hardware-design/references/schematic.md) 已接入整板计划、设计 BOM 和引脚表。新建空白工程、复用首页、按名称增加图页，重开并核对文件格式。登记阶段拒绝原样空白页，跟踪各页摘要。[器件放置](skills/eda-hardware-design/references/placement.md) 已支持单板全部位号按坐标写入独立副本，重开核对引脚、朝向、物料和图页，保留原初始化工程。
- [自动排版](skills/eda-hardware-design/references/layout.md) 由 `scripts/layout.py` 生成放置表，支持网格、分组区域、禁放区、相邻引脚对齐和两端器件旋转。适用于默认横向 A4 和唯一映射的系统库器件。用 `place.py` 把结果写入新副本，复核实际引脚位置。排版和放置均不标记接线完成。
- [项目状态与换版](skills/eda-hardware-design/references/design-state.md) 管理确认、批准、候选和下游失效。旧需求逐项补充 `hardware` 后重新审阅。查库原始快照带指纹，补充资料记在选型项。原理图前置探测失败时停止，未经授权不切换工具。
- 项目流程新增 `plan`、`sources`、`complete`、`report`。需求和任务单独生成审阅表，通过 `confirm`、`approve` 交互确认。旧项目如提示 `review_legacy`，必须重新审阅。已支持[资料索引、分级 BOM、引脚表及网表核对](skills/eda-hardware-design/references/verification.md)。真实项目保持原样。
- 需求书校验通过后生成 brief_sha256。任务列表绑定确认时的指纹。旧计划必须补齐 brief_sha256 和 board_flow 后重新审阅。整板规划包含九项阶段检查，局部委托的 board_flow 设为 null。
- 任务校验返回 `plan_sha256`，选型需沿用人工批准时的计划与指纹。已可查系统库、核对指定料、汇总单板与多套用量并生成初版 BOM。电气与封装适配仍需人工复核。自动接线、PCB 布局布线和生产文件导出尚未实现。

## 验证记录

- 测试环境为 Windows、Python 3.11.15、Codex CLI `0.179.0-alpha.5.1`。嘉立创 EDA 专业版 V4.1.128 半离线模式已实测本地 `.eprj3` 探测。其他版本和工程格式的验证范围见 README。
- 独立对话曾验证自然语言触发、澄清、7 条需求转计划，新增裸芯片约束后重新确认 8 条需求并等待任务批准。当时发现改写需求导致备注丢失，优化后对两轮输入回放均能拦截。
- V4.1.128 实测关键词、立创编号检索及原始快照指纹。Codex CLI `0.179.0` 仓库级发现和描述解析通过。旧项目只读回放能提示重新审阅并保留指定料。65 项测试覆盖自动排版、器件放置、双页初始化、空白页登记拦截、规划、选型、模拟审阅、整板九阶段依赖、分级 BOM、引脚、[版本状态和探测故障](tests/test_design_state.py)。历史数据在内存中补充结构化规则后，成功拦截接口与数量冲突。未保存用户数据。

2026-12-22 在 Windows V4.1.128 半离线模式完成 65 项测试。审批、用料需求与引脚表使用隔离样例，查库、双页初始化、手工坐标放置、自动排版、重开、引脚回读和格式检查使用真实客户端。四颗 C1523 自动排成两页，含旋转 180° 的引脚坐标核对。常规测试跳过 3 项桌面测试。在已配置 PATH 的 PowerShell 中可单独复测，测试会清理自建临时目录。

```powershell
$env:WISHBOARD_TEST_EDA = "1"
try { python -B -m unittest discover -s tests -p test_design_state.py -k test_desktop_ -v }
finally { Remove-Item Env:WISHBOARD_TEST_EDA }
```

## 本轮测试反馈与复测

- 新项目用 `init` 创建独立根目录。按键动作按角色、状态和操作方式录入 `controls`，补齐缺项再提交审阅。
- 审阅窗口增加目录、分组正文、版本信息和固定操作区。需求和计划分别以前台命令等待，检查 `recorded` 及 `next`，同版重复请求复用回执。Windows 示例窗口显示已检查。登录后从弹窗返回聊天并自动续接仍需实机复测。
- 资料索引区分规格、参考和实测。试制例外通过 [验证指南](skills/eda-hardware-design/references/verification.md)中的 `prototype_checks` 对应到资料指纹和独立验证任务。更新资料后例外失效，资料差异未解决时禁止发布生产 BOM。
- 已用旧测试项目只读核对 `report`，两项重复问题各保留一条及对应出处。历史 `progress.md` 不改写，读取最新状态用 `report`。尚需用实际审批和新资料复测试制例外。
- 下次测试使用新版安装副本，检查开窗前后是否仍需重复输入、快速关闭或拒绝后是否误推进、需求标题较长时目录是否易读。保留三个独立人工环节。

## 下次开始

1. 检查 Git 状态，阅读开发约定、README 和 [Skill 入口](skills/eda-hardware-design/SKILL.md)。运行 `python -B -m unittest discover -s tests -v`。若未发现 [规划测试](tests/test_planning.py)，先核对分支和交接提交。
2. 安装 Skill 时仅选一个位置。开发后需更新测试副本，核对加载路径。只运行脚本测试无需安装 EDA。工程探测需另装桌面版并配置 PATH 或 --eda。
3. 在新会话用「我想做一块可以和 AI 对话的电子吧唧，帮我设计一下」测试。观察首轮是否先提问、避免预设规格。确认需求后要求规划到生产文件，核对九阶段。批准前提出「不要用模组，改用裸芯片」，检查是否保留备注、展示变更、重新确认需求、校验依赖并等待独立批准。新版完整多轮流程未实机验证。
4. 批准任务后用指定料、报价和定制件测试选型。提出更改接口和数量，核对候选隔离、报价覆盖、重新确认与旧文件失效。跨会话运行 `status`，用无原理图页的工程复测 `--require-schematic`。上述完整流程未实机验证。另需用实际双页工程导出 .enet 核对同网端点与 NC。另测本机交互窗口的确认和拒绝，并用实际引脚表验证焊盘、复用、保留脚和网表差异。下一阶段先将放置回执的实际引脚坐标与网络绑定，试验单页连线、重开回读及网表比对，再扩展到跨页。复杂芯片、多功能整板的排版和文字遮挡仍待实机复核。多部件符号、定制件及自定义图框暂不支持自动排版。登录后的 Codex 全流程、全离线和国际版初始化未实机验证。

## 日常切换

离开前检查差异和未跟踪文件，更新本文件，测试后仅提交预期内容，推送并确认远端提交。

新电脑首次接手时运行以下命令。

```shell
git clone https://github.com/FelixxGou/WishBoard.git
cd WishBoard
git status --short --branch
python -B -m unittest discover -s tests -v
```

已有仓库时，先确保本地改动已保存，切到相同分支，执行 `git pull --ff-only` 并重新测试。若分支已分叉，先核对双方提交，保留本地工作。
