"""ImageLoader 单元测试：PNG/BMP/多帧 TIFF、DPI 元数据。"""

from __future__ import annotations

import numpy as np
import pytest
from PIL import Image

from app.io.image_loader import ImageLoader


def _save_png(path, size=(120, 80), dpi=None):
    arr = np.full((size[1], size[0], 3), 255, dtype=np.uint8)
    arr[10:30, 10:50] = (0, 0, 0)
    img = Image.fromarray(arr)
    kwargs = {"dpi": dpi} if dpi else {}
    img.save(path, **kwargs)
    return path


def test_png_basic(tmp_path):
    path = _save_png(tmp_path / "img.png")
    pages = ImageLoader().load(path)
    assert len(pages) == 1
    page = pages[0]
    assert page.source == "image"
    assert page.is_scanned  # 图片输入无文本层
    assert page.width == 120 and page.height == 80
    assert page.image.shape == (80, 120, 3)
    assert page.image[20, 30].tolist() == [0, 0, 0]  # BGR 黑块


def test_png_dpi_metadata_read(tmp_path):
    path = _save_png(tmp_path / "low.png", dpi=(96, 96))
    page = ImageLoader().load(path)[0]
    # PNG 以像素/米存储 DPI，回读有浮点误差
    assert page.dpi == pytest.approx(96.0, abs=0.5)


def test_dpi_missing_assumes_default(tmp_path):
    path = _save_png(tmp_path / "nodpi.png")
    page = ImageLoader(assumed_dpi_if_missing=150.0).load(path)[0]
    assert page.dpi == 150.0


def test_multiframe_tiff(tmp_path):
    frames = []
    for i in range(3):
        arr = np.full((60, 60, 3), 40 * (i + 1), dtype=np.uint8)
        frames.append(Image.fromarray(arr))
    path = tmp_path / "multi.tiff"
    frames[0].save(path, save_all=True, append_images=frames[1:])
    pages = ImageLoader().load(path)
    assert len(pages) == 3
    assert [p.page_number for p in pages] == [1, 2, 3]


def test_bmp_supported(tmp_path):
    arr = np.zeros((40, 40, 3), dtype=np.uint8)
    Image.fromarray(arr).save(tmp_path / "x.bmp")
    pages = ImageLoader().load(tmp_path / "x.bmp")
    assert len(pages) == 1 and pages[0].width == 40


def test_broken_image_rejected(tmp_path):
    from app.core.exceptions import InputError

    bad = tmp_path / "bad.png"
    bad.write_bytes(b"\x89PNG\r\n\x1a\nbroken-not-a-real-png")
    try:
        ImageLoader().load(bad)
        raise AssertionError("应抛 InputError")
    except InputError:
        pass
