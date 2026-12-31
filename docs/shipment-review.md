# PI、CI、PL 版本核对

从同一订单的三份文件分别提取记录，按同一套行键对应原件。每次固定一组版本。执行 `python -m trade_pipeline.validation.shipment_review records.json`，只读输出 JSON，退出码 0 表示输入记录内无差异，1 表示有差异，2 表示输入无法核对。运行前检查原件身份、表头、隐藏行、行覆盖和公式缓存。工具不直接读取 Excel，也不确认实装或放行订单。

```json
{
  "order":"DEMO","unit":"pcs","currency":"CNY",
  "pi":{"order":"DEMO","currency":"CNY","unit":"pcs","qty":300,"kg":6,"total":30,
    "lines":[{"ref":"PI-v1!D8","sku":"DIN 125 A M6 ZP","qty":300,"kg":6,"basis":"MPCS","price":100,"amount":30}]},
  "ci":{"order":"DEMO","currency":"CNY","unit":"pcs","qty":300,"kg":6,"total":30,
    "lines":[{"ref":"CI-v1!E9","sku":"DIN 125 A M6 ZP","qty":300,"kg":6,"basis":"MPCS","price":100,"amount":30}]},
  "pl":{"order":"DEMO","unit":"pcs","qty":300,"kg":6,
    "lines":[{"ref":"PL-v1!B5","sku":"DIN 125 A M6 ZP","qty":200,"kg":4},
             {"ref":"PL-v1!B7","sku":"DIN 125 A M6 ZP","qty":100,"kg":2}]}
}
```

- 数量单位 `pcs` 配 `PC` 或 `MPCS`，单位 `kg` 配 `KG` 或 `TON`。单一币种，核对金额到分。计件 PI 理论净重和出运实重可能不同，直接检查 CI 与 PL 的净重。需另查毛重、箱数、托数、提单、收货与付款。
- 每张表的 `qty` 和 `kg` 为表头或表尾总量。无显示合计时应独立遍历全量源行复算，并注明为派生值。PI 和 CI 的 `total` 使用原文件金额。行额按原值输入，不把复算结果覆盖到源数据。折扣、运费、分批、补发及人工调整会产生待核项。
- `sku` 在 PI 和 CI 内唯一。规格相同但订单行不同的，应加稳定的订单行号。PL 可跨托拆行，每条 `ref` 在单据内唯一。单位和名称需事先统一。差额方向为后者减前者，保持正负，不用总量抵消品种差异。
- 命令核对的是输入记录。若两份资料同源、漏行未入表、实际箱内数量与记录不同，仍须逐箱验收和查证。
