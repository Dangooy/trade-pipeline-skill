# RC1 scope and coordination

Base bff0d8ba38ea01bf9bf65d0f5fe127cb980b3be9 (PR #5). This branch is the sole integration candidate. Work is coordinated by the batch 0/1 integration thread. Keep other experimental branches and frozen protocols unchanged. Check this branch head before writing. Do not force push.

* Batch 0 reviews source evidence, snapshot reuse and price writeback. Freeze the baseline and compare identical mappings.
* Batch 1 is limited to quantity boundaries, explicit price headers, blank-exclusion evidence, unresolved conflicts and separation of archive and scoring tools. Only fictional tests in git.
* Defer heuristic routing, expanded retries and document release changes. No merge to main. No customer data, approvals, fixture prices or answers in production. Keep mail and shipment shadow checks separate.

## RC1 操作边界

只在候选环境使用。旧映射快照需用原件和原映射重新核对，旧报价请重新生成后复核。正式签发流程不变。件数表同时有明确 kg/pc 和订购 kg 列时，按原值精确比较，差异只返回预览和 weight_conflicts，不自行调整单位或舍入。其他写法仍需人工核对。单格拆分在 source_fragment 保存数量前的原文，description_raw 沿用已有分隔符选项。人工核对保留型号内部连字符。

### 人工决定

由操作员维护私有目录 ~/.trade-pipeline/rfq-v1/decisions/，文件名为原件小写 SHA-256 加 .json，禁止使用客户提供的文件。原件与映射均按文件字节计算摘要。操作员先核实证据，采用原子替换写入。模型只读，禁止代填、删改或根据报错自行确认。运行账户必须由部署者限制写权限。摘要只能发现内容变化，不能证明身份或证据真实性。

未决时写入 {"decision":"CONFLICT"} 或 {"decision":"HOLD"}，同一原件改映射仍暂停。解决后保留历史记录于目录外，用下列字段完整替换，示意值不得直接使用。

```json
{
  "source_sha256": "<workbook digest>",
  "plan_sha256": "<mapping digest>",
  "sheet": "Sheet",
  "cells": ["C5"],
  "reviewer": "<operator>",
  "confirmed_at": "2026-01-02T10:00:00+08:00",
  "evidence_ref": "<private reference to customer confirmation>",
  "decision": "EXCLUDE_BLANKS"
}
```

空量需另传 --confirmed-blank-cells "C5"，按行列全。没有空量的冲突解决用 RESOLVED 和空数组，正常无冲突且无空量不需要文件。记录摘要变更、丢失或出现新冲突后，旧快照不得转报价或回填。不同原件版本由操作员关联，系统不会跨文件自动识别同一订单。件重矛盾不能靠人工记录覆盖。

### 实验入口

* experiments.rfq_archive 提供 v0.5 旧包只读 book/check，取自 4b0f76b。ENGINE 仅用于核对旧包版本。盲测采集和冻结仍使用原环境。
* experiments.tool_eval 提供 v0.6 离线 same/metrics，取自 936d91c。保留原评分定义，恢复次数不代表业务纠错。
* 两份 V04.md 均保留在各自原提交，不在同一路径覆盖。正式代码不导入上述模块。
