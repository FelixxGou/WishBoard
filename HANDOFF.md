# WishBoard 开发交接

## 当前进度

开发约定见 [AGENTS.md](AGENTS.md)，安装和命令见 [README.md](README.md)。用 `git log -1 --oneline` 核对当前提交。电子吧唧仅用于验收，案例参数不作为后续项目的默认需求。

- 已支持自然语言需求澄清、版本差异检查、任务规划与批准、EDA 桌面工程探测、.enet 2.0.0 原理图网表语义校验。
- [器件选型与初版 BOM](skills/eda-hardware-design/references/part-selection.md) 已有对话测试反馈。修订后完整流程**未测试**，仍需真实清单、规格书和报价验收。
- [项目状态与换版](skills/eda-hardware-design/references/design-state.md) 管理确认、批准、候选和下游失效。旧需求逐项补充 `hardware` 后重新审阅。查库原始快照带指纹，补充资料记在选型项。原理图前置探测失败时停止，未经授权不切换工具。
- 需求书校验通过后生成 brief_sha256。任务列表绑定确认时的指纹。旧计划必须补齐 brief_sha256 和 board_flow 后重新审阅。整板规划包含九项阶段检查，局部委托的 board_flow 设为 null。
- 任务校验返回 `plan_sha256`，选型需沿用人工批准时的计划与指纹。已可查系统库、核对指定料、汇总单板与多套用量并生成初版 BOM。电气与封装适配仍需人工复核。自动绘图、PCB 布局布线和生产文件导出尚未实现。

## 验证记录

- 测试环境为 Windows、Python 3.11.15、Codex CLI `0.179.0-alpha.5.1`。嘉立创 EDA 专业版 V4.1.128 半离线模式已实测本地 `.eprj3` 探测。其他版本和工程格式的验证范围见 README。
- 独立对话曾验证自然语言触发、澄清、7 条需求转计划，新增裸芯片约束后重新确认 8 条需求并等待任务批准。当时发现改写需求导致备注丢失，优化后对两轮输入回放均能拦截。
- V4.1.128 实测关键词、立创编号检索及原始快照指纹。新版 Codex 仓库级 Skill 发现和描述解析通过。27 项回归测试覆盖规划、选型、[版本状态和探测故障](tests/test_design_state.py)。历史数据在内存中补充结构化规则后，成功拦截接口与数量冲突。未保存用户数据。

## 下次开始

1. 检查 Git 状态，阅读开发约定、README 和 [Skill 入口](skills/eda-hardware-design/SKILL.md)。运行 `python -B -m unittest discover -s tests -v`。若未发现 [规划测试](tests/test_planning.py)，先核对分支和交接提交。
2. 安装 Skill 时仅选一个位置。开发后需更新测试副本，核对加载路径。只运行脚本测试无需安装 EDA。工程探测需另装桌面版并配置 PATH 或 --eda。
3. 在新会话用「我想做一块可以和 AI 对话的电子吧唧，帮我设计一下」测试。观察首轮是否先提问、避免预设规格。确认需求后要求规划到生产文件，核对九阶段。批准前提出「不要用模组，改用裸芯片」，检查是否保留备注、展示变更、重新确认需求、校验依赖并等待独立批准。新版完整多轮流程未实机验证。
4. 批准任务后用指定料、报价和定制件测试选型。提出更改接口和数量，核对候选隔离、报价覆盖、重新确认与旧文件失效。跨会话运行 `status`，用无原理图页的工程复测 `--require-schematic`。上述完整流程未实机验证。另需用实际双页工程导出 .enet 核对同网端点与 NC。下一阶段建议衔接引脚分配与网络定义。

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
