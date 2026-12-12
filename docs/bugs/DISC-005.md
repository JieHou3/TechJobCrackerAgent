# DISC-005 · 链接命中掩盖了多少漏岗

2026-12-11 · P1.6g · codex/discovery-frozen-audit · 合成验证，真实独立审计待做

## 复现与教训

在 91915ad 用 6 个已独立确认的合成目标，分别构造关闭、同链两岗、错并两岗、晚到和无记录。旧链接统计能命中 4 个，正确保存为 0。旧接口无法表达截止时间或阶段证据。根因是历史 URL 表没有保存对应时点的有效版本。真实受影响数量未知。

## 复核办法

见 tests/test_discovery_audit.py 中 cutoff、stage_receipts、later_observation 用例。保留旧指标，另看 stages。用 discovery audit --file frozen.json --evidence proof.json，文件放隔离数据目录。样本根对象有 cutoff 和 observations，独立记录补充 scope、post_id、location。凭据含 sample_sha256、collector、events，每条提供 scope、post_id、version、screened_at、decision、reviewed_at，最后一项表示审阅入口首次可读取的时间。所有时间带时区。旧数据无凭据不推断通过。

10 个合成目标正确保存 8、初筛保留 7、可审阅 6。截止后补录不增加计数，同一截止时间内的修正重放可达 7。原始样本变动拒绝复用旧凭据。截止后再次刷新，历史状态缺证据报未知。保留冻结库、样本、原凭据和原始输出，重放另存。只读实现无需迁移，可继续查看旧指标。

## 局限

摘要校验不能证明人工材料真实或抽样独立。没有自动存档或来自各阶段的完整事件生产链。多路径冲突保守处理，位置按文本核对。及时性、重复推荐和新留出集需另验。提交与 CI 见同日收尾记录。

## 2026-12-12 · P1.8a

discovery freeze 以只读事务捕获当前真实版本和资格判定，分析完成并有相符标签与链接时才产生可读凭据。test_capture_is_append_only_and_requires_actual_version_tags 验证旧报告不变、未标注不计、职级变化后拒绝旧凭据。记录冻结时实际检查的时刻，不能倒推首次就绪时刻。目录有 SHA256 清单，非防篡改签名。独立样本需另行核验。
