"""Experimental motion reduction. Opt in only, independent of the UI default."""
import math

import maya.cmds as cmds

from .adv import ApplyError


def _candidate(times, values, samples, a, b, limit):
    # Fit both derivatives together. Interior extrema need no key when the
    # cubic reproduces them within tolerance at all validation samples.
    width = times[b] - times[a]
    delta = values[b] - values[a]
    xx = xy = yy = xr = yr = 0.0
    rows = []
    for j in range(4*a + 1, 4*b):
        t, v = samples[j]
        u = (t - times[a]) / width
        x, y = u*(1-u)**2, -u*u*(1-u)
        r = v - values[a] - delta*u*u*(3-2*u)
        xx += x*x
        xy += x*y
        yy += y*y
        xr += x*r
        yr += y*r
        rows.append((x, y, r))
    det = xx*yy - xy*xy
    if det <= 0:
        return None
    m = (xr*yy - yr*xy) / det
    n = (yr*xx - xr*xy) / det
    cost = 0.0
    for x, y, r in rows:
        error = x*m + y*n - r
        if abs(error) > limit:
            return None
        cost += error*error
    return m/width, n/width, cost


def fit_spans(times, values, samples, limit):
    """Shortest path through accepted spans, breaking ties by squared error."""
    size = len(times)
    best = [(0, 0.0)]
    back = [None]
    for b in range(1, size):
        count, cost = best[b-1]
        best.append((count+1, cost))
        back.append((b-1, None))
        misses = 0
        for a in range(b-2, max(-1, b-65), -1):
            fit = _candidate(times, values, samples, a, b, limit)
            if fit is None:
                misses += 1
                if misses >= 3:
                    break
                continue
            misses = 0
            left, right, error = fit
            score = (best[a][0]+1, best[a][1]+error)
            if score < best[b]:
                best[b] = score
                back[b] = (a, (a, b, left, right))
    b = size - 1
    while b:
        b, span = back[b]
        if span:
            yield span


def reduce_curve(curve, first, last, limit):
    # Reserve error budget for accumulation along the body hierarchy.
    if "Finger" not in curve:
        limit *= 0.35
    return apply_spans(curve, first, last, limit, fit_spans)


def apply_spans(curve, first, last, limit, fitter):
    """Sample, apply and verify a proposed set of Maya curve edits."""
    from maya.api import OpenMaya as om, OpenMayaAnim as oma

    query = dict(q=True, time=(first, last))
    times = cmds.keyframe(curve, timeChange=True, **query) or []
    if len(times) < 3 or cmds.getAttr(curve + ".weightedTangents"):
        return 0
    kinds = cmds.keyTangent(curve, outTangentType=True, **query)
    if any(kind.startswith("step") for kind in kinds):
        return 0
    selection = om.MSelectionList()
    selection.add(curve)
    fn = oma.MFnAnimCurve(selection.getDependNode(0))
    unit = om.MTime.uiUnit()
    scale = (om.MAngle(1, om.MAngle.kRadians).asUnits(om.MAngle.uiUnit())
             if fn.animCurveType == oma.MFnAnimCurve.kAnimCurveTA else
             om.MDistance(1, om.MDistance.kCentimeters).asUnits(om.MDistance.uiUnit()))

    def evaluate(t):
        return fn.evaluate(om.MTime(t, unit)) * scale

    values = cmds.keyframe(curve, valueChange=True, **query)
    samples = []
    for i, (left, right) in enumerate(zip(times, times[1:])):
        samples.append((left, values[i]))
        for fraction in (.25, .5, .75):
            t = left + fraction * (right - left)
            samples.append((t, evaluate(t)))
    samples.append((times[-1], values[-1]))
    spans = list(fitter(times, values, samples, limit))
    if not spans:
        return 0
    incoming = cmds.keyTangent(curve, inAngle=True, **query)
    outgoing = cmds.keyTangent(curve, outAngle=True, **query)
    edges = {}
    for a, b, left, right in spans:
        edges.setdefault(a, [incoming[a], outgoing[a]])[1] = math.degrees(math.atan(left))
        edges.setdefault(b, [incoming[b], outgoing[b]])[0] = math.degrees(math.atan(right))
    # Freeze the untouched side too, before Maya recomputes automatic tangents.
    for i, (ia, oa) in edges.items():
        edit = dict(animation="objects", time=(times[i],))
        cmds.keyTangent(curve, lock=False, **edit)
        cmds.keyTangent(curve, inAngle=ia, outAngle=oa, **edit)
    for a, b, _, _ in spans:
        cmds.cutKey(curve, animation="objects", clear=True, time=(times[a + 1], times[b - 1]))
    if any(abs(evaluate(t) - v) > limit + 1e-7 for t, v in samples):
        raise ApplyError(f"{curve} 精簡後超出容許誤差，已取消寫入。")
    return sum(b - a - 1 for a, b, _, _ in spans)



