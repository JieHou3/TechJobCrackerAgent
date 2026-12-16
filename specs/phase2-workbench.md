# Phase 2 求职工作台

## P2.0 离线读取

从源码根目录运行 `uv run python -m intent_job_agent.workbench sync --source PATH --state PRIVATE_DIR`。
传入发现 SQLite 和独立私有目录（建议放在被忽略的 data/local 下）。不用日常库。仅首次运行建立静默基线。
每个来源以最后完整事务为游标。整轮部分失败时保留失败来源原貌，单独报告最近一次尝试。
保存发布 ID、来源、可用版本、各观察入口、首见、最近观察和事件。仅当前有效且有对应正文的版本可进入机会列表。
专题按来源最新快照展示，明确标为未核线索。健康摘要显示采集时间、缺口及来源进度。
重跑不产生新事件。意外中断后整批重试。源回退或换库应停下核查。无模型、网络、反馈或投递。

## P2.1 只读收件箱

同步后执行 `uv run python -m intent_job_agent.workbench_web --state PRIVATE_DIR`，打开输出的回环地址，Ctrl+C 停止。
仅在本机使用。按岗位、公司、地点、编号、职级关键词、事件与专题筛选，可翻阅完整快照。精选不限制完整列表。
展示首见、复核时间、版本、来源、官网入口与采集状态。筛选与打开页面不写入业务库。专题链接不冒充官网。
不信任岗位文本。仅允许公开 HTTPS 域名格式的官方来源链接，不加载远程资源。

## P2.2 资格证据与优先审阅

工作台私有目录可提供 eligibility.yaml，字段采用 Phase 1 EligibilityFacts。未提供的个人事实保持未知。
同步时按发布、版本、规则、事实指纹缓存证据。保留待核原文及每项依据。方向命中和标题级别只作分流。限美国时，优先提醒要求存在美国地点线索。地点缺乏线索时单列待核，保留查找入口。州名线索不替代资格核实。
明确排除单列检查，不出现在常规机会里。同公司可筛选且逐岗独立核验。5 小时窗口仅适用于经核实的原始发布时间。

## P2.3 私人审阅

同步后加 --review 打开可编辑模式。默认只读。动作只适用于当前发布版本，记录时间、版本、前值、后值、优先级、本人备注和事实引用，可查询更改过程。
本人可标已读、待核、准备材料、等内推、稍后或已处理。查看链接不会改变求职意图或申请记录。岗位重新发布或资料改变后须复核。
保存前核查同源会话、当前发现库、证据、版本和审阅序号。不能将已排除岗位推入材料队列。

## P2.4 静默通知

同步在相同事务中写入通知候选、抑制原因和撤销记录。首次基线、非当前版本、宽标题与硬排除不提醒。适配方向但仍需核实的岗位明确区分。
08:00–20:00 太平洋时间以外合并至下一窗口，补采按轮合并，重复同步不追加。页面显示拟发、抑制与撤销数量。
使用 `uv run python -m intent_job_agent.workbench_outbox --state PRIVATE_DIR --replay RUN` 离线核查历史新增对当前版本的影响。历史回放不写入发送队列。
发送尝试必须先留记录，再调用适配器。超时或进程中断视为送达未知，不盲目重试。

## P2.5 提醒通道与采集告警

运行 `uv run python -m intent_job_agent.workbench_alerts --source PATH --state PRIVATE_DIR` 单次同步并预览。加 --watch 后本机前台循环，Ctrl+C 退出。默认不发送。
仅本人明确启用才可使用 --deliver windows 或 --deliver telegram。启用后不追发过去的静默数据。限单一接收者和单一通道，每分钟至多一次，送达不明不自动重试。
Telegram 使用进程环境 TECHJOB_BOT_TOKEN、TECHJOB_CHAT_ID 与 --confirm-chat 指定的同一私人会话，按 [Bot API](https://core.telegram.org/bots/api#getchat) 验证。禁止保存令牌。Windows 使用 [NotifyIcon](https://learn.microsoft.com/en-us/dotnet/api/system.windows.forms.notifyicon.showballoontip)。
只发编号、数量和原因。连续漏采或多来源问题合为一个故障事件，恢复另记。电脑离线时本机无法实时告警。

## P2.6 阶段验收与材料交接

源码根目录运行 `uv run python -m intent_job_agent.workbench_web --state PRIVATE_DIR --source PATH --review --open`，仅在前台开启本机静默观察及浏览器。关闭控制台停止。省略 --source 只浏览最近一次同步快照。
`uv run python -m intent_job_agent.workbench_report --state PRIVATE_DIR` 查看分时样本、连续监控缺口、延迟、误报漏报抽查和主动审阅耗时。加 --handoff 读取当前本人选择的材料清单，复核最新发现版本，输出发布号、JD 版本、事实引用编号和优先级。事实编号仅为用户指针，需由后续阶段独立查证。无申请操作。
工作台仅在本人保存时记录审阅结果、可选通知质量和该详情前台累计秒数。页面加载不作选择。三日证据按太平洋时间完整窗口核实，不用单个心跳代替全天。无样本指标留空。来源观察至进入队列是代理指标，不代表精确事务提交时间或手机已读。
