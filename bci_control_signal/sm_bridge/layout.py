"""Toolkit-independent SM transition layout step."""

import math


def symmetric_positions(names, width, height):
    """Choose centered staggered rows by their minimum ellipse-to-ellipse spacing."""
    n = len(names)
    if not n:
        return {}
    span_x, span_y = max(0, width-96), max(0, height-64)
    best, slots = -1., []
    for rows in range(1,n+1):
        cols = math.ceil(n/rows)
        dx = span_x/max(1,cols-1)
        dy = span_y/max(1,rows-1)
        score = min(dx/84 if cols>1 else math.inf, dy/52 if rows>1 else math.inf)
        if score <= best:
            continue
        best = score
        # Put longer rows near the middle, keeping every row mirror symmetric.
        longer = set(sorted(range(rows),key=lambda i:abs(2*i-rows+1))[:n%rows])
        slots = [(width/2+(j-(count-1)/2)*dx, height/2+(i-(rows-1)/2)*dy)
                 for i in range(rows) for count in [n//rows+int(i in longer)] for j in range(count)]
    slots.sort(key=lambda p: math.hypot((p[0]-width/2)/max(1,span_x),(p[1]-height/2)/max(1,span_y)))
    return dict(zip(names,slots))


def layout_iteration(
    positions: dict[str, tuple[float, float]],
    signals: list[str],
    spring_pairs: list[tuple[str, str]],
    locked: set[str],
    width: float,
    height: float,
    anchors=None,
) -> float:
    """Advance the two-force model: node repulsion and weak edge attraction."""
    forces = {signal: [0.0, 0.0] for signal in signals}
    spacing = max(80., math.sqrt(max(1., width-88)*max(1., height-56)/max(1,len(signals))))
    for index, left in enumerate(signals):
        for right_index, right in enumerate(signals[index + 1 :], start=index + 1):
            dx = positions[right][0] - positions[left][0]
            dy = positions[right][1] - positions[left][1]
            raw_distance = math.hypot(dx, dy)
            if raw_distance < 1e-6:
                angle = 2 * math.pi * (index + right_index + 1) / max(2, len(signals))
                unit_x, unit_y = math.cos(angle), math.sin(angle)
            else:
                unit_x, unit_y = dx / raw_distance, dy / raw_distance
            distance = max(12.0, raw_distance)
            overlap_boost = 0.30 * max(0.0, 104.0 - distance)
            force = spacing**2 / (distance * distance) + overlap_boost
            fx, fy = force * unit_x, force * unit_y
            forces[left][0] -= fx
            forces[left][1] -= fy
            forces[right][0] += fx
            forces[right][1] += fy
    for left, right in spring_pairs:
        dx = positions[right][0] - positions[left][0]
        dy = positions[right][1] - positions[left][1]
        distance = max(1.0, math.hypot(dx, dy))
        force = 0.0025 * max(0.0, distance - 1.6*spacing)
        fx, fy = force * dx / distance, force * dy / distance
        forces[left][0] += fx
        forces[left][1] += fy
        forces[right][0] -= fx
        forces[right][1] -= fy
    maximum_displacement = 0.0
    for signal in signals:
        if signal in locked:
            continue
        x, y = positions[signal]
        fx, fy = forces[signal]
        if anchors and signal in anchors:
            ax, ay = anchors[signal]
            fx += .28*(ax-x)
            fy += .28*(ay-y)
        move_x = max(-18.0, min(18.0, fx))
        move_y = max(-18.0, min(18.0, fy))
        positions[signal] = (min(width - 44, max(44, x + move_x)), min(height - 28, max(28, y + move_y)))
        maximum_displacement = max(maximum_displacement, math.dist((x,y), positions[signal]))
    return maximum_displacement
