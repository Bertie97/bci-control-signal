"""Measured RM traces; keyboard publications are a separate, non-measured view."""
from collections import deque
from html import escape

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QDialog, QGridLayout, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from bci_control_signal.qt_ui import ASSETS, Plot
from .arm_telemetry import draw_trace
from .key_trace import key_color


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
        page=QWidget();grid=QGridLayout(page)
        layout.addWidget(page,1)
        grid.setContentsMargins(0,0,0,0);grid.setSpacing(8)
        self.charts=[Chart() for _ in range(11)]
        for i,chart in enumerate(self.charts):
            grid.addWidget(chart,i//2,i%2)
            grid.setRowStretch(i//2,1)
        self.keys=Chart()
        grid.addWidget(self.keys,5,1)
        self.legend=QLabel()
        self.legend.setWordWrap(True)
        layout.addWidget(self.legend)

    def tr2(self,zh,en):
        return zh if self.language=='zh' else en

    def set_language(self, selected):
        self.language = selected
        self.setWindowTitle(self.tr2('RM75 · 实时曲线', 'RM75 · Live traces'))

    def sample(self,active,now):
        current = ({k: float(v) for k,v in active.items() if v} if isinstance(active,dict)
                   else dict.fromkeys(active,1.))
        self.signals.extend(k for k in current if k not in self.signals)
        if not self.history or current!=self.history[-1][1]:
            self.history.append((now,current))
        # Keep the state crossing the left edge of the visible time window.
        while len(self.history)>1 and self.history[1][0]<=now-15:
            self.history.popleft()

    def render(self,now):
        samples,error=self.source.snapshot()
        samples=[s for s in samples if now-15<=s['timestamp']<=now]
        records=[s for s in self.source.gripper_snapshot() if now-15<=s['timestamp']<=now]
        self.status.setText((error.split(' / ',1)[0 if self.language=='zh' else -1]) if error else self.tr2('实测 · 最近15秒 · 自动纵轴','Measured · Last 15 s · Auto scale'))
        for i,chart in enumerate(self.charts):
            draw_trace(chart,records if i==10 else samples,i,now,self.language,rounded_rect=Chart.round_rect)
        plot=self.keys;plot.delete('all')
        w,h=plot.width(),plot.height()
        left,top,bottom=40,30,h-24
        plot.round_rect(1,1,w-1,h-1,radius=20,fill='white',outline='#cce2e4')
        plot.create_text(10,12,text=self.tr2('实时指令 · 发布值（非实测）','Commands · Published values'),anchor='w')
        for value,y in [(1,top),(0,bottom)]:
            plot.create_text(left-8,y,text=str(value),anchor='e')
            plot.create_line(left,y,w-12,y,fill='#cce2e4')
        current = next((values for stamp, values in reversed(self.history) if stamp <= now), {})
        for sig in self.signals:
            points=[];prev=bottom
            for stamp,active in self.history:
                if stamp<=now:
                    x=left+max(0,stamp-now+15)*(w-12-left)/15
                    level=bottom-(bottom-top)*active.get(sig,0.)
                    if not points: points.extend((left,level if stamp<=now-15 else prev))
                    points.extend((x,prev))
                    points.extend((x,level));prev=level
            if points:
                points.extend((w-12,prev))
                if any(y!=bottom for y in points[1::2]):
                    plot.create_line(*points,fill=key_color(sig,self.signals),width=2)
        self.legend.setText(' &nbsp; '.join(f'<span style="color:{key_color(s,self.signals)}">■ {escape(s)}</span>'
                                            for s in self.signals if current.get(s, 0) != 0))
        for age in (15,10,5,0):
            plot.create_text(w-12-age*(w-12-left)/15,h-10,text=f'-{age}s' if age else '0s',fill='#64858a')
