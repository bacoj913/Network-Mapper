"""States over time: each Status grid cell's value (an output's alarm, an input's priority in
use), for the Status window's history timelines: kept through an app restart (dump, load),
for KEEP_S.

A point is kept only when a cell changes. A cell not read for GAP_S is shown as not read
from its last reading until the next one."""

import collections
import time

KEEP_S = 24 * 3600  # s: the changes kept for each cell
GAP_S = 120.0  # s: longer without a reading: not read in between
MAX_POINTS = 5000  # changes kept for each cell

HISTORY = {}  # (device, grid, row key, column name) -> deque of (time, text, severity)
SEEN = {}  # (device, grid) -> the time of its last reading
CLOCK = [None]  # a saved map open offline: the time it was saved (the graphs end there)


def now():
    """The graphs' "now": the time a map open offline was saved, else the time now."""
    return CLOCK[0] if CLOCK[0] is not None else time.time()


def record(device, grid, rows, columns, cells, now=None, every=0.0):
    """Add a Status grid's reading: `rows` [(key, name)], `columns` [name], `cells`
    {(row key, column index): (text, severity or None)}; a missing cell is not read.
    `every`: seconds; a reading sooner after the last one is not kept (meter readings)."""
    if not device:
        return
    now = time.time() if now is None else now
    last = SEEN.get((device, grid))
    if every and last is not None and 0 <= now - last < every:
        return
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


def dump(now=None, devices=None):
    """The history as JSON-ready data (the last KEEP_S), for the next session or a saved map
    (`devices`: only theirs)."""
    now = time.time() if now is None else now
    return {"seen": [[list(k), t] for k, t in SEEN.items()
                     if devices is None or k[0] in devices],
            "cells": [[list(key), [list(p) for p in points if p[0] >= now - KEEP_S]]
                      for key, points in HISTORY.items()
                      if devices is None or key[0] in devices]}


def load(data, now=None):
    """Add a saved history (dump) back, before this session's readings: the changes of the
    last KEEP_S before `now`, marked not read from the last reading to `now` (the app was
    closed). A saved map: `now` the time it was saved."""
    now = time.time() if now is None else now
    if not isinstance(data, dict):
        return
    seen = {}
    for key, t in data.get("seen") or []:
        if isinstance(key, list) and len(key) == 2 and isinstance(t, (int, float)):
            seen[tuple(key)] = t
    for key, points in data.get("cells") or []:
        if not (isinstance(key, list) and len(key) == 4 and isinstance(points, list)):
            continue
        kept = [tuple(p) for p in points if isinstance(p, list) and len(p) == 3 and
                isinstance(p[0], (int, float)) and now - KEEP_S <= p[0] <= now]
        if not kept:
            continue
        last = seen.get(tuple(key[:2]))
        if last is not None and kept[-1][1] is not None and last < now:
            kept.append((last + 1.0, None, None))  # (closed: not read until now)
        cell = HISTORY.setdefault(tuple(key), collections.deque(maxlen=MAX_POINTS))
        mine = list(cell)
        cell.clear()
        cell.extend(sorted(kept + mine, key=lambda p: p[0])[-MAX_POINTS:])
