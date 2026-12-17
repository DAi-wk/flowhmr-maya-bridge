"""Fit AdvancedSkeleton spline IK controls to the evaluated FK spine pose."""
from __future__ import annotations

from bisect import bisect_right
import re

import maya.api.OpenMaya as om
import maya.cmds as cmds

from . import hinge
from .adv import ApplyError


class _SpinePose:
    """Interpolate the joint positions along their chord lengths and blend their rotations."""

    def __init__(self, joints):
        self.points = []
        self.rotations = []
        self.distances = []
        distance = 0.0
        for joint in joints:
            point = hinge._pos(joint)
            rotation = om.MTransformationMatrix(hinge._rotation(joint)).rotation(asQuaternion=True)
            if self.points:
                step = (point - self.points[-1]).length()
                if step < 1e-8:
                    continue
                distance += step
            self.points.append(point)
            self.rotations.append(rotation)
            self.distances.append(distance)
        if len(self.points) < 2:
            raise ApplyError("脊椎關節的位置重疊，無法比對 IK 曲線。")

    def _tangent(self, index):
        before = max(0, index - 1)
        after = min(len(self.points) - 1, index + 1)
        return (self.points[after] - self.points[before]) / (self.distances[after] - self.distances[before])

    def sample(self, fraction):
        distance = fraction * self.distances[-1]
        end = min(bisect_right(self.distances, distance), len(self.distances) - 1)
        start = end - 1
        span = self.distances[end] - self.distances[start]
        u = (distance - self.distances[start]) / span
        point = (self.points[start] * (1 - u) ** 2 * (1 + 2 * u)
                 + self.points[end] * u ** 2 * (3 - 2 * u)
                 + self._tangent(start) * span * u * (1 - u) ** 2
                 - self._tangent(end) * span * u ** 2 * (1 - u))
        rotation = om.MQuaternion.slerp(self.rotations[start], self.rotations[end], u)
        return point, rotation.asMatrix()


def _skin_chain(first, last):
    start, end = [cmds.ls(node, long=True, type="joint") or [] for node in (first, last)]
    if len(start) != 1 or len(end) != 1:
        raise ApplyError(f"找不到唯一的脊椎起點或終點關節（{first}、{last}）。")
    path = end[0]
    chain = [path]
    while path != start[0]:
        path = path.rpartition("|")[0]
        if not path:
            raise ApplyError("脊椎切換控制器記錄的關節不在同一條骨鏈上。")
        if cmds.nodeType(path) == "joint":
            chain.append(path)
    if len(chain) < 2:
        raise ApplyError("脊椎至少需要兩個不同的關節。")
    return tuple(reversed(chain))


def _set_rotation(node, rotation):
    reference = cmds.getAttr(f"{node}.rotate")[0]
    hinge.set_world_rotation(node, rotation, reference)


class SpineIK:
    """Match the current frame with the source FK blend active and destination channels free."""

    def __init__(self, namespace):
        switch_node = namespace + "FKIKSpine_M"
        if not cmds.objExists(switch_node + ".FKIKBlend"):
            raise ApplyError("找不到 ADV 的脊椎 FK/IK 切換控制器。")
        endpoints = []
        for attribute in ("startJoint", "endJoint"):
            plug = f"{switch_node}.{attribute}"
            name = cmds.getAttr(plug) if cmds.objExists(plug) else None
            if not name:
                raise ApplyError(f"脊椎 FK/IK 控制器缺少 {attribute} 綁定資料。")
            endpoints.append(name if name.endswith("_M") else name + "_M")
        self.joints = _skin_chain(*(namespace + name for name in endpoints))

        numbers = []
        for node in cmds.ls(namespace + "IKSpine*_M", type="transform") or []:
            match = re.fullmatch(r"IKSpine([1-9][0-9]*)_M", node.rsplit("|", 1)[-1].rsplit(":", 1)[-1])
            if match:
                numbers.append(int(match[1]))
        if len(numbers) < 2 or len(set(numbers)) != len(numbers):
            raise ApplyError("找不到至少兩個不同的進階骨架 IKSpine 控制器。")
        numbers.sort()
        self.primary = tuple(f"{namespace}IKSpine{number}_M" for number in numbers)
        self.hybrid = tuple(f"{namespace}IKhybridSpine{number}_M" for number in numbers)
        self.hybrid = tuple(node if cmds.objExists(node) else None for node in self.hybrid)
        self.controls = self.primary + tuple(node for node in self.hybrid if node)
        self.align = tuple(namespace + "AlignIKTo" + name for name in endpoints)
        self.ik_ends = tuple(namespace + "IKX" + name for name in endpoints)
        self._validated = False

    def validate(self):
        # Existing animation has already been detached by character.apply at this point.
        for node in self.controls:
            for name in ("translate", "rotate"):
                for axis in "XYZ":
                    plug = f"{node}.{name}{axis}"
                    if not cmds.getAttr(plug, settable=True) or not cmds.getAttr(plug, keyable=True):
                        raise ApplyError(f"脊椎 IK 無法烘焙通道 {plug}，請確認通道可編輯並可設 Key。")
        self._validated = True

    def match(self):
        if not self._validated:
            self.validate()
        pose = _SpinePose(self.joints)
        last = len(self.primary) - 1
        samples = [pose.sample(index / last) for index in range(last + 1)]
        end_rotations = []
        for node, align, output, joint in zip((self.primary[0], self.primary[-1]), self.align,
                                               self.ik_ends, (self.joints[0], self.joints[-1])):
            if cmds.objExists(align):
                rotation = hinge._rotation(align)
            elif cmds.objExists(output):
                # Preserve the controller's axis offset from the IK output joint.
                rotation = hinge._rotation(node) * hinge._rotation(output).inverse() * hinge._rotation(joint)
            else:
                rotation = None
            end_rotations.append(rotation)
        for node, (point, rotation) in zip(self.hybrid, samples):
            if node:
                cmds.xform(node, worldSpace=True, translation=(point.x, point.y, point.z))
                _set_rotation(node, rotation)
        # The middle primary offsets can follow the ends; place them after both end controls.
        for index in (0, last, *range(1, last)):
            node = self.primary[index]
            point = samples[index][0]
            cmds.xform(node, worldSpace=True, translation=(point.x, point.y, point.z))
            end_rotation = end_rotations[0] if index == 0 else end_rotations[-1] if index == last else None
            if end_rotation is None:
                cmds.setAttr(f"{node}.rotate", 0.0, 0.0, 0.0)
            else:
                _set_rotation(node, end_rotation)

    def refiner(self, targets, log):
        """Fit only interior controls, preserving both end poses and the rig's scale."""
        try:
            import numpy as np
        except ImportError:
            log("找不到 NumPy，脊椎保留原本的 spline IK 對齊。")
            return None
        from .pose_fit import _delta, _pose
        pairs = []
        for joint in self.joints:
            name = joint.rsplit("|", 1)[-1].rsplit(":", 1)[-1]
            if name in targets:
                pairs.append((joint, targets[name]))
        if len(pairs) < 3 or pairs[0][0] != self.joints[0] or pairs[-1][0] != self.joints[-1]:
            return None
        curves = []
        for control in self.primary[1:-1]:
            for attr in ("translate", "rotate"):
                for axis in "XYZ":
                    plug = control + "." + attr + axis
                    curves.append(cmds.connectionInfo(plug, sourceFromDestination=True).split(".")[0])
        if not curves or not all(curves):
            return None
        # Positions in cm and small-angle residuals in degrees. Penalize the
        # largest interior errors more strongly on successive iterations.
        limit = np.tile([1., 1., 1., 12., 12., 12.], len(curves) // 6)

        def fit(frame):
            desired = [_pose(node) for _, node in pairs]
            at = (frame, frame)

            def residual():
                rows = []
                for (node, _), (point, rotation) in zip(pairs, desired):
                    pos, rot = _pose(node)
                    q = _delta(rotation, rot)
                    rows.append([*((pos - point) * 25.), q.x * 114.592, q.y * 114.592, q.z * 114.592])
                return np.array(rows)

            def score(error):
                return (np.linalg.norm(error[:, 3:], axis=1).max() + .12 * np.linalg.norm(error)
                        + .35 * np.linalg.norm(error[:, :3], axis=1).max())

            def write(curve, value):
                cmds.keyframe(curve, edit=True, time=at, animation="objects", absolute=True, valueChange=float(value))

            start = np.array([cmds.keyframe(c, q=True, time=at, valueChange=True)[0] for c in curves])
            x = start.copy()
            error = residual()
            for iteration in range(5):
                if score(error) < .01:
                    break
                weights = np.ones_like(error)
                if iteration:
                    rotation = np.linalg.norm(error[:, 3:], axis=1)
                    weights[:, 3:] += 2 * (rotation[:, None] / max(.01, rotation.max())) ** 2
                    distance = np.linalg.norm(error[:, :3], axis=1)
                    weights[:, :3] += 1.25 * (distance[:, None] / max(.01, distance.max())) ** 2
                weights[[0, -1]] = 100
                jac = []
                for c, value in zip(curves, x):
                    write(c, value + .01)
                    jac.append(((residual() - error) * weights / .01).ravel())
                    write(c, value)
                j = np.array(jac).T
                step = np.linalg.lstsq(np.vstack((j, .25 * np.eye(len(x)))),
                                       np.r_[-(error * weights).ravel(), np.zeros(len(x))], rcond=None)[0]
                for scale in (1., .5, .25):
                    trial = start + np.clip(x + scale * step - start, -limit, limit)
                    for c, value in zip(curves, trial):
                        write(c, value)
                    candidate = residual()
                    if (np.max(np.abs(candidate[[0, -1]])) <= max(.001, np.max(np.abs(error[[0, -1]])))
                            and score(candidate) < score(error)):
                        x, error = trial, candidate
                        break
                else:
                    for c, value in zip(curves, x):
                        write(c, value)
                    break
        return fit
