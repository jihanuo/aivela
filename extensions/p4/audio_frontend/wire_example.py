"""Wiring example: how the mainline adapts the Rust audio bridge into the
`open_audio(session)` object that `live_capture.Capture` expects.

NOT wired into the host. This file is reference code kept inside the group A
package; the mainline copies the minimal calls into its own host bridge after
review. It cannot be imported without a native bridge exposing
`bind_session/identity/authorized/clean/close` (see integration.md section 2).
"""

from __future__ import annotations


class HostAudioBridge:
    """Process-local adapter around the Rust `AudioBridge` (see integration.md)."""

    def __init__(self, rust_bridge, session, nonce: bytes, capture_epoch: int):
        if len(nonce) < 16:
            raise ValueError("session nonce must be at least 16 random bytes")
        self._rust = rust_bridge
        self._session = session
        self._closed = False
        self._revoke_callbacks = []
        self.capture_epoch = int(capture_epoch)
        # Only an in-process StreamKey (hex of the 128-bit handle) is kept.
        self._key = rust_bridge.bind_session(session.id, nonce, self.capture_epoch)

    # ---- interface required by live_capture.Capture ----------------------

    def identity(self):
        if self._closed or not self.authorized(self._session):
            return None
        return self._rust.identity()

    def authorized(self, session):
        if self._closed or session is not self._session:
            return False
        return self._rust.authorized(session.id) is True

    def clean(self, pcm: bytes) -> bytes:
        # Raises on anything that is not the verified 960-byte frame; the
        # caller (BoundLive.clean) revokes on the exception. Never pads,
        # truncates or passes unverified IPC PCM through.
        return bytes(self._rust.clean(pcm))

    def on_revoke(self, callback):
        self._revoke_callbacks.append(callback)

    # ---- driven by the host DSP/session loop -----------------------------

    def deliver_frame(self, frame_bytes: bytes, seq: int, first_sample: int) -> bool:
        """Called by the host when a trusted Frame arrives from the Rust sink."""
        ok = self._rust.deliver_frame(frame_bytes, seq, first_sample)
        if not ok:
            self._fire_revoke()
        return ok

    def fire_revoke_from_thread(self, loop, reason: str):
        """Thread-safe entry used by the Rust Revoke sink callback."""
        loop.call_soon_threadsafe(self._fire_revoke, reason)

    def _fire_revoke(self, reason: str = "revoked"):
        if self._closed:
            return
        self._closed = True
        for callback in list(self._revoke_callbacks):
            callback()

    async def close(self):
        if self._closed:
            self._closed = True
        await self._rust.close()


def attach(services, session, rust_bridge, nonce: bytes, capture_epoch: int):
    """Example of what the mainline `open_audio` factory does."""
    return HostAudioBridge(rust_bridge, session, nonce, capture_epoch)
