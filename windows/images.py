"""Images attached to a message, as data URLs the model's vision encoder reads."""
import base64

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
# Longer side in pixels. Qwen's vision encoder uses one token per 32x32 pixels, so 1280 px is at most about 1,600
# tokens, and text in a screenshot stays readable.
IMAGE_SIDE = 1280


def image_data(image):
    """A PNG data URL for a QImage or an image file path, scaled down to IMAGE_SIDE."""
    from PySide6.QtCore import QBuffer, QIODevice, Qt
    from PySide6.QtGui import QImage

    if not isinstance(image, QImage):
        image = QImage(str(image))
    if image.isNull():
        raise ValueError("This image could not be read.")
    if max(image.width(), image.height()) > IMAGE_SIDE:
        image = image.scaled(IMAGE_SIDE, IMAGE_SIDE, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    image.save(buffer, "PNG")
    return "data:image/png;base64," + base64.b64encode(bytes(buffer.data())).decode()


def clipboard_image():
    """The image on the Windows clipboard as a QImage, or None. Works in a console program without Qt's GUI."""
    import ctypes
    from ctypes import wintypes

    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    user32.GetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
    kernel32.GlobalSize.restype = ctypes.c_size_t
    kernel32.GlobalSize.argtypes = [wintypes.HANDLE]
    kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
    CF_DIB = 8
    if not user32.OpenClipboard(None):
        return None
    try:
        handle = user32.GetClipboardData(CF_DIB)
        if not handle:
            return None
        pointer = kernel32.GlobalLock(handle)
        try:
            dib = ctypes.string_at(pointer, kernel32.GlobalSize(handle))
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()
    return dib_image(dib)


def dib_image(dib):
    """A QImage from a clipboard DIB, which is a BMP file without its 14-byte file header."""
    import struct
    from PySide6.QtGui import QImage

    header, bits, compression, used = struct.unpack_from("<I", dib)[0], struct.unpack_from("<H", dib, 14)[0], \
        struct.unpack_from("<I", dib, 16)[0], struct.unpack_from("<I", dib, 32)[0]
    # The pixels start after the info header, the colour masks of a BI_BITFIELDS image and the palette.
    palette = (used or (1 << bits if bits <= 8 else 0)) * 4 + (12 if compression == 3 and header == 40 else 0)
    bmp = b"BM" + struct.pack("<IHHI", 14 + len(dib), 0, 0, 14 + header + palette) + dib
    image = QImage.fromData(bmp, "BMP")
    return None if image.isNull() else image
