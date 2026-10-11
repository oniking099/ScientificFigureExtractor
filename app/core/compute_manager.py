"""ComputeManager：统一计算设备管理（第三节、第十四节）。

所有模块只能通过本类获取计算设备，禁止各自判断 GPU。

职责：
- 启动时探测 GPU 厂商/型号/显存、torch CUDA、paddle CUDA、DirectML
- auto / cpu / gpu 三种模式；gpu 不可用时回退 CPU 并广播原因（不抛错退出）
- with_oom_recovery：OOM 后释放缓存、batch 减半重试，仍失败抛 GPUOOMError
- describe()：GUI 状态栏展示"计算设备 / GPU / 显存 / 加速状态"

探测函数通过参数注入，便于无 GPU/torch 环境下的单元测试。
"""

from __future__ import annotations

import gc
import logging
import re
import subprocess
import threading
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Optional

from .exceptions import GPUUnavailableError, GPUOOMError
from .logger import get_logger, set_context

logger = get_logger("core.compute")

_OOM_MEMORY_MARKERS = (
    "out of memory",
    "insufficient memory",
)
_OOM_ALLOC_MARKERS = ("alloc", "alloc_failed", "allocator")
_OOM_GPU_CONTEXT_MARKERS = ("cuda", "cudnn", "cublas", "cufft", "gpu", "device")


def is_oom_error(exc: BaseException) -> bool:
    """判定 GPU OOM：异常类型名命中、或消息同时具备内存语义与 GPU 上下文。

    单纯的 "out of memory range" 之类普通错误不得误判，否则会把业务异常
    卷进 batch 减半循环，掩盖真实错误。
    """
    if isinstance(exc, GPUOOMError):
        return True
    name = type(exc).__name__.lower()
    if "outofmemory" in name:
        return True
    message = f"{exc}".lower()
    memory_hint = any(marker in message for marker in _OOM_MEMORY_MARKERS)
    if not memory_hint:
        memory_hint = any(m in message for m in _OOM_ALLOC_MARKERS) and "fail" in message
    gpu_hint = any(marker in message for marker in _OOM_GPU_CONTEXT_MARKERS)
    return memory_hint and gpu_hint


class ComputeMode(str, Enum):
    AUTO = "auto"
    CPU = "cpu"
    GPU = "gpu"


class GPUBackend(str, Enum):
    CUDA = "cuda"            # PyTorch CUDA
    PADDLE_CUDA = "paddle-cuda"  # PaddlePaddle CUDA（无 torch 时）
    DIRECTML = "directml"    # torch-directml（AMD/Intel）
    NONE = "none"


@dataclass(frozen=True)
class SystemGPU:
    """Windows 层面探测到的物理 GPU（无论后端是否可用）。"""
    vendor: str
    model: str
    vram_gb: Optional[float] = None


@dataclass(frozen=True)
class GPUCapabilities:
    available: bool = False
    backend: GPUBackend = GPUBackend.NONE
    vendor: Optional[str] = None
    model: Optional[str] = None
    vram_gb: Optional[float] = None
    torch_cuda: bool = False
    paddle_cuda: bool = False
    directml: bool = False
    system_gpus: tuple[SystemGPU, ...] = ()


@dataclass(frozen=True)
class ComputeDevice:
    backend: str                 # "cuda" | "paddle-cuda" | "directml" | "cpu"
    is_gpu: bool
    display_name: str
    torch_device: str            # 传给 torch 的 device 字符串
    paddle_device: str           # 传给 paddle 的 place 字符串
    vram_gb: Optional[float]
    suggested_batch_size: int


def probe_torch_cuda() -> tuple[bool, str, float]:
    """探测 PyTorch CUDA；返回 (可用, 设备名, 显存GB)。"""
    try:
        import torch  # noqa: PLC0415
    except Exception:
        return False, "", 0.0
    try:
        if not torch.cuda.is_available():
            return False, "", 0.0
        props = torch.cuda.get_device_properties(0)
        vram = getattr(props, "total_memory", 0) / (1024 ** 3)
        return True, str(props.name), vram
    except Exception:
        return False, "", 0.0


def probe_paddle_cuda() -> tuple[bool, str, float]:
    """探测 PaddlePaddle CUDA。"""
    try:
        import paddle  # noqa: PLC0415
    except Exception:
        return False, "", 0.0
    try:
        if not (paddle.is_compiled_with_cuda() and paddle.device.cuda.device_count() > 0):
            return False, "", 0.0
        name = paddle.device.cuda.get_device_name(0)
        vram = 0.0
        try:
            vram = paddle.device.cuda.get_device_properties(0).total_memory / (1024 ** 3)
        except Exception:
            pass
        return True, str(name), vram
    except Exception:
        return False, "", 0.0


def probe_directml() -> tuple[bool, str, float]:
    """探测 torch-directml（AMD/Intel GPU）。"""
    try:
        import torch  # noqa: PLC0415
        import torch_directml  # noqa: PLC0415
    except Exception:
        return False, "", 0.0
    try:
        count = torch_directml.device_count()
        if count <= 0:
            return False, "", 0.0
        name = torch_directml.device_name(0)
        return True, str(name), 0.0
    except Exception:
        return False, "", 0.0


def list_system_gpus() -> tuple[SystemGPU, ...]:
    """通过 PowerShell 列出物理 GPU（Win32_VideoController）。AdapterRAM 是
    uint32，>4GB 显存会回绕，因此仅作展示参考，不参与可用性判断。"""
    ps = (
        "Get-CimInstance Win32_VideoController | "
        "Select-Object Name,AdapterRAM,DriverVersion | "
        "ConvertTo-Json -Compress"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True, text=True, timeout=15,
        )
        if out.returncode != 0 or not out.stdout.strip():
            return ()
        import json  # noqa: PLC0415

        data = json.loads(out.stdout)
        entries = data if isinstance(data, list) else [data]
        gpus = []
        for entry in entries:
            name = str(entry.get("Name", "")).strip()
            if not name:
                continue
            ram = entry.get("AdapterRAM")
            vram = round(ram / (1024 ** 3), 1) if isinstance(ram, (int, float)) else None
            vendor = _vendor_from_name(name)
            gpus.append(SystemGPU(vendor=vendor, model=name, vram_gb=vram))
        return tuple(gpus)
    except Exception:
        return ()


def _vendor_from_name(name: str) -> str:
    lowered = name.lower()
    if "nvidia" in lowered or "geforce" in lowered or "quadro" in lowered or "rtx" in lowered:
        return "NVIDIA"
    if "amd" in lowered or "radeon" in lowered:
        return "AMD"
    if "intel" in lowered or "iris" in lowered or "arc" in lowered:
        return "Intel"
    return "Unknown"


def detect_capabilities(
    probe_torch: Callable[[], tuple[bool, str, float]] = probe_torch_cuda,
    probe_paddle: Callable[[], tuple[bool, str, float]] = probe_paddle_cuda,
    probe_dml: Callable[[], tuple[bool, str, float]] = probe_directml,
    system_gpus: Optional[tuple[SystemGPU, ...]] = None,
) -> GPUCapabilities:
    """按 CUDA → Paddle CUDA → DirectML 优先级探测可用 GPU 后端。"""
    torch_ok, torch_name, torch_vram = probe_torch()
    paddle_ok, paddle_name, paddle_vram = probe_paddle()
    dml_ok, dml_name, _ = probe_dml()
    gpus = system_gpus if system_gpus is not None else list_system_gpus()

    if torch_ok:
        vendor = _vendor_from_name(torch_name)
        return GPUCapabilities(
            available=True, backend=GPUBackend.CUDA, vendor=vendor,
            model=torch_name, vram_gb=round(torch_vram, 2) or None,
            torch_cuda=True, paddle_cuda=paddle_ok, directml=dml_ok,
            system_gpus=gpus,
        )
    if paddle_ok:
        vendor = _vendor_from_name(paddle_name)
        return GPUCapabilities(
            available=True, backend=GPUBackend.PADDLE_CUDA, vendor=vendor,
            model=paddle_name, vram_gb=round(paddle_vram, 2) or None,
            torch_cuda=False, paddle_cuda=True, directml=dml_ok,
            system_gpus=gpus,
        )
    if dml_ok:
        vendor = _vendor_from_name(dml_name)
        return GPUCapabilities(
            available=True, backend=GPUBackend.DIRECTML, vendor=vendor,
            model=dml_name, vram_gb=None,
            torch_cuda=False, paddle_cuda=False, directml=True,
            system_gpus=gpus,
        )
    return GPUCapabilities(available=False, system_gpus=gpus)


def suggest_batch_size(vram_gb: Optional[float], *, cpu: bool = False) -> int:
    """按显存推断 OCR batch size；显存未知给保守值。"""
    if cpu:
        return 2
    if vram_gb is None or vram_gb <= 0:
        return 4
    if vram_gb >= 8:
        return 16
    if vram_gb >= 4:
        return 8
    return 4


def _to_mode(mode: "ComputeMode | str") -> "ComputeMode":
    if isinstance(mode, ComputeMode):
        return mode
    return ComputeMode(str(mode).strip().lower())


class ComputeManager:
    """统一计算设备管理器；线程安全。"""

    def __init__(
        self,
        mode: ComputeMode | str = ComputeMode.AUTO,
        capabilities: Optional[GPUCapabilities] = None,
        *,
        allow_fallback: bool = True,
        min_vram_gb: float = 1.5,
    ) -> None:
        self._lock = threading.RLock()
        self._requested_mode = _to_mode(mode)
        self._allow_fallback = allow_fallback
        self._min_vram_gb = min_vram_gb
        self._capabilities = capabilities if capabilities is not None else detect_capabilities()
        self._fallback_reason: Optional[str] = None
        self._listeners: list[Callable[[str], None]] = []
        self._device = self._resolve_device()
        set_context(device=self._device.backend)
        logger.info(
            "计算设备已确定: backend=%s gpu=%s vram=%sGB (请求模式=%s)",
            self._device.backend,
            self._capabilities.model,
            self._capabilities.vram_gb,
            self._requested_mode.value,
        )
        if self._fallback_reason:
            logger.warning("计算设备回退: %s", self._fallback_reason)

    # ------------------------------------------------------------------ 设备解析

    def _resolve_device(self) -> ComputeDevice:
        caps = self._capabilities
        gpu_usable = caps.available and (
            caps.vram_gb is None or caps.vram_gb >= self._min_vram_gb
        )
        if self._requested_mode == ComputeMode.GPU:
            if gpu_usable:
                return self._make_gpu_device(caps)
            reason = (
                "用户选择了 GPU 模式，但当前电脑无可用的 GPU 加速后端"
                if not caps.available
                else f"GPU 显存 {caps.vram_gb}GB 低于最低要求 {self._min_vram_gb}GB"
            )
            if not self._allow_fallback:
                raise GPUUnavailableError(reason)
            self._fallback_reason = f"{reason}，已自动切换到 CPU 模式"
            return self._make_cpu_device()
        if self._requested_mode == ComputeMode.AUTO and gpu_usable:
            return self._make_gpu_device(caps)
        return self._make_cpu_device()

    def _make_gpu_device(self, caps: GPUCapabilities) -> ComputeDevice:
        if caps.backend == GPUBackend.CUDA:
            return ComputeDevice(
                backend="cuda", is_gpu=True,
                display_name=f"CUDA: {caps.model}",
                torch_device="cuda", paddle_device="gpu",
                vram_gb=caps.vram_gb,
                suggested_batch_size=suggest_batch_size(caps.vram_gb),
            )
        if caps.backend == GPUBackend.PADDLE_CUDA:
            return ComputeDevice(
                backend="paddle-cuda", is_gpu=True,
                display_name=f"Paddle CUDA: {caps.model}",
                torch_device="cpu", paddle_device="gpu",
                vram_gb=caps.vram_gb,
                suggested_batch_size=suggest_batch_size(caps.vram_gb),
            )
        return ComputeDevice(
            backend="directml", is_gpu=True,
            display_name=f"DirectML: {caps.model}",
            torch_device="privateuseone", paddle_device="cpu",
            vram_gb=caps.vram_gb,
            suggested_batch_size=suggest_batch_size(caps.vram_gb),
        )

    def _make_cpu_device(self) -> ComputeDevice:
        return ComputeDevice(
            backend="cpu", is_gpu=False,
            display_name="CPU",
            torch_device="cpu", paddle_device="cpu",
            vram_gb=None,
            suggested_batch_size=suggest_batch_size(None, cpu=True),
        )

    # ------------------------------------------------------------------ 对外接口

    @property
    def requested_mode(self) -> ComputeMode:
        return self._requested_mode

    @property
    def effective_is_gpu(self) -> bool:
        with self._lock:
            return self._device.is_gpu

    @property
    def fallback_reason(self) -> Optional[str]:
        with self._lock:
            return self._fallback_reason

    @property
    def capabilities(self) -> GPUCapabilities:
        return self._capabilities

    def get_device(self) -> ComputeDevice:
        """获取当前计算设备（frozen dataclass，可直接共享）。"""
        with self._lock:
            return self._device

    def set_mode(self, mode: ComputeMode | str) -> ComputeDevice:
        """运行时切换计算模式（GUI 下拉框）。gpu 不可用时回退并广播原因。"""
        with self._lock:
            self._requested_mode = _to_mode(mode)
            self._fallback_reason = None
            self._device = self._resolve_device()
            device, reason = self._device, self._fallback_reason
            set_context(device=device.backend)
        logger.info("计算模式切换为 %s → 实际设备 %s", mode, device.backend)
        if reason:
            logger.warning("计算设备回退: %s", reason)
            self._notify_fallback(reason)
        return device

    def on_fallback(self, callback: Callable[[str], None]) -> None:
        """注册回退通知回调（GUI 显示"已自动切换 CPU"提示）。"""
        with self._lock:
            self._listeners.append(callback)
        if self._fallback_reason:
            callback(self._fallback_reason)

    def _notify_fallback(self, reason: str) -> None:
        for callback in list(self._listeners):
            try:
                callback(reason)
            except Exception:
                logger.exception("回退通知回调执行失败")

    # ------------------------------------------------------------------ OOM 恢复

    def release_gpu_cache(self) -> None:
        """尽力释放 GPU 缓存（torch 与 paddle 各自 try/except）。"""
        try:
            import torch  # noqa: PLC0415
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass
        try:
            import paddle  # noqa: PLC0415
            if paddle.is_compiled_with_cuda():
                paddle.device.cuda.empty_cache()
        except Exception:
            pass
        gc.collect()

    def with_oom_recovery(self, fn: Callable[[int], object], batch_size: int, *, min_batch: int = 1):
        """执行 fn(batch_size)；OOM 时释放缓存并 batch 减半重试。

        减到 min_batch 仍 OOM → 抛 GPUOOMError，由调用方（如 OCR 服务）
        捕获后切到 CPU 重跑——符合第三节"GPU 失败自动切 CPU"的要求。
        """
        batch = int(batch_size)
        while True:
            try:
                return fn(batch)
            except Exception as exc:
                if not is_oom_error(exc):
                    raise
                self.release_gpu_cache()
                next_batch = batch // 2
                if next_batch < min_batch:
                    raise GPUOOMError(
                        f"GPU 显存不足：batch 已降至 {batch} 仍失败",
                        detail={"last_batch": batch},
                    ) from exc
                logger.warning(
                    "GPU OOM，释放缓存并将 batch %d → %d 后重试", batch, next_batch
                )
                batch = next_batch

    # ------------------------------------------------------------------ 展示

    _VIRTUAL_ADAPTER_KEYWORDS = ("virtual", "oray", "todesk", "mumu", "parsec", "sunshine")

    def _display_gpu_text(self) -> str:
        if self._capabilities.model:
            return self._capabilities.model
        physical = [
            gpu.model for gpu in self._capabilities.system_gpus
            if not any(k in gpu.model.lower() for k in self._VIRTUAL_ADAPTER_KEYWORDS)
        ]
        return "; ".join(physical[:2]) if physical else "未检测到独立 GPU"

    def describe(self) -> dict[str, str]:
        """GUI 设备状态面板数据。"""
        with self._lock:
            device = self._device
            caps = self._capabilities
        return {
            "计算设备": device.backend.upper() if device.is_gpu else "CPU",
            "GPU": self._display_gpu_text(),
            "显存": f"{caps.vram_gb:.1f} GB" if caps.vram_gb else ("-" if not device.is_gpu else "未知"),
            "加速状态": "已启用" if device.is_gpu else "未启用（CPU 模式）",
            "请求模式": self._requested_mode.value,
        }

    def summary_line(self) -> str:
        info = self.describe()
        return (
            f"计算设备：{info['计算设备']} | GPU：{info['GPU']} | "
            f"显存：{info['显存']} | 加速状态：{info['加速状态']}"
        )
