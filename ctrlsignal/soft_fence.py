"""Continuous velocity shaping for a rectangular electronic fence."""

from __future__ import annotations

import numpy as np
from numpy.typing import ArrayLike, NDArray


def smooth_fence_weight(distance: float, thickness: float) -> float:
    if thickness < 0:
        raise ValueError("soft-fence thickness must be non-negative")
    if thickness == 0:
        return 0.0 if distance <= 0.0 else 1.0
    if distance <= 0:
        return 0.0
    if distance >= thickness:
        return 1.0
    ratio = distance / thickness
    return ratio * ratio * (3.0 - 2.0 * ratio)


def soft_fence_velocity(position, velocity, lower, upper, thickness=None, recovery_speed=0.1):
    point = np.asarray(position, dtype=np.float64)
    requested = np.asarray(velocity, dtype=np.float64)
    min_bound = np.asarray(lower, dtype=np.float64)
    max_bound = np.asarray(upper, dtype=np.float64)
    if point.ndim != 1 or requested.shape != point.shape:
        raise ValueError("position and velocity must be one-dimensional vectors of the same shape")
    if min_bound.shape != point.shape or max_bound.shape != point.shape:
        raise ValueError("fence bounds must match position shape")
    if not np.all(min_bound < max_bound):
        raise ValueError("fence bounds must be ordered")
    if recovery_speed < 0:
        raise ValueError("soft-fence recovery speed must be non-negative")
    distances = np.minimum(point - min_bound, max_bound - point)
    axis = int(np.argmin(distances))
    distance = float(distances[axis])
    if thickness is None:
        axis_thickness = (max_bound[axis] - min_bound[axis]) / 8.0
    elif np.isscalar(thickness):
        axis_thickness = float(thickness)
    else:
        axis_thicknesses = np.asarray(thickness, dtype=np.float64)
        if axis_thicknesses.shape != point.shape:
            raise ValueError("per-axis soft-fence thickness must match position")
        axis_thickness = float(axis_thicknesses[axis])
    normal = np.zeros_like(point)
    normal[axis] = 1.0 if point[axis] - min_bound[axis] <= max_bound[axis] - point[axis] else -1.0
    speed = float(np.linalg.norm(requested))
    gamma = smooth_fence_weight(distance, axis_thickness)
    cosine = 0.0 if speed == 0.0 else float(np.dot(requested, normal) / speed)
    scale = gamma + 0.5 * (1.0 - gamma) * cosine
    recovery = normal * recovery_speed if distance < 0.0 else np.zeros_like(normal)
    return requested * scale + recovery, {
        "distance": distance, "thickness": axis_thickness, "gamma": gamma,
        "cosine": cosine, "scale": scale, "normal": normal.tolist(),
        "recovery": recovery.tolist(),
    }
