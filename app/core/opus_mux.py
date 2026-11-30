# SPDX-License-Identifier: GPL-3.0-or-later
"""Pack raw Opus packets from the relay into Ogg for the bundled FFmpeg.

The JVM ships no Opus decoder, so the relay forwards Opus packets unchanged and
the desktop player decodes them through Qt Multimedia. Ogg is the container
FFmpeg expects for a raw Opus stream, so this module only does that framing:
it is intentionally free of Qt imports so it can be tested on its own.
"""
import struct

_POLYNOMIAL = 0x04C11DB7
_CRC_TABLE: list[int] = []
# Opus always decodes at 48 kHz regardless of the rate the encoder captured at.
_SAMPLE_RATE = 48000
_FRAME_MS = (10, 20, 40, 60, 10, 20, 40, 60, 10, 20, 40, 60,
             10, 20, 40, 60, 2.5, 5, 10, 20, 2.5, 5, 10, 20,
             2.5, 5, 10, 20, 2.5, 5, 10, 20)


def _crc_table():
    if not _CRC_TABLE:
        for index in range(256):
            value = index << 24
            for _ in range(8):
                value = ((value << 1) ^ _POLYNOMIAL) & 0xFFFFFFFF if value & 0x80000000 \
                    else (value << 1) & 0xFFFFFFFF
            _CRC_TABLE.append(value)
    return _CRC_TABLE


def ogg_crc(data: bytes) -> int:
    """Ogg's CRC-32: polynomial 0x04C11DB7, no reflection, no final xor."""
    table = _crc_table()
    checksum = 0
    for byte in data:
        checksum = ((checksum << 8) & 0xFFFFFFFF) ^ table[((checksum >> 24) & 0xFF) ^ byte]
    return checksum


def opus_packet_samples(packet: bytes) -> int:
    """Duration of one Opus packet in 48 kHz samples, taken from its TOC byte."""
    if not packet:
        return 0
    toc = packet[0]
    frame_ms = _FRAME_MS[toc >> 3]
    count_code = toc & 0x03
    if count_code == 0:
        frames = 1
    elif count_code in (1, 2):
        frames = 2
    else:
        frames = packet[1] & 0x3F if len(packet) > 1 else 1
    return round(frame_ms * max(1, frames) * _SAMPLE_RATE / 1000)


def _page(serial: int, sequence: int, granule: int, packets: list[bytes], flags: int = 0) -> bytes:
    """One Ogg page; every packet here is small enough to fit in a single page."""
    segments = []
    for packet in packets:
        remaining = len(packet)
        while remaining >= 255:
            segments.append(255)
            remaining -= 255
        segments.append(remaining)
    if len(segments) > 255:
        raise ValueError('page needs more than 255 segments')
    header = bytearray(b'OggS\x00')
    header.append(flags)
    header += struct.pack('<q', granule)
    header += struct.pack('<I', serial)
    header += struct.pack('<I', sequence)
    header += b'\x00\x00\x00\x00'
    header.append(len(segments))
    header += bytes(segments)
    page = header + b''.join(packets)
    page[22:26] = struct.pack('<I', ogg_crc(page))
    return bytes(page)


class OggOpusMuxer:
    """Turns a stream of Opus packets into a seekable-free Ogg Opus byte stream."""

    def __init__(self, *, serial: int = 0x4D4A444B, channels: int = 1, input_rate: int = 16000):
        self._serial = serial & 0xFFFFFFFF
        self._channels = max(1, min(255, channels))
        self._input_rate = input_rate
        self._sequence = 0
        self._granule = 0

    @property
    def granule(self):
        return self._granule

    def header(self) -> bytes:
        """OpusHead + OpusTags pages; must be written before any audio page."""
        head = (b'OpusHead' + bytes([1, self._channels]) + struct.pack('<H', 0)
                + struct.pack('<I', self._input_rate) + struct.pack('<h', 0) + bytes([0]))
        vendor = b'MijiaDeck'
        tags = b'OpusTags' + struct.pack('<I', len(vendor)) + vendor + struct.pack('<I', 0)
        first = _page(self._serial, self._sequence, 0, [head], flags=0x02)
        second = _page(self._serial, self._sequence + 1, 0, [tags])
        self._sequence += 2
        return first + second

    def packet(self, data: bytes) -> bytes:
        """One audio page for one Opus packet; empty input yields no page."""
        if not data:
            return b''
        self._granule += opus_packet_samples(data)
        page = _page(self._serial, self._sequence, self._granule, [data])
        self._sequence += 1
        return page
