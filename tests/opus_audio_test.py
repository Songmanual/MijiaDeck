# SPDX-License-Identifier: GPL-3.0-or-later
"""Ogg framing for the relay's Opus packets and the loopback stream around it."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import struct
import unittest
import urllib.request

from app.core.opus_mux import OggOpusMuxer, ogg_crc, opus_packet_samples
from app.ui.opus_player import OggHttpStream


def parse_pages(data):
    pages = []
    offset = 0
    while offset < len(data):
        assert data[offset:offset + 4] == b'OggS', f'no capture pattern at {offset}'
        flags = data[offset + 5]
        granule = struct.unpack('<q', data[offset + 6:offset + 14])[0]
        serial = struct.unpack('<I', data[offset + 14:offset + 18])[0]
        sequence = struct.unpack('<I', data[offset + 18:offset + 22])[0]
        stored = struct.unpack('<I', data[offset + 22:offset + 26])[0]
        segments = data[offset + 26]
        lacing = data[offset + 27:offset + 27 + segments]
        body = sum(lacing)
        page = bytearray(data[offset:offset + 27 + segments + body])
        page[22:26] = b'\x00\x00\x00\x00'
        payload = bytes(page[27 + segments:])
        pages.append({'flags': flags, 'granule': granule, 'serial': serial,
                      'sequence': sequence, 'crc_ok': ogg_crc(bytes(page)) == stored,
                      'payload': payload})
        offset += 27 + segments + body
    return pages


class OpusMuxerTest(unittest.TestCase):
    def test_header_pages_are_a_valid_bos_opus_stream(self):
        muxer = OggOpusMuxer(channels=1)
        pages = parse_pages(muxer.header())
        self.assertEqual(len(pages), 2)
        self.assertEqual(pages[0]['flags'] & 0x02, 0x02)      # BOS on the first page
        self.assertEqual(pages[0]['payload'][:8], b'OpusHead')
        self.assertEqual(pages[0]['payload'][8], 1)            # version
        self.assertEqual(pages[0]['payload'][9], 1)            # channels
        self.assertEqual(pages[1]['payload'][:8], b'OpusTags')
        self.assertEqual([page['sequence'] for page in pages], [0, 1])
        self.assertTrue(all(page['crc_ok'] for page in pages))
        self.assertEqual(pages[0]['serial'], pages[1]['serial'])

    def test_audio_pages_advance_the_granule_by_the_packet_duration(self):
        muxer = OggOpusMuxer()
        muxer.header()
        first = parse_pages(muxer.packet(b'\xf8' + bytes(20)))    # 20 ms, one frame
        second = parse_pages(muxer.packet(b'\xf8' + bytes(20)))
        self.assertEqual(first[0]['granule'], 960)
        self.assertEqual(second[0]['granule'], 1920)
        self.assertTrue(first[0]['crc_ok'] and second[0]['crc_ok'])
        self.assertEqual(second[0]['sequence'], first[0]['sequence'] + 1)

    def test_empty_packet_produces_no_page(self):
        muxer = OggOpusMuxer()
        self.assertEqual(muxer.packet(b''), b'')
        self.assertEqual(muxer.granule, 0)

    def test_packet_duration_follows_the_toc_byte(self):
        # config 31 (0xF8) is CELT 20 ms; config 16 (0x80) is CELT 2.5 ms;
        # config 3 (0x18) is SILK 60 ms. All mono, one frame.
        self.assertEqual(opus_packet_samples(b'\xf8' + bytes(10)), 960)
        self.assertEqual(opus_packet_samples(b'\x80' + bytes(10)), 120)
        self.assertEqual(opus_packet_samples(b'\x18' + bytes(10)), 2880)
        self.assertEqual(opus_packet_samples(b''), 0)

    def test_long_packet_is_split_into_multiple_lacing_segments(self):
        muxer = OggOpusMuxer()
        muxer.header()
        page = muxer.packet(b'\xf8' + bytes(600))           # 601 bytes > 255
        pages = parse_pages(page)
        self.assertEqual(len(pages), 1)
        self.assertTrue(pages[0]['crc_ok'])
        self.assertEqual(len(pages[0]['payload']), 601)


class LoopbackStreamTest(unittest.TestCase):
    def test_stream_replays_buffered_pages_without_exposing_them(self):
        stream = OggHttpStream()
        try:
            muxer = OggOpusMuxer()
            stream.buffer.feed(muxer.header())
            stream.buffer.feed(muxer.packet(b'\xf8' + bytes(40)))
            with urllib.request.urlopen(stream.url, timeout=5) as response:
                self.assertEqual(response.headers.get('Content-Type'), 'audio/ogg')
                head = response.read(4)
            self.assertEqual(head, b'OggS')
            with urllib.request.urlopen(stream.url.replace('.ogg', '.ogg'), timeout=5) as response:
                self.assertNotEqual(response.status, 404)
        finally:
            stream.stop()

    def test_unknown_path_is_rejected(self):
        stream = OggHttpStream()
        try:
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(
                    stream.url.replace('/' + stream.token, '/other'), timeout=5)
            self.assertEqual(error.exception.code, 404)
            error.exception.close()
        finally:
            stream.stop()


if __name__ == '__main__':
    unittest.main()
