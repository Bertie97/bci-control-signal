"""Correlate an editor request with feedback on the active motion session."""
import json
import uuid

from PySide6.QtCore import QEventLoop, QTimer


class RemoteCatalog:
    def __init__(self, send, replies):
        self.send, self.replies = send, replies

    def request(self, op, **kwargs):
        rid = uuid.uuid4().hex
        self.send(json.dumps(dict(op=op, id=rid, **kwargs), ensure_ascii=False))
        loop = QEventLoop()
        poll, deadline = QTimer(), QTimer(singleShot=True)
        poll.timeout.connect(lambda: loop.quit() if rid in self.replies else None)
        deadline.timeout.connect(loop.quit)
        poll.start(15)
        deadline.start(1600)
        if rid not in self.replies:
            loop.exec()
        reply = self.replies.pop(rid, None)
        if reply is None:
            raise ValueError('未收到当前运动通道的动作库回执，请检查连接并重新打开确认')
        if 'error' in reply:
            raise ValueError(reply['error'])
        return reply
