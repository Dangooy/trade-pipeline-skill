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

## 区分留货与验收差额

在按件核对的结算版本中，可在顶层增加 `"receipts":[{"sku":"DIN 125 A M6 ZP","ref":"Receipt!F8","received":290,"short":10,"pending":0}]`。分别代表客户实收、拟认定的验收短数和拟补的未出运数。只覆盖有明确数量证据的行，`receipt_rows` 给出覆盖行数。未核对的行不得视作相符。

程序分别检查实收加验收短数是否等于结算 CI 件数，以及结算 CI 加留货是否等于 PI 订购数。后者仅适用于未变更的订单基数。遇到增减单、已取消的数量、按重量折算件数或分批发货，先审查版本与业务证据。差额仅提示核查，不能自动确定补货或赔偿。
