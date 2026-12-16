import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import usb.core
from PIL import Image

import yhk_print as yhk

REPLY = b"HV=V1.0A,SV=V1.01,VOLT=4022mv,DPI=384,"


class FakeInterface(list):
    """A printer that answers status queries until it has seen `blocks` rasters."""

    bInterfaceNumber = 0

    def __init__(self, blocks: int, stale: bytes = b"") -> None:
        self.blocks, self.received = blocks, b""
        self.replies = [stale] if stale else []
        super().__init__(
            [
                SimpleNamespace(bEndpointAddress=0x82, read=self.read),
                SimpleNamespace(bEndpointAddress=0x02, write=self.write),
            ]
        )

    def read(self, size: int, timeout: int) -> bytes:
        if not self.replies:
            raise usb.core.USBTimeoutError("timeout")
        return self.replies.pop(0)

    def write(self, data: bytes, timeout: int) -> int:
        accepted = data[:4096]
        self.received += accepted
        if accepted == yhk.STATUS and self.received.count(b"\x1d\x76\x30\x00") <= self.blocks:
            self.replies.append(REPLY)
        return len(accepted)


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
        row = job[len(yhk.START) + 8 :][:48]
        self.assertEqual((row[:23], row[-23:]), (b"\xff" * 23, b"\x00" * 23))

    def test_rotates_clockwise(self) -> None:
        source = Image.new("L", (384, 384), "white")
        source.paste("black", (0, 0, 384, 100))
        image = self.render(source, rotate=90, dither=False)
        self.assertEqual((image.getpixel((380, 200)), image.getpixel((3, 200))), (0, 255))

    def test_blocks_cover_every_row_once(self) -> None:
        image = Image.effect_noise((384, 250), 80).convert("1")
        blocks = yhk.build_blocks(image, 120)
        blocks[0] = blocks[0].removeprefix(yhk.START)
        blocks[-1] = blocks[-1].removesuffix(yhk.FEED)
        self.assertEqual([int.from_bytes(b[6:8], "little") for b in blocks], [120, 120, 10])
        [whole] = yhk.build_blocks(image, 250)
        rows = whole.removeprefix(yhk.START).removesuffix(yhk.FEED)[8:]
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
        printer = FakeInterface(blocks=3)
        yhk.print_usb(None, printer, self.image)
        expected = yhk.STATUS + b"".join(
            block + yhk.STATUS for block in yhk.build_blocks(self.image, 120)
        )
        self.assertEqual(printer.received, expected)

    def test_stops_at_the_first_unconfirmed_block(self) -> None:
        printer = FakeInterface(blocks=1)
        with self.assertRaisesRegex(yhk.PrintError, "no reply"):
            yhk.print_usb(None, printer, self.image)
        self.assertEqual(printer.received.count(b"\x1d\x76\x30\x00"), 2)

    def test_sends_no_image_to_a_device_that_does_not_identify_itself(self) -> None:
        printer = FakeInterface(blocks=-1)
        with self.assertRaisesRegex(yhk.PrintError, "did not answer"):
            yhk.print_usb(None, printer, self.image)
        self.assertEqual(printer.received, yhk.STATUS)


if __name__ == "__main__":
    unittest.main()
