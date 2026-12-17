"""Combine precomputed FlowHMR photo poses with video keys for a raw ADV blocking bake."""
import json
import math
from array import array
from heapq import nsmallest

import maya.api.OpenMaya as om
import maya.cmds as cmds

from . import card_support, raw
from .adv import ApplyError


def _heading(pose):
    axis = pose["Hip_R"][0] - pose["Hip_L"][0]
    if math.hypot(axis.x, axis.z) < .01:
        raise ApplyError("左右髖部重疊，無法判斷圖片朝向。")
    return math.atan2(-axis.z, axis.x)


def _turn(angle):
    return math.atan2(math.sin(angle), math.cos(angle))


def _align(pose, previous, following, fraction):
    a, b = previous["Root_M"][0], following["Root_M"][0]
    center = pose["Root_M"][0]
    anchor = a + (b - a) * fraction
    anchor.y = center.y
    angle = _heading(previous) + fraction * _turn(_heading(following) - _heading(previous))
    turn = om.MQuaternion(_turn(angle - _heading(pose)), om.MVector(0, 1, 0))
    return {n: ((v - center).rotateBy(turn) + anchor, q * turn) for n, (v, q) in pose.items()}


def _vertices(namespace):
    ids = {}
    for side in "LR":
        feet = cmds.ls(namespace + "Ankle_" + side, type="joint", long=True) or []
        if len(feet) != 1:
            continue
        feet.extend(cmds.listRelatives(feet[0], allDescendents=True, type="joint", fullPath=True) or [])
        for _, _, meshes in raw.foot_vertices(feet):
            for path, indices in meshes.items():
                ids.setdefault(path, {}).setdefault(side, set()).update(indices)
    return ids


def _soles(ids):
    """Keep a small patch per side so we can compare identical vertices, even on a rolling foot."""
    patches = {}
    for path, sides in ids.items():
        selection = om.MSelectionList()
        selection.add(path)
        points = om.MFnMesh(selection.getDagPath(0)).getPoints(om.MSpace.kWorld)
        for side, indices in sides.items():
            patch = patches.setdefault(side, {})
            for i in nsmallest(48, indices, key=lambda idx: points[idx].y):
                # MPointArray elements are borrowed. The array dies before the next frame.
                patch[path, i] = om.MPoint(points[i])
    return patches


def _supports(indices, patches, contacts, heights, shifts):
    frames = [{} for _ in indices]
    for side in "LR":
        common = set.intersection(*(set(patches[i].get(side, {})) for i in indices))
        if not common:
            continue
        # Use the most consistently low vertex. Mesh names and IDs are rig-specific.
        vertex = min(common, key=lambda v: (sum(patches[i][side][v].y for i in indices), v))
        for frame, i in zip(frames, indices):
            point = patches[i][side][vertex]
            frame[side] = ((point.x, point.z), heights[i][side] + shifts[i].y,
                           card_support.confidence(contacts[i][side]))
    return frames


def _lift_leg(hip, knee, ankle, lift):
    """Raise the ankle without changing segment lengths or reversing the knee."""
    raised = ankle + om.MVector(0, lift, 0)
    axis = raised - hip
    length = axis.length()
    if length < 1e-5:
        return None
    axis.normalize()
    a, b = (knee - hip).length(), (ankle - knee).length()
    along = (a*a - b*b + length*length) / (2 * length)
    bend = knee - hip - axis * ((knee - hip) * axis)
    if bend.length() < .002 * (a + b) or abs(along) >= a:
        return None
    middle = hip + axis * along + bend.normal() * math.sqrt(a*a - along*along)
    upper = (knee - hip).rotateTo(middle - hip)
    lower = (ankle - knee).rotateTo(raised - middle)
    if min(abs(upper.w), abs(lower.w)) < math.cos(math.radians(6)):
        return None  # 12 degree limit on either segment
    return upper, lower, middle, raised, bend.normal()


def _clear_swing(joints, frame, side, patch, ids, pole_data, log, dest):
    """Turn the airborne shoe, then bend its leg only if the heel still clips."""
    from .pose_fit import _pose
    suffix = "_" + side
    chain = ("Hip", "Knee", "Ankle", "Toes")
    if not all(n + suffix in joints for n in chain):
        return patch
    nodes = {n[:-2]: node for n, node in joints.items()
             if n.endswith(suffix) and (n[:-2] in chain or n.startswith(("HipPart", "KneePart")))}
    base = {n: _pose(node) for n, node in nodes.items()}
    refs = {n: om.MEulerRotation(*(math.radians(v) for v in cmds.getAttr(node + ".rotate")[0]))
            for n, node in nodes.items()}
    hip, knee, ankle = [base[n][0] for n in chain[:3]]
    lowest = min(patch[side].values(), key=lambda p: p.y)
    axis = (om.MVector(lowest.x, lowest.y, lowest.z) - ankle) ^ om.MVector(0, 1, 0)
    angle = min(math.radians(10), (-lowest.y + .02) / axis.length()) if axis.length() > .001 else 0.
    foot = om.MQuaternion(angle, axis.normal()) if angle else om.MQuaternion()

    def write(name, point, rotation):
        e = rotation.asEulerRotation().closestSolution(refs[name])
        for attr, values in (("translate", point), ("rotate", map(math.degrees, e))):
            for a, value in zip("XYZ", values):
                cmds.keyframe(nodes[name], attribute=attr + a, time=(frame, frame), animation="objects",
                              edit=True, absolute=True, valueChange=value)

    lift = 0.
    for _ in range(3):
        leg = _lift_leg(hip, knee, ankle, lift) if lift else None
        if lift and not leg:
            break
        for n, (v, q) in base.items():
            if n in ("Ankle", "Toes"):
                write(n, (leg[3] if leg else ankle) + (v - ankle).rotateBy(foot), q * foot)
            elif leg:
                turn, old, new = (leg[0], hip, hip) if n.startswith("Hip") else (leg[1], knee, leg[2])
                write(n, new + (v - old).rotateBy(turn), q * turn)
        cmds.currentTime(frame, update=True)
        measured = _soles(ids)
        depth = -min(p.y for p in measured[side].values())
        if -.15 <= depth <= .001:
            if leg:
                for pole, points in pole_data:
                    if pole.endswith("PoleLeg" + suffix):
                        distance = (om.MVector(*points[frame]) - knee).length()
                        points[frame] = tuple(leg[2] + leg[4] * distance)
            log(f"Maya 第 {dest} 幀，懸空腳 {side} 腳踝調整 {math.degrees(angle):.2f}°、抬高 {lift:.2f} cm。")
            return measured
        if not lift and angle and (depth < 0 or depth >= -lowest.y):
            # A low heel can make a toe pivot worse. Try a pure lift instead.
            angle, foot = 0., om.MQuaternion()
            depth = -lowest.y
        if depth < 0 or lift + depth > .05 * (hip - ankle).length():
            break
        lift += depth + .02
    for n, pose in base.items():
        write(n, *pose)
    cmds.currentTime(frame, update=True)
    log(f"Maya 第 {dest} 幀，懸空腳 {side} 超過校正範圍，保留原姿勢。")
    return patch


def _validate_source(source):
    """Check a complete SMPL-H stream once per source, before touching the rig."""
    meta = source.get("meta") if isinstance(source, dict) else None
    if not isinstance(meta, dict):
        raise ValueError("缺少動捕描述資料。")
    count = meta.get("frames")
    if type(count) is not int or count <= 0:
        raise ValueError("動捕總幀數必須為正整數。")
    soles = meta.get("hasSoles", False)
    if type(soles) is not bool:
        raise ValueError("足底資料標記無效。")
    data = source.get("data")
    if not isinstance(data, (bytes, bytearray)):
        raise ValueError("缺少動捕二進位資料。")
    size = 4 * (156 + count * (156 + 208 + 4 + (4 if soles else 0)))
    if len(data) != size:
        raise ValueError("動捕資料長度與幀數不符，請重新計算。")
    for key in ("floor", "restFloor", "vrmNeckPitch"):
        value = meta.get(key, 0)
        if type(value) not in (int, float) or not math.isfinite(value * 100.):
            raise ValueError("動捕高度或角度無效。")
    parents = meta.get("parents")
    if "parents" in meta:
        if (not isinstance(parents, (list, tuple)) or len(parents) != 52
                or parents[0] != -1 or type(parents[0]) is not int
                or any(type(p) is not int or not 0 <= p < i for i, p in enumerate(parents[1:], 1))):
            raise ValueError("SMPL-H 骨架階層無效。")
    try:
        json.dumps(meta, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as error:
        raise ValueError("動捕描述資料格式無效。") from error
    if not all(map(math.isfinite, memoryview(data).cast("f"))):
        raise ValueError("動捕資料含有無效數值。")


class PhotoCards:
    """One compact source frame per destination, including repeated video poses."""

    def __init__(self, video, points, photos):
        self.video = video
        self.rows = []
        self.anchors = {}
        self.contacts = []
        self.report = []
        fixed = []
        checked = set()
        for i, (frame, dest) in enumerate(points):
            if dest in photos:
                source, frame = photos[dest]
            else:
                source = video
                fixed.append(i)
            try:
                if id(source) not in checked:
                    _validate_source(source)
                    checked.add(id(source))
                if type(frame) is not int or not 0 <= frame < source["meta"]["frames"]:
                    raise ValueError("動捕來源幀無效或超出範圍。")
                self.contacts.append(card_support.contacts(source, frame))
            except (ValueError, OverflowError) as error:
                raise ApplyError(f"Maya 第 {dest} 幀的動捕來源無效。{error}") from error
            self.rows.append((source, frame, dest))
        if not fixed:
            raise ApplyError("混合圖片姿勢至少需要一張影片卡作為位置基準。")
        for i, (_, _, dest) in enumerate(self.rows):
            if dest in photos:
                left = max((j for j in fixed if j < i), default=None)
                right = min((j for j in fixed if j > i), default=None)
                self.anchors[i] = [j for j in (left, right) if j is not None]

    def solve(self, solve, skeleton, helpers):
        # Reuse the video's bind model, offsets and runtime for every photo.
        tracks, stream = solve(self.video, skeleton, helpers)
        if not {"Root_M", "Hip_L", "Hip_R"} <= {r["name"] for r in tracks["records"]}:
            raise ApplyError("混合圖片姿勢需要骨盆和左右髖部關節。")
        streams = {id(self.video): stream}
        poses = []
        for i, (source, frame, _) in enumerate(self.rows):
            if id(source) not in streams:
                bound = dict(self.video, meta=source["meta"], data=source["data"])
                other, values = solve(bound, skeleton, helpers)
                if other != tracks:
                    raise ApplyError("圖片與影片的重定向骨架不同。")
                streams[id(source)] = values
            data = streams[id(source)]
            pose = {}
            # Preserve every video target in its original world space.
            floor = source["meta"].get("floor", 0) * 100 if i in self.anchors else 0.
            for j, record in enumerate(tracks["records"]):
                at = 7 * (j * source["meta"]["frames"] + frame)
                v = om.MVector(*data[at:at+3])
                v.y -= floor
                pose[record["name"]] = (v, om.MQuaternion(*data[at+3:at+7]).normal())
            poses.append(pose)
        for i, anchors in self.anchors.items():
            a, b = anchors[0], anchors[-1]
            t = (self.rows[i][2] - self.rows[a][2]) / (self.rows[b][2] - self.rows[a][2]) if b != a else 0
            poses[i] = _align(poses[i], poses[a], poses[b], t)
        return tracks, array("f", (x for record in tracks["records"] for pose in poses
                                   for value in pose[record["name"]] for x in value))

    def place(self, namespace, joints, pole_data, log):
        """Measure FK skin with constraints live. Translate only temporary world targets and poles."""
        ids = _vertices(namespace)
        if not ids:
            log("找不到可見足部蒙皮，僅套用來源地面高度及圖片朝向。")
            return
        patches, heights, shifts = [], [], []
        cmds.currentTime(0, update=True)
        leg = [namespace + n + "_L" for n in ("Hip", "Knee", "Ankle")]
        if not all(cmds.objExists(n) for n in leg):
            log("找不到完整的腿部骨鏈，略過足底微調。")
            return
        hip, knee, ankle = [om.MVector(*cmds.getAttr(n + ".worldMatrix[0]")[12:15]) for n in leg]
        length = (hip - knee).length() + (knee - ankle).length()
        for i, contact in enumerate(self.contacts):
            cmds.currentTime(i, update=True)
            patch = _soles(ids)
            for side, other in (("L", "R"), ("R", "L")):
                if (i in self.anchors and patch.get(side) and patch.get(other) and max(contact[side]) < .25
                        and card_support.confidence(contact[other]) >= .75
                        and abs(min(p.y for p in patch[other].values())) < .005 * length
                        and -.08 * length < min(p.y for p in patch[side].values()) < -.002 * length
                        and cmds.currentUnit(q=True, angle=True) == "deg"):
                    patch = _clear_swing(joints, i, side, patch, ids, pole_data, log, self.rows[i][2])
            patches.append(patch)
            heights.append({s: min(p.y for p in patch.values()) for s, patch in patches[-1].items() if patch})
            if not heights[-1]:
                log("找不到鞋底接觸點，略過足底微調。")
                return
            if i in self.anchors:
                shifts.append(om.MVector(0, card_support.ground(heights[-1], contact, length), 0))
            else:
                # Compare the support foot relative to its own floor, without moving it.
                floor = self.video["meta"].get("floor", 0) * 100
                heights[-1] = {side: y - floor for side, y in heights[-1].items()}
                shifts.append(om.MVector(0, 0, 0))
        for i, anchors in self.anchors.items():
            frames = _supports([i, *anchors], patches, self.contacts, heights, shifts)
            side, (dx, dz) = card_support.support(frames, length)
            shifts[i].x, shifts[i].z = dx, dz
            dest = self.rows[i][2]
            distance = math.hypot(dx, dz)
            self.report.append(dict(destination=dest, support=side, horizontal_cm=distance))
            label = {"L": "左腳", "R": "右腳", None: "無可靠接觸"}[side]
            log(f"圖片卡 Maya 第 {dest} 幀，{label}，水平補償 {distance:.2f} cm。")
        for i in self.anchors:
            shift = shifts[i]
            for axis, amount in zip("XYZ", shift):
                if amount:
                    cmds.keyframe(list(joints.values()), attribute="translate" + axis, animation="objects",
                                  time=(i, i), edit=True, relative=True, valueChange=amount)
            for _, points in pole_data:
                points[i] = tuple(om.MVector(*points[i]) + shift)
