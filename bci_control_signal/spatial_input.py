"""Relative velocity components; axis bindings belong to the producer/profile."""
import math


def velocity(*components, deadzone=0.):
    length = math.hypot(*components)
    if length <= deadzone:
        return (0.,) * len(components)
    return tuple(v / max(1., length) for v in components)


def digital_velocity(held, axes):
    return velocity(*(float(positive in held) - float(negative in held)
                      for negative, positive in axes))
