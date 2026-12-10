"""Toolkit-independent SM transition layout step."""

import math


def layout_iteration(
    positions: dict[str, tuple[float, float]],
    signals: list[str],
    spring_pairs: list[tuple[str, str]],
    locked: set[str],
    width: float,
    height: float,
) -> float:
    """Advance the two-force model: node repulsion and weak edge attraction."""
    forces = {signal: [0.0, 0.0] for signal in signals}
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
            force = 14000.0 / (distance * distance) + overlap_boost
            fx, fy = force * unit_x, force * unit_y
            forces[left][0] -= fx
            forces[left][1] -= fy
            forces[right][0] += fx
            forces[right][1] += fy
    for left, right in spring_pairs:
        dx = positions[right][0] - positions[left][0]
        dy = positions[right][1] - positions[left][1]
        distance = max(1.0, math.hypot(dx, dy))
        force = 0.0025 * max(0.0, distance - 210.0)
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
        move_x = max(-18.0, min(18.0, fx))
        move_y = max(-18.0, min(18.0, fy))
        positions[signal] = (min(width - 40, max(40, x + move_x)), min(height - 24, max(24, y + move_y)))
        maximum_displacement = max(maximum_displacement, math.hypot(move_x, move_y))
    return maximum_displacement
