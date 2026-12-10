"""Editable 2D primitives and explicit outer-contour construction, in millimetres."""

import copy
import math

import numpy as np
from shapely import LineString, Polygon, get_parts, polygonize_full, unary_union


def box_to_extrusion(zone):
    z = copy.deepcopy(zone)
    if z["kind"] == "box":
        x, y, h = z.pop("size_mm")
        z.update(
            kind="extrusion",
            height_mm=[h],
            polygon_mm=[[-x / 2, -y / 2], [x / 2, -y / 2], [x / 2, y / 2], [-x / 2, y / 2]],
        )
    return z


def primitive_points(item):
    """Return a flattened boundary; curves become explicit polygonal geometry."""
    kind = item["kind"]
    if kind in ("polygon", "line"):
        return np.asarray(item["points"], dtype=float)
    if kind == "pen":
        nodes = item["nodes"]
        points = []
        pairs = list(zip(nodes, nodes[1:], strict=False))
        if item.get("closed") and len(nodes) > 2:
            pairs.append((nodes[-1], nodes[0]))
        for a, b in pairs:
            p, q = np.array(a["point"]), np.array(b["point"])
            ha, hb = np.array(a["handle"]), np.array(b["handle"])
            count = 12 if np.linalg.norm(ha) + np.linalg.norm(hb) > 0 else 1
            for t in np.linspace(0, 1, count, endpoint=False):
                points.append(
                    (1 - t) ** 3 * p
                    + 3 * (1 - t) ** 2 * t * (p + ha)
                    + 3 * (1 - t) * t * t * (q - hb)
                    + t**3 * q
                )
        if nodes and not item.get("closed"):
            points.append(nodes[-1]["point"])
        return np.asarray(points, dtype=float).reshape(-1, 2)
    a, b = np.asarray(item["points"], dtype=float)
    lo, hi = np.minimum(a, b), np.maximum(a, b)
    if kind == "rectangle":
        return np.array([[lo[0], lo[1]], [hi[0], lo[1]], hi, [lo[0], hi[1]]])
    center, half = (lo + hi) / 2, (hi - lo) / 2
    if kind == "ellipse":
        angles = np.linspace(0, 2 * math.pi, 64, endpoint=False)
        return center + np.column_stack((np.cos(angles), np.sin(angles))) * half
    if kind == "rounded":
        radius = min(half) * 0.4
        points = []
        for cx, cy, start in [
            (hi[0] - radius, hi[1] - radius, 0),
            (lo[0] + radius, hi[1] - radius, 90),
            (lo[0] + radius, lo[1] + radius, 180),
            (hi[0] - radius, lo[1] + radius, 270),
        ]:
            for angle in np.radians(np.linspace(start, start + 90, 9)):
                points.append([cx + radius * np.cos(angle), cy + radius * np.sin(angle)])
        return np.array(points)
    raise ValueError("Unknown sketch tool")


def is_closed(item):
    return item["kind"] not in ("line", "pen") or item.get("closed", False)


def outer_contour(items):
    """Node all boundaries, polygonize, merge, then keep ONE exterior ring.

    Interior holes are deliberately filled (the requested outermost region).
    Disconnected areas/point-only contact/open external strokes fail explicitly.
    Never use a convex hull or bridge gaps to make invalid work appear valid.
    """
    if not items or len(items) > 128:
        raise ValueError("empty")
    lines = []
    for item in items:
        points = primitive_points(item)
        if len(points) < 2 or not np.isfinite(points).all() or np.max(abs(points)) > 10000:
            raise ValueError("invalid")
        if is_closed(item):
            if len(points) < 3:
                raise ValueError("invalid")
            poly = Polygon(points)
            if not poly.is_valid or poly.area < 1:
                raise ValueError("invalid")
            points = np.vstack((points, points[0]))
        if LineString(points).length < 0.01:
            raise ValueError("invalid")
        lines.append(LineString(points))
    noded = unary_union(lines)
    polygons, cuts, dangles, invalid = polygonize_full(get_parts(noded))
    if not invalid.is_empty or polygons.is_empty:
        raise ValueError("open")
    merged = unary_union(get_parts(polygons))
    if merged.geom_type != "Polygon" or not merged.is_valid:
        raise ValueError("disconnected")
    outer = Polygon(merged.exterior)
    # Interior construction lines are okay; exterior unclosed strokes are not.
    if any(not outer.covers(edge) for group in (cuts, dangles) for edge in get_parts(group)):
        raise ValueError("open")
    ring = np.asarray(outer.exterior.coords[:-1])
    # Remove exactly collinear nodes only, never approximate or enlarge the region.
    keep = []
    for i, p in enumerate(ring):
        a, b = p - ring[i - 1], ring[(i + 1) % len(ring)] - p
        if abs(a[0] * b[1] - a[1] * b[0]) > 1e-8:
            keep.append(p.tolist())
    if not 3 <= len(keep) <= 256:
        raise ValueError("complex")
    return keep


def move_item(item, delta):
    result = copy.deepcopy(item)
    if item["kind"] == "pen":
        for node in result["nodes"]:
            node["point"] = (np.array(node["point"]) + delta).tolist()
    else:
        result["points"] = (np.array(result["points"]) + delta).tolist()
    return result
