"""
pipeline/main.py — MVP 主编排脚本

链路：
  RFQ Excel → extract → parse → canonicalize → assemble → quote → PI → CI → PL

用法:
  python -m trade_pipeline --input <询价单.xlsx> --order <订单号> --buyer <buyer_id>
"""
from copy import deepcopy
from trade_pipeline.models.currencies import currency_spec
import argparse
import hashlib
import json
import os
import shutil
import tempfile
from contextlib import ExitStack
import sys
from pathlib import Path
from typing import Callable

import yaml

from trade_pipeline.extractors.excel_extractor import extract
from trade_pipeline.validation.workbook_gate import verify_generated
from trade_pipeline.paths import config_path, demo_config_path, output_root
from trade_pipeline.models.amounts import PricingError, invoice_quantity_unit
from trade_pipeline.understanding.llm_parser import parse
from trade_pipeline.understanding.canonicalizer import canonicalize
from trade_pipeline.understanding.assembler import (
    EntityResolutionError, assemble, resolve_entities,
)
from trade_pipeline.understanding.buyer_matcher import BuyerMatchError
from trade_pipeline.writers.quote_writer import QuoteWriter
from trade_pipeline.writers.pi_writer import PIWriter
from trade_pipeline.writers.ci_writer import CIWriter
from trade_pipeline.writers.pl_writer import PLWriter
from trade_pipeline.pipeline.price_updater import PriceUpdateError, update_prices
from trade_pipeline.validation.manual_completion import (
    ReviewItem, apply_review, generate_review,
)
from trade_pipeline.validation.engine import validate_order
from trade_pipeline.validation.cross_doc import (
    check_ci_pl_gross_weight,
    check_ci_pl_net_weight,
)
from trade_pipeline.validation.reporters import to_markdown, to_text

ProgressFn = Callable[[str], None]


# ── Pre-generation Check ─────────────────────────────────────────


def _write_precheck_md(report, output_dir: str, order_no: str) -> str | None:
    """落盘检查报告 Markdown：{order}_precheck.md。失败返回 None（不抛）。"""
    md_path = str(Path(output_dir) / f"{order_no}_precheck.md")
    try:
        with open(md_path, "w", encoding="utf-8") as f:
            f.write(to_markdown(report))
    except OSError as e:
        print(f"  ⚠ 检查报告落盘失败: {e}")
        return None
    return md_path


def _run_precheck(model, output_dir: str, order_no: str) -> dict:
    """跑生成前检查：渲染中文报告 → 终端打印 → 落盘 Markdown。

    纯副作用（打印 + 写文件）+ 返回报告对象与产物路径，不做阻断决策。
    是否因 error 停止生成由调用方按 CLI 标志决定。

    返回:
        {"report": ValidationReport, "precheck_md": <path>}
    """
    report = validate_order(model)

    # 终端用纯文本（不依赖 Markdown 渲染器）
    print()
    print(to_text(report))

    # 同时落盘一份 Markdown，纳入 outputs，便于回溯
    md_path = _write_precheck_md(report, output_dir, order_no)

    return {"report": report, "precheck_md": md_path}


def load_config(config_file=None) -> dict:
    with open(config_file or config_path(), "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)

    # 首启体验：模板 config.yaml 的 sellers/buyers 留空，示例实体放在
    # examples/demo_config.yaml（见 paths.py），但此前没有任何运行路径加载它，
    # 导致 README/SKILL.md 引导的开箱 demo 命令在 resolve_entities 硬阻断。
    # 这里仅内存合并、不落盘——不悄悄改用户配置；一旦用户配了真实 seller 即不触发。
    if not config.get("sellers"):
        demo_p = demo_config_path()
        if demo_p.exists():
            with open(demo_p, "r", encoding="utf-8") as f:
                demo = yaml.safe_load(f) or {}
            config["sellers"] = demo.get("sellers") or {}
            if not config.get("buyers"):
                config["buyers"] = demo.get("buyers") or {}
            print("      ⚠ config.yaml 无 seller，已临时使用示例配置"
                  "（examples/demo_config.yaml，仅本次运行生效）。"
                  "真实业务请先运行「初始化配置」。")

    return config


def _emit(progress: ProgressFn | None, msg: str):
    """Safe progress emit: falls back to print but never crashes on None stdout."""
    if progress is not None:
        progress(msg)
        return
    try:
        print(msg)
    except (ValueError, OSError):
        pass


# ── Step Functions ───────────────────────────────────────────────


def _extract_and_parse(input_path: str, use_llm: bool,
                       l1_cache_dir: str | None, l2_cache_dir: str | None,
                       output_dir: str, order_no: str,
                       total_steps: int) -> tuple[dict, dict]:
    """Steps 1-3: Extract → Parse → Canonicalize. Returns (rfq, partial_results)."""
    results = {"outputs": {}, "errors": []}

    print(f"[1/{total_steps}] 提取询价单: {input_path}")
    doc = extract(input_path, cache_dir=l1_cache_dir)
    fmt = doc.meta.get("format", "unknown")
    print(f"      格式: {fmt} | 行数: {doc.meta.get('rows', '?')} | Sheet: {doc.meta.get('sheet', '?')}")

    print(f"[2/{total_steps}] 解析询价单 ({'LLM' if use_llm else '规则'}模式)")
    rfq = parse(doc, use_llm=use_llm, cache_dir=l2_cache_dir)
    print(f"      产品: {len(rfq.get('items', []))} 条 | 货币: {rfq.get('currency', '?')}")
    if rfq.get("_llm_degraded"):
        print("      ⚠ 本次为降级结果：LLM 解析失败，已回退到规则模式，精度可能低于预期，请核对输出")
        print(f"        原因: {rfq.get('_llm_degraded_reason', '未知')}")

    if rfq.get("review_only"):
        raise PricingError(f"仅限核对，未出单。{rfq['review_reason']}。用 --review-rfq 查看。")
    rfq_path = str(Path(output_dir) / f"{order_no}_rfq.json")
    with open(rfq_path, "w", encoding="utf-8") as f:
        json.dump(rfq, f, ensure_ascii=False, indent=2)
    results["outputs"]["rfq_json"] = rfq_path

    print(f"[3/{total_steps}] 标准化字段")
    rfq = canonicalize(rfq)

    return rfq, results


def _assemble_model(rfq: dict, config: dict, order_no: str,
                    buyer_id: str | None, review_path: str | None,
                    interactive: bool, output_dir: str,
                    total_steps: int) -> tuple | dict:
    """Step 4: Assemble OrderModel. Returns model or error results dict."""
    print(f"[4/{total_steps}] 组装 OrderModel")

    confirm_buyer_id = None
    if review_path:
        try:
            from trade_pipeline.validation.manual_completion import ReviewFile
            review_data = ReviewFile.from_json(review_path)
            for item in review_data.items:
                if item.field_path == "refs.buyer_id" and item.resolved:
                    confirm_buyer_id = item.resolved_value
                    print(f"  → review.json buyer: {confirm_buyer_id}")
                    break
        except Exception:
            pass

    effective_buyer_id = confirm_buyer_id or buyer_id

    try:
        model = assemble(rfq, config, order_no, hint_buyer_id=effective_buyer_id)
        print(f"      buyer: {model.refs.buyer_id} | seller: {model.refs.seller_id}")
        print(f"      items: {len(model.items)} | format: {model.order.format}")
    except EntityResolutionError as e:
        # assemble() 在 format_defaults 缺 seller_id 时 fail-loud（v1.2.0）。
        # 与 resolve_entities 的同类错误一样返回结构化错误，不让异常冒泡成 traceback。
        print(f"  ✗ 实体解析失败: {e}")
        return {
            "outputs": {},
            "errors": [str(e)],
        }
    except BuyerMatchError as e:
        print(f"  ⚠ buyer 匹配失败: {e.extracted_name}")

        resolved = False
        if interactive:
            try:
                from trade_pipeline.cli.init_wizard import add_buyer_interactive
                new_id = add_buyer_interactive(config, e.extracted_name)
                if new_id:
                    model = assemble(rfq, config, order_no, hint_buyer_id=new_id)
                    print(f"      buyer: {model.refs.buyer_id} | seller: {model.refs.seller_id}")
                    print(f"      items: {len(model.items)} | format: {model.order.format}")
                    resolved = True
            except EOFError:
                pass

        if not resolved:
            review_items = [ReviewItem(
                field_path="refs.buyer_id",
                current_value=None,
                candidate_values=[c["id"] for c in e.candidates],
                confidence=0.0,
                source="matcher",
                reason=str(e),
                required_action="select",
            )]
            rp = generate_review(order_no, review_items, output_dir)
            print(f"  → review.json 已生成: {rp}")
            print(f"  → 编辑后重新运行: --confirm {rp}")
            return {"outputs": {"review_json": rp},
                    "errors": [f"需要人工确认 buyer: {rp}"]}

    if review_path:
        print(f"  → 应用 review: {review_path}")
        r = apply_review(model, review_path)
        print(f"     applied={r['applied']}, pending={r['still_pending']}")

    # Codex review 二轮 P1#2：seller 在 config 中不存在 → 硬阻断
    try:
        model = resolve_entities(model, config)
    except EntityResolutionError as e:
        print(f"  ✗ 实体解析失败: {e}")
        return {
            "outputs": {},
            "errors": [str(e)],
        }

    model_path = str(Path(output_dir) / f"{order_no}_model.json")
    model.to_json(model_path)
    print(f"      OrderModel → {model_path}")

    return model, model_path


def _write_quotation(model, config: dict, output_dir: str, order_no: str,
                     total_steps: int) -> tuple[str, dict]:
    """Step 5: Generate quotation with UUID anchoring."""
    print(f"[5/{total_steps}] 生成报价单 (含 uuid 列)")
    quote_path = str(Path(output_dir) / f"{order_no}_quotation.xlsx")
    writer = QuoteWriter(model, config)
    quote_info = writer.write(quote_path)
    print(f"      → {quote_path}")
    print(f"      uuid列: {quote_info['uuid_col_letter']} (隐藏) | 数据起始行: {quote_info['data_start_row']}")
    return quote_path, quote_info


def _lock_output(stack, root):
    lock = stack.enter_context((root / ".price-update.lock").open("a+b"))
    if os.name == "nt":
        import msvcrt
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _write_trade_docs(model, config, output_dir, order_no, total_steps, packing_review=None,
                      *, allow_draft=False):
    """Never replace any formal workbook before the complete set passes read-back."""
    root = Path(output_dir)
    result = {"outputs": {}, "warnings": [], "errors": []}
    try:
        if not order_no or Path(order_no).name != order_no or order_no in {".", ".."}:
            raise ValueError("订单编号不能包含路径")
        with ExitStack() as stack:
            _lock_output(stack, root)
            stage = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=root)))
            snapshot = deepcopy((model, config, packing_review))
            draft = allow_draft and bool(model.items) and all(i.unit_price is None for i in model.items)
            suffix = "_DRAFT" if draft else ""
            targets = [root / f"{order_no}{suffix}_{role}.xlsx" for role in ("pi", "ci", "pl")]
            revisions = {p: _file_revision(p) for p in targets}
            rendered = _render_trade_docs(model, config, str(stage), order_no, total_steps, packing_review)
            out = rendered["outputs"]
            review = out.pop("packing_review_json", None)
            if review:
                target = root / Path(review).name
                _commit_files([(Path(review), target)])
                result["outputs"]["packing_review_json"] = str(target)
            result["warnings"].extend(w.replace(str(stage), str(root)) for w in rendered["warnings"])
            result["errors"].extend(rendered["errors"])
            if result["errors"]:
                return result
            if order_no != snapshot[0].order.order_no:
                raise ValueError("订单编号不一致")
            roles = ("pi", "ci") if draft and review else ("pi", "ci", "pl")
            files = []
            for role in roles:
                src = stage / f"{order_no}_{role}.xlsx"
                if src.is_symlink() or str(src) != out.get(f"{role}_xlsx"):
                    raise ValueError(f"{role} 缺失或路径不符")
                target = root / src.name
                if draft:
                    from openpyxl import load_workbook
                    wb = load_workbook(src)
                    ws = wb.active
                    ws["A1"] = "DRAFT / 内部草稿 · " + str(ws["A1"].value or "")
                    ws.oddHeader.center.text = "DRAFT - NOT FOR ISSUE"
                    wb.save(src)
                    wb.close()
                    target = root / f"{order_no}_DRAFT_{role}.xlsx"
                files.append((src, target))
            if not (draft and review):
                verify_generated(snapshot[0], snapshot[1], stage, snapshot[2], draft=draft)
            if any(_file_revision(p) != old for p, old in revisions.items()):
                raise ValueError("运行期间已有单据发生变化，请重新核对")
            _commit_files(files)
            result["outputs"].update({f"{k}_xlsx": str(t) for k, (_, t) in zip(roles, files)})
            if draft:
                result["draft_only"] = True
                result["warnings"].append("内部无价草稿，禁止签发")
    except Exception as exc:
        result["errors"].append(f"整组核验失败，未签发: {exc}")
    return result


def _render_trade_docs(model, config: dict, output_dir: str, order_no: str,
                      total_steps: int, packing_review=None) -> dict:
    """Steps 6-8: PI + PL + CI generation.

    v1.1.0: 接受可选 packing_review（PackingReview 对象）传给 PLWriter。
    PackingInfoMissingError 时自动生成 review.json，供用户填写 + --confirm-packing 重跑。

    T1 修复：PL 在 CI 之前生成。PLWriterLite 按托盘数算真实毛重并回写
    model.derived.total_gross_weight；CI 页脚 G.W. 优先读该真值。此前
    CI 先于 PL → derived 恒为 None → CI 永远走兜底估算，与 PL 的真值不一致。

    B-1（v1.5.1）：真正解决问题的地方是下面的**出单前预算** —— 它在本函数一开始
    就把装箱算好写进 derived，CI/PL 之后都读同一份。因此 PL/CI 的先后顺序
    本身已不再影响数字（T1 的顺序保留下来，属额外的保险）。
    """
    results = {"outputs": {}, "warnings": [], "errors": []}

    # ── B-1：出单前预算装箱，写回 derived，让 PI/CI/PL 读同一份 ──
    # 只在重量齐全时预算（缺重量维持原 PL review 流程：补录后重跑时重量齐全，自然一致）。
    # 用与 PL 同一函数 compute_packing_summary → CI 不再需要 nw*1.036 估算。
    #
    # 重量齐全却预算失败 = 非预期（数据异常 / 代码 bug）→ fail-loud：记 error + 不生成
    # 正式单据，绝不用可能错的数字继续出单。单据数字错了在清关与收汇上都是实际问题。
    from trade_pipeline.writers.pl_writer_lite import (
        apply_packing_summary_to_derived,
        compute_packing_summary,
    )
    from trade_pipeline.writers.pl_writer_lite import _check_weight_completeness
    if not _check_weight_completeness(model.items):
        try:
            _, _summary = compute_packing_summary(
                model.items, config, review=packing_review, preserve_net=True)
            apply_packing_summary_to_derived(model, _summary)
        except Exception as e:
            msg = f"出单前装箱预算失败（重量齐全却算崩）: {type(e).__name__}: {e}"
            print(f"  ✗ {msg}")
            results["errors"].append(msg)
            return results  # 不继续 PI/PL/CI

    print(f"[6/{total_steps}] 生成 PI 形式发票")
    pi_path = str(Path(output_dir) / f"{order_no}_pi.xlsx")
    try:
        pi_writer = PIWriter(model, config)
        pi_info = pi_writer.write(pi_path)
        results["outputs"]["pi_xlsx"] = pi_path
        print(f"      → {pi_path}")
        print(f"      PI No.: {pi_info['pi_number']} | 产品: {pi_info['items']} 条")
    except Exception as e:
        msg = f"PI 生成失败: {type(e).__name__}: {e}"
        results["errors"].append(msg)
        print(f"      ⚠ {msg}")

    # PL 先于 CI：回写 model.derived.total_gross_weight，供 CI 读真值（T1）。
    print(f"[7/{total_steps}] 生成 PL 装箱单")
    pl_writer = PLWriter(model, config)
    pl_kwargs = {"preserve_net": True}
    if packing_review is not None:
        pl_kwargs["packing_review"] = packing_review
    pl_result = None
    try:
        pl_result = pl_writer.write(
            str(Path(output_dir) / f"{order_no}_pl.xlsx"),
            **pl_kwargs,
        )
        if pl_result.get("success"):
            results["outputs"]["pl_xlsx"] = pl_result.get("pl_path", "")
            print(f"      → {pl_result.get('pl_path', '')}")
        else:
            err = pl_result.get("error") or pl_result.get("stderr", "未知错误")
            results["errors"].append(f"PL 生成失败: {err}")
            print(f"      ⚠ PL 生成失败: {err}")
    except Exception as e:
        from trade_pipeline.writers.pl_writer_lite import PackingInfoMissingError
        if isinstance(e, PackingInfoMissingError):
            # v1.1.0: 自动生成 packing_review.json 引导用户补全
            from trade_pipeline.validation.packing_review import (
                build_review_from_missing, review_path_for,
            )
            review = build_review_from_missing(model, e.missing_items, config)
            review_p = review_path_for(output_dir, order_no)
            review.to_json(str(review_p))
            results["outputs"]["packing_review_json"] = str(review_p)
            auto_filled = sum(1 for it in review.items if it.resolved)
            still_pending = review.unresolved_count()
            msg = (
                f"PL 装箱单未生成：{still_pending} 项需补充包装信息。\n"
                f"      → 已自动生成 review 文件: {review_p}\n"
            )
            if auto_filled:
                msg += f"      → 其中 {auto_filled} 项已从 product_catalog 自动填充\n"
            msg += (
                f"      → 编辑后重新运行: --confirm-packing {review_p}"
            )
            results["warnings"].append(msg)
            print(f"      ⚠ {msg}")
        else:
            msg = f"PL 生成异常: {type(e).__name__}: {e}"
            results["errors"].append(msg)
            print(f"      ⚠ {msg}")

    # CI 在 PL 之后：读 model.derived.total_gross_weight 真值（T1）。
    print(f"[8/{total_steps}] 生成 CI 商业发票")
    ci_path = str(Path(output_dir) / f"{order_no}_ci.xlsx")
    ci_info = None
    try:
        ci_writer = CIWriter(model, config)
        ci_info = ci_writer.write(ci_path)
        results["outputs"]["ci_xlsx"] = ci_path
        print(f"      → {ci_path}")
        print(f"      CI No.: {ci_info['ci_number']} | 金额: {model.order.currency} {ci_info['total_amount']:,.{currency_spec(model.order.currency).digits}f}")
        # 选项 A：毛重非权威值时必须让用户知道，不能默默用估算数（1.036 是经验系数，
        # 不是真实称重/托盘自重算出来的）。不改行为，只让它可见。
        if ci_info.get("gross_from_budget") is False:
            msg = (
                "CI 毛重为估算值：本次未拿到装箱预算数据（通常是重量信息不全），"
                f"页脚 G.W. 按 净重×1.036 估算（{ci_info['total_gross_weight']:,.2f}kg）。"
                "补齐装箱信息并重跑后，CI 会改用与 PL 同源的真值。"
            )
            results["warnings"].append(msg)
            print(f"      ⚠ {msg}")
    except Exception as e:
        msg = f"CI 生成失败: {type(e).__name__}: {e}"
        results["errors"].append(msg)
        print(f"      ⚠ {msg}")

    # 跨单校验：CI 毛重必须等于 PL 毛重（T1）；净重同理（B3）。
    gw_warn = check_ci_pl_gross_weight(ci_info, pl_result)
    if gw_warn:
        results["errors"].append(gw_warn)
        print(f"      ⚠ {gw_warn}")
    nw_warn = check_ci_pl_net_weight(ci_info, pl_result)
    if nw_warn:
        results["errors"].append(nw_warn)
        print(f"      ⚠ {nw_warn}")

    return results


# ── Main Orchestrator ────────────────────────────────────────────


def run(
    input_path: str,
    order_no: str,
    buyer_id: str | None = None,
    output_dir: str | None = None,
    use_llm: bool = False,
    review_path: str | None = None,
    interactive: bool = False,
    quote_only: bool = False,
    packing_review_path: str | None = None,
    save_packing_to_catalog: bool = True,
    precheck: bool = True,
    skip_warnings: bool = False,
    check_only: bool = False,
    *,
    config_file: str | None = None,
) -> dict:
    options = locals().copy()
    if not order_no or Path(order_no).name != order_no or order_no in {".", ".."}:
        raise ValueError("订单编号不能包含路径")
    if not check_only:
        return _run(**options)
    target = Path(output_dir) if output_dir else output_root() / order_no
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target) as stage:
        options["interactive"] = False
        options["output_dir"] = stage
        result = _run(**options)
        reports = result.get("outputs", {})
        result["outputs"] = {}
        if "precheck_md" in reports:
            path = Path(reports["precheck_md"])
            target_path = target / path.name
            if target_path.resolve() == Path(input_path).resolve():
                raise ValueError("报告路径不能与原件相同")
            os.replace(path, target_path)
            result["outputs"]["precheck_md"] = str(target_path)
        return result


def _run(
    input_path: str,
    order_no: str,
    buyer_id: str | None = None,
    output_dir: str | None = None,
    use_llm: bool = False,
    review_path: str | None = None,
    interactive: bool = False,
    quote_only: bool = False,
    packing_review_path: str | None = None,
    save_packing_to_catalog: bool = True,
    precheck: bool = True,
    skip_warnings: bool = False,
    check_only: bool = False,
    *,
    config_file: str | None = None,
) -> dict:
    """
    执行完整 MVP 链路。

    生成前检查（precheck）：
      - precheck=True（默认）在组装出 OrderModel 后运行 validate_order，
        打印中文报告并落盘 {order}_precheck.md。
      - 主流程的报价单刚组装时单价/重量必然为空（这是"先出报价单"的
        正常状态），因此本路径**不因 error 阻断**——只报告。真正的
        error 阻断在 run_price_update()（报价回写后准备出正式单据时）。
      - check_only=True：跑完检查即停，不写任何单据（报价单/PI/CI/PL），
        仅在临时目录生成解析中间文件，最后仅保留检查报告。
      - precheck=False：完全跳过检查（兼容旧流程）。
      - skip_warnings：本路径不阻断，故仅影响 check_only 的退出说明措辞。

    返回:
        {"success": bool, "outputs": {...}, "errors": [...]}
    """
    config = load_config(config_file) if config_file is not None else load_config()
    cache_cfg = config.get("cache", {})
    cache_enabled = cache_cfg.get("enabled", True)

    if output_dir is None:
        output_dir = str(output_root() / order_no)
    Path(output_dir).mkdir(parents=True, exist_ok=True)

    l1_cache_dir = str(Path(output_dir) / ".cache" / "l1") if cache_enabled else None
    l2_cache_dir = str(Path(output_dir) / ".cache" / "l2") if cache_enabled else None

    results = {"success": False, "outputs": {}, "errors": [], "warnings": []}
    total_steps = 5 if quote_only else 8

    # Steps 1-3: Extract → Parse → Canonicalize
    try:
        rfq, extract_results = _extract_and_parse(
            input_path, use_llm, l1_cache_dir, l2_cache_dir,
            output_dir, order_no, total_steps)
        results["outputs"].update(extract_results["outputs"])
    except Exception as e:
        results["errors"].append(str(e))
        print(f"  ✗ {e}")
        return results

    # Step 4: Assemble OrderModel
    assemble_result = _assemble_model(
        rfq, config, order_no, buyer_id, review_path,
        interactive, output_dir, total_steps)

    if isinstance(assemble_result, dict):
        results["outputs"].update(assemble_result["outputs"])
        results["errors"].extend(assemble_result["errors"])
        return results

    model, model_path = assemble_result
    results["outputs"]["model_json"] = model_path

    # 生成前检查（早期）：打印报告 + 落盘 precheck.md + check_only 短路。
    # error 的阻断判定推迟到 packing review 应用之后（见下方"晚期阻断判定"），
    # 因为补录重量可能消掉 R007 等 error，必须检查"最终要写单据的 model"。
    if precheck or check_only:
        pc = _run_precheck(model, output_dir, order_no)
        if pc["precheck_md"]:
            results["outputs"]["precheck_md"] = pc["precheck_md"]
        report = pc["report"]
        # check_only：只出检查报告，不写任何单据。
        # error 始终判为失败（不被 skip_warnings 放过）。
        if check_only:
            results["success"] = not report.has_errors
            print()
            if report.has_errors:
                print(f"⚠ --check-only：发现 {len(report.errors)} 条错误，未生成任何单据。")
            else:
                print("✓ --check-only：检查完成，未生成任何单据。")
            return results

    # Step 5: Quotation（始终生成——报价单刚组装时缺价是正常状态）
    try:
        quote_path, _ = _write_quotation(model, config, output_dir, order_no, total_steps)
    except PricingError as exc:
        results["errors"].append(str(exc))
        print(f"  ✗ {exc}")
        return results
    results["outputs"]["quotation_xlsx"] = quote_path

    # v1.1.0: 如果提供了 packing_review.json，加载并应用到 model
    packing_review_obj = None
    if packing_review_path and not quote_only:
        try:
            from trade_pipeline.validation.packing_review import (
                PackingReview, ReviewMismatchError, ReviewSchemaError,
                apply_to_model,
            )
            # 校验 order_no 必须匹配，避免错传别的订单的 review
            packing_review_obj = PackingReview.from_json(
                packing_review_path, expected_order_no=order_no,
            )
            apply_res = apply_to_model(
                model, packing_review_obj, config=config,
                save_new_to_catalog=save_packing_to_catalog,
                config_path=config_file or config_path(),
            )
            print(f"  → 应用 packing review: {packing_review_path}")
            mb = apply_res.get("matched_by", {})
            print(f"     applied={apply_res['applied']}, "
                  f"still_pending={apply_res['still_pending']}, "
                  f"saved_to_catalog={apply_res['saved_to_catalog']}")
            print(f"     matched_by: uuid={mb.get('uuid', 0)}, "
                  f"desc_qty={mb.get('desc_qty', 0)}, "
                  f"missed={mb.get('missed', 0)}")
            if mb.get("missed", 0) > 0:
                results["warnings"].append(
                    f"packing review 有 {mb['missed']} 项无法匹配到 model "
                    "（description/quantity 都不一致），可能 review.json 已过期"
                )
            overwritten = apply_res.get("overwritten", 0)
            if overwritten > 0:
                results["warnings"].append(
                    f"packing review 覆盖了 {overwritten} 项已有 weight_kg "
                    "（与原值差异 >1%），请确认是否预期"
                )
                print(f"     ⚠ 覆盖了 {overwritten} 项原有 weight_kg")
            # 重新保存 model.json（含新填的字段）
            model.to_json(model_path)
        except (ReviewMismatchError, ReviewSchemaError) as e:
            # 这两种错误是用户传错文件，直接报错不继续
            results["errors"].append(f"packing review 校验失败: {e}")
            print(f"  ✗ packing review 校验失败: {e}")
            return results
        except Exception as e:
            results["warnings"].append(f"加载 packing review 失败: {e}")
            print(f"  ⚠ 加载 packing review 失败: {e}")

    # 晚期阻断判定：对补录后的最终 model 重新校验（用纯函数，避免报告二次打印）。
    # 有 error → 报价单照出，但 PI/CI/PL 停止生成。warning 在主流程不阻断
    # （主流程是宽松路径，阻断职责在 run_price_update）。quote_only 无正式单据可拦。
    block_trade_docs = False
    if precheck and not quote_only:
        final_report = validate_order(model)
        # 落盘报告必须反映补录后的最终 model（覆盖早期版本；不二次打印全文）
        final_md = _write_precheck_md(final_report, output_dir, order_no)
        if final_md:
            results["outputs"]["precheck_md"] = final_md
        if final_report.has_errors:
            block_trade_docs = True
            for e in final_report.errors:
                results["errors"].append(f"precheck: [{e.rule_id}] {e.message}")
            print()
            print(f"  ✗ 检查发现 {len(final_report.errors)} 条错误，"
                  f"报价单已生成，PI/CI/PL 已跳过。")
            print("    请填价回写（--price-update）或补齐信息后重试，"
                  "或加 --no-precheck 跳过检查。")

    # Steps 6-8: PI + CI + PL（quote_only 或 error 阻断时跳过）
    if not quote_only and not precheck:
        from trade_pipeline.validation.rules import check_amounts
        problems = check_amounts(model)
        if problems:
            results["errors"].extend(problem.message for problem in problems)
            block_trade_docs = True
    if not quote_only and not block_trade_docs and model.items:
        try:
            invoice_quantity_unit(model.items)
        except PricingError as exc:
            results["errors"].append(str(exc))
            block_trade_docs = True
    if not quote_only and not block_trade_docs:
        trade_results = _write_trade_docs(
            model, config, output_dir, order_no, total_steps,
            packing_review=packing_review_obj, allow_draft=not precheck,
        )
        results["draft_only"] = trade_results.get("draft_only", False)
        results["outputs"].update(trade_results["outputs"])
        results["warnings"].extend(trade_results["warnings"])
        results["errors"].extend(trade_results["errors"])

    # Done
    results["success"] = not block_trade_docs and not results["errors"]
    print()
    print("=" * 60)
    if results.get("draft_only"):
        print("仅生成内部无价草稿，禁止签发")
    elif block_trade_docs or results["errors"]:
        print(f"⚠ 报价单已生成，但 PI/CI/PL 因检查错误被跳过！订单: {order_no}")
    elif quote_only:
        print(f"✅ 报价单已生成！订单: {order_no}")
    else:
        print(f"✅ 全套单据已生成！订单: {order_no}")
    print(f"   输出目录: {output_dir}")
    for k, v in results["outputs"].items():
        print(f"   {k}: {Path(v).name}")
    print("=" * 60)

    print()
    print("下一步：")
    print(f"  1. 打开报价单填写单价: {quote_path}")
    print("  2. 确认后运行价格回写 + 生成正式单据:")
    print("     python -m trade_pipeline \\")
    print(f"       --price-update {quote_path} \\")
    print(f"       --model {model_path}")

    return results


# ── Price Update ─────────────────────────────────────────────────


def run_price_update(
    quotation_path: str,
    model_path: str,
    packing_review_path: str | None = None,
    precheck: bool = True,
    skip_warnings: bool = False,
    check_only: bool = False,
    *,
    config_file: str | None = None,
) -> dict:
    """Validate and stage the whole order before replacing any current deliverable."""
    from trade_pipeline.models.order_model import OrderModel

    model_file = Path(model_path).absolute()
    root = model_file.parent
    protected = {Path(quotation_path).resolve()}
    if packing_review_path:
        protected.add(Path(packing_review_path).resolve())
    try:
        with ExitStack() as stack:
            _lock_output(stack, root)
            stage = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=root)))
            order = OrderModel.from_json(str(model_file)).order.order_no
            if not order or Path(order).name != order or order in {".", ".."}:
                raise ValueError("订单编号不能包含路径")
            names = [f"{order}_{key}.xlsx" for key in ("pi", "pl", "ci")]
            reports = [f"{order}_precheck.md"]
            if not packing_review_path:
                reports.append(f"{order}_packing_review.json")
            paths = [model_file, *(root / name for name in names + reports)]
            if len({p.resolve() for p in paths}) != len(paths) or any(
                p.is_symlink() or p.resolve() in protected for p in paths
            ):
                raise ValueError("业务输入与输出文件路径冲突")
            inputs = protected | {model_file, *[root / name for name in names]}
            if config_file:
                inputs.add(Path(config_file))
            catalog = Path(config_file or config_path()).parent / "product_catalog.yaml"
            if packing_review_path:
                inputs.add(catalog)
            revisions = {path: _file_revision(path) for path in inputs}
            staged_model = stage / model_file.name
            shutil.copy2(model_file, staged_model)
            staged_catalog = stage / "catalog" / catalog.name
            if packing_review_path:
                staged_catalog.parent.mkdir()
                if catalog.exists():
                    shutil.copy2(catalog, staged_catalog)
            result = _stage_price_update(
                quotation_path, str(staged_model), packing_review_path, precheck, skip_warnings,
                check_only, config_file=config_file, catalog_config=staged_catalog.with_name("config.yaml"),
            )
            for key, filename in list(result.get("outputs", {}).items()):
                path = Path(filename)
                if path.parent != stage or path.name not in reports:
                    raise ValueError("检查报告路径与订单不符")
                os.replace(path, root / path.name)
                result["outputs"][key] = str(root / path.name)
            if check_only or result["errors"]:
                for key in ("pi_path", "pl_path", "ci_path"):
                    result.pop(key, None)
                return result
            files = [(stage / name, root / name) for name in names]
            files.append((staged_model, model_file))
            if staged_catalog.exists() and (
                not catalog.exists() or staged_catalog.read_bytes() != catalog.read_bytes()
            ):
                files.append((staged_catalog, catalog))
            if any(_file_revision(path) != old for path, old in revisions.items()):
                raise ValueError("运行期间输入或已有单据发生变化，请重新核对")
            _commit_files(files)
            for key in ("pi_path", "pl_path", "ci_path"):
                result[key] = str(root / Path(result[key]).name)
                print(f"  → 已保存 {result[key]}")
            print(f"  → 已更新订单 {model_file}")
            return result
    except (OSError, ValueError, RuntimeError) as exc:
        return {"updated": 0, "errors": [f"价格回写未完成：{exc}"], "warnings": []}


def _file_revision(path):
    if not path.exists():
        return None
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def _commit_files(files):
    """Prepare adjacent replacements and backups, then roll back a failed replacement."""
    with ExitStack() as stack:
        prepared = []
        for source, target in files:
            if target.is_symlink() or not source.is_file():
                raise ValueError(f"无法安全提交 {target.name}")
            local = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=target.parent)))
            replacement = local / "replacement"
            shutil.copy2(source, replacement)
            backup = None
            if target.exists():
                backup = local / "original"
                shutil.copy2(target, backup)
            prepared.append((target, replacement, backup))
        committed = []
        try:
            for target, replacement, backup in prepared:
                os.replace(replacement, target)
                committed.append((target, backup))
        except BaseException:
            for target, backup in reversed(committed):
                if backup is None:
                    target.unlink()
                else:
                    os.replace(backup, target)
            raise


def _stage_price_update(
    quotation_path: str,
    model_path: str,
    packing_review_path: str | None = None,
    precheck: bool = True,
    skip_warnings: bool = False,
    check_only: bool = False,
    *,
    catalog_config,
    config_file: str | None = None,
) -> dict:
    """单独运行价格回写：读取价格 → 回写 OrderModel → 重新生成 PI/CI/PL。

    在调用方创建的临时目录生成中间结果。只有整组校验和写表成功才可提交。

    生成前检查（precheck）——这是会阻断的路径：
      - 价格回写后 model 已带价，是"准备出正式 PI/CI"的真实时刻。
      - precheck=True（默认）在 resolve_entities 后运行检查并落盘报告。
        若有 error 且未加 skip_warnings → 停止，不写 PI/CI/PL。
      - skip_warnings：有 warning 不阻断（error 仍阻断）。
      - check_only=True：只出检查报告，不重新生成任何单据。
      - precheck=False：跳过检查（兼容旧流程）。
    """
    from trade_pipeline.models.order_model import OrderModel

    print(f"[价格回写] 报价单: {quotation_path}")
    print(f"           模型: {model_path}")
    if packing_review_path:
        print(f"           装箱信息: {packing_review_path}")

    model = OrderModel.from_json(model_path)
    try:
        result = update_prices(model, quotation_path)
    except PriceUpdateError as exc:
        print(f"  ✗ {exc}")
        return {"updated": 0, "errors": [str(exc)], "warnings": []}

    print(f"  updated: {result['updated']}")
    if result["warnings"]:
        for w in result["warnings"]:
            print(f"  ⚠ {w}")
    if result["errors"]:
        for e in result["errors"]:
            print(f"  ✗ {e}")

    if result["errors"]:
        print(f"\n  ✗ 价格回写有 {len(result['errors'])} 个错误，停止。请修正后重试。")
        return result

    config = load_config(config_file) if config_file is not None else load_config()
    # Codex review 二轮 P1#2：price-update 路径也走 seller 硬校验
    try:
        model = resolve_entities(model, config)
    except EntityResolutionError as e:
        print(f"  ✗ 实体解析失败: {e}")
        result["errors"].append(str(e))
        return result

    output_dir = str(Path(model_path).parent)

    # v1.1.0: 如果提供了 packing_review，先加载并应用（必须在 precheck 之前）。
    # 原因：packing review 用来补录重量/装箱信息，apply_to_model 会回填 weight_kg；
    # 若先 precheck，吐价订单（R007 缺重量=error）会在补录前被误拦。检查必须看
    # "补录后、最终准备写单据的 model"。
    packing_review_obj = None
    if packing_review_path:
        try:
            from trade_pipeline.validation.packing_review import (
                PackingReview, ReviewMismatchError, ReviewSchemaError,
                apply_to_model,
            )
            packing_review_obj = PackingReview.from_json(
                packing_review_path, expected_order_no=model.order.order_no,
            )
            apply_res = apply_to_model(
                model, packing_review_obj, config=config,
                save_new_to_catalog=not check_only, config_path=catalog_config,
            )
            print(f"  → 应用 packing review: applied={apply_res['applied']}, "
                  f"still_pending={apply_res['still_pending']}")
        except (ReviewMismatchError, ReviewSchemaError) as e:
            print(f"  ✗ packing review 校验失败: {e}")
            result["errors"].append(str(e))
            return result
        except Exception as e:
            result["errors"].append(f"加载 packing review 失败: {e}")
            return result

    # 生成前检查（阻断路径）：model 此时已带价且已补录装箱信息，是出正式单据前的检查时刻
    if precheck or check_only:
        pc = _run_precheck(model, output_dir, model.order.order_no)
        report = pc["report"]
        if pc["precheck_md"]:
            result.setdefault("outputs", {})["precheck_md"] = pc["precheck_md"]
        # 结构化检查结果（任务卡 #3.5）：纯加法，供 GUI 精确区分 error/warning 阻断，
        # 不再靠 errors 文案关键词。放 dict（非 ValidationReport 本体）→ 可序列化、解耦。
        # 在所有后续 return 分支之前塞入，确保 check_only / error 阻断 / warning 阻断
        # 三条 return 路径都带上它。
        result["precheck_report"] = {
            "has_errors": report.has_errors,
            "has_warnings": bool(report.warnings),
            "errors": [{"rule_id": r.rule_id, "message": r.message} for r in report.errors],
            "warnings": [{"rule_id": r.rule_id, "message": r.message} for r in report.warnings],
        }
        if check_only:
            # check_only 也必须尊重检查结果：有 error → errors 非空 → CLI exit 1
            print()
            if report.has_errors:
                print(f"✗ --check-only：检查发现 {len(report.errors)} 条错误，"
                      f"未重新生成任何单据。")
                result["errors"].append(
                    f"precheck: {len(report.errors)} 条错误（--check-only）"
                )
            else:
                print("✓ --check-only：检查完成，未重新生成任何单据。")
            return result
        # error 始终阻断；warning 默认阻断，--skip-warnings 放行；info 从不阻断
        if report.has_errors:
            print()
            print(f"  ✗ 生成前检查发现 {len(report.errors)} 条错误，停止。"
                  f"请处理后重试，或加 --no-precheck 跳过检查。")
            result["errors"].append(
                f"precheck: {len(report.errors)} 条错误阻断了单据生成"
            )
            return result
        if report.warnings and not skip_warnings:
            print()
            print(f"  ✗ 生成前检查发现 {len(report.warnings)} 条警告，停止。"
                  f"确认无误请加 --skip-warnings 继续，或加 --no-precheck 跳过检查。")
            result["errors"].append(
                f"precheck: {len(report.warnings)} 条警告阻断了单据生成"
                f"（可用 --skip-warnings 放行）"
            )
            return result

    if not precheck:
        from trade_pipeline.validation.rules import check_amounts, check_quantities, check_unit_prices
        for rule in (check_amounts, check_quantities, check_unit_prices):
            result["errors"].extend(issue.message for issue in rule(model))
        if result["errors"]:
            return result

    # ── B-1：出单前预算装箱写回 derived（与 run() 路径同一逻辑，让 CI/PL 数字同源）──
    # 与 run() 保持同一道闸：只在重量齐全时预算；重量齐全却算崩 = 非预期 → fail-loud，
    # 记 error 并直接返回，不出可能带错数字的单据。两大路径必须都接 —— 少接一处，
    # 那条路径上的 CI/PL 就又会各自算一遍。
    from trade_pipeline.writers.pl_writer_lite import (
        apply_packing_summary_to_derived,
        compute_packing_summary,
    )
    from trade_pipeline.writers.pl_writer_lite import _check_weight_completeness
    if not _check_weight_completeness(model.items):
        try:
            _, _summary = compute_packing_summary(
                model.items, config, review=packing_review_obj, preserve_net=True)
            apply_packing_summary_to_derived(model, _summary)
        except Exception as e:
            msg = f"出单前装箱预算失败（重量齐全却算崩）: {type(e).__name__}: {e}"
            print(f"  ✗ {msg}")
            result.setdefault("errors", []).append(msg)
            return result  # 不继续 PI/PL/CI

    snapshot = deepcopy((model, config, packing_review_obj))
    # PI
    pi_path = str(Path(output_dir) / f"{model.order.order_no}_pi.xlsx")
    try:
        pi_writer = PIWriter(model, config)
        pi_info = pi_writer.write(pi_path)
        print("  PI 已暂存，等待整组校验")
        print(f"     PI No.: {pi_info['pi_number']} | 产品: {pi_info['items']} 条")
        result["pi_path"] = pi_path
    except Exception as e:
        print(f"  ⚠ PI 重新生成失败: {type(e).__name__}: {e}")
        result["errors"].append(f"PI: {e}")

    # PL 先于 CI：回写 model.derived.total_gross_weight，供 CI 读真值（T1）。
    pl_path = str(Path(output_dir) / f"{model.order.order_no}_pl.xlsx")
    pl_result = None
    try:
        pl_writer = PLWriter(model, config)
        pl_kwargs = {"preserve_net": True}
        if packing_review_obj is not None:
            pl_kwargs["packing_review"] = packing_review_obj
        pl_result = pl_writer.write(pl_path, **pl_kwargs)
        if pl_result.get("success"):
            print("  PL 已暂存，等待整组校验")
            result["pl_path"] = pl_result.get("pl_path", pl_path)
        else:
            err = pl_result.get("error") or pl_result.get("stderr", "未知错误")
            result["errors"].append(f"PL: {err}")
    except Exception as e:
        from trade_pipeline.writers.pl_writer_lite import PackingInfoMissingError
        if isinstance(e, PackingInfoMissingError):
            print(f"  ⚠ PL 缺装箱信息：{e}")
            print("     → 请先用主流程 --confirm-packing 生成 PL，"
                  "或在 price-update 时附加 --confirm-packing 参数")
            # 任务卡 #3.5：与 run() 路径对齐——产出结构化 review.json，
            # 让 GUI 能弹 Gateway 补录后带 --confirm-packing 重跑（不再只靠提示降级）。
            # 仅当本次未提供 packing_review_path 时生成（已带 review 仍失败不再重复生成）。
            if not packing_review_path:
                try:
                    from trade_pipeline.validation.packing_review import (
                        build_review_from_missing, review_path_for,
                    )
                    review = build_review_from_missing(model, e.missing_items, config)
                    review_p = review_path_for(output_dir, model.order.order_no)
                    review.to_json(str(review_p))
                    result.setdefault("outputs", {})["packing_review_json"] = str(review_p)
                    print(f"     → 已生成装箱信息待补文件: {review_p}")
                except Exception as gen_e:
                    print(f"     ⚠ 生成装箱 review 失败: {gen_e}")
        else:
            print(f"  ⚠ PL 异常: {type(e).__name__}: {e}")
        result["errors"].append(f"PL: {e}")

    # CI 在 PL 之后：读 model.derived.total_gross_weight 真值（T1）。
    ci_path = str(Path(output_dir) / f"{model.order.order_no}_ci.xlsx")
    ci_info = None
    try:
        ci_writer = CIWriter(model, config)
        ci_info = ci_writer.write(ci_path)
        print("  CI 已暂存，等待整组校验")
        print(f"     CI No.: {ci_info['ci_number']} | 金额: {model.order.currency} {ci_info['total_amount']:,.{currency_spec(model.order.currency).digits}f}")
        result["ci_path"] = ci_path
        # 选项 A：毛重为估算值时明确提示（与 run() 路径同一文案口径）
        if ci_info.get("gross_from_budget") is False:
            msg = (
                "CI 毛重为估算值：本次未拿到装箱预算数据（通常是重量信息不全），"
                f"页脚 G.W. 按 净重×1.036 估算（{ci_info['total_gross_weight']:,.2f}kg）。"
                "补齐装箱信息并重跑后，CI 会改用与 PL 同源的真值。"
            )
            result.setdefault("warnings", []).append(msg)
            print(f"     ⚠ {msg}")
    except Exception as e:
        print(f"  ⚠ CI 重新生成失败: {type(e).__name__}: {e}")
        result["errors"].append(f"CI: {e}")

    # 跨单校验：CI 毛重必须等于 PL 毛重（T1）；净重同理（B3）。
    gw_warn = check_ci_pl_gross_weight(ci_info, pl_result)
    if gw_warn:
        result["errors"].append(gw_warn)
        print(f"  ⚠ {gw_warn}")
    nw_warn = check_ci_pl_net_weight(ci_info, pl_result)
    if nw_warn:
        result["errors"].append(nw_warn)
        print(f"  ⚠ {nw_warn}")

    if not result["errors"]:
        try:
            verify_generated(snapshot[0], snapshot[1], output_dir, snapshot[2])
            if model.order != snapshot[0].order or model.items != snapshot[0].items:
                raise ValueError("写入期间订单或商品被修改")
        except Exception as exc:
            result["errors"].append(f"整组核验失败，未签发: {exc}")
            return result
        model.to_json(model_path)
    return result


# ── CLI Entry Point ──────────────────────────────────────────────


def main():
    parser = argparse.ArgumentParser(description="trade_pipeline MVP")
    mode = parser.add_mutually_exclusive_group()
    parser.add_argument("--expected-header", help="任务独立指定的数量表头，仅用于映射核对")
    parser.add_argument("--expected-unit", choices=("pcs", "kgs", "pairs", "tons"),
                        help="核对任务独立指定的明细单位，冲突或推断时暂停")
    mode.add_argument("--rfq-window", help="查看工作表指定区域，例如 1!A13:X52")
    mode.add_argument("--rfq-outline", action="store_true", help="查看本地表头样本与文件摘要")
    mode.add_argument("--rfq-plan", help="按宿主提出的本地 JSON 映射核对，只能用于预览")
    mode.add_argument("--prepare-quote", help="核对 JSON 映射并在本机保存待复核快照")
    mode.add_argument("--quote-from-review", help="按已核准的本机快照摘要生成待填价报价单")
    parser.add_argument("--confirmed-blank-cells", help="已另行确认本次排除的全部空量格，按行逗号分隔")
    parser.add_argument("--price-unit", help="本单明确计价口径，例如 EUR/MPCS")
    parser.add_argument("--review-rfq", action="store_true",
                        help="仅在本地解析并显示询价明细，不读客户配置、不写文件")
    parser.add_argument("--input", help="询价单 Excel 路径")
    parser.add_argument("--order", help="订单号")
    parser.add_argument("--buyer", help="buyer_id (跳过匹配)", default=None)
    parser.add_argument("--output-dir", help="输出目录", default=None)
    parser.add_argument("--config-file", help=argparse.SUPPRESS)
    parser.add_argument("--use-llm", action="store_true", help="使用 Claude API 解析")
    parser.add_argument("--confirm", help="review.json 路径", default=None)
    parser.add_argument("--interactive", action="store_true",
                        help="buyer 匹配失败时交互式创建新客户")
    parser.add_argument("--quote-only", action="store_true",
                        help="只生成报价单，不生成 PI/CI/PL")
    parser.add_argument("--price-update", help="填好单价的报价单路径", default=None)
    parser.add_argument("--model", help="OrderModel JSON 路径 (配合 --price-update)", default=None)
    parser.add_argument("--confirm-packing",
                        help="装箱信息 review.json 路径（PL 缺重量时自动生成）",
                        default=None)
    parser.add_argument("--no-catalog-save", action="store_true",
                        help="禁用 packing 信息自动写回 product_catalog（默认会写）")
    parser.add_argument("--check-only", action="store_true",
                        help="只生成检查报告，不生成 PI/CI/PL（也不写报价单）")
    parser.add_argument("--skip-warnings", action="store_true",
                        help="有 warning 时不阻断，直接继续（error 仍阻断）")
    parser.add_argument("--no-precheck", action="store_true",
                        help="完全跳过生成前检查（兼容旧流程）")
    args = parser.parse_args()

    if args.prepare_quote is not None or args.quote_from_review is not None:
        from trade_pipeline.pipeline.review_quote import dispatch
        try:
            result = dispatch(args, parser)
        except Exception as exc:
            print(f"映射报价暂停：{exc}", file=sys.stderr)
            sys.exit(1)
        print(json.dumps(result, ensure_ascii=False))
        return
    if args.confirmed_blank_cells is not None:
        parser.error("--confirmed-blank-cells 仅用于 --prepare-quote")
    if args.price_unit is not None:
        parser.error("--price-unit 仅用于 --quote-from-review")
    if args.expected_header is not None and not args.rfq_plan:
        parser.error("--expected-header 必须配合 --rfq-plan 对照原表")
    if args.expected_unit is not None and (not args.review_rfq or args.rfq_outline or args.rfq_window is not None):
        parser.error("--expected-unit 只适用于询价明细核对")
    if (args.rfq_outline or args.rfq_window is not None or args.rfq_plan is not None) and not args.review_rfq:
        parser.error("映射仅适用于 --review-rfq")
    if args.review_rfq:
        if not args.input or any(value for key, value in vars(args).items()
                                 if key not in {"input", "review_rfq", "rfq_plan", "rfq_outline", "expected_unit", "expected_header", "rfq_window"}):
            parser.error("--review-rfq 仅与 --input 配合使用")
        try:
            if args.rfq_window is not None:
                from trade_pipeline.understanding.rfq_mapping import window
                print(json.dumps(window(args.input, args.rfq_window), ensure_ascii=False))
                return
            if args.rfq_outline or args.rfq_plan is not None:
                from trade_pipeline.understanding.rfq_mapping import execute, outline
                preview = outline(args.input) if args.rfq_outline else execute(
                    args.input, args.rfq_plan, expected_unit=args.expected_unit,
                    expected_header=args.expected_header
                )
                print(json.dumps(preview, ensure_ascii=False))
                return
            from trade_pipeline.understanding.rfq_verify import check_requested_unit
            doc = extract(args.input)
            rfq = check_requested_unit(parse(doc), args.expected_unit)
        except Exception as exc:
            print(f"询价单需核对：{exc}", file=sys.stderr)
            sys.exit(1)
        print(json.dumps({
            "sheet": doc.meta.get("sheet"),
            "status": "仅预览，未生成单证",
            "review": rfq.get("review_reason"),
            "skipped_rows": rfq.get("skipped_rows", []),
            "items": [{k: item[k] for k in (
                "source_row", "quantity_row", "description_raw", "size", "standard",
                "quantity", "unit", "unit_inferred", "reported_kg") if k in item}
                for item in rfq["items"]],
        }, ensure_ascii=False))
        return

    if args.price_update:
        if not args.model:
            print("错误: --price-update 需要同时提供 --model")
            sys.exit(1)
        result = run_price_update(
            args.price_update, args.model,
            packing_review_path=args.confirm_packing,
            precheck=not args.no_precheck,
            skip_warnings=args.skip_warnings,
            check_only=args.check_only,
            config_file=args.config_file,
        )
        if result.get("errors"):
            for error in result["errors"]:
                print(error, file=sys.stderr)
            sys.exit(1)
        return

    if not args.input or not args.order:
        parser.print_help()
        sys.exit(1)

    result = run(
        input_path=args.input,
        order_no=args.order,
        buyer_id=args.buyer,
        output_dir=args.output_dir,
        use_llm=args.use_llm,
        review_path=args.confirm,
        interactive=args.interactive,
        quote_only=args.quote_only,
        packing_review_path=args.confirm_packing,
        save_packing_to_catalog=not args.no_catalog_save,
        precheck=not args.no_precheck,
        skip_warnings=args.skip_warnings,
        check_only=args.check_only,
        config_file=args.config_file,
    )

    if not result["success"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
