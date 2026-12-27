"""GTS rim artwork: data only, read by rim_artwork.py.

Control positions and input codes are layout facts from local reference notes
(factory layout); the outline is HIDRelay's own hand-drawn vector art, with
proportions checked by eye against the maker's product photos (https://simagic.com/pages/details-gts).
Shapes draw in order with HIDRelay's palette roles; edit the numbers to correct it.
"""

ARTWORK = {
    "rim": "gts",
    "centre": 124.9,
    "rpm": [105.5, 62.3, 39.6, 7.3, 9],
    "shapes": [
        {"path": "M 62.5 55.4 C 66.9 54.3 70.7 56.5 71.2 59.8 L 72.3 105.8 C 72.3 109.1 68.5 111.3 65.2 110.2 C 60.3 108 57.6 103 57 98.1 L 56.5 65.3 C 56.5 59.8 58.7 56.5 62.5 55.4 Z", "fill": "plate", "mirror": True},
        {"path": "M 58.1 82.5 L 71.5 82.5", "fill": "none", "pen": "ring", "mirror": True},
        {"path": "M 207 81.7 C 207 127 170.2 163.8 124.9 163.8 C 79.6 163.8 42.8 127 42.8 81.7 C 42.8 36.4 79.6 -0.4 124.9 -0.4 C 170.2 -0.4 207 36.4 207 81.7 Z M 194.5 81.7 C 194.5 120.1 163.3 151.3 124.9 151.3 C 86.5 151.3 55.3 120.1 55.3 81.7 C 55.3 43.3 86.5 12.1 124.9 12.1 C 163.3 12.1 194.5 43.3 194.5 81.7 Z", "fill": "ring"},
        {"path": "M 196.1 81.7 C 196.1 121 164.2 152.9 124.9 152.9 C 85.6 152.9 53.7 121 53.7 81.7 C 53.7 42.4 85.6 10.5 124.9 10.5 C 164.2 10.5 196.1 42.4 196.1 81.7 Z", "fill": "none", "pen": "plate"},
        {"path": "M 69.3 123.6 L 59.3 131.1", "fill": "none"},
        {"path": "M 180.5 123.6 L 190.5 131.1", "fill": "none"},
        {"path": "M 92.1 69.7 C 81.1 68.6 70.2 68 63.6 64.7 C 57.6 61.5 53.7 67.5 52.6 81.7 C 53.7 95.9 57.6 102.5 63.6 99.2 C 70.7 95.9 81.7 94.3 92.1 93.7 Z", "fill": "ring", "pen": "none", "mirror": True},
        {"path": "M 93.2 69.7 C 81.1 68.6 70.2 68 59.8 63.1", "fill": "none", "mirror": True},
        {"path": "M 93.2 93.7 C 81.7 94.3 70.7 95.9 59.8 100.9", "fill": "none", "mirror": True},
        {"path": "M 83.8 72.9 C 75.6 75.7 73.4 86.6 83.8 90.5", "fill": "none", "pen": "plate", "mirror": True},
        {"path": "M 124.9 128.2 L 115 128.2 C 114.5 138.6 110.7 146.8 105.7 152.9 L 124.9 152.9 L 144.1 152.9 C 139.1 146.8 135.3 138.6 134.8 128.2 L 124.9 128.2 Z", "fill": "ring", "pen": "none"},
        {"path": "M 115 128.2 C 114.5 138.6 110.7 146.8 106.8 150.7", "fill": "none", "mirror": True},
        {"path": "M 116.1 133.2 L 133.7 133.2", "fill": "none", "pen": "plate"},
        {"rect": [121.9, 0.0, 6.0, 11.9, 1.2], "fill": "mark", "pen": "none"},
        {"path": "M 124.9 59.5 L 111.8 59.5 C 106.8 59.5 105.2 52.7 98.1 52.1 L 88.8 51.9 C 83.3 52.1 80.6 56.5 80.8 61.5 C 81.1 66.4 84.9 68.6 89.9 70.2 C 93.2 72.4 93.7 77.3 93.2 81.2 L 93.2 91.5 C 92.6 95.4 88.2 96.5 84.4 99.2 C 80 103 80 112.9 84.9 116.2 C 89.3 118.9 94.8 117.3 99.7 116.7 C 105.2 121.7 110.7 123.8 115.6 124.4 C 117.8 125.5 118.3 128.2 120 130.4 L 124.9 130.4 L 129.8 130.4 C 131.5 128.2 132 125.5 134.2 124.4 C 139.1 123.8 144.6 121.7 150.1 116.7 C 155 117.3 160.5 118.9 164.9 116.2 C 169.8 112.9 169.8 103 165.4 99.2 C 161.6 96.5 157.2 95.4 156.7 91.5 L 156.7 81.2 C 156.1 77.3 156.7 72.4 159.9 70.2 C 164.9 68.6 168.7 66.4 169 61.5 C 169.2 56.5 166.5 52.1 161 51.9 L 151.7 52.1 C 144.6 52.7 143 59.5 138 59.5 L 124.9 59.5 Z", "fill": "plate"},
        {"path": "M 124.9 62 L 103.5 62 C 100.3 62 99.2 65.3 100.8 68.6 L 103.5 71.3 L 124.9 71.3 L 146.2 71.3 L 149 68.6 C 150.6 65.3 149.5 62 146.2 62 L 124.9 62 Z", "fill": "none", "pen": "ring"},
        {"path": "M 124.9 104.7 C 116.7 104.7 111.2 99.8 105.7 100.3 C 99.2 101.4 97.5 111.3 102.5 116.7 C 109 122.2 116.7 123.3 124.9 123.3 C 133.1 123.3 140.8 122.2 147.3 116.7 C 152.3 111.3 150.6 101.4 144.1 100.3 C 138.6 99.8 133.1 104.7 124.9 104.7 Z", "fill": "none", "pen": "ring"},
        {"path": "M 94.8 70.2 C 103.5 75.7 105.7 86.6 103.5 100.3", "fill": "none", "pen": "ring", "mirror": True},
        {"ellipse": [98.1, 59.0, 1.7], "fill": "ring", "mirror": True},
        {"ellipse": [98.1, 59.0, 0.7], "fill": "plate", "pen": "none", "mirror": True},
        {"ellipse": [92.3, 111.3, 1.7], "fill": "ring", "mirror": True},
        {"ellipse": [92.3, 111.3, 0.7], "fill": "plate", "pen": "none", "mirror": True},
        {"ellipse": [90.2, 60.8, 6.0], "fill": "ring"},
        {"ellipse": [159.2, 60.8, 6.0], "fill": "ring"},
        {"ellipse": [98.5, 76.8, 5.8], "fill": "ring"},
        {"ellipse": [151.0, 76.8, 5.8], "fill": "ring"},
        {"ellipse": [98.0, 92.9, 6.0], "fill": "ring"},
        {"ellipse": [150.2, 92.9, 6.0], "fill": "ring"},
        {"ellipse": [90.5, 107.1, 6.0], "fill": "ring"},
        {"ellipse": [159.2, 107.1, 6.0], "fill": "ring"},
        {"ellipse": [109.8, 109.4, 5.8], "fill": "ring"},
        {"ellipse": [139.5, 109.4, 5.8], "fill": "ring"},
        {"ellipse": [125.0, 116.2, 6.0], "fill": "ring"},
    ],
    "controls": [
        {"kind": "button", "label": "Upper left", "x": 90.2, "y": 60.8, "r": 4.2, "light": "B7", "codes": [["press", 7]], "id": "c1"},
        {"kind": "button", "label": "Upper right", "x": 159.2, "y": 60.8, "r": 4.2, "light": "B4", "codes": [["press", 4]], "id": "c2"},
        {"kind": "seven_way", "label": "Left 7-way switch", "x": 98.5, "y": 76.8, "r": 4.0, "codes": [["press", 18], ["up", 22], ["right", 23], ["down", 20], ["left", 17], ["clockwise", 31], ["counterclockwise", 32]], "id": "c3"},
        {"kind": "seven_way", "label": "Right 7-way switch", "x": 151.0, "y": 76.8, "r": 4.0, "codes": [["press", 26], ["up", 29], ["right", 30], ["down", 28], ["left", 25], ["clockwise", 15], ["counterclockwise", 16]], "id": "c4"},
        {"kind": "button", "label": "Center left", "x": 98.0, "y": 92.9, "r": 4.2, "light": "B6", "codes": [["press", 6]], "id": "c5"},
        {"kind": "button", "label": "Center right", "x": 150.2, "y": 92.9, "r": 4.2, "light": "B2", "codes": [["press", 2]], "id": "c6"},
        {"kind": "button", "label": "Lower left", "x": 90.5, "y": 107.1, "r": 4.2, "light": "B5", "codes": [["press", 5]], "id": "c7"},
        {"kind": "button", "label": "Lower right", "x": 159.2, "y": 107.1, "r": 4.2, "light": "B1", "codes": [["press", 1]], "id": "c8"},
        {"kind": "rotary", "label": "Left rotary", "x": 109.8, "y": 109.4, "r": 4.0, "codes": [["press", 19], ["clockwise", 12], ["counterclockwise", 11]], "id": "c9"},
        {"kind": "rotary", "label": "Right rotary", "x": 139.5, "y": 109.4, "r": 4.0, "codes": [["press", 21], ["clockwise", 10], ["counterclockwise", 9]], "id": "c10"},
        {"kind": "button", "label": "Bottom", "x": 125.0, "y": 116.2, "r": 4.2, "light": "B3", "codes": [["press", 3]], "id": "c11"},
        {"kind": "paddle", "label": "Shift paddle, group 1", "x": 185.4, "y": 63.6, "w": 6.5, "h": 11, "rear": True, "codes": [["pull", 13]], "id": "c12"},
        {"kind": "paddle", "label": "Shift paddle, group 2", "x": 64.4, "y": 63.6, "w": 6.5, "h": 11, "rear": True, "codes": [["pull", 14]], "id": "c13"},
    ],
}
