"""Deterministic PNG comparison for explicitly approved screenshot pairs."""
from __future__ import annotations

import binascii
import hashlib
import re
import struct
import zlib

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MAX_PNG_BYTES = 32 * 1024 * 1024
MAX_PIXELS = 16_000_000
_EVIDENCE_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,79}$")


class VisualVerificationError(ValueError):
    pass


def _decode_png(data: bytes) -> tuple[int, int, bytes]:
    if not isinstance(data, bytes) or len(data) > MAX_PNG_BYTES or not data.startswith(PNG_SIGNATURE):
        raise VisualVerificationError("invalid_png")
    offset = len(PNG_SIGNATURE)
    width = height = bit_depth = color_type = None
    compressed = bytearray()
    seen_header = seen_end = False
    while offset + 12 <= len(data):
        length = struct.unpack(">I", data[offset:offset + 4])[0]
        kind = data[offset + 4:offset + 8]
        end = offset + 12 + length
        if length > MAX_PNG_BYTES or end > len(data):
            raise VisualVerificationError("truncated_png")
        payload = data[offset + 8:offset + 8 + length]
        expected_crc = struct.unpack(">I", data[offset + 8 + length:end])[0]
        if binascii.crc32(kind + payload) & 0xFFFFFFFF != expected_crc:
            raise VisualVerificationError("png_crc_mismatch")
        if kind == b"IHDR":
            if seen_header or length != 13:
                raise VisualVerificationError("invalid_png_header")
            width, height, bit_depth, color_type, compression, filtering, interlace = struct.unpack(">IIBBBBB", payload)
            if (not width or not height or width * height > MAX_PIXELS or bit_depth != 8
                    or color_type not in (2, 6) or compression != 0 or filtering != 0 or interlace != 0):
                raise VisualVerificationError("unsupported_png_format")
            seen_header = True
        elif kind == b"IDAT":
            if not seen_header or seen_end or len(compressed) + length > MAX_PNG_BYTES:
                raise VisualVerificationError("invalid_png_data")
            compressed.extend(payload)
        elif kind == b"IEND":
            if length != 0 or not seen_header:
                raise VisualVerificationError("invalid_png_end")
            seen_end = True
            offset = end
            break
        elif kind == b"tRNS":
            raise VisualVerificationError("unsupported_png_transparency")
        elif kind[:1].isupper():
            raise VisualVerificationError("unsupported_png_critical_chunk")
        offset = end
    if not seen_end or offset != len(data) or width is None or height is None:
        raise VisualVerificationError("invalid_png_chunks")
    channels = 3 if color_type == 2 else 4
    stride = width * channels
    try:
        inflater = zlib.decompressobj()
        expected_length = (stride + 1) * height
        raw = inflater.decompress(bytes(compressed), expected_length + 1)
        if inflater.unconsumed_tail or inflater.unused_data or not inflater.eof:
            raise VisualVerificationError("invalid_png_compression")
    except zlib.error as exc:
        raise VisualVerificationError("invalid_png_compression") from exc
    if len(raw) != (stride + 1) * height:
        raise VisualVerificationError("invalid_png_scanlines")
    decoded = bytearray(stride * height)
    source_offset = 0
    for y in range(height):
        filter_type = raw[source_offset]
        source_offset += 1
        scanline = raw[source_offset:source_offset + stride]
        source_offset += stride
        prior_start = (y - 1) * stride
        target_start = y * stride
        for x in range(stride):
            left = decoded[target_start + x - channels] if x >= channels else 0
            above = decoded[prior_start + x] if y else 0
            upper_left = decoded[prior_start + x - channels] if y and x >= channels else 0
            if filter_type == 0:
                predictor = 0
            elif filter_type == 1:
                predictor = left
            elif filter_type == 2:
                predictor = above
            elif filter_type == 3:
                predictor = (left + above) // 2
            elif filter_type == 4:
                p = left + above - upper_left
                pa, pb, pc = abs(p - left), abs(p - above), abs(p - upper_left)
                predictor = left if pa <= pb and pa <= pc else above if pb <= pc else upper_left
            else:
                raise VisualVerificationError("unsupported_png_filter")
            decoded[target_start + x] = (scanline[x] + predictor) & 0xFF
    rgba = bytearray(width * height * 4)
    if channels == 4:
        rgba[:] = decoded
    else:
        for i in range(width * height):
            rgba[i * 4:i * 4 + 3] = decoded[i * 3:i * 3 + 3]
            rgba[i * 4 + 3] = 255
    return width, height, bytes(rgba)


def compare_png_screenshots(before_png: bytes, after_png: bytes, *, before_ref: str,
                            after_ref: str, approved_before: bool, approved_after: bool,
                            channel_threshold: int = 0) -> dict[str, object]:
    if approved_before is not True or approved_after is not True:
        raise VisualVerificationError("explicit_screenshot_approval_required")
    if (not isinstance(before_ref, str) or not _EVIDENCE_REF.fullmatch(before_ref)
            or not isinstance(after_ref, str) or not _EVIDENCE_REF.fullmatch(after_ref)):
        raise VisualVerificationError("screenshot_evidence_reference_required")
    if type(channel_threshold) is not int or not 0 <= channel_threshold <= 255:
        raise VisualVerificationError("invalid_threshold")
    width_a, height_a, pixels_a = _decode_png(before_png)
    width_b, height_b, pixels_b = _decode_png(after_png)
    if (width_a, height_a) != (width_b, height_b):
        raise VisualVerificationError("screenshot_dimensions_changed")
    changed = 0
    abs_total = 0
    min_x, min_y, max_x, max_y = width_a, height_a, -1, -1
    for pos in range(0, len(pixels_a), 4):
        delta = max(abs(pixels_a[pos + channel] - pixels_b[pos + channel]) for channel in range(4))
        abs_total += sum(abs(pixels_a[pos + channel] - pixels_b[pos + channel]) for channel in range(4))
        if delta > channel_threshold:
            changed += 1
            pixel = pos // 3
            x, y = pixel % width_a, pixel // width_a
            min_x, min_y, max_x, max_y = min(min_x, x), min(min_y, y), max(max_x, x), max(max_y, y)
    total = width_a * height_a
    return {
        "kind": "visual_comparison",
        "dimensions": {"width": width_a, "height": height_a},
        "changed_pixels": changed,
        "total_pixels": total,
        "changed_ratio": changed / total,
        "mean_absolute_channel_difference": abs_total / (total * 4),
        "difference_bounds": None if changed == 0 else {
            "left": min_x, "top": min_y, "right": max_x, "bottom": max_y,
        },
        "threshold": channel_threshold,
        "before": {"reference": before_ref.strip(), "sha256": hashlib.sha256(before_png).hexdigest()},
        "after": {"reference": after_ref.strip(), "sha256": hashlib.sha256(after_png).hexdigest()},
        "method": "exact_rgba_channel_threshold",
        "interpretation": "deterministic_pixel_delta_not_semantic_visual_quality",
    }
