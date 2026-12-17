"""Ground contact and bounded XZ placement for inserted poses. All lengths in cm."""
from math import hypot, isfinite, sqrt
from struct import unpack_from


def contacts(source, frame):
    """The SMPL-H stream stores left heel/toe then right heel/toe, before optional soles."""
    count = source["meta"]["frames"]
    offset = 4 * (156 + count * (156 + 208) + 4 * frame)
    if not 0 <= frame < count or len(source["data"]) < offset + 16:
        raise ValueError("動捕幀缺少足部接觸資料。")
    values = unpack_from("<4f", source["data"], offset)
    if not all(isfinite(v) for v in values):
        raise ValueError("無效的足部接觸資料。")
    return {side: values[i:i+2] for side, i in (("L", 0), ("R", 2))}


def confidence(contact):
    heel, toe = contact
    return .7 * max(heel, toe) + .3 * min(heel, toe)


def ground(heights, contact, length):
    """Never pull a jump down, or snap to a remote surface."""
    lowest = min(heights.values())
    if abs(lowest) > .015 * length:
        return 0.
    if lowest <= 0 or any(confidence(contact[s]) >= .6 and heights[s] <= lowest + .005 * length
                          for s in heights):
        return -lowest
    return 0.


def _bounded_move(offsets, length):
    """Minimize worst contact drift without increasing the root translation budget."""
    dx = sum(p[0] for p in offsets) / len(offsets)
    dz = sum(p[1] for p in offsets) / len(offsets)
    distance = hypot(dx, dz)
    radius = max(hypot(x - dx, z - dz) for x, z in offsets)
    # An existing stride cannot be removed by moving only the inserted card.
    tolerance = max(.018 * length, radius + .0002 * length)
    if distance < 1e-6 or max(hypot(*p) for p in offsets) <= tolerance:
        return 0., 0.
    lo, hi = 0., min(1., .09 * length / distance)
    for _ in range(18):
        fraction = (lo + hi) * .5
        if max(hypot(x - fraction * dx, z - fraction * dz) for x, z in offsets) <= tolerance:
            hi = fraction
        else:
            lo = fraction
    budget = distance * hi
    candidates = [(0., 0.), (dx * hi, dz * hi)]
    # On the budget circle the worst distance is minimized either toward
    # the farther anchor, or where the two anchor distances are equal.
    for x, z in offsets:
        norm = hypot(x, z)
        if norm > budget:
            candidates.append((x * budget / norm, z * budget / norm))
    if len(offsets) == 2 and radius > 1e-8:
        ux, uz = (offsets[0][0] - dx) / radius, (offsets[0][1] - dz) / radius
        across = ux * dx + uz * dz
        if abs(across) <= budget:
            along = sqrt(max(0., budget**2 - across**2))
            for s in (-along, along):
                candidates.append((across * ux - s * uz, across * uz + s * ux))

    def worst(move):
        return max(hypot(x - move[0], z - move[1]) for x, z in offsets)

    return min(candidates, key=worst)


def support(frames, length):
    """First row is the photo, remaining rows are adjacent fixed video anchors.

    Each foot provides the same mesh vertex throughout, plus the actual lowest
    height and FlowHMR confidence. Prefer sustained contact and a stationary foot.
    """
    choices = []
    for side in ("L", "R"):
        if not all(side in row for row in frames):
            continue
        (x, z), height, score = frames[0][side]
        if score < .6 or abs(height) > .006 * length:
            continue
        anchors = [(p[0] - x, p[1] - z) for p, h, c in (row[side] for row in frames[1:])
                   if abs(h) <= .006 * length and c >= .6]
        if not anchors:
            continue
        gap = hypot(anchors[-1][0] - anchors[0][0], anchors[-1][1] - anchors[0][1])
        travel = max(hypot(*p) for p in anchors)
        if gap > .16 * length or travel > .25 * length:
            continue
        cost = gap + .15 * travel + length * (.12 * (1 - score) + .08 * (len(frames) - 1 - len(anchors)))
        choices.append((cost, side, anchors))
    if not choices:
        return None, (0., 0.)
    _, side, offsets = min(choices)
    return side, _bounded_move(offsets, length)
