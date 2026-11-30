# SPDX-License-Identifier: GPL-3.0-or-later
"""Play the relay's Opus packets by letting Qt Multimedia decode them.

The relay has no Opus decoder, so packets arrive raw. They are framed into Ogg
(see app/core/opus_mux.py) and served over a loopback HTTP stream with an
unguessable path, the same way the relay already exposes the video stream. A
custom QIODevice was tried first: FFmpeg treats an empty read as end-of-stream,
so its live pacing never worked, while an HTTP source streams correctly.
"""
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PySide6.QtCore import QObject, QUrl
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

from app.core.opus_mux import OggOpusMuxer

# 约 2 秒音频的缓冲上限；消费者落后时丢弃最旧的页面，避免无限增长
_BUFFER_LIMIT = 1 << 18


class OggStreamBuffer:
    """Thread-safe growing buffer between the relay thread and the HTTP reader."""

    def __init__(self, limit=_BUFFER_LIMIT):
        self._limit = limit
        self._data = bytearray()
        self._finished = False
        self._condition = threading.Condition()

    def feed(self, data):
        with self._condition:
            self._data += data
            if len(self._data) > self._limit:
                del self._data[:len(self._data) - self._limit]
            self._condition.notify_all()

    def finish(self):
        with self._condition:
            self._finished = True
            self._condition.notify_all()

    def read(self, timeout=1.0):
        """Next chunk, or None once the stream is finished and drained."""
        deadline = time.monotonic() + timeout
        with self._condition:
            while not self._data and not self._finished:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return b''
                self._condition.wait(remaining)
            if not self._data:
                return None
            chunk = bytes(self._data)
            self._data.clear()
            return chunk


class _OggRequestHandler(BaseHTTPRequestHandler):
    stream: OggStreamBuffer = None
    token = ''

    def do_GET(self):  # noqa: N802 (http.server 命名约定)
        if self.path != '/' + self.token + '.ogg':
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header('Content-Type', 'audio/ogg')
        self.send_header('Transfer-Encoding', 'chunked')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        try:
            while True:
                chunk = self.stream.read()
                if chunk is None:
                    break
                if not chunk:
                    continue
                self.wfile.write(b'%X\r\n' % len(chunk) + chunk + b'\r\n')
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            try:
                self.wfile.write(b'0\r\n\r\n')
                self.wfile.flush()
            except OSError:
                pass

    def log_message(self, *args):
        return


class OggHttpStream:
    """Loopback HTTP endpoint that replays the buffered Ogg pages as they arrive."""

    def __init__(self):
        self.token = uuid.uuid4().hex
        self.buffer = OggStreamBuffer()
        handler = type('OggHandler', (_OggRequestHandler,),
                       {'stream': self.buffer, 'token': self.token})
        self._server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        name='camera-opus-http', daemon=True)
        self._thread.start()

    @property
    def url(self):
        return f'http://127.0.0.1:{self._server.server_address[1]}/{self.token}.ogg'

    def stop(self):
        self.buffer.finish()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)


class OpusAudioPlayer(QObject):
    """One live Ogg Opus playback session for a single camera stream."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._muxer = OggOpusMuxer()
        self._server = OggHttpStream()
        self._server.buffer.feed(self._muxer.header())
        self._output = QAudioOutput(self)
        self._output.setVolume(.8)
        self._player = QMediaPlayer(self)
        self._player.setAudioOutput(self._output)
        self._error = None
        self._player.errorOccurred.connect(self._remember_error)
        self._player.setSource(QUrl(self._server.url))
        self._player.play()

    def _remember_error(self, error, _message):
        if error != QMediaPlayer.Error.NoError:
            self._error = error.value

    @property
    def error(self):
        return self._error

    @property
    def position(self):
        return self._player.position()

    @property
    def media_status(self):
        return self._player.mediaStatus()

    def feed(self, packet):
        data = self._muxer.packet(packet)
        if data:
            self._server.buffer.feed(data)

    def stop(self):
        self._player.stop()
        self._player.setSource(QUrl())
        self._server.stop()
