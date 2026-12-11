"""Small live animations for the terminal on a 2×4 pixel grid per character cell, so an 8×4 cell icon is a
16×16 pixel canvas. Windows Terminal draws Unicode 16 "octant" block characters as solid, seamless pixels, so
there the icons are crisp pixel art; other terminals (VS Code, the old console) get braille dots instead. Scenes: a turning cube (thinking), a turning globe (web search), a
page being read, a browser window with a moving cursor, and a terminal with output scrolling by.

Every scene is a function of time t (seconds) that returns rows of (character, colour) pairs. Points carry a
brightness from 0 to 1 (nearer is brighter); a cell takes the colour of its brightest dot.
"""
import math
import os

W, H = 8, 4                      # icon size in character cells
DX, DY = 2 * W, 4 * H            # in dots
BRAILLE = ((0x01, 0x08), (0x02, 0x10), (0x04, 0x20), (0x40, 0x80))   # [row][column] inside a cell


def octants():
    """Pattern -> character. Octant dots are numbered 1 2 / 3 4 / 5 6 / 7 8 and dot n is bit n-1. U+1CD00..1CDE5
    hold the patterns in increasing order, except those that older block characters already draw."""
    older = {0: " ", 5: "▘", 10: "▝", 15: "▀", 80: "▖", 85: "▌", 90: "▞", 95: "▛", 160: "▗", 165: "▚", 170: "▐",
             175: "▜", 192: "▂", 240: "▄", 245: "▙", 250: "▟", 252: "▆", 255: "█", 3: "\U0001FB82", 63: "\U0001FB85"}
    taken = set(older) | {1, 2, 20, 40, 64, 128}          # single corners and middle-of-column pairs: elsewhere too
    table, code = dict(older), 0x1CD00
    for mask in range(256):
        if mask not in taken:
            table[mask] = chr(code)
            code += 1
    # the remaining few, drawn with the nearest pattern that has a character here
    table.update({1: table[5], 2: table[10], 64: table[80], 128: table[160], 20: table[21], 40: table[42]})
    return table


OCTANT = octants()
SOLID = bool(os.environ.get("WT_SESSION"))               # Windows Terminal


def glyph(cell):
    if SOLID:
        mask = 0
        for row in range(4):
            for col in range(2):
                if cell & BRAILLE[row][col]:
                    mask |= 1 << (row * 2 + col)
        return OCTANT[mask]
    return chr(0x2800 + cell) if cell else " "


def mix(a, b, t):
    t = max(0.0, min(1.0, t))
    pa, pb = [int(a[i:i + 2], 16) for i in (1, 3, 5)], [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(pa, pb))


class Canvas:
    def __init__(self):
        self.cells = {}

    def dot(self, x, y, light=1.0):
        x, y = int(round(x)), int(round(y))
        if 0 <= x < DX and 0 <= y < DY:
            key = (x // 2, y // 4)
            bits, best = self.cells.get(key, (0, 0.0))
            self.cells[key] = (bits | BRAILLE[y % 4][x % 2], max(best, light))

    def line(self, x0, y0, x1, y1, light=1.0, light1=None):
        steps = max(1, int(max(abs(x1 - x0), abs(y1 - y0)) * 1.5))
        light1 = light if light1 is None else light1
        for i in range(steps + 1):
            f = i / steps
            self.dot(x0 + (x1 - x0) * f, y0 + (y1 - y0) * f, light + (light1 - light) * f)

    def rows(self, dim, bright):
        out = []
        for cy in range(H):
            row = []
            for cx in range(W):
                bits, light = self.cells.get((cx, cy), (0, 0.0))
                row.append((glyph(bits), mix(dim, bright, light)))
            out.append(row)
        return out


def rotate(p, ay, ax):
    x, y, z = p
    x, z = x * math.cos(ay) + z * math.sin(ay), -x * math.sin(ay) + z * math.cos(ay)
    y, z = y * math.cos(ax) - z * math.sin(ax), y * math.sin(ax) + z * math.cos(ax)
    return x, y, z


def project(p, scale=3.7):
    x, y, z = p
    f = 5 / (5 + z)
    return DX / 2 - .5 + x * scale * f, DY / 2 - .5 + y * scale * f


def cube(t):
    c = Canvas()
    corners = [(x, y, z) for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)]
    turned = [rotate(p, t * 1.4, .55 + .25 * math.sin(t * .7)) for p in corners]
    for i, a in enumerate(corners):
        for j, b in enumerate(corners):
            if i < j and sum(u != v for u, v in zip(a, b)) == 1:
                pa, pb = turned[i], turned[j]
                c.line(*project(pa), *project(pb), light=.15 + .85 * (1.75 - pa[2]) / 3.5,
                       light1=.15 + .85 * (1.75 - pb[2]) / 3.5)
    return c


def globe(t):
    c, r = Canvas(), 7.2
    cx, cy = DX / 2 - .5, DY / 2 - .5
    for k in range(64):                                     # the outline
        a = 2 * math.pi * k / 64
        c.dot(cx + r * math.cos(a), cy + r * math.sin(a), .55)
    for lon in range(3):                                    # meridians, turning; brighter in front
        phase = t * 1.3 + lon * math.pi / 3
        for k in range(40):
            lat = -math.pi / 2 + math.pi * k / 39
            x, z = math.cos(lat) * math.sin(phase), math.cos(lat) * math.cos(phase)
            c.dot(cx + r * x, cy + r * math.sin(lat), .9 * z + .1 if z > 0 else .08)
    for k in range(30):                                     # the equator
        c.dot(cx - r + 2 * r * k / 29, cy, .4)
    return c


def frame(c, title=True):
    c.line(0, 0, DX - 1, 0, .5)
    c.line(0, DY - 1, DX - 1, DY - 1, .5)
    c.line(0, 0, 0, DY - 1, .5)
    c.line(DX - 1, 0, DX - 1, DY - 1, .5)
    if title:
        c.line(0, 2, DX - 1, 2, .35)
        for x in (2, 4, 6):
            c.dot(x, 1, .8)


def browser(t):
    """A window; the cursor glides between spots and clicks (a ring opens where it lands)."""
    c = Canvas()
    frame(c)
    spots = [(3, 4), (9, 7), (4, 8), (10, 4.5)]
    leg, f = divmod(t / 1.0, 1)
    a, b = spots[int(leg) % len(spots)], spots[(int(leg) + 1) % len(spots)]
    ease = min(1, f / .65)
    ease = ease * ease * (3 - 2 * ease)
    x, y = a[0] + (b[0] - a[0]) * ease, a[1] + (b[1] - a[1]) * ease
    if f > .65:                                             # click
        ring = 1 + (f - .65) / .35 * 2.5
        for k in range(14):
            ang = 2 * math.pi * k / 14
            c.dot(x + ring * math.cos(ang), y + ring * math.sin(ang), .9 - (f - .65))
    arrow = [(0, 0), (0, 1), (1, 1), (0, 2), (1, 2), (2, 2), (0, 3), (1, 3), (2, 3), (3, 3), (0, 4), (1, 4),
             (2, 5), (2, 6)]
    for dx, dy in arrow:
        c.dot(x + dx, y + dy, 1.0)
    return c


def page(t):
    """A page with lines of text and a bright scan line moving down it."""
    c = Canvas()
    for y in (0, DY - 1):
        c.line(2, y, DX - 3, y, .5)
    for x in (2, DX - 3):
        c.line(x, 0, x, DY - 1, .5)
    scan = 2 + (t * 7) % (DY - 3)
    for n, y in enumerate(range(3, DY - 2, 2)):
        width = (8, 6, 9, 5, 7, 8)[n % 6]
        near = max(0.0, 1 - abs(y - scan) / 2.5)
        c.line(4, y, min(4 + width - 1, DX - 5), y, .12 + .88 * near)
    return c


def terminal(t):
    """A terminal window: short output lines scroll up and a cursor blinks."""
    c = Canvas()
    frame(c, title=False)
    widths = (9, 5, 11, 6, 10, 4, 8, 11, 3, 9)
    shift = int(t * 5)
    for n, y in enumerate(range(2, DY - 4, 2)):
        w = widths[(n + shift) % len(widths)]
        c.line(2, y, 2 + w, y, .2 + .1 * n)
    c.line(2, DY - 5, 3, DY - 4, 1.0)                       # the ">" prompt
    c.line(3, DY - 4, 2, DY - 3, 1.0)
    if int(t * 2.5) % 2 == 0:                               # blinking block cursor
        for x in (5, 6):
            c.line(x, DY - 5, x, DY - 3, 1.0)
    return c


SCENES = {"think": cube, "web": globe, "browser": browser, "page": page, "terminal": terminal}


def icon(scene, t, dim, bright):
    return SCENES.get(scene, cube)(t).rows(dim, bright)


def shimmer(text, t, base, light, width=6):
    """A band of light sweeping across text, left to right, about once a second and a half."""
    span = len(text) + 2 * width
    at = (t * 22) % (span + 10) - width
    return [(ch, mix(base, light, 1 - abs(i - at) / width)) for i, ch in enumerate(text)]
