"""Settings shared by the ADV bake panel and the raw animation bake."""

from __future__ import annotations

import re

BODY_PARTS = {"head": "頭", "neck": "頸", "spine": "脊椎"}
for _side, _label in (("R", "右"), ("L", "左")):
    for _key, _part in (("shoulder", "肩"), ("arm", "腕"), ("forearm", "手肘"), ("hand", "手"),
                        ("thigh", "臀"), ("shin", "膝蓋"), ("foot", "腳")):
        BODY_PARTS[f"{_key}_{_side}"] = _label + _part

AXES = [group + axis for group in ("translate", "rotate", "scale") for axis in "XYZ"]
DEFAULT_CHANNELS = AXES[:6]


def control_part(node):
    name = node.rsplit("|", 1)[-1].rsplit(":", 1)[-1].lower()
    side = name[-1].upper()
    if name.endswith(("_l", "_r")):
        for part, words in (
            ("shoulder", ("scapula", "clavicle")), ("arm", ("shoulder", "fkikarm")),
            ("forearm", ("elbow", "polearm")), ("hand", ("wrist", "ikarm", "thumb", "index", "middle", "ring", "pinky", "cup")),
            ("thigh", ("hip", "fkikleg")), ("shin", ("knee", "poleleg")),
            ("foot", ("ankle", "toe", "heel", "foot", "ikleg")),
        ):
            if any(word in name for word in words):
                return f"{part}_{side}"
    for part in ("neck", "head"):
        if part in name:
            return part
    if any(word in name for word in ("spine", "root", "chest", "pelvis")):
        return "spine"
    return None


def output_filter(regions, channels, custom, part_channels=None):
    for values, allowed in ((regions, BODY_PARTS), (channels, AXES + ["visibility"])):
        if not isinstance(values, list) or any(not isinstance(v, str) or v not in allowed for v in values):
            raise ValueError("無效的烘焙部位或通道。")
    if not isinstance(custom, list) or any(not isinstance(v, str) or not re.fullmatch(r"[A-Za-z_]\w*", v) for v in custom):
        raise ValueError("自訂屬性請填入 Maya 屬性名稱，以逗號分隔。")
    if not regions or (part_channels is None and not (channels or custom)):
        raise ValueError("請至少選取一個烘焙部位與一個通道。")
    result = {"regions": list(dict.fromkeys(regions)), "channels": list(dict.fromkeys(channels)),
              "custom": list(dict.fromkeys(custom))}
    if part_channels is not None:
        if not isinstance(part_channels, dict):
            raise ValueError("無效的部位通道設定。")
        profiles = {}
        for part, profile in part_channels.items():
            if part not in BODY_PARTS or not isinstance(profile, dict):
                raise ValueError("無效的部位通道設定。")
            axes, attrs = profile.get("channels"), profile.get("custom")
            validated = output_filter([part], axes, attrs) if axes or attrs else None
            if validated is None and (axes != [] or attrs != []):
                raise ValueError("無效的部位通道設定。")
            profiles[part] = {key: validated[key] if validated else [] for key in ("channels", "custom")}
        if not any(any(profiles.get(part, result)[key] for key in ("channels", "custom")) for part in regions):
            raise ValueError("請為至少一個已勾選部位設定烘焙通道。")
        result["part_channels"] = profiles
    return result


def selected_control(node, regions):
    if len(regions) == len(BODY_PARTS):
        return True
    short = node.rsplit(":", 1)[-1].rsplit("|", 1)[-1]
    for chain, names in (("Arm", ("arm", "forearm", "hand")), ("Leg", ("thigh", "shin", "foot"))):
        if short[:-2] == "FKIK" + chain:
            return any(f"{name}_{short[-1]}" in regions for name in names)
    return control_part(node) in regions

LIMB_LABELS = {"arm_L": "左臂", "arm_R": "右臂", "leg_L": "左腿", "leg_R": "右腿"}
IK_GROUPS = {}
PANEL_PARTS = dict(BODY_PARTS)
for _region, _label in LIMB_LABELS.items():
    _chain, _side = _region.split("_")
    _members = ("arm", "forearm", "hand") if _chain == "arm" else ("thigh", "shin", "foot")
    _group = "ik" + _region
    IK_GROUPS[_group] = tuple(f"{part}_{_side}" for part in _members)
    PANEL_PARTS[_group] = _label

MODE_LABELS = {**LIMB_LABELS, "spine": "脊椎"}
GLOBAL_CONTROLS = {
    "head": ("FKHead_M",),
    "neck": ("FKNeck_M", "FKNeck1_M"),
    "shoulder_L": ("FKShoulder_L",),
    "shoulder_R": ("FKShoulder_R",),
    "hip_L": ("FKHip_L",),
    "hip_R": ("FKHip_R",),
}
GLOBAL_LIMBS = {"shoulder_L": "arm_L", "shoulder_R": "arm_R", "hip_L": "leg_L", "hip_R": "leg_R"}
SWITCH_CONTROLS = {
    "arm_L": "FKIKArm_L",
    "arm_R": "FKIKArm_R",
    "leg_L": "FKIKLeg_L",
    "leg_R": "FKIKLeg_R",
    "spine": "FKIKSpine_M",
}


def normalized_settings(settings=None, *, z_only=False, z_only_knees=False):
    """Complete the panel values, including defaults for callers using the old Z flags."""
    if settings is None:
        settings = {}
    elif not isinstance(settings, dict):
        raise ValueError("人形烘焙設定必須是設定物件。")
    result = {
        "modes": dict.fromkeys(MODE_LABELS, "fk"),
        "globals": dict.fromkeys(GLOBAL_CONTROLS),
        "z_only": {limb: bool(z_only if limb.startswith("arm") else z_only_knees) for limb in LIMB_LABELS},
    }
    for group, choices in result.items():
        values = settings.get(group, {})
        if not isinstance(values, dict):
            raise ValueError(f"無效的人形烘焙設定：{group}")
        for name in choices.keys() & values.keys():
            choices[name] = values[name]
    for region, mode in result["modes"].items():
        if mode not in ("fk", "ik", "blend"):
            raise ValueError(f"{MODE_LABELS[region]}的模式必須是 FK、混合或 IK。")
        if mode == "blend":
            blends = settings.get("blends", {})
            value = blends.get(region) if isinstance(blends, dict) else None
            if type(value) not in (int, float) or not 0 <= value <= 10:
                raise ValueError(f"{MODE_LABELS[region]}的混合值必須介於 0 和 10。")
            result.setdefault("blends", {})[region] = value
    for slot, value in result["globals"].items():
        if value is None:
            continue
        if not isinstance(value, (float, int)) or not 0 <= value <= 10:
            raise ValueError(f"{GLOBAL_CONTROLS[slot][0]}.Global 必須介於 0 和 10。")
    if any(not isinstance(on, bool) for on in result["z_only"].values()):
        raise ValueError("只轉 Z 的設定必須是開啟或關閉。")
    if "panel_parts" in settings:
        import copy
        result["panel_parts"] = copy.deepcopy(settings["panel_parts"])
    if "output" in settings:
        output = settings["output"]
        if not isinstance(output, dict):
            raise ValueError("無效的進階烘焙設定。")
        result["output"] = output_filter(*(output.get(key) for key in ("regions", "channels", "custom")),
                                         part_channels=output.get("part_channels"))
    return result
