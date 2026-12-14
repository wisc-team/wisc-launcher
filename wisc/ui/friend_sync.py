"""Account-scoped Friends updates and ordered delivery on the launcher worker."""

from __future__ import annotations

from datetime import datetime
from time import monotonic

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from wisc.services import wisc_auth
from wisc.ui.friend_live import FriendLive
from wisc.ui.tasks import ServiceRunner


class FriendSync(QObject):
    reset = pyqtSignal()
    badge = pyqtSignal(bool)
    received = pyqtSignal(dict, list)
    failed = pyqtSignal(str)
    busy = pyqtSignal(bool)
    delivery = pyqtSignal(str)
    seen = pyqtSignal()

    def __init__(self, runner: ServiceRunner, parent: QObject | None = None):
        super().__init__(parent)
        self.runner = runner
        self.account_id = self.username = self.status = self.error = ""
        self.people: dict[str, dict] = {}
        self.visible = False
        self.thread: dict[str, str] = {}
        self._receipts: dict[str, str] = {}
        self._token: int | None = None
        self._pending = False
        self._again = False
        self._consecutive_failures = 0
        self.timer = QTimer(self, singleShot=True)
        self.timer.timeout.connect(self.refresh)
        self.live = FriendLive(self)
        self._updates = QTimer(self, singleShot=True, interval=250)
        self._updates.timeout.connect(self.refresh)
        self.live.changed.connect(self._changed)
        self.live.disconnected.connect(self._changed)
        self._flush = QTimer(self, singleShot=True, interval=90)
        self._flush.timeout.connect(self._drain)
        self.outbox: list[dict] = []
        self._batch: list[dict] = []
        self._action: dict | None = None
        self._live_key = ''
        self._v2 = False
        self._typing_token = None
        self._next_typing = self._send_after = 0.0

    def stop(self) -> None:
        self.live.stop()
        self._updates.stop()
        self._flush.stop()
        self._action = None
        self.outbox.clear()
        self._receipts.clear()
        self._batch.clear()
        self._live_key = ''
        self._v2 = False
        self._next_typing = self._send_after = 0.0
        if self._typing_token is not None:
            self.runner.cancel(self._typing_token)
            self._typing_token = None
        self.timer.stop()
        self.runner.cancel(self._token)
        self._token = None
        self._again = self._pending = False
        self._consecutive_failures = 0
        self.account_id = ""

    def account_changed(self, account: dict) -> None:
        active = account.get("type") == "wisc" and not account.get("wisc_session_issue")
        account_id = str(account["id"]) if active else ""
        username = str(account.get("username", "")) if active else ""
        if (account_id, username) == (self.account_id, self.username):
            return
        self.stop()
        self.account_id, self.username = account_id, username
        self.people.clear()
        self.thread.clear()
        self.status = self.error = ""
        self.badge.emit(False)
        self.reset.emit()
        self.refresh()

    def mark_seen(self, peer: str) -> None:
        # Reflect reads locally now and piggyback the receipt on the next sync.
        if self.people.get(peer, {}).get('unread'):
            self._receipts[peer] = self.thread['read']
            self.people[peer] = dict(self.people[peer], unread=False)
            self.badge.emit(any(p["unread"] or p["state"] == "incoming" for p in self.people.values()))
            self.seen.emit()

    def _changed(self) -> None:
        if not self._updates.isActive() and not self.error:
            self._updates.start()

    def typing(self) -> None:
        peer = self.thread.get('peer')
        if (not peer or not self.visible or not self.live.ready or self.status == 'invisible'
                or self._pending or self.error or self.people.get(peer, {}).get('status') == 'offline'
                or self._typing_token is not None or monotonic() < self._next_typing):
            return
        self._next_typing = monotonic() + 4
        account = self.account_id
        self._typing_token = self.runner.submit(
            lambda: wisc_auth.friends_request(account, {'action': 'typing', 'peer': peer}),
            self._typing_done, self._typing_done,
        )

    def _typing_done(self, _result) -> None:
        self._typing_token = None

    def refresh(self) -> None:
        self._updates.stop()
        if self._token is not None:
            self._again = True
        else:
            payload = {"action": "sync", **(self.thread if self.visible else {})}
            if not self._v2:
                payload['live'] = True
            self._start(payload)

    def act(self, action: str, **fields: str) -> None:
        if not self.account_id:
            return
        if action == 'send':
            self.outbox.append(dict(peer=fields['peer'], body=fields['body'], nonce=fields['nonce'],
                                    id=fields['nonce'], sent_at=datetime.now().astimezone().isoformat(),
                                    mine=True, failed=False))
            if not self._flush.isActive():
                self._flush.start(90)
            return
        if self._pending:
            return
        self._pending = True
        self.busy.emit(True)
        self._action = {"action": action, **fields}
        self._drain()

    def resolve_failed(self, peer: str, retry: bool) -> None:
        for message in self.outbox.copy():
            if message['peer'] == peer and message['failed']:
                if retry:
                    message['failed'] = False
                else:
                    self.outbox.remove(message)
        self.delivery.emit(peer)
        self._drain()

    def _drain(self) -> None:
        if self._token is not None or not self.account_id:
            return
        if self._action:
            action, self._action = self._action, None
            self._start(action)
            return
        queued = [m for m in self.outbox if not m['failed']]
        if not queued:
            # Flush only outstanding unread receipts when leaving a conversation.
            for peer, read in self._receipts.items():
                if not self.visible or self.thread.get('peer') != peer:
                    self._start({'action': 'sync', 'peer': peer, 'after': read, 'read': read})
                    break
            return
        if (wait := self._send_after - monotonic()) > 0:
            self._flush.start(int(wait * 1000) + 1)
            return
        peer = queued[0]['peer']
        self._batch = [m for m in queued if m['peer'] == peer][:5 if self._v2 else 1]
        payload = {'action': 'send', 'peer': peer}
        if self.thread.get('peer') == peer:
            payload.update(self.thread)
        items = [dict(body=m['body'], nonce=m['nonce']) for m in self._batch]
        if self._v2:
            payload.update(batch=items, compact=True)
        else:
            payload.update(items[0])
        self._start(payload)

    def _start(self, payload: dict) -> None:
        account_id = self.account_id
        if not account_id:
            return
        self.timer.stop()
        self._token = self.runner.submit(
            lambda: wisc_auth.friends_request(account_id, payload),
            lambda result: self._receive(payload, result), self._failure,
            foreground=self._pending or bool(self._batch),
        )

    def _finish(self, delay: int = 0) -> None:
        self._token = None
        if self._pending and not self._action:
            self._pending = False
            self.busy.emit(False)
        if not delay or self._action or any(not m['failed'] for m in self.outbox):
            self._drain()
            if self._token is not None:
                return  # Keep any requested refresh until the last send completes.
        interval = 55000 if self.live.ready else 30000
        if self.visible and not self.live.ready:
            interval = 6000 if self.thread else 15000
        self.timer.start(delay or (0 if self._again else interval))
        self._again = False

    def _receive(self, payload: dict, result: dict) -> None:
        self._consecutive_failures = 0
        self.status = result["status"]
        self.error = ""
        if (config := result.get('live')) and config.get('version') == 2:
            self._v2 = True
            self._live_key = config.get('key') or ''
        if self._live_key and (session := result.pop('_session', None)):
            host, user, token = session
            self.live.connect_session(host, user, self._live_key, token)
        if result['people'] is not None:
            self.people = {entry["id"]: entry for entry in result["people"]}
        peer = payload.get('peer')
        if peer in self._receipts and int(payload.get('read', 0)) >= int(self._receipts[peer]):
            self._receipts.pop(peer)
        self._receipts = {uid: read for uid, read in self._receipts.items()
                          if self.people.get(uid, {}).get('state') == 'friend'}
        confirmed = {m.get('nonce') for m in result['messages'] if m['mine']}
        if payload['action'] == 'send':
            confirmed.update(m['nonce'] for m in self._batch)
            self._batch.clear()
        self.outbox = [m for m in self.outbox if m['nonce'] not in confirmed
                       and self.people.get(m['peer'], {}).get('state') == 'friend']
        self.badge.emit(any(p["unread"] or p["state"] == "incoming" for p in self.people.values()))
        self.received.emit(payload, result["messages"])
        self._finish()

    def _failure(self, error: Exception) -> None:
        code = getattr(error, "code", "")
        if self._batch:
            peer = self._batch[0]['peer']
            for m in self.outbox:
                if m['peer'] == peer:
                    m['failed'] = True
            self._batch.clear()
            self.delivery.emit(peer)
            if code == 'RATE_LIMITED':
                self._send_after = monotonic() + 60
        missing = code == "NOT_FOUND" and not getattr(error, "status_code", 0)
        if missing or isinstance(error, (wisc_auth.WiscDeviceRevokedError, wisc_auth.WiscAccountBannedError,
                                         wisc_auth.WiscSessionExpiredError)):
            self.account_changed({})
            return
        if code in {"SELF_REQUEST", "ALREADY_LINKED", "UNAVAILABLE", "REQUEST_LIMIT", "LINK_CHANGED", "RATE_LIMITED", "INVALID_INPUT"}:
            self.failed.emit(str(error))
            self._finish(60000 if code == "RATE_LIMITED" else 1000)
            return
        self.error = ("Friends isn’t available on this server yet." if code in {"NOT_FOUND", "PGRST202"}
                      else "Can’t reach Friends. Reconnecting…")
        self.failed.emit(self.error)
        if code in {"NOT_FOUND", "PGRST202"}:
            self._finish(60000)
            return
        backoff = min(30000, 3000 * (2 ** min(self._consecutive_failures, 4)))
        self._consecutive_failures += 1
        self._finish(backoff)
