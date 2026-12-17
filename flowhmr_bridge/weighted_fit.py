"""Weighted cubic fits on uniformly sampled full bake curves."""
from functools import lru_cache
import math

from . import reduction_v3 as base


@lru_cache(maxsize=12)
def _templates(length):
    """Invert monotonic Bezier time once per pair of handle lengths."""
    import numpy as np
    weights = np.array([.06, .13, .22, 1/3, .44, .54, .64, .74, .84, .92])
    left, right = (x.reshape(-1, 1) for x in np.meshgrid(weights, weights))
    times = np.arange(1, length*8)[None, :] / (length*8)
    low, high = 0., 1.
    for _ in range(42):
        t = (low+high)*.5
        x = 3*t*(1-t)*((1-t)*left+t*(1-right)) + t**3
        low = np.where(x < times, t, low)
        high = np.where(x < times, high, t)
    basis = np.stack([t*(1-t)**2, -t*t*(1-t)], axis=-1)
    return left[:, 0], right[:, 0], t*t*(3-2*t), basis, np.linalg.pinv(basis)


def _edges(data, length, limit):
    import numpy as np
    left, right, offset, basis, inverse = _templates(length)
    windows = np.lib.stride_tricks.sliding_window_view(data, length*8+1)[::8]
    for start in range(0, len(windows), 48):
        w = windows[start:start+48]
        relative = w[:, 1:-1] - w[:, :1]
        delta = w[:, -1] - w[:, 0]
        residual = relative[:, None, :] - delta[:, None, None]*offset
        slopes = np.einsum('kij,bkj->bki', inverse, residual)
        err = np.einsum('kji,bki->bkj', basis, slopes) - residual
        cost = np.einsum('bki,bki->bk', err, err)
        peak = np.max(np.abs(err), axis=2)
        # Try weighted least squares only where the original fit narrowly
        # misses the peak constraint. Keep a redistribution only if it passes.
        row, col = np.nonzero((peak > limit) & (peak < 1.8*limit) &
                              (cost < limit**2*err.shape[-1]) &
                              (peak.min(axis=1, keepdims=True) > limit))
        if len(row):
            x, y = basis[col,:,0], basis[col,:,1]
            z = residual[row,col]
            d = err[row,col]
            weights = np.ones_like(z)
            for _ in range(4):
                weights *= np.maximum(.15, np.abs(d)/limit)
                xx = (weights*x*x).sum(axis=1)
                yy = (weights*y*y).sum(axis=1)
                xy = (weights*x*y).sum(axis=1)
                xz = (weights*x*z).sum(axis=1)
                yz = (weights*y*z).sum(axis=1)
                det = xx*yy - xy*xy
                m, n = (xz*yy-yz*xy)/det, (yz*xx-xz*xy)/det
                d = m[:,None]*x + n[:,None]*y - z
                worst = np.abs(d).max(axis=1)
                ok = worst < peak[row,col]
                i, j = row[ok], col[ok]
                peak[i,j] = worst[ok]
                slopes[i,j,0], slopes[i,j,1] = m[ok], n[ok]
                cost[i,j] = (d[ok]**2).sum(axis=1)
        cost[peak > limit] = np.inf
        for i, k in enumerate(cost.argmin(axis=1)):
            if math.isfinite(cost[i,k]):
                m, n = slopes[i,k]
                yield start+i, (float(cost[i,k]), float(left[k]), float(m), float(right[k]), float(n))


def _path(data, limit):
    """Minimize key count, then squared error, retaining original key values."""
    import numpy as np
    data = np.asarray(data)
    size = (len(data)-1)//8+1
    edges = [[] for _ in range(size)]
    for length in range(2, min(7, size)):
        for a, fit in _edges(data, length, limit):
            edges[a+length].append((a, fit))
    # Keep long unweighted candidates in the same graph. A cubic in
    # ordinary time corresponds to Bezier handles one third of a span wide.
    if size > 7:
        keys = data[::8].tolist()
        times = list(range(size))
        samples = [(i/8, v) for i, v in enumerate(data)]
        for a,b,m,n in base.fit_spans(times, keys, samples[::2], limit):
            if b-a <= 6:
                continue
            u = np.arange(8*(b-a)+1)/(8*(b-a))
            v = keys[a]+(keys[b]-keys[a])*u*u*(3-2*u)+(b-a)*u*(1-u)*(m*(1-u)-n*u)
            diff = v-data[a*8:b*8+1]
            if np.max(np.abs(diff)) <= limit:
                edges[b].append((a,(float(diff@diff),1/3,m*(b-a),1/3,n*(b-a))))
    best = [(0, 0.)]
    back = [None]
    for b in range(1, size):
        score = (best[-1][0]+1, best[-1][1])
        choice = (b-1, None)
        for a, fit in edges[b]:
            test = (best[a][0]+1, best[a][1]+fit[0])
            if test < score:
                choice, score = (a, fit), test
        back.append(choice)
        best.append(score)
    b = size-1
    while b:
        a, fit = back[b]
        if fit:
            yield a, b, fit[1:]
        b = a


def reduce_curve(curve, first, last, limit, *, inactive=False):
    """Write fitted handles inside the caller's undo chunk, then check Maya output.

    Weighting affects the whole curve. Keep the ordinary cubic solver for
    partial curves, nonuniform key spacing and inactive FK-mode helpers.
    """
    import maya.cmds as cmds
    from maya.api import OpenMaya as om, OpenMayaAnim as oma
    from .adv import ApplyError

    if inactive:
        return base.reduce_unweighted(curve, first, last, limit, inactive=True)
    times = cmds.keyframe(curve, q=True, timeChange=True) or []
    if len(times) < 3 or cmds.getAttr(curve + ".weightedTangents"):
        return 0
    step = times[1] - times[0]
    if (times[0] < first - 1e-7 or times[-1] > last + 1e-7 or
            any(abs(t - times[0] - i*step) > 1e-7 for i, t in enumerate(times))):
        return base.reduce_unweighted(curve, first, last, limit)
    if any(k.startswith("step") for k in cmds.keyTangent(curve, q=True, outTangentType=True)):
        return 0
    selection = om.MSelectionList()
    selection.add(curve)
    fn = oma.MFnAnimCurve(selection.getDependNode(0))
    if fn.animCurveType == oma.MFnAnimCurve.kAnimCurveTA:
        scale = 180 / math.pi
    elif fn.animCurveType == oma.MFnAnimCurve.kAnimCurveTL:
        scale = om.MDistance(1, om.MDistance.kCentimeters).asUnits(om.MDistance.uiUnit())
    else:
        return 0

    unit = om.MTime.uiUnit()
    seconds = om.MTime(step, unit).asUnits(om.MTime.kSeconds)
    ticks = [om.MTime(times[0] + i*step/8, unit) for i in range(8*(len(times)-1)+1)]
    data = [fn.evaluate(t)*scale for t in ticks]
    # Calibrated on the Freya full FK clip. Body joints affect longer chains.
    bound = limit * (.78 if "Finger" in curve else .224)
    spans = list(_path(data, bound))
    if not spans:
        return 0

    edit = dict(animation="objects", edit=True)
    cmds.keyTangent(curve, weightedTangents=True, **edit)
    cmds.keyTangent(curve, lock=False, weightLock=False, **edit)
    cmds.keyTangent(curve, inTangentType="fixed", outTangentType="fixed", **edit)
    for a, b, _ in spans:
        cmds.cutKey(curve, animation="objects", clear=True, time=(times[a+1], times[b-1]))
    # Maya stores a tangent vector at three times the Bezier handle length,
    # in seconds and internal value units (radians or centimetres).
    for a, b, (left, m, right, n) in spans:
        length = 3*seconds*(b-a)
        cmds.keyTangent(curve, time=(times[a],), ox=length*left, oy=m/scale, **edit)
        cmds.keyTangent(curve, time=(times[b],), ix=length*right, iy=n/scale, **edit)
    peak = max(abs(fn.evaluate(t)*scale-v) for t, v in zip(ticks, data))
    if not math.isfinite(peak) or peak > bound + 1e-6:
        raise ApplyError(f"{curve} 加權擬合偏差 {peak:.6g} 超過容許值 {bound:.6g}。")
    return sum(b-a-1 for a, b, _ in spans)
