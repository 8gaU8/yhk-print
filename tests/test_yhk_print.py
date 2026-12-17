import os
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import usb.core
from PIL import Image

import yhk_print as yhk

REPLY = b"HV=V1.0A,SV=V1.01,VOLT=4022mv,DPI=384,"


class FakeInterface(list):
    """A printer that answers status queries until it has seen more than `rasters`."""

    bInterfaceNumber = 0

    def __init__(self, rasters: int, stale: bytes = b"") -> None:
        self.rasters, self.received = rasters, b""
        self.replies = [stale] if stale else []
        self.confirmed = self.most_waiting = 0
        super().__init__(
            [
                SimpleNamespace(bEndpointAddress=0x82, read=self.read),
                SimpleNamespace(bEndpointAddress=0x02, write=self.write),
            ]
        )

    def read(self, size: int, timeout: int) -> bytes:
        if not self.replies:
            raise usb.core.USBTimeoutError("timeout")
        if self.sent_rasters():
            self.confirmed += 5
        return self.replies.pop(0)

    def sent_rasters(self) -> int:
        return self.received.count(b"\x1d\x76\x30\x00")

    def write(self, data: bytes, timeout: int) -> int:
        accepted = data[:4096]
        self.received += accepted
        self.most_waiting = max(self.most_waiting, self.sent_rasters() - self.confirmed)
        if self.received.endswith(yhk.STATUS) and self.sent_rasters() <= self.rasters:
            self.replies.append(REPLY)
        return len(accepted)


def usb_job(image: Image.Image) -> bytes:
    """250 rows: rasters of 24 rows, confirmed after the 5th, 10th and 11th."""
    parts = yhk.build_blocks(image, 24)
    groups = [parts[:5], parts[5:10], parts[10:]]
    return yhk.STATUS + b"".join(b"".join(group) + yhk.STATUS for group in groups)


class RenderTests(unittest.TestCase):
    def render(self, image: Image.Image, **options) -> Image.Image:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "image.png")
            image.save(path)
            return yhk.render(str(path), **options)

    def test_scales_to_paper_width_and_treats_transparency_as_white(self) -> None:
        source = Image.new("RGBA", (96, 50))
        source.paste("black", (0, 0, 48, 50))
        image = self.render(source, dither=False)
        self.assertEqual(image.size, (384, 200))
        [job] = yhk.build_blocks(image, image.height)
        row = job[len(yhk.START) + 9 :][:48]
        self.assertEqual((row[:23], row[-23:]), (b"\xff" * 23, b"\x00" * 23))

    def test_rotates_clockwise(self) -> None:
        source = Image.new("L", (384, 384), "white")
        source.paste("black", (0, 0, 384, 100))
        image = self.render(source, rotate=90, dither=False)
        self.assertEqual((image.getpixel((380, 200)), image.getpixel((3, 200))), (0, 255))

    def test_halftone_keeps_the_brightness_in_separate_dots(self) -> None:
        for spacing in (0.5, 1, 1.5, 5):
            for level in (0, 64, 128, 191, 255):
                with self.subTest(spacing=spacing, level=level):
                    gray = Image.new("L", (384, 792), level)
                    image = yhk.apply_halftone(gray, spacing)
                    white = image.convert("L").resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))
                    self.assertAlmostEqual(white, level, delta=8)  # 36 steps at 0.5 mm
        # At 1 mm a light gray has a dot at the corner and the next one half a tile away.
        light = yhk.apply_halftone(Image.new("L", (384, 22), 230), 1)
        self.assertEqual([light.getpixel(at) for at in ((0, 0), (5, 0), (11, 0))], [0, 255, 0])

    def test_blocks_cover_every_row_once(self) -> None:
        image = Image.effect_noise((384, 250), 80).convert("1")
        blocks = yhk.build_blocks(image, 120)
        self.assertTrue(blocks[0].startswith(yhk.START + b"\x1f"))  # the darkest by default
        self.assertTrue(yhk.build_blocks(image, 120, 0)[0].startswith(yhk.START + b"\x00"))
        blocks[0] = blocks[0].removeprefix(yhk.START + b"\x1f")
        blocks[-1] = blocks[-1].removesuffix(yhk.FEED)
        self.assertEqual([int.from_bytes(b[6:8], "little") for b in blocks], [120, 120, 10])
        [whole] = yhk.build_blocks(image, 250)
        rows = whole.removeprefix(yhk.START + b"\x1f").removesuffix(yhk.FEED)[8:]
        self.assertEqual(b"".join(b[8:] for b in blocks), rows)


class UsbTests(unittest.TestCase):
    def setUp(self) -> None:
        self.image = Image.new("1", (384, 250))
        now = iter(range(0, 10**6))  # Each clock read is a second, so nothing waits.
        for target, name, value in (
            (yhk.usb.util, "claim_interface", lambda *_: None),
            (yhk.usb.util, "dispose_resources", lambda *_: None),
            (yhk.time, "monotonic", lambda: next(now)),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_prints_every_block(self) -> None:
        printer = FakeInterface(rasters=11)
        yhk.print_usb(None, printer, self.image)
        self.assertEqual(printer.received, usb_job(self.image))

    def test_never_overfills_the_printer(self) -> None:
        printer = FakeInterface(rasters=100)
        yhk.print_usb(None, printer, Image.new("1", (384, 1000)))
        self.assertEqual((printer.sent_rasters(), printer.most_waiting), (42, 10))

    def test_stops_when_a_reply_is_missing(self) -> None:
        printer = FakeInterface(rasters=5)
        with self.assertRaisesRegex(yhk.PrintError, "no reply"):
            yhk.print_usb(None, printer, Image.new("1", (384, 1000)))
        self.assertEqual(printer.sent_rasters(), 15)

    def test_sends_no_image_to_a_device_that_does_not_identify_itself(self) -> None:
        printer = FakeInterface(rasters=-1)
        with self.assertRaisesRegex(yhk.PrintError, "did not answer"):
            yhk.print_usb(None, printer, self.image)
        self.assertEqual(printer.received, yhk.STATUS)


class FindPrinterTests(unittest.TestCase):
    def test_prefers_usb_and_falls_back_to_bluetooth_except_on_linux(self) -> None:
        for linux, via, plugged, expected in (
            (False, "auto", True, "USB"),
            (False, "auto", False, "Bluetooth"),
            (False, "ble", True, "Bluetooth"),
            (False, "usb", False, None),
            (True, "auto", True, "USB"),
            (True, "auto", False, None),
            (True, "ble", True, None),
        ):
            with (
                self.subTest(linux=linux, via=via, plugged=plugged),
                patch.object(yhk, "LINUX", linux),
                patch.object(yhk, "find_usb", lambda plugged=plugged: print if plugged else None),
            ):
                if expected:
                    self.assertEqual(yhk.find_printer(via)[0], expected)
                else:
                    self.assertRaises(yhk.PrintError, yhk.find_printer, via)


class LinuxTests(unittest.TestCase):
    """A socket stands in for /dev/usb/lp0: both are read and written without blocking."""

    def run_job(self, image: Image.Image, stale: bytes = b"") -> bytes:
        ours, printer = socket.socketpair()
        ours.setblocking(False)
        received = bytearray()

        def answer() -> None:
            answered = 0
            while data := printer.recv(4096):
                received.extend(data)
                while answered < received.count(yhk.STATUS):  # Replies can arrive together.
                    answered += 1
                    printer.sendall(REPLY[:10])
                    printer.sendall(REPLY[10:])

        printer.sendall(stale)
        thread = threading.Thread(target=answer)
        thread.start()
        try:
            with patch.object(yhk.os, "open", lambda *_: os.dup(ours.fileno())):
                yhk.print_lp("/dev/usb/lp0", image)
        finally:
            ours.close()
            thread.join(5)
            printer.close()
        return bytes(received)

    def test_prints_every_block_and_skips_a_stale_reply(self) -> None:
        image = Image.linear_gradient("L").resize((384, 250)).convert("1")
        self.assertEqual(self.run_job(image, stale=REPLY), usb_job(image))

    def test_explains_missing_permission(self) -> None:
        with (
            patch.object(yhk.os, "open", side_effect=PermissionError),
            self.assertRaisesRegex(yhk.PrintError, "usermod"),
        ):
            yhk.print_lp("/dev/usb/lp0", Image.new("1", (384, 8)))


if __name__ == "__main__":
    unittest.main()
