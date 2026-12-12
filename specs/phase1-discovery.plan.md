# Phase 1 · 切片交付与实现计划

当前从 P1.6a 开始。先阅读[规格](phase1-discovery.md)、[质量修复设计](phase1-discovery.quality.md)、[测试矩阵](phase1-discovery.tests.md)、[缺陷档案](../docs/bugs/README.md)、CLAUDE.md 与 spec.md。

## 初始设计基线与复用点

下表记录设计时的 16ef572 基线与演进方向。实现以独立仓库最新 main 为准。试运行与日常数据库隔离。

| 位置 | 现状 | Phase 1 处理 |
| --- | --- | --- |
| discovery.py / boards.py | Greenhouse、Lever、Ashby 严格解析与稳定 ID，Avature 单独实现 | 保留解析器，外包装 FetchResult、能力与完整性，补字段/区域支持时独立测试 |
| tools.py fetch_boards / boards_status | 后台线程保存在会话内；主要写新岗位 | 提取同一可持久运行服务，覆盖已知岗位变化及无 MCP 常驻运行 |
| store.py board_snapshots / is_open | 最近快照用于开关判断；搜索来源缺席不会关闭 | 增加 Phase 1 来源生命周期，兼容旧来源，保护已投历史 |
| applypilot_bridge.py | JobSpy/Workday 接入与同步，对已展示/已有正文标签的更新有限制 | 保留 vendor；在适配层捕捉来源结果、错误、重试、时间语义和新版本 |
| vendor discovery/jobspy.py | 内部最多三次尝试，位置/标题过滤可能漏岗 | 通过适配边界控制，先测试失败与限流，避免双重重试与静默过滤 |
| pretag.py / duplicates.py / scoring.py | 已有预标签、去重、确定性评分 | 复用领域入口，新增资格证据与匹配置信状态，禁止重写偏好逻辑 |
| network_experience.py / network_dreaming.py | 暂停、操作记录、宿主复盘 | scheduler 保留确定性 guard；无人在线不调用宿主复盘 |
| workspace.py / mcp_server.py | CLI 目前含 init/chrome，MCP 入口已有 | 添加 discovery 子命令，工具元数据与安装包一起验证 |
| fetch-jobs skill | 一天已抓过会跳过采集 | 迁移为 due-state 检查，标签预算与抓取周期独立 |
| searches.example.yaml | 演示湾区、Remote，排除 intern，含 google | 为全国 NG + intern 新建正确示例，并检查锁定版本来源能力 |

## 切片顺序与交付

每切片独立分支/worktree，先合成样例与失败测试，再实现。共享 spec 或 Store 变更按顺序集成。一个切片通过验证后立即 commit 并 push 归档，后继分支以已验证前置提交为基线。合入 TechJobCrackerAgent 默认分支遵守正常审阅流程，采用保留切片原提交的合并。

| 切片 | 可实际使用的交付 | 主要文件责任 | 必须通过的验收 |
| --- | --- | --- | --- |
| P1.0 | 实现规格、来源策略、测试矩阵、Sol 交接 | 本组文档、根规格与开发约定 | 文档引用、需求映射、隐私检查、GitHub 备份 |
| P1.1 | 单次完整招聘板采集、持久增量和 JSON 清单 | 新 discovery_service.py / discovery_store.py，Store 迁移，CLI，最小 registry | T01–T13、T25、T31；离线完整闭环，再验证少量公开板 |
| P1.2 | 真实来源注册表与跨站补充发现 | source_catalog.py、适配层、公开清单/示例 | T14–T20、T27、T30、T41–T44；首批 40 家、四方向/实习均有覆盖 |
| P1.3 | Windows 半小时采集与故障暂停 | discovery_schedule.py、受约束安装脚本、网络适配边界 | T21–T26、T32；睡眠恢复、窗口和并发实测，开始累计 7 天运行证据 |
| P1.4 | 资格依据、模型分析队列与旧入口兼容 | eligibility.py、既有 pretag/标签入口、tools.py、fetch-jobs | T28–T35；未知不误杀、0-token 无变化、标签与版本一致 |
| P1.5 | 覆盖报告、discovery-status skill、规模化漏岗核验 | coverage.py、只读 MCP、skill、本地 HTML | T36–T40；扩展公司清单、独立召回审计、7 天记录和最终交接 |

新文件名称是建议实施边界。优先扩展项目已有同职责模块，避免重复 Store 或另建通用框架。P1.2 的单个 ATS 接入可拆为 P1.2a/b，每个都是单独可验证交付。每个切片已经可运行的 JSON/status 入口随实现一起交付，P1.5 聚合展示。

### P1.1 首个最小切片

输入为合成来源清单、既有 boards 配置或已验证少量官方板。输出为新增/变更/待核列表与每源结果 JSON。先只接已支持的完整招聘板。

已实现服务的主要入口如下。采集接受可注入的时钟和 HTTP client，存储复用现有 SQLite Store。

```python
def collect_once(store, source_specs, *, clock, http_client) -> dict:
    ...

def ingest_result(store, run_id, spec, result, now) -> dict:
    ...

def discovery_status(db, run_id=None) -> dict:
    ...
```

网络抓取与数据库写入分离。ingest_result 在单一事务内写版本、事件、队列、水位，不调用内部会提前提交的 Store 方法组合出假事务。每次回放相同 source_run/event key 都幂等。启动/失败状态另有独立短事务，崩溃后保留未完成记录。

首个样例至少有首次存量、一个新增、一个正文实质改变、一个格式变化、一个缺失和一源失败。第二次运行无重复新增，第三次重放不多写事件；失效源不会关闭已有职位。跨来源同岗位保留两个出处。

使用现有 boards.yaml。Greenhouse、Lever、Ashby 一次读取正文，Avature 分开读取列表和详情并按配置预算轮转。采集跳过不完整快照，已知岗位主记录在既有标签流程支持新版本前保持原文，新版本可在本地账本中回查。P1.1 验证见[切片记录](phase1-discovery.p1-1.md)。

### P1.2 来源接入和覆盖扩展

按可以独立运行和复核的能力推进。P1.2a 交付公司来源清单、旧配置兼容及全国 12 单元计划。P1.2b 交付补充岗位线索的导入和溯源。随后用独立来源切片接通 Workday、区域 ATS 与受支持的聚合搜索，再核验整体覆盖。每次交付更新可采集来源和失败清单。

1. 建立 source inventory 和 12 单元查询矩阵，配置导入保留原文件。
2. 审核锁定 JobSpy 版本的 supported sites、warnings/errors、分页、时间过滤和职位类型参数；搜索全国及实习样例。
3. 包装 Workday，核查全分页、详情错误和实际 US 地点，处理共享 worker 全局配置的并发问题。vendor 只改 import。
4. P1.2d 已接入两个公开应届与实习 JSON 清单。用固定版本实测本地导入与官网去重。可选搜索 API 和专题数据的定时更新后续按来源许可推进。
5. 根据漏岗样本选择至少一种额外重要 ATS/自建站适配。每个新增 provider 必须有 fixture 与一站实际契约验证。
6. 把 source inventory 的 candidate/verified/unsupported/blocked 分别显示。未成功接入的大企业进入缺口清单，按覆盖价值继续解决。
7. 交付 LinkedIn Jobs 人工搜索清单及链接导入，并将线上提醒接入作为可选配置。先用合成链接与提醒验证去重、脱敏、时间语义和覆盖统计。任一其他来源的试运转不得启动未获平台授权的 LinkedIn 网站采集。真实站内验证由本人用原生筛选抽查四个方向，同时核查宽标题和实习路径。

JobSpy 多查询与 Workday configure 使用全局变量，第一版放在互斥进程/串行来源执行中，直到适配器有经过测试的独立状态。对官方板可使用受限并发。禁止为提升吞吐并发改写全局 vendor 配置。

默认网页搜索 API 适配以 Brave 文档为候选。可工作的已授权聚合搜索保证最小跨公司入口，API key 缺失时显示具体缺口。网站内搜索或在线宿主人工补查可作为有记录的补充，不能记成无人值守已覆盖。购买搜索服务和费用上限由实际配置决定。

### P1.3 安装与启用

任务名包含 workspace 标识，命令指定绝对 Python/配置/数据路径，正确处理空格与中文。脚本支持 preview/install/status/disable，修改仅限自己的任务。后台隐藏窗口；任务状态包含解释器与目标版本，防止代码升级后仍运行旧环境。

定时执行只能进行采集和不依赖用户的准备。每日配置包括 sources、轮询频率、网络/模型预算和时区。安装后立即跑一次可见状态检查，并保存 Windows 下的触发、恢复与禁用证据。授权范围沿用当前用户明确的本地岗位采集要求。

### P1.4 与旧流程衔接

scheduler 把新版本送入 analysis_queue。fetch-jobs 在线消费同一队列，保留 job-tagger 规则和每日预算。未配置自动模型服务时可供用户打开 Codex 后处理。改写今日已抓过的短路条件，同时保持 today/apply-list 入口兼容。

资格判断绑定事实版本和 JD 版本，以原文证据呈现疑点。背景层不直接进入偏好评分。用户修正不自动应用到其他公司或其他题型。T28–T35 尤其覆盖 sponsor 的现在/未来、硕士替代经验、实习返校和 remote 国家。

### P1.5 覆盖验收

报告按 provider、公司、四方向、NG/intern/宽标题、地域和日期窗口提供预期/已执行/成功/完整/截断/阻塞数量。低命中单元仍保留分母。保存每日静态 JSON 与 HTML，未来 Dashboard 可直接读取。

先增加本地只读 status，再接 MCP 和 discovery-status skill。此 skill 可读 coverage 与网络历史，不隐式访问岗位网站，不修改偏好或恢复人工暂停。

## 验证与归档

每个实现切片执行项目要求的 uv sync --locked、ruff check、ruff format --check 和 pytest。目标模块先通过，再执行全量检查。基线 Windows 失败须列出测试 ID、同环境复现与相关切片风险；相关测试失败必须修复，无法解决的标为未完成。合成测试通过、真实来源契约通过和连续业务验收分别记录。

设计切片检查引用、规格一致性和敏感信息。实现切片记录离线测试、公开来源验证和仍待实际业务确认的范围。

每个完成切片保存简洁证据文件，包含日期、分支、提交、改动、测试命令/结果、当前限制和下一切片。代码、规格、决定和合成测试一起提交，commit message 使用英文。

由持有主目录协调锁的会话执行显式 `git push project <branch>:<branch>`（独立克隆使用指向 TechJobCrackerAgent 的 `origin`） 并验证远端 SHA。推送失败保存待推送 SHA 和原因，正常网络恢复后重试。每个小功能及时备份，跨日未完成工作可用真实进展的 WIP commit 归档并明确状态。

GitHub 贡献图对 fork、作者邮箱和默认分支有独立计入规则。功能分支 push 可核验为仓库活动及备份；贡献图计入取决于 GitHub 规则。TechJobCrackerAgent 已作为独立仓库维护，验证后的提交进入其默认分支以满足对应贡献条件。不会为活动记录制造空提交或修改历史日期。[GitHub 官方说明](https://docs.github.com/en/account-and-profile/how-tos/contribution-settings/troubleshooting-missing-contributions)

## P1.6–1.8 的执行顺序

第一步只实现 P1.6a 的新发布身份和测试 T45–T48。每行独立交付，后续行依赖前面的契约。b1–b3 可独立验收。先有失败反例，再做最小改动。每片更新相应决定、Bug 档案和测试结果，注明未完成的运行验证。

| 切片 | 工作范围 | 验收 | 归档 |
| --- | --- | --- | --- |
| P1.6a | 新库发布身份、去重与缓存 | T45–T48 | DISC-001 |
| P1.6b1 | 只读冲突清单、备份与旧引用诊断 | T49 | DISC-001 |
| P1.6b2 | 副本重建、历史保护与回退 | T49–T50 | DISC-001 |
| P1.6b3 | 受影响来源重采核验、逐地点视图 | T50–T51 | DISC-001、002 |
| P1.6c | 推荐和清单的版本保护 | T52–T53 | DISC-003 |
| P1.6d | 国家、签证、职级与例外 | T54–T55 | DISC-004 |
| P1.6e | 资格翻页和分析队列完整性 | T56–T57 | DISC-006 |
| P1.6f | 任务版本、隔离升级及回退演练 | T58 | DISC-007 |
| P1.6g | 冻结样本与分阶段审计 | T59–T60 | DISC-005 |
| P1.6h | 串联旅程、部署前检查、通过后受控试运行 | T61–T64 | 全部未关闭项 |
| P1.7a–e | 分别交付重点时效、核心雇主、跨站、专题、分批扩容 | T14–T27、T41–T44、T62–T64 | 独立记录运行版本及名单 |
| P1.8 | 七日实运转、两轮独立样本与交接 | 本章全部门槛及测试计划第 3–4 节 | 按证据关闭或重开 |

实际部署依赖 b、f、g、h 离线门槛，真实复采不与旧任务并发。没有网络或范围受限时交付离线证据并保留未验收项。下一切片不得把这些未完成事项记为通过。
