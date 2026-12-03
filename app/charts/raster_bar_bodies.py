"""Measure upright raster bar bodies from printed walls, shoulders and a shared baseline."""

from __future__ import annotations

import numpy as np
from scipy.ndimage import minimum_filter1d, uniform_filter1d
from scipy.signal import find_peaks, peak_widths


def printed_zero_baseline(image, left, right, estimated_y, tick_spacing):
    """Find a nearly continuous printed rule at a calibrated linear zero."""
    left, right = max(0, round(left)), min(image.shape[1], round(right))
    radius = max(2, round(.08*tick_spacing))
    first = max(1, round(estimated_y)-radius)
    last = min(image.shape[0]-2, round(estimated_y)+radius)
    if last < first or right-left < 10:
        return None
    gray = image[first-1:last+2,left:right].mean(axis=2)
    paper = np.percentile(gray, 95)
    ink = gray < paper - .15*(paper-np.percentile(gray,5))
    for row in sorted(range(first,last+1), key=lambda y:abs(y-estimated_y)):
        across = ink[row-first:row-first+3].any(axis=0)
        if all(part.mean() >= .90 for part in np.array_split(across, 6)):
            return float(row)
    return None


def _edges(ink, base, pitch, contrast):
    """A narrow outline has two opposed flanks. A solid fill may have only one."""
    height, width = ink.shape
    end = base - max(2, round(height * 0.007))
    if end < 4:
        return [], 1
    profiles = []
    for depth in (0.04, 0.12):
        start = max(0, end - max(3, round(height * depth)))
        profiles.append(ink[start:end].mean(0))
    ridges = []
    line_widths = []
    for profile in profiles:
        peaks, _ = find_peaks(profile, prominence=0.09 * contrast)
        if not len(peaks):
            continue
        widths = peak_widths(profile, peaks, rel_height=0.5)[0]
        for x, w in zip(peaks, widths):
            if w <= max(2, 0.055 * pitch):
                ridges.append(float(x))
                line_widths.append(w)
    stroke = (
        max(1.0, float(np.median(line_widths)))
        if line_widths
        else max(1.0, width * 0.002)
    )
    walls = []
    for x in sorted(ridges):
        if not walls or x - walls[-1] > stroke * 0.8:
            walls.append(x)
        else:
            walls[-1] = (walls[-1] + x) * 0.5
    steps = []
    for profile in profiles:
        diff = np.abs(np.diff(profile))
        peaks, _ = find_peaks(diff, prominence=0.055 * contrast, height=0.09 * contrast)
        for x in peaks + 0.5:
            if all(abs(x - w) > max(1.5, stroke * 1.15) for w in walls):
                steps.append(x)
    for x in sorted(steps):
        if all(abs(x - w) > max(1.2, stroke * 0.9) for w in walls):
            walls.append(x)
    return sorted(walls), stroke


def _wall_tracks(ink, walls, stroke, contrast):
    # Signed changes cancel diagonal hatching when integrated vertically, while
    # a physically straight outline keeps its polarity along the full track.
    smooth = uniform_filter1d(ink, max(3, round(4 * stroke)), axis=0, mode="nearest")
    dx = np.abs(np.diff(smooth, axis=1))
    tracks = []
    for x in walls:
        i = round(x - 0.5)
        radius = max(1, round(1.3 * stroke))
        trace = dx[:, max(0, i - radius) : min(i + radius + 1, dx.shape[1])].max(1)
        floor = max(0.033 * contrast, 0.12 * np.percentile(trace, 93))
        tracks.append(trace > floor)
    return tracks


def _shoulder(ink, left, right, base, stroke, contrast, tracks, grid_level):
    width = right - left
    lo = int(np.ceil(left + 0.105 * width))
    hi = int(np.floor(right - 0.105 * width)) + 1
    face = ink[:base, lo:hi]
    if face.shape[1] < 3:
        return None
    # A printed horizontal cap covers nearly the entire width on one row.
    # Limiting the response by its weaker columns rejects partial error caps,
    # two adjacent letters, and the oblique stripes on a hatched body.
    rank = max(0, int(face.shape[1] * 0.20))
    transverse = np.partition(face, rank, axis=1)[:, rank]
    lag = max(1, round(stroke))
    prev = minimum_filter1d(transverse, 2 * lag + 1, origin=lag, mode="nearest")
    rise = transverse - np.r_[np.full(lag, prev[0]), prev[:-lag]]
    peaks, _ = find_peaks(rise, height=0.095 * contrast, prominence=0.055 * contrast)
    foot = base - max(1, round(1.35 * stroke))
    strongest = None
    best_score = 0.0
    # A large gap cuts the track: beyond it even a perfectly horizontal
    # legend box would be a different physical object.
    gap = max(3, round(0.38 * width))
    minimum_y = 0
    if foot >= gap:
        for track in tracks:
            support = np.r_[0, np.cumsum(track[:foot])]
            gaps = np.flatnonzero(support[gap:] == support[:-gap])
            if gaps.size:
                minimum_y = max(minimum_y, int(gaps[-1]) + gap - lag)
    for y in reversed(peaks):
        if y >= foot - lag or y < max(lag, minimum_y) or transverse[y] <= grid_level[y]:
            continue
        below = slice(min(foot - 1, y + lag), foot)
        supports = [track[below].mean() for track in tracks]
        if min(supports) < 0.78:
            continue
        # Check the paper immediately above each shoulder. Text and the
        # centre error stem may occlude some columns but cannot cover a whole
        # shoulder throughout that outside band.
        shoulder_depth = max(3, round(0.43 * width))
        head = face[max(0, y - shoulder_depth - lag) : y - lag]
        if not head.size:
            continue
        # Error caps can cover an entire individual row. The paper is
        # measured in the two exterior shoulder strips over several rows.
        side = max(1, round(face.shape[1] * 0.27))
        blankness = np.maximum(
            np.median(head[:, :side], axis=1), np.median(head[:, -side:], axis=1)
        )
        outer = float(np.min(blankness))
        body = face[
            min(foot - 1, y + 2 * lag) : min(base, y + 2 * lag + shoulder_depth)
        ]
        if not body.size:
            continue
        if outer > max(0.13 * contrast, 0.24 * transverse[y]):
            continue
        # Rule out a cap detached from its walls: a true outline or solid
        # transition reaches both printed corners in the same row band.
        edges = []
        for x in (left, right):
            xl = max(0, round(x) - max(1, round(0.45 * stroke)))
            xr = min(ink.shape[1], round(x) + max(1, round(0.45 * stroke)) + 1)
            corner = ink[y : y + max(1, round(stroke)) + 1, xl:xr].max()
            edges.append(corner)
        if min(edges) < max(0.11 * contrast, 0.35 * transverse[y]):
            continue
        # The measured roof of printed outlines is their centreline. When
        # the upper printed stripe merges with a darker fill use its leading
        # half-height transition instead.
        upper = float(np.min(transverse[max(0, y - 3 * lag) : y]))
        lower = float(np.median(body))
        high = float(transverse[y])
        half_level = (high + upper) / 2
        low = y
        while low > max(0, y - 4 * lag) and transverse[low - 1] > half_level:
            low -= 1
        leading = float(low) - 0.5
        if low > 0 and transverse[low] > transverse[low - 1] + 1:
            leading = (
                low
                - 1
                + np.clip(
                    (half_level - transverse[low - 1])
                    / (transverse[low] - transverse[low - 1]),
                    0,
                    1,
                )
            )
        # A rectangular solid without an outlined rim has the same uniform
        # colour down the face. For printed outlines (including hatches)
        # the physical edge is the centre of the ink stroke.
        body_mid = ink[
            round(y + 0.35 * (base - y)) : max(
                round(y + 0.35 * (base - y)) + 1, round(y + 0.75 * (base - y))
            ),
            lo:hi,
        ]
        uniform = (
            np.percentile(body_mid, 85) - np.percentile(body_mid, 15)
        ) < 0.10 * contrast
        solid = uniform and lower >= upper + 0.8 * (high - upper)
        top = leading if solid else leading + 0.5 * stroke
        # Compare contiguous closures by the weaker shoulder, separately
        # from the centre. A partial lower error cap attached to a stem
        # crosses the centre of a hollow body but ends before its walls.
        edge_n = max(1, round(0.21 * face.shape[1]))
        outer_ink = min(np.median(face[y, :edge_n]), np.median(face[y, -edge_n:]))
        strength = min(rise[y], max(0.0, outer_ink - outer)) / contrast
        score = strength * min(supports)
        if score > best_score:
            best_score = score
            strongest = float(top), float(strength), min(supports)
    return strongest


def _corner_height(ink, left, right, estimated, stroke, contrast):
    """Refine a roof where the printed horizontal and vertical strokes meet."""
    width = right - left
    half_stroke = max(1, round(0.5 * stroke))
    span = max(3, round(0.5 * width))
    ys = np.arange(
        max(span, round(estimated) - span),
        min(len(ink) - span, round(estimated) + span + 1),
    )
    if not len(ys):
        return estimated
    # Sample throughout the band. On a very wide high-resolution solid bar
    # an exhaustive y-by-depth-by-width array adds no spatial information.
    sample_step = max(1, span // 16)
    ys_above = ys[:, None] + np.arange(-span, -half_stroke, sample_step)
    ys_below = ys[:, None] + np.arange(half_stroke + 1, span + 1, sample_step)
    if not ys_above.shape[1] or not ys_below.shape[1]:
        return estimated
    side_scores = []
    for wall, inward in [(left, 1), (right, -1)]:
        strongest = np.zeros(len(ys))
        radius = max(1, min(round(0.14 * width), round(2.5 * stroke)))
        for x in range(
            max(0, round(wall) - radius), min(ink.shape[1], round(wall) + radius + 1)
        ):
            first = x + inward * max(1, round(0.08 * width))
            last = x + inward * max(2, round(0.28 * width))
            if min(first, last) < 0 or max(first, last) >= ink.shape[1]:
                continue
            shoulders = ink[
                :,
                min(first, last) : max(first, last) + 1 : max(
                    1, abs(last - first) // 15
                ),
            ]
            above = np.percentile(ink[ys_above, x], 65, axis=1)
            below = np.percentile(ink[ys_below, x], 25, axis=1)
            wall_step = np.maximum(0.0, below - above)
            shoulder_ink = np.median(shoulders[ys], axis=1)
            shoulder_paper = np.percentile(shoulders[ys_above], 25, axis=(1, 2))
            shoulder_step = np.maximum(0.0, shoulder_ink - shoulder_paper)
            proximity = np.exp(-0.25 * ((x - wall) / radius) ** 2)
            weight = np.sqrt(wall_step * shoulder_step) * proximity
            strongest = np.maximum(strongest, weight)
        side_scores.append(strongest)
    score = np.minimum(*side_scores) + 0.30 * np.maximum(*side_scores)
    k = int(score.argmax())
    if score[k] < 0.35 * contrast or k == 0 or k + 1 == len(score):
        return estimated
    result = float(ys[k])
    curvature = 2 * score[k] - score[k - 1] - score[k + 1]
    if curvature > 0.0:
        result += 0.5 * (score[k + 1] - score[k - 1]) / curvature
    return result


def detect_raster_bars(image, plot_bbox, baseline_y, group_centers=()):
    """Return local image coordinates of observed upward rectangular bar bodies."""
    if image is None or image.ndim != 3 or image.shape[2] != 3:
        return []
    left, top, right, bottom = plot_bbox
    x0, y0 = max(0, int(np.floor(left))), max(0, int(np.floor(top)))
    x1 = min(image.shape[1], int(np.ceil(right)) + 1)
    y1 = min(image.shape[0], int(np.ceil(bottom)) + 1)
    base = min(y1 - y0, round(baseline_y) - y0)
    if min(x1 - x0, base) < 8:
        return []
    crop = image[y0 : y0 + base, x0:x1].astype(np.float32)
    # Estimate the printed paper from the most frequent coarse colour bin.
    sample = crop[:: max(1, base // 150), :: max(1, (x1 - x0) // 200)].astype(np.int32)
    codes = sample // 16
    keys = codes[:, :, 0] * 256 + codes[:, :, 1] * 16 + codes[:, :, 2]
    paper = np.median(sample[keys == np.bincount(keys.ravel()).argmax()], axis=0)
    ink = np.max(np.abs(crop - paper.astype(np.float32)), axis=2)
    contrast = float(np.percentile(ink, 98.5))
    if contrast < 10 or np.max(ink) < 20:
        return []
    centers = np.unique(np.asarray(group_centers, dtype=float).ravel()) - x0
    centers = centers[np.isfinite(centers)]
    pitch = float(np.median(np.diff(centers))) if len(centers) > 1 else (x1 - x0)
    if pitch < 2:
        return []
    walls, stroke = _edges(ink, base, pitch, contrast)
    keep = [w for w in walls if stroke * 1.5 < w < ink.shape[1] - stroke * 1.5]
    tracks = _wall_tracks(ink, keep, stroke, contrast)
    # Long unoccluded horizontal lines can traverse blank slots between bars.
    # Compare their relative brightness, since a grid can be lighter than ink.
    dy = ink[1:] - ink[:-1]
    margin = max(1, ink.shape[1] // 10)
    grid = (dy > 0.06 * contrast).mean(1) > 0.48
    for side in (dy[:, :margin], dy[:, -margin:]):
        grid &= (side > 0.06 * contrast).mean(1) > 0.45
    grid_level = np.zeros(base)
    for row in np.flatnonzero(grid) + 1:
        radius = max(1, round(stroke))
        band = slice(max(0, row - radius), min(base, row + radius + 1))
        grid_shade = float(np.median(ink[band].max(axis=0)))
        grid_level[band] = np.maximum(grid_level[band], grid_shade + 0.10 * contrast)
    candidates = []
    for i, l in enumerate(keep):
        for j in range(i + 1, len(keep)):
            r = keep[j]
            if r - l > pitch * 1.10:
                break
            if r - l < max(4, 3.1 * stroke):
                continue
            anchor = base - max(2, round(1.5 * stroke))
            depth = max(3, round(0.4 * (r - l)))
            if (
                min(
                    t[max(0, anchor - depth) : anchor].mean()
                    for t in [tracks[i], tracks[j]]
                )
                < 0.66
            ):
                continue
            surface = _shoulder(
                ink, l, r, base, stroke, contrast, (tracks[i], tracks[j]), grid_level
            )
            if surface is not None:
                y, strength, support = surface
                candidates.append((l, r, y, strength, support))
    if not candidates:
        return []
    # Width is learned from non-overlapping, well-supported real roofs. A
    # common template can rank competing measurements but cannot create one.
    widths = np.array([r - l for l, r, *_ in candidates])
    mids = np.array([(r + l) / 2 for l, r, *_ in candidates])
    quality = np.array([min(s, 1) * v for l, r, y, s, v in candidates])
    best = []
    best_score = 0
    for w in np.unique(widths.round()):
        eligible = np.flatnonzero(np.abs(widths - w) <= max(2 * stroke, 0.22 * w))
        weights = quality[eligible] * np.exp(
            -0.5 * ((widths[eligible] - w) / max(stroke, 0.12 * w)) ** 2
        )
        selected = []
        for k in np.argsort(-weights):
            index = eligible[k]
            if all(abs(mids[index] - mids[q]) > 0.65 * w for q in selected):
                selected.append(index)
        score = sum(
            float(quality[q])
            * np.exp(-0.5 * ((widths[q] - w) / max(stroke, 0.12 * w)) ** 2)
            for q in selected
        )
        if score > best_score:
            best, best_score = selected, score
    if len(centers) > 1:
        # Estimate slot offsets only from already measured rectangles in
        # different groups. With missing treatments this still favours an
        # actual wall over another stroke a few pixels away. No slot itself
        # is returned as an observation.
        group = np.abs(mids[:, None] - centers[None, :]).argmin(axis=1)
        offset = mids - centers[group]
        typical = float(np.median(widths[best]))
        tolerance = max(1.5 * stroke, 0.24 * typical)
        votes = np.ones(len(candidates))
        for i in range(len(candidates)):
            peers = [
                q
                for q in best
                if group[q] != group[i] and abs(offset[q] - offset[i]) <= tolerance
            ]
            if peers:
                agreement = np.exp(
                    -0.5 * ((offset[i] - offset[peers]) / tolerance) ** 2
                )
                votes[i] += float(agreement.sum()) / len(centers)
        near = np.flatnonzero(
            np.abs(widths - typical) <= max(2 * stroke, 0.22 * typical)
        )
        scores = (
            quality[near]
            * np.sqrt(votes[near])
            * np.exp(
                -0.5 * ((widths[near] - typical) / max(stroke, 0.12 * typical)) ** 2
            )
        )
        selected = []
        for i in near[np.argsort(-scores)]:
            if all(abs(mids[i] - mids[q]) > 0.65 * typical for q in selected):
                selected.append(i)
        best = selected
    results = []
    for q in sorted(best):
        l, r, y, _, _ = candidates[q]
        y = _corner_height(ink, l, r, y, stroke, contrast)
        inner_top = round(y + 0.3 * (base - y))
        inner_left = round(l + 0.2 * (r - l))
        area = crop[
            inner_top : max(inner_top + 1, round(y + 0.8 * (base - y))),
            inner_left : max(inner_left + 1, round(r - 0.2 * (r - l))),
        ]
        if area.size:
            pixels = area.reshape(-1, 3)
            median = np.median(pixels, axis=0)
            nearest = int(np.argmin(np.sum(np.abs(pixels - median), axis=1)))
            color = tuple(int(v) for v in pixels[nearest])
            results.append(((x0 + l, y0 + y, x0 + r, float(baseline_y)), color))
    return results
