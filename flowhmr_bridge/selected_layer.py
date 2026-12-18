"""Transfer a temporary bake to the Maya animation layer selected at dispatch."""
import json
import math
from collections import defaultdict
from types import SimpleNamespace

import maya.cmds as cmds

from . import character, layers, timing
from .adv import ApplyError


_GUARD_OFFSETS = {"current": (), "previous": (-1,), "next": (1,), "both": (-1, 1)}


def selected_names():
    return tuple(n for n in cmds.ls(type="animLayer") or [] if cmds.animLayer(n, q=True, selected=True))


def selected_id():
    selected = selected_names()
    if len(selected) != 1:
        raise ApplyError("請在 Maya 的動畫層編輯器選取一個要寫入的動畫層。")
    uid = cmds.ls(selected[0], uuid=True)[0]
    destination(uid)
    return uid


def destination(uid):
    names = cmds.ls(uid, type="animLayer") or []
    if len(names) != 1:
        raise ApplyError("原先選取的動畫層已不存在，請重新選取。")
    layer = names[0]
    if cmds.referenceQuery(layer, isNodeReferenced=True) or cmds.lockNode(layer, q=True, lock=True)[0]:
        raise ApplyError(f"{layer} 是參照或鎖定的圖層，請選擇可編輯的場景動畫層。")
    if cmds.getAttr(layer + ".lock") or cmds.getAttr(layer + ".mute"):
        raise ApplyError(f"請先解除 {layer} 的鎖定或靜音。")
    return layer


def _curve(layer, plug):
    found = cmds.animLayer(layer, q=True, findCurveForPlug=plug)
    return found[0] if isinstance(found, list) and found else found


def _direct_curve(plug):
    source = cmds.connectionInfo(plug, sourceFromDestination=True)
    node = source.split(".")[0] if source else None
    return node if node and cmds.nodeType(node).startswith("animCurveT") else None


def _guard(curve, frame, before):
    if not cmds.keyframe(curve, q=True, time=(frame, frame), keyframeCount=True):
        cmds.setKeyframe(curve, time=frame, insert=True)
    # An auto tangent on an existing neighbor would move the outside segment
    # when the middle key changes. Pin only the tangent facing away from it.
    side = "in" if before else "out"
    tangent = side + "TangentType"
    args = dict(time=(frame, frame))
    kind = cmds.keyTangent(curve, q=True, **args, **{tangent: True})[0]
    if kind not in ("fixed", "step", "stepnext", "linear", "flat"):
        cmds.keyTangent(curve, e=True, lock=False, **args)
        cmds.keyTangent(curve, e=True, **args, **{tangent: "fixed"})


def _write(dest, samples, mode, first, last, guard_policy="both", tangent="step", ranges=None,
           fresh=False):
    bounds = timing.playback_bounds() if mode in ("range", "blocking") else None
    if bounds is not None:
        character.validate_destination(first, last, bounds)
    base = dest == cmds.animLayer(q=True, root=True)
    override = base or cmds.getAttr(dest + ".override")
    members = set(cmds.animLayer(dest, q=True, attribute=True) or [])
    missing = set(samples) - members if not base else set()
    # An override channel newly added for one frame must reproduce its lower
    # curve everywhere else. A layered network cannot be copied as one curve.
    copies = {}
    guards = {}
    if mode in ("single", "range", "blocking"):
        # Capture every boundary before any segment can change interpolation at another.
        if ranges:
            boundaries = [(t, t < segment.first) for segment in ranges for t in segment.guards]
        else:
            boundaries = [(first - 1 if offset < 0 else last + 1, offset < 0)
                          for offset in _GUARD_OFFSETS[guard_policy]]
        for frame, before in boundaries:
            if bounds is not None and not bounds[0] <= frame <= bounds[1]:
                continue
            guards[frame] = (before, {plug: cmds.getAttr(plug, time=frame) for plug in samples})
        for plug in (() if fresh else missing):
            if override and cmds.connectionInfo(plug, isDestination=True):
                curve = _direct_curve(plug)
                if not curve:
                    raise ApplyError(f"{plug} 下方有多層動畫。局部烘焙請選加成層或已有此通道的層。")
                copies[plug] = curve, cmds.getAttr(plug, time=first)
    if missing:
        cmds.animLayer(dest, e=True, attribute=sorted(missing))

    def key(plug, frame, value):
        if not cmds.setKeyframe(plug, animLayer=dest, time=frame, value=value):
            raise ApplyError(f"無法在 {dest} 寫入 {plug}。")

    def curve_for(plug):
        return _curve(dest, plug) or (_direct_curve(plug) if base else None)

    for plug, (source, original) in copies.items():
        key(plug, first, original)
        curve = curve_for(plug)
        if not curve or not cmds.copyKey(source, animation="objects", clipboard="api"):
            raise ApplyError(f"無法複製 {plug} 的原有動畫。")
        if not cmds.pasteKey(curve, animation="objects", clipboard="api", option="replaceCompletely"):
            raise ApplyError(f"無法在 {dest} 保留 {plug} 的原有動畫。")
        for attr in ("preInfinity", "postInfinity"):
            cmds.setAttr(curve + "." + attr, cmds.getAttr(source + "." + attr))

    if guards:
        original_curves = {plug: curve_for(plug) for plug in samples}
        animated = {plug: curve for plug, curve in original_curves.items()
                    if curve and cmds.keyframe(curve, q=True, keyframeCount=True)}
        for t, (before, values) in sorted(guards.items()):
            cmds.currentTime(t, edit=True)
            for plug, value in values.items():
                if plug in animated:
                    _guard(animated[plug], t, before=before)
                else:
                    key(plug, t, value)

    if ranges:
        source_start = min(segment.start for segment in ranges)
        source_end = max(segment.end for segment in ranges)
        if not samples or any(len(points) not in (1, source_end - source_start + 1)
                              for points in samples.values()):
            raise ApplyError("來源曲線不完整，無法套用自訂範圍。")
        removed = 0
        for segment in sorted(ranges, key=lambda item: item.first):
            points = {}
            offset = segment.start - source_start
            count = segment.end - segment.start + 1
            for plug, track in samples.items():
                if len(track) == 1:
                    points[plug] = [(segment.first, track[0][1])]
                else:
                    points[plug] = [(segment.key_time(i), track[offset + i][1])
                                    for i in range(count)]
            removed += _write_segment(points, mode, segment.first, segment.last, tangent, override, key, curve_for)
    else:
        removed = _write_segment(samples, mode, first, last, tangent, override, key, curve_for)
    cmds.animLayer(dest, edit=True, selected=True)
    return removed


def _write_segment(samples, mode, first, last, tangent, override, key, curve_for):
    times = sorted({t for points in samples.values() for t, _ in points} | {first, last})
    by_time = defaultdict(list)
    for plug, points in samples.items():
        if mode in ("full", "range", "blocking"):
            curve = curve_for(plug)
            if curve:
                cmds.cutKey(curve, animation="objects", time=(first, last), clear=True)
            if len(points) == 1 and first < last:
                points = [(t, points[0][1]) for t in ([first, last] if override else times)]
        for t, value in points:
            by_time[t].append((plug, value))
    for t in times:
        # Maya resolves additive values against the lower layers at currentTime.
        cmds.currentTime(t, edit=True)
        for plug, value in by_time[t]:
            key(plug, t, value)
    removed = 0
    for plug, points in samples.items():
        curve = curve_for(plug)
        if not curve:
            raise ApplyError(f"目的動畫層沒有收到 {plug} 的 Key。")
        if mode == "blocking":
            # Stepped is an outgoing tangent only. Keep discrete switches stepped.
            discrete = cmds.getAttr(plug, type=True) in ("bool", "enum")
            outgoing = "step" if discrete else tangent
            incoming = "linear" if outgoing == "step" else outgoing
            cmds.keyTangent(curve, edit=True, time=(first, last), animation="objects",
                            inTangentType=incoming, outTangentType=outgoing)
        elif first < last and layers.is_reducible_bake_axis(plug):
            values = [value for _, value in points]
            if max(values) - min(values) <= 1e-8:
                removed += layers.trim_static_bake_axis(curve, first, last)
    return removed


def tolerance(precision):
    return 10 ** (-precision / 40)


def _fit_spans(times, values, samples, limit):
    """Split at the largest vertical error, retaining extrema and plateau edges."""
    anchors = [0]
    for i in range(1, len(times) - 1):
        left = values[i] - values[i - 1]
        right = values[i + 1] - values[i]
        if left * right <= 0 and left != right:
            anchors.append(i)
    anchors.append(len(times) - 1)
    pending = list(zip(anchors, anchors[1:]))
    while pending:
        a, b = pending.pop()
        if b <= a + 1:
            continue
        width = times[b] - times[a]
        # Least squares for the two endpoint derivatives of a cubic Hermite segment.
        xx = xy = yy = xr = yr = 0.0
        rows = []
        delta = values[b] - values[a]
        for j in range(4 * a + 1, 4 * b):
            time, value = samples[j]
            u = (time - times[a]) / width
            x, y = u * (1 - u)**2, -u**2 * (1 - u)
            r = value - values[a] - delta * u**2 * (3 - 2 * u)
            xx += x*x
            xy += x*y
            yy += y*y
            xr += x*r
            yr += y*r
            rows.append((x, y, r, j))
        det = xx * yy - xy * xy
        if det <= 0:
            continue
        # Keep both control points within the endpoint range to avoid overshoot.
        def bounded(v):
            return max(min(0, 3 * delta), min(max(0, 3 * delta), v))
        m = bounded((xr * yy - yr * xy) / det)
        n = bounded((yr * xx - xr * xy) / det)
        error, worst = max((abs(x*m + y*n - r), j) for x, y, r, j in rows)
        if error <= limit:
            yield a, b, m / width, n / width
        else:
            split = min(b - 1, max(a + 1, (worst + 2) // 4))
            pending.extend(((a, split), (split, b)))


def _reduce_curve(curve, first, last, limit):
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
    spans = list(_fit_spans(times, values, samples, limit))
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


def _range_weights(layer, ranges):
    # One stepped envelope for all segments. Adjacent segments stay at full weight.
    keys = {}
    for segment in sorted(ranges, key=lambda item: item.first):
        keys.setdefault(segment.first - 1, 0)
        keys[segment.first] = 1
        keys[segment.last] = 1
        keys[math.floor(round(segment.last, 8)) + 1] = 0
    # Drop immediately after the final sample, including at fractional frame rates.
    ordered = sorted(keys)
    for index, t in enumerate(ordered):
        value = keys[t]
        drops = value and index + 1 < len(ordered) and not keys[ordered[index + 1]]
        outgoing = "stepnext" if drops else "step"
        if not cmds.setKeyframe(layer, attribute="weight", time=t, value=value,
                                inTangentType="linear", outTangentType=outgoing):
            raise ApplyError("無法設定新動畫層的範圍權重。")


def commit(result, uid, mode, guard_policy="both", precision=None):
    """Never tag or delete the user's layer. Undo only the destination edits on failure."""
    temp = result["layer"]
    frame = cmds.currentTime(q=True)
    samples = {}
    try:
        if mode not in ("full", "single", "range", "blocking"):
            raise ApplyError("無效的烘培模式。")
        if mode != "full" and guard_policy not in _GUARD_OFFSETS:
            raise ApplyError("無效的保護幀設定。")
        fresh = uid is None
        if fresh:
            if mode == "range" and not result.get("ranges"):
                raise ApplyError("缺少新動畫層的烘培範圍。")
            info = layers.layer_info(temp)
            if "namespace" not in info:
                raise ApplyError("缺少新動畫層的角色資訊。")
        else:
            dest = destination(uid)
        if mode == "blocking":
            points = result["blocking_points"]
            start, end = result["bake_range_30fps"]
        for plug in cmds.animLayer(temp, q=True, attribute=True) or []:
            curve = _curve(temp, plug)
            if not curve:
                raise ApplyError(f"讀不到 {plug} 的烘焙曲線。")
            times = cmds.keyframe(curve, q=True, timeChange=True)
            values = cmds.keyframe(curve, q=True, valueChange=True)
            if mode == "blocking":
                # The temporary bake is dense at 30 fps. Index by source frame so
                # Maya time-unit rounding cannot shift a pose to its neighbour.
                if not values or len(values) not in (1, end - start + 1):
                    raise ApplyError(f"{plug} 的來源幀不完整，無法建立關鍵姿勢。")
                samples[plug] = [(dest_frame, values[0] if len(values) == 1 else values[src - start])
                                 for src, dest_frame in points]
            else:
                samples[plug] = list(zip(times, values))
        if mode == "blocking":
            if not samples:
                raise ApplyError("找不到可套用關鍵姿勢的通道。")
            result["keys"].update(first=points[0][1], last=points[-1][1], fractional_keys=0,
                                  curves=len(samples), keys=len(samples) * len(points))
    finally:
        layers.remove_layer(temp, restore_range=False)
        cmds.flushUndo()
    undo = cmds.undoInfo(q=True, state=True)
    if not undo:
        cmds.undoInfo(stateWithoutFlush=True)
    cmds.undoInfo(openChunk=True, chunkName="FlowHMR Bake")
    try:
        try:
            first, last = result["keys"]["first"], result["keys"]["last"]
            ranges = result.get("ranges")
            if ranges:
                first = min(segment.first for segment in ranges)
                last = max(segment.last for segment in ranges)
                result["keys"].update(first=first, last=last)
            if fresh:
                dest = cmds.animLayer(temp, override=True, passthrough=True)
                cmds.addAttr(dest, longName=layers.LAYER_ATTR, dataType="string")
                cmds.setAttr(f"{dest}.{layers.LAYER_ATTR}", json.dumps(info), type="string")
            base_layer = dest == cmds.animLayer(q=True, root=True)
            new_adjustments = {plug: value for plug, value in result.get("pose_bases", {}).items()
                               if plug in samples and not (_direct_curve(plug) if base_layer else _curve(dest, plug))}
            removed = _write(dest, samples, mode, first, last, guard_policy,
                             result.get("blocking_tangent", "step"), ranges, fresh=fresh)
            if fresh and mode != "full":
                _range_weights(dest, ranges or [SimpleNamespace(first=first, last=last)])
            # Never tag the user's layer or a pre-existing animation curve.
            for plug, value in new_adjustments.items():
                curve = _direct_curve(plug) if base_layer else _curve(dest, plug)
                if curve and not cmds.attributeQuery(layers.POSE_BASE, node=curve, exists=True):
                    cmds.addAttr(curve, longName=layers.POSE_BASE, attributeType="double", hidden=True, defaultValue=value)
            if removed:
                result.setdefault("notes", []).append(f"固定的位移與旋轉軸已精簡 {removed} 個中間 Key。")
            if mode == "range" and ranges and precision is not None:
                from . import reduction_v3
                if len(precision) != len(ranges):
                    raise ApplyError("範圍與精簡設定數量不一致。")
                for index, (segment, level) in enumerate(zip(ranges, precision), 1):
                    if level is None or segment.first == segment.last:
                        continue
                    report = reduction_v3.reduce_layer(dest, segment.first, segment.last, level,
                                                       baked_plugs=samples)
                    reduced = report["removed"]
                    removed += reduced
                    result.setdefault("notes", []).append(
                        f"第 {index} 段精度 {level}%，額外精簡 {reduced} 個 Key。")
            if mode == "full" and precision is not None and not ranges:
                from . import reduction_v3
                report = reduction_v3.reduce_layer(dest, first, last, precision, baked_plugs=samples)
                result["reduction_v3"] = report
                reduced = report["removed"]
                removed += reduced
                result.setdefault("notes", []).append(f"V3 自動曲線擬合精度 {precision}，額外精簡 {reduced} 個 Key。")
            if removed or ranges:
                spans = [(segment.first, segment.last) for segment in ranges] if ranges else [(first, last)]
                curves = [_curve(dest, plug) or _direct_curve(plug) for plug in samples]
                result["keys"]["keys"] = sum(cmds.keyframe(curves, q=True, time=span, keyframeCount=True)
                                              for span in spans)
            cmds.currentTime(frame, edit=True)
        finally:
            cmds.undoInfo(closeChunk=True)
    except Exception:
        if cmds.undoInfo(q=True, undoName=True) == "FlowHMR Bake":
            cmds.undo()
        cmds.currentTime(frame, edit=True)
        raise
    finally:
        if not undo:
            cmds.undoInfo(stateWithoutFlush=False)
    result["layer"] = dest
