"""GT4 rim artwork: data only, read by rim_artwork.py.

Control positions and input codes are layout facts from local reference notes
(factory layout); the outline is HIDRelay's own hand-drawn vector art, with
proportions checked by eye against the maker's product photos (https://simagic.com/pages/details-gt4).
Shapes draw in order with HIDRelay's palette roles; edit the numbers to correct it.
"""

ARTWORK = {
    "rim": "gt4",
    "centre": 125.0,
    "shapes": [
        {"path": "M 65.5 51.4 L 35.1 51.4 C 31.2 51.4 29.6 53 29.6 55.3 C 29.6 57.6 31.2 59.2 35.1 59.2 L 65.5 59.2 Z", "fill": "plate", "mirror": True},
        {"path": "M 65.5 93.9 L 35.1 93.9 C 31.2 93.9 29.6 95.5 29.6 97.8 C 29.6 100.2 31.2 101.7 35.1 101.7 L 65.5 101.7 Z", "fill": "plate", "mirror": True},
        {"path": "M 60.1 37.8 L 23.4 35.4 C 9.4 36.2 1.6 45.5 1.6 61.1 L 1.6 122.8 C 1.6 136.8 10.1 145.4 24.2 145.4 L 45.2 145.4 C 54.6 145.4 59.3 139.2 59.3 130.6 L 60.1 37.8 Z M 34.3 42.4 C 30.4 42.4 28.9 45.5 28.9 49.5 L 29.6 65 C 29.6 68.2 32 70.5 35.9 70.5 L 58.5 70.5 L 58.5 42.4 Z M 35.9 90.8 L 58.5 90.8 L 58.5 121.2 L 38.2 121.2 C 33.5 121.2 30.4 118.1 30.4 113.4 L 30.4 96.2 C 30.4 93.1 32.8 90.8 35.9 90.8 Z", "fill": "ring", "mirror": True},
        {"path": "M 5.8 62.3 C 5.8 48.7 12.5 40.9 23.4 40.1", "fill": "none", "pen": "plate", "mirror": True},
        {"path": "M 5.8 120.8 C 5.8 133.7 12.5 141.1 24.2 141.1 L 45.2 141.1", "fill": "none", "pen": "plate", "mirror": True},
        {"path": "M 1.6 80.7 L 30.4 80.7", "fill": "none", "mirror": True},
        {"path": "M 125 42.8 L 85.8 42.8 C 76.4 42.8 71.8 37.8 66.3 30.7 C 60.8 23.7 54.6 18.6 46 17.9 L 35.9 17.9 C 28.1 17.9 24.2 22.5 24.2 28.8 C 24.2 35 28.9 38.5 35.9 39.7 C 46 40.9 54.6 43.2 56.2 50.2 L 56.2 115 C 56.2 120.4 60.1 123.5 66.3 123.5 L 125 123.5 L 183.7 123.5 C 189.9 123.5 193.8 120.4 193.8 115 L 193.8 50.2 C 195.4 43.2 204 40.9 214.1 39.7 C 221.1 38.5 225.8 35 225.8 28.8 C 225.8 22.5 221.9 17.9 214.1 17.9 L 204 17.9 C 195.4 18.6 189.2 23.7 183.7 30.7 C 178.2 37.8 173.6 42.8 164.2 42.8 L 125 42.8 Z", "fill": "plate"},
        {"path": "M 125 46.7 L 86.6 46.7 C 75.7 46.7 69.4 40.9 64 34.2 C 58.5 27.6 53 22.1 45.2 21.8 L 36.7 21.8", "fill": "none", "pen": "ring", "mirror": True},
        {"path": "M 60.1 52.6 L 60.1 114.2 C 60.1 118.1 62.4 119.7 67.1 119.7 L 125 119.7", "fill": "none", "pen": "ring", "mirror": True},
        {"ellipse": [50.7, 25.3, 1.5], "fill": "ring", "mirror": True},
        {"ellipse": [50.7, 25.3, 0.6], "fill": "plate", "pen": "none", "mirror": True},
        {"ellipse": [84.2, 52.6, 1.5], "fill": "ring", "mirror": True},
        {"ellipse": [84.2, 52.6, 0.6], "fill": "plate", "pen": "none", "mirror": True},
        {"ellipse": [89.7, 115.0, 1.5], "fill": "ring", "mirror": True},
        {"ellipse": [89.7, 115.0, 0.6], "fill": "plate", "pen": "none", "mirror": True},
        {"ellipse": [79.6, 68.2, 1.5], "fill": "ring", "mirror": True},
        {"ellipse": [79.6, 68.2, 0.6], "fill": "plate", "pen": "none", "mirror": True},
        {"ellipse": [95.9, 71.3, 10.2], "fill": "plate", "mirror": True},
        {"ellipse": [35.1, 28.0, 7.6], "fill": "ring"},
        {"ellipse": [214.9, 28.0, 7.6], "fill": "ring"},
        {"ellipse": [65.5, 49.1, 7.6], "fill": "ring"},
        {"ellipse": [184.5, 49.1, 7.6], "fill": "ring"},
        {"ellipse": [64.3, 68.2, 7.1], "fill": "ring"},
        {"ellipse": [185.7, 68.2, 7.1], "fill": "ring"},
        {"ellipse": [64.8, 87.7, 7.6], "fill": "ring"},
        {"ellipse": [185.2, 87.7, 7.6], "fill": "ring"},
        {"ellipse": [95.9, 71.3, 8.6], "fill": "ring"},
        {"ellipse": [154.1, 71.3, 8.6], "fill": "ring"},
        {"ellipse": [73.3, 108.0, 7.6], "fill": "ring"},
        {"ellipse": [176.7, 108.0, 7.6], "fill": "ring"},
    ],
    "controls": [
        {"kind": "button", "label": "Left button 1", "x": 35.1, "y": 28.0, "r": 6.0, "codes": [["press", 7]], "id": "c1"},
        {"kind": "button", "label": "Right button 1", "x": 214.9, "y": 28.0, "r": 6.0, "codes": [["press", 4]], "id": "c2"},
        {"kind": "button", "label": "Left button 2", "x": 65.5, "y": 49.1, "r": 6.0, "codes": [["press", 8]], "id": "c3"},
        {"kind": "button", "label": "Right button 2", "x": 184.5, "y": 49.1, "r": 6.0, "codes": [["press", 3]], "id": "c4"},
        {"kind": "seven_way", "label": "Left 7-way switch", "x": 64.3, "y": 68.2, "r": 5.5, "codes": [["up", 30], ["right", 31], ["down", 28], ["left", 25], ["press", 26], ["turn A", 23], ["turn B", 24]], "id": "c5"},
        {"kind": "seven_way", "label": "Right 7-way switch", "x": 185.7, "y": 68.2, "r": 5.5, "codes": [["up", 21], ["right", 22], ["down", 20], ["left", 17], ["press", 18], ["turn A", 15], ["turn B", 16]], "id": "c6"},
        {"kind": "button", "label": "Left button 3", "x": 64.8, "y": 87.7, "r": 6.0, "codes": [["press", 6]], "id": "c7"},
        {"kind": "button", "label": "Right button 3", "x": 185.2, "y": 87.7, "r": 6.0, "codes": [["press", 2]], "id": "c8"},
        {"kind": "knob", "label": "Left knob", "x": 95.9, "y": 71.3, "r": 7.0, "codes": [["press", 27], ["turn A", 11], ["turn B", 12]], "id": "c9"},
        {"kind": "knob", "label": "Right knob", "x": 154.1, "y": 71.3, "r": 7.0, "codes": [["press", 29], ["turn A", 9], ["turn B", 10]], "id": "c10"},
        {"kind": "button", "label": "Left button 4", "x": 73.3, "y": 108.0, "r": 6.0, "codes": [["press", 5]], "id": "c11"},
        {"kind": "button", "label": "Right button 4", "x": 176.7, "y": 108.0, "r": 6.0, "codes": [["press", 1]], "id": "c12"},
        {"kind": "paddle", "label": "Shift paddle, left", "x": 45.2, "y": 55.3, "w": 12, "h": 5.5, "rear": True, "codes": [["pull", 14]], "id": "c13"},
        {"kind": "paddle", "label": "Shift paddle, right", "x": 204.8, "y": 55.3, "w": 12, "h": 5.5, "rear": True, "codes": [["pull", 13]], "id": "c14"},
        {"kind": "clutch", "label": "Clutch paddle, left (axis)", "x": 46.0, "y": 97.8, "w": 12, "h": 5.5, "rear": True, "codes": [], "id": "c15"},
        {"kind": "clutch", "label": "Clutch paddle, right (axis)", "x": 204.0, "y": 97.8, "w": 12, "h": 5.5, "rear": True, "codes": [], "id": "c16"},
    ],
}
