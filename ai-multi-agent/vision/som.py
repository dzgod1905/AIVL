"""Set-of-Marks (SoM): number every element and let the LLM pick an ID.

The core anti-hallucination trick (Microsoft SoM paper; the same mechanism
OmniParser feeds GPT-4V): instead of asking a language model for pixel
coordinates - which frontier VLMs are demonstrably bad at (GPT-4o: 0.8% on
ScreenSpot-Pro) - we draw a numbered badge on every detected element and ask
for a NUMBER. The model does language-level selection ("the AC toggle is
[7]"), the detector owns geometry. Wrong numbers are caught by validation;
wrong coordinates would just click the wrong pixel.
"""
from __future__ import annotations

from typing import Any

from PIL import Image, ImageDraw, ImageFont

_FONT_CANDIDATES = [
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


def _font(size: int):
    for path in _FONT_CANDIDATES:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size)
    except TypeError:
        return ImageFont.load_default()


def assign_marks(elements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Stable reading order (top-to-bottom rows, then left-to-right) so the
    same screen always yields the same numbering - important for few-shot
    prompts and for humans reading the log."""
    ordered = sorted(elements, key=lambda e: (e["bbox"][1] // 40, e["bbox"][0]))
    for i, el in enumerate(ordered):
        el["element_id"] = i
    return ordered


def draw_som(image: Image.Image, elements: list[dict[str, Any]]) -> Image.Image:
    """Annotated copy: element boxes + numbered badges (the image evidence that
    goes in the report, and the visual input for VLM-assisted healing)."""
    img = image.convert("RGB").copy()
    d = ImageDraw.Draw(img)
    font = _font(22)
    for el in elements:
        x, y, w, h = el["bbox"]
        color = "#FF3B30" if el.get("interactable") else "#FF9500"
        d.rectangle([x, y, x + w, y + h], outline=color, width=2)
        label = str(el["element_id"])
        try:
            l, t, r, b = d.textbbox((0, 0), label, font=font)
            tw, th = r - l, b - t
        except Exception:
            tw, th = 14 * len(label), 18
        bx = max(0, x - 2)
        by = max(0, y - th - 8)
        d.rectangle([bx, by, bx + tw + 10, by + th + 6], fill=color)
        d.text((bx + 5, by + 2), label, font=font, fill="#FFFFFF")
    return img


def element_table(elements: list[dict[str, Any]], max_items: int = 80) -> str:
    """Compact textual view for the planner prompt: one line per element.

        [7] toggle "AC" state=off center=(595,456) src=rtdetr
    """
    lines = []
    for el in elements[:max_items]:
        parts = [f"[{el['element_id']}]", el["type"]]
        if el.get("text"):
            parts.append(f'"{el["text"]}"')
        if el.get("state"):
            parts.append(f"state={el['state']}")
        cx, cy = el["center"]
        parts.append(f"center=({cx},{cy})")
        if not el.get("interactable"):
            parts.append("(display-only)")
        lines.append(" ".join(parts))
    if len(elements) > max_items:
        lines.append(f"... and {len(elements) - max_items} more")
    return "\n".join(lines)
