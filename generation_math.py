"""Scalar float32 trigonometry and stamp geometry for HD2 build 25480438."""
import numpy as np


F = np.float32
PI = F(np.pi)
HALF_PI = F(np.pi / 2)
TAU = F(np.pi * 2)
PI2 = F(9.86960506439209)
FIVE_PI2 = F(49.348026275634766)


def _fold(angle):
    x = np.fmod(angle, TAU)
    if x < 0:
        x += TAU
    if x >= PI:
        return x - PI, F(-1)
    return x, F(1)


def sin_approx(angle):
    """Bhaskara sine approximation in the operation order used by SpawnStamps."""
    x, sign = _fold(F(angle) + F(0))
    y = PI - x
    return (x*F(16)*y / (FIVE_PI2 - x*F(4)*y)) * sign


def cos_approx(angle):
    """Cosine uses its own rational form with the shifted angle."""
    x, sign = _fold(F(angle) + HALF_PI)
    x -= HALF_PI
    square = x*x
    return ((PI2 - square*F(4)) / (square + PI2)) * sign


def direction_approx(x, y):
    u, v = abs(x), abs(y)
    ratio = min(u, v)/max(u, v)
    t = ratio*ratio
    angle = ((F(.15931422)-F(.046496473)*t)*t-F(.32762277))*t*ratio + ratio
    if v > u:
        angle = HALF_PI-angle
    if x < 0:
        angle = PI-angle
    return -angle if y < 0 else angle


def stamp_pose(x, y, yaw, world=2048):
    """Convert a generator-space stamp center and yaw into a flat row-major pose."""
    # +F449D6..+F44BF4. The forward row is normalized before crossing with Z.
    s, c = sin_approx(yaw), cos_approx(yaw)
    norm = np.sqrt(c*c + s*s)
    if not np.isfinite(norm) or norm < F(.0001):
        raise ValueError("Invalid stamp yaw")
    c, s = float(c/norm), float(s/norm)
    half = F(world)*F(.5)
    return [s, -c, 0., 0., c, s, 0., 0., 0., 0., 1., 0.,
            float(F(x)-half), float(F(y)-half), 0., 1.]


def _center(shape, x, y, angle):
    c, s = cos_approx(angle), sin_approx(angle)
    dx, dy = F(shape.f32(0)), F(shape.f32(4))
    return dx*c - dy*s + F(x), dy*c + dx*s + F(y)


def box_corners(box, x=0, y=0, yaw=HALF_PI):
    """Four ordered XY corners of a StampRectangle, as in +FC86D0."""
    angle = F(yaw) - HALF_PI
    px, py = _center(box, x, y, angle)
    angle += F(box.f32(0x10))
    c, s = cos_approx(angle), sin_approx(angle)
    dx, dy = F(box.f32(8)), F(box.f32(12))
    a, b = dx*c - dy*s, dy*c + dx*s
    u, v = dx*c + dy*s, dx*s - dy*c
    return ((px-a, py-b), (px-u, py-v), (px+a, py+b), (px+u, py+v))


def stamp_radius(stamp):
    """+FC9C70. Circumscribed radius at origin with yaw pi/2."""
    radius = F(0)
    for circle in stamp.array(0, 0x14):
        x, y = _center(circle, 0, 0, F(0))
        radius = max(radius, np.sqrt(x*x + y*y) + F(circle.f32(8)))
    for box in stamp.array(0x10, 0x1c):
        for x, y in box_corners(box):
            radius = max(radius, np.sqrt(x*x + y*y))
    return radius


def _extent(stamp, x, y, yaw, nx, ny):
    # Reconstruct the segment in absolute coordinates. Projecting the local
    # offset directly onto a unit normal loses the engine's rounding.
    ex, ey = x + F(1024)*nx, y + F(1024)*ny
    vx, vy = ex-x, ey-y
    length2 = vx*vx + vy*vy
    if length2 == 0:
        return F(0)

    def projected(px, py):
        t = ((px-x)*vx + (py-y)*vy) / length2
        if t < 0:
            return F(0)
        if t > 1:
            dx, dy = vx, vy
        else:
            dx, dy = (vx*t+x)-x, (vy*t+y)-y
        return np.sqrt(dx*dx + dy*dy)

    farthest = F(0)
    for circle in stamp.array(0, 0x14):
        cx, cy = _center(circle, x, y, F(yaw) - HALF_PI)
        radius = F(circle.f32(8))
        farthest = max(farthest, projected(cx + nx*radius, cy + ny*radius))
    for box in stamp.array(0x10, 0x1c):
        for px, py in box_corners(box, x, y, yaw):
            farthest = max(farthest, projected(px, py))
    return farthest


def stamp_distance(stamp1, x1, y1, angle1, stamp2, x2, y2, angle2):
    """Signed separation of two footprints on their center axis (+FCA400)."""
    x1, y1, x2, y2 = map(F, (x1, y1, x2, y2))
    if x1 == x2 and y1 == y2:
        return 0.
    dx, dy = x2-x1, y2-y1
    length = np.sqrt(dx*dx + dy*dy)
    reciprocal = F(1)/length
    nx, ny = dx*reciprocal, dy*reciprocal
    length -= _extent(stamp1, x1, y1, angle1, nx, ny)
    length -= _extent(stamp2, x2, y2, angle2, -nx, -ny)
    return float(length)
