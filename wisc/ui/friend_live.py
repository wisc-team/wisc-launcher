"""One private Supabase Realtime channel per signed-in launcher."""

from __future__ import annotations

import json
from time import monotonic

from PyQt6.QtCore import QObject, QTimer, QUrl, QUrlQuery, pyqtSignal
from PyQt6.QtWebSockets import QWebSocket


class FriendLive(QObject):
    changed = pyqtSignal()
    typing = pyqtSignal(str)
    disconnected = pyqtSignal()

    def __init__(self, parent: QObject):
        super().__init__(parent)
        self.ready = False
        self._socket: QWebSocket | None = None
        self._topic = self._token = self._waiting = ""
        self._ref = 0
        self._retry_at = self._failures = 0
        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(self._tick)

    def stop(self) -> None:
        self._timer.stop()
        self.ready = False
        self._topic = self._token = self._waiting = ""
        self._retry_at = self._failures = 0
        socket, self._socket = self._socket, None
        if socket:
            socket.abort()
            socket.deleteLater()

    def connect_session(self, host: str, user: str, key: str, token: str) -> None:
        if self._token == token or monotonic() < self._retry_at:
            return
        failures = self._failures
        self.stop()
        self._failures = failures
        self._token = token
        self._topic = 'realtime:friends:' + user
        url = QUrl('wss://' + host + '/realtime/v1/websocket')
        query = QUrlQuery()
        query.addQueryItem('apikey', key)
        query.addQueryItem('vsn', '1.0.0')
        url.setQuery(query)
        socket = self._socket = QWebSocket(parent=self)
        socket.setMaxAllowedIncomingMessageSize(65536)
        socket.connected.connect(self._join)
        socket.textMessageReceived.connect(self._message)
        socket.disconnected.connect(self._lost)
        self._timer.start(12000)
        socket.open(url)

    def _lost(self) -> None:
        if not self._socket:
            return
        failures = self._failures + 1
        self.stop()
        self._failures = failures
        self._retry_at = monotonic() + min(120, 5 * 2 ** min(failures, 5))
        self.disconnected.emit()

    def _send(self, topic: str, event: str, payload: dict) -> None:
        self._ref += 1
        self._waiting = str(self._ref)
        packet = dict(topic=topic, event=event, ref=self._waiting, payload=payload)
        if event == 'phx_join':
            packet['join_ref'] = self._waiting
        self._timer.start(10000)
        self._socket.sendTextMessage(json.dumps(packet))

    def _join(self) -> None:
        self._send(self._topic, 'phx_join', {
            'config': {'private': True, 'broadcast': {'ack': False, 'self': False},
                       'presence': {'enabled': False}, 'postgres_changes': []},
            'access_token': self._token,
        })

    def _tick(self) -> None:
        if self._waiting or not self.ready:
            self._lost()
        else:
            self._send('phoenix', 'heartbeat', {})

    def _message(self, raw: str) -> None:
        try:
            packet = json.loads(raw)
        except ValueError:
            return
        if not isinstance(packet, dict) or not isinstance(packet.get('payload'), dict):
            return
        topic, event, data = packet.get('topic'), packet.get('event'), packet['payload']
        if event == 'phx_reply' and self._waiting and packet.get('ref') == self._waiting:
            if data.get('status') != 'ok' or topic != ('phoenix' if self.ready else self._topic):
                self._lost()
                return
            self._waiting = ''
            self._timer.start(25000)
            if not self.ready:
                self.ready = True
                self._failures = 0
                self.changed.emit()  # Catch changes between the snapshot and joining.
        elif topic == self._topic:
            if event in ('phx_close', 'phx_error') or (event == 'system' and data.get('status') == 'error'):
                self._lost()
            elif self.ready and event == 'broadcast':
                if data.get('event') == 'changed':
                    self.changed.emit()
                elif data.get('event') == 'typing' and isinstance(data.get('payload'), dict):
                    peer = data['payload'].get('peer')
                    if isinstance(peer, str):
                        self.typing.emit(peer)
