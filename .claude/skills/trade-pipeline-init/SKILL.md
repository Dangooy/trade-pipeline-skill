---
name: trade-pipeline-init
description: "初始化或更新 Trade Pipeline 的本地公司、买家和贸易默认配置。Use for explicit setup or configuration changes. Inquiry preview needs no setup."
---

# Trade Pipeline 配置

只在用户要初始化或修改配置时使用。单纯核对询价走 trade-pipeline-run 的 --review-rfq。缺少配置时仍可预览。

1. 确认项目及当前版本的实际配置路径。仓库版默认读取 trade_pipeline/config/config.yaml，打包版路径由 trade_pipeline.paths.config_path() 决定。示例值和空字段均视为待确认。使用公司私有配置时避免改动或提交仓库中受跟踪的示例文件。CLI 可用 --config-file 指向私有配置。
2. 只收集本次要补充或修改的字段。核实销售主体、已确认买家、贸易条件及地点、币种、按件或重量的计价口径、付款条件和交期。银行账户、包装方式、检验承诺和报价有效期没有依据时留待确认。不能从订单数量单位推导报价单位。
3. 新配置可参考本版本示例的结构。已有配置只改授权字段，保留其他主体、买家、模板和未知键。沿用实体 ID，新增时检查重名及引用冲突。先展示修改范围并遮盖敏感信息。未经授权不持久化订单临时条款。
4. 使用安全 YAML 读写，在同目录暂存后重新读取，核对 sellers、buyers、terms_templates 和 format_defaults 的引用，保留可恢复副本。禁止将真实资料加入版本控制、提交到外部服务或写进技能说明。
5. 报告本次配置路径、实际改变的键、尚缺项及验证结果。不要自动出单。首次在空环境中也可使用 python -m trade_pipeline init，先检查目标和向导的覆盖行为，已有业务配置不得用初始化向导覆盖。
