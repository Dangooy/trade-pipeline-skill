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

## DIN Excel

`python -m trade_pipeline.validation.din_review plan.json` 只读解析工作簿，输出 JSON。每次只做一次询价预览或一次历史三单复核。原件放在计划文件同目录或子目录，使用真实工作表名、源文件 SHA-256 和从 1 开始的行号。用 `sha256sum *.xlsx` 等命令获取版本摘要。先独立核实每个文件的订单、币种、工作表、单位、完整行范围及计价基数。计划中的元数据由调用者提供，程序不能证明选对了订单和表头。

```json
{
  "order":"DEMO","unit":"pcs","currency":"USD",
  "rfq":{"file":"input.xlsx","sha256":"替换为文件摘要","sheet":"RFQ",
         "first":3,"last":18,"cols":{"desc":"B","qty":"E","kg":"F"}}
}
```

询价从首个 DIN 分组行读到末条明细。空数量且空重量的规格列入 pending。计件需有总净重列，计重使用 kg，qty 和 kg 指向同一列。无净重列或单位混合时回到常规询价预览。多文件分别运行，再查重复与遗漏。

```json
{
  "order":"DEMO","unit":"pcs","currency":"USD",
  "pi":{"file":"pi.xlsx","sha256":"替换","sheet":"PI","first":5,"last":22,"basis":"MPCS","derive_qty":true,
        "cols":{"desc":"A","qty":"L","kg":"M","price":"N","amount":"O"}},
  "ci":{"file":"ci.xlsx","sha256":"替换","sheet":"CI","first":7,"last":24,"basis":"MPCS",
        "cols":{"desc":"C","qty":"N","kg":"O","price":"P","amount":"Q"}},
  "pl":{"file":"pl.xlsx","sha256":"替换","sheet":"PL","first":4,"last":28,
        "cols":{"desc":"B","qty":"E","kg":"F"}}
}
```

三单的 last 必须指向 TOTAL 合计行。无件数合计时才显式加 derive_qty，程序记录派生说明。PI 与 CI 每个规格只能有一行，PL 同规格跨托累加。输入有公式时读取缓存，formula_cache 列出坐标，不保证缓存为最新。缺缓存、隐藏映射列、范围内隐藏行、缺关键值或冲突时停止。退出码 0 表示映射范围内无数值差异，1 表示存在差异或待填询价行，2 表示不可解析。任何退出码均不授权签发。

候选键用于核对标准号、型式、公称尺寸或孔径及螺距。保留分组和原文，检查 notes 中的疑似拼写错误。材料、镀层、硬度等仍需人工辨认。若它们会区分不同商品，或多条订单行共用规格，改用上面的显式记录并加入可追溯的行号。历史 Excel 核对只覆盖映射的数量、净重和价格金额，不能验证托号、箱内实数及签章。

## 新生成文件的出单检查

主流程在临时目录内回读内置模板的 PI、CI、PL。逐行对照生成前订单，核对公式的引用和计价基数，检查数量、单价、净重、预算箱数及合计。只在三份都通过时整组替换。若文件布局不受支持，先停止核对模板。即使关闭预检也不能跳过正式文件回读。未定价兼容模式只生成带 DRAFT 的内部文件。公式检查不启动 Excel 重算。回读通过仍需用实装记录核对出货并取得业务授权。
