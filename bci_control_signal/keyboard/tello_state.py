"""RoboMaster TT SDK 3.0 state packet encoding and parsing."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class TelloState:
    mid: int
    x: int
    y: int
    z: int
    pitch: int
    roll: int
    yaw: int
    vgx: int
    vgy: int
    vgz: int
    templ: int
    temph: int
    tof: int
    h: int
    bat: int
    baro: float
    time: int
    agx: int
    agy: int
    agz: int


def _euler_degrees(quaternion: Sequence[float]) -> tuple[int, int, int]:
    w, x, y, z = (float(value) for value in quaternion)
    roll = math.atan2(2.0 * (w * x + y * z), 1.0 - 2.0 * (x * x + y * y))
    pitch = math.asin(max(-1.0, min(1.0, 2.0 * (w * y - z * x))))
    yaw = math.atan2(2.0 * (w * z + x * y), 1.0 - 2.0 * (y * y + z * z))
    return round(math.degrees(pitch)), round(math.degrees(roll)), round(math.degrees(yaw))


def state_from_simulation(
    observation: Mapping[str, object],
    *,
    motor_time: float,
    acceleration_world: Sequence[float] = (0.0, 0.0, 0.0),
    ground_height: float = 0.05,
) -> TelloState:
    """Map one MuJoCo observation to the TT mission-pad state schema."""
    try:
        position = tuple(float(value) for value in observation["position"])
        velocity = tuple(float(value) for value in observation["linear_velocity"])
        orientation = tuple(float(value) for value in observation["orientation"])
        battery = tuple(float(value) for value in observation["battery_percent"])
    except (KeyError, TypeError, ValueError) as exc:
        raise TypeError("simulation observation has invalid telemetry fields") from exc
    pitch, roll, yaw = _euler_degrees(orientation)
    px, py, pz = position
    vx, vy, vz = velocity
    ax, ay, az = (float(value) for value in acceleration_world)
    raw_tof_range = observation.get("tof_range_m", max(0.0, pz))
    try:
        tof_range = float(raw_tof_range)
    except (TypeError, ValueError) as exc:
        # Task observations expose one-element NumPy arrays so they can be
        # concatenated with the other telemetry fields. Accept that shape at
        # this protocol boundary, but reject vectors with ambiguous length.
        size = getattr(raw_tof_range, "size", None)
        if size != 1:
            raise TypeError("simulation tof_range_m must be a scalar or one-element array") from exc
        try:
            tof_range = float(raw_tof_range.reshape(-1)[0])
        except (AttributeError, IndexError, TypeError, ValueError) as exc:
            raise TypeError("simulation tof_range_m must be a scalar or one-element array") from exc
    if not math.isfinite(tof_range):
        # A downward ray has no return when a crashed vehicle points the
        # sensor away from scene geometry. TT telemetry has no unavailable
        # sentinel for ToF, so encode that physical no-return as zero range.
        tof_range = 0.0
    height = max(0.0, pz - ground_height)
    return TelloState(
        mid=1,
        x=round(px * 100.0),
        y=round(py * 100.0),
        z=round(pz * 100.0),
        pitch=pitch,
        roll=roll,
        yaw=yaw,
        # Tello state velocities are decimetres per second. MuJoCo reports
        # world-frame linear velocity in metres per second.
        vgx=round(vx * 10.0),
        vgy=round(vy * 10.0),
        vgz=round(vz * 10.0),
        templ=35,
        temph=40,
        tof=round(max(0.0, tof_range) * 100.0),
        h=round(height * 100.0),
        bat=round(max(0.0, min(100.0, battery[0]))),
        baro=pz,
        time=max(0, round(motor_time)),
        agx=round(ax * 100.0),
        agy=round(ay * 100.0),
        agz=round(az * 100.0),
    )


def encode_tello_state(state: TelloState) -> str:
    """Encode the semicolon-delimited state string emitted by the TT SDK."""
    return (
        f"mid:{state.mid};x:{state.x};y:{state.y};z:{state.z};"
        f"mpry:{state.pitch},{state.roll},{state.yaw};"
        f"pitch:{state.pitch};roll:{state.roll};yaw:{state.yaw};"
        f"vgx:{state.vgx};vgy:{state.vgy};vgz:{state.vgz};"
        f"templ:{state.templ};temph:{state.temph};tof:{state.tof};h:{state.h};"
        f"bat:{state.bat};baro:{state.baro:.2f};time:{state.time};"
        f"agx:{state.agx};agy:{state.agy};agz:{state.agz};"
    )


def parse_tello_state(payload: str) -> TelloState | None:
    """Parse a TT SDK state string, returning None for incomplete packets."""
    values: dict[str, str] = {}
    for field in payload.strip().split(";"):
        if ":" not in field:
            continue
        key, value = field.split(":", 1)
        values[key] = value
    required = {
        "mid",
        "x",
        "y",
        "z",
        "pitch",
        "roll",
        "yaw",
        "vgx",
        "vgy",
        "vgz",
        "templ",
        "temph",
        "tof",
        "h",
        "bat",
        "baro",
        "time",
        "agx",
        "agy",
        "agz",
    }
    if not required.issubset(values):
        return None
    try:
        return TelloState(
            **{
                key: float(value) if key == "baro" else int(float(value))
                for key, value in values.items()
                if key in required
            }
        )
    except ValueError:
        return None


def battery_color(percent: int | float, connected: bool = True) -> str:
    if not connected:
        return "#9ca3af"
    if percent <= 10:
        return "#dc2626"
    if percent <= 25:
        return "#d97706"
    return "#16a34a"
