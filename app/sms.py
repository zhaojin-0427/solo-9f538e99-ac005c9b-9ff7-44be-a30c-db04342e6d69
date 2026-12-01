"""SMS encoding detection and segment counting.

Rules implemented (per dispatcher requirements):

* GSM-7 (3GPP TS 23.038 default alphabet): every basic character counts as
  1 unit, every extended character (escape table) counts as 2 units.
* If the message contains any character outside GSM-7 (basic + extended),
  the WHOLE message is charged in UTF-16 code units (UCS-2 encoding):
  BMP characters count as 1 unit, astral characters (surrogate pairs) as 2.
* Capacities: single segment 160 (GSM-7) / 70 (UCS-2); each concatenated
  segment 153 (GSM-7) / 67 (UCS-2).
* Segmentation is greedy and must never split an extended GSM-7 character
  (escape + code) or a UTF-16 surrogate pair across two segments.  When a
  2-unit character would straddle the boundary it is moved entirely to the
  next segment, wasting one unit in the current segment.

This module is pure standard library so it can be unit-tested without the
web framework.
"""

from __future__ import annotations

from dataclasses import dataclass

# 3GPP TS 23.038 default alphabet, basic table (128 characters, 1 unit each).
GSM7_BASIC = frozenset(
    "@£$¥èéùìòÇ\nØø\rÅå"
    "Δ_ΦΓΛΩΠΨΣΘΞ\x1bÆæßÉ"
    " !\"#¤%&'()*+,-./"
    "0123456789:;<=>?"
    "¡ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "ÄÖÑÜ§¿"
    "abcdefghijklmnopqrstuvwxyz"
    "äöñüà"
)

# Extension table characters (each sent as ESC + code, i.e. 2 units):
# form-feed, ^ { } \ [ ] ~ | and the euro sign.
GSM7_EXTENDED = frozenset("\f^{}\\[~]|€")

ENCODING_GSM7 = "gsm7"
ENCODING_UCS2 = "ucs2"

GSM7_SINGLE_CAPACITY = 160
GSM7_CONCAT_CAPACITY = 153
UCS2_SINGLE_CAPACITY = 70
UCS2_CONCAT_CAPACITY = 67


@dataclass(frozen=True)
class SegmentInfo:
    """Result of measuring one message body."""

    encoding: str          # "gsm7" or "ucs2"
    units: int             # total charged units (septets / UTF-16 code units)
    segments: int          # number of SMS segments the message needs
    single_capacity: int   # capacity when the message fits in one segment
    segment_capacity: int  # capacity per concatenated segment


def is_gsm7(text: str) -> bool:
    """True when every character of *text* is encodable in GSM-7."""
    return all(ch in GSM7_BASIC or ch in GSM7_EXTENDED for ch in text)


def _atom_widths(text: str, encoding: str) -> list[int]:
    """Per-character charged widths; 2-unit characters stay atomic."""
    if encoding == ENCODING_GSM7:
        return [2 if ch in GSM7_EXTENDED else 1 for ch in text]
    return [2 if ord(ch) > 0xFFFF else 1 for ch in text]


def _pack(widths: list[int], capacity: int) -> int:
    """Greedy segment packing that never splits a 2-unit character."""
    segments = 1
    used = 0
    for width in widths:
        if used + width > capacity:
            segments += 1
            used = 0
        used += width
    return segments


def count_segments(text: str) -> SegmentInfo:
    """Measure *text* and return encoding, charged units and segment count."""
    if is_gsm7(text):
        encoding = ENCODING_GSM7
        single, concat = GSM7_SINGLE_CAPACITY, GSM7_CONCAT_CAPACITY
    else:
        encoding = ENCODING_UCS2
        single, concat = UCS2_SINGLE_CAPACITY, UCS2_CONCAT_CAPACITY

    widths = _atom_widths(text, encoding)
    total = sum(widths)
    if total <= single:
        # An empty body is treated as one (empty) segment.
        segments = 1
    else:
        segments = _pack(widths, concat)
    return SegmentInfo(
        encoding=encoding,
        units=total,
        segments=segments,
        single_capacity=single,
        segment_capacity=concat,
    )
