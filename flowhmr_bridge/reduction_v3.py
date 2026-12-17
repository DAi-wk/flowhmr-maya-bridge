"""Mode-aware cubic reducer for full ADV bakes."""
import math
import re

from . import reduction_v2


def _rescue(times, values, samples, a, b, limit):
    """Find feasible endpoint slopes when least squares fails the peak bound.

    Divide the Hermite residual by u(1-u). The remaining term is a line
    h + k*u, constrained to an interval at each interior sample. Each pair
    of intervals gives one lower and one upper bound on k.
    """
    width = times[b] - times[a]
    delta = values[b] - values[a]
    lo, hi = -math.inf, math.inf
    bands = []
    for j in range(4*a + 1, 4*b):
        t, value = samples[j]
        u = (t - times[a]) / width
        r = value - values[a] - delta*u*u*(3-2*u)
        w = u*(1-u)
        lower, upper = (r-limit)/w, (r+limit)/w
        for v, low, high in bands:
            lo = max(lo, (lower-high)/(u-v))
            hi = min(hi, (upper-low)/(u-v))
            if lo > hi:
                return None
        bands.append((u, lower, upper))
    k = (lo+hi)/2
    h = (max(low-k*u for u, low, _ in bands) +
         min(high-k*u for u, _, high in bands))/2
    cost = sum(((h+k*u-(low+high)/2)*u*(1-u))**2 for u, low, high in bands)
    return h/width, -(h+k)/width, cost


def _fit(times, values, samples, a, b, limit):
    least = reduction_v2._candidate(times, values, samples, a, b, limit)
    if least or b-a > 24:
        return least
    return _rescue(times, values, samples, a, b, limit)


def fit_spans(times, values, samples, limit):
    """Compare competing paths and favor lower squared error for equal key counts."""
    if len(times) < 3:
        return
    end = len(times)-1
    full = _fit(times, values, samples, 0, end, limit)
    if full:
        yield 0, end, full[0], full[1]
        return
    best = [(0, 0.0)]
    back = [None]
    for b in range(1, end+1):
        count, cost = best[-1]
        score, edge = (count+1, cost), (b-1, None)
        misses = 0
        for a in range(b-2, max(-1, b-65), -1):
            fit = _fit(times, values, samples, a, b, limit)
            if fit is None:
                misses += 1
                if misses >= 3:
                    break
                continue
            misses = 0
            left, right, error = fit
            candidate = best[a][0]+1, best[a][1]+error
            if candidate < score:
                score, edge = candidate, (a, (a, b, left, right))
        best.append(score)
        back.append(edge)
    while end:
        end, span = back[end]
        if span:
            yield span


def reduce_unweighted(curve, first, last, limit, *, inactive=False):
    """Only relax IK helper tolerances when the caller verifies a full FK bake."""
    factor = 3.0 if inactive else (1.0 if "Finger" in curve else 0.28)
    return reduction_v2.apply_spans(curve, first, last, limit*factor, fit_spans)


def reduce_curve(curve, first, last, limit):
    """Weighted full-bake reduction, with conservative settings for active IK."""
    from .weighted_fit import reduce_curve as weighted
    return weighted(curve, first, last, limit)


def reduce_fk_curve(curve, first, last, limit):
    """For ADV full FK bakes only. Never use for IK, blends or changing switches."""
    from .weighted_fit import reduce_curve as weighted
    inactive = bool(re.match(r"^(IK|Pole)(Arm|Leg)_[LR]_", curve))
    return weighted(curve, first, last, limit, inactive=inactive)


def _detect_modes(namespace, first, last):
    """Read evaluated switches, including fractional keys and layer overrides."""
    import maya.cmds as cmds
    from .bake_settings import SWITCH_CONTROLS

    times = {first + i/4 for i in range(int((last-first)*4)+1)}
    times.add(last)
    modes = {}
    for region, control in SWITCH_CONTROLS.items():
        plug = namespace + control + ".FKIKBlend"
        if not cmds.objExists(plug):
            modes[region] = "unknown"
            continue
        keys = cmds.keyframe(plug, q=True, timeChange=True, time=(first, last)) or []
        value = cmds.getAttr(plug, time=first)
        if not math.isfinite(value) or not 0 <= value <= 10:
            modes[region] = "unknown"
        elif any(not math.isclose(value, cmds.getAttr(plug, time=t), abs_tol=1e-7)
                 for t in sorted(times.union(keys))):
            modes[region] = "changing"
        else:
            modes[region] = "fk" if value == 0 else "ik" if value == 10 else "blend"
    return modes


def _chain(name):
    limb = re.fullmatch(r"(IKArm|PoleArm|FKShoulder|FKElbow|FKWrist|IKLeg|PoleLeg|IKToes|FKHip|FKKnee|FKAnkle|FKToes)_([LR])", name)
    if limb:
        control, side = limb.groups()
        arm = control in ("IKArm", "PoleArm", "FKShoulder", "FKElbow", "FKWrist")
        return ("arm_" if arm else "leg_") + side
    if name.startswith(("FKSpine", "IKSpine", "IKhybridSpine", "FKChest", "IKChest")):
        return "spine"
    return None


def _policy(name, modes):
    region = _chain(name)
    if not region:
        return "standard", 1.
    mode = modes[region]
    if mode in ("changing", "unknown"):
        return "protect", 0.
    helper = name.startswith(("IKArm_", "IKLeg_", "PoleArm_", "PoleLeg_"))
    if helper and mode == "fk":
        return "inactive", 3.
    if mode == "blend":
        return "blend", .75
    if mode == "ik" and name.startswith(("IK", "Pole")):
        return ("pole" if name.startswith("Pole") else "ik"), .55
    # FK controls can still contribute to twist or matching in an IK rig.
    return "standard", 1.


def reduce_layer(layer, first, last, precision, *, baked_plugs=None):
    """Reduce only channels written by this bake, inside the caller's undo chunk."""
    import maya.cmds as cmds
    from .selected_layer import _curve, _direct_curve, tolerance
    from .weighted_fit import reduce_curve as weighted

    if first > last or not 0 <= precision <= 100:
        raise ValueError("Invalid range or precision")
    base = layer == cmds.animLayer(q=True, root=True)
    if baked_plugs is None:
        if base:
            raise ValueError("BaseAnimation requires an explicit list of baked channels")
        baked_plugs = cmds.animLayer(layer, q=True, attribute=True) or []
    limit = tolerance(precision)
    groups = {}
    for plug in baked_plugs:
        node, attr = plug.rsplit(".", 1)
        if not re.fullmatch(r"(translate|rotate)[XYZ]", attr):
            continue
        namespace, _, name = node.rsplit("|", 1)[-1].rpartition(":")
        groups.setdefault(namespace + ":" if namespace else "", []).append((name, plug))
    if not groups:
        return dict(modes={}, policies={}, removed=0)
    if len(groups) != 1:
        raise ValueError("Expected a single ADV rig on this layer")
    namespace, plugs = next(iter(groups.items()))
    modes = _detect_modes(namespace, first, last)
    stats = {}
    for name, plug in plugs:
        curve = _curve(layer, plug) or (_direct_curve(plug) if base else None)
        if not curve:
            continue
        policy, factor = _policy(name, modes)
        entry = stats.setdefault(policy, dict(curves=0, removed=0))
        entry["curves"] += 1
        if policy == "protect":
            continue
        if policy == "inactive":
            removed = weighted(curve, first, last, limit, inactive=True)
        else:
            removed = weighted(curve, first, last, limit*factor)
        entry["removed"] += removed
    return dict(modes=modes, policies=stats, removed=sum(s["removed"] for s in stats.values()))
