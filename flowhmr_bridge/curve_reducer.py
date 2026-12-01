"""Reduce newly baked ADV curves and check the evaluated deformation before keeping them."""
from __future__ import annotations

import math

import maya.api.OpenMaya as om
import maya.api.OpenMayaAnim as oma
import maya.cmds as cmds


POSITION_LIMIT_CM = 0.1
ROTATION_LIMIT_DEG = 0.1
# First screen the individual channels, then tighten that screen if their combined
# effect on the posed rig is too large. OpenMaya evaluates angles in radians.
CHANNEL_LIMITS = (0.015, 0.003, 1e-8)
TIME_CURVES = {"animCurveTA", "animCurveTL"}


def _curve_function(node):
    selection = om.MSelectionList()
    selection.add(node)
    return oma.MFnAnimCurve(selection.getDependNode(0))


def _skin_paths(namespace):
    selection = om.MSelectionList()
    for node in cmds.listRelatives(namespace + "DeformationSystem", ad=True, type="joint", fullPath=True) or []:
        selection.add(node)
    return [selection.getDagPath(index) for index in range(selection.length())]


def _pose(paths):
    for path in paths:
        matrix = path.inclusiveMatrix()
        world = om.MTransformationMatrix(matrix)
        rotation = world.rotation(asQuaternion=True).normal()
        yield world.translation(om.MSpace.kTransform), rotation


def _snapshot(paths, frames):
    samples = []
    for frame in frames:
        cmds.currentTime(frame, edit=True, update=True)
        samples.append(tuple(_pose(paths)))
    return samples


def _within_limits(paths, frames, original):
    max_position, max_angle = 0.0, 0.0
    for frame, pose in zip(frames, original):
        cmds.currentTime(frame, edit=True, update=True)
        for (pos, rot), (old_pos, old_rot) in zip(_pose(paths), pose):
            max_position = max(max_position, (pos - old_pos).length())
            delta = rot * old_rot.conjugate()
            max_angle = max(max_angle, math.degrees(2 * math.acos(min(1.0, abs(delta.w)))))
            if max_position > POSITION_LIMIT_CM or max_angle > ROTATION_LIMIT_DEG:
                return None
    return max_position, max_angle


def reduce_baked(namespace, plugs, frames, created_curves, log):
    """Try reductions on copies, committing only a pose-verified set of curves."""
    paths = _skin_paths(namespace)
    inputs = {}
    for plug in dict.fromkeys(plugs):
        output = cmds.connectionInfo(plug, sourceFromDestination=True)
        curve, _, attr = output.partition(".")
        if attr != "output" or cmds.nodeType(curve) not in TIME_CURVES:
            continue
        if len(cmds.connectionInfo(output, destinationFromSource=True) or []) == 1:
            inputs[plug] = curve
    counts = {plug: cmds.keyframe(curve, q=True, keyframeCount=True) for plug, curve in inputs.items()}
    original_count = sum(counts.values())
    if not paths or not any(count > 2 for count in counts.values()):
        log("優化烘焙曲線：保留原曲線。")
        return

    # Check integer and half frames so interpolated motion is checked as well.
    sample_frames = [frame for start in frames[:-1] for frame in (start, start + 0.5)] + [frames[-1]]
    times = [om.MTime(frame, om.MTime.uiUnit()) for frame in sample_frames]
    previous = cmds.currentTime(q=True)
    copies, connected, kept = {}, set(), {}
    cmds.refresh(suspend=True)
    try:
        for plug, curve in inputs.items():
            if counts[plug] > 2:
                copies[plug] = cmds.duplicate(curve)[0]
        # Maya's Key Reducer needs the destination channel to identify its curve type.
        for plug, node in copies.items():
            connected.add(plug)
            cmds.connectAttr(node + ".output", plug, force=True)
        cmds.filterCurve(*copies.values(), filter="keyReducer", precisionMode=0, precision=0.0002)
        for plug in connected:
            cmds.connectAttr(inputs[plug] + ".output", plug, force=True)
        connected.clear()
        candidates = {}
        for plug, node in copies.items():
            after = _curve_function(node)
            if after.numKeys >= counts[plug]:
                continue
            before = _curve_function(inputs[plug])
            error = max(abs(after.evaluate(time) - before.evaluate(time)) for time in times)
            if cmds.nodeType(node) == "animCurveTA":
                error = math.degrees(error)
            candidates[plug] = after.numKeys, error

        if candidates:
            original = _snapshot(paths, sample_frames)
            last = None
            for limit in CHANNEL_LIMITS:
                selected = {plug: copies[plug] for plug, (_, error) in candidates.items() if error <= limit}
                if not selected or selected == last:
                    continue
                last = selected
                for plug, node in selected.items():
                    connected.add(plug)
                    cmds.connectAttr(node + ".output", plug, force=True)
                measured = _within_limits(paths, sample_frames, original)
                if measured is not None:
                    kept = selected
                    created_curves.extend(kept.values())
                    cmds.delete([inputs[plug] for plug in kept])
                    after_count = original_count - sum(counts[plug] - candidates[plug][0] for plug in kept)
                    cm, deg = measured
                    log(f"優化烘焙曲線：{original_count:,} → {after_count:,} 個 Key，"
                        f"骨架最大差 {cm:.4f} cm／{deg:.4f}°。")
                    return
                for plug in connected:
                    cmds.connectAttr(inputs[plug] + ".output", plug, force=True)
                connected.clear()
        log("優化烘焙曲線：保留原曲線。")
    finally:
        try:
            for plug in connected - kept.keys():
                cmds.connectAttr(inputs[plug] + ".output", plug, force=True)
            unused = [node for plug, node in copies.items() if plug not in kept]
            if unused:
                cmds.delete(unused)
            cmds.currentTime(previous, edit=True, update=True)
        finally:
            cmds.refresh(suspend=False)
