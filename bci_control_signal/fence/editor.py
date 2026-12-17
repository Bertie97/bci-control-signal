"""Qt draft editor. Only Apply validates, persists and publishes the scene."""
import copy
import json
import time
import uuid
from pathlib import Path

import numpy as np
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from mpl_toolkits.mplot3d.art3d import Line3DCollection, Poly3DCollection
from PySide6.QtCore import QSignalBlocker, QTimer, Qt
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import QListWidget, QListWidgetItem, QFrame, QGridLayout, QSizePolicy, QToolButton
from matplotlib.ticker import MaxNLocator
from PySide6.QtWidgets import (QCheckBox, QDialog, QDoubleSpinBox, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QTabWidget, QVBoxLayout, QWidget)
from bci_control_signal.qt_ui import RoundedComboBox, ASSETS
from .geometry import Zone, validate, revision
from .interaction import GraphicalEditing, cap_faces
from .sketch_editor import SketchEditor
from .sketch_geometry import box_to_extrusion


def workspace_rings(frame):
    if frame is None:
        return []
    section, _, occupied, _ = frame
    angle = np.linspace(0, 2*np.pi, 49)
    unit = np.column_stack((np.cos(angle), np.sin(angle)))
    step = section['resolution'] * 1000
    rings = []
    for row in range(0, len(occupied), max(1, len(occupied)//14)):
        height = section['z_origin'] * 1000 + row * step
        for edge in np.flatnonzero(np.diff(np.r_[False, occupied[row], False])):
            if edge:
                rings.append(np.column_stack((edge * step * unit, np.full(len(unit), height))))
    return rings


def draft_classification(zone, boxes):
    """Return the draft role and partial-overlap highlight; never authorize motion."""
    if not boxes:
        return None, False
    vertices = np.asarray([b['vertices_mm'] for b in boxes]) / 1000
    inside = zone.sdf(vertices.reshape(-1, 3)) <= 0
    if inside.all():
        return 'green', False
    centers = np.asarray([b.get('center_mm', v.mean(axis=0)*1000) for b,v in zip(boxes,vertices)]) / 1000
    if inside.any() or (zone.sdf(centers) <= 0).any():
        return None, True
    return 'red', False


class ZoneSelector(QListWidget):
    def selection_set(self, key):
        for i in range(self.count()):
            if self.item(i).data(Qt.ItemDataRole.UserRole) == key:
                self.setCurrentRow(i)
                return


class FenceEditor(QDialog, GraphicalEditing):
    def __init__(self, parent, scene, apply, telemetry, language, workspace=None):
        super().__init__(parent)
        self.tr = language.translate
        self.scene = validate(scene)
        self.scene['zones'] = [box_to_extrusion(z) for z in self.scene['zones']]
        self.apply, self.telemetry = apply, telemetry
        self.workspace = workspace
        self.drag = self.selected = None
        self.loading = True
        self.setWindowTitle(self.tr('三维围栏','3D fence'))
        self.applied_revision = revision(scene)
        self.resize(1540,1050)
        self.setStyleSheet('QDialog {background:#e7f3f4;} QFrame#panel {background:white;border:1px solid #cce2e4;border-radius:8px;} QLabel,QPushButton,QCheckBox,QListWidget,QLineEdit,QComboBox,QToolButton {color:#104b53;font-size:17px;} QPushButton,QToolButton {min-height:26px;} QToolButton {background:white;border:1px solid #cce2e4;border-radius:6px;} QTabWidget::pane {border:0;background:white;}')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18,16,18,18); layout.setSpacing(12)
        header = QHBoxLayout(); layout.addLayout(header)
        logo = QLabel(); pix = QPixmap(str(ASSETS/'active-intelligence-lockup.png')); ratio=self.devicePixelRatioF()
        pix=pix.scaledToHeight(round(42*ratio),Qt.TransformationMode.SmoothTransformation); pix.setDevicePixelRatio(ratio); logo.setPixmap(pix); header.addWidget(logo)
        title=QLabel(self.windowTitle()); title.setStyleSheet('font-size:20pt;'); header.addWidget(title); header.addStretch()
        def button(layout,zh,en,fn):
            b=QPushButton(self.tr(zh,en)); b.setAutoDefault(False); layout.addWidget(b); b.clicked.connect(fn); return b
        button(header,'末端附件','Tool enclosure',self.tool)
        button(header,'适应视图','Fit view',self.fit)
        button(header,'保存并应用','Save & apply',self.commit)
        self.status=QLabel(); self.status.setWordWrap(True); layout.addWidget(self.status)
        body=QHBoxLayout(); layout.addLayout(body,1)
        def panel(stretch):
            frame=QFrame(); frame.setObjectName('panel'); body.addWidget(frame,stretch)
            box=QVBoxLayout(frame); box.setContentsMargins(20,20,20,20); return box
        side=panel(1); view=panel(2)
        self.list=ZoneSelector(); self.list.setFixedHeight(118); side.addWidget(self.list)
        row=QHBoxLayout(); side.addLayout(row)
        button(row,'左侧默认','Default left side',self.left_default)
        button(row,'球 +','Sphere +',lambda:self.add('sphere'))
        button(row,'拉伸 +','Extrusion +',lambda:self.add('extrusion'))
        row.addStretch(); button(side,'删除选中区域','Delete selected',self.remove)
        self.tabs = QTabWidget(); self.tabs.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Expanding); view.addWidget(self.tabs,1)
        self.canvas = FigureCanvasQTAgg(Figure())
        self.ax = self.canvas.figure.add_subplot(projection='3d')
        self.canvas.figure.subplots_adjust(left=0.02, right=0.94, bottom=0.05, top=0.98)
        self.tabs.addTab(self.canvas,'3D')
        self.sketch = SketchEditor(self); self.tabs.addTab(self.sketch,'XY')
        self.canvas.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Expanding)
        self.plot_title=QLabel(); view.addWidget(self.plot_title)
        def note(box,zh,en):
            label=QLabel(self.tr(zh,en)); label.setWordWrap(True); box.addWidget(label)
        note(view,'拖对象编辑 · 拖空白旋转 · 滚轮缩放','Drag object: edit · Drag empty space: orbit · Scroll: zoom')
        attrs=QFormLayout(); side.addLayout(attrs)
        self.name=QLineEdit('Zone 1'); attrs.addRow(self.tr('名称','Name'),self.name)
        self.color=RoundedComboBox(); self.color.addItems([self.tr('绿区 · 允许','Green · Allow'),self.tr('红区 · 禁止','Red · Forbid')]); attrs.addRow(self.tr('区域','Zone'),self.color)
        self.kind=RoundedComboBox(); self.kind.addItems([self.tr('球体','Sphere'),self.tr('草图拉伸','Sketch extrusion')]); attrs.addRow(self.tr('构型','Shape'),self.kind)
        self.enabled=QPushButton(self.tr('启用此区域 / Enable this zone','Enable this zone')); self.enabled.setCheckable(True); self.enabled.setAutoDefault(False); self.enabled.setStyleSheet('QPushButton:checked {background:#c7ebe5;border-color:#008e85;}'); side.addWidget(self.enabled)
        exact=QToolButton(); exact.setText(self.tr('精确数值','Exact values')); exact.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon); exact.setArrowType(Qt.ArrowType.DownArrow); exact.setCheckable(True); exact.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed); side.addWidget(exact)
        exact.toggled.connect(lambda show: exact.setArrowType(Qt.ArrowType.UpArrow if show else Qt.ArrowType.DownArrow))
        precision=QWidget(); side.addWidget(precision); precision.hide(); exact.toggled.connect(precision.setVisible)
        self.fields=[]
        fields=QGridLayout(precision)
        for i,label in enumerate(('X mm','Y mm','Z mm','Rx °','Ry °','Rz °','R / H mm')):
            form=QFormLayout(); fields.addLayout(form,i//3,i%3); field=QDoubleSpinBox(); field.setRange(-10000,10000); field.setDecimals(3); form.addRow(label,field); self.fields.append(field)
            field.valueChanged.connect(self.edit)
        self.fields[-1].setMinimum(.001)
        self.name.textEdited.connect(self.edit); self.enabled.toggled.connect(self.edit); self.color.currentIndexChanged.connect(self.edit)
        note(side,'拖动对象平移；顶面调高度，球面调半径。中心十字用于平移。','Drag to move; top face: height; sphere: radius. Center cross: move.')
        note(side,'包围体覆盖基座及URDF连杆；不含未建模的夹爪/附件。','Enclosures cover the base and URDF links; unmodelled grippers/tools are excluded.')
        side.addStretch(); self.kind.currentIndexChanged.connect(self.change_shape)
        self.list.currentRowChanged.connect(self.select)
        for name,fn in [('button_press_event',self.pointer_down),('motion_notify_event',self.pointer_move),('button_release_event',self.pointer_up),('scroll_event',self.zoom)]: self.canvas.mpl_connect(name,fn)
        self.refresh(); timer=QTimer(self); timer.timeout.connect(self.draw); timer.start(500)

    def zone(self):
        return next((z for z in self.scene['zones'] if z['id']==self.selected),None)

    def select(self,*_):
        item=self.list.currentItem(); self.selected=item.data(Qt.ItemDataRole.UserRole) if item else None; z=self.zone()
        self.loading=True
        for w in [self.name,self.enabled,self.color,self.kind,*self.fields]: w.setEnabled(bool(z))
        self.kind.setCurrentIndex(int(not z or z['kind']=='extrusion'))
        if z:
            self.name.setText(z['name']); self.color.setCurrentIndex(int(z['color']=='red')); self.enabled.setChecked(z.get('enabled',True))
            for field,v in zip(self.fields,z['pose_mm_deg']+z.get('height_mm',z.get('radius_mm',[]))): field.setValue(v)
        if not z: self.name.setText('Zone 1'); self.enabled.setChecked(False)
        self.loading=False; self.sketch.load(z); sketch=bool(z and z['kind']=='extrusion'); self.tabs.setTabEnabled(1,sketch); self.tabs.tabBar().setVisible(sketch)
        if not sketch: self.tabs.setCurrentIndex(0)
        self.draw()

    def refresh(self):
        key=self.selected; self.list.blockSignals(True); self.list.clear()
        for z in self.scene['zones']:
            item=QListWidgetItem(self.list); item.setData(Qt.ItemDataRole.UserRole,z['id']); self.paint_item(item,z)
        self.list.setCurrentRow(0); self.list.selection_set(key); self.list.blockSignals(False); self.select()

    @staticmethod
    def paint_item(item,z):
        green=z['color']=='green'; item.setText(('● ' if green else '■ ')+z['name']); item.setForeground(QColor('#008e65' if green else '#c84b50'))

    def change_shape(self,index):
        z=self.zone()
        if self.loading or not z: return
        if self.sketch.pending():
            self.select(); self.error(self.tr('请先确认草图','Confirm pending sketches first')); return
        for key in ('polygon_mm','sketch_entities','height_mm','radius_mm'): z.pop(key,None)
        if index: z.update(kind='extrusion',height_mm=[400],polygon_mm=[[-200,-150],[200,-150],[200,150],[-200,150]])
        else: z.update(kind='sphere',radius_mm=[200])
        self.sketch.load(None); self.sketch.states.pop(z['id'],None); self.select()

    def left_default(self):
        angles=np.linspace(0,2*np.pi,64,endpoint=False); self.selected=str(uuid.uuid4())
        self.scene['zones'].append(dict(id=self.selected,name=self.tr('轮椅圆柱禁区','Wheelchair cylinder keep-out'),kind='extrusion',color='red',enabled=True,pose_mm_deg=[0,300,565,0,0,0],height_mm=[1270],polygon_mm=(200*np.stack([np.cos(angles),np.sin(angles)],axis=1)).tolist()))
        self.refresh(); self.fit()

    def edit(self,*_):
        z=self.zone()
        if self.loading or not z: return
        z.update(name=self.name.text(),enabled=self.enabled.isChecked(),color=('green','red')[self.color.currentIndex()],pose_mm_deg=[f.value() for f in self.fields[:6]])
        z['height_mm' if z['kind']=='extrusion' else 'radius_mm']=[self.fields[-1].value()]; self.paint_item(self.list.currentItem(),z); self.draw()

    def add(self,kind):
        self.selected=str(uuid.uuid4()); z=dict(id=self.selected,name=f'Zone {len(self.scene["zones"])+1}',color='green',kind=kind,enabled=False,pose_mm_deg=[0,0,500,0,0,0])
        if kind=='sphere': z['radius_mm']=[200]
        else: z.update(height_mm=[400],polygon_mm=[[-200,-150],[200,-150],[200,150],[-200,150]])
        self.scene['zones'].append(z); self.refresh()

    def remove(self):
        if self.zone(): self.scene['zones'].remove(self.zone()); self.refresh()

    def error(self,exc): QMessageBox.warning(self,self.windowTitle(),str(exc))

    def confirm_sketch(self,polygon,items):
        z=self.zone(); candidate=dict(z,polygon_mm=polygon,sketch_entities=copy.deepcopy(items)); validate(dict(self.scene,zones=[candidate],enabled=False)); z.update(candidate); self.draw()

    def commit(self):
        try:
            if self.sketch.pending(): raise ValueError(self.tr('请先确认草图','Confirm pending sketches first'))
            self.apply(validate(self.scene)); self.accept()
        except (ValueError,OSError) as exc: self.error(exc)

    def tool(self):
        dialog=QDialog(self); dialog.setWindowTitle(self.tr('末端附件','Tool enclosure')); form=QFormLayout(dialog)
        enabled=QCheckBox(); form.addRow(self.tr('启用','Enabled'),enabled); enabled.setChecked(bool(self.scene.get('tool')))
        preset=json.loads(Path(__file__).with_name('ctag2f90d.json').read_text(encoding='utf-8'))['tool']; fields=[]
        for i,label in enumerate(('X mm','Y mm','Z mm','Rx °','Ry °','Rz °','L mm','W mm','H mm')):
            f=QDoubleSpinBox(); f.setRange(-10000 if i<6 else .001,10000); f.setDecimals(5); form.addRow(label,f); fields.append(f)
        def fill(tool):
            for f,v in zip(fields,tool['pose_mm_deg']+tool['size_mm']): f.setValue(v)
        fill(self.scene.get('tool') or preset); load=QPushButton('CTAG2F90-D'); form.addRow(load); load.clicked.connect(lambda:fill(preset)); ok=QPushButton(self.tr('确认草稿','Confirm draft')); form.addRow(ok); ok.clicked.connect(dialog.accept)
        if dialog.exec(): self.scene['tool']=dict(pose_mm_deg=[f.value() for f in fields[:6]],size_mm=[f.value() for f in fields[6:]]) if enabled.isChecked() else None

    def set_view(self,span,x,y):
        span=max(1.,span); self.ax.set(xlim=(x-span/2,x+span/2),ylim=(y-span/2,y+span/2),zlim=(0,span)); self.drawn=True

    def fit(self):
        points=[np.zeros((1,3))]
        for z in self.scene['zones']: points.extend(f*1000 for f in Zone(z).faces())
        for box in getattr(self,'last_boxes',[]): points.append(np.asarray(box['vertices_mm']))
        vertices=np.concatenate(points); lo,hi=vertices.min(axis=0),vertices.max(axis=0)
        self.set_view(max(500.,1.2*max(hi-lo),hi[2]),*((hi+lo)/2)[:2]); self.draw()

    def zoom(self,e):
        if self.drag is not None: return
        x=self.ax.get_xlim(); y=self.ax.get_ylim(); self.set_view((x[1]-x[0])*(.85 if e.button=='up' else 1/.85),sum(x)/2,sum(y)/2)
        self.canvas.draw_idle()

    def draw(self):
        ax=self.ax; limits=(ax.get_xlim(),ax.get_ylim(),ax.get_zlim()) if hasattr(self,'drawn') else ((-1000,1000),(-1000,1000),(0,2000)); view=ax.elev,ax.azim
        ax.clear(); ax.disable_mouse_rotation(); ax.view_init(*view); ax.set_box_aspect((1,1,1),zoom=.86); ax.set(xlim=limits[0],ylim=limits[1],zlim=limits[2],xlabel='X (mm)',ylabel='Y (mm)',zlabel='Z (mm)')
        for axis in (ax.xaxis,ax.yaxis,ax.zaxis): axis.set_major_locator(MaxNLocator(3)); axis.label.set_size(9)
        ax.tick_params(labelsize=8,pad=1)
        rings = workspace_rings(getattr(self.workspace, 'latest', None))
        if rings:
            ax.add_collection3d(Line3DCollection(rings, colors='#b5c2c6', linewidths=.5, alpha=.45))
        ack=getattr(self.telemetry,'fence_status',None) or {}; fresh=0<=time.time()-ack.get('timestamp',0)<1 and 0<=time.time()-(ack.get('sample_timestamp') or 0)<.5
        epoch = getattr(self.telemetry, 'authority_epoch', None)
        if getattr(self, 'box_epoch', None) != epoch:
            self.last_boxes = []
        self.box_epoch = epoch
        if isinstance(ack.get('boxes'),list) and ack.get('authority_epoch', epoch) == epoch:
            self.last_boxes=copy.deepcopy(ack['boxes'])
        for row,z in enumerate(self.scene['zones']):
            zone=Zone(z)
            role, partial = draft_classification(zone, getattr(self,'last_boxes', []))
            if role and role != z['color']:
                z['color'] = role
                self.paint_item(self.list.item(row), z)
                if z['id'] == self.selected:
                    with QSignalBlocker(self.color):
                        self.color.setCurrentIndex(int(role == 'red'))
            faces=[p*1000 for p in zone.faces()]+cap_faces(z); color=('#20b78a' if z['color']=='green' else '#e45c64') if z.get('enabled',True) else ('#9bb6b5' if z['color']=='green' else '#c6a6a8')
            partial = partial and z.get('enabled',True)
            ax.add_collection3d(Poly3DCollection(faces,facecolors=color,edgecolors='#ff2020' if partial else color,alpha=.22 if z['id']==self.selected else .10,linewidths=2 if partial else .45))
        for box in getattr(self,'last_boxes',[]):
            v=np.array(box['vertices_mm']); ax.add_collection3d(Poly3DCollection([v[f] for f in [[0,1,3,2],[4,5,7,6],[0,1,5,4],[2,3,7,6],[0,2,6,4],[1,3,7,5]]],facecolors='#1976d2',edgecolors='#0d47a1',alpha=.55 if fresh else .25))
        self.plot_title.setText(self.tr('整臂碰撞包围体 · 基座坐标系','Whole-arm collision enclosures · Base frame') if fresh and ack.get('boxes') else self.tr('上次机械臂姿态 · 遥测已过期','Last arm pose · telemetry stale') if getattr(self,'last_boxes',[]) else self.tr('等待整臂实测模型','Waiting for measured robot model'))
        message=self.tr('接收端未确认 / 遥测已过期','Receiver unconfirmed / telemetry stale')
        if 0<=time.time()-ack.get('timestamp',0)<1:
            message=self.tr('等待接收端应用当前配置','Waiting for receiver to apply configuration')
            if ack.get('revision')==self.applied_revision:
                message=self.tr('接收端已确认 · ','Receiver confirmed · ')+(self.tr('围栏启用','Fence enabled') if ack.get('enabled') else self.tr('围栏关闭','Fence off'))
            if ack.get('violation'): message=self.tr('围栏已拦截：','Fence blocked: ')+str(ack['violation'])
            if ack.get('model_error'): message+=' · '+str(ack['model_error'])
        if revision(self.scene)!=self.applied_revision: message=self.tr('草稿预览，尚未应用 · ','Draft preview, not applied · ')+message
        self.status.setText(message+self.tr(' · 拖动编辑草稿，保存并应用后生效',' · Drag to edit; Save & apply to activate')); self.draw_handles(); self.drawn=True; self.canvas.draw_idle()
