"""Draw the demo's club logos, club covers and event covers as flat, bright, text-free art.

Run from the repository root to regenerate the WebP files that ``engage_seed_showcase`` uploads:

    uv run --package engage-service python scripts/generate_demo_art.py

Every picture is drawn here from plain shapes (circles, rounded rectangles, polygons, arcs and
dots) in one fixed palette. There are no gradients, no text and no outside sources, so the files
are original work with no licence to track. Shapes are drawn at twice the output size and reduced
with a Lanczos filter, which keeps the edges smooth.

Coordinates are in "height units": one unit is the canvas height, so a circle is round whatever
the aspect ratio. The horizontal extent of a canvas is ``width / height`` units.
"""

from __future__ import annotations

import math
import random
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from PIL import Image, ImageDraw

SUPERSAMPLE = 2
QUALITY = 86

# One palette for the whole demo. Bright, flat and friendly; no text colours are needed.
INK = "#1b1f24"
NIGHT = "#16213e"
NAVY = "#1d3557"
COBALT = "#2b59c3"
SKY = "#8ecae6"
MINT = "#7fcdb0"
FOREST = "#1f5c4a"
SUNFLOWER = "#ffb703"
GOLD = "#e8a33d"
SAND = "#f6d7a0"
CORAL = "#f26b5b"
ROSE = "#f7a8b8"
LILAC = "#b8a4e8"
PLUM = "#6d4fc2"
CREAM = "#fff6e6"
WHITE = "#ffffff"

Point = tuple[float, float]


class Canvas:
    """A flat-colour drawing surface addressed in height units, drawn at ``SUPERSAMPLE`` times size.

    Attributes:
        width: Output width in pixels.
        height: Output height in pixels.
        aspect: Width of the canvas in height units (``width / height``).
    """

    def __init__(self, width: int, height: int, background: str) -> None:
        """Start a canvas filled with one colour.

        Args:
            width: Output width in pixels.
            height: Output height in pixels.
            background: Fill colour as a hex string.
        """
        self.width = width
        self.height = height
        self.aspect = width / height
        self._image = Image.new("RGB", (width * SUPERSAMPLE, height * SUPERSAMPLE), background)
        self._draw = ImageDraw.Draw(self._image)

    def _point(self, u: float, v: float) -> tuple[float, float]:
        """Convert a point in height units to supersampled pixels.

        Args:
            u: Horizontal position in height units.
            v: Vertical position in height units.

        Returns:
            The pixel position on the supersampled image.
        """
        return (u * self.height * SUPERSAMPLE, v * self.height * SUPERSAMPLE)

    def _length(self, value: float) -> float:
        """Convert a length in height units to supersampled pixels.

        Args:
            value: Length in height units.

        Returns:
            The length in supersampled pixels.
        """
        return value * self.height * SUPERSAMPLE

    def circle(self, u: float, v: float, radius: float, fill: str) -> None:
        """Draw a filled circle.

        Args:
            u: Centre, horizontal.
            v: Centre, vertical.
            radius: Radius in height units.
            fill: Fill colour.
        """
        self.ellipse(u, v, radius, radius, fill)

    def ellipse(self, u: float, v: float, rx: float, ry: float, fill: str) -> None:
        """Draw a filled ellipse.

        Args:
            u: Centre, horizontal.
            v: Centre, vertical.
            rx: Horizontal radius in height units.
            ry: Vertical radius in height units.
            fill: Fill colour.
        """
        x, y = self._point(u, v)
        ex, ey = self._length(rx), self._length(ry)
        self._draw.ellipse((x - ex, y - ey, x + ex, y + ey), fill=fill)

    def rect(
        self, u0: float, v0: float, u1: float, v1: float, fill: str, radius: float = 0.0
    ) -> None:
        """Draw a filled rectangle with optionally rounded corners.

        Args:
            u0: Left edge.
            v0: Top edge.
            u1: Right edge.
            v1: Bottom edge.
            fill: Fill colour.
            radius: Corner radius in height units.
        """
        x0, y0 = self._point(u0, v0)
        x1, y1 = self._point(u1, v1)
        self._draw.rounded_rectangle((x0, y0, x1, y1), radius=self._length(radius), fill=fill)

    def polygon(self, points: Sequence[Point], fill: str) -> None:
        """Draw a filled polygon.

        Args:
            points: Corners in order, in height units.
            fill: Fill colour.
        """
        self._draw.polygon([self._point(u, v) for u, v in points], fill=fill)

    def line(self, points: Sequence[Point], fill: str, width: float) -> None:
        """Draw a stroke through a list of points.

        Args:
            points: Points in order, in height units.
            fill: Stroke colour.
            width: Stroke width in height units.
        """
        pixels = [self._point(u, v) for u, v in points]
        self._draw.line(pixels, fill=fill, width=max(1, round(self._length(width))), joint="curve")

    def arc(
        self,
        u: float,
        v: float,
        radius: float,
        start: float,
        end: float,
        fill: str,
        width: float,
    ) -> None:
        """Draw part of a circle's outline, with angles in degrees clockwise from 3 o'clock.

        Args:
            u: Centre, horizontal.
            v: Centre, vertical.
            radius: Radius in height units.
            start: Start angle in degrees.
            end: End angle in degrees.
            fill: Stroke colour.
            width: Stroke width in height units.
        """
        x, y = self._point(u, v)
        r = self._length(radius)
        self._draw.arc(
            (x - r, y - r, x + r, y + r),
            start,
            end,
            fill=fill,
            width=max(1, round(self._length(width))),
        )

    def ring(
        self, u: float, v: float, rx: float, ry: float, tilt: float, fill: str, width: float
    ) -> None:
        """Draw a tilted ellipse outline, such as a planet's ring.

        Args:
            u: Centre, horizontal.
            v: Centre, vertical.
            rx: Horizontal radius in height units, before tilting.
            ry: Vertical radius in height units, before tilting.
            tilt: Rotation of the ellipse in degrees, counter-clockwise on screen.
            fill: Stroke colour.
            width: Stroke width in height units.
        """
        angle = math.radians(tilt)
        points: list[Point] = []
        for step in range(129):
            theta = 2 * math.pi * step / 128
            px, py = rx * math.cos(theta), ry * math.sin(theta)
            points.append(
                (
                    u + px * math.cos(angle) - py * math.sin(angle),
                    v + px * math.sin(angle) + py * math.cos(angle),
                )
            )
        self.line(points, fill, width)

    def hills(self, base: float, amplitude: float, phase: float, fill: str) -> None:
        """Fill everything below a wavy horizon line.

        Args:
            base: Height of the horizon's mean line, in height units from the top.
            amplitude: Height of the waves, in height units.
            phase: Horizontal offset of the waves, in radians.
            fill: Fill colour.
        """
        points: list[Point] = []
        steps = 64
        for step in range(steps + 1):
            u = self.aspect * step / steps
            v = base - amplitude * math.sin(2 * math.pi * u / self.aspect + phase)
            points.append((u, v))
        points.extend([(self.aspect, 1.0), (0.0, 1.0)])
        self.polygon(points, fill)

    def dots(self, step: float, radius: float, fill: str, *, top: float = 0.0) -> None:
        """Fill the canvas with a regular grid of dots, from ``top`` down.

        Args:
            step: Distance between dots, in height units.
            radius: Dot radius in height units.
            fill: Dot colour.
            top: Vertical position of the first row of dots.
        """
        v = top + step / 2
        while v < 1.0:
            u = step / 2
            while u < self.aspect:
                self.circle(u, v, radius, fill)
                u += step
            v += step

    def finish(self) -> Image.Image:
        """Reduce the supersampled drawing to the output size.

        Returns:
            The finished RGB image.
        """
        return self._image.resize((self.width, self.height), Image.Resampling.LANCZOS)


# --- Icons -------------------------------------------------------------------------------------
# Each icon is drawn around (u, v) at a size ``s`` in height units, so it can be placed on any
# canvas and keeps its proportions.


def rover(c: Canvas, u: float, v: float, s: float, body: str, accent: str, wheel: str) -> None:
    """Draw a small planetary rover with a mast and a radar arc.

    Args:
        c: The canvas.
        u: Centre, horizontal.
        v: Centre, vertical.
        s: Overall size in height units.
        body: Chassis colour.
        accent: Mast and antenna colour.
        wheel: Wheel colour.
    """
    c.arc(u, v - 0.36 * s, 0.13 * s, 200, 340, accent, 0.025 * s)
    c.line([(u, v - 0.2 * s), (u, v - 0.34 * s)], accent, 0.025 * s)
    c.circle(u, v - 0.36 * s, 0.045 * s, accent)
    c.rect(u - 0.22 * s, v - 0.22 * s, u + 0.22 * s, v - 0.04 * s, accent, 0.04 * s)
    c.rect(u - 0.46 * s, v - 0.06 * s, u + 0.46 * s, v + 0.12 * s, body, 0.05 * s)
    c.circle(u + 0.28 * s, v + 0.02 * s, 0.03 * s, accent)
    for dx in (-0.33, 0.0, 0.33):
        c.circle(u + dx * s, v + 0.14 * s, 0.075 * s, wheel)


def drone(c: Canvas, u: float, v: float, s: float, body: str, rotor: str) -> None:
    """Draw a quadcopter with four rotors.

    Args:
        c: The canvas.
        u: Centre, horizontal.
        v: Centre, vertical.
        s: Overall size in height units.
        body: Frame colour.
        rotor: Rotor colour.
    """
    for dx, dy in ((-0.36, -0.2), (0.36, -0.2), (-0.36, 0.2), (0.36, 0.2)):
        c.line([(u, v), (u + dx * s, v + dy * s)], body, 0.035 * s)
        c.ellipse(u + dx * s, v + dy * s, 0.14 * s, 0.035 * s, rotor)
    c.circle(u, v, 0.1 * s, body)
    c.circle(u, v, 0.04 * s, rotor)


def loaf(c: Canvas, u: float, v: float, s: float, crust: str, score: str) -> None:
    """Draw a round sourdough loaf with three slashes on top.

    Args:
        c: The canvas.
        u: Centre, horizontal.
        v: Centre, vertical.
        s: Overall size in height units.
        crust: Crust colour.
        score: Colour of the slashes.
    """
    c.ellipse(u, v + 0.02 * s, 0.46 * s, 0.27 * s, crust)
    for dx in (-0.2, 0.0, 0.2):
        c.line(
            [(u + dx * s - 0.07 * s, v - 0.1 * s), (u + dx * s + 0.07 * s, v + 0.06 * s)],
            score,
            0.035 * s,
        )


def jar(c: Canvas, u: float, v: float, s: float, lid: str, label: str, glass: str) -> None:
    """Draw a preserving jar with a lid and a label.

    Args:
        c: The canvas.
        u: Centre, horizontal.
        v: Centre, vertical.
        s: Overall size in height units.
        lid: Lid colour.
        label: Label colour.
        glass: Colour of the jar body.
    """
    c.rect(u - 0.26 * s, v - 0.12 * s, u + 0.26 * s, v + 0.36 * s, glass, 0.1 * s)
    c.rect(u - 0.3 * s, v - 0.26 * s, u + 0.3 * s, v - 0.1 * s, lid, 0.04 * s)
    c.rect(u - 0.2 * s, v + 0.02 * s, u + 0.2 * s, v + 0.24 * s, label, 0.03 * s)


def chip(c: Canvas, u: float, v: float, s: float, body: str, pin: str, core: str) -> None:
    """Draw a microchip with pins on all four sides.

    Args:
        c: The canvas.
        u: Centre, horizontal.
        v: Centre, vertical.
        s: Overall size in height units.
        body: Package colour.
        pin: Pin colour.
        core: Die colour.
    """
    for offset in (-0.16, 0.0, 0.16):
        for side in (-1, 1):
            c.line(
                [(u + offset * s, v + side * 0.24 * s), (u + offset * s, v + side * 0.34 * s)],
                pin,
                0.035 * s,
            )
            c.line(
                [(u + side * 0.24 * s, v + offset * s), (u + side * 0.34 * s, v + offset * s)],
                pin,
                0.035 * s,
            )
    c.rect(u - 0.24 * s, v - 0.24 * s, u + 0.24 * s, v + 0.24 * s, body, 0.05 * s)
    c.rect(u - 0.12 * s, v - 0.12 * s, u + 0.12 * s, v + 0.12 * s, core, 0.03 * s)


def planet(c: Canvas, u: float, v: float, s: float, body: str, band: str, ring: str) -> None:
    """Draw a ringed planet with one band across it.

    Args:
        c: The canvas.
        u: Centre, horizontal.
        v: Centre, vertical.
        s: Overall size in height units.
        body: Planet colour.
        band: Colour of the band.
        ring: Ring colour.
    """
    c.ring(u, v, 0.4 * s, 0.1 * s, -18, ring, 0.04 * s)
    c.circle(u, v, 0.24 * s, body)
    c.ellipse(u, v + 0.04 * s, 0.22 * s, 0.035 * s, band)
    c.ring(u, v, 0.4 * s, 0.1 * s, -18, ring, 0.04 * s)


def bowl(c: Canvas, u: float, v: float, s: float, dough: str, clay: str) -> None:
    """Draw a mixing bowl with a dome of dough above it.

    Args:
        c: The canvas.
        u: Centre, horizontal.
        v: Centre, vertical.
        s: Overall size in height units.
        dough: Dough colour.
        clay: Bowl colour.
    """
    c.ellipse(u, v - 0.06 * s, 0.34 * s, 0.2 * s, dough)
    points: list[Point] = []
    for step in range(33):
        theta = math.pi * step / 32
        points.append((u + 0.42 * s * math.cos(theta), v + 0.02 * s + 0.26 * s * math.sin(theta)))
    c.polygon(points, clay)
    c.rect(u - 0.42 * s, v + 0.0 * s, u + 0.42 * s, v + 0.07 * s, clay, 0.03 * s)


def flag(c: Canvas, u: float, v: float, s: float, pole: str, dark: str, light: str) -> None:
    """Draw a chequered race flag on a pole.

    Args:
        c: The canvas.
        u: Position of the pole, horizontal.
        v: Centre of the flag, vertical.
        s: Overall size in height units.
        pole: Pole colour.
        dark: Dark square colour.
        light: Light square colour.
    """
    c.rect(u, v - 0.4 * s, u + 0.035 * s, v + 0.4 * s, pole, 0.012 * s)
    square = 0.13 * s
    for row in range(3):
        for col in range(4):
            fill = dark if (row + col) % 2 == 0 else light
            x0 = u + 0.035 * s + col * square
            y0 = v - 0.4 * s + row * square
            c.rect(x0, y0, x0 + square, y0 + square, fill)


def bunting(c: Canvas, y: float, colours: Sequence[str]) -> None:
    """Draw a sagging string of triangular flags across the top of the canvas.

    Args:
        c: The canvas.
        y: Height of the string's ends, in height units.
        colours: Flag colours, repeated across the width.
    """
    steps = 64
    string: list[Point] = []
    for step in range(steps + 1):
        u = c.aspect * step / steps
        string.append((u, y + 0.05 * math.sin(math.pi * step / steps)))
    c.line(string, NAVY, 0.005)
    count = 14
    for index in range(count):
        fraction = (index + 0.5) / count
        u = c.aspect * fraction
        sag = y + 0.05 * math.sin(math.pi * fraction)
        width = 0.085
        c.polygon(
            [(u - width / 2, sag), (u + width / 2, sag), (u, sag + 0.16)],
            colours[index % len(colours)],
        )


def confetti(c: Canvas, rng: random.Random, count: int, colours: Sequence[str]) -> None:
    """Scatter small squares and dots in the canvas corners, where no icon sits.

    Args:
        c: The canvas.
        rng: Seeded random source, so the output is the same on every run.
        count: Number of pieces.
        colours: Colours to pick from.
    """
    for _ in range(count):
        u = rng.uniform(0, c.aspect)
        v = rng.uniform(0.0, 1.0)
        if 0.3 < u / c.aspect < 0.7 and 0.25 < v < 0.8:
            continue
        colour = rng.choice(list(colours))
        if rng.random() < 0.5:
            c.circle(u, v, rng.uniform(0.01, 0.024), colour)
        else:
            size = rng.uniform(0.02, 0.04)
            c.rect(u, v, u + size, v + size * 0.5, colour, 0.004)


def stars(c: Canvas, rng: random.Random, count: int, colour: str) -> None:
    """Scatter small dots across the sky, keeping the middle clear for the picture.

    Args:
        c: The canvas.
        rng: Seeded random source.
        count: Number of stars.
        colour: Star colour.
    """
    for _ in range(count):
        u = rng.uniform(0, c.aspect)
        v = rng.uniform(0.02, 0.95)
        if 0.36 < u / c.aspect < 0.64 and 0.2 < v < 0.8:
            continue
        c.circle(u, v, rng.uniform(0.003, 0.009), colour)


def bubbles(c: Canvas, rng: random.Random, count: int, colours: Sequence[str]) -> None:
    """Scatter bubbles of several sizes, as a fermenting batch might give off.

    Args:
        c: The canvas.
        rng: Seeded random source.
        count: Number of bubbles.
        colours: Colours to pick from.
    """
    for _ in range(count):
        u = rng.uniform(0, c.aspect)
        v = rng.uniform(0.05, 0.95)
        if 0.3 < u / c.aspect < 0.7 and 0.2 < v < 0.85:
            continue
        c.circle(u, v, rng.uniform(0.012, 0.05), rng.choice(list(colours)))


# --- Club images -------------------------------------------------------------------------------


def robotics_logo() -> Image.Image:
    """Draw the robotics society's square logo: a rover on a cobalt field.

    Returns:
        The 256 by 256 logo.
    """
    c = Canvas(256, 256, COBALT)
    c.circle(0.5, 0.5, 0.44, SUNFLOWER)
    rover(c, 0.5, 0.56, 0.6, NAVY, CORAL, INK)
    return c.finish()


def robotics_cover() -> Image.Image:
    """Draw the robotics society's wide cover: a rover crossing a sunlit field.

    Returns:
        The 1280 by 400 cover.
    """
    c = Canvas(1280, 400, SKY)
    c.circle(2.7, 0.3, 0.2, SUNFLOWER)
    c.hills(0.6, 0.07, 0.4, COBALT)
    c.hills(0.8, 0.05, 2.0, NAVY)
    rover(c, 1.0, 0.56, 0.5, CREAM, SUNFLOWER, INK)
    c.dots(0.12, 0.009, CREAM, top=0.08)
    return c.finish()


def culinary_logo() -> Image.Image:
    """Draw the culinary guild's square logo: a bowl of rising dough on coral.

    Returns:
        The 256 by 256 logo.
    """
    c = Canvas(256, 256, CORAL)
    bowl(c, 0.5, 0.54, 0.8, CREAM, NAVY)
    return c.finish()


def culinary_cover() -> Image.Image:
    """Draw the culinary guild's wide cover: a row of jars on a counter.

    Returns:
        The 1280 by 400 cover.
    """
    c = Canvas(1280, 400, CREAM)
    c.rect(0.0, 0.7, c.aspect, 1.0, FOREST, 0.0)
    for index, (lid, label) in enumerate(
        ((CORAL, SUNFLOWER), (SUNFLOWER, CORAL), (MINT, CREAM), (ROSE, FOREST), (LILAC, CREAM))
    ):
        jar(c, 0.42 + index * 0.56, 0.44, 0.5, lid, label, WHITE)
    loaf(c, 2.9, 0.5, 0.42, GOLD, CREAM)
    return c.finish()


# --- Event covers ------------------------------------------------------------------------------


def _event_canvas(background: str) -> Canvas:
    """Start an event cover: 16 by 9, the proportion every event card and header crops from.

    Args:
        background: Background colour.

    Returns:
        A blank 1280 by 720 canvas.
    """
    return Canvas(1280, 720, background)


def event_rover_showcase() -> Image.Image:
    """Draw a rover on a sand dune at sunrise, for the live rover showcase.

    Returns:
        The event cover.
    """
    c = _event_canvas(SAND)
    c.circle(1.3, 0.36, 0.17, SUNFLOWER)
    c.hills(0.7, 0.05, 0.3, CORAL)
    rover(c, c.aspect / 2, 0.5, 0.46, NAVY, SUNFLOWER, INK)
    c.hills(0.86, 0.04, 1.6, NAVY)
    return c.finish()


def event_build_night() -> Image.Image:
    """Draw a lit microchip on a night-blue board, for the ROS 2 build night.

    Returns:
        The event cover.
    """
    c = _event_canvas(NIGHT)
    c.dots(0.09, 0.008, PLUM, top=0.0)
    chip(c, c.aspect / 2, 0.5, 0.56, COBALT, SKY, SUNFLOWER)
    return c.finish()


def event_space_talk() -> Image.Image:
    """Draw a ringed planet among stars, for the talk on AI in space robotics.

    Returns:
        The event cover.
    """
    c = _event_canvas(NIGHT)
    rng = random.Random(7)
    stars(c, rng, 90, CREAM)
    planet(c, c.aspect / 2, 0.5, 0.5, LILAC, PLUM, SUNFLOWER)
    c.circle(c.aspect - 0.2, 0.2, 0.05, SKY)
    return c.finish()


def event_rover_lab() -> Image.Image:
    """Draw a rover on a pegboard with a bench, for the Friday rover lab series.

    Returns:
        The event cover.
    """
    c = _event_canvas(MINT)
    c.dots(0.08, 0.009, FOREST, top=0.0)
    c.rect(0.0, 0.74, c.aspect, 1.0, FOREST)
    rover(c, c.aspect / 2, 0.52, 0.48, COBALT, SUNFLOWER, NAVY)
    return c.finish()


def event_sourdough() -> Image.Image:
    """Draw a golden loaf on a rose-coloured counter, for the sourdough starter clinic.

    Returns:
        The event cover.
    """
    c = _event_canvas(CREAM)
    c.hills(0.8, 0.03, 0.9, ROSE)
    c.circle(c.aspect * 0.25, 0.32, 0.07, SAND)
    c.circle(c.aspect * 0.75, 0.3, 0.06, SAND)
    loaf(c, c.aspect / 2, 0.52, 0.56, GOLD, CREAM)
    return c.finish()


def event_cancelled_social() -> Image.Image:
    """Draw bunting and confetti on lilac, for the social that was cancelled.

    Returns:
        The event cover.
    """
    c = _event_canvas(LILAC)
    bunting(c, 0.12, (CORAL, SUNFLOWER, MINT, CREAM, SKY))
    rng = random.Random(11)
    confetti(c, rng, 60, (CORAL, SUNFLOWER, MINT, CREAM, SKY, PLUM))
    return c.finish()


def event_ros2_nav() -> Image.Image:
    """Draw a grid map with a planned path and a pin, for the ROS 2 navigation workshop.

    Returns:
        The event cover.
    """
    c = _event_canvas(MINT)
    for step in range(1, 16):
        c.line([(step * 0.1 * c.aspect, 0.0), (step * 0.1 * c.aspect, 1.0)], CREAM, 0.003)
    for step in range(1, 10):
        c.line([(0.0, step * 0.1), (c.aspect, step * 0.1)], CREAM, 0.003)
    path: list[Point] = []
    for step in range(41):
        fraction = step / 40
        u = c.aspect * (0.22 + 0.56 * fraction)
        v = 0.7 - 0.36 * math.sin(math.pi * fraction)
        path.append((u, v))
    for u, v in path[::2]:
        c.circle(u, v, 0.016, COBALT)
    c.circle(path[0][0], path[0][1], 0.05, SUNFLOWER)
    end_u, end_v = path[-1]
    c.circle(end_u, end_v - 0.12, 0.08, CORAL)
    c.polygon(
        [(end_u - 0.07, end_v - 0.1), (end_u + 0.07, end_v - 0.1), (end_u, end_v + 0.02)],
        CORAL,
    )
    c.circle(end_u, end_v - 0.12, 0.03, CREAM)
    return c.finish()


def event_sensor_fusion() -> Image.Image:
    """Draw a sensor emitting arcs over rolling water, for the sensor fusion lunch talk.

    Returns:
        The event cover.
    """
    c = _event_canvas(SKY)
    for radius in (0.12, 0.2, 0.28, 0.36):
        c.arc(c.aspect / 2, 0.42, radius, 200, 340, COBALT, 0.03)
    c.circle(c.aspect / 2, 0.42, 0.05, NAVY)
    c.hills(0.78, 0.03, 0.2, COBALT)
    c.hills(0.9, 0.025, 1.4, NAVY)
    return c.finish()


def event_drone_safety() -> Image.Image:
    """Draw a drone above a field under clouds, for the drone safety briefing.

    Returns:
        The event cover.
    """
    c = _event_canvas(SKY)
    for cloud_u, cloud_v in ((0.5, 0.2), (2.9, 0.16), (1.2, 0.8)):
        c.circle(cloud_u, cloud_v, 0.08, CREAM)
        c.circle(cloud_u + 0.1, cloud_v - 0.03, 0.1, CREAM)
        c.circle(cloud_u + 0.2, cloud_v, 0.08, CREAM)
    c.hills(0.8, 0.03, 0.5, MINT)
    drone(c, c.aspect / 2, 0.46, 0.5, NAVY, SUNFLOWER)
    return c.finish()


def event_field_day() -> Image.Image:
    """Draw a chequered flag beside a running track, for the rover field day.

    Returns:
        The event cover.
    """
    c = _event_canvas(SAND)
    c.circle(0.35, 0.22, 0.12, SUNFLOWER)
    c.hills(0.66, 0.02, 0.0, MINT)
    for lane in range(4):
        v = 0.66 + lane * 0.085
        c.line([(0.0, v), (c.aspect, v)], CORAL, 0.006)
    rover(c, 0.5, 0.56, 0.36, NAVY, SUNFLOWER, INK)
    flag(c, c.aspect - 0.42, 0.42, 0.56, NAVY, INK, CREAM)
    return c.finish()


def event_fermentation() -> Image.Image:
    """Draw a jar among rising bubbles, for the fermentation science talk.

    Returns:
        The event cover.
    """
    c = _event_canvas(ROSE)
    rng = random.Random(3)
    bubbles(c, rng, 46, (CREAM, LILAC, SUNFLOWER))
    jar(c, c.aspect / 2, 0.44, 0.62, FOREST, SUNFLOWER, CREAM)
    return c.finish()


CLUB_IMAGES: dict[str, Callable[[], Image.Image]] = {
    "robotics-logo.webp": robotics_logo,
    "robotics-cover.webp": robotics_cover,
    "culinary-logo.webp": culinary_logo,
    "culinary-cover.webp": culinary_cover,
}

EVENT_IMAGES: dict[str, Callable[[], Image.Image]] = {
    "event-rover-showcase.webp": event_rover_showcase,
    "event-build-night.webp": event_build_night,
    "event-space-talk.webp": event_space_talk,
    "event-rover-lab.webp": event_rover_lab,
    "event-sourdough.webp": event_sourdough,
    "event-cancelled-social.webp": event_cancelled_social,
    "event-ros2-nav.webp": event_ros2_nav,
    "event-sensor-fusion.webp": event_sensor_fusion,
    "event-drone-safety.webp": event_drone_safety,
    "event-field-day.webp": event_field_day,
    "event-fermentation.webp": event_fermentation,
}


def main(argv: Sequence[str] | None = None) -> int:
    """Draw every demo image and write it as WebP into the demo assets folder.

    Args:
        argv: Optional output directory. Defaults to ``service/src/engage/demo/assets``.

    Returns:
        Process exit status.
    """
    arguments = list(sys.argv[1:] if argv is None else argv)
    root = Path(__file__).resolve().parent.parent
    out_dir = Path(arguments[0]) if arguments else root / "service/src/engage/demo/assets"
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, draw in {**CLUB_IMAGES, **EVENT_IMAGES}.items():
        image = draw()
        image.save(out_dir / name, format="WEBP", quality=QUALITY, method=6)
        print(f"wrote {out_dir / name} ({(out_dir / name).stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
