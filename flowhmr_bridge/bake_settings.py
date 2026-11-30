"""Settings shared by the ADV bake panel and the raw animation bake."""

from __future__ import annotations

LIMB_LABELS = {"arm_L": "左臂", "arm_R": "右臂", "leg_L": "左腿", "leg_R": "右腿"}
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
    for limb, mode in result["modes"].items():
        if mode not in ("fk", "ik"):
            raise ValueError(f"{MODE_LABELS[limb]}的模式必須是 FK 或 IK。")
    for slot, value in result["globals"].items():
        if value is None:
            continue
        if not isinstance(value, (float, int)) or not 0 <= value <= 10:
            raise ValueError(f"{GLOBAL_CONTROLS[slot][0]}.Global 必須介於 0 和 10。")
    if any(not isinstance(on, bool) for on in result["z_only"].values()):
        raise ValueError("只轉 Z 的設定必須是開啟或關閉。")
    return result
