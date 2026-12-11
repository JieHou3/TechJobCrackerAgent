# Phase 1 来源研究与接入清单

检查日期为 2026-12-10。下表区分当前代码和已查阅的接口资料，具体站点连通性须由 P1.2 实测。公开岗位接口按提供者与站点规则访问，失败和限流交给同一网络 guard。

| 来源 | 已核对的事实 | 项目现状与实施要求 |
| --- | --- | --- |
| Greenhouse | Job Board GET 可取公司岗位，content=true 含正文，返回 updated_at；单岗接口文档含 first_published，可能限流 | 已有解析器。列表更新时间不得冒充首次发布；必要时缓存单岗详情时间。保留 requisition_id 和多地点信息。[官方文档](https://docs.greenhouse.io/job-board.html) |
| Lever | 官方 Postings API 支持公司岗位、分页，提供 global/EU 入口 | 已有 global 解析器。企业 API 区域与工作地点分别处理，EU tenant 也可能有美国职位。新增区域时更新 URL 校验与网络 scope。[官方仓库](https://github.com/lever/postings-api) |
| Ashby | 公开接口按 board name 返回当前发布岗位，publishedAt 是最近发布时间，isListed 表明是否公开列出 | 已有解析器。保留发布时间语义及重新发布历史，处理 secondaryLocations。[官方文档](https://developers.ashbyhq.com/docs/public-job-posting-api) |
| Avature | 项目有列表与详情适配器 | 按实际公司验证分页总数、详情补读与关闭语义，通用域名不等于所有站点已支持。参考仓库 avature.py |
| Workday | 项目 vendor 已有招聘站列表/详情访问及适配层地点修正 | 按公司官网确认 tenant/site，记录全分页、详情失败及 endpoint 漂移。每站实际契约为准，避免宣称存在统一无限制公共 API |
| JobSpy 聚合站 | 当前项目文档列出多站搜索，注明结果上限与错误/warnings，Google Jobs 当前不可用 | 验证锁定版本的能力与实际 attrs。对允许自动接入的来源逐个验证，保留失败与忽略参数。LinkedIn 采用下列独立入口，google 不纳入初始成功覆盖。[项目文档](https://github.com/speedyapply/JobSpy) |
| LinkedIn Jobs | 站内支持职位搜索、过去 24 小时过滤，以及每日或每周的原生提醒 | P1.2 交付全国关键词清单、本人打开的搜索入口与导入。可选接收用户授权的提醒邮件，使用官网核验和去重。LinkedIn 限制自动抓取与第三方网站自动化，JobSpy 能力与平台授权分别验证。[筛选](https://www.linkedin.com/help/linkedin/answer/a507441/filter-and-sort-job-search-results?lang=en) / [提醒](https://www.linkedin.com/help/linkedin/answer/a508396) / [自动化规则](https://www.linkedin.com/help/linkedin/answer/a1341543) |
| SmartRecruiters | Posting API 文档有公司岗位列表/详情，当前概览还包含鉴权要求 | 先确认目标公司的公开入口与身份需求，成功后实现可测适配，避免假定所有端点匿名可用。[概览](https://developers.smartrecruiters.com/docs/posting-api) / [端点](https://developers.smartrecruiters.com/docs/endpoints) |
| 自建站 / iCIMS / SuccessFactors / Oracle | 尚无本轮通用适配验证 | 优先解析官方 sitemap、公开列表和 JobPosting JSON-LD；按公司接入。Google 文档的 datePosted 表示原始发布日期；Indexing API 面向发布者提交更新，无法提供候选人全网职位查询。[结构化数据](https://developers.google.com/search/docs/appearance/structured-data/job-posting) / [Indexing API](https://developers.google.com/search/apis/indexing-api/v3/using-api) |
| Brave 搜索 API | 有结构化 web search、国家与 freshness 参数，需要 API key | 可选跨公司发现入口，缓存查询并核验官方职位。搜索 freshness 表示搜索索引过滤语义，不能作为雇主发布日期。[官方文档](https://api-dashboard.search.brave.com/documentation/services/web-search) |
| New Grad 专题 | SimplifyJobs 维护公开 full-time 清单 | 解析公司、职位、地区和链接，保留 repository revision，官网复核；清单中未出现不意味着关闭。[清单](https://github.com/SimplifyJobs/New-Grad-Positions) |
| Internship 专题 | SimplifyJobs 有 2027 实习清单 | 版本年份可配置，校验链接与官方要求；只取公开数据，遵守清单许可和来源标注。[清单](https://github.com/SimplifyJobs/Summer2027-Internships) |

## 公司 inventory 的构建

下列名称是查找官网入口的候选范围，接入时必须填写已核验官方 URL、provider、tenant、能力和验证时间。它们当前属于候选，不能计为已成功抓取，也不代表正在招聘或符合某位用户的资格。

- 半导体/工业候选包括 Micron、Applied Materials、ASML、KLA、Lam Research、Intel、AMD、NVIDIA、Qualcomm、Broadcom、Texas Instruments、Analog Devices、Marvell、GlobalFoundries、TSMC US、Samsung Semiconductor、Siemens、Honeywell、GE、Bosch。
- AI/软件/云/数据候选包括 Amazon、Microsoft、Google、Meta、Apple、Salesforce、Adobe、ServiceNow、Oracle、IBM、Databricks、Snowflake、MongoDB、Confluent、Datadog、Cloudflare、Scale AI、OpenAI、Anthropic、Palantir。
- 数据岗位的跨行业候选从金融、支付、医疗、生物科技、零售、物流、能源和工业软件扩展，使用四方向查询矩阵发现雇主，避免行业名单成为硬过滤。
- 开放式发现每天记录新公司数量、已验证入库数量和仍待核的官网入口。公司列表支持多 ATS、多地区招聘站和校招专属入口。

第一批 40 家应按岗位方向、企业规模、行业和 ATS 类型分层选取。后续 200 家目标由真实官网验证形成 registry，所有数字保留去重分母。初期可先部署 40 家，但整体 Phase 1 验收仍需处理扩展覆盖和独立审计。

## 时间字段映射

| 来源字段 | 存储语义 |
| --- | --- |
| Greenhouse 列表 updated_at | source_updated_at |
| Greenhouse 单岗 first_published（实际提供时） | source_first_published_at |
| Ashby publishedAt | source_last_published_at |
| JobSpy date_posted | source_reported_date，另记录来源解释与日期精度 |
| JobPosting datePosted | source_first_published_at，保留原文与时区/精度 |
| 本地首次抓到 | first_seen_at |
| 搜索引擎 freshness 命中 | query_filter_metadata |

缺失时间保存 null。日期精度只有天时不伪造小时。重发、聚合入库和首次发布分别展示。新岗速度指标同时报告可计算分母。
