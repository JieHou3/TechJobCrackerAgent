# TechJobCrackerAgent

在 Codex 或 Claude Code 里找岗位，用你的反馈调整下一轮推荐。

TechJobCrackerAgent 目前由 JieHou3 独立维护，源自 [WItaZhang/codex-job-agent](https://github.com/WItaZhang/codex-job-agent)。自 2026-12-10 起，本项目加入 Codex 的 Greenhouse 申请题复核、Windows 兼容改进，以及本地持续发现和内推分流的设计。项目保留上游提交历史，按 AGPL-3.0-only 发布。[来源与致谢](NOTICE.md) · [许可证](LICENSE)

[Phase 1 发现方案](specs/phase1-discovery.md) · [内推与早投方案](specs/referral-routing.plan.md)

项目将求职偏好保存为明确的筛选规则：想做什么、去哪里、哪些条件可以商量。每天给你一组岗位，你说想投、不想投，或哪里读错了；助手据此提出修改，记录每次选择的依据。合适的岗位可以导出为投递清单，也可以交给助手准备材料和填写申请。

抓取和申请还会留下脱敏的操作记录，由在线助手在批次结束后复盘，供下一轮参考已尝试的方法和未解决的卡点。

![岗位经偏好筛选生成推荐与投递清单，用户反馈用于校准偏好；抓取和申请另行记录脱敏轨迹，由在线宿主在批次结束后复盘，形成供下一轮参考的操作经验。](docs/assets/feedback-workflow.svg)

按一个岗位定制简历和求职信，可在 Codex 调用 `$resume-tailor`，在 Claude Code 调用 `/resume-tailor`。[配置和使用示例](docs/usage.md#按-jd-定制简历可选)

## 用 Codex 准备 Greenhouse 申请

在 Codex 中说「准备这个 Greenhouse 岗位的申请问题」，附上本地岗位编号。助手读取公开表单，给出原始链接、必填题、选项及需本人核对的事项。再次打开会读缓存，要求刷新时检查新版本。你可以将某题标为需复核、可手动填写或跳过选填题，历史记录按岗位和表单版本保存。[规格与验收场景](specs/application-review.md)

该步骤直接通过 `prepare_application_review`、`get_application_review` 和 `revise_application_review` 三个 MCP 工具运行。Windows 宿主可将 stdio 启动命令设为本机 `uv.exe`，参数为 `--directory <本检出目录> run --locked intent-job-agent-mcp --config configs/default.yaml`。浏览器实际填写和最终提交属于独立步骤。

## 单次采集公开招聘板

在配置的本地数据目录准备 [boards.yaml](docs/examples/boards.example.yaml)，然后在项目目录运行以下命令。

~~~powershell
uv run --locked intent-job-agent discovery run --config configs/default.yaml
uv run --locked intent-job-agent discovery status --config configs/default.yaml
~~~

采集支持 Greenhouse、Lever、Ashby 和 Avature。首轮将存量记为 baseline，后续 JSON 列出新增、实质变化、缺失和恢复，并为事件附原始链接。每个来源都有独立状态和最近一次完整采集时间。状态命令从 SQLite 读取结果，可加 --run-id 查看指定轮次。运行只请求配置的公开招聘板，分析任务先保存到本地队列，等后续流程处理。命令返回 0 表示完成或跳过，3 表示部分来源失败，4 表示所有来源失败，2 表示本地配置或数据库错误。[实现与验证范围](specs/phase1-discovery.plan.md#p11-首个最小切片)

首次扩充来源时，可将 [40 家公开招聘板示例](docs/examples/discovery-catalog.example.yaml)复制到本地数据目录，再选用该清单。

~~~powershell
uv run --locked intent-job-agent discovery plan --config configs/default.yaml --catalog discovery-catalog.example.yaml
uv run --locked intent-job-agent discovery run --config configs/default.yaml --catalog discovery-catalog.example.yaml
~~~

预览同时给出全国四个岗位方向各自的应届、实习和宽标题搜索，以及可由本人打开的 LinkedIn 过去 24 小时搜索链接。待核雇主保留在清单里，采集只执行已启用且已验证的来源。同一招聘板也出现在 boards.yaml 时，采用该文件的个人配置。

### 补充 LinkedIn 线索

从 12 个搜索单元打开合适的站内搜索，把想保留的岗位链接保存为本地 TXT。也可用 [YAML 示例](docs/examples/linkedin-leads.example.yaml)记录原生提醒、已知官网链接或一次零结果的手工查询。

~~~powershell
uv run --locked intent-job-agent discovery import-linkedin --config configs/default.yaml --file linkedin-leads.yaml
uv run --locked intent-job-agent discovery leads --config configs/default.yaml
~~~

导入只读本地输入文件。查看线索可汇总人工与提醒来源、已核实链接与待核线索，并附岗位地址。真正的发布信息使用雇主可核查的时间字段。

## 反馈怎样改变推荐

默认每天最多展示 7 个推荐岗位和 3 个探索岗位。推荐取当前排序靠前的岗位，探索让你有机会重新考虑原先不太偏好的方向；两者都遵守硬性条件。

看完后可以这样回复：

```text
1+ 2-需要坐班 3?地点读错了
```

这表示想投第 1 个、不想投第 2 个，第 3 个的地点信息需要核对。没回复的岗位不算反馈，也可以只浏览。

反馈与当前偏好不一致时，助手会指出要改哪条规则、为什么改，以及这会影响哪些历史判断。你选择方案，或明确授权助手依据已有反馈选择后，修改才生效。岗位信息读错时只修正标签，不改变求职偏好。

## 快速开始

需要 Git、[uv](https://docs.astral.sh/uv/getting-started/installation/)，以及可正常使用的 Codex 或 Claude Code。项目使用 Python 3.13+，uv 可以管理 Python 和依赖。

```sh
git clone https://github.com/JieHou3/TechJobCrackerAgent.git
cd TechJobCrackerAgent
uv sync --locked
uv run playwright install chromium
```

在 Codex 中打开仓库，或在仓库目录运行 `codex` / `claude`，按提示审阅项目配置并批准工具连接。第一次使用时告诉助手：

> 帮我初始化求职设置。我想找 [岗位方向]，地点是 [国家或城市]，工作方式是 [远程、混合或现场]，其他要求是 [你的条件]。先检查工具连接，再根据这些要求整理偏好和搜索配置；缺信息问我，等我核对后初始化。先不投递。

初始化完成后，运行 `$today`（Codex）或 `/today`（Claude Code）。配置文件格式和连接问题见[首次设置指南](docs/usage.md#首次设置)。

## 常用命令

| 命令 | 用途 |
| --- | --- |
| `fetch-jobs` | 抓取或更新岗位，去重、筛选并打标签 |
| `today` | 查看推荐与探索岗位，处理反馈；当天没抓取时会先抓取 |
| `apply-list` | 生成 JSON / CSV 投递清单，记录已投和跳过的岗位 |
| `apply` | 准备求职信、填写申请，并在授权范围内投递 |

Codex 使用 `$命令`，Claude Code 使用 `/命令`。例如 `$apply-list` 或 `/apply-list`。

投递清单从岗位库按当前偏好、反馈和投递状态生成，不限于当天推荐的岗位。自己投完后，可以告诉助手「1–5 已投，7 跳过」。直接运行 `apply` 也会生成清单。

## 交给助手投递

先准备简历、个人资料、标准答案和需要「提交前确认」的公司名单，配置方式见[投递指南](docs/usage.md#投递)。投递后端依赖 Claude Code CLI、Google Chrome 和 Node.js，即使前台用的是 Codex。

你可以要求「只填不交」，也可以明确授权自动投递指定清单。确认名单中的公司和公司信息未知的岗位只填到提交前，由你检查并亲自提交。自动提交无法撤回。

登录或验证码需要你处理时，助手会记录待办；解决后可以继续。可以随时要求停止，已进入自动提交的岗位会先完成当前提交。仲裁协议、SSN、支付信息和明确禁止 AI 作答的筛选题都会让助手停下。

## 联网经历与自动复盘（dreaming）

照常使用 `fetch-jobs` 和 `apply`，共用流程会让在线的 Codex 或 Claude Code 在批次收尾时整理经历，无需额外运行 dream 命令：

1. **记录过程**：每轮独立保存脱敏的操作阶段、可观察工具动作、返回状态和结果；再次运行不会覆盖上一轮普通申请日志。
2. **整理经验**：成功、失败或等待本人处理后，登记复盘待办。助手依据本轮记录形成带来源、适用站点和有效期的结构化经验，区分观察、推测和未解决事项。
3. **用于下一轮**：抓取规划和申请执行读取相关经验。真实的本人处理记录可以更新旧的未解决状态；普通失败不会让整个抓取来源被永久禁用。

可以直接问助手：「看看最近哪些网站反复卡住、试过什么、还有什么需要我处理。」经验整理不会修改你的求职偏好，也不能代替本人解决验证码或解除提交限制。

自动复盘依赖在线宿主遵循共用流程，没有独立的后台模型服务。宿主关闭时待办保留，下次使用时接续；明确要求停止全部时只登记、不继续整理。当前经验采用有限的结构化类别，轨迹覆盖可观察工具和适配器事件，尚不包括全部浏览器网络请求或第三方内部动作。工程及合成宿主验收不代表真实网站失败率已经下降。

用法、保留期限和覆盖范围见[联网经历指南](docs/network-experience.md)，测试与合成宿主证据见[验收记录](docs/network-experience-review.md)。

## 数据与运行环境

个人配置、简历和历史保存在本地 `data/local/`，该目录已被 Git 忽略。模型仍会接收完成任务所需的岗位、偏好或申请资料；投递时招聘网站也会收到申请资料。宿主订阅和可选模型 API 的费用由使用者承担。详见[数据去向与费用](docs/usage.md#数据去向下载与费用)。

岗位发现支持 JobSpy、Workday 和可选公司招聘板，也可导入岗位 JSON。各网站的可用性取决于地区、访问限制和页面变化。[配置岗位来源](docs/usage.md#岗位从哪里来)

macOS arm64 已验证双宿主接入与合成流程；Linux 有 CI 覆盖，桌面投递未全面验证；Windows 未验证。合成测试不代表真实网站投递效果。[版本与验证范围](docs/usage.md#支持与验证范围)

## 实现与开发

Python 处理领域逻辑，SQLite 保存岗位、偏好版本和操作记录，通过 MCP 向两个宿主提供工具。模型负责理解文本；[打分](src/intent_job_agent/scoring.py)、[每日选择](src/intent_job_agent/selection.py)和[历史回放](src/intent_job_agent/replay.py)由确定性代码完成。简历背景不参与偏好打分。[联网复盘模块](src/intent_job_agent/network_dreaming.py)负责持久化待办、来源校验、经验期限与反证更新；模型整理失败不会重新执行业务任务。

使用细节见[使用指南](docs/usage.md)，需求见[产品规格](spec.md)。想提 issue 或 PR，请先看[贡献指南](CONTRIBUTING.md)；完整的开发约定在 [CLAUDE.md](CLAUDE.md)。

采用 AGPL-3.0-only 许可证。岗位发现与投递复用 [ApplyPilot](https://github.com/Pickle-Pixel/ApplyPilot)，来源说明见 [NOTICE.md](NOTICE.md)。

### Isolated question review (P5h.1)
Launch the workbench with `--review --resume-library-sha256 <trusted-library-sha256> --public-questions` alongside the pilot source and private state arguments. Do not combine with `--application-cache`. Only the explicit online button fetches questions. Check all conditions on the official form even after local review. No submission.
