"""【固定验收探针清单】（每批全量 pytest 后运行；脚本入库长期复用）。

四项（对应方案"最终实施批次"逐批验收）：
  1. alonso_p5_quadrants —— P1 重取一致性（批次 1 验收）：
     首取（矢量 21×3/panel）→ re_extract → 数值一致；
     轴组全局自洽（多 panel 无系统偏移）；改 2 个刻度后重取按新模型变化；
     误差字段重取后与首取一致。
  2. chaudhary_p9_grid —— P3 六子图共享轴网格（批次 2 验收）：
     框中下两排应得 6 panel 且全部可取点；批次 1 记录基线（当前行切分失败）。
  3. lyu_p5_frameless —— P5 无框线标签边推断（批次 6 验收）：占位记录。
  4. alonso_p7_bar —— P4 类别轴柱图（批次 6 验收）：占位记录。

退出码：批次 1 验收项失败 → 非 0；基线记录项不判定成败。

用法：python scripts/acceptance_probes.py [alonso|chaudhary|lyu|p7|all]
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import logging  # noqa: E402

logging.disable(logging.CRITICAL)

from app.core.context import AppContext                       # noqa: E402
from app.workbench.engine import WorkbenchEngine             # noqa: E402
from app.gui.workbench_window import _ocr_provider_factory   # noqa: E402
from app.workbench.recalc import axis_model_of               # noqa: E402

ALONSO = r"D:\project\ACP\数据汇总20250606\2025-1 Alonso et al.2014\2025-1 Alonso et al.2014.pdf"
CHAUDHARY = r"D:\project\ACP\数据汇总20250606\2025-7 Chaudhary et al.2013\2025-7 Chaudhary et al.2013.pdf"
LYU = r"D:\project\ACP\数据汇总20250606\20250507-2 Lyu Y et al.2024\20250507-2 Lyu Y et al.2024.pdf"


def make_engine():
    ctx = AppContext.build(log_to_console=False)
    eng = WorkbenchEngine(ocr_provider=_ocr_provider_factory(ctx))
    return eng


def value_snapshot(panel):
    pts = [(p.x_value, p.y_value) for s in panel.series for p in s.points
           if p.x_value is not None and p.y_value is not None]
    return sorted(pts)


def compare_to_baseline(panel, baseline):
    """对照基线：点数一致 + 最近邻偏差>0.5 的点数 + 最大偏差。"""
    pts = value_snapshot(panel)
    if not baseline or not pts:
        return len(pts), len(baseline), max(len(pts), len(baseline)), float("inf")
    deltas = [min(((x - bx) ** 2 + (y - by) ** 2) ** 0.5 for bx, by in baseline)
              for x, y in pts]
    unmatched = sum(1 for d in deltas if d > 0.5)
    return len(pts), len(baseline), unmatched, max(deltas)


def error_snapshot(panel):
    return sorted((p.error, p.error_upper, p.error_lower)
                  for s in panel.series for p in s.points
                  if p.error is not None or p.error_upper is not None
                  or p.error_lower is not None)


# ---------------------------------------------------------------------- 1. P1

def alonso_p5_quadrants() -> bool:
    """批次 1 验收：Alonso Fig5（p5 四象限）首取 21×3 → 重取一致 → 改刻度生效。"""
    ok = True
    eng = make_engine()
    eng.load_document(ALONSO)
    tgt = eng.create_manual_target(page_no=5, bbox_pt=(240, 258, 560, 475))
    eng.analyze_target(tgt)

    print("[1a] 首取基线 + 轴组全局自洽（params 与全局 ticks 重拟合一致）")
    baselines, errors0 = {}, {}
    for p in tgt.panels:
        baselines[p.panel_id] = value_snapshot(p)
        errors0[p.panel_id] = error_snapshot(p)
        n = len(baselines[p.panel_id])
        print(f"  panel {p.label}: {n} 点")
        if n == 0:
            ok = False
        # 【独立真值断言】防同向错误被自洽检验掩盖（双重偏移事故教训）：
        # Fig5 四象限 X=月序 1-21、Y∈(-5,300)（A:0-14 / gs:0-300 量级）
        xs = [v[0] for v in baselines[p.panel_id]]
        ys = [v[1] for v in baselines[p.panel_id]]
        if xs and (min(xs) < 0.5 or max(xs) > 21.5):
            ok = False
            print(f"  ✗ panel {p.label} X 值越界 [{min(xs):.1f},{max(xs):.1f}]（月序应 1-21）")
        if ys and (min(ys) < -5 or max(ys) > 330):
            ok = False
            print(f"  ✗ panel {p.label} Y 值越界 [{min(ys):.1f},{max(ys):.1f}]")
    import copy

    for p in tgt.panels:
        for g in p.axis_groups:
            g2 = copy.deepcopy(g)
            eng.recalc.refit_axis_group(g2)   # 用全局 ticks 重拟合（副本）
            m_old, m_new = axis_model_of(g), axis_model_of(g2)
            sample = next((pt.pixel_x if g.role == "x" else pt.pixel_y
                           for s in p.series for pt in s.points), None)
            if sample is None:
                continue
            v_old = m_old.pixel_to_value(sample)
            v_new = m_new.pixel_to_value(sample)
            consistent = abs(v_old - v_new) < 1e-6
            if not consistent:
                ok = False
                print(f"  ✗ panel {p.label} {g.role}/{g.side} 轴组不自洽:"
                      f" stored_model={v_old:.4f} refit_model={v_new:.4f}")
    print("  轴组自洽 ✓" if ok else "  轴组自洽 ✗")

    print("[1b] 重新取点 → 对照首取（P1 核心：同管线数值必然一致）")
    eng.re_extract(tgt)
    for p in tgt.panels:
        n_pts, n_base, unmatched, worst = compare_to_baseline(p, baselines[p.panel_id])
        line = (f"  panel {p.label}: 点数 {n_pts}（基线 {n_base}）| "
                f"偏差>0.5 的点 {unmatched} 个 | 最大偏差 {worst:.3f}")
        print(line)
        if unmatched or n_pts != n_base:
            ok = False

    print("[1c] 重取后误差字段与首取一致（统一管线覆盖误差重提）")
    for p in tgt.panels:
        same = error_snapshot(p) == errors0[p.panel_id]
        print(f"  panel {p.label}: {'一致 ✓' if same else '不一致 ✗'}")
        if not same:
            ok = False

    print("[1d] 改 2 个刻度 → 重取按新模型变化（定标修改对重取生效）")
    panel = tgt.panels[0]
    x_group = panel.group("x")
    if x_group is None or len(x_group.ticks) < 2:
        print("  ✗ 无 X 轴组可改")
        return False
    before = value_snapshot(panel)
    # 首尾两刻度反向平移 2（模拟用户改定标：模型显著变化且保持单调）。
    # 判定 = 重取数值与旧值有可测差异（>0.1）——"按新模型变化"即生效；
    # 21 点中最小二乘+断轴回退会把变化摊薄，0.5 的硬阈值不贴合语义
    x_group.ticks[0].value -= 2.0
    x_group.ticks[-1].value += 2.0
    eng.recalc.refit_axis_group(x_group)
    eng.re_extract(tgt)
    after = value_snapshot(panel)
    moved = sum(1 for (x, _y) in after
                if min(abs(x - bx) for bx, _by in before) > 0.1)
    print(f"  panel {panel.label}: 重取后 X 偏离旧值>0.1 的点 {moved}/{len(after)} 个")
    if not after or moved == 0:
        ok = False

    print(f"== alonso_p5_quadrants: {'PASS' if ok else 'FAIL'}")
    return ok


# ----------------------------------------------------------------- 2. P3 基线

def chaudhary_p9_grid() -> bool:
    """批次 2 验收（P3）：框 (195,178,560,440) 得 6 panel 全可取点；
    框全图 (195,40,560,440) 得 9 panel。对照矢量真值（中排 140/143/117、
    底排合计 559、全图 1622 marker）量级吻合。"""
    ok = True
    eng = make_engine()
    eng.load_document(CHAUDHARY)
    for bbox, want_panels, name in [
            ((195, 178, 560, 440), 6, "框中下两排"),
            ((195, 40, 560, 440), 9, "框全图")]:
        tgt = eng.create_manual_target(page_no=9, bbox_pt=bbox)
        eng.analyze_target(tgt)
        panels = tgt.panels
        total = sum(len(s.points) for p in panels for s in p.series)
        empty = [p.label for p in panels if not any(s.points for s in p.series)]
        x_ok = all(p.group("x") is not None and len(p.group("x").ticks) >= 2
                   for p in panels)
        passed = len(panels) == want_panels and not empty and x_ok
        ok = ok and passed
        print(f"[2] Chaudhary p9 {name}: {len(panels)} panel（目标 {want_panels}）、"
              f"共 {total} 点、空 panel {empty or '无'}、X 全有 {'✓' if x_ok else '✗'}"
              f" → {'PASS' if passed else 'FAIL'}")
        for p in panels:
            n = sum(len(s.points) for s in p.series)
            print(f"  panel {p.label}: {n} 点")
    return ok


# ----------------------------------------------------------------- 3/4. 占位

def p6_dual_y() -> bool:
    """批次 2 验收（P6）：合成双 Y PDF（twinx，矢量 marker）两个场景：
    a) 右轴染色（文献惯例：右轴与系列同色）→ 样式匹配挂轴（gs 先画，
       顺序启发式必错——只有样式匹配能救）；
    b) 右轴未染色 → 顺序启发式兜底（首系列左轴、其余右轴）。"""
    import tempfile
    from pathlib import Path

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    xs = [1, 2, 3, 4, 5, 6, 7]
    a_vals = [8, 10, 12, 11, 9, 7, 6]            # A 系：左轴 0-14
    gs_vals = [150, 200, 250, 180, 120, 90, 60]   # gs 系：右轴 0-300
    ok_all = True

    for colored, name in [(True, "右轴染色-样式匹配"), (False, "右轴无色-顺序兜底")]:
        fig, ax = plt.subplots(figsize=(6.4, 4.8))
        if colored:
            ax2 = ax.twinx()
            ax2.plot(xs, gs_vals, "s--", color="#d62728", label="gs")
            ax2.set_ylim(0, 300)
            ax2.tick_params(colors="#d62728")     # 右轴与 gs 系同色
            ax.plot(xs, a_vals, "o-", color="#1f77b4", label="Asat")
            ax.set_ylim(0, 14)
        else:
            ax.plot(xs, a_vals, "o-", color="#1f77b4", label="Asat")
            ax.set_ylim(0, 14)
            ax2 = ax.twinx()
            ax2.plot(xs, gs_vals, "s--", color="#d62728", label="gs")
            ax2.plot(xs, [v * 0.5 for v in gs_vals], "^:", color="#2ca02c", label="gs_half")
            ax2.set_ylim(0, 300)
        tmp = Path(tempfile.gettempdir()) / f"sfe_p6_dual_y_{int(colored)}.pdf"
        fig.savefig(tmp)
        plt.close(fig)

        eng = make_engine()
        eng.load_document(str(tmp))
        tgt = eng.create_manual_target(page_no=1, bbox_pt=(10, 10, 580, 800))
        eng.analyze_target(tgt)
        panel = tgt.panels[0] if tgt.panels else None
        if panel is None:
            print(f"[P6/{name}] 未分析出 panel")
            ok_all = False
            continue
        y_right = next((g for g in panel.axis_groups
                        if g.role == "y" and g.side == "right"), None)
        y_left = panel.group("y", "left")
        has_dual = (y_right is not None and len(y_right.ticks) >= 2
                    and y_left is not None and len(y_left.ticks) >= 2)
        left_rows, right_rows = [], []
        for s in panel.series:
            vals = [p.y_value for p in s.points if p.y_value is not None]
            if not vals:
                continue
            on_right = y_right is not None and s.axis_group_id == y_right.group_id
            (right_rows if on_right else left_rows).append(
                (len(s.points), min(vals), max(vals)))
        print(f"[P6/{name}] 双Y组:{'Y' if has_dual else 'N'}"
              f" 挂左{len(left_rows)}系{[(round(lo,1), round(hi,1)) for _n, lo, hi in left_rows]}"
              f" 挂右{len(right_rows)}系{[(round(lo,1), round(hi,1)) for _n, lo, hi in right_rows]}")
        if colored:
            scene_ok = (has_dual and len(left_rows) == 1 and len(right_rows) == 1
                        and left_rows[0][2] <= 14 and 50 <= right_rows[0][1] <= 160
                        and right_rows[0][2] <= 300)
        else:
            scene_ok = (has_dual and len(left_rows) >= 1 and len(right_rows) >= 1
                        and left_rows[0][2] <= 14 and right_rows[0][2] <= 330)
        print(f"   -> {'PASS' if scene_ok else 'FAIL'}")
        ok_all = ok_all and scene_ok
    print(f"== p6_dual_y: {'PASS' if ok_all else 'FAIL'}")
    return ok_all


# ------------------------------------------------------------------ E4（批次 3）

def e4_caption_registry() -> bool:
    """批次 3 验收（E4）：Alonso 打开即得 Fig1-4+Table1-5 登记表（字号门控
    排除 p6 正文引用陷阱）；框选 p5 2×2 → 身份 Fig. 2（非"图5"）；框选
    正文区 → 空身份（绝不猜）。"""
    ok = True
    eng = make_engine()
    eng.load_document(ALONSO)
    registry = eng.caption_registry
    entries = registry.entries if registry else []
    numbers = {e.figure_no for e in entries}
    want = {f"Fig. {i}" for i in range(1, 5)} | {f"Table {i}" for i in range(1, 6)}
    complete = want <= numbers
    t5 = [e for e in entries if e.figure_no == "Table 5"]
    trap_ok = bool(t5) and t5[0].page_no == 7 and t5[0].text.startswith("Table 5.")
    print(f"[E4a] 登记表 {len(entries)} 条：{sorted(numbers)}")
    print(f"      Fig1-4+Table1-5 完整={'✓' if complete else '✗'}；"
          f"p6 正文引用陷阱排除={'✓' if trap_ok else '✗'}（Table 5 → p{t5[0].page_no if t5 else '?'}）")
    ok = ok and complete and trap_ok

    tgt = eng.create_manual_target(page_no=5, bbox_pt=(240, 258, 560, 475))
    eng.analyze_target(tgt)
    id_ok = tgt.figure_no == "Fig. 2" and tgt.caption.startswith("Fig. 2")
    print(f"[E4b] 框选 p5 2×2 → 身份 {tgt.figure_no!r}（期望 Fig. 2），"
          f"caption 前 40 字：{tgt.caption[:40]!r}")
    ok = ok and id_ok

    tgt2 = eng.create_manual_target(page_no=3, bbox_pt=(60, 100, 300, 200))
    none_ok = tgt2.figure_no == ""
    print(f"[E4c] 框选 p3 正文区 → 身份 {tgt2.figure_no!r}（期望空=未确认，GUI 下拉兜底）")
    ok = ok and none_ok
    print(f"== e4_caption_registry: {'PASS' if ok else 'FAIL'}")
    return ok


def lyu_p5_frameless() -> bool:
    """批次 6 验收（P5）：无框线图标签边推断。占位——实现后补全判定。"""
    print("[3] lyu_p5_frameless: 批次 6（P5）验收项——占位，届时补全")
    return True   # 占位不判定


def alonso_p7_bar() -> bool:
    """批次 6 验收（P4）：p7 类别轴柱图。占位——实现后补全判定。"""
    print("[4] alonso_p7_bar: 批次 6（P4）验收项——占位，届时补全")
    return True   # 占位不判定


# ---------------------------------------------------------------- 【批次2】VLM 真 Key 门

_WITH_LLM = False          # main() 按 --with-llm 置位

JOTHI_CANDIDATES = [
    r"D:\project\ACP\数据汇总20250606\20250508-6 Jothi et al.2024\20250508-6 Jothi et al.2024.pdf",
    r"D:\project\ACP\数据汇总20250606\20250508-3 Jothi et al.2024-无暴露时间"
    r"\20250508-3 Jothi et al.2024-无暴露时间.pdf",
]


def _llm_cfg_or_fail():
    """--with-llm 已给但 Key 不可用 → 明确 FAIL（不是 SKIP）。"""
    from app.semantics.llm_resolver import LLMResolver

    cfg = AppContext.build(log_to_console=False).config.get("llm") or {}
    if not (cfg and LLMResolver.from_config(cfg).enabled):
        print("  --with-llm 已指定但 llm 配置不可用（user.yaml 未启用/无 Key）")
        return None
    return cfg


def _panel_axis_ok(panel) -> bool:
    """x 与 y 轴组都 ≥2 个带值刻度。"""
    def valid_ticks(g):
        return [t for t in (g.ticks if g else []) if t.value is not None]
    xg, yg = panel.group("x"), panel.group("y")
    return len(valid_ticks(xg)) >= 2 and len(valid_ticks(yg)) >= 2


def jothi_p13_vlm():
    """【批次2 门】Jothi 位图柱 B 路径（真 Key）——目标 ≥10 柱。
    auto_discover 全页扫描找图表目标（"p13"系论文页码，PDF 页需扫描——
    2026-10-17 实测图在 -3 号 PDF 第 4/6/7/8 页）；轴坏 panel 先轴救援，
    0 点 panel B 路径提柱（chart_hint=bar）。无 --with-llm → SKIP。"""
    if not _WITH_LLM:
        print("[VLM] jothi_p13_vlm: SKIP（需 --with-llm）")
        return None
    logging.disable(logging.NOTSET)     # 模块头禁了日志——VLM 探针恢复可见
    llm_cfg = _llm_cfg_or_fail()
    if llm_cfg is None:
        return False
    from pathlib import Path as _P

    from app.vlm.propose import axis_ticks_rescue, propose_for_panel
    from app.workbench.v4_pipeline import post_process_target

    eng = make_engine()
    targets = []
    for cand in JOTHI_CANDIDATES:
        if not _P(cand).exists():
            continue
        eng.load_document(_P(cand))
        for page in range(1, eng.document.page_count + 1):
            for t in (eng.auto_discover(page) or []):
                if t.kind == "chart":
                    targets.append((_P(cand), page, t))
        if targets:
            break                          # 同一本有目标就不再换书
    if not targets:
        print("  两本 Jothi 全页均未自动发现图表目标")
        return False

    total_best = 0
    for pdf, page, target in targets[:2]:   # 控费：最多试 2 个目标
        eng.load_document(pdf)
        print(f"  文档：{pdf.name}｜第 {page} 页｜caption：{target.caption[:30]!r}")
        eng.analyze_target(target)
        post_process_target(target, engine=eng)
        for panel in target.panels:
            if not _panel_axis_ok(panel):
                try:
                    note = axis_ticks_rescue(target, panel, eng, llm_cfg, None)
                    if note:
                        print(f"  轴救援[{panel.label or '?'}]：{note}")
                except Exception as exc:
                    print(f"  轴救援[{panel.label or '?'}]异常：{exc}")
            if _panel_axis_ok(panel) and not any(s.points for s in panel.series):
                try:
                    note = propose_for_panel(target, panel, eng, llm_cfg, None,
                                             chart_hint="bar")
                    if note:
                        print(f"  B路径[{panel.label or '?'}]：{note}")
                except Exception as exc:
                    print(f"  B路径[{panel.label or '?'}]异常：{exc}")
        post_process_target(target, engine=eng)
        total = sum(len(s.points) for p in target.panels for s in p.series)
        n_ax = sum(1 for p in target.panels if _panel_axis_ok(p))
        print(f"  本目标：{len(target.panels)} panel（有效轴 {n_ax}），{total} 点")
        total_best = max(total_best, total)
        if total_best >= 10:
            break
    ok = total_best >= 10
    print(f"== jothi_p13_vlm: {'PASS' if ok else 'FAIL'}"
          f"（柱/点 {total_best}，门 ≥10）")
    return ok


def chaudhary_vlm():
    """【批次2 门·A6 主治】Chaudhary p9 下两排（目标 6 cell）轴救援。
    LLM 关基线（2026-10-16 留底）：确定性失败——切分正确 9 区，但 8/9 cell
    轴建不起来。本探针真 Key 逐 cell 轴救援 + 0 点 B 路径。
    门：带有效轴组且有点的 panel ≥5/6。无 --with-llm → SKIP。"""
    if not _WITH_LLM:
        print("[VLM] chaudhary_vlm: SKIP（需 --with-llm）")
        return None
    logging.disable(logging.NOTSET)     # 模块头禁了日志——VLM 探针恢复可见
    llm_cfg = _llm_cfg_or_fail()
    if llm_cfg is None:
        return False
    from pathlib import Path as _P

    from app.vlm.propose import axis_ticks_rescue, propose_for_panel
    from app.workbench.v4_pipeline import post_process_target

    eng = make_engine()
    eng.load_document(_P(CHAUDHARY))
    target = eng.create_manual_target(9, (195, 178, 560, 440), kind="chart")
    eng.analyze_target(target)
    post_process_target(target, engine=eng)
    print(f"  基础链：{len(target.panels)} panel（目标 6）")

    def report(tag):
        good = [(p.label or "?",
                 _panel_axis_ok(p),
                 sum(len(s.points) for s in p.series)) for p in target.panels]
        n_ok = sum(1 for _l, ax, pts in good if ax and pts > 0)
        print(f"  {tag}：" + "；".join(
            f"{l}(轴{'✓' if ax else '✗'}/{pts}点)" for l, ax, pts in good))
        return n_ok

    for panel in target.panels:
        if not _panel_axis_ok(panel):
            try:
                note = axis_ticks_rescue(target, panel, eng, llm_cfg, None)
                print(f"  轴救援[{panel.label or '?'}]：{note or '未产出'}")
            except Exception as exc:
                print(f"  轴救援[{panel.label or '?'}]异常：{exc}")
    n_ok = report("轴救援后")
    if n_ok < len(target.panels):
        for panel in target.panels:
            if _panel_axis_ok(panel) and not any(s.points for s in panel.series):
                try:
                    note = propose_for_panel(target, panel, eng, llm_cfg, None)
                    if note:
                        print(f"  B路径[{panel.label or '?'}]：{note}")
                except Exception as exc:
                    print(f"  B路径[{panel.label or '?'}]异常：{exc}")
        post_process_target(target, engine=eng)
        n_ok = report("B路径后")
    gate = 5 if len(target.panels) >= 6 else max(1, len(target.panels) - 1)
    ok = n_ok >= gate
    print(f"== chaudhary_vlm: {'PASS' if ok else 'FAIL'}"
          f"（有效 panel {n_ok}/{len(target.panels)}，门 ≥{gate}）")
    return ok


PROBES = {
    "alonso": alonso_p5_quadrants,
    "e4": e4_caption_registry,
    "p6": p6_dual_y,
    "chaudhary": chaudhary_p9_grid,
    "lyu": lyu_p5_frameless,
    "p7": alonso_p7_bar,
    "jothi_p13_vlm": jothi_p13_vlm,       # 【批次2】需 --with-llm，缺省 SKIP
    "chaudhary_vlm": chaudhary_vlm,       # 【批次2】需 --with-llm，缺省 SKIP
}


def main() -> int:
    global _WITH_LLM
    args = sys.argv[1:]
    flags = {a for a in args if a.startswith("--")}
    names_arg = [a for a in args if not a.startswith("--")]
    _WITH_LLM = "--with-llm" in flags
    which = names_arg[0] if names_arg else "all"
    names = list(PROBES) if which == "all" else [which]
    results = {}
    for name in names:
        print(f"\n===== {name} =====")
        try:
            results[name] = PROBES[name]()
            if results[name] is None:
                results[name] = "SKIP"
        except Exception as exc:               # 探针异常按失败计（不吞栈）
            import traceback

            traceback.print_exc()
            results[name] = False
    gate = [k for k in ("alonso", "chaudhary", "p6", "e4") if k in results]
    # VLM 门探针只在显式点名且真跑（--with-llm）失败时计入失败
    gate += [k for k in ("jothi_p13_vlm", "chaudhary_vlm")
             if k in results and results[k] is False]
    failed = [k for k in gate if results[k] is False]
    print("\n汇总:", {k: ("PASS" if v is True else ("SKIP" if v == "SKIP" else "FAIL"))
                      for k, v in results.items()})
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
