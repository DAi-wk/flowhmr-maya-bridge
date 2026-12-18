"""Drive an AdvancedSkeleton rig from the character FBX FlowHMR exports for that same rig.

FlowHMR's preview retargets the detected motion onto an FBX character (its own solver: collar and
limb alignment, arm reach, foot planting, spine spread) and can export the result on the
character's own skeleton. When that character is the rig's skin skeleton, the export already holds
the final pose of every deformation joint, so nothing is solved here: each FK control follows its
joint in the imported export with the offset the two have in the rig's build pose, and the result
is baked onto a new override animation layer.

Arms, legs and spine default to FK. The raw preview can also bake selected chains in IK.
An IK elbow or knee bends around one axis, while the exported joints may also twist.

    from flowhmr_bridge import character
    character.apply("Main", "path/to/job_retarget_fbx_skeleton.fbx")
"""
from __future__ import annotations

import math
import re
import time
import traceback
from pathlib import Path
from typing import NamedTuple

import maya.api.OpenMaya as om
import maya.api.OpenMayaAnim as oma
import maya.cmds as cmds
import maya.mel as mel

from . import adv
from . import bake_settings as bake_options
from . import generic
from . import hinge
from . import layers
from . import timing as timing_mod
from .adv import ApplyError, count_flips

CHAR_NS = "FlowHMRChar"
TAG = "flowhmrCharacterCN"
ROOT_CONTROL = "RootX_M"
PELVIS = "Root_M"
MOVE_EPSILON = 1e-4          # a channel whose keys stay within this range does not move
STRUCTURE_DEG = 0.01         # jointOrient / rotateAxis
STRUCTURE_CM = 0.01          # bone offsets
CHECK_DEG = 0.05             # rig joint vs exported joint while connected (joints without Part joints)
IK_LIMBS = (("Leg", "Hip", "Knee", "Ankle", "Toes"), ("Arm", "Shoulder", "Elbow", "Wrist", None))


# ------------------------------------------------------------------ import
def char(name):
    return f"{CHAR_NS}:{name}"


def remove_character():
    if cmds.namespace(exists=CHAR_NS):
        cmds.namespace(removeNamespace=CHAR_NS, deleteNamespaceContent=True)


def import_character(fbx):
    """Import the export into CHAR_NS (see generic.import_source for why the namespace is set
    instead of passed). Returns {joint short name: node}."""
    remove_character()
    cmds.namespace(add=CHAR_NS)
    mel.eval("FBXImportMode -v add;")
    cmds.namespace(set=":" + CHAR_NS)
    try:
        cmds.file(str(fbx), i=True, type="FBX", ignoreVersion=True)
    finally:
        cmds.namespace(set=":")
    joints = {node.split(":")[-1]: node for node in cmds.ls(CHAR_NS + ":*", type="joint") or []}
    if not joints:
        raise ApplyError("角色 FBX 匯入後找不到任何骨架。")
    return joints


def _moves(node, attrs):
    for attr in attrs:
        values = cmds.keyframe(f"{node}.{attr}", q=True, valueChange=True) or []
        if values and max(values) - min(values) > MOVE_EPSILON:
            return True
    return False


def moving_joints(joints):
    """{short name: (rotates, translates)} for the exported joints whose keys change."""
    found = {}
    for name, node in joints.items():
        rotates, translates = _moves(node, ("rx", "ry", "rz")), _moves(node, ("tx", "ty", "tz"))
        if rotates or translates:
            found[name] = (rotates, translates)
    return found


def key_range(joints):
    times = []
    for node in joints.values():
        times += cmds.keyframe(node, q=True, timeChange=True) or []
    if not times:
        raise ApplyError("角色 FBX 沒有動作 key。")
    return min(times), max(times)


# ------------------------------------------------------------------ checks
def _short(node):
    return node.split("|")[-1].split(":")[-1] if node else None


def _max_diff(a, b):
    return max(abs(x - y) for x, y in zip(a, b))


def check_structure(namespace, joints, moving):
    """Same skeleton? Compares, for every moving exported joint, the rig joint's parent name,
    rotate order, jointOrient, rotateAxis and (unless the export moves it) bone offset, and that
    the export's own groups above the skeleton do not move it. Raises on a mismatch.

    The FBX importer does not bring a bind pose for a skeleton-only export, so this checks the
    skeleton's structure, not its bind pose."""
    problems, missing = [], []
    for name, (_, translates) in sorted(moving.items()):
        rig, node = namespace + name, joints[name]
        if not cmds.objExists(rig) or cmds.nodeType(rig) != "joint":
            missing.append(name)
            continue
        parent = _short((cmds.listRelatives(node, parent=True) or [None])[0])
        if parent in joints and parent != _short((cmds.listRelatives(rig, parent=True) or [None])[0]):
            problems.append(f"{name} 的父骨不同")
        if cmds.getAttr(node + ".rotateOrder") != cmds.getAttr(rig + ".rotateOrder"):
            problems.append(f"{name} 的旋轉順序不同")
        for attr, limit in (("jointOrient", STRUCTURE_DEG), ("rotateAxis", STRUCTURE_DEG)):
            if _max_diff(cmds.getAttr(f"{node}.{attr}")[0], cmds.getAttr(f"{rig}.{attr}")[0]) > limit:
                problems.append(f"{name} 的 {attr} 不同")
        if not translates and _max_diff(cmds.getAttr(node + ".translate")[0], cmds.getAttr(rig + ".translate")[0]) > STRUCTURE_CM:
            problems.append(f"{name} 的骨長不同")
    groups = set()
    for node in joints.values():
        parts = (cmds.ls(node, long=True) or [node])[0].split("|")
        for depth in range(2, len(parts)):
            ancestor = "|".join(parts[:depth])
            if cmds.nodeType(ancestor) != "joint":
                groups.add(ancestor)
    for group in sorted(groups):
        matrix = cmds.xform(group, q=True, ws=True, matrix=True)
        if _max_diff(matrix, [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]) > 1e-6:
            problems.append(f"FBX 裡的群組 {_short(group)} 有位移或旋轉")
    if missing:
        problems.insert(0, f"rig 沒有 {len(missing)} 個會動的關節：{', '.join(missing[:6])}")
    if problems:
        raise ApplyError("角色 FBX 的骨架和這個 rig 不同，不能直接套用（請匯出 rig 自己的蒙皮骨架當 FlowHMR 角色）："
                         + "；".join(problems[:6]))
    return {"joints": len(moving), "groups": len(groups)}


def _rotation(matrix):
    return om.MTransformationMatrix(om.MMatrix(matrix)).rotation(asQuaternion=True)


def _angle(a, b):
    d = a * b.inverse()
    # Near a perfect match acos(w) loses precision and may report a false zero.
    sine = math.sqrt(d.x*d.x + d.y*d.y + d.z*d.z)
    return math.degrees(2 * math.atan2(sine, abs(d.w)))


def split_joints(namespace, names):
    """Joints the rig splits into Part joints (Shoulder_L -> ShoulderPart1_L...). ADV spreads
    such a joint's twist (limbs) or bend (spine, neck) over its Part joints, while the export
    keeps the Part joints rigid, so these joints cannot match the export's rotation exactly."""
    found = set()
    for name in names:
        base, sep, side = name.rpartition("_")
        if sep and cmds.objExists(f"{namespace}{base}Part1_{side}"):
            found.add(name)
    return found


def compare(namespace, joints, names, frames):
    """Worst world difference between the rig's joints and the exported joints over ``frames``
    (30 FPS frame numbers): position (cm) over all joints, rotation (deg) separately for the
    joints the rig splits into Part joints and for the rest."""
    deg, cm = {name: 0.0 for name in names}, {name: 0.0 for name in names}
    previous = cmds.currentTime(q=True)
    try:
        for frame in frames:
            # ADV secondary systems can cache stale values in an off-time DG context.
            cmds.currentTime(frame, update=True)
            for name in names:
                a = cmds.getAttr(namespace + name + ".worldMatrix[0]")
                b = cmds.getAttr(joints[name] + ".worldMatrix[0]")
                deg[name] = max(deg[name], _angle(_rotation(a), _rotation(b)))
                cm[name] = max(cm[name], math.sqrt(sum((x - y) ** 2 for x, y in zip(a[12:15], b[12:15]))))
    finally:
        cmds.currentTime(previous, update=True)
    # A joint with Part joints that still matches (the pelvis, say) counts with the exact ones.
    split = sorted(n for n in split_joints(namespace, names) if deg[n] > CHECK_DEG)
    rest = [n for n in names if n not in split]

    def worst(values, group):
        name = max(group, key=values.get) if group else None
        return (round(values[name], 6) if name else 0.0), name

    result = {"frames": len(frames), "split_joints": split}
    result["cm"], result["cm_joint"] = worst(cm, names)
    result["deg"], result["deg_joint"] = worst(deg, rest)
    result["split_deg"], result["split_deg_joint"] = worst(deg, split)
    return result


def describe(check):
    text = (f"關節位置最大差 {check['cm']:.6f} cm（{check['cm_joint']}），"
            f"旋轉最大差 {check['deg']:.6f}°（{check['deg_joint']}）")
    if check["split_joints"]:
        text += (f"；{len(check['split_joints'])} 個有分段關節的骨頭（{', '.join(check['split_joints'][:4])}…）"
                 f"由 rig 自己把扭轉／彎曲分散到 Part 關節，最大差 {check['split_deg']}°")
    return text


# ------------------------------------------------------------------ controls
def control_for(namespace, joint):
    """ADV names an FK control after its joint: FKShoulder_L, FKRoot_M; FKroot_M for a joint
    without a side suffix."""
    for name in (f"FK{joint}", f"FK{joint}_M"):
        if cmds.objExists(namespace + name):
            return namespace + name
    return None


def pairs(namespace, moving):
    """[(joint, control, kind)] and the moving joints no control could be found for.
    RootX_M carries the pelvis (rotation and travel, as ADV's own mocap import does); every
    other moving joint drives its FK control, by rotation, or rotation and translation when the
    export also moves the joint (a root joint above the pelvis)."""
    found, unmapped = [], []
    root = namespace + ROOT_CONTROL
    if PELVIS in moving:
        found.append((PELVIS, root, "parent"))
    for joint, (_, translates) in sorted(moving.items()):
        control = control_for(namespace, joint)
        if control and control != root:
            found.append((joint, control, "parent" if translates else "orient"))
        elif not control:
            unmapped.append(joint)
    return found, unmapped


def ik_pairs(namespace, moving):
    """IK controls that follow the FK result, so switching a limb to IK starts from the same pose:
    [(joint, control, kind)] for the IK hand/foot and toe, and [(pole, start, mid, end)] joints.
    An IK limb bends around one axis, so its twist can differ from the export."""
    ends, poles = [], []
    for limb, start, mid, end, toe in IK_LIMBS:
        for side in ("L", "R"):
            chain = [f"{joint}_{side}" for joint in (start, mid, end)]
            if not all(joint in moving for joint in chain):
                continue
            control, pole = f"{namespace}IK{limb}_{side}", f"{namespace}Pole{limb}_{side}"
            if cmds.objExists(control):
                ends.append((chain[2], control, "parent"))
            if toe and f"{toe}_{side}" in moving and cmds.objExists(f"{namespace}IK{toe}_{side}"):
                ends.append((f"{toe}_{side}", f"{namespace}IK{toe}_{side}", "orient"))
            if cmds.objExists(pole):
                poles.append((pole, *chain))
    return ends, poles


def pole_points(namespace, joints, pole, start, mid, end, frames, precise=False):
    """Pole positions per frame from the exported limb, as generic.pole_locator does for the
    source skeleton: on the side the elbow/knee bends towards, and the rig's own rest direction
    carried by the upper bone while the limb is nearly straight. The rest data comes from the rig
    at the build pose (same skeleton as the export)."""
    rest_offset = generic._pivot(pole) - generic._pos(namespace + mid)
    distance = max(rest_offset.length(), 1e-3)
    rest_start = om.MMatrix(cmds.getAttr(namespace + start + ".worldMatrix[0]"))
    local = rest_offset.normal() * generic._rotation(rest_start).inverse()
    points = []
    for frame in frames:
        m_start = generic._world(joints[start], frame)
        ps = generic._translation(m_start)
        pm = generic._translation(generic._world(joints[mid], frame))
        pe = generic._translation(generic._world(joints[end], frame))
        length = (pm - ps).length() + (pe - pm).length()
        line = pe - ps
        along = ((pm - ps) * line) / (line * line) if line.length() > 1e-6 else 0.0
        bend = pm - (ps + line * along)
        carried = (local * generic._rotation(m_start)).normal()
        # Use the measured plane closer to extension on roll-corrected chains.
        low, span = (.002, .008) if precise else (.03, .07)
        weight = min(1.0, max(0.0, (bend.length() / length - low) / span)) if length > 1e-6 else 0.0
        direction = carried * (1.0 - weight) + (bend.normal() * weight if bend.length() > 1e-6 else carried * weight)
        if direction.length() < 1e-6:
            direction = carried
        point = pm + direction.normal() * distance
        points.append((point.x, point.y, point.z))
    return points


def connect_poles(pole_data, frames, kinds):
    """Keyed locators for the pole controls (point constraints, the pole's pivot on the point).
    ``pole_data`` is [(pole, points)], the points computed while the rig was at the build pose."""
    made, plugs = [], []
    for pole, points in pole_data:
        if pole in kinds:
            continue
        skip = generic._skip(pole, "translate")
        if skip != "none" and len(skip) == 3:
            continue
        locator = cmds.spaceLocator(name=char(f"pole_{_short(pole)}"))[0]
        generic._key_locator(locator, frames, points)
        plugs += generic._channels(pole, "point")
        constraint = cmds.pointConstraint(locator, pole, maintainOffset=False, skip=skip)[0]
        cmds.addAttr(constraint, longName=TAG, attributeType="bool", defaultValue=1, keyable=False)
        made.append(constraint)
        kinds[pole] = "point"
    return made, plugs


def fk_holds(namespace):
    """Every FK/IK switch in the rig set to FK."""
    holds = {}
    for member in cmds.sets(namespace + "ControlSet", q=True) or []:
        if _short(member).startswith("FKIK") and cmds.attributeQuery("FKIKBlend", node=member, exists=True):
            holds[f"{member}.FKIKBlend"] = 0.0
    return holds


def global_plugs(namespace):
    """Available rotation space settings on this ADV rig."""
    plugs = {}
    for region, controls in bake_options.GLOBAL_CONTROLS.items():
        for control in controls:
            plug = f"{namespace}{control}.Global"
            if cmds.objExists(plug):
                plugs[region] = plug
                break
    return plugs


def _global_holds(namespace, settings, log, weights):
    plugs = global_plugs(namespace)
    holds = {}
    for region, value in settings["globals"].items():
        limb = bake_options.GLOBAL_LIMBS.get(region)
        if value is None or weights.get(limb) == 10:
            continue
        plug = plugs.get(region)
        if plug is None:
            name = bake_options.GLOBAL_CONTROLS[region][0]
            log(f"找不到 {namespace}{name}.Global，略過這個 Global 設定。")
            continue
        if generic.rig_driven(plug):
            raise ApplyError(f"{plug} 已鎖定或由 rig 驅動，無法套用所選的 Global 值。")
        holds[plug] = value
    return holds


def _ik_switches(namespace, weights):
    switches = {}
    for region, weight in weights.items():
        if weight == 0:
            continue
        plug = f"{namespace}{bake_options.SWITCH_CONTROLS[region]}.FKIKBlend"
        # rig_driven is False for a missing plug, which would only fail at the setAttr after the bake.
        if not cmds.objExists(plug) or generic.rig_driven(plug):
            raise ApplyError(f"{bake_options.MODE_LABELS[region]}無法切到 IK，請確認 {plug} 存在且可寫入。")
        switches[plug] = weight
    return switches


def connect(namespace, joints, found):
    """Constrain each control to a transform that sits on the rig joint at the build pose, then
    hand that transform to the exported joint. The constraints keep the build-pose offset between
    control and joint, whatever pivots and rotate axes the control has. Returns (constraints,
    {control: kind}, skipped controls, plugs to bake)."""
    made, kinds, skipped, plugs, followers = [], {}, [], [], []
    for joint, control, kind in found:
        if control in kinds:
            continue
        rig_joint = namespace + joint
        skip_t = generic._skip(control, "translate")
        skip_r = generic._skip(control, "rotate")
        locked_r = skip_r != "none" and len(skip_r) == 3
        locked_t = skip_t != "none" and len(skip_t) == 3
        if locked_r and (kind == "orient" or locked_t):
            skipped.append(control)
            continue
        follower = cmds.createNode("transform", name=char(f"follow_{_short(control)}"), skipSelect=True)
        cmds.xform(follower, ws=True, matrix=cmds.getAttr(rig_joint + ".worldMatrix[0]"))
        if kind == "parent":
            plugs += generic._channels(control, "parent")
            constraint = cmds.parentConstraint(follower, control, maintainOffset=True, skipTranslate=skip_t,
                                               skipRotate=skip_r)[0]
        else:
            plugs += generic._channels(control, "orient")
            constraint = cmds.orientConstraint(follower, control, maintainOffset=True, skip=skip_r)[0]
        cmds.addAttr(constraint, longName=TAG, attributeType="bool", defaultValue=1, keyable=False)
        made.append(constraint)
        kinds[control] = kind
        followers.append((follower, joints[joint]))
    for follower, joint in followers:
        cmds.parent(follower, joint)
        for attr, value in (("translate", (0, 0, 0)), ("rotate", (0, 0, 0)), ("scale", (1, 1, 1)), ("shear", (0, 0, 0))):
            cmds.setAttr(f"{follower}.{attr}", *value)
    return made, kinds, skipped, plugs


def _constraints():
    return [c for c in cmds.ls(type="constraint") if cmds.attributeQuery(TAG, node=c, exists=True)]


ARM_TWIST = re.compile(r"(Shoulder|Elbow)(Part\d+)?_[LR]")
LEG_TWIST = re.compile(r"(Hip|Knee)(Part\d+)?_[LR]")
ADV_LIMBS = {"arm": ("Shoulder", "Elbow", "Wrist"), "leg": ("Hip", "Knee", "Ankle")}


def clean_limbs(namespace, frames, log, sides):
    """Keep the selected FK elbows and knees on Z, using the FKX positions."""
    chains = []
    for region in sides:
        limb, side = region.split("_")
        names = ADV_LIMBS[limb]
        label = bake_options.LIMB_LABELS[region]
        controls = tuple(f"{namespace}FK{j}_{side}" for j in names)
        joints = tuple(f"{namespace}FKX{j}_{side}" for j in names)
        if not all(cmds.objExists(n) for n in joints):
            joints = tuple(f"{namespace}{j}_{side}" for j in names)
        problem = hinge.usable(controls) or next((f"找不到 {j}" for j in joints if not cmds.objExists(j)), None)
        if problem:
            log(f"{label}不能改成{hinge.LIMBS[limb][0]}只轉單軸：{problem}")
            continue
        chains.append((label, limb, controls, joints))
    report = hinge.clean_baked(chains, frames, axis="z")  # ADV elbows and knees bend on Z
    if report:
        log(hinge.describe(report))
    return report


def _bake_spine(spine, frames, new_curves):
    """Sample each matched spine pose while the FK source is still driving the rig."""
    plugs = [p for control in spine.controls for p in generic._channels(control, "parent")]
    if not plugs:
        raise ApplyError("脊椎 IK 控制器沒有可烘焙的位移或旋轉通道。")
    samples = {}
    for plug in plugs:
        selection = om.MSelectionList()
        selection.add(plug)
        mplug = selection.getPlug(0)
        curve_type = oma.MFnAnimCurve.kAnimCurveTA if ".rotate" in plug else oma.MFnAnimCurve.kAnimCurveTL
        samples[plug] = (mplug, curve_type, [])
    auto_key = cmds.autoKeyframe(q=True, state=True)
    cmds.autoKeyframe(state=False)
    try:
        for frame in frames:
            cmds.currentTime(frame, edit=True, update=True)
            spine.match()
            for mplug, curve_type, values in samples.values():
                if curve_type == oma.MFnAnimCurve.kAnimCurveTA:
                    values.append(mplug.asMAngle().asRadians())
                else:
                    values.append(mplug.asMDistance().asCentimeters())
    finally:
        cmds.autoKeyframe(state=auto_key)
    times = om.MTimeArray([om.MTime(frame, om.MTime.uiUnit()) for frame in frames])
    for mplug, curve_type, values in samples.values():
        curve = oma.MFnAnimCurve()
        curve.create(mplug, curve_type)
        new_curves.append(curve.name())
        curve.addKeys(times, om.MDoubleArray(values), curve.kTangentLinear, curve.kTangentLinear)
    return plugs


def _delete_curves(curves):
    found = [curve for curve in curves if cmds.objExists(curve)]
    if found:
        cmds.delete(found)


def _check_frames(start, end, count=6):
    if end <= start:
        return [start]
    return sorted({int(round(start + (end - start) * i / (count - 1))) for i in range(count)})


# ------------------------------------------------------------------ apply
class BakeRange(NamedTuple):
    start: int
    end: int
    first: int
    last: float
    policy: str

    def key_time(self, offset):
        # The staged curves are indexed by sample. Only the target plan sets their timing.
        if not offset:
            return self.first
        if offset == self.end - self.start:
            return self.last
        return self.first + (self.last - self.first) * offset / (self.end - self.start)

    @property
    def guards(self):
        frames = []
        if self.policy in ("previous", "both"):
            frames.append(self.first - 1)
        if self.policy in ("next", "both"):
            frames.append(self.last + 1)
        return frames

    def guarded_span(self, bounds):
        frames = [self.first, self.last]
        frames.extend(frame for frame in self.guards if bounds[0] <= frame <= bounds[1])
        return min(frames), max(frames)


def range_plan(rows, fps, automatic=False, source_fps=30.0):
    if not all(math.isfinite(rate) and rate > 0 for rate in (fps, source_fps)):
        raise ApplyError("動捕與 Maya 幀率必須大於零。")
    if not rows:
        raise ApplyError("請至少新增一段動捕範圍。")
    plan = []
    for index, (start, end, first, policy) in enumerate(rows, 1):
        if any(type(value) is not int for value in (start, end, first)) or end < start:
            raise ApplyError(f"第 {index} 段請使用整數幀，結束幀須大於或等於起始幀。")
        if policy not in ("current", "previous", "next", "both"):
            raise ApplyError(f"第 {index} 段的保護方式無效。")
        if automatic and plan:
            previous = plan[-1]
            first = math.ceil(round(previous.last, 8)) + 1
            if previous.policy in ("next", "both"):
                first += 1
            if policy in ("previous", "both"):
                first += 1
        plan.append(BakeRange(start, end, first, first + (end - start) * fps / source_fps, policy))
    return plan


def validate_destination(first, last, bounds, label="目的幀"):
    low, high = bounds
    if first < low or round(last, 8) > high:
        raise ApplyError(f"{label}超出 Maya 播放範圍 {low:g}–{high:g} 幀。請調整目的幀或縮短區段。")


def validate_ranges(plan, bounds=None):
    occupied = []
    for index, segment in enumerate(plan, 1):
        if bounds is not None:
            validate_destination(segment.first, segment.last, bounds, f"第 {index} 段")
        occupied.append((segment.first, segment.last, index, "動畫"))
        occupied.extend((t, t, index, "保護幀") for t in segment.guards)
    # Prefer the full animation overlap over an earlier one-frame boundary warning.
    spans = sorted((s.first, s.last, i) for i, s in enumerate(plan, 1))
    for left, right in zip(spans, spans[1:]):
        if right[0] <= left[1] + 1e-7:
            stop = min(left[1], right[1])
            raise ApplyError(f"範圍 {left[2]:02d}、{right[2]:02d} 於 Maya 第 {right[0]:.10g}–{stop:.10g} 幀重疊。"
                             "請調整目的幀或使用自動連續排列。")
    occupied.sort()
    for left, right in zip(occupied, occupied[1:]):
        if right[0] <= left[1] + 1e-7:
            raise ApplyError(f"第 {left[2]} 段的{left[3]}與第 {right[2]} 段的{right[3]}在 Maya "
                             f"第 {right[0]:.10g} 幀重疊。請調整目的幀或烘焙方式。")


def blocking_plan(points, tangent, bounds=None):
    if not points:
        raise ApplyError("請至少新增一個關鍵姿勢幀點。")
    if tangent not in ("step", "auto", "linear", "spline", "clamped"):
        raise ApplyError("關鍵姿勢的切線類型無效。")
    destinations = set()
    for source, destination in points:
        if type(source) is not int or type(destination) is not int:
            raise ApplyError("關鍵姿勢的來源幀與目的幀必須是整數。")
        if bounds is not None:
            validate_destination(destination, destination, bounds)
        if destination in destinations:
            raise ApplyError(f"Maya 目的幀 {destination} 重複，請調整幀點。")
        destinations.add(destination)
    return sorted(points, key=lambda point: point[1])


def apply(main, fbx=None, target_unit=None, log=print, on_connected=None, on_baked=None, overwrite=False,
          label=None, preview_source=None, z_only=False, z_only_knees=False, bake_settings=None,
          bake_mode="full", source_frame=None, destination_frame=None, staging=False, source_end=None,
          blocking_points=None, blocking_tangent="step", range_rows=None, source_fps=30.0, automatic_ranges=False,
          photo_cards=None, target_layer=None):
    """Bake the exported character motion ``fbx`` onto the ADV rig whose Main control is ``main``.
    The result goes on a new override animation layer. Returns a summary dict; the connection
    check (rig joints vs exported joints with the constraints live, before the bake) is in
    ``check``. ``z_only`` / ``z_only_knees``: the FK elbows / knees keep only their Z bend
    (hinge.clean_baked); hands and feet stay, the Micro controls on those bones are left to the
    rig's own twist. Both sources accept per-region bake_settings from the ADV panel.
    For raw blocking, photo_cards maps additional Maya times to (raw photo source, frame)."""
    started = time.time()
    if bake_mode not in ("full", "single", "range", "blocking"):
        raise ApplyError("無效的烘培模式。")
    sample = bake_mode != "full"
    cards = None
    if photo_cards is not None and not isinstance(photo_cards, dict):
        raise ApplyError("圖片卡需要以 Maya 目的幀對應動捕資料。")
    if photo_cards:
        if bake_mode != "blocking" or preview_source is None:
            raise ApplyError("圖片卡僅支援原始動作的關鍵幀模式。")
        if any(not isinstance(v, (list, tuple)) or len(v) != 2 for v in photo_cards.values()):
            raise ApplyError("圖片卡需要指定動捕資料和幀號。")
        blocking_points = list(blocking_points or []) + [(0, dest) for dest in photo_cards]
    if range_rows is not None:
        if bake_mode != "range" or not staging:
            raise ApplyError("多段範圍需要指定 Maya 目的動畫層。")
        plan = range_plan(range_rows, timing_mod.scene_fps(), automatic_ranges, source_fps)
        validate_ranges(plan, timing_mod.playback_bounds())
        source_frame = min(segment.start for segment in plan)
        source_end = max(segment.end for segment in plan)
    elif bake_mode == "blocking":
        if not staging:
            raise ApplyError("套用關鍵姿勢前，請指定 Maya 目的動畫層。")
        blocking_points = blocking_plan(blocking_points, blocking_tangent, timing_mod.playback_bounds())
        if photo_cards:
            from .photo_cards import PhotoCards
            cards = PhotoCards(preview_source, blocking_points, photo_cards)
            blocking_points = [(i, dest) for i, (_, dest) in enumerate(blocking_points)]
        sources = [source for source, _ in blocking_points]
        source_frame, source_end = min(sources), max(sources)
    elif sample:
        if not isinstance(source_frame, int):
            raise ApplyError("請指定整數動捕來源幀。")
        if bake_mode == "single":
            source_end = source_frame
        if not isinstance(source_end, int) or source_end < source_frame:
            raise ApplyError("來源結束幀必須大於或等於起始幀。")
        if destination_frame is None:
            destination_frame = cmds.currentTime(q=True)
        if not math.isfinite(destination_frame) or abs(destination_frame - round(destination_frame)) > 1e-5:
            raise ApplyError("請把 Maya 時間軸移到整數幀。")
        destination_frame = round(destination_frame)
    rig = adv.inspect_rig(main, overwrite=overwrite, target_layer=target_layer)
    if rig["issues"]:
        raise ApplyError(" ".join(rig["issues"]))
    namespace = rig["namespace"]
    raw = preview_source is not None
    if raw and cmds.upAxis(q=True, axis=True) != "y":
        raise ApplyError("原始動作模式需要 Y 軸朝上的場景。")
    if cards and cmds.currentUnit(q=True, linear=True) != "cm":
        raise ApplyError("混合圖片姿勢需要以公分為單位的場景。")
    if raw and (cmds.namespace(exists=CHAR_NS) or _constraints()):
        raise ApplyError(f"場景已有 {CHAR_NS} 節點或舊的角色約束，無法建立這次的暫存目標。")
    if not label:
        label = "SMPL-H" if raw else Path(fbx).stem.replace("_retarget_fbx_skeleton", "").replace("_retarget_fbx_skin", "")
    try:
        settings = bake_options.normalized_settings(bake_settings, z_only=z_only,
                                                   z_only_knees=z_only_knees)
    except ValueError as error:
        raise ApplyError(str(error)) from error
    weights = {region: 10.0 if mode == "ik" else 0.0 for region, mode in settings["modes"].items()}
    weights.update(settings.get("blends", {}))
    output = settings.get("output")
    if output:
        for region, control in bake_options.SWITCH_CONTROLS.items():
            if not bake_options.selected_control(control, output["regions"]):
                weights[region] = 0
    hinged = [region for region, on in settings["z_only"].items() if on and weights[region] < 10]
    extra_weights, biases, twist_groups, rolls = {}, {}, {}, {}
    fit_full = bake_mode == "full" and any(weights.values())
    fit_poses = raw and (fit_full or bake_mode in ("blocking", "single")) and cmds.currentUnit(q=True, angle=True) == "deg"
    fit_weights = weights.copy()
    if output:
        for region in fit_weights:
            parts = bake_options.IK_GROUPS.get("ik" + region, ("spine",))
            for part in parts:
                profile = output.get("part_channels", {}).get(part, output)
                if part not in output["regions"] or not set(bake_options.DEFAULT_CHANNELS) <= set(profile["channels"]):
                    fit_weights[region] = 0
    switches = fk_holds(namespace)
    globals_to_bake = _global_holds(namespace, settings, log, weights)
    ik_switches = _ik_switches(namespace, weights)
    switches.update(dict.fromkeys(ik_switches, 0.0))
    spine = None
    spine_offsets = {}
    # A previous pose fit on the selected layer also affects a new FK bake.
    # Reset only explicitly marked channels, respecting the active output regions.
    previous_fit = layers.pose_bases(namespace)
    if output:
        for plug in list(previous_fit):
            node = plug.split(".")[0]
            if cmds.nodeType(node) in ("pointConstraint", "orientConstraint"):
                attribute = "constraintTranslateX" if cmds.nodeType(node) == "pointConstraint" else "constraintRotateX"
                consumers = cmds.listConnections(node + "." + attribute, s=False, d=True, type="joint") or []
                node = consumers[0] if len(consumers) == 1 else ""
            part = bake_options.control_part(node) if node else None
            profile = output.get("part_channels", {}).get(part, output)
            axis = "translate" if cmds.nodeType(plug.split(".")[0]) == "pointConstraint" else "rotate"
            if part not in output["regions"] or not all(axis + a in profile["channels"] for a in "XYZ"):
                del previous_fit[plug]
    if raw:
        from .raw import limb_twist_holds, neck_twist_weights, spine_holds, targets
        twist_groups = limb_twist_holds(namespace, settings, fit_weights if fit_poses else None)
        if fit_poses:
            from . import pose_fit
            rolls = pose_fit.roll_channels(namespace, fit_weights, twist_groups, settings, previous_fit, log)
        extra_weights = neck_twist_weights(namespace)
        biases = spine_holds(namespace)
    if weights["spine"] > 0:
        from .spine_ik import SpineIK
        spine = SpineIK(namespace)
        if fit_poses and fit_weights["spine"]:
            spine_offsets = pose_fit.spine_channels(namespace, spine, previous_fit)
    # Some ADV versions expose bias in the Channel Box but mark it non-keyable.
    recorded = adv.controlset_plugs(namespace) + list(extra_weights.values()) + list(biases) + list(switches)
    recorded.extend(globals_to_bake)
    recorded.extend(previous_fit)
    twist_checks = []
    recorded.extend(plug for group in twist_groups.values() for plug in group)
    recorded.extend(plug for plug, _ in rolls.values())
    recorded.extend(plug for group in spine_offsets.values() for plug in group)
    if spine:
        recorded.extend(p for control in spine.controls for p in generic._plugs(control, "parent"))
    prior, prior_animated = layers.underneath(namespace, recorded, layers.sample_times())
    channels = layers.Channels(recorded + list(prior), label=label)
    timing = timing_mod.Timing()
    target = target_unit or timing.unit
    previous_range = layers.range_seconds()
    curves_before = set(cmds.ls(type="animCurve"))
    spine_curves = []
    layer = None
    source_name = "原始動作預覽" if raw else "角色 FBX"
    log(f"{source_name}：{label} → {main}")
    if channels.animated:
        log(f"{len(channels.animated)} 個控制器已有動畫：烘焙時先拆下，烘焙後放回動畫層下方。")
    try:
        channels.free()
        timing.prepare(import_fbx=not raw)
        if raw:
            start, end = 0, (len(cards.rows) if cards else preview_source["meta"]["frames"]) - 1
            cmds.namespace(add=CHAR_NS)
        else:
            joints = import_character(fbx)
            timing.imported()
            moving = moving_joints(joints)
            start, end = key_range({name: joints[name] for name in moving} or joints)
        if sample:
            if range_rows is not None:
                for index, segment in enumerate(plan, 1):
                    if segment.start < start - 1e-4 or segment.end > end + 1e-4:
                        raise ApplyError(f"第 {index} 段來源超出動捕範圍 {start:g}–{end:g}（{source_fps:g} fps）。")
            if source_frame < start - 1e-4 or source_end > end + 1e-4:
                raise ApplyError(f"來源幀必須在動捕範圍 {start:g}–{end:g} 之內（{source_fps:g} fps）。")
            start, end = source_frame, source_end
        # Sampling uses explicit source times, which can be far beyond the destination.
        if range_rows is None and bake_mode != "blocking":
            cmds.playbackOptions(minTime=start, maxTime=end, animationStartTime=start, animationEndTime=end)
        cmds.currentTime(start, edit=True)
        reset = adv.go_to_build_pose(main, namespace)
        if reset:
            log(f"ADV 的 build pose 沒有記錄 {len(reset)} 個控制器，已一併歸零：{', '.join(reset[:6])}")
        # Earlier FlowHMR layers' settings first; this apply's own holds below override them.
        layers.put(prior)
        layers.put(previous_fit)
        for group in spine_offsets.values():
            for plug in group:
                cmds.setAttr(plug, 0.)
        for line in layers.describe_underneath(prior, prior_animated):
            log(line)
        holds = switches.copy()
        correctives = []
        holds.update(biases)
        for plug, value in holds.items():
            if generic._settable(plug):
                cmds.setAttr(plug, value)
        # Queries at the current frame can return the value cached before the build pose.
        cmds.currentTime(start, edit=True, update=True)
        if raw:
            joints, moving, correctives = targets(namespace, preview_source, log, twist_groups, cards)
            for bone, group in twist_groups.items():
                names = [_short(p.split(".")[0]) for p in group]
                if bone not in moving or not all(n in joints for n in names):
                    continue
                for plug, value in group.items():
                    cmds.setAttr(plug, value)
                holds.update(group)
                twist_checks.extend(names)
            for name, plug in extra_weights.items():
                if name in joints:
                    cmds.setAttr(plug, 0)
                    holds[plug] = 0
            structure = {"joints": len(joints)}
        else:
            # A locally stationary joint still moves in world space when its parent moves.
            # Bake the full selected chain so IK targets and FK hinge compensation have keys.
            required = {_short(plug.split(".")[0])[2:] for plug in globals_to_bake}
            for limb, start_joint, middle, end_joint, toe in IK_LIMBS:
                for side in ("L", "R"):
                    region = f"{limb.lower()}_{side}"
                    ik = weights[region] > 0
                    if ik or region in hinged:
                        required.update(f"{name}_{side}" for name in (start_joint, middle, end_joint))
                        if ik and toe:
                            required.add(f"{toe}_{side}")
            for name in required.intersection(joints):
                moving.setdefault(name, (False, False))
            structure = check_structure(namespace, joints, moving)
        # The preview target uses the bind skeleton. The bake uses the selected FK rotation spaces.
        for plug, value in globals_to_bake.items():
            cmds.setAttr(plug, value)
        holds.update(globals_to_bake)
        if globals_to_bake:
            cmds.currentTime(start, edit=True, update=True)
        found, unmapped = pairs(namespace, moving)
        # Micro controls on the rewritten bones would put the preview's twist back.
        for region in hinged:
            limb, side = region.split("_")
            pattern = ARM_TWIST if limb == "arm" else LEG_TWIST
            correctives = [c for c in correctives if not (c[0].endswith("_" + side) and pattern.fullmatch(c[0]))]
        found.extend(correctives)
        if not any(control == namespace + ROOT_CONTROL for _, control, _ in found):
            raise ApplyError(f"找不到 {ROOT_CONTROL}，或角色 FBX 的 {PELVIS} 沒有動作。")
        ik_ends, poles = ik_pairs(namespace, moving)
        frames = list(range(int(round(start)), int(round(end)) + 1))
        # The temporary curves are dense, but only selected blocking poses are fitted and committed.
        checks = sorted(set(sources)) if bake_mode == "blocking" else _check_frames(start, end)
        # The pole rest data is read from the rig, so before anything is constrained.
        pole_data = [(pole, pole_points(namespace, joints, pole, a, b, c, frames,
                                        precise=fit_poses and (fit_full or b.startswith("Knee_")) and b in rolls))
                     for pole, a, b, c in poles]
        constraints, kinds, skipped, plugs = connect(namespace, joints, found + ik_ends)
        if cards:
            cards.place(namespace, joints, pole_data, log)
        pole_constraints, pole_plugs = connect_poles(pole_data, frames, kinds)
        constraints += pole_constraints
        plugs += pole_plugs
        for region in bake_options.LIMB_LABELS:
            if weights[region] > 0:
                limb, side = region.split("_")
                end_control, pole = f"{namespace}IK{limb.title()}_{side}", f"{namespace}Pole{limb.title()}_{side}"
                if not all(f"{control}.translate{axis}" in plugs for control in (end_control, pole) for axis in "XYZ"):
                    raise ApplyError(f"{bake_options.LIMB_LABELS[region]}缺少可烘焙的 IK 末端或 Pole Vector 位移通道。")
        if spine:
            spine.validate()  # a locked spine IK channel should stop the apply before the bake, not after it
        ik_count =sum(1 for _, control, _ in ik_ends if control in kinds) + len(pole_constraints)
        cmds.currentTime(start, edit=True, update=True)
        driven = sorted({joint for joint, control, _ in found if control in kinds}.union(twist_checks))
        check = compare(namespace, joints, driven, checks)
        log(f"已接上 {len(constraints)} 個控制器（IK 控制器 {ik_count} 個跟著 FK 擺好）。接上後和{source_name}比：{describe(check)}")
        if check["deg"] > CHECK_DEG:
            log(f"注意：沒有分段關節的骨頭也差了 {check['deg']}°，rig 的控制器和關節關係可能和預期不同。")
        if unmapped:
            log(f"{len(unmapped)} 個會動的關節找不到 FK 控制器，沒有套用：{', '.join(unmapped)}")
        if skipped:
            log(f"略過 {len(skipped)} 個全部鎖住的控制器：{', '.join(_short(c) for c in skipped)}")
        if on_connected:
            on_connected(namespace)
        if not plugs:
            raise ApplyError("沒有可以烘焙的控制器通道。")

        bake_started = time.time()
        cmds.refresh(suspend=True)
        try:
            cmds.bakeResults(plugs, simulation=True, time=(start, end), sampleBy=1, disableImplicitControl=True,
                             preserveOutsideKeys=False, sparseAnimCurveBake=False,
                             removeBakedAttributeFromLayer=False, bakeOnOverrideLayer=False,
                             controlPoints=False, shape=False)
        finally:
            cmds.refresh(suspend=False)
        cmds.delete(_constraints())
        hinge_report = None
        if hinged:
            hinge_report = clean_limbs(namespace, frames, log, hinged)
        if spine:
            spine_plugs = _bake_spine(spine, frames, spine_curves)
            plugs += spine_plugs
            kinds.update({p.rsplit(".", 1)[0]: "parent" for p in spine_plugs})
        for plug, value in ik_switches.items():
            cmds.setAttr(plug, value)
        holds.update(ik_switches)
        fitted = []
        pose_bases = previous_fit.copy()
        if fit_poses and (rolls or (spine and fit_weights["spine"])):
            bases = {p: cmds.getAttr(p) for p, _ in rolls.values()}
            bases.update({p: 0. for group in spine_offsets.values() for p in group})
            fitted = pose_fit.refine(namespace, joints, spine if fit_weights["spine"] else None,
                                     spine_offsets, rolls, frames, frames if fit_full else checks, spine_curves, plugs, log)
            pose_bases.update({p: bases[p] for p in fitted})
            plugs += fitted
        holds.update({p: value for p, value in previous_fit.items() if p not in fitted})
        cmds.currentTime(start, edit=True, update=True)
        baked = compare(namespace, joints, driven, checks)
        log(f"烘焙後：{describe(baked)}")
        if on_baked:
            on_baked(namespace)
        curves = sorted({c for control in kinds for c in cmds.listConnections(control, s=True, d=False, type="animCurveTA") or []})
        flips = count_flips(curves)
        if curves:
            cmds.filterCurve(curves, filter="euler")
        log(f"烘焙完成（{time.time() - bake_started:.1f} 秒），修正 {flips} 條 euler 翻轉曲線")
        info = {"namespace": namespace, "mode": "raw" if raw else "character", "rig": main, "label": label, "created": time.time(),
                "range_seconds": previous_range}
        if bake_settings is not None or sample:
            info["bake_settings"] = settings
        if sample:
            info["bake_mode"] = bake_mode
            info.pop("range_seconds")
        name = layers.layer_name(namespace, label if not sample else f"{label}_{bake_mode}")
        include = None
        sample_plugs = set()
        if output:
            regions = output["regions"]
            attributes = set(output["channels"] + output["custom"])
            part_attributes = {
                part: set(profile["channels"] + profile["custom"])
                for part, profile in output.get("part_channels", {}).items()
            }
            required = {layers.resolve(p) for p in holds}

            def control_attributes(control):
                return part_attributes.get(bake_options.control_part(control), attributes)

            def include(plug):
                if plug in pose_bases:
                    return True
                control, attr = plug.rsplit(".", 1)
                return bake_options.selected_control(control, regions) and (
                    attr in control_attributes(control) or plug in required
                )

            default_axes = set(bake_options.DEFAULT_CHANNELS)
            extra = set().union(*(part_attributes.get(part, attributes) for part in regions)) - default_axes
            matched = set()
            for control in cmds.sets(namespace + "ControlSet", q=True) or []:
                if not bake_options.selected_control(control, regions):
                    continue
                for attr in control_attributes(control) - default_axes:
                    plug = f"{control}.{attr}"
                    if (cmds.objExists(plug) and layers._layerable(plug)
                            and cmds.getAttr(plug, type=True) in ("bool", "enum", "long", "short", "byte", "float",
                                                                 "double", "doubleAngle", "doubleLinear")):
                        sample_plugs.add(layers.resolve(plug))
                        matched.add(attr)
            if extra - matched:
                raise ApplyError("所選部位沒有可烘焙的屬性：" + "、".join(sorted(extra - matched)))
            log(f"進階烘焙：已依通道設定篩選 {len(regions)} 個部位。")
        layer, layer_curves, unheld = layers.to_layer(channels, plugs, holds, name, info, start, staging=staging,
                                                     include=include, sample_plugs=sample_plugs, frames=frames)
        if set(unheld).intersection(globals_to_bake.keys() | ik_switches.keys()):
            raise ApplyError("無法把所選的 IK 或 Global 設定保存在本次動畫層。")
        if set(unheld).intersection([*extra_weights.values(), *biases]):
            raise ApplyError("無法把分段彎曲與扭轉的設定保存在本次動畫層。")
        if raw:
            baked = compare(namespace, joints, driven, checks)
            log(f"動畫層和原始動作預覽比：{describe(baked)}")
        remove_character()
        modes = "、".join(
            f"{name} 混合 {weights[region]:g}" if settings["modes"][region] == "blend"
            else f"{name} {settings['modes'][region].upper()}"
            for region, name in bake_options.MODE_LABELS.items()
        )
        if not sample and not staging:
            log(f"已放進動畫層 {layer}（{len(layer_curves)} 條曲線）。{modes}。把這個動畫層靜音或刪除，就回到原本的動畫。")
        if unheld:
            log(f"{len(unheld)} 個屬性無法放進動畫層，已直接設成套用時的值：{', '.join(_short(p) for p in unheld[:6])}")
        if bake_mode == "blocking" or range_rows is not None:
            # Restore the scene clock without shifting the temporary source keys.
            timing.abort()
        elif sample:
            timing.abort()  # Restore the original scene rate, range and playback settings.
            if start == end:
                layers.place_single_frame(layer, destination_frame)
            else:
                first = layers.key_report(layer_curves)["first"]
                if first is None:
                    raise ApplyError("範圍內沒有可寫入的動捕 Key。")
                # Include single-key holds for IK/FK, Global and the build pose.
                all_curves = cmds.animLayer(layer, q=True, animCurves=True)
                cmds.keyframe(all_curves, edit=True, animation="objects", relative=True,
                              timeChange=destination_frame - first)
                if not staging:
                    last = layers.key_report(layer_curves)["last"]
                    cmds.animLayer(layer, edit=True, passthrough=True)
                    for t, weight in ((destination_frame - 1, 0), (destination_frame, 1), (last + 1, 0)):
                        cmds.setKeyframe(layer, attribute="weight", time=t, value=weight, outTangentType="step")
            cmds.currentTime(destination_frame, edit=True)
            log(f"動捕 {start:g}–{end:g} 幀 → Maya 第 {destination_frame} 幀開始。{modes}。")
        else:
            timing.finish(target)
            cmds.currentTime(0, edit=True)
        keys = layers.key_report(layer_curves)
        if not staging and keys["first"] < keys["last"]:
            for plug in cmds.animLayer(layer, q=True, attribute=True) or []:
                if layers.is_reducible_bake_axis(plug):
                    curve = cmds.animLayer(layer, q=True, findCurveForPlug=plug)
                    if curve:
                        layers.trim_static_bake_axis(curve, keys["first"], keys["last"])
            keys = layers.key_report(layer_curves)
        cmds.select(clear=True)
        result = {"main": main, "namespace": namespace, "layer": layer, "structure": structure, "check": check, "baked_check": baked,
                "z_only": hinge_report,
                "driven_controls": len(kinds), "unmapped_joints": unmapped, "skipped_controls": [_short(c) for c in skipped],
                "fk_switches": len(switches), "bake_range_30fps": (start, end), "euler_flips_fixed": flips, "keys": keys,
                "time_unit": cmds.currentUnit(q=True, time=True), "fps": timing_mod.scene_fps(),
                "seconds": round(time.time() - started, 2)}
        if bake_mode == "blocking":
            result["blocking_points"] = blocking_points
            result["blocking_tangent"] = blocking_tangent
            if cards:
                result["photo_placement"] = cards.report
        if range_rows is not None:
            result["ranges"] = plan
        if pose_bases:
            result["pose_bases"] = pose_bases
        return result
    except Exception as error:
        if not isinstance(error, ApplyError):
            traceback.print_exc()
        problems = []
        for step in (lambda: cmds.delete(_constraints()) if _constraints() else None, remove_character,
                     lambda: layers.remove_layer(layer, restore_range=False) if layer and cmds.objExists(layer) else None,
                     lambda: _delete_curves(spine_curves),
                     lambda: adv._remove_new_keys(namespace, curves_before), channels.restore, timing.abort):
            try:
                step()
            except Exception as cleanup_error:
                problems.append(str(cleanup_error))
        log(f"{source_name}套用失敗，已清理：{error}" + (f"（清理問題：{'；'.join(problems)}）" if problems else ""))
        if isinstance(error, ApplyError):
            raise
        raise ApplyError(str(error)) from error
    finally:
        cmds.flushUndo()
