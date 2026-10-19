"""【V4 批次0】AVL 自测脚本（交付硬门；V4 方案 §十二）。

确定性约定（铁律）：
- llm.enabled=false 强制注入——用临时 --config（其目录无 user.yaml，不参与
  深合并），用户 user.yaml 有真 Key 时也零网络/零费用/零缓存分叉；
- fixture PDF 路径配置化（数据汇总20250606/ 不在仓库），缺失 → SKIP（exit 0）；
- 判型人工兜底由 automation.classify_fallback 自动应答（§5.7）。

用法（本机）：
    set QT_QPA_PLATFORM=offscreen && D:\\project\\ACP\\.venv\\Scripts\\python.exe scripts\\gui_selftest.py
环境变量：
    SFE_AVL_FIXTURE  默认 Alonso p5 散点（84 点 GT，与一致性探针同源）
    SFE_AVL_PAGE     默认 5
    SFE_AVL_BBOX     默认 "240,258,560,475"（pt，框选区域）
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

SERVER_NAME = "sfe_avl"
FORBIDDEN_IMPL = [
    "crop_isolation", "snap", "axis_model", "cardinality",
    "tick_detector", "panel_seg", "engine", "resolver",
    "semantic_layer", "vlm_cache",
]

FIXTURE = Path(os.environ.get(
    "SFE_AVL_FIXTURE",
    r"D:\project\ACP\数据汇总20250606\2025-1 Alonso et al.2014\2025-1 Alonso et al.2014.pdf"))
PAGE_NO = int(os.environ.get("SFE_AVL_PAGE", "5"))
BBOX_PT = tuple(float(v) for v in
                os.environ.get("SFE_AVL_BBOX", "240,258,560,475").split(","))


def make_llm_off_config() -> Path:
    """临时配置 = default.yaml 全量 + llm.enabled=false；其目录无 user.yaml，
    ConfigManager 深合并时用户真 Key 不参与（零网络铁律的机制基础）。"""
    import yaml

    cfg = yaml.safe_load((ROOT / "config" / "default.yaml").read_text("utf-8"))
    cfg.setdefault("llm", {})["enabled"] = False
    tmp = Path(tempfile.mkdtemp(prefix="sfe_avl_")) / "default.yaml"
    tmp.write_text(yaml.safe_dump(cfg, allow_unicode=True), "utf-8")
    return tmp


class AvlClient:
    """QLocalSocket 客户端（一条命令一条连接；服务端回包即断开）。

    实现注记：Windows 命名管道由 Qt 以 overlapped 模式创建——纯 Python 文件
    句柄 write 会死锁/read 报 EINVAL，必须用 QLocalSocket；等待期间泵
    processEvents（子进程场景其自身 exec 循环也可派发，泵是双保险）。
    """

    def __init__(self, timeout_s: float = 60.0):
        from PySide6.QtCore import QCoreApplication
        from PySide6.QtNetwork import QLocalSocket

        self._app = QCoreApplication.instance() or QCoreApplication([])
        self._QLocalSocket = QLocalSocket
        self._sock = QLocalSocket()
        self.timeout_s = timeout_s

    def _pump(self) -> None:
        self._app.processEvents()

    def connect(self, wait_s: float = 60.0) -> None:
        import time as _time

        t0 = _time.monotonic()
        state_ok = self._QLocalSocket.LocalSocketState.ConnectedState
        while _time.monotonic() - t0 < wait_s:
            if self._sock.state() != state_ok:
                # 失败的 connectToServer 不会自动重试——子进程启动期间管道
                # 可能还不存在，必须循环重连
                self._sock.connectToServer(SERVER_NAME)
            self._pump()
            if self._sock.state() == state_ok:
                return
            _time.sleep(0.05)
        raise TimeoutError("GUI 子进程 60s 内未开出 AVL 管道")

    def send(self, payload: dict) -> dict:
        import time as _time

        if self._sock.state() != self._QLocalSocket.LocalSocketState.ConnectedState:
            self.connect()
        self._sock.write(json.dumps(payload).encode("utf-8"))
        self._sock.flush()
        buf = b""
        t0 = _time.monotonic()
        while _time.monotonic() - t0 < self.timeout_s:
            self._pump()
            if self._sock.bytesAvailable():
                buf += bytes(self._sock.readAll())
            if buf.endswith(b"\n"):        # 回包定界符——大回包无 4096 截断
                break
            _time.sleep(0.01)
        if not buf.endswith(b"\n"):
            raise TimeoutError(f"AVL 无响应：{payload.get('op')}")
        self._sock.disconnectFromServer()   # 本端断开（服务端据此清理）
        return json.loads(buf.decode("utf-8"))

    def close(self):
        try:
            self._sock.disconnectFromServer()
            self._sock.deleteLater()
        except Exception:
            pass


CHAUDHARY = Path(r"D:\project\ACP\数据汇总20250606\2025-7 Chaudhary et al.2013"
                 r"\2025-7 Chaudhary et al.2013.pdf")

SCENARIOS = [
    {   # 主场景：全流程含改值/真鼠标拖动
        "name": "alonso",
        "fixture": FIXTURE,
        "page": PAGE_NO,
        "bbox": BBOX_PT,
        "timeout": 240,
        "require_points": True,
    },
    {   # 【批次2】Chaudhary 场景（LLM off 冒烟）：验 GUI 流程（框选→分析→
        # 定标页→确认→取点页→截图）；panel/点数只提示不设门——LLM 关时该图
        # cell 存活数本身抖动（原机 7/9 抖动/本机 0-3 随机，engine:2007 冻结
        # bug 加剧），能力门由真 Key 探针 chaudhary_vlm 承担（已 PASS）
        "name": "chaudhary",
        "fixture": CHAUDHARY,
        "page": 9,
        "bbox": (195, 178, 560, 440),       # 3×3 的中下两排
        "timeout": 480,
        "require_points": False,
        "require_panels": False,
    },
]


def run_scenario(avl: AvlClient, sc: dict, out_dir: Path) -> tuple[int, int]:
    """单场景全流程；断言失败抛异常。返回 (panel 数, 点数)。"""
    name = sc["name"]
    avl.send({"op": "open_document", "path": str(sc["fixture"])})
    state = avl.send({"op": "state"})
    assert state["document"]["page_count"] > 0, f"文档未打开：{state['document']}"

    avl.send({"op": "page", "no": sc["page"]})
    from app.gui.pages.document_page import VIEW_DPI
    scale = VIEW_DPI / 72.0
    x1, y1, x2, y2 = sc["bbox"]
    avl.send({"op": "box_select", "x1": x1 * scale, "y1": y1 * scale,
              "x2": x2 * scale, "y2": y2 * scale})

    # 重文献分析可达数分钟——等待命令的读超时同步放宽
    avl.timeout_s = sc["timeout"] + 30
    state = avl.send({"op": "wait_analysis", "timeout": sc["timeout"]})
    assert not state.get("timeout"), f"[{name}] 分析 {sc['timeout']}s 未完成"
    assert state["stage"] == "axis", f"[{name}] 应到定标页，实际={state['stage']}"
    assert not state["banner_visible"], "进度条应已消失"
    for word in FORBIDDEN_IMPL:
        assert word not in state.get("banner_text", ""), \
            f"进度消息含实现术语: {word}"

    panels = avl.send({"op": "get_panels"})["panels"]
    if not panels and sc.get("require_panels", True):
        raise AssertionError(f"[{name}] 无 panel")
    avl.send({"op": "call", "target": "w", "action": "resize",
              "args": [1920, 1080]})
    avl.send({"op": "screenshot", "path": str(out_dir / f"{name}_axis.png")})
    if not panels:
        # 0 panel（已知抖动）：确认按钮无面板可确认、不会切页——流程冒烟
        # 到定标页即达标，能力门见 chaudhary_vlm 探针
        print(f"  ⚠️ [{name}] 0 panel（LLM 关已知抖动）——冒烟到定标页为止")
        return 0, 0

    state = avl.send({"op": "confirm_axis"})
    assert state["stage"] == "points", f"[{name}] 确认定标后应到取点页"

    points = avl.send({"op": "get_points", "panel": 0})["points"]
    if sc["require_points"]:
        assert points, f"[{name}] 0 点面板"

    if points and len(points) >= 2 and points[0]["y_value"] is not None \
            and points[1]["y_value"] is not None:
        requested = points[1]["y_value"]
        avl.send({"op": "edit_cell", "row": 0, "col": "y",
                  "value": str(requested)})
        after = avl.send({"op": "get_points", "panel": 0})["points"]
        y_new = after[0]["y_value"]
        assert y_new is not None and y_new != points[0]["y_value"], \
            f"[{name}] 改值未生效: {points[0]['y_value']} → {y_new}"
        assert abs(y_new - requested) <= max(1.0, abs(requested) * 0.01), \
            f"[{name}] 改值偏移超容差: 请求 {requested} 实得 {y_new}"

    # 拖前重取最新坐标（edit_cell 已反向吸附移动过像素——批次1c 教训）
    fresh = avl.send({"op": "get_points", "panel": 0})["points"]
    if fresh and fresh[0].get("pixel_x") is not None:
        p0 = fresh[0]
        avl.send({"op": "mouse_drag",
                  "view": "w.points_page.image_view",
                  "x1": p0["pixel_x"], "y1": p0["pixel_y"],
                  "x2": p0["pixel_x"] + 20, "y2": p0["pixel_y"]})
        after_drag = avl.send({"op": "get_points", "panel": 0})["points"]
        assert abs(after_drag[0]["pixel_x"] - (p0["pixel_x"] + 20)) < 3, \
            (f"[{name}] 真鼠标拖点未生效：{p0['pixel_x']} → "
             f"{after_drag[0]['pixel_x']}")

    avl.send({"op": "screenshot", "path": str(out_dir / f"{name}_points.png")})
    return len(panels), len(points)


def main() -> int:
    only = os.environ.get("SFE_AVL_ONLY", "")
    scenarios = [s for s in SCENARIOS if not only or s["name"] == only]
    if not any(s["fixture"].exists() for s in scenarios):
        print(f"SKIP：全部 fixture 缺失——AVL 自测跳过不是失败")
        return 0

    cfg_path = make_llm_off_config()
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    # 【批次2 死锁修复】子进程 stdout 用 PIPE 时必须有排水线程——Chaudhary 级
    # 日志量会撑爆管道缓冲（~64KB）把子进程阻塞在写日志上（实测 480s 假死，
    # 全链其实只要 11s）。排水线程持续读空管道，尾部留存供失败诊断。
    proc = subprocess.Popen(
        [sys.executable, "-u", "-m", "app.main", "--automation",
         "--config", str(cfg_path)],
        cwd=ROOT, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    import threading as _threading

    _drain: list[bytes] = []

    def _pump_stdout():
        try:
            for chunk in iter(lambda: proc.stdout.read1(65536), b""):
                _drain.append(chunk)
        except Exception:
            pass

    _threading.Thread(target=_pump_stdout, daemon=True).start()
    avl = AvlClient(timeout_s=60)
    # 截图固定存 logs/avl_selftest/（交付附图给用户过目——视觉项人工把关）
    out_dir = ROOT / "logs" / "avl_selftest"
    out_dir.mkdir(parents=True, exist_ok=True)
    ok = True
    try:
        avl.connect()
        t0 = time.monotonic()
        ran = 0
        for sc in scenarios:
            if not sc["fixture"].exists():
                print(f"SKIP [{sc['name']}]：fixture 缺失（{sc['fixture']}）")
                continue
            ran += 1
            try:
                panels, points = run_scenario(avl, sc, out_dir)
                print(f"✅ [{sc['name']}] PASS（{panels} 面板，{points} 点）")
            except (AssertionError, TimeoutError) as exc:
                print(f"❌ [{sc['name']}] FAIL：{exc}")
                ok = False
        if ran:
            print(f"AVL 自测总耗时 {time.monotonic() - t0:.1f}s，"
                  f"截图 {out_dir}")
    except Exception as exc:                       # 通信/子进程异常
        print(f"❌ AVL 自测异常：{exc!r}")
        ok = False
    finally:
        avl.close()
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        if not ok and _drain:
            sys.stdout.write("[子进程输出尾]\n")
            sys.stdout.write(b"".join(_drain)[-2000:].decode("utf-8", "replace"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
