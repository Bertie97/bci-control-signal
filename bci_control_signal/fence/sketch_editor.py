"""Qt sketch surface; geometry is in millimetres independently of view size."""
import copy
import numpy as np
from matplotlib.figure import Figure
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from shapely import LineString, Point, Polygon
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QPushButton
from bci_control_signal.qt_ui import RoundedComboBox
from .sketch_geometry import is_closed, move_item, outer_contour, primitive_points


class SketchEditor(QWidget):
    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.zone_id = self.selected = self.drag = self.pen = None
        self.items, self.history, self.states = [], [], {}
        self.dirty, self.span = False, 1000
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.tool = RoundedComboBox()
        for code, zh in [('select','选择'),('rectangle','矩形'),('ellipse','椭圆'),('rounded','圆角矩形'),('line','线段'),('pen','钢笔')]:
            self.tool.addItem(host.tr(zh, code.title()), code)
        row.addWidget(self.tool)
        for zh,en,fn in [('撤销','Undo',self.undo),('删除','Delete',self.delete),('清空','Clear',self.clear),('确认轮廓','Confirm contour',self.confirm)]:
            btn=QPushButton(host.tr(zh,en)); row.addWidget(btn); btn.clicked.connect(fn)
        self.canvas = FigureCanvasQTAgg(Figure(figsize=(4,3)))
        self.canvas.figure.subplots_adjust(left=.16,right=.96,bottom=.13,top=.96)
        self.ax = self.canvas.figure.subplots()
        layout.addWidget(self.canvas)
        self.tool.currentIndexChanged.connect(self.cancel_pen)
        for name,fn in [('button_press_event',self.press),('motion_notify_event',self.motion),('button_release_event',self.release)]:
            self.canvas.mpl_connect(name,lambda e,fn=fn: fn(e) if e.inaxes is self.ax or fn==self.release else None)
        self.canvas.mpl_connect('scroll_event',lambda e:self.zoom(.8 if e.button=='up' else 1.25))

    @property
    def scale(self):
        return max(1, self.ax.bbox.width) / self.span

    def world(self,event):
        return np.array([event.xdata,event.ydata])

    def draw(self):
        self.ax.clear()
        self.ax.set_aspect('equal'); self.ax.set_xlim(-self.span/2,self.span/2); self.ax.set_ylim(-self.span/2,self.span/2)
        self.ax.grid(True,alpha=.3)
        for i,item in enumerate(self.items if self.zone_id else []):
            p=primitive_points(item)
            if not len(p): continue
            if is_closed(item): p=np.vstack([p,p[0]])
            self.ax.plot(*p.T,color='#008874' if i==self.selected else '#52686a')
            if i==self.selected:
                anchors=[n['point'] for n in item['nodes']] if item['kind']=='pen' else item['points']
                self.ax.scatter(*np.asarray(anchors).T,s=20)
        self.canvas.draw_idle()

    def remember(self):
        if self.zone_id:
            self.states[self.zone_id] = copy.deepcopy(
                (self.items, self.history, self.dirty, self.span)
            )

    def load(self, zone):
        new_id = zone["id"] if zone and zone["kind"] == "extrusion" else None
        if new_id == self.zone_id:
            return
        self.remember()
        self.zone_id = new_id
        self.selected = self.drag = self.pen = None
        if new_id:
            if new_id in self.states:
                self.items, self.history, self.dirty, self.span = copy.deepcopy(self.states[new_id])
            else:
                self.items = copy.deepcopy(
                    zone.get("sketch_entities")
                    or [{"kind": "polygon", "points": zone["polygon_mm"]}]
                )
                self.history, self.dirty = [], False
                extent = np.max(np.abs(zone["polygon_mm"])) * 2.5
                self.span = max(200.0, float(extent))
        self.draw()

    def pending(self):
        self.remember()
        live = {z["id"] for z in self.host.scene["zones"] if z["kind"] == "extrusion"}
        return any(value[2] for key, value in self.states.items() if key in live)

    def snapshot(self):
        self.history.append(copy.deepcopy((self.items, self.dirty)))
        self.history = self.history[-40:]
        self.dirty = True

    def snap(self, point):
        grid = self.grid_spacing()
        point = np.round(point / grid) * grid
        for item in self.items:
            points = (
                [n["point"] for n in item["nodes"]] if item["kind"] == "pen" else item["points"]
            )
            for p in points:
                if np.linalg.norm((point - p) * self.scale) < 10:
                    return np.array(p, dtype=float)
        return point

    def set_tool(self, tool):
        self.tool.setCurrentIndex(self.tool.findData(tool))
        self.cancel_pen()

    def grid_spacing(self):
        # Keep grid lines legible while preserving useful snap precision when zoomed in.
        raw = max(1.0, 42.0 / self.scale)
        power = 10 ** np.floor(np.log10(raw))
        normalized = raw / power
        return float((1 if normalized < 2 else 2 if normalized < 5 else 5) * power)

    def press(self, event):
        self.canvas.setFocus()
        point = self.world(event)
        mode = self.tool.currentData()
        point = self.snap(point)
        # Existing handles always win, regardless of the active creation tool.
        if self.selected is not None and self.selected < len(self.items):
            item = self.items[self.selected]
            anchors = [n["point"] for n in item["nodes"]] if item["kind"] == "pen" else item["points"]
            for i, p in enumerate(anchors):
                if np.linalg.norm((point - p) * self.scale) < 12:
                    self.snapshot()
                    self.drag = ("anchor", point, copy.deepcopy(item), i)
                    return
        if mode == "select":
            # Corner handles change primitive bounds; pen anchors can also be moved.
            if self.selected is not None and self.selected < len(self.items):
                item = self.items[self.selected]
                anchors = (
                    [n["point"] for n in item["nodes"]] if item["kind"] == "pen" else item["points"]
                )
                if item["kind"] == "pen":
                    for i, node in enumerate(item["nodes"]):
                        end = np.array(node["point"]) + node["handle"]
                        if (
                            np.linalg.norm(node["handle"]) > 0
                            and np.linalg.norm((point - end) * self.scale) < 9
                        ):
                            self.snapshot()
                            self.drag = ("handle", point, copy.deepcopy(item), i)
                            return
                for i, p in enumerate(anchors):
                    if np.linalg.norm((point - p) * self.scale) < 10:
                        self.snapshot()
                        self.drag = ("anchor", point, copy.deepcopy(item), i)
                        return
            self.selected = None
            for i in reversed(range(len(self.items))):
                item = self.items[i]
                points = primitive_points(item)
                if len(points) < 2:
                    continue
                line = LineString(points)
                inside = (
                    len(points) > 2 and is_closed(item) and Polygon(points).covers(Point(point))
                )
                if inside or line.distance(Point(point)) * self.scale < 8:
                    self.selected = i
                    self.snapshot()
                    self.drag = ("move", point, copy.deepcopy(item), None)
                    break
            self.draw()
            return
        if mode == "pen":
            if self.pen is not None and self.pen < len(self.items):
                item = self.items[self.pen]
                if (
                    len(item["nodes"]) >= 3
                    and np.linalg.norm((point - item["nodes"][0]["point"]) * self.scale) < 12
                ):
                    self.snapshot()
                    item["closed"] = True
                    self.pen = None
                    self.draw()
                    return
                self.snapshot()
            else:
                self.snapshot()
                self.items.append({"kind": "pen", "nodes": [], "closed": False})
                self.pen = len(self.items) - 1
                item = self.items[self.pen]
            item["nodes"].append({"point": point.tolist(), "handle": [0.0, 0.0]})
            self.selected = self.pen
            self.drag = ("pen", point, None, None)
        else:
            self.snapshot()
            self.items.append({"kind": mode, "points": [point.tolist(), point.tolist()]})
            self.selected = len(self.items) - 1
            self.drag = ("new", point, None, None)
        self.draw()

    def motion(self, event):
        if self.drag is None or self.selected is None:
            return
        action, start, original, index = self.drag
        point = self.snap(self.world(event))
        if action == "move":
            self.items[self.selected] = move_item(original, point - start)
        elif action == "handle":
            item = copy.deepcopy(original)
            item["nodes"][index]["handle"] = (point - item["nodes"][index]["point"]).tolist()
            self.items[self.selected] = item
        elif action == "anchor":
            item = copy.deepcopy(original)
            if item["kind"] == "pen":
                item["nodes"][index]["point"] = point.tolist()
            else:
                item["points"][index] = point.tolist()
            self.items[self.selected] = item
        elif action == "pen":
            self.items[self.selected]["nodes"][-1]["handle"] = (point - start).tolist()
        else:
            point = self.snap(point)
            if event.key == "shift" and self.tool.currentData() in ("rectangle", "rounded", "ellipse"):
                delta = point - start
                point = start + np.where(delta < 0, -1, 1) * max(abs(delta))
            else:
                point = self.snap(point)
            self.items[self.selected]["points"][1] = point.tolist()
        self.draw()

    def release(self, _event):
        if self.drag and self.drag[0] == "new":
            item = self.items[self.selected]
            if np.linalg.norm(np.diff(item["points"], axis=0)) * self.scale < 3:
                self.items.pop(self.selected)
                self.selected = None
        if self.history and self.items == self.history[-1][0]:
            self.items, self.dirty = self.history.pop()
        self.drag = None
        self.remember()
        self.draw()

    def cancel_pen(self):
        self.pen = self.drag = None
        self.draw()
        return "break"

    def undo(self):
        if self.history:
            self.items, self.dirty = self.history.pop()
        self.selected = self.pen = self.drag = None
        self.remember()
        self.draw()

    def clear(self):
        self.snapshot()
        self.items = []
        self.selected = self.pen = None
        self.draw()

    def delete(self):
        if self.selected is not None and self.selected < len(self.items):
            self.snapshot()
            self.items.pop(self.selected)
        self.selected = self.pen = None
        self.draw()

    def confirm(self):
        if not self.zone_id:
            return
        try:
            polygon = outer_contour(self.items)
            self.host.confirm_sketch(polygon, self.items)
        except ValueError as exc:
            messages = {
                "empty": (
                    "请先绘制轮廓（最多128个图形）。",
                    "Draw a contour first (up to 128 shapes).",
                ),
                "invalid": (
                    "存在退化、自交或无效图形，请修改。",
                    "Fix degenerate, crossing or invalid shapes.",
                ),
                "open": (
                    "边界未闭合；请连接线段端点或闭合钢笔路径。",
                    "Open boundary: join endpoints or close the pen path.",
                ),
                "disconnected": (
                    "存在分离或仅点接触的区域，请重叠或连接。",
                    "Separate or point-touching regions: overlap or connect them.",
                ),
                "complex": (
                    "轮廓超过256个顶点，请减少图形。",
                    "Contour exceeds 256 vertices; reduce complexity.",
                ),
            }
            self.host.error(self.host.tr(*messages.get(str(exc), (str(exc), str(exc)))))
            return
        self.dirty = False
        self.pen = None
        self.remember()
        self.draw()

    def zoom(self, factor):
        self.span = min(20000.0, max(20.0, self.span * factor))
        self.draw()
        return "break"

