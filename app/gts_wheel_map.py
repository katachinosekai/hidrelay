"""The GTS rim drawing used by the lighting controls."""

import rim_artwork
from rim_drawing import SWATCH_COLORS, RimDrawing  # noqa: F401  (re-exported)

GTS = rim_artwork.load("gts")
# Lighting buttons B1-B7 by name, from the GTS artwork data.
BUTTON_POSITIONS = {name: control.label for name, control in sorted(GTS.lights().items())}
# Verified on the wheel: lighting button Bn fires base input n. The artwork data agrees.
GTS_EXPECTED_INPUT = {name: int(name[1:]) for name in BUTTON_POSITIONS}


def button_label(button):
    return f"{BUTTON_POSITIONS[button]} ({button})"


class GtsWheelMap(RimDrawing):
    def __init__(self):
        super().__init__()
        self.set_artworks([GTS])
