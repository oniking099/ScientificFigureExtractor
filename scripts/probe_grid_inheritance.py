"""【只读验证实验】Chaudhary p9 3×3 连续网格：验证 P3 方案的两个核心假设。

假设 A（行可切干净）：中排 band [181,300] 内的 marker 只属于中排子图，
                         不与底行数据混淆（干扰质疑的直接检验）
假设 B（同列 X 继承可行）：中排 panel 用「底行同列 X 标签像素」+「中排自己的 Y 标签」
                         换算，能得出正确数值（共享 X 轴 → 像素通用）

数据源：PDF 矢量真值（marker 几何位置零误差）。不改动任何产品代码。
"""

import fitz

PDF = r"G:\project\ACP\数据汇总20250606\2025-7 Chaudhary et al.2013\2025-7 Chaudhary et al.2013.pdf"

# 矢量实测的网格几何（pt）
ROW_BOUNDS = [63, 181, 300, 418]          # 行边界横线
COL_BOUNDS = [214, 324, 434, 544]         # 列边界竖线
# 各行 Y 标签 (text, y_pt)——文字层实测
Y_ROW = {
    1: [(1.2, 60), (1.0, 79), (0.8, 99), (0.6, 119), (0.4, 139), (0.2, 159), (0.0, 178)],
    2: [(12, 187), (10, 205), (8, 223), (6, 242), (4, 260), (2, 278), (0, 296)],
    3: [(20, 320), (15, 343), (10, 367), (5, 391), (0, 415)],
}
# 底行 X 标签（品种，按列）——文字层实测 y=423
VARIETIES = ["Bundel", "Wardan", "JHB-146", "Fahli", "Saidi", "Mescavi"]
X_COL = {
    1: [227, 243, 258, 274, 290, 306],
    2: [336, 352, 368, 384, 399, 415],
    3: [447, 462, 478, 494, 510, 525],
}


def get_markers(page):
    out = []
    for d in page.get_drawings():
        r = d["rect"]
        w, h = r.width, r.height
        if 1.2 <= w <= 8 and 1.2 <= h <= 8:
            out.append(((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2))
    return out


def linear_fit(pairs):
    """(pixel, value) 最小二乘 → value(px)"""
    n = len(pairs)
    sx = sum(p for p, _v in pairs); sy = sum(v for _p, v in pairs)
    sxx = sum(p * p for p, _v in pairs); sxy = sum(p * v for p, v in pairs)
    slope = (n * sxy - sx * sy) / (n * sxx - sx * sx)
    intercept = (sy - slope * sx) / n
    return lambda px: slope * px + intercept


def main():
    doc = fitz.open(PDF)
    page = doc[8]
    markers = [m for m in get_markers(page)
               if ROW_BOUNDS[0] - 2 <= m[1] <= ROW_BOUNDS[-1] + 2
               and COL_BOUNDS[0] - 2 <= m[0] <= COL_BOUNDS[-1] + 2]

    # ---- 假设 A：行边界面上的 marker 密度（切分是否会切断/混淆数据）
    print("=" * 64)
    print("假设 A：行边界两侧 ±4pt 内的 marker 数量（越少切得越干净）")
    total = len(markers)
    for b in ROW_BOUNDS[1:-1]:
        near = sum(1 for _x, y in markers if abs(y - b) <= 4)
        print(f"  行边界 y={b}: ±4pt 内 {near} 个 marker（全图 {total}）")
    row_count = {r: sum(1 for _x, y in markers
                        if ROW_BOUNDS[r - 1] <= y < ROW_BOUNDS[r])
                 for r in (1, 2, 3)}
    print(f"  各行 marker 数: 顶行={row_count[1]} 中行={row_count[2]} 底行={row_count[3]}")

    # ---- 假设 B：中排 3 panel 用「继承 X + 自己的 Y」换算
    print("=" * 64)
    print("假设 B：中排各 panel（X=底行同列标签像素，Y=中行标签 0@296..12@187）")
    y_val = linear_fit([(296, 0), (187, 12)])       # 中行自己的 Y
    for col in (1, 2, 3):
        band = (ROW_BOUNDS[1], ROW_BOUNDS[2])        # 中排
        xs = X_COL[col]
        pts = [(x, y) for x, y in markers
               if band[0] <= y < band[1]
               and COL_BOUNDS[col - 1] <= x < COL_BOUNDS[col]]
        # 类别归属：每个点归最近品种标签中心
        by_var = {v: [] for v in VARIETIES}
        for x, y in pts:
            vidx = min(range(6), key=lambda i: abs(x - xs[i]))
            by_var[VARIETIES[vidx]].append(y_val(y))
        print(f"  中排列{col}: {len(pts)} 点（底行同列 {sum(1 for x, y in markers if ROW_BOUNDS[2] <= y < ROW_BOUNDS[3] and COL_BOUNDS[col-1] <= x < COL_BOUNDS[col])} 点互不混淆）")
        for v in VARIETIES:
            vals = by_var[v]
            if vals:
                print(f"    {v:9s} n={len(vals):3d}  y∈[{min(vals):5.2f}, {max(vals):5.2f}]  均值 {sum(vals)/len(vals):5.2f}")
    doc.close()


if __name__ == "__main__":
    main()
