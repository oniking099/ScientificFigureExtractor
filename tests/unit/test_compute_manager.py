"""ComputeManager 单元测试（注入探测函数，不依赖真实 GPU/torch 环境）。"""

from __future__ import annotations

import pytest

from app.core.compute_manager import (
    ComputeManager, ComputeMode, GPUBackend, GPUCapabilities, SystemGPU,
    detect_capabilities, is_oom_error, suggest_batch_size,
)
from app.core.exceptions import GPUOOMError, GPUUnavailableError

NO_GPU = GPUCapabilities(available=False, system_gpus=(SystemGPU("Intel", "Intel Iris Xe"),))
RTX_GPU = GPUCapabilities(
    available=True, backend=GPUBackend.CUDA, vendor="NVIDIA",
    model="NVIDIA GeForce RTX 4060 Laptop GPU", vram_gb=8.0,
    torch_cuda=True, system_gpus=(SystemGPU("NVIDIA", "RTX 4060 Laptop", 8.0),),
)
SMALL_GPU = GPUCapabilities(
    available=True, backend=GPUBackend.CUDA, vendor="NVIDIA", model="MX150", vram_gb=1.0,
)


def test_auto_mode_without_gpu_falls_back_to_cpu():
    mgr = ComputeManager(ComputeMode.AUTO, NO_GPU)
    device = mgr.get_device()
    assert not device.is_gpu
    assert device.backend == "cpu"
    assert mgr.fallback_reason is None  # auto 无 GPU 是正常路径，不算回退


def test_auto_mode_with_cuda_selects_gpu():
    mgr = ComputeManager(ComputeMode.AUTO, RTX_GPU)
    device = mgr.get_device()
    assert device.is_gpu and device.backend == "cuda"
    assert device.torch_device == "cuda"
    assert device.suggested_batch_size == 16  # 8GB → 16


def test_gpu_mode_unavailable_falls_back_with_notice():
    notices: list[str] = []
    mgr = ComputeManager(ComputeMode.GPU, NO_GPU)
    mgr.on_fallback(notices.append)
    device = mgr.get_device()
    assert device.backend == "cpu"
    assert mgr.fallback_reason and "自动切换到 CPU" in mgr.fallback_reason
    assert notices and "GPU" in notices[0]


def test_gpu_mode_unavailable_no_fallback_raises():
    with pytest.raises(GPUUnavailableError):
        ComputeManager(ComputeMode.GPU, NO_GPU, allow_fallback=False)


def test_gpu_mode_vram_below_minimum_falls_back():
    mgr = ComputeManager(ComputeMode.GPU, SMALL_GPU, min_vram_gb=1.5)
    assert mgr.get_device().backend == "cpu"
    assert "显存" in mgr.fallback_reason


def test_describe_panel_fields():
    mgr = ComputeManager(ComputeMode.AUTO, RTX_GPU)
    info = mgr.describe()
    assert info["计算设备"] == "CUDA"
    assert "RTX 4060" in info["GPU"]
    assert info["显存"] == "8.0 GB"
    assert info["加速状态"] == "已启用"


def test_set_mode_runtime_switch():
    mgr = ComputeManager(ComputeMode.AUTO, RTX_GPU)
    assert mgr.get_device().is_gpu
    mgr.set_mode("cpu")
    assert mgr.get_device().backend == "cpu"


def test_detect_capabilities_priority_cuda_first():
    caps = detect_capabilities(
        probe_torch=lambda: (True, "NVIDIA RTX 4060", 8.0),
        probe_paddle=lambda: (True, "NVIDIA RTX 4060", 8.0),
        probe_dml=lambda: (True, "AMD Radeon", 0.0),
        system_gpus=(),
    )
    assert caps.backend == GPUBackend.CUDA and caps.torch_cuda and caps.paddle_cuda

    caps2 = detect_capabilities(
        probe_torch=lambda: (False, "", 0.0),
        probe_paddle=lambda: (True, "NVIDIA RTX 4060", 8.0),
        probe_dml=lambda: (False, "", 0.0),
        system_gpus=(),
    )
    assert caps2.backend == GPUBackend.PADDLE_CUDA

    caps3 = detect_capabilities(
        probe_torch=lambda: (False, "", 0.0),
        probe_paddle=lambda: (False, "", 0.0),
        probe_dml=lambda: (False, "", 0.0),
        system_gpus=(),
    )
    assert not caps3.available and caps3.backend == GPUBackend.NONE


def test_oom_recovery_halves_batch():
    mgr = ComputeManager(ComputeMode.AUTO, RTX_GPU)
    calls: list[int] = []

    def flaky(batch: int) -> str:
        calls.append(batch)
        if batch > 4:
            raise RuntimeError("CUDA error: out of memory")
        return "ok"

    assert mgr.with_oom_recovery(flaky, batch_size=16) == "ok"
    assert calls == [16, 8, 4]


def test_oom_recovery_exhausted_raises():
    mgr = ComputeManager(ComputeMode.AUTO, RTX_GPU)

    def always_oom(batch: int) -> None:
        raise RuntimeError("CUDA out of memory")

    with pytest.raises(GPUOOMError):
        mgr.with_oom_recovery(always_oom, batch_size=4)


def test_non_oom_error_propagates():
    mgr = ComputeManager(ComputeMode.AUTO, RTX_GPU)

    def boom(batch: int) -> None:
        raise ValueError("与显存无关的错误")

    with pytest.raises(ValueError):
        mgr.with_oom_recovery(boom, batch_size=8)


def test_is_oom_error_patterns():
    assert is_oom_error(RuntimeError("CUDA error: out of memory"))
    assert is_oom_error(RuntimeError("cpp_extension: CUBLAS_STATUS_ALLOC_FAILED"))
    assert not is_oom_error(RuntimeError("file not found"))
    assert not is_oom_error(ValueError("out of memory range index"))  # 非 OOM 语义场景由调用方判断


def test_suggest_batch_size_tiers():
    assert suggest_batch_size(12.0) == 16
    assert suggest_batch_size(6.0) == 8
    assert suggest_batch_size(2.0) == 4
    assert suggest_batch_size(None) == 4
    assert suggest_batch_size(None, cpu=True) == 2
