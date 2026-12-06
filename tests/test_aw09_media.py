"""AW-09: captures and recordings are checked by structure, in the pass that hashes them, not by magic bytes.

Every valid file here is generated with the standard library (zlib/struct). Structure is not meaning: a person
still reviews every capture and recording.
"""
import io
import json
from pathlib import Path
import struct
import sys
import unittest
from contextlib import redirect_stdout

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_aw09_gate import (RunTest, box, chunk, codes, element, jpeg, mp4, mvhd_box, noise, png, temporary, trak,  # noqa: E402
                            tracks, wa, webm, webp)


def png_chunks(data):
    """[(type, body)] of a PNG, for rebuilding a variant with recomputed CRCs."""
    pos, out = 8, []
    while pos < len(data):
        length, name = struct.unpack(">I4s", data[pos:pos + 8])
        out.append((name, data[pos + 8:pos + 8 + length]))
        pos += 12 + length
    return out


def rebuild(chunks):
    return wa.PNG + b"".join(chunk(name, body) for name, body in chunks)


def raw_rows(width=200, height=150, value=None, filter_type=0):
    rows = wa._png_rows(width, height, 8, 0, 0)
    return b"".join(bytes([filter_type]) + (bytes([value]) * row if value is not None else noise(row, index))
                    for index, row in enumerate(rows))


class MediaTest(unittest.TestCase):
    def check(self, kind, data):
        """(code, detail) of the file as evidence of this kind."""
        root = temporary(self)
        (root / "evidence").mkdir()
        (root / "evidence/item").write_bytes(data)
        ref = {"path": "evidence/item", "sha256": wa.hashlib.sha256(data).hexdigest(), "kind": kind}
        code, _, detail = wa.check_artifact(root, ref)
        return code, detail

    def assertValid(self, kind, data):
        self.assertEqual(self.check(kind, data), (None, ""))

    def assertRejected(self, kind, data, reason):
        code, detail = self.check(kind, data)
        self.assertEqual(code, "evidence_content_invalid")
        self.assertIn(reason, detail)


class PngTests(MediaTest):
    def test_real_pngs_pass(self):
        for label, data in (("gray", png()), ("rgb", png(320, 200, color=2)), ("rgba16", png(color=6, depth=16)),
                            ("interlaced", png(interlace=1)), ("stored", png(level=0)), ("4k", png(3840, 2160, color=2))):
            with self.subTest(label):
                self.assertValid("screen_capture", data)

    def test_a_png_header_padded_with_zeroes_fails(self):
        head = wa.PNG + chunk(b"IHDR", struct.pack(">IIBBBBB", 1280, 720, 8, 2, 0, 0, 0))
        self.assertRejected("screen_capture", head.ljust(8192, b"\x00"), "")
        self.assertRejected("screen_capture", (head[:-4] + b"\x00" * 4).ljust(8192, b"\x00"), "CRC")

    def test_bad_crc_truncated_idat_and_trailing_bytes_fail(self):
        good = png()
        name, body = png_chunks(good)[1]
        corrupted = bytearray(good)
        corrupted[8 + 25 + 8 + 100] ^= 0xFF  # a byte inside the IDAT body; its CRC no longer matches
        self.assertRejected("screen_capture", bytes(corrupted), "CRC")
        self.assertRejected("screen_capture", rebuild([png_chunks(good)[0], (b"IDAT", body[:-200]), (b"IEND", b"")]), "")
        self.assertRejected("screen_capture", good + b"\x00" * 16, "after IEND")
        self.assertRejected("screen_capture", good[:-12], "without IEND")
        self.assertRejected("screen_capture", good[:-6], "")

    def test_idat_must_inflate_to_exactly_the_ihdr_size(self):
        raw = raw_rows()
        self.assertRejected("screen_capture", png(raw=raw[:-1]), "shorter than IHDR")
        self.assertRejected("screen_capture", png(raw=raw + b"\x00"), "longer than IHDR")
        self.assertRejected("screen_capture", png(raw=raw_rows(filter_type=5)), "filter type")
        ihdr, (_, idat), iend = png_chunks(png())
        self.assertRejected("screen_capture", rebuild([ihdr, (b"IDAT", idat + b"junk"), iend]), "extra data")
        self.assertRejected("screen_capture", rebuild([ihdr, (b"IDAT", idat[:500]), (b"tEXt", b"a\x00b"), (b"IDAT", idat[500:]), iend]),
                            "not consecutive")
        self.assertValid("screen_capture", rebuild([ihdr, (b"IDAT", idat[:500]), (b"IDAT", idat[500:]), iend]))

    def test_blank_pngs_fail(self):
        for value in (0, 0x7F, 0xFF):
            with self.subTest(value=value):
                data = png(raw=raw_rows(value=value), level=0)  # stored, so the blank image is still large
                self.assertGreater(len(data), wa.MEDIA_MIN_BYTES["screen_capture"])
                self.assertRejected("screen_capture", data, "blank")

    def test_chunk_order_dimensions_and_format(self):
        ihdr, idat, iend = png_chunks(png())
        self.assertRejected("screen_capture", rebuild([idat, ihdr, iend]), "IHDR")
        self.assertRejected("screen_capture", rebuild([ihdr, ihdr, idat, iend]), "IHDR")
        self.assertRejected("screen_capture", rebuild([ihdr, iend]), "missing")
        self.assertRejected("screen_capture", rebuild([ihdr, idat, (b"IEND", b"x")]), "")
        self.assertRejected("screen_capture", png(16, 16, raw=noise(16 * 17), level=0), "dimensions")
        self.assertRejected("screen_capture", png(color=2, depth=4, raw=b"\x00"), "invalid format")
        palette = png(color=3, raw=raw_rows())
        self.assertRejected("screen_capture", palette, "PLTE")
        ihdr, idat, iend = png_chunks(palette)
        self.assertValid("screen_capture", rebuild([ihdr, (b"PLTE", noise(768)), idat, iend]))
        huge = rebuild([(b"IHDR", struct.pack(">IIBBBBB", 16384, 16384, 16, 6, 0, 0, 0)), idat, iend])
        self.assertRejected("screen_capture", huge, "too large")


class OtherCaptureTests(MediaTest):
    def test_real_jpeg_and_webp_pass(self):
        self.assertValid("screen_capture", jpeg())
        self.assertValid("screen_capture", webp())

    def test_jpeg_structure(self):
        self.assertRejected("screen_capture", b"\xff\xd8\xff\xe0".ljust(8192, b"\x00"), "")
        self.assertRejected("screen_capture", jpeg(entropy=b"\x00" * 6000), "all zero")
        self.assertRejected("screen_capture", jpeg()[:-2], "")
        self.assertRejected("screen_capture", jpeg(extra=b"\x00" * 10), "after EOI")
        self.assertRejected("screen_capture", jpeg(width=64, height=64), "dimensions")
        no_scan = jpeg()
        sos = no_scan.index(b"\xff\xda")
        self.assertRejected("screen_capture", no_scan[:sos] + b"\x00" * 6000 + b"\xff\xd9", "marker expected")
        overrun = bytearray(jpeg())
        overrun[4:6] = struct.pack(">H", 0xFFF0)
        self.assertRejected("screen_capture", bytes(overrun), "")

    def test_webp_structure(self):
        self.assertRejected("screen_capture", (b"RIFF" + struct.pack("<I", 5000) + b"WEBPVP8 ").ljust(5000, b"\x00"), "")
        self.assertRejected("screen_capture", webp(riff_delta=4), "RIFF size")
        self.assertRejected("screen_capture", webp(width=50, height=50), "dimensions")
        flat = bytearray(webp())
        flat[25:] = b"\x00" * (len(flat) - 25)
        self.assertRejected("screen_capture", bytes(flat), "image data")

    def test_formats_are_not_interchangeable_and_the_size_floor_holds(self):
        self.assertRejected("screen_capture", mp4(), "not a PNG")
        self.assertRejected("screen_capture", b"GIF89a".ljust(8192, b"\x00"), "not a PNG")
        self.assertRejected("screen_recording", png(), "not an MP4")
        gradient = b"".join(b"\x00" + bytes((x + y) % 256 for x in range(200)) for y in range(150))
        self.assertRejected("screen_capture", png(raw=gradient, level=9), "smaller than 4096")


class RecordingTests(MediaTest):
    def test_real_recordings_pass(self):
        for label, data in (("mp4", mp4()), ("mp4 64-bit mdat", mp4(large=True)), ("webm", webm()), ("mkv", webm(doctype=b"matroska")),
                            ("live webm", webm(unknown=True)), ("blockgroup", webm(group=True))):
            with self.subTest(label):
                self.assertValid("screen_recording", data)
        mvhd1 = box(b"mvhd", b"\x01\x00\x00\x00" + struct.pack(">QQIQ", 0, 0, 1000, 5000) + b"\x00" * 80)
        mov = box(b"ftyp", b"qt  \x00\x00\x02\x00qt  ") + box(b"wide", b"") + box(b"mdat", noise(70000)) + box(b"moov", mvhd1 + trak())
        self.assertValid("screen_recording", mov)

    def test_mp4_structure(self):
        self.assertRejected("screen_recording", (struct.pack(">I", 24) + b"ftypisom" + b"\x00" * 12).ljust(70000, b"\x00"), "")
        self.assertRejected("screen_recording", mp4(payload=b"\x00" * 70000), "all zero")
        self.assertRejected("screen_recording", mp4(duration=0), "duration")
        self.assertRejected("screen_recording", mp4(duration=0xFFFFFFFF), "duration")
        self.assertRejected("screen_recording", mp4()[:-1], "past the end")
        self.assertRejected("screen_recording", mp4(extra=b"\x00\x00"), "")
        self.assertRejected("screen_recording", mp4(extra=box(b"moov", b"")), "more than one moov")
        self.assertRejected("screen_recording", mp4(extra=struct.pack(">I4s", 0, b"free")), "invalid size")
        data = mp4()
        overrun = data[:-70008] + struct.pack(">I4s", 70008 + 100, b"mdat") + data[-70000:]
        self.assertRejected("screen_recording", overrun, "past the end")
        no_moov = box(b"ftyp", b"isom\x00\x00\x02\x00isom") + box(b"mdat", noise(70000))
        self.assertRejected("screen_recording", no_moov, "needs ftyp, moov and mdat")
        self.assertRejected("screen_recording", box(b"mdat", noise(70000)) + no_moov, "")
        bad_child = box(b"ftyp", b"isom\x00\x00\x02\x00isom") + box(b"moov", struct.pack(">I4s", 500, b"mvhd")) + box(b"mdat", noise(70000))
        self.assertRejected("screen_recording", bad_child, "")

    def test_webm_structure(self):
        self.assertRejected("screen_recording", b"\x1a\x45\xdf\xa3".ljust(70000, b"\x00"), "")
        self.assertRejected("screen_recording", webm(segment=False), "no Segment")
        self.assertRejected("screen_recording", webm(doctype=b"avi"), "DocType")
        self.assertRejected("screen_recording", webm(payload=b"\x00" * 70000), "non-zero Cluster")
        self.assertRejected("screen_recording", webm(unknown=True, payload=b"\x00" * 70000), "non-zero Cluster")
        self.assertRejected("screen_recording", webm() + b"\x00", "after its Segment")
        self.assertRejected("screen_recording", webm()[:-1], "")
        header = element(b"\x1a\x45\xdf\xa3", element(b"\x42\x82", b"webm"))
        no_cluster = header + element(b"\x18\x53\x80\x67", tracks(1) + element(b"\xec", noise(70000)))
        self.assertRejected("screen_recording", no_cluster, "non-zero Cluster")

    def test_an_mp4_needs_a_video_track(self):  # F2
        self.assertValid("screen_recording", mp4(tracks=(b"soun", b"vide")))
        self.assertValid("screen_recording", mp4(tracks=(b"vide", b"vide")))
        for tracks in ((), (b"soun",), (b"soun", b"text"), (b"VIDE",)):
            with self.subTest(tracks=tracks):
                self.assertRejected("screen_recording", mp4(tracks=tracks), "no video track")
        ftyp, mdat = box(b"ftyp", b"isom\x00\x00\x02\x00isom"), box(b"mdat", noise(70000))
        mvhd = mvhd_box()
        hdlr = box(b"hdlr", b"\x00" * 8 + b"vide" + b"\x00" * 12)
        malformed = {
            "trak without mdia": box(b"trak", box(b"tkhd", b"\x00" * 84)),
            "mdia without hdlr": box(b"trak", box(b"mdia", box(b"mdhd", b"\x00" * 24))),
            "two mdia": box(b"trak", box(b"mdia", hdlr) * 2),
            "two hdlr": box(b"trak", box(b"mdia", hdlr * 2)),
            "short hdlr": box(b"trak", box(b"mdia", box(b"hdlr", b"\x00" * 8 + b"vi"))),
            "hdlr overruns mdia": box(b"trak", box(b"mdia", struct.pack(">I4s", 500, b"hdlr") + b"\x00" * 8 + b"vide")),
            "zero-size child": box(b"trak", struct.pack(">I4s", 0, b"mdia")),
            "trailing bytes in trak": box(b"trak", box(b"mdia", hdlr) + b"\x00\x00"),
        }
        for label, track in malformed.items():
            with self.subTest(label):
                code, _ = self.check("screen_recording", ftyp + box(b"moov", mvhd + track) + mdat)
                self.assertEqual(code, "evidence_content_invalid")
        nested = box(b"trak", box(b"edts", box(b"mdia", hdlr)) + box(b"mdia", box(b"hdlr", b"\x00" * 8 + b"soun" + b"\x00" * 12)))
        self.assertRejected("screen_recording", ftyp + box(b"moov", mvhd + nested) + mdat, "no video track")  # only mdia/hdlr counts

    def test_a_webm_needs_a_tracks_element_with_a_video_track(self):  # F3
        for label, data in (("video", webm()), ("audio and video", webm(track_types=(2, 1))), ("live", webm(unknown=True))):
            with self.subTest(label):
                self.assertValid("screen_recording", data)
        for types in (None, (), (2,), (2, 17), (0x11,)):
            with self.subTest(types=types):
                self.assertRejected("screen_recording", webm(track_types=types), "video track")
                self.assertRejected("screen_recording", webm(track_types=types, unknown=True), "video track")
        self.assertRejected("screen_recording", webm(payload=b"\x00" * 70000), "non-zero Cluster")  # a video track alone is not data
        header = element(b"\x1a\x45\xdf\xa3", element(b"\x42\x82", b"webm"))
        cluster = element(b"\x1f\x43\xb6\x75", element(b"\xa3", b"\x81\x00\x00\x80" + noise(70000)))
        entry = lambda *children: element(b"\xae", b"".join(children))  # noqa: E731
        kind = lambda value: element(b"\x83", value)  # noqa: E731
        malformed = {
            "two Tracks": tracks(1) + tracks(1),
            "two TrackTypes": element(b"\x16\x54\xae\x6b", entry(kind(b"\x01"), kind(b"\x01"))),
            "no TrackType": element(b"\x16\x54\xae\x6b", entry(element(b"\xd7", b"\x01"))),
            "empty TrackType": element(b"\x16\x54\xae\x6b", entry(kind(b""))),
            "unknown-size TrackEntry": element(b"\x16\x54\xae\x6b", b"\xae\x01" + b"\xff" * 7 + kind(b"\x01")),
            "TrackEntry overruns Tracks": element(b"\x16\x54\xae\x6b", b"\xae\x89" + kind(b"\x01")),
            "unknown-size Tracks": b"\x16\x54\xae\x6b\x01" + b"\xff" * 7 + entry(kind(b"\x01")),
            "huge Tracks": b"\x16\x54\xae\x6b" + b"\x01" + (wa.TRACKS_MAX_BYTES + 1).to_bytes(7, "big"),
        }
        for label, part in malformed.items():
            with self.subTest(label):
                code, _ = self.check("screen_recording", header + element(b"\x18\x53\x80\x67", part + cluster))
                self.assertEqual(code, "evidence_content_invalid")
        ok = header + element(b"\x18\x53\x80\x67", element(b"\x16\x54\xae\x6b", element(b"\xec", b"\x00" * 4) + entry(kind(b"\x00\x01"))) + cluster)
        self.assertValid("screen_recording", ok)  # Void elements are skipped; a two-byte TrackType 1 is still video

    def test_captures_need_real_image_content(self):  # sibling of F2/F3: every capture format already needs pixels
        self.assertRejected("screen_capture", png(raw=raw_rows(value=7), level=0), "blank")
        self.assertRejected("screen_capture", jpeg(entropy=b"\x00" * 6000), "all zero")
        flat = bytearray(webp())
        flat[25:] = b"\x00" * (len(flat) - 25)
        self.assertRejected("screen_capture", bytes(flat), "image data")

    def test_recordings_larger_than_the_json_limit_are_walked_and_hashed_whole(self):
        data = mp4(payload=noise(wa.ARTIFACT_MAX_BYTES + 4096))
        self.assertValid("screen_recording", data)
        self.assertRejected("screen_recording", data[:-1], "past the end")


class MediaInTheGateTests(RunTest):
    def test_a_zero_padded_capture_cannot_award_a_tier(self):
        root = temporary(self)
        padded = (wa.PNG + chunk(b"IHDR", struct.pack(">IIBBBBB", 1280, 720, 8, 2, 0, 0, 0))).ljust(8192, b"\x00")
        from test_aw09_gate import recipient_run

        def change(steps):
            steps["first_launch_empty"] = [("screen_capture", padded)]
            steps["cold_update_all_and_play"][0] = ("screen_recording", mp4(payload=b"\x00" * 70000))
        verdict = self.gate(recipient_run(root, change), root)
        self.assertEqual(codes(verdict, "first_launch_empty"), {"evidence_content_invalid", "case_missing_evidence_kind",
                                                               "case_tier_below_minimum"})
        self.assertEqual(verdict["cases"]["first_launch_empty"]["effective_tier"], "fixture")
        self.assertEqual(verdict["cases"]["cold_update_all_and_play"]["effective_tier"], "engine_test")

    def test_the_ref_command_checks_structure(self):
        root = temporary(self)
        (root / "evidence").mkdir()
        (root / "evidence/padded.png").write_bytes(png()[:200].ljust(8192, b"\x00"))
        (root / "evidence/real.png").write_bytes(png())
        for name, expected in (("padded.png", 1), ("real.png", 0)):
            with self.subTest(name), redirect_stdout(io.StringIO()) as out:
                self.assertEqual(wa.main(["ref", str(root), str(root / "evidence" / name), "screen_capture"]), expected)
            self.assertEqual("error" in json.loads(out.getvalue()), bool(expected))

    def test_the_complete_run_uses_only_structurally_valid_media(self):
        for item in self.complete["cases"]:
            for ref in item["evidence"]:
                if ref["kind"] in wa.MEDIA:
                    self.assertIsNone(wa.check_evidence(self.root, ref))


if __name__ == "__main__":
    unittest.main()
