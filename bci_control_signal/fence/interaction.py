"""Surface picking and direct manipulation of fence drafts; never sends robot commands."""

import copy

import numpy as np
from mpl_toolkits.mplot3d import proj3d
from shapely import Point, Polygon, constrained_delaunay_triangles

from .geometry import rotation, validate
from .sketch_geometry import box_to_extrusion


def cap_faces(zone):
    """Triangulate concave caps without filling outside the actual polygon."""
    if zone["kind"] != "extrusion":
        return []
    polygon = Polygon(zone["polygon_mm"])
    triangles = constrained_delaunay_triangles(polygon)
    rot = rotation(zone["pose_mm_deg"][3:])
    center = np.array(zone["pose_mm_deg"][:3])
    half = zone["height_mm"][0] / 2
    result = []
    for triangle in triangles.geoms:
        xy = np.asarray(triangle.exterior.coords)[:3]
        for z in (-half, half):
            result.append(np.column_stack((xy, np.full(3, z))) @ rot.T + center)
    return result


def ray_hit(zone, origin, direction):
    """Nearest positive ray intersection, in mm, with exact extruded polygon/sphere."""
    z = box_to_extrusion(zone)
    center = np.asarray(z["pose_mm_deg"][:3])
    rot = rotation(z["pose_mm_deg"][3:])
    o, d = rot.T @ (origin - center), rot.T @ direction
    if z["kind"] == "sphere":
        r = z["radius_mm"][0]
        b = np.dot(o, d)
        discriminant = b * b - (np.dot(o, o) - r * r)
        if discriminant < 0:
            return None
        roots = [-b - np.sqrt(discriminant), -b + np.sqrt(discriminant)]
        valid = [float(t) for t in roots if t > 0]
        return (min(valid), "radius") if valid else None
    half = z["height_mm"][0] / 2
    polygon = Polygon(z["polygon_mm"])
    hits = []
    if abs(d[2]) > 1e-10:
        for level, surface in ((half, "height"), (-half, "move")):
            t = (level - o[2]) / d[2]
            p = o + t * d
            if t > 0 and polygon.covers(Point(p[:2])):
                hits.append((float(t), surface))
    points = np.array(z["polygon_mm"])
    for a, b in zip(points, np.roll(points, -1, axis=0), strict=True):
        edge = b - a
        matrix = np.column_stack((d[:2], -edge))
        if abs(np.linalg.det(matrix)) < 1e-10:
            continue
        t, u = np.linalg.solve(matrix, a - o[:2])
        if t > 0 and 0 <= u <= 1 and abs(o[2] + t * d[2]) <= half:
            hits.append((float(t), "move"))
    return min(hits) if hits else None


class GraphicalEditing:
    def project(self, point):
        x, y, _ = proj3d.proj_transform(*point, self.ax.get_proj())
        return self.ax.transData.transform((x, y))

    def unproject(self, point, depth, inverse=None):
        xy = self.ax.transData.inverted().transform(point)
        inverse = np.linalg.inv(self.ax.get_proj()) if inverse is None else inverse
        homogeneous = inverse @ np.array([xy[0], xy[1], depth, 1.0])
        return homogeneous[:3] / homogeneous[3]

    def draw_handles(self):
        # A center grip makes translation unambiguous even when the whole sphere
        # surface is reserved for radius editing or a cap fills the view.
        zone = next((z for z in self.scene["zones"] if z["id"] == self.selected), None)
        if zone:
            center = zone["pose_mm_deg"][:3]
            self.ax.scatter(
                *center,
                marker="+",
                s=220,
                linewidths=3,
                color="#163f51",
                depthshade=False,
                zorder=1002,
            )

    def pointer_down(self, event):
        if event.button not in (1, 3) or event.x is None or event.y is None:
            return
        point = np.array([event.x, event.y], dtype=float)
        if event.button == 3 or event.inaxes != self.ax:
            self.drag = dict(action="orbit", start=point, view=(self.ax.elev, self.ax.azim))
            return
        inverse = np.linalg.inv(self.ax.get_proj())
        origin = self.unproject(point, -100, inverse)
        far = self.unproject(point, -0.001, inverse)
        direction = far - origin
        direction /= np.linalg.norm(direction)
        selected = next((z for z in self.scene["zones"] if z["id"] == self.selected), None)
        hit = None
        center_grip = False
        if selected and np.linalg.norm(self.project(selected["pose_mm_deg"][:3]) - point) < 13:
            hit = (0, "move", selected)
            center_grip = True
        else:
            for zone in self.scene["zones"]:
                result = ray_hit(zone, origin, direction)
                if result and (hit is None or result[0] < hit[0]):
                    hit = (*result, zone)
        if hit is None:
            self.drag = dict(action="orbit", start=point, view=(self.ax.elev, self.ax.azim))
            return
        _, action, zone = hit
        # A side drag on an extrusion edits its XY sketch scale in place.
        # The center grip remains a normal move handle.
        if not center_grip and action == "move" and zone.get("kind") == "extrusion" and zone.get("polygon_mm"):
            action = "scale"
        self.list.selection_set(zone["id"])
        self.select()
        self.draw()
        center = np.array(zone["pose_mm_deg"][:3], dtype=float)
        _, _, depth = proj3d.proj_transform(*center, self.ax.get_proj())
        inverse = np.linalg.inv(self.ax.get_proj())
        screen_center = self.project(center)
        self.drag = dict(
            action=action,
            start=point,
            original=copy.deepcopy(zone),
            depth=depth,
            inverse=inverse,
            center_screen=screen_center,
            start_world=self.unproject(point, depth, inverse),
        )
        if action == "height":
            axis = rotation(zone["pose_mm_deg"][3:])[:, 2]
            vector = self.project(center + axis * 100) - screen_center
            self.drag.update(axis=axis, vector=vector)
        elif action == "scale":
            self.drag["start_radius"] = max(
                1.0, float(np.linalg.norm(self.drag["start_world"][:2] - center[:2]))
            )

    def pointer_move(self, event):
        if self.drag is None or event.x is None or event.y is None:
            return
        drag = self.drag
        point = np.array([event.x, event.y], dtype=float)
        delta = point - drag["start"]
        if drag["action"] == "orbit":
            elev, azim = drag["view"]
            self.ax.view_init(np.clip(elev - delta[1] * 0.35, -89.9, 89.9), azim - delta[0] * 0.35)
            self.canvas.draw_idle()
            return
        zone = copy.deepcopy(drag["original"])
        action = drag["action"]
        world = self.unproject(point, drag["depth"], drag["inverse"])
        if action == "move":
            zone["pose_mm_deg"][:3] = (
                np.array(zone["pose_mm_deg"][:3]) + world - drag["start_world"]
            ).tolist()
        elif action == "scale":
            center = np.asarray(zone["pose_mm_deg"][:2], dtype=float)
            current = max(1.0, float(np.linalg.norm(world[:2] - center)))
            factor = np.clip(current / drag["start_radius"], 0.05, 20.0)
            polygon = np.asarray(drag["original"]["polygon_mm"], dtype=float)
            # Polygon coordinates are local to the extrusion center; keep that
            # center (the three-dimensional cross grip) fixed while scaling XY.
            zone["polygon_mm"] = (polygon * factor).tolist()
        elif action == "radius":
            # Convert radial screen displacement at the center depth to millimetres.
            center = np.array(zone["pose_mm_deg"][:3])
            change = np.linalg.norm(world - center) - np.linalg.norm(drag["start_world"] - center)
            zone["radius_mm"][0] = max(5.0, float(zone["radius_mm"][0] + change))
        elif action == "height":
            vector = drag["vector"]
            if np.dot(vector, vector) >= 4:
                change = float(np.dot(delta, vector) / np.dot(vector, vector) * 100)
            else:
                # Top-down view: axis projects to zero, use vertical pixel motion.
                # One 100 mm screen-plane segment gives the current zoom scale.
                scale = (
                    np.linalg.norm(
                        self.unproject(drag["start"] + [0, 100], drag["depth"], drag["inverse"])
                        - drag["start_world"]
                    )
                    / 100
                )
                change = float(delta[1] * scale)
            old = zone["height_mm"][0]
            height = max(10.0, old + change)
            zone["height_mm"][0] = height
            # Keep the bottom face anchored while dragging only the top face.
            zone["pose_mm_deg"][:3] = (
                np.array(zone["pose_mm_deg"][:3]) + drag["axis"] * (height - old) / 2
            ).tolist()
        try:
            validate({"version": 1, "enabled": False, "zones": [zone]})
        except ValueError:
            return
        self.scene["zones"] = [
            zone if old["id"] == zone["id"] else old for old in self.scene["zones"]
        ]
        self.select()
        self.draw()

    def pointer_up(self, _event):
        self.drag = None

    def toggle_precision(self):
        if self.precision.winfo_manager():
            self.precision.pack_forget()
            self.basic_form.pack(fill="x", pady=10, before=self.precision_button)
        else:
            self.basic_form.pack_forget()
            self.precision.pack(fill="x", after=self.precision_button)

    def quick_add(self, kind):
        self.new()
        self.kind.set("extrusion" if kind == "box" else kind)
        if kind in ("box", "extrusion"):
            self.polygon = [[-200.0, -150.0], [200.0, -150.0], [200.0, 150.0], [-200.0, 150.0]]
            self.fields["height_mm"][0][0].set("400")
        for var, value in zip(self.fields["pose_mm_deg"][0], [0, 0, 500, 0, 0, 0], strict=True):
            var.set(str(value))
        self.update()
        self.select()
        self.draw()
