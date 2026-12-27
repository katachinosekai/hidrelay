"""GT1 rim artwork: data only, read by rim_artwork.py.

Control positions and input codes are layout facts from local reference notes
(factory layout); the outline is HIDRelay's own hand-drawn vector art, with
proportions checked by eye against the maker's product photos (https://simagic.com/pages/details-gt1).
Shapes draw in order with HIDRelay's palette roles; edit the numbers to correct it.
"""

ARTWORK = {
    "rim": "gt1",
    "centre": 125.4,
    "shapes": [
        {"path": "M 66.1 46.4 C 71.2 45.8 75 48.3 75 52.8 L 75 74.5 C 75 77 72.5 78.3 69.9 77.7 L 63.5 75.7 C 61 74.5 60.3 71.3 60.6 67.4 L 61.6 51.5 C 61.9 48.3 63.5 46.7 66.1 46.4 Z", "fill": "plate", "mirror": True},
        {"path": "M 63.5 89.1 L 75 90.4 L 75 107 C 75 109.5 72.5 110.8 69.9 110.2 C 66.1 108.9 62.9 105.7 62.2 101.3 L 61.6 91.7 C 61.6 89.8 62.2 89.1 63.5 89.1 Z", "fill": "plate", "mirror": True},
        {"path": "M 205.8 81.8 C 205.8 126.2 169.8 162.2 125.4 162.2 C 81 162.2 45 126.2 45 81.8 C 45 37.4 81 1.4 125.4 1.4 C 169.8 1.4 205.8 37.4 205.8 81.8 Z M 190.2 81.8 C 190.2 117.6 161.2 146.6 125.4 146.6 C 89.6 146.6 60.6 117.6 60.6 81.8 C 60.6 46 89.6 17 125.4 17 C 161.2 17 190.2 46 190.2 81.8 Z", "fill": "ring"},
        {"path": "M 191.7 81.8 C 191.7 118.4 162 148.1 125.4 148.1 C 88.8 148.1 59.1 118.4 59.1 81.8 C 59.1 45.2 88.8 15.5 125.4 15.5 C 162 15.5 191.7 45.2 191.7 81.8 Z", "fill": "none", "pen": "plate"},
        {"path": "M 78 126 L 66.6 136.6", "fill": "none"},
        {"path": "M 172.8 126 L 184.2 136.6", "fill": "none"},
        {"rect": [122.2, 1.8, 6.4, 15.0, 1.2], "fill": "mark", "pen": "none"},
        {"path": "M 99.2 68.7 C 87.1 68.7 74.4 68.1 66.1 64.2 C 60.3 61.7 57.1 70.6 56.5 80.8 C 57.1 91.7 60.3 98.7 66.1 96.2 C 74.4 93 87.1 92.3 99.2 92.3 Z", "fill": "ring", "pen": "none", "mirror": True},
        {"path": "M 99.9 68.7 C 87.1 68.7 74.4 68.1 62.9 63", "fill": "none", "mirror": True},
        {"path": "M 99.9 92.3 C 87.1 92.3 74.4 93 62.9 98.1", "fill": "none", "mirror": True},
        {"path": "M 125.4 126.8 L 116.5 126.8 C 115.8 136.3 112.6 144 108.2 150.4 L 125.4 150.4 L 142.6 150.4 C 138.2 144 135 136.3 134.3 126.8 L 125.4 126.8 Z", "fill": "ring", "pen": "none"},
        {"path": "M 116.5 127.4 C 115.8 136.3 112.6 144 109.5 148.2", "fill": "none", "mirror": True},
        {"path": "M 117.1 133.2 L 133.7 133.2", "fill": "none", "pen": "plate"},
        {"path": "M 125.4 59.8 L 115.8 59.8 C 112 59.8 111.4 51.5 106.3 48.9 L 89 46.1 C 81.4 45.4 77.5 49.6 78.2 54.7 C 78.8 59.8 83.3 61.4 89 62.3 C 92.9 63.3 94.8 66.2 95.4 70 L 125.4 70 L 155.4 70 C 156 66.2 157.9 63.3 161.8 62.3 C 167.5 61.4 172 59.8 172.6 54.7 C 173.2 49.6 169.4 45.4 161.8 46.1 L 144.5 48.9 C 139.4 51.5 138.8 59.8 135 59.8 L 125.4 59.8 Z", "fill": "plate"},
        {"path": "M 125.4 66.2 L 103.1 66.2 C 99.2 66.2 97.3 68.1 97.3 71.9 L 97.3 89.1 C 97.3 96.2 107.5 105.7 114.5 114.7 C 117.1 118.5 117.7 123 117.7 130 L 125.4 130 L 133.1 130 C 133.1 123 133.7 118.5 136.2 114.7 C 143.3 105.7 153.5 96.2 153.5 89.1 L 153.5 71.9 C 153.5 68.1 151.6 66.2 147.7 66.2 L 125.4 66.2 Z", "fill": "plate"},
        {"path": "M 125.4 70 L 104.3 70 C 101.8 70 101.2 71.9 101.2 74.5 L 101.2 87.9 C 101.2 94.2 110.1 103.2 116.5 110.8 C 119 114 120.3 116.6 125.4 116.6 C 130.5 116.6 131.8 114 134.3 110.8 C 140.7 103.2 149.6 94.2 149.6 87.9 L 149.6 74.5 C 149.6 71.9 149 70 146.5 70 L 125.4 70 Z", "fill": "none", "pen": "ring"},
        {"path": "M 110.1 89.1 L 93.5 90.1 C 86.5 90.7 83.3 96.2 84.6 102.5 C 86.5 112.1 93.5 119.1 102.4 120.4 C 109.5 121.4 114.5 117.2 115.2 110.8 L 115.2 93.6 C 115.2 90.7 113.3 89.1 110.1 89.1 Z", "fill": "plate", "mirror": True},
        {"ellipse": [105.6, 59.5, 1.5], "fill": "ring", "mirror": True},
        {"ellipse": [105.6, 59.5, 0.6], "fill": "plate", "pen": "none", "mirror": True},
        {"ellipse": [109.8, 74.1, 1.5], "fill": "ring", "mirror": True},
        {"ellipse": [109.8, 74.1, 0.6], "fill": "plate", "pen": "none", "mirror": True},
        {"ellipse": [111.0, 116.6, 1.5], "fill": "ring", "mirror": True},
        {"ellipse": [111.0, 116.6, 0.6], "fill": "plate", "pen": "none", "mirror": True},
        {"ellipse": [109.5, 93.6, 1.5], "fill": "ring", "mirror": True},
        {"ellipse": [109.5, 93.6, 0.6], "fill": "plate", "pen": "none", "mirror": True},
        {"ellipse": [125.4, 100.0, 1.5], "fill": "ring"},
        {"ellipse": [84.6, 53.7, 7.6], "fill": "ring"},
        {"ellipse": [166.2, 53.7, 7.6], "fill": "ring"},
        {"rect": [93.2, 47.9, 8.2, 14.2, 2], "fill": "ring"},
        {"rect": [149.4, 47.9, 8.2, 14.2, 2], "fill": "ring"},
        {"ellipse": [91.9, 99.0, 7.6], "fill": "ring"},
        {"ellipse": [158.9, 99.0, 7.6], "fill": "ring"},
        {"ellipse": [102.1, 111.2, 8.6], "fill": "ring"},
        {"ellipse": [148.7, 111.2, 8.6], "fill": "ring"},
    ],
    "controls": [
        {"kind": "button", "label": "Left upper button", "x": 84.6, "y": 53.7, "r": 6.0, "codes": [["press", 2]], "id": "c1"},
        {"kind": "button", "label": "Right upper button", "x": 166.2, "y": 53.7, "r": 6.0, "codes": [["press", 5]], "id": "c2"},
        {"kind": "lever", "label": "Left mode lever (local, no input)", "x": 97.3, "y": 55.0, "w": 5, "h": 11, "codes": [], "id": "c3"},
        {"kind": "lever", "label": "Right lever", "x": 153.5, "y": 55.0, "w": 5, "h": 11, "codes": [["up", 4], ["down", 1]], "id": "c4"},
        {"kind": "button", "label": "Left lower button", "x": 91.9, "y": 99.0, "r": 6.0, "codes": [["press", 3]], "id": "c5"},
        {"kind": "button", "label": "Right lower button", "x": 158.9, "y": 99.0, "r": 6.0, "codes": [["press", 6]], "id": "c6"},
        {"kind": "knob", "label": "Left knob", "x": 102.1, "y": 111.2, "r": 7.0, "codes": [["press", 8], ["turn A", 11], ["turn B", 12]], "id": "c7"},
        {"kind": "knob", "label": "Right knob", "x": 148.7, "y": 111.2, "r": 7.0, "codes": [["press", 7], ["turn A", 9], ["turn B", 10]], "id": "c8"},
        {"kind": "paddle", "label": "Shift paddle, left", "x": 68.6, "y": 61.7, "w": 6, "h": 12, "rear": True, "codes": [["pull", 14]], "id": "c9"},
        {"kind": "paddle", "label": "Shift paddle, right", "x": 182.2, "y": 61.7, "w": 6, "h": 12, "rear": True, "codes": [["pull", 13]], "id": "c10"},
        {"kind": "clutch", "label": "Clutch paddle, left (axis)", "x": 69.3, "y": 98.4, "w": 6, "h": 12, "rear": True, "codes": [], "id": "c11"},
        {"kind": "clutch", "label": "Clutch paddle, right (axis)", "x": 181.5, "y": 98.4, "w": 6, "h": 12, "rear": True, "codes": [], "id": "c12"},
    ],
}
