"""Portable fence contract and conservative solid-volume tests (metres internally).

Mirrored in bci_control_arm/fence_geometry.py; keep both copies byte-identical.
No robot I/O. Unresolved boundary cells are rejected, never accepted by sampling.
"""

import copy
import hashlib
import itertools
import json

import numpy as np

CORNERS = np.array(list(itertools.product((-1, 1), repeat=3)))


def rotation(rpy):
    x, y, z = np.radians(rpy)
    cx, cy, cz = np.cos([x, y, z])
    sx, sy, sz = np.sin([x, y, z])
    return np.array(
        [
            [cz * cy, cz * sy * sx - sz * cx, cz * sy * cx + sz * sx],
            [sz * cy, sz * sy * sx + cz * cx, sz * sy * cx - cz * sx],
            [-sy, cy * sx, cy * cx],
        ]
    )


def empty_scene():
    return {"version": 1, "enabled": False, "zones": []}


def validate(scene):
    if not isinstance(scene, dict) or scene.get("version") != 1:
        raise ValueError("Invalid fence version")
    if type(scene.get("enabled")) is not bool:
        raise ValueError("Invalid fence enabled state")
    zones = scene.get("zones")
    if not isinstance(zones, list) or len(zones) > 32:
        raise ValueError("Fence supports at most 32 zones")
    ids = set()
    for z in zones:
        if not isinstance(z, dict) or z.get("kind") not in ("box", "sphere", "extrusion"):
            raise ValueError("Invalid zone shape")
        if z.get("color") not in ("green", "red"):
            raise ValueError("Invalid zone color")
        if "enabled" in z and type(z["enabled"]) is not bool:
            raise ValueError("Invalid zone enabled state")
        if not isinstance(z.get("id"), str) or not 1 <= len(z["id"]) <= 80 or z["id"] in ids:
            raise ValueError("Invalid/duplicate zone ID")
        ids.add(z["id"])
        if not isinstance(z.get("name"), str) or len(z["name"]) > 80:
            raise ValueError("Invalid zone name")

        def vector(key, count, positive=False, z=z):
            v = z.get(key)
            if (
                not isinstance(v, list)
                or len(v) != count
                or any(type(x) not in (int, float) for x in v)
                or not np.isfinite(v).all()
                or np.max(np.abs(v)) > 10000
                or (positive and min(v) <= 0)
            ):
                raise ValueError("Invalid " + key)

        vector("pose_mm_deg", 6)
        if z["kind"] == "box":
            vector("size_mm", 3, True)
        elif z["kind"] == "sphere":
            vector("radius_mm", 1, True)
        else:
            vector("height_mm", 1, True)
            p = z.get("polygon_mm")
            if (
                not isinstance(p, list)
                or not 3 <= len(p) <= 256
                or any(
                    not isinstance(v, list)
                    or len(v) != 2
                    or any(type(x) not in (int, float) for x in v)
                    for v in p
                )
            ):
                raise ValueError("Sketch needs 3–256 vertices")
            p = np.asarray(p, dtype=float)
            if not np.isfinite(p).all() or np.max(abs(p)) > 10000:
                raise ValueError("Invalid sketch coordinates")
            edges = np.roll(p, -1, axis=0) - p
            if np.min(np.linalg.norm(edges, axis=1)) < 0.01:
                raise ValueError("Duplicate sketch vertices")

            def cross(a, b):
                return a[0] * b[1] - a[1] * b[0]

            if abs(sum(cross(a, b) for a, b in zip(p, np.roll(p, -1, axis=0), strict=False))) < 1:
                raise ValueError("Sketch has zero area")
            # Reject intersections/touching between non-neighbouring edges.
            for i in range(len(p)):
                for j in range(i + 1, len(p)):
                    if j == i + 1 or (i == 0 and j == len(p) - 1):
                        continue
                    a, b, c, d = p[i], p[(i + 1) % len(p)], p[j], p[(j + 1) % len(p)]
                    if (
                        max(min(a[0], b[0]), min(c[0], d[0]))
                        <= min(max(a[0], b[0]), max(c[0], d[0]))
                        and max(min(a[1], b[1]), min(c[1], d[1]))
                        <= min(max(a[1], b[1]), max(c[1], d[1]))
                        and cross(b - a, c - a) * cross(b - a, d - a) <= 0
                        and cross(d - c, a - c) * cross(d - c, b - c) <= 0
                    ):
                        raise ValueError("Sketch edges intersect")
    if scene["enabled"] and not any(z["color"] == "green" and z.get("enabled", True) for z in zones):
        raise ValueError("Enabled fence requires a green zone")
    if scene.get("tool") is not None:
        tool = scene["tool"]
        if not isinstance(tool, dict):
            raise ValueError("Invalid tool enclosure")
        validate(
            {
                "version": 1,
                "enabled": False,
                "zones": [{**tool, "id": "tool", "name": "tool", "kind": "box", "color": "green"}],
            }
        )
    return copy.deepcopy(scene)


def revision(scene):
    return hashlib.sha256(
        json.dumps(scene, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


class Zone:
    def __init__(self, spec):
        self.spec = spec
        self.center = np.array(spec["pose_mm_deg"][:3]) / 1000
        self.rot = rotation(spec["pose_mm_deg"][3:])
        self.kind = spec["kind"]
        if self.kind == "box":
            self.half = np.array(spec["size_mm"]) / 2000
        elif self.kind == "sphere":
            self.radius = spec["radius_mm"][0] / 1000
        else:
            self.polygon = np.array(spec["polygon_mm"]) / 1000
            self.halfheight = spec["height_mm"][0] / 2000

    def sdf(self, world):
        """Signed distance to the solid; negative inside, supports concave sketches."""
        p = (np.atleast_2d(world) - self.center) @ self.rot
        if self.kind == "sphere":
            return np.linalg.norm(p, axis=1) - self.radius
        if self.kind == "box":
            d = abs(p) - self.half
            return np.linalg.norm(np.maximum(d, 0), axis=1) + np.minimum(np.max(d, axis=1), 0)
        xy = p[:, :2]
        inside = np.zeros(len(p), dtype=bool)
        dist = np.full(len(p), np.inf)
        for a, b in zip(self.polygon, np.roll(self.polygon, -1, axis=0), strict=False):
            e = b - a
            t = np.clip((xy - a) @ e / (e @ e), 0, 1)
            dist = np.minimum(dist, np.linalg.norm(xy - a - t[:, None] * e, axis=1))
            if b[1] != a[1]:
                inside ^= ((a[1] > xy[:, 1]) != (b[1] > xy[:, 1])) & (
                    xy[:, 0] < (b[0] - a[0]) * (xy[:, 1] - a[1]) / (b[1] - a[1]) + a[0]
                )
        d = np.column_stack([np.where(inside, -dist, dist), abs(p[:, 2]) - self.halfheight])
        return np.linalg.norm(np.maximum(d, 0), axis=1) + np.minimum(np.max(d, axis=1), 0)

    def covers(self, centers, halves, rot, padding):
        if self.kind == "box":
            local = (centers - self.center) @ self.rot
            extent = halves @ abs(rot.T @ self.rot)
            return np.all(abs(local) + extent + padding <= self.half + 1e-12, axis=1)
        radius = np.linalg.norm(halves, axis=1) + padding
        return self.sdf(centers) <= -radius

    def faces(self):
        if self.kind == "box":
            v = CORNERS * self.half
            indices = [
                [0, 1, 3, 2],
                [4, 6, 7, 5],
                [0, 4, 5, 1],
                [2, 3, 7, 6],
                [0, 2, 6, 4],
                [1, 5, 7, 3],
            ]
            faces = [v[x] for x in indices]
        elif self.kind == "sphere":
            faces = []
            for a in np.linspace(-np.pi / 2, np.pi / 2, 13)[:-1]:
                for b in np.linspace(0, 2 * np.pi, 25)[:-1]:
                    faces.append(
                        np.array(
                            [
                                [np.cos(x) * np.cos(y), np.cos(x) * np.sin(y), np.sin(x)]
                                for x, y in [
                                    (a, b),
                                    (a + np.pi / 12, b),
                                    (a + np.pi / 12, b + np.pi / 12),
                                    (a, b + np.pi / 12),
                                ]
                            ]
                        )
                        * self.radius
                    )
        else:
            p = self.polygon
            lower = np.column_stack([p, np.full(len(p), -self.halfheight)])
            upper = lower.copy()
            upper[:, 2] *= -1
            # Concave caps are drawn as outlines by the editor, not false convex fills.
            faces = [
                np.array([lower[i], lower[(i + 1) % len(p)], upper[(i + 1) % len(p)], upper[i]])
                for i in range(len(p))
            ]
        return [f @ self.rot.T + self.center for f in faces]


def box_union_covers(center, half, rot, zones, padding=0):
    """Certify an OBB via exact axis-aligned box subtraction in a common frame.

    This handles shared internal green faces without demanding artificial overlap.
    The OBB's enclosing AABB is conservative for rotated bodies.
    """
    reference = zones[0].rot
    c = center @ reference
    h = half @ abs(rot.T @ reference) + padding
    remaining = [(c - h, c + h)]
    for zone in zones:
        zc = zone.center @ reference
        low, high = zc - zone.half, zc + zone.half
        next_remaining = []
        for a, b in remaining:
            lo, hi = np.maximum(a, low), np.minimum(b, high)
            if np.any(lo >= hi):
                next_remaining.append((a, b))
                continue
            # Disjoint slabs covering AABB minus the removed intersection.
            a, b = a.copy(), b.copy()
            for axis in range(3):
                if a[axis] < lo[axis]:
                    end = b.copy()
                    end[axis] = lo[axis]
                    next_remaining.append((a.copy(), end))
                    a[axis] = lo[axis]
                if hi[axis] < b[axis]:
                    start = a.copy()
                    start[axis] = hi[axis]
                    next_remaining.append((start, b.copy()))
                    b[axis] = hi[axis]
        remaining = next_remaining
        if not remaining:
            return True
        if len(remaining) > 2048:
            return False
    return False


class Fence:
    def __init__(self, scene):
        self.scene = validate(scene)
        self.revision = revision(self.scene)
        self.green = [Zone(z) for z in self.scene["zones"]
                      if z["color"] == "green" and z.get("enabled", True)]
        self.red = [Zone(z) for z in self.scene["zones"]
                    if z["color"] == "red" and z.get("enabled", True)]
        # Zone switches are authoritative; the legacy scene switch is retained
        # only for file compatibility and no longer gates all zones globally.
        self.enabled = bool(self.green or self.red)
        self.box_groups = []
        for zone in self.green:
            if zone.kind != "box":
                continue
            group = next((g for g in self.box_groups if np.array_equal(g[0].rot, zone.rot)), None)
            if group is None:
                self.box_groups.append([zone])
            else:
                group.append(zone)
        self.box_groups = [g for g in self.box_groups if len(g) > 1]

    def check_box(self, center, half, rot, padding=0):
        """Certify every point of an OBB against the union and red solids.

        Subdivision covers the whole solid including its interior; a red sphere
        hidden inside a link is not missed. At 2 mm unresolved cells fail closed.
        """
        if not self.enabled:
            return
        self.check_boxes([("robot", center, half, rot)], padding)

    def check_boxes(self, boxes, padding=0):
        """Certify several OBBs, batching the red-only subdivision path.

        A robot pose produces one OBB per link. Red-zone checks are independent
        for each link, so processing all links at once lets ``Zone.sdf`` handle
        one NumPy array instead of repeatedly entering Python for every link and
        subdivision level. Green-zone certification keeps the original
        per-OBB path because its exact union subtraction depends on orientation.
        """
        if not self.enabled:
            return
        boxes = list(boxes)
        if not boxes:
            return
        if not self.green:
            self._check_red_boxes(boxes, padding)
            return
        for name, center, half, rot in boxes:
            try:
                self._check_box(center, half, rot, padding, name)
            except ValueError as exc:
                raise ValueError(f"{name}: {exc}") from exc

    def _check_red_boxes(self, boxes, padding):
        names = np.asarray([item[0] for item in boxes], dtype=object)
        centers = np.asarray([item[1] for item in boxes], dtype=float)
        halves = np.asarray([item[2] for item in boxes], dtype=float)
        rotations = np.asarray([item[3] for item in boxes], dtype=float)
        roots = np.arange(len(centers))
        visited = np.zeros(len(centers), dtype=int)
        while len(centers):
            np.add.at(visited, roots, 1)
            if np.any(visited > 20000):
                raise ValueError("Fence boundary too complex; increase clearance")
            radii = np.linalg.norm(halves, axis=1) + padding
            safe_red = np.ones(len(centers), dtype=bool)
            for zone in self.red:
                distances = zone.sdf(centers)
                hit = np.flatnonzero(distances <= padding + 1e-10)
                if len(hit):
                    raise ValueError(
                        f"{names[hit[0]]}: Robot collision volume intersects red zone: "
                        f"{zone.spec['name']}"
                    )
                safe_red &= distances > radii + 1e-10
            unresolved = ~safe_red
            if not unresolved.any():
                return
            indices = np.flatnonzero(unresolved)
            if np.any(np.max(halves[indices], axis=1) <= 0.001):
                raise ValueError("Robot volume outside green union or too close to fence boundary")
            centers = centers[indices]
            halves = halves[indices]
            rotations = rotations[indices]
            names = names[indices]
            roots = roots[indices]
            axes = np.argmax(halves, axis=1)
            halves[np.arange(len(halves)), axes] *= 0.5
            offset = np.zeros_like(halves)
            offset[np.arange(len(halves)), axes] = halves[np.arange(len(halves)), axes]
            offset = np.einsum("nij,nj->ni", rotations, offset)
            centers = np.concatenate([centers - offset, centers + offset])
            halves = np.concatenate([halves, halves])
            rotations = np.concatenate([rotations, rotations])
            names = np.concatenate([names, names])
            roots = np.concatenate([roots, roots])

    def _check_box(self, center, half, rot, padding=0, name="robot"):
        centers = np.array([center])
        halves = np.array([half])
        visited = 0
        while len(centers):
            visited += len(centers)
            if visited > 20000:
                raise ValueError("Fence boundary too complex; increase clearance")
            radii = np.linalg.norm(halves, axis=1) + padding
            safe_red = np.ones(len(centers), dtype=bool)
            for zone in self.red:
                d = zone.sdf(centers)
                if np.any(d <= padding + 1e-10):
                    raise ValueError(
                        "Robot collision volume intersects red zone: " + zone.spec["name"]
                    )
                safe_red &= d > radii + 1e-10
            covered = np.ones(len(centers), dtype=bool) if not self.green else np.zeros(len(centers), dtype=bool)
            if self.green:
                inside_union = np.zeros(len(centers), dtype=bool)
                for zone in self.green:
                    inside_union |= zone.sdf(centers) <= 1e-12
                if not inside_union.all():
                    raise ValueError("Robot volume outside green union")
                for zone in self.green:
                    covered |= zone.covers(centers, halves, rot, padding)
            for i in np.flatnonzero(~covered):
                for group in self.box_groups:
                    if box_union_covers(centers[i], halves[i], rot, group, padding):
                        covered[i] = True
                        break
            unresolved = ~(covered & safe_red)
            if not unresolved.any():
                return
            centers, halves = centers[unresolved], halves[unresolved]
            if np.any(np.max(halves, axis=1) <= 0.001):
                raise ValueError("Robot volume outside green union or too close to fence boundary")
            axes = np.argmax(halves, axis=1)
            halves[np.arange(len(halves)), axes] *= 0.5
            offset = np.zeros_like(halves)
            offset[np.arange(len(halves)), axes] = halves[np.arange(len(halves)), axes]
            offset = offset @ rot.T
            centers = np.concatenate([centers - offset, centers + offset])
            halves = np.concatenate([halves, halves])
