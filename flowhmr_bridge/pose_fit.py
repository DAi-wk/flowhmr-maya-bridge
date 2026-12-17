"""Refine sparse raw ADV poses on the temporary bake, before layer transfer."""
import math
from functools import partial

import maya.api.OpenMaya as om
import maya.api.OpenMayaAnim as oma
import maya.cmds as cmds

from . import character, layers


def _constraint(namespace, name, orient=True):
    """Accept only a direct, dedicated FKX/IKX pair. Never assume a constraint name."""
    joint = namespace + name
    channel, kind = ("rotate", "orientConstraint") if orient else ("translate", "pointConstraint")
    connections = cmds.listConnections(joint + "." + channel + "X", s=True, d=False, type=kind) or []
    if len(connections) != 1:
        return None
    node = connections[0]
    expected = {namespace + prefix + name for prefix in ("FKX", "IKX")}
    query = cmds.orientConstraint if orient else cmds.pointConstraint
    targets = query(node, q=True, targetList=True) or []
    if len(targets) != 2 or set(targets) != expected:
        return None
    for axis in "XYZ":
        consumers = cmds.listConnections(node + ".constraint" + channel.title() + axis, s=False, d=True, plugs=True)
        if consumers != [joint + "." + channel + axis]:
            return None
    return node


def _editable(plug, previous):
    if not plug or not layers._layerable(plug):
        return False
    source = cmds.connectionInfo(plug, sourceFromDestination=True)
    return not source or plug in previous


def spine_channels(namespace, spine, previous):
    """All or nothing. Custom rest offsets or a different rig topology keep native IK."""
    if cmds.currentUnit(q=True, linear=True) != "cm":
        return {}
    result = {}
    for joint in spine.joints[1:-1]:
        name = character._short(joint)
        plugs = []
        for orient in (True, False):
            node = _constraint(namespace, name, orient)
            if not node:
                return {}
            for axis in "XYZ":
                plug = node + ".offset" + axis
                if (not _editable(plug, previous) or (not layers.animation_source(plug) and abs(cmds.getAttr(plug)) > 1e-7)
                        or cmds.getAttr(plug, type=True) != ("doubleAngle" if orient else "doubleLinear")):
                    return {}
                plugs.append(plug)
        result[name] = plugs
    return result


def roll_channels(namespace, weights, groups, settings, previous, log):
    """Only accept free channels or previously layered animation, never rig inputs."""
    found = {}
    for side in "LR":
        for base, region, end in (("Shoulder", "arm", "Wrist"), ("Elbow", "arm", "Wrist"),
                                  ("Hip", "leg", "Ankle"), ("Knee", "leg", "Ankle")):
            key = region + "_" + side
            name = base + "_" + side
            if not weights[key] or (settings["z_only"][key] and weights[key] < 10) or not cmds.objExists(namespace + name):
                continue
            if base == "Knee" and name not in groups:
                if "Hip_" + side not in groups or cmds.objExists(namespace + "Micro" + name):
                    continue
                constraint = _constraint(namespace, name)
                plug = constraint and constraint + ".offsetX"
            elif name in groups:
                plug = namespace + name + ".twistAddition"
            else:
                continue
            if not _editable(plug, previous) or cmds.getAttr(plug, type=True) not in ("double", "float", "doubleAngle"):
                log(f"{name} 沒有可獨立調整的扭轉通道，保留原本 IK 解算。")
                continue
            found[name] = (plug, end + "_" + side)
    return found


def _pose(node):
    m = cmds.getAttr(node + ".worldMatrix[0]")
    return om.MVector(*m[12:15]), character._rotation(m)


def _delta(target, current):
    q = target * current.inverse()
    if q.w < 0:
        q = om.MQuaternion(-q.x, -q.y, -q.z, -q.w)
    return q


def _correct_roll(node, target, plug, end, default):
    """Trial a bounded twist and keep it only if the evaluated joint improves."""
    before = _pose(node)[1]
    q = _delta(target, before)
    roll = math.degrees(2 * math.atan2(q.x, q.w))
    if abs(roll) < 1e-5 or abs(roll) > 120:
        return default
    point, rotation = _pose(end)
    cmds.setAttr(plug, default + roll)
    after = _pose(node)[1]
    moved, turned = _pose(end)
    if (character._angle(after, target) >= character._angle(before, target)
            or (point - moved).length() > 0.001 or character._angle(rotation, turned) > 0.001):
        cmds.setAttr(plug, default)
        return default
    return default + roll


def _curve(plug, frames, values, created):
    selection = om.MSelectionList()
    selection.add(plug)
    dst = selection.getPlug(0)
    fn = oma.MFnAnimCurve()
    unit = cmds.getAttr(plug, type=True)
    types = {"doubleAngle": fn.kAnimCurveTA, "doubleLinear": fn.kAnimCurveTL}
    fn.create(dst, types.get(unit, fn.kAnimCurveTU))
    created.append(fn.name())
    times = om.MTimeArray([om.MTime(t, om.MTime.uiUnit()) for t in frames])
    data = om.MDoubleArray([math.radians(v) if unit == "doubleAngle" else v for v in values])
    fn.addKeys(times, data, fn.kTangentLinear, fn.kTangentLinear)


def _spine_residual(namespace, targets, spine, offsets):
    """Evaluate in chain order. A point offset lives in the corrected parent's space."""
    ends = {node: _pose(node) for node in (spine.joints[0], spine.joints[-1])}
    desired = {name: _pose(targets[name]) for name in offsets}
    values = {}
    for name, plugs in offsets.items():
        node = namespace + name
        point, rotation = _pose(node)
        dest, goal = desired[name]
        delta = _delta(goal, rotation)
        if delta.w < math.cos(math.radians(6)) or (dest - point).length() > .75:
            return None
        local = (dest - point) * om.MMatrix(cmds.getAttr(node + ".parentInverseMatrix[0]"))
        for plug, value in zip(plugs, (*map(math.degrees, delta.asEulerRotation()), *local)):
            cmds.setAttr(plug, value)
            values[plug] = value
    # Reject the entire trial if a custom connection moved either end or any
    # interior joint failed to follow the requested correction.
    expected = {namespace + name: pose for name, pose in desired.items()}
    expected.update(ends)
    for node, (point, rotation) in expected.items():
        pos, rot = _pose(node)
        if (pos - point).length() > .0001 or character._angle(rot, rotation) > .0001:
            return None
    return values


def _limb_refiners(namespace, joints, active, baked):
    """One small correction on native IK curves for numerical error near full extension."""
    try:
        import numpy as np
    except ImportError:
        return []
    if cmds.currentUnit(q=True, linear=True) != "cm":
        return []
    chains = []
    for kind, first, mid, end, toe in character.IK_LIMBS:
        for side in ("_L", "_R"):
            if first + side not in active or mid + side not in active:
                continue
            names = [n + side for n in (first, mid, end, toe) if n and n + side in joints]
            controls = ["IK" + kind, "Pole" + kind] + (["IK" + toe] if toe else [])
            curves = []
            for control in controls:
                for channel in ("translate", "rotate"):
                    for axis in "XYZ":
                        p = namespace + control + side + "." + channel + axis
                        if p not in baked:
                            continue
                        source = cmds.connectionInfo(p, sourceFromDestination=True)
                        if source and cmds.nodeType(source.split(".")[0]) in ("animCurveTA", "animCurveTL"):
                            curves.append(source.split(".")[0])
            if curves:
                chains.append((names, curves))

    def solve(names, curves, frame):
        targets = [_pose(joints[n]) for n in names]

        def error():
            values = []
            for n, (v, q) in zip(names, targets):
                pos, rot = _pose(namespace + n)
                d = _delta(q, rot)
                values.extend((*(pos - v), d.x * 114.592, d.y * 114.592, d.z * 114.592))
            return np.array(values)

        def write(c, x):
            cmds.keyframe(c, edit=True, animation="objects", time=(frame, frame), absolute=True, valueChange=float(x))

        before = error()
        if not .00003 < np.linalg.norm(before) < .025:
            return
        keys = [cmds.keyframe(c, q=True, time=(frame, frame), valueChange=True) for c in curves]
        if any(not key or len(key) != 1 for key in keys):
            return
        start = np.array([key[0] for key in keys])
        jac = []
        # Estimate local derivatives directly on the evaluated rig.
        step = .0001
        for c, x in zip(curves, start):
            write(c, x + step)
            jac.append((error() - before) / step)
            write(c, x)
        j = np.array(jac).T
        if not np.isfinite(j).all():
            return
        try:
            delta = np.linalg.lstsq(j, -before, rcond=.001)[0]
        except np.linalg.LinAlgError:
            return
        if not np.isfinite(delta).all() or np.max(np.abs(delta)) > .02:
            return
        for c, x in zip(curves, start + delta):
            write(c, x)
        after = error()
        if (not np.isfinite(after).all() or np.linalg.norm(after) >= np.linalg.norm(before)
                or np.max(np.abs(after)) > np.max(np.abs(before))):
            for c, x in zip(curves, start):
                write(c, x)

    return [partial(solve, names, curves) for names, curves in chains]


def refine(namespace, joints, spine, offsets, rolls, frames, selected, created, baked_plugs, log):
    """Direct edits here touch only the detached bake. Keep dense source indexing for commit."""
    active = {name: pair for name, pair in rolls.items() if name in joints and pair[1] in joints}
    defaults = {plug: cmds.getAttr(plug) for plug, _ in active.values()}
    if not offsets.keys() <= joints.keys():
        offsets = {}
    correction = {p: 0. for group in offsets.values() for p in group}
    defaults.update(correction)
    samples = {plug: [v] * len(frames) for plug, v in defaults.items()}
    fit = spine.refiner(joints, log) if spine else None
    limb_solvers = _limb_refiners(namespace, joints, active, set(baked_plugs))
    auto = cmds.autoKeyframe(q=True, state=True)
    cmds.autoKeyframe(state=False)
    accepted = 0
    try:
        for t in sorted(selected):
            cmds.currentTime(t, update=True)
            if fit:
                fit(t)
            if offsets:
                values = _spine_residual(namespace, joints, spine, offsets)
                if values is not None:
                    accepted += 1
                for plug, value in (values or correction).items():
                    samples[plug][t - frames[0]] = value
                    cmds.setAttr(plug, 0.)
            for name, (plug, end) in active.items():
                target = _pose(joints[name])[1]
                samples[plug][t - frames[0]] = _correct_roll(
                    namespace + name, target, plug, namespace + end, defaults[plug])
            for solve in limb_solvers:
                solve(t)
            for plug, value in defaults.items():
                cmds.setAttr(plug, value)
    finally:
        cmds.autoKeyframe(state=auto)
    baked = []
    for plug, values in samples.items():
        if any(value != defaults[plug] for value in values) or (plug in correction and accepted):
            _curve(plug, frames, values, created)
            baked.append(plug)
    if spine:
        log(f"脊椎中段微調通過 {accepted}/{len(selected)} 個姿勢，其餘保留控制器解算。")
    log(f"已精修 {len(selected)} 個來源姿勢，補償 {len(baked)} 個通道。")
    return baked
