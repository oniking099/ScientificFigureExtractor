# -*- coding: utf-8 -*-
"""V3 证据驱动解析架构（docs/V3重构方案-20261006.md）。

candidates: 九类统一候选结构 + 控制点 + 尺度估计
evidence:   可插拔证据 Provider 与加权融合
scale:      局部尺度估计（text_height/line_width/marker_size）
"""
