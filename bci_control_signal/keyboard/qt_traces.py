"""Measured RM traces; keyboard publications are a separate, non-measured view."""
from collections import deque
from time import time

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QDialog, QGridLayout, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget

from bci_control_signal.qt_ui import ASSETS, Plot
from .arm_telemetry import draw_trace


class Chart(Plot):
    def __init__(self):
        super().__init__(320,100,background='#e7f3f4')
        self.setMinimumSize(220,70)
        self.setMaximumSize(16777215,16777215)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Expanding)

    def round_rect(self,*points,**options):
        return self._add('roundrect',points,options)


class Traces(QDialog):
    def __init__(self,parent,source,signals,language='zh'):
        super().__init__(parent)
        self.source=source
        self.signals=list(dict.fromkeys(signals))
        self.language=language
        self.history=deque()
        self.setWindowTitle(self.tr2('RM75 · 实时曲线','RM75 · Live traces'))
        self.resize(980,min(1000,self.screen().availableGeometry().height()-50))
        self.setMinimumSize(700,600)
        self.setStyleSheet('QDialog {background:#e7f3f4;} QLabel {color:#104b53;}')
        layout=QVBoxLayout(self)
        header=QHBoxLayout()
        layout.addLayout(header)
        brand=QLabel()
        pix=QPixmap(str(ASSETS/'active-intelligence-lockup.png'))
        ratio=self.devicePixelRatioF()
        pix=pix.scaledToHeight(round(32*ratio),Qt.TransformationMode.SmoothTransformation)
        pix.setDevicePixelRatio(ratio)
        brand.setPixmap(pix)
        header.addWidget(brand)
        self.status=QLabel()
        header.addWidget(self.status,1)
        self.switch=QPushButton(self.tr2('键盘信号 · 发布值','Keyboard · Published values'))
        self.switch.setCheckable(True)
        header.addWidget(self.switch)
        self.pages=QStackedWidget()
        layout.addWidget(self.pages,1)
        page=QWidget();grid=QGridLayout(page)
        grid.setContentsMargins(0,0,0,0);grid.setSpacing(8)
        self.charts=[Chart() for _ in range(11)]
        for i,chart in enumerate(self.charts):
            grid.addWidget(chart,i//2,i%2,1,2 if i==10 else 1)
            grid.setRowStretch(i//2,1)
        self.pages.addWidget(page)
        self.keys=Chart()
        self.pages.addWidget(self.keys)
        self.switch.toggled.connect(self.change_view)

    def tr2(self,zh,en):
        return zh if self.language=='zh' else en

    def set_language(self, selected):
        self.language = selected
        self.setWindowTitle(self.tr2('RM75 · 实时曲线', 'RM75 · Live traces'))
        self.change_view(self.switch.isChecked())

    def change_view(self,checked):
        self.pages.setCurrentIndex(int(checked))
        self.switch.setText(self.tr2('实测曲线','Measured traces') if checked else self.tr2('键盘信号 · 发布值','Keyboard · Published values'))
        self.render(time())

    def sample(self,active,now):
        current=frozenset(active)
        if not self.history or current!=self.history[-1][1]:
            self.history.append((now,current))
        # Keep the state crossing the left edge of the visible time window.
        while len(self.history)>1 and self.history[1][0]<=now-15:
            self.history.popleft()

    def render(self,now):
        if not self.pages.currentIndex():
            samples,error=self.source.snapshot()
            samples=[s for s in samples if now-15<=s['timestamp']<=now]
            records=[s for s in self.source.gripper_snapshot() if now-15<=s['timestamp']<=now]
            self.status.setText((error.split(' / ',1)[0 if self.language=='zh' else -1]) if error else self.tr2('实测 · 最近15秒 · 自动纵轴 · 位置 mm / 关节 °','Measured · Last 15 s · Auto scale · Position mm / Joints °'))
            for i,chart in enumerate(self.charts):
                draw_trace(chart,records if i==10 else samples,i,now,self.language,rounded_rect=Chart.round_rect)
            return
        self.status.setText(self.tr2('键盘信号 · 最近15秒 · 发布值（非实测）','Keyboard · Last 15 s · Published values (not measured)'))
        plot=self.keys;plot.delete('all')
        w,h=plot.width(),plot.height()
        step=(h-32)/max(1,len(self.signals))
        left=min(w/2,max((plot.fontMetrics().horizontalAdvance(s) for s in self.signals),default=80)+16)
        for i,sig in enumerate(self.signals):
            y=(i+1)*step
            plot.create_text(6,y-step/3,text=sig,anchor='w',fill='#104b53')
            plot.create_line(left,y,w-12,y,fill='#cce2e4')
            points=[left,y];prev=y
            for stamp,active in self.history:
                if stamp<=now:
                    x=left+max(0,stamp-now+15)*(w-12-left)/15
                    level=y-(step*.55 if sig in active else 0)
                    if prev is not None: points.extend((x,prev))
                    points.extend((x,level));prev=level
            if prev is not None:
                points.extend((w-12,prev))
                plot.create_line(*points,fill='#008e85',width=2)
        for age in (15,10,5,0):
            plot.create_text(w-12-age*(w-12-left)/15,h-10,text=f'-{age}s' if age else '0s',fill='#64858a')
