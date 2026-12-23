# WishBoard 开发约定

你在维护面向 Codex 的嘉立创 EDA 专业版硬件设计 Skill。用中文沟通。开发任务先看 `git status --short --branch`、目录树、README.md、skills/eda-hardware-design/SKILL.md 和 HANDOFF.md，再按需读相关脚本和参考文档。以仓库现状和用户最新要求为准，保留已有改动。维护 Skill 时不要误启动硬件设计流程。

## 结构和边界

- 唯一源码目录为 `skills/eda-hardware-design/`，入口在其直接下级 `SKILL.md`。从此安装到客户端，勿直接开发安装副本。
- YAML frontmatter 仅含 name、description、license。name 为 kebab-case，最多 64 字符。description 以 `This skill should be used when` 开头，含嘉立创EDA、立创EDA、EasyEDA、原理图、PCB、布线、网表、DRC、ERC、选型、BOM，与 README 触发描述保持一致。元数据放 README。
- SKILL.md 超过 400 行时拆分，硬上限 500 行。按需文档放 references/，模板放 assets/，确定性逻辑放 scripts/。新增脚本提供 --help、明确错误和退出码。
- 运行脚本使用 Python 3.10+ 标准库。脚本探测环境或读取配置，不写死机器路径或端口。仓库不得包含密钥、.env、用户工程路径、工程文件、网表、生产文件或生成产物，核查 .gitignore。
- 修改 EDA API 调用前先查[官方指南](https://prodocs.lceda.cn/cn/api/guide)、[调用说明](https://prodocs.lceda.cn/cn/api/guide/invoke-apis)和[API 参考](https://prodocs.lceda.cn/cn/api/reference/pro-api)。核实的签名、日期与适用版本写入 references/api-quickref.md。维护时发现冲突，以官方为准并记入变更日志。
- 需求书确认、任务列表批准、交付签字分开处理。保留已确认需求原文和指纹。ERC、DRC 之外还要核对网表语义。区分任务计划、实际执行和实机验证。
- 项目版本由 `scripts/design_state.py` 管理。修改版本流程时回归候选隔离、指定料、上游变更与下游失效。保留查库原始快照和字段来源。EDA 操作失败时报告阻塞，未经用户授权不切换设计工具。

- 项目审阅表从已归档 JSON 生成。不得代替用户完成交互审批、补录批准或跳过前置证据。审批测试只用隔离样例和模拟交互，不能写入真实项目。新项目独立建档。交互审阅须等待当前进程回执，禁止在聊天中重复索取同版确认。试制例外绑定原始资料和计划版本，不得解除生产阻塞。修改阶段逻辑时回归资料冲突、BOM 分级、引脚校验和进度报告。

## 校验和交接

- 从仓库根目录运行 `python -B -m unittest discover -s tests -v`，确认测试被发现。检查 Python 语法、脚本 --help、JSON、实际 YAML 解析、目录层级、README 描述一致性、相对链接、忽略规则和 `git diff --check`。优先验收 Codex 的发现、触发和交互。
- EDA 写入测试仅在仓库外的新临时目录运行。设置 `WISHBOARD_TEST_EDA=1` 后运行测试套件可启用双页初始化、手工坐标放置、自动排版和原理图布线导出及 ERC 实测。用未布线工程做 ERC 对照测试时另建副本，防止打开图页改变已核验的文件。修改布线或 ERC 时覆盖分区与禁放区、属性及同网多分支标签回读、MCU 双页样例、全连接、显式 NC 标记落盘及重开、旧版悬空警告待复核、未声明故障阻塞和上游变更后报告失效。排版、放置和布线实测需半离线模式和系统库访问。不得覆盖用户工程、改动全局模式或重放失败的写操作。
- 每次只改相关内容。用文件清单、理由、校验结果和待人工确认项交付，无法实测的明确标记“未实机验证”。用户要求提交或推送时再执行。

## 长期维护

- 本文件维护稳定的开发规范。仓库结构、校验要求或协作流程改变时，同步更新本文件。安装、依赖和用法变化写入 [README.md](README.md)。
- [HANDOFF.md](HANDOFF.md) 记录当前进度。功能范围、验证结果、遗留问题或下一步发生变化时，在同一批改动中更新相关段落。保留未完成项，已解决的项目移出待办，历史细节通过 Git 查询。
- 提交前核对这两份文档与实际改动是否一致。切换设备时写明可复跑的命令和未实机验证的范围。不要保存凭据、个人路径、对话原文或真实用户工程。
