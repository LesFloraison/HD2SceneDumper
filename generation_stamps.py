"""Project already placed, unconnected locations to terrain stamps, ops 153/141."""
from dataclasses import dataclass

from generation_math import F, HALF_PI, box_corners, cos_approx, sin_approx, stamp_pose


@dataclass(frozen=True)
class Stamp:
    stamp_id: int
    x: float
    y: float
    yaw: float
    bounds: tuple[float, float, float, float]
    offset: float = 0.

    def record(self, world):
        return dict(stamp_id=f"{self.stamp_id:016x}", x=self.x, y=self.y, yaw=self.yaw,
                    bounds=self.bounds, offset=self.offset, pose=stamp_pose(self.x, self.y, self.yaw, world))


def bounds(stamp, x, y, yaw):
    """+FC9440. World-axis bounds of rotated circles and rectangles in generator metres."""
    x, y, angle = F(x), F(y), F(yaw) - HALF_PI
    c, s = cos_approx(angle), sin_approx(angle)
    points = []
    for row in stamp.array(0, 20):
        u, v, r = F(row.f32(0)), F(row.f32(4)), F(row.f32(8))
        px, py = (u*c - v*s) + x, (u*s + v*c) + y
        points.extend(((px-r, py-r), (px+r, py+r)))
    for row in stamp.array(16, 28):
        points.extend(box_corners(row, x, y, yaw))
    if not points:
        raise ValueError("Empty stamp footprint")
    xs, ys = zip(*points)
    return tuple(map(float, (min(xs), min(ys), max(xs), max(ys))))


def ordered_stamps(row):
    """Return generated stamp origins in level order, excluding the vista."""
    return [*row["location_stamps"], *row.get("road_stamps", ()),
            *row.get("city_lots", ()), *row.get("wall_stamps", ()),
            *row.get("terrain_stamps", ())]


def unconnected_stamps(config, locations):
    """No location connections. All 64 scores tie, so the first angle wins.

    Frozen locations retain their sampled rotation. Borders do not own a
    level. This branch does not perform optimization against connecting roads.
    """
    result = []
    for loc in locations:
        if not loc.stamp_id:
            continue
        yaw = loc.angle if loc.flags & 2 else 0.
        box = bounds(config.stamps[loc.stamp_id], loc.x, loc.y, yaw)
        result.append(Stamp(loc.stamp_id, loc.x, loc.y, yaw, box))
    return result
