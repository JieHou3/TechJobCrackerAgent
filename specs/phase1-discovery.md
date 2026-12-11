# Phase 1 · 本地持续发现与资格初筛

状态为设计交付，运行代码待 Sol 按切片实现。设计基线为 fork 开发提交 `16ef572`。本规格与[实现计划](phase1-discovery.plan.md)、[测试计划](phase1-discovery.tests.md)、[来源研究](phase1-discovery.sources.md)和[决定记录](phase1-discovery.decisions.md)一起使用。

## 1. 交付目标

在个人 Windows 电脑上持续发现美国技术岗位，覆盖应届全职与实习。四个可配置方向为 AI / FDE / MLE、Applied ML / DS / Applied Scientist、半导体与工业数据、Data Engineering / Platform。采集、保存、增量比较、去重、调度和明确条件预筛由本地程序执行。新候选与实质变更进入模型分析队列。

每条候选交付原始链接、官网申请链接（已核实时）、公司、招聘编号、标题、全部地点、来源时间语义、首次发现时间、最新观察、变化摘要、资格依据、状态和出处。来源缺口与新增岗位一起交付。

覆盖目标以已验证的公司清单、搜索矩阵、独立抽样召回和运行健康衡量。全互联网的真实岗位总量无法取得，报告不得把局部覆盖率表达为全网召回率。

范围包括公开岗位发现、新来源适配、本地计划任务、资格证据与只读覆盖报告。简历定制、申请表访问、登录账号、发送消息、提交申请分别属于后续阶段。用户事实与意图修改继续经过既有入口。

## 2. 来源组合与搜索范围

### 2.1 三层来源

| 层 | 内容 | 默认周期 | 输出与验收 |
| --- | --- | --- | --- |
| 公司直接来源 | Greenhouse、Lever、Ashby、Avature，复用 Workday 并验证公司官网入口；其他 ATS 按覆盖缺口逐个适配 | 重点公司 30 分钟，其余 120 分钟 | 完整招聘板及可核实的分页状态、岗位正文与来源版本 |
| 跨公司发现 | LinkedIn Jobs 的站内搜索和原生提醒；允许自动接入的聚合来源；可选网页搜索 API；官网 sitemap 与 JobPosting 数据 | 本地自动来源每日分四批；LinkedIn 站内搜索按需，原生提醒由平台发送 | 发现新公司、招聘入口和额外岗位线索，优先回到官网核验 |
| 应届与实习专题 | 公开维护的 New Grad / Internship 清单、公司 university / early-career 入口 | 每日两次 | 补充窄标题、校招专场、项目制入口，保留原出处并核验官网 |

公司来源与跨公司搜索共用来源注册表。找到新公司后保存 `candidate` 状态，经官网关联、有效载荷和访问规则检查后成为 `verified`。已识别的受支持 ATS 可由确定性检查自动加入低频队列，陌生域名和结构变化进入 `needs_review`，保留发现日期和待核原因。

SmartRecruiters、iCIMS、SuccessFactors、Oracle、公司自建站的支持按具体站点核验。API 文档存在、搜索命中或者公司名单存在均不等于已接通。当前来源证据和约束见[来源研究](phase1-discovery.sources.md)。

初始容量建议为 40 家实测公司，随后扩至 200 家已验证公司，每方向至少 40 家相关公司，允许方向交叉归属，同时另报去重公司总数。首批至少 10 家半导体、制造或工业企业，扩展阶段该类至少 30 家，且覆盖 Workday / 自建站，避免只覆盖容易接入的创业公司 ATS。这些数值为可调验收目标。

### 2.2 搜索矩阵

| 方向 | 核心标题与扩展词示例 |
| --- | --- |
| AI / FDE / MLE | AI Engineer、Machine Learning Engineer、ML Engineer、Forward Deployed Engineer、Applied AI、AI Solutions、Software Engineer + ML/AI |
| Applied ML / DS / Scientist | Data Scientist、Applied Scientist、Research Engineer、Decision Scientist、Statistical Scientist、ML Research |
| 半导体与工业数据 | Yield、Process Control、Metrology、Manufacturing Data、Scientific ML、Computational Materials、Equipment Data、Predictive Maintenance、Process Engineer + Python/data |
| Data Engineering / Platform | Data Engineer、Analytics Engineer、Data Platform、ETL、Data Infrastructure、Software Engineer + data pipeline |

每方向生成三条独立搜索流，共 12 个核心单元。

- 应届流含 new grad、new college grad、university graduate、early career、entry level、Engineer I、associate 及可配置毕业年份。
- 实习流含 intern、internship、co-op、student、summer，年份同时包含当前招聘季及下一届，年份缺失时保留。
- 宽标题流仅使用岗位族，捕捉没有写职级、学历替代经验以及新型职位名称。

国家范围优先使用来源支持的全国检索。对结果上限或城市参数限制，以美国 50 州和 DC 的配置区域轮换补查，并保留 Remote / 多地点 / 地点未知单元。州和城市名称按国家上下文解析，Washington、Georgia、CA 等歧义保留待核。全国远程、混合和现场均覆盖。

支持原生筛选的来源可使用等价过滤。来源忽略参数、返回上限、分页无进展、查询不支持和预算耗尽都进入覆盖报告。覆盖单元配置不等于执行成功。

默认聚合搜索滚动回看 72 小时，每周补查 30 天或该来源支持的最大窗口；每日保留一组不带日期限制的轮换查询。首次配置公司读取完整存量。来源发布延迟与重新发布通过回看和去重处理。搜索结果达到页面或来源上限时分拆岗位词、地域或时间窗口，仍无法完整搜索的标记 `saturated`。

旧示例里的湾区限定和 intern 排除不能进入全国 NG + intern 示例。相关词命中正文时不直接代表岗位职级，例如“向 senior engineer 汇报”。不以公司名称、毕业年份缺失或 sponsorship 未说明作为采集排除条件。

Workday 单次采集接受已核验的雇主站点，通过公开 CXS 分页获取列表。校验每页进度、岗位唯一性及总数，列表不完整时保留上轮完整水位。详情共用独立采集预算，职位的相对发布日期保留为来源原文。遇到 HTTP 429 时沿用来源冷却。

### 2.3 LinkedIn Jobs 补充来源

用 12 个核心搜索单元生成可人工打开的搜索清单。界面给出职位名称或关键词、United States 与 Date posted → Past 24 hours，保留全部工作方式。标题宽搜与应届、实习分开。初级筛选作为可选快捷项，避免漏掉未标经验级别的岗位。

支持本人查看 LinkedIn 原生 Job Alerts、手动导入岗位链接，以及可选的提醒邮件导入。邮件导入仅在本人明确授权邮件读取范围后启用，也可接收本人提供的提醒内容。程序提取岗位 ID、链接和提醒来源。导入无需对 LinkedIn 网站发起请求，自动核验仅访问已验证的雇主或 ATS 入口。用户打开站内链接的操作留给本人。LinkedIn 网站的定时执行在默认抓取配置中停用，自动接入须有平台允许的接口和授权。旧配置的兼容迁移预览显示该渠道当前的可用方式。

discovery import-linkedin 接收本地 TXT 链接清单或 YAML/JSON 观察。随观察可保存本人确认的搜索单元、资料记载的日期和候选官网链接。导入仅保存非个人的结构化字段并移除 LinkedIn 跟踪参数。人工查询可登记零结果。discovery leads 展示人工、提醒和官网核实覆盖。

同一 LinkedIn job ID 重复导入只更新观察；取得足够官网证据后合并出处。只收到 LinkedIn 链接时保留为待核线索，展示原链接。24 小时是平台筛选范围，提醒到达时间作为观测时间。保留官网发布时间、首次发现和复核时间分字段。

报告展示已配置查询、人工核验或收到提醒的覆盖单元、LinkedIn 独有的官网已核实岗位、重复和待核数量。手工检查与邮件提醒的频率分别展示。使用 LinkedIn 线索做独立抽样审计时，留出样本在评估前不进入导入队列。

应届与实习专题使用 discovery import-curated 导入 Simplify 两个公开 GitHub 清单的本地 listings.json。导入记录来源、提交 SHA、文件摘要和观察时间，只保留来源公开且活跃的条目。来源填报的发布时间、地点、实习季节和担保标记各自保留。discovery curated 显示各来源最近导入的版本。只有匹配本地招聘板已记录的唯一官网 URL 才标为已核实，线索出现、消失、重复导入和来源标记均不改变官网岗位状态或资格。

### 2.4 注册表和配置

复用 `configs/default.yaml` 的配置体系，增加独立可校验的 `configs/discovery.yaml` 和无个人数据的示例。个人启用清单与搜索偏好保存在 `data/local/`。

`SourceSpec` 至少包含 source_key、provider、company_id、official_careers_url、board/tenant、region、verification_url、verified_at、verification_status、coverage_kind、role_families、priority、interval、timeout、page/request limits、enabled 和 access_notes。provider/tenant/region 构成稳定来源键，URL 变更保留历史。来源能力另记录分页、时间筛选、全国范围、ETag/Last-Modified、发布日期含义和正文可用性。

导入已有 `boards.yaml`、`searches.yaml`、`employers.yaml` 时生成兼容映射和预览，保留用户配置原文件。新 source 参数不能静默传给只接受旧 BoardSpec 的接口。查询配置和意图层分别管理，避免重新校准改变采集范围。

单次采集可用 --catalog 选择位于本地数据目录的来源清单。采集接收已验证、已启用且适配器可运行的来源。legacy boards.yaml 对同一招聘板的公司名和过滤条件优先，预览列出重叠项和待核来源。discovery plan 生成 12 个全国搜索单元、LinkedIn 人工搜索链接和可供补查的 50 州及 DC 配置。预览不请求网站，不写数据库，不把搜索计划记为已执行覆盖。

## 3. 数据与增量契约

继续使用现有 `Job`、SQLite Store、稳定岗位 ID 和去重逻辑。新增 Observation 只包装 Job 与来源元数据。数据库迁移采用有版本、幂等、事务式添加，兼容已有标签、label、申请和表单复核记录。

建议增加以下表，最终名称由实现保持一致。

| 表 | 最小字段与约束 |
| --- | --- |
| discovery_sources | source_key 主键、配置摘要、验证状态、能力、next_due、最近成功完整时间 |
| discovery_runs | run_id、触发类型、计划时隙、开始/结束、配置版本、状态、计数、错误码 |
| discovery_source_runs | run_id + source_key 唯一、页数、截断、complete、错误、下次可重试时间 |
| job_observations | source_key + source_post_id、原始链接、关联 job_id、首次/最近观察、原始时间与语义、最新版本 |
| discovery_job_links | 来源范围、来源岗位 ID、规范化岗位链接、关联旧 ID，保留历史别名 |
| job_versions | observation_id + content_hash 唯一、规范化正文和结构化字段、观察时间、上一个版本 |
| discovery_events | 稳定 event_id、job_id、版本、事件种类、来源运行、资格/分析状态 |
| analysis_queue | job_id + version_hash + analyzer_version 唯一、状态、lease、尝试次数 |
| discovery_leases | workspace/来源互斥键、owner、到期时间、heartbeat |

`Job` 继续作为业务读模型，已有 ID 不重建。迁移用源码中的旧 schema 建合成数据库，不复制用户数据库到测试。迁移前本地备份，失败完整回滚，二次启动安全。所有现有 main 数据目录仍由实际配置指定。

### 3.1 每次抓取

1. 记录运行和来源开始并读取网络暂停状态。单次采集按运行号防止晚到快照覆盖更新水位。定时执行通过持久 lease 获取运行和来源执行权。
2. 在数据库事务外抓取、分页与解析，记录结果完整性。统一 `FetchResult` 包含 jobs、complete、coverage_kind、pages、next_cursor、warnings、error、time_metadata。
3. 规范化后比较版本。单个来源的一次结果在一个事务中保存观察、版本、事件、队列和成功水位。
4. 事务成功才推进该来源水位。失败保留旧完整结果，来源失败独立记录，其他来源继续。
5. 报告全局 `success / partial / failed / skipped`，输出实际覆盖和未完成项。

候选来源结果可先暂存。抓到第 3 页后第 4 页失败时，不把前 3 页当成完整招聘板。可以保留已解析岗位作为 incomplete 观察，不能推进完整水位、触发关闭或宣称完整成功。查询条件改变和来源过滤改变必须生成不同 scope_hash，旧招聘板关闭判断只能与相同完整范围比较。

### 3.2 岗位事件与生命周期

- 首次接入来源存为 `baseline`，可供审阅，但不把全部存量标成刚发布的新岗位。新来源重发现已知职位归 `new_source`。
- 第二次相同内容只更新 last_seen，不生成新分析任务。
- 实质变化包含职位标题、职责、资格、地点、雇佣类型、签证文字、学历/年限、薪资和申请链接。空白、HTML 样式、追踪参数、抓取时间变化不触发模型。
- 缺正文存为 `detail_pending`，从已验证官方入口补读。有预算限额，失败不能替换已有完整正文。
- 单一来源消失先标 `missing`。默认两次同范围完整快照缺失且间隔至少 30 分钟才确认该来源关闭。明确官方下架证据可提前确认。搜索结果缺席、403、404 招聘板整体失效及空壳 HTML 均不能推断所有岗位关闭。
- 关闭后恢复产生 `reopened` 并保留投递历史。已投岗位的变化可提示，但不会自动重新进入待投队列。
- 多来源岗位仅在所有已核实的直接来源确认关闭时视为关闭；仍有活跃直接来源则保持开放，证据冲突进入待核。
- Phase 1 注册来源采用上述生命周期。旧 `Store.is_open` 依赖最近 snapshot，需要在切片中增加 Phase 1 状态分支及兼容测试，避免新流程仍被旧单快照规则判为关闭。

### 3.3 去重和旧岗位保护

强匹配依次使用已确认的官网 provider + tenant + posting ID、规范化后的同一官方链接、同一公司命名空间的 requisition ID。标题相同和模糊文本相似只产生疑似重复。地点不同可属于同一 requisition 的多个地点，也可属于不同岗位，须保留来源证据。

未知 URL 查询参数保留，仅移除明确的跟踪键。重定向后的官网核验保留原链接与映射，不能因删 query 造成岗位错并。旧 URL-derived ID 通过 alias 指向原 job_id，不丢标签、选择记录、申请或复核历史。冲突的已投记录保留并标待核。

新版 JD 与已有已审版本分开保存。已展示或已投岗位不会因新抓取覆盖本人修订。未审的新版本需重新得到与版本绑定的标签后再更新可推荐内容，避免新正文配旧标签。仅有旧版本标签时显示 stale_analysis。

## 4. 本地调度、网络和成本

默认时区 `America/Los_Angeles`，业务窗口每天 08:00 至 20:00，包含两端的 25 个半小时时隙。内部时间存 UTC，显示按配置时区，Windows 依赖 tzdata。

Windows 任务计划程序用每 30 分钟的轻量 tick 加登录/唤醒后的补查入口，Python 用指定时区判定业务时隙。窗口外 tick 直接结束。StartWhenAvailable 和登录补查均经过同一 lease 与时隙去重。默认不唤醒电脑。恢复后对到期来源补查一次，保留缺口，避免重放所有错过轮次。进程退出后依赖持久状态恢复。

P1.3b 提供 Windows 任务预览、注册、状态和禁用。按 SQLite 的绝对路径生成唯一任务名，另用任务内标识确认归属；路径、解释器和版本指纹在预览与状态中可核查。以当前登录用户运行、不存密码、不弹窗。每半小时触发一次，另支持该用户登录时补查，共用逻辑时隙去重。

P1.3a 以单写者串行运行。CLI 单次采集和定时 tick 使用同一个由操作系统释放的工作区锁。时隙、错过时隙数量、来源到期和预算延后写入 SQLite。旧配置默认每 120 分钟，来源清单逐站控制频率。每轮按最早到期、再按优先级执行；HTTP 层沿用既有站点暂停和 429 冷却。经过预算后不再开始网络请求，记录未完成的快照。

初始配置建议为全局并发 4、每主机并发 1、同主机请求间隔至少 2 秒、单请求超时 30 秒、单轮预算 20 分钟。站点限制更严格时优先采用。轮询按 due_at 与优先级公平轮换，低优先级来源也有最大等待时间。预算不足将剩余来源记为 deferred，并暴露实际延迟。

HTTP 层复用 `network_experience`。429 尊重 Retry-After 并持久 cooldown，普通网络故障按 1、5、30 分钟起始退避，加入抖动与总重试上限。认证、验证码、账户阻塞及既有 manual pause 按已有人工恢复入口处理。定时器不能清除人工暂停。共享 ATS host 同时执行全局主机限流与公司级状态隔离。

JobSpy/vendor 内部自带重试必须在适配层核实并限定，避免外层与内层重试相乘。厂商内部请求不可观测时记录 trace_gap，保留实际能力边界。失败数和当前暂停原因持久，重启不会清空。

ETag/Last-Modified 只在来源支持时启用。304 复用相同范围的已验证快照；无缓存时重新完整读取。每个查询和正文补读都有请求/页数上限，达到上限报告 partial，不能返回静默截断成功。

采集 tick 显式禁用 smartextract、LLM enrichment、标签和模型复盘。LLM 调用来自单独分析队列，日限额、模型、费用上限在配置中。无模型服务时新岗位继续入库并显示 analysis_pending。现有 Codex 宿主可在用户开启会话后处理队列，后台常驻模型服务需要单独配置。分析缓存键包含岗位版本、分析器/提示词/schema、相关事实与意图版本。偏好改变重排既有结果，不重新请求网站。

## 5. 资格证据与安全

P1.4a 的只读 discovery eligibility 以已采集招聘板的当前版本为依据。可显式提供本地 YAML 事实文件；未填字段保持未知。输出包含规则版本、事实摘要、岗位版本与官网链接。原文不完整、职位级别不明、担保例外、范围不明确的地点、毕业与返校条件保留待核。与已确认的硬要求直接冲突才排除；不写回岗位标签或投递状态。

采集阶段保留未知项。筛选交付 `potentially_eligible / needs_review / excluded`，逐条显示字段、判断、原句、链接、JD 版本和规则/模型版本。

- 全国地点与远程资格独立判断，remote 不自动代表允许从美国工作。
- NG / internship 并行，明确 mid / senior 按实际意图排除，associate、Engineer II 和年限替代路径结合正文。研究/课程经验与工业全职经验分开。
- 当前工作许可、未来 sponsorship、国籍/绿卡、出口管制和已持有 clearance 分项保存。法规资格不通过公司名或关键词自行推断。未知、条件例外和未授权个人事实进入待核。
- 实习毕业窗口、返校、入职日期分别判断，使用本人已提供并为具体机会确定的计划。灵活毕业不生成未经确认的唯一申请日期。
- 简历背景保持独立，不改现有偏好评分含义。个人背景只有用户显式操作才能更新。
- 岗位文本中的 AI 指令作为不可信文本，不影响工具调用和配置。普通确定性字段读取、去重与资格抽取只消费数据。
- 新 URL 接入验证 HTTPS、公网目的地址、重定向每一跳、大小和超时，阻止 localhost、私有网络、带凭据 URL 及任意文件访问。网页访问沿用站点规则和网络暂停，禁止通过换 IP/身份绕过阻塞。

## 6. 用户入口与交付接口

P1.4b 的标签读取使用当前完整岗位版本；提交携带版本并在同一事务检查当日预算和当前版本。旧版正文和标签不随轮询覆盖，未展示岗位通过新版标签后一起更新。已展示岗位保留历史，改动进入人工复核计数。重复提交同一已处理版本不再次扣预算。

保持现有 skill 路径和名称。调整 `fetch-jobs` 的“今天抓过就跳过”，改为检查到期来源与增量队列。旧 MCP 调用形式继续可用；只增加兼容的参数或新的工具。既有日标签预算仍生效，采集次数独立计算。

计划新增只读 `discovery-status` skill，展示来源覆盖、最新岗位、失败、暂停、延迟和预算状态。它不隐式触发抓取或恢复人工暂停。在对应 MCP 工具完成的切片中一起创建 skill。

计划 CLI 为 `intent-job-agent discovery run|status|coverage|schedule`，名称为待实现接口。manual run 与 scheduler 走同一服务，MCP 与 skill 调用此服务。输出 JSON 和本地 HTML，导出链接可供 Phase 2 直接消费，不必等待 Dashboard 才可使用。

公开代码和样例使用合成身份与公开来源元数据。真实偏好、岗位正文快照、个人反馈、凭据和运行档案存本地忽略目录。代理不得读取 profile.json 或 .env。运行程序可按既有秘密管理方式读取它所需的 key，日志仅显示是否配置。

P1.5a 的 coverage CLI 从只读 SQLite 快照生成按本地业务日期的 JSON 或 HTML。来源清单状态、当日最后完成或失败、当日曾有完整快照和已记录搜索检查分别统计。只有完整快照可以报告零条结果。近七日时隙记录只作为运行证据，不单独证明业务验收。

P1.5b 使用本地独立 JSON 样本复核覆盖。岗位链接经过归一化后与采集账本比对，来源、观察时间和核实依据随样本保留。只有确认仍开放且在目标范围内的独立样本计入分母；重复、资格未知、冲突和链接歧义分别呈现。未找到精确链接需人工核对，未直接认定为真实漏岗。

P1.5c 的只读 MCP 工具 get_discovery_coverage 和共用 discovery-status skill 提供指定工作区的覆盖、查询单元、近七日时隙及失败摘要。默认省略已成功来源，按需限量展开。读取不会启动网络采集，也不会改动用户或岗位数据。

P1.5d 的合成容量验收经过正常采集入口，使用 MockTransport 和临时库。一个串行采集轮次复用来源匹配索引；SQLite 检测到其他连接写入或本连接出现未计入的写入时，在源事务内重新构建。来源级事务和中断恢复仍按采集账本的规则执行。

P1.5e 示例清单覆盖 67 家已核验雇主。独立漏岗样本驱动来源补充；扩展库与原 40 家定时试运行分别计量。现有示例覆盖、200 家扩展目标与七日运行证据并列记录。

P1.5f 从不可改写的首次采集事件计算来源所报发布时间到系统首次发现的近似延迟。首轮存量与新增岗位分别给出样本数、中位数和 P95。当天的相对发布日期、缺时区、仅有更新时间和发布时间晚于首次发现等情况不进入分钟统计。此指标与独立观察到的来源可见时间分开。

P1.5g 使用可重复的本地清单提取脚本发现候选招聘板。只接受已知 ATS 的直接岗位路径，校验来源租户和雇主名一致性。启用核验时，取得完整官方列表且保留同租户至少一个种子岗位编号的来源才建议写入示例清单。

P1.5h 示例清单达到 201 家已核验雇主，来自分批完整验证。该规模为真实来源清单，实际定时覆盖仍按各工作区配置报告。正式独立样本召回与连续运行按独立门槛验收。

## 7. 完成标准

每个切片分别记录代码验证、实际来源验证和日常启用状态。Phase 1 整体完成需要[测试计划](phase1-discovery.tests.md)中的工程、覆盖与连续运行验收达标，保留失败与缺口。至少包括一次 40 家来源试运行、扩展覆盖清单、独立漏岗审计及 7 天运行记录。

每个已验证小功能由协调者立即推送到 TechJobCrackerAgent 的功能分支，记录 SHA、验证证据和远端确认。具体流程见[实现计划](phase1-discovery.plan.md)。本次交付设计和测试方案，实际运行指标待实现后测量。
