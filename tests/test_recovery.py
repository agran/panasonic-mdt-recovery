"""Synthetic container tests. Fixtures are structural data, not playable H.264."""

import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import panasonic_mdt as m


def nal(data):
    return struct.pack(">I", len(data)) + data


def group(counter):
    codes = struct.pack(">24I", *(counter + i // 2 for i in range(24)))
    video = bytearray()
    for i in range(24):
        aud, slice_id = (16, 101) if i == 0 else ((80, 1) if i % 3 else (48, 65))
        video.extend(nal(bytes([9, aud])))
        if i == 0:
            video.extend(nal(b"\x06\x00"))
        video.extend(nal(b"\x06\x01"))
        video.extend(nal(bytes([slice_id, i, 0x80])))
    return codes + video + bytes(92160)


PREFIX = struct.pack(">I4s7xI4s", 15, b"free", 0, b"mdat")
FIRST, SECOND = group(100), group(112)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.src = self.folder / "тест clip.MDT"
        self.src.write_bytes(PREFIX + FIRST + SECOND)
        self.output = self.folder / "тест clip_recovered.MOV"

    def recover(self, reference=None):
        return m.recover(self.src, reference, no_verify=True, notify=lambda text: None)

    def test_payload_and_index(self):
        original = self.src.read_bytes()
        self.recover()
        self.assertEqual(self.src.read_bytes(), original)
        container = self.output.read_bytes()
        self.assertEqual(m.get(container, b"mdat"), FIRST + SECOND)
        movie = m.get(container, b"moov")
        self.assertEqual(m.num(m.get(movie, b"mvhd"), 16), 48 * 3600)
        video, audio, tc = [m.get(t, b"mdia", b"minf", b"stbl") for t in m.tracks(movie)]
        for table, count in ((video, 48), (audio, 46080), (tc, 48)):
            self.assertEqual(m.num(m.get(table, b"stsz"), 8), count)
        self.assertEqual(m.get(video, b"stss"), m.pack(0, 2, 1, 25))
        self.assertEqual(m.get(video, b"ctts")[8:], m.pack(1, 10800, 2, 0) * 16)
        start = len(container) - len(FIRST) - len(SECOND)
        for table, rel in ((video, 96), (audio, len(FIRST) - 92160), (tc, 0)):
            self.assertEqual(
                m.get(table, b"stco"), m.pack(0, 2, start + rel, start + rel + len(FIRST))
            )

    def test_interrupted_last_group(self):
        for length in (0, 1, 96, 98, 105, 148, 1000, len(SECOND) - 1):
            with self.subTest(length=length):
                data = PREFIX + FIRST + SECOND[:length]
                start, end, offsets, sizes = m.scan(data, lambda text: None)
                self.assertEqual(data[start:end], FIRST)
                self.assertEqual(len(sizes), 24)
                self.assertEqual(len(offsets), 1)

    def test_reference_and_no_overwrite(self):
        self.recover()
        original = self.output.read_bytes()
        self.recover(self.output)
        self.assertEqual(self.output.read_bytes(), original)
        self.assertEqual((self.folder / "тест clip_recovered_2.MOV").read_bytes(), original)

    def test_invalid_reference(self):
        self.recover()
        bad = self.folder / "wrong.MOV"
        bad.write_bytes(self.output.read_bytes().replace(b"avc1", b"xxxx"))
        with self.assertRaises(m.RepairError):
            self.recover(bad)

    def test_reject_bad_inputs(self):
        for data in (
            b"",
            PREFIX + FIRST[:-1],
            b"bad" + FIRST,
            PREFIX + FIRST + group(200),
            PREFIX + FIRST[:100] + b"\xff" + FIRST[101:],
        ):
            self.src.write_bytes(data)
            with self.assertRaises(m.RepairError):
                self.recover()
            self.assertFalse(self.output.exists())

    def test_failed_verification_cleans_up(self):
        which = patch.object(m.shutil, "which", return_value="ffmpeg")
        failure = patch.object(m, "verify", side_effect=m.RepairError("decode failed"))
        with which, failure, self.assertRaises(m.RepairError):
            m.recover(self.src, notify=lambda text: None)
        self.assertEqual(list(self.folder.iterdir()), [self.src])

    def test_large_offsets(self):
        high = 2**32
        head = m.header(
            m.descriptions(None), 23, high + 100000, [(high + 96, high + 512, high)], [10] * 24
        )
        self.assertEqual(head[-12:-8], b"mdat")
        self.assertEqual(head.count(b"co64"), 3)

    def test_language(self):
        for lang, expected in (("ru", "Сохранено"), ("en", "Saved")):
            with patch.object(m, "LANG", lang):
                self.assertIn(expected, self.recover())


if __name__ == "__main__":
    unittest.main()
