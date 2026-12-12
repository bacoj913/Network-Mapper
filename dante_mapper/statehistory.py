"""States over time: each Status grid cell's value (an output's alarm, an input's priority in
use), kept while the app runs, for the Status window's history timelines.

A point is kept only when a cell changes. A cell not read for GAP_S is shown as not read
from its last reading until the next one."""

import collections
import time

KEEP_S = 24 * 3600  # s: the changes kept for each cell
GAP_S = 120.0  # s: longer without a reading: not read in between
MAX_POINTS = 5000  # changes kept for each cell

HISTORY = {}  # (device, grid, row key, column name) -> deque of (time, text, severity)
SEEN = {}  # (device, grid) -> the time of its last reading


def record(device, grid, rows, columns, cells, now=None):
    """Add a Status grid's reading: `rows` [(key, name)], `columns` [name], `cells`
    {(row key, column index): (text, severity or None)}; a missing cell is not read."""
    if not device:
        return
    now = time.time() if now is None else now
    last = SEEN.get((device, grid))
    gap = last is not None and now - last > GAP_S
    SEEN[(device, grid)] = now
    for key, _ in rows:
        for k, column in enumerate(columns):
            text, severity = cells.get((key, k)) or (None, None)
            points = HISTORY.get((device, grid, key, column))
            if points is None:
                if text is None:
                    continue
                points = HISTORY[(device, grid, key, column)] = collections.deque(
                    maxlen=MAX_POINTS)
            if gap and points and points[-1][1] is not None:
                points.append((last + 1.0, None, None))
            if not points or points[-1][1:] != (text, severity):
                points.append((now, text, severity))
            while len(points) > 1 and points[1][0] < now - KEEP_S:
                points.popleft()


def history(device, grid, key, column, since=0.0):
    """[(time, text, severity)] of one cell from `since`, oldest first; the change in force
    at `since` first (at its own time)."""
    points = list(HISTORY.get((device, grid, key, column)) or ())
    start = 0
    for n, (t, _, _) in enumerate(points):
        if t <= since:
            start = n
        else:
            break
    return points[start:]


def changes(device, grid, key, columns):
    """Every change of a row's cells, for a CSV: [(time, {column: text})], each row with
    every column's value then."""
    times = sorted({t for c in columns for t, _, _ in history(device, grid, key, c)})
    out = []
    for t in times:
        values = {}
        for c in columns:
            value = None
            for when, text, _ in history(device, grid, key, c):
                if when > t:
                    break
                value = text
            values[c] = value
        out.append((t, values))
    return out
