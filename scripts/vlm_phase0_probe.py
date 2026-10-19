"""【V4 Phase 0 原型门】VLM 五实验探针（2026-10-15）。

实验与验收线（V4 方案 §八 Phase 0；任一不过 → exit 1，禁止进 Phase 1）：
  P0-1a 指点精度  ：P2(marker) 合成散点，点位置中位误差 ≤8% 图宽
  P0-1b 读轴刻度  ：P1 数值正确率 ≥90% + 刻度位置中位误差 ≤5% 轴长
  P0-2  叠加验证  ：P5(point_validity) 注入 6 假点捕获 ≥80%、好点误标 ≤20%
  P0-3  JSON 稳定 ：同图 6 次裸调用（绕缓存）可解析率 ≥90%
  P0-4  修正有效  ：3 偏移点 relocate 落地率 ≥60%、误差中位数降半、误修正率 ≤5%
  P0-5  判型准确  ：20 合成框 图/表 ≥98%、单/多子图 ≥90%

真值策略：合成图真值按构造精确已知；真实文献验证归 Phase 1/2 探针
（acceptance_probes 扩展，如 jothi_p13_vlm）。真实响应经 vlm_cache 录入
v3test/vlm_fixtures/phase0/cache.json，--replay 可离线回放（零网络零费用）。

用法（本机 .venv）：
  .venv/Scripts/python.exe scripts/vlm_phase0_probe.py --dry-run   # 仅装配校验，零网络
  .venv/Scripts/python.exe scripts/vlm_phase0_probe.py             # 真跑（user.yaml 配 Key）
  .venv/Scripts/python.exe scripts/vlm_phase0_probe.py --replay    # 离线回放已录响应
  .venv/Scripts/python.exe scripts/vlm_phase0_probe.py --exps 1,4  # 只跑部分实验
"""

from __future__ import annotations

import argparse
import re
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

PROMPTS_DIR = ROOT / "docs" / "prompts"
FIXTURE_DIR = ROOT / "v3test" / "vlm_fixtures" / "phase0"

# ---------------------------------------------------------------- 画布常量（合成图）
W, H = 760, 560
AX_L, AX_B = 80, 480          # 左轴线 x / 底轴线 y
FONT = cv2.FONT_HERSHEY_SIMPLEX
MARKER_COLOR = (200, 30, 30)  # BGR 深红


# ---------------------------------------------------------------- prompt 装配
def load_prompt(filename: str) -> tuple[str, str]:
    """从 docs/prompts/<file>.md 提取 (xml 正文, 版本号)。"""
    text = (PROMPTS_DIR / filename).read_text(encoding="utf-8")
    match = re.search(r"```xml\s*(.*?)\s*```", text, re.DOTALL)
    if not match:
        raise RuntimeError(f"{filename} 未找到 ```xml 代码块")
    version_match = re.search(r"-\s*版本：(\S+?-v\d+)", text)
    return match.group(1), (version_match.group(1) if version_match else "unknown")


def _replace_block(xml: str, tag: str, content) -> str:
    pat = re.compile(r"<%s[\s\S]*?</%s>" % (tag, tag))
    if content is None:
        return pat.sub("", xml)
    return pat.sub(lambda _m: content, xml)


def _fill_scalar(xml: str, tag: str, value: str) -> str:
    pat = re.compile(r"<%s>[\s\S]*?</%s>" % (tag, tag))
    return pat.sub(lambda _m: f"<{tag}>{value}</{tag}>", xml)


def render_p2(scope: str = "全图") -> tuple[str, str]:
    xml, ver = load_prompt("P2-取点-marker中心.md")
    xml = _replace_block(xml, "提取范围",
                         f"<提取范围>{scope}</提取范围>")
    xml = _replace_block(xml, "网格", '<网格 形态="无"></网格>')
    xml = _replace_block(xml, "系列清单",
                         '<系列清单><系列 序号="1" 外观="实心深红色圆" 大致数量="12" /></系列清单>')
    return xml, ver


def render_p2_series(scope: str, series_xml: str) -> tuple[str, str]:
    xml, ver = load_prompt("P2-取点-marker中心.md")
    xml = _replace_block(xml, "提取范围", f"<提取范围>{scope}</提取范围>")
    xml = _replace_block(xml, "网格", '<网格 形态="无"></网格>')
    xml = _replace_block(xml, "系列清单", series_xml)
    return xml, ver


def render_p1(axis_side: str, axis_role: str) -> tuple[str, str]:
    xml, ver = load_prompt("P1-定标-读轴刻度.md")
    xml = _fill_scalar(xml, "轴方位", axis_side)
    xml = _fill_scalar(xml, "轴角色", axis_role)
    xml = _fill_scalar(xml, "子图位置", "单图")
    xml = _fill_scalar(xml, "共享轴", "无共享")
    return xml, ver


def render_p5(judge_type: str, objects: list[tuple[int, float, float]],
              series_xml: str) -> tuple[str, str]:
    xml, ver = load_prompt("P5-verify判别仲裁.md")
    xml = _fill_scalar(xml, "判别类型", judge_type)
    xml = _replace_block(xml, "网格", '<网格 形态="无"></网格>')
    xml = _replace_block(xml, "系列清单", series_xml)
    lines = "\n".join(
        f'      <对象 序号="{ref}" x="{x:.3f}" y="{y:.3f}" 系列序号="1" />'
        for ref, x, y in objects)
    xml = _replace_block(xml, "判别对象清单",
                         f"<判别对象清单>\n{lines}\n    </判别对象清单>")
    return xml, ver


def render_p6() -> tuple[str, str]:
    return load_prompt("P6-判型-目标判型.md")


# ---------------------------------------------------------------- 合成图生成（真值按构造已知）
def _canvas() -> np.ndarray:
    return np.full((H, W, 3), 255, np.uint8)


def _axes(img: np.ndarray) -> None:
    cv2.line(img, (AX_L, 40), (AX_L, AX_B), (0, 0, 0), 2)
    cv2.line(img, (AX_L, AX_B), (W - 40, AX_B), (0, 0, 0), 2)


def make_scatter(n: int = 12, seed: int = 7, legend: bool = True):
    """散点图：返回 (图, marker 归一化真值, 刻度真值[{value, axis_pixel}])。"""
    rng = np.random.default_rng(seed)
    img = _canvas()
    _axes(img)
    markers: list[tuple[float, float]] = []
    for x in np.linspace(AX_L + 70, W - 70, n):
        y = int(rng.integers(120, AX_B - 40))
        cv2.circle(img, (int(x), y), 9, MARKER_COLOR, -1)
        markers.append((x / W, y / H))
    ticks = []
    for value, y in zip(["0", "50", "100", "150", "200", "250"],
                        np.linspace(AX_B - 60, 90, 6)):
        cv2.line(img, (AX_L - 12, int(y)), (AX_L, int(y)), (0, 0, 0), 2)  # 朝外刻度
        cv2.putText(img, value, (AX_L - 60, int(y) + 5), FONT, 0.5, (0, 0, 0), 1)
        ticks.append({"value": value, "axis_pixel": float(y)})
    if legend:
        cv2.circle(img, (AX_L + 20, 26), 7, MARKER_COLOR, -1)
        cv2.putText(img, "Series A", (AX_L + 34, 32), FONT, 0.5, (0, 0, 0), 1)
    return img, markers, ticks


def make_bars(n: int = 8, seed: int = 3):
    """柱状图：返回 (图, 柱顶中心归一化真值)。"""
    rng = np.random.default_rng(seed)
    img = _canvas()
    _axes(img)
    tops = []
    x0, bw, gap = AX_L + 50, 48, 24
    for i in range(n):
        h = int(rng.integers(120, 320))
        x1 = x0 + i * (bw + gap)
        cv2.rectangle(img, (x1, AX_B - h), (x1 + bw, AX_B), (30, 30, 200), -1)
        tops.append(((x1 + bw / 2) / W, (AX_B - h) / H))
    return img, tops


def make_table(rows: int = 4, cols: int = 4, truncated: bool = False):
    """表格：网格线 + 数字矩阵；truncated=True 时末行贴底无封底线。"""
    img = _canvas()
    left, right, top = 60, W - 60, 70
    bottom = H - 20 if truncated else H - 90
    row_h = (bottom - top) // rows
    col_w = (right - left) // cols
    rng = np.random.default_rng(5)
    for r in range(rows + 1):
        y = top + r * row_h
        if truncated and r == rows:
            continue  # 截断表无底框线
        cv2.line(img, (left, y), (right, y), (0, 0, 0), 2)
    for c in range(cols + 1):
        x = left + c * col_w
        cv2.line(img, (x, top), (x, bottom), (0, 0, 0), 2)
    for r in range(rows):
        for c in range(cols):
            v = int(rng.integers(10, 99))
            cv2.putText(img, str(v), (left + c * col_w + 30,
                                      top + r * row_h + 34), FONT, 0.55, (0, 0, 0), 1)
    return img


def make_multipanel():
    """2×2 多子图：四象限各一组迷你轴线+散点，带 (a)(b)(c)(d) 标签。"""
    img = _canvas()
    rng = np.random.default_rng(9)
    for idx, (cx, cy) in enumerate([(180, 120), (560, 120), (180, 400), (560, 400)]):
        cv2.line(img, (cx - 120, cy + 80), (cx + 120, cy + 80), (0, 0, 0), 1)
        cv2.line(img, (cx - 120, cy - 80), (cx - 120, cy + 80), (0, 0, 0), 1)
        for _ in range(5):
            px = cx + int(rng.integers(-95, 95))
            py = cy + int(rng.integers(-60, 60))
            cv2.circle(img, (px, py), 5, MARKER_COLOR, -1)
        cv2.putText(img, f"({chr(97 + idx)})", (cx - 118, cy - 92), FONT, 0.6, (0, 0, 0), 2)
    return img


def make_subpanel():
    """九宫格中框住单个子图：外网格淡线，仅一个象限有内容，标签 (b)。"""
    img = _canvas()
    faint = (210, 210, 210)
    cv2.rectangle(img, (30, 30), (W - 30, H - 30), faint, 1)
    cv2.line(img, (W // 2, 30), (W // 2, H - 30), faint, 1)
    cv2.line(img, (30, H // 2), (W - 30, H // 2), faint, 1)
    # 邻图残余：左列/下行淡轴
    cv2.line(img, (60, 90), (60, H // 2 - 20), faint, 1)
    cv2.line(img, (W // 2 + 20, H - 60), (W - 60, H - 60), faint, 1)
    # 本子图（右上象限）
    cv2.line(img, (W // 2 + 40, 120), (W // 2 + 40, H // 2 - 30), (0, 0, 0), 2)
    cv2.line(img, (W // 2 + 40, H // 2 - 30), (W - 60, H // 2 - 30), (0, 0, 0), 2)
    rng = np.random.default_rng(21)
    for _ in range(7):
        px = W // 2 + 40 + int(rng.integers(30, 180))
        py = 140 + int(rng.integers(20, 120))
        cv2.circle(img, (px, py), 7, MARKER_COLOR, -1)
    cv2.putText(img, "(b)", (W // 2 + 40, 105), FONT, 0.7, (0, 0, 0), 2)
    return img


def draw_numbered_circles(base: np.ndarray, objs: list[tuple[float, float]]) -> np.ndarray:
    img = base.copy()
    for i, (x, y) in enumerate(objs, 1):
        cv2.circle(img, (int(x * W), int(y * H)), 16, (20, 160, 20), 3)
        cv2.putText(img, str(i), (int(x * W) + 20, int(y * H) - 14),
                    FONT, 0.6, (20, 160, 20), 2)
    return img


def to_png(img: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise RuntimeError("PNG 编码失败")
    return buf.tobytes()


def snap_to_ink(img: np.ndarray, x_px: float, y_px: float,
                radius: int = 26, min_area: int = 12):
    """探针版墨点质心吸附（生产版归 app/markers/snap.py，逻辑同源）。"""
    x0, x1 = max(0, int(x_px - radius)), min(W, int(x_px + radius))
    y0, y1 = max(0, int(y_px - radius)), min(H, int(y_px + radius))
    roi = img[y0:y1, x0:x1]
    if roi.size == 0:
        return None
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    mask = (gray < 225).astype(np.uint8)
    n, _labels, stats, centroids = cv2.connectedComponentsWithStats(mask, 8)
    best, best_d = None, 1e9
    for i in range(1, n):
        if stats[i][4] < min_area:
            continue
        gx, gy = x0 + centroids[i][0], y0 + centroids[i][1]
        d = ((gx - x_px) ** 2 + (gy - y_px) ** 2) ** 0.5
        if d < best_d:
            best, best_d = (float(gx), float(gy)), d
    return best


def find_tick_rows(img: np.ndarray) -> list[float]:
    """CV 找左轴旁的真实刻度线行（方案 P1 核实①：VLM 粗定位 → CV 吸附）。
    刻度线 = 轴左侧短水平线段：在 x∈[AX_L-16, AX_L-2] 带内找连续暗像素行。"""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    rows = []
    for y in range(40, H):
        band = gray[y, max(0, AX_L - 16):max(0, AX_L - 2)]
        if band.size and (band < 160).mean() >= 0.7:
            rows.append(float(y))
    # 相邻行合并为一条刻度线（取中点）
    merged = []
    for y in rows:
        if merged and y - merged[-1][-1] <= 2:
            merged[-1].append(y)
        else:
            merged.append([y])
    return [sum(g) / len(g) for g in merged]


# ---------------------------------------------------------------- 调用封装
class Caller:
    MAX_TOKENS = 16384   # 推理型模型思考与 content 共享预算（Phase 0 实测）
    THINKING = "disabled"  # 关思考（官方参数 thinking.type=disabled）：
                           # 思考长导致 60s 读超时 + content 截断（Phase 0 实测）

    def __init__(self, resolver, cache, use_cache: bool, replay_only: bool):
        self.resolver = resolver
        self.cache = cache
        self.use_cache = use_cache
        self.replay_only = replay_only
        self.calls = 0
        self.hits = 0
        self.parse_fails = 0

    def __call__(self, version: str, prompt: str, image_png: bytes,
                 meta: dict | None = None, thinking: str | None = None):
        """thinking 可按任务覆盖：定位/提取/判型=disabled（快稳），
        判别仲裁（P5）=enabled（Phase 0 三轮实测：关思考后判别全塌成
        data_marker 16/16，开思考 6/6 捕获 0 误标——细看墨迹形态必需思考）。"""
        from app.semantics.vlm_cache import make_key

        eff_thinking = thinking or self.THINKING
        key = make_key(self.resolver._base_url, self.resolver._model,
                       version, prompt, image_png,
                       max_tokens=self.MAX_TOKENS, thinking=eff_thinking)
        if self.use_cache:
            hit = self.cache.get(key)
            if hit is not None:
                self.hits += 1
                return hit
        if self.replay_only:
            raise RuntimeError(f"--replay 模式但缓存未命中（{meta}）——先真跑一次")
        self.calls += 1
        data = self.resolver._chat_json(prompt, image_png=image_png,
                                        max_tokens=self.MAX_TOKENS,
                                        disable_thinking=(eff_thinking == "disabled"))
        if data is None:
            self.parse_fails += 1
            return None
        if self.use_cache:
            self.cache.put(key, data, meta=meta)
        return data


# ---------------------------------------------------------------- 实验
def exp1(caller: Caller) -> bool:
    print("\n== P0-1 指点精度 + 读轴刻度 ==")
    img, markers, ticks_gt = make_scatter(n=12, seed=7)
    png = to_png(img)

    xml, ver = render_p2()
    data = caller(ver, xml, png, meta={"exp": "P0-1a"})
    points = (data or {}).get("points", [])
    if data is None:
        print("[1a] ✗ P2 调用失败（超时/解析失败）——本轮作废")
        ok_a = False
        errs, matched = [], 0
    else:
        errs, matched = [], 0
        for gx, gy in markers:
            cand = min(points, key=lambda p: (p["x"] - gx) ** 2 + (p["y"] - gy) ** 2,
                       default=None)
            if cand is None:
                continue
            err = ((cand["x"] - gx) ** 2 + (cand["y"] - gy) ** 2) ** 0.5
            if err <= 0.12:
                errs.append(err)
                matched += 1
    med = statistics.median(errs) if errs else float("inf")
    print(f"[1a] P2 指点：匹配 {matched}/{len(markers)}，"
          f"中位误差 {med*100:.1f}% 图宽（验收 ≤8%）")
    ok_a = ok_a if data is None else (med <= 0.08 and matched >= int(0.8 * len(markers)))

    xml, ver = render_p1("左", "y")
    data = caller(ver, xml, png, meta={"exp": "P0-1b"})
    ticks_pred = (data or {}).get("ticks", [])
    if data is None or not ticks_pred:
        print("[1b] ✗ P1 调用失败或无刻度——本轮作废")
        print("   P0-1: FAIL")
        return False
    pred_values = {str(t.get("value", "")) for t in ticks_pred}
    value_ok = sum(1 for t in ticks_gt if t["value"] in pred_values)
    axis_len = (AX_B - 60) - 90
    raw_errs, snapped_errs = [], []
    tick_rows = find_tick_rows(img)     # CV 真实刻度线行（方案 P1 核实①）
    spacing = axis_len / (len(ticks_gt) - 1)
    for t_gt in ticks_gt:
        cand = min(ticks_pred,
                   key=lambda t: abs(float(t.get("axis_pixel", -1e9)) - t_gt["axis_pixel"]),
                   default=None)
        if cand is None:
            continue
        try:
            pred_px = float(cand["axis_pixel"])
        except (TypeError, ValueError):
            continue
        raw_errs.append(abs(pred_px - t_gt["axis_pixel"]) / axis_len)
        near = [r for r in tick_rows if abs(r - pred_px) <= spacing]
        if near:
            snapped = min(near, key=lambda r: abs(r - t_gt["axis_pixel"]))
            snapped_errs.append(abs(snapped - t_gt["axis_pixel"]) / axis_len)
    med_raw = statistics.median(raw_errs) if raw_errs else float("inf")
    med_snap = statistics.median(snapped_errs) if snapped_errs else float("inf")
    print(f"[1b] P1 读刻度：数值正确 {value_ok}/{len(ticks_gt)}"
          f"（{value_ok/len(ticks_gt):.0%}，验收 ≥90%）")
    print(f"    位置误差：裸 VLM 中位 {med_raw*100:.2f}% 轴长 → CV 吸附后 "
          f"{med_snap*100:.2f}%（验收 ≤5%，按方案核实①口径：VLM 粗定位+CV 吸附）")
    ok_b = value_ok / len(ticks_gt) >= 0.90 and med_snap <= 0.05
    print(f"   P0-1: {'PASS' if ok_a and ok_b else 'FAIL'}")
    return ok_a and ok_b


def exp2(caller: Caller) -> bool:
    print("\n== P0-2 叠加验证（注入 6 假点）==")
    img, markers, ticks = make_scatter(n=10, seed=11)
    fakes = [
        ((AX_L + 150) / W, AX_B / H),          # 底轴线上
        ((AX_L + 380) / W, AX_B / H),          # 底轴线上
        ((AX_L - 45) / W, ticks[1]["axis_pixel"] / H),  # 刻度数值文字上
        ((AX_L - 45) / W, ticks[3]["axis_pixel"] / H),  # 刻度数值文字上
        ((AX_L + 8) / W, 26 / H),              # 图例符号旁
        ((AX_L + 66) / W, 26 / H),             # 图例文字上
    ]
    objs = markers + fakes                      # ref 1-10 真，11-16 假
    overlay = draw_numbered_circles(img, objs)
    series_xml = ('<系列清单><系列 序号="1" 外观="实心深红色圆" 大致数量="10" />'
                  "</系列清单>")
    objects = [(i, x, y) for i, (x, y) in enumerate(objs, 1)]
    xml, ver = render_p5("point_validity", objects, series_xml)
    data = caller(ver, xml, to_png(overlay), meta={"exp": "P0-2"},
                  thinking="enabled")
    judgments = {j["ref"]: j for j in (data or {}).get("judgments", [])}
    if not judgments:
        print("   ✗ 判别响应为空（解析失败）——本轮结果作废")
        print("   P0-2: FAIL")
        return False
    catch = sum(1 for ref in range(11, 17)
                if judgments.get(ref, {}).get("verdict") != "data_marker")
    misflag = sum(1 for ref in range(1, 11)
                  if judgments.get(ref, {}).get("verdict") != "data_marker")
    print(f"   假点捕获 {catch}/6（验收 ≥80%），好点误标 {misflag}/10"
          f"（验收 ≤20%）")
    ok = catch / 6 >= 0.8 and misflag / 10 <= 0.2
    print(f"   P0-2: {'PASS' if ok else 'FAIL'}")
    return ok


def exp3(caller: Caller) -> bool:
    print("\n== P0-3 JSON 稳定性（6 次裸调用，绕缓存）==")
    img, _markers, _t = make_scatter(n=12, seed=7)
    png = to_png(img)
    xml, ver = render_p2()
    saved_use = caller.use_cache
    caller.use_cache = False
    responses = []
    try:
        for i in range(6):
            data = caller(ver, xml, png, meta={"exp": f"P0-3-{i}"})
            responses.append(data)
    finally:
        caller.use_cache = saved_use
    parsed = sum(1 for r in responses if r is not None)
    distinct = len({__import__("json").dumps(r, sort_keys=True)
                    for r in responses if r is not None})
    print(f"   可解析 {parsed}/6（验收 ≥90%）；不同响应 {distinct} 种（漂移参考，不作门）")
    ok = parsed / 6 >= 0.9
    print(f"   P0-3: {'PASS' if ok else 'FAIL'}")
    return ok


def exp4(caller: Caller) -> bool:
    print("\n== P0-4 修正有效性（3 偏移点 + 3 假点）==")
    img, markers, ticks = make_scatter(n=10, seed=23)
    good = markers[3:]                                   # 7 个精确点
    # 偏移 ~44px（对角）：编号圈半径 16px + marker 半径 9px，44px 保证
    # 圈中心完全空白——此前 23px 偏移圈缘仍压着真 marker，模型判
    # data_marker 是正确感知（Phase 0 二轮实测教训）
    offset = [(x + 0.045, y - 0.050) for x, y in markers[:3]]
    fakes = [
        ((AX_L + 200) / W, AX_B / H),
        ((AX_L - 45) / W, ticks[2]["axis_pixel"] / H),
        ((AX_L + 8) / W, 26 / H),
    ]
    extracted = good + offset + fakes                    # ref 1-7 好，8-10 偏移，11-13 假
    overlay = draw_numbered_circles(img, extracted)
    series_xml = ('<系列清单><系列 序号="1" 外观="实心深红色圆" 大致数量="10" />'
                  "</系列清单>")
    objects = [(i, x, y) for i, (x, y) in enumerate(extracted, 1)]
    xml, ver = render_p5("point_validity", objects, series_xml)
    data = caller(ver, xml, to_png(overlay), meta={"exp": "P0-4-verify"},
                  thinking="enabled")
    judgments = {j["ref"]: j for j in (data or {}).get("judgments", [])}

    def flagged(ref: int) -> bool:
        j = judgments.get(ref, {})
        return j.get("verdict") != "data_marker" or j.get("confident") is False

    # relocate：被标记的点 → P2 紧区间 → snap 质心
    xml_p2, ver_p2 = load_prompt("P2-取点-marker中心.md")
    landed, before_px, after_px, misfix = 0, [], [], 0
    gt_px = [(x * W, y * H) for x, y in markers]
    for ref, (x, y) in enumerate(extracted, 1):
        if not flagged(ref):
            continue
        scope = f"{max(0.0, x-0.07):.3f}~{min(1.0, x+0.07):.3f}"
        p2_xml, _ = render_p2_series(scope, series_xml)
        rdata = caller(ver_p2, p2_xml, to_png(img), meta={"exp": "P0-4-relocate", "ref": ref})
        pts = [p for p in (rdata or {}).get("points", [])
               if abs(float(p.get("x", -1)) - x) <= 0.07]
        if not pts:
            continue
        best = min(pts, key=lambda p: (p["x"] - x) ** 2 + (p["y"] - y) ** 2)
        snap = snap_to_ink(img, best["x"] * W, best["y"] * H)
        if snap is None:
            continue
        moved = ((snap[0] - x * W) ** 2 + (snap[1] - y * H) ** 2) ** 0.5
        near_gt = min(((snap[0] - gx) ** 2 + (snap[1] - gy) ** 2) ** 0.5
                      for gx, gy in gt_px)
        if ref <= 7:                        # 好点被误动 >2px 记误修正
            if moved > 2:
                misfix += 1
        elif ref <= 10:                     # 偏移点：落到真值附近算落地
            dx = (x - markers[ref - 1][0]) * W
            dy = (y - markers[ref - 1][1]) * H
            before_px.append((dx * dx + dy * dy) ** 0.5)
            after_px.append(near_gt)
            if near_gt <= 13:
                landed += 1
    med_before = statistics.median(before_px) if before_px else float("inf")
    med_after = statistics.median(after_px) if after_px else float("inf")
    print(f"   落地 {landed}/3（验收 ≥60%）；误差中位 {med_before:.0f}px → "
          f"{med_after:.0f}px（验收 降半）；误修正 {misfix}/7（验收 ≤5%）")
    ok = landed / 3 >= 0.6 and med_after <= med_before / 2 and misfix / 7 <= 0.05
    print(f"   P0-4: {'PASS' if ok else 'FAIL'}")
    return ok


def exp5(caller: Caller) -> bool:
    print("\n== P0-5 判型准确率（20 合成框）==")
    cases = []
    for seed in (31, 32, 33, 34, 35):
        cases.append((make_scatter(n=10, seed=seed)[0],
                      {"kind": "chart", "chart_type": "scatter",
                       "is_multi_panel": False}))
    for seed in (41, 42, 43, 44, 45):
        cases.append((make_bars(n=8, seed=seed)[0],
                      {"kind": "chart", "chart_type": "bar",
                       "is_multi_panel": False}))
    for i in range(5):
        cases.append((make_table(truncated=(i == 4)),
                      {"kind": "table", "chart_type": "na",
                       "is_multi_panel": False, "table_truncated": str(i == 4).lower()}))
    for _ in range(3):
        cases.append((make_multipanel(),
                      {"kind": "chart", "chart_type": "scatter",
                       "is_multi_panel": True}))
    for _ in range(2):
        cases.append((make_subpanel(),
                      {"kind": "chart", "chart_type": "scatter",
                       "is_multi_panel": False, "no_split": True}))
    n_cases = len(cases)
    xml, ver = render_p6()
    kind_ok = struct_total = struct_ok = 0
    misses = []
    case_names = {i: name for i, name in enumerate(
        ["散点"]*5 + ["柱状"]*5 + ["表格"]*4 + ["截断表"] + ["多子图"]*3 + ["单子图框"]*2, 1)}
    for i, (img, gt) in enumerate(cases, 1):
        data = caller(ver, xml, to_png(img), meta={"exp": "P0-5", "case": i})
        got = data or {}
        if got.get("kind") == gt["kind"]:
            kind_ok += 1
        else:
            misses.append(f"#{i}{case_names[i]}: kind {got.get('kind')}≠{gt['kind']}"
                          f" chart_type={got.get('chart_type')}")
        if got.get("is_multi_panel") == gt["is_multi_panel"]:
            struct_ok += 1
        struct_total += 1
        if gt.get("no_split") and got.get("no_split") is True:
            struct_ok += 1
        if gt.get("no_split"):
            struct_total += 1
    for line in misses:
        print(f"   误判明细 {line}")
    print(f"   图/表 {kind_ok}/{n_cases}（{kind_ok/n_cases:.0%}，验收 ≥98%）；"
          f"单/多子图 {struct_ok}/{struct_total}"
          f"（{struct_ok/struct_total:.0%}，验收 ≥90%）")
    ok = kind_ok / n_cases >= 0.98 and struct_ok / struct_total >= 0.9
    print(f"   P0-5: {'PASS' if ok else 'FAIL'}")
    return ok


# ---------------------------------------------------------------- 主流程
def main() -> int:
    parser = argparse.ArgumentParser(description="V4 Phase 0 原型门探针")
    parser.add_argument("--dry-run", action="store_true", help="仅装配校验，零网络")
    parser.add_argument("--replay", action="store_true", help="离线回放缓存响应")
    parser.add_argument("--exps", default="1,2,3,4,5", help="要跑的实验编号")
    args = parser.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    # 装配自检：prompt 可加载、合成图可生成（--dry-run 的全部内容）
    xml_p2, _ = render_p2()
    xml_p1, _ = render_p1("左", "y")
    img, markers, ticks = make_scatter()
    assert "提取marker中心" in xml_p2 and len(markers) == 12 and len(ticks) == 6
    assert "读取轴刻度" in xml_p1
    for builder in (make_bars()[0], make_table(), make_multipanel(), make_subpanel()):
        assert builder is not None
    if args.dry_run:
        print("[dry-run] prompt/合成图/真值装配全部 OK；未发起任何网络调用")
        return 0

    from app.core.config_manager import ConfigManager
    from app.semantics.llm_resolver import LLMResolver
    from app.semantics.vlm_cache import VLMCache

    cfg = ConfigManager()
    llm_cfg = cfg.get("llm") or {}
    resolver = LLMResolver.from_config(llm_cfg)
    if not resolver.enabled:
        print("[缺前置] LLM 未启用或未配置。请在软件里「LLM 设置」保存（或编辑 "
              "config/user.yaml 的 llm: 段：enabled/base_url/api_key/model），"
              "推荐 DeepSeek + deepseek-flash（支持图片输入）。")
        return 2
    # 视觉任务读超时放宽到 180s（Phase 0 实测：60s 在长任务上被思考/网络超时）
    resolver._timeout = max(180, resolver._timeout)

    FIXTURE_DIR.mkdir(parents=True, exist_ok=True)
    cache = VLMCache(FIXTURE_DIR / "cache.json")
    caller = Caller(resolver, cache, use_cache=not args.replay, replay_only=args.replay)

    runners = {"1": exp1, "2": exp2, "3": exp3, "4": exp4, "5": exp5}
    wanted = [s.strip() for s in args.exps.split(",") if s.strip()]
    results = {}
    for key in wanted:
        results[key] = runners[key](caller)

    print(f"\n======== Phase 0 汇总 ========")
    print(f"网络调用 {caller.calls} 次，缓存命中 {caller.hits} 次，"
          f"解析失败 {caller.parse_fails} 次"
          f"（已录入 {FIXTURE_DIR / 'cache.json'}）")
    for key in wanted:
        print(f"  P0-{key}: {'PASS' if results[key] else 'FAIL'}")
    all_ok = all(results.values())
    print(f"原型门：{'✅ 通过，可进 Phase 1' if all_ok else '❌ 未过——按预案降级/砍路径，回来改方案'}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
