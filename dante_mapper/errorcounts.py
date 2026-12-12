"""Errors from switch counters (a port's input errors, its discards): shown as times seen,
not as the switch's total.

A counter only ever rises, so its total says little about now. Until the Log is cleared, the
error is listed without a count. Clear Log takes each counter's value then; the error is
listed again only when the counter rises past it, and its count of times goes up by one each
time it comes back after a clear (not while it stays listed)."""


def new_state():
    """{"baseline": {key: value at Clear Log}, "times": {key: n}, "shown": {key: bool}}."""
    return {"baseline": {}, "times": {}, "shown": {}}


def follow(issues, state):
    """The issues to list: a counter's error hidden while its counter has not risen since the
    Log was cleared; its text with the times it came back ("returned 2 times"). Updates
    `state`."""
    out = []
    for issue in issues:
        counter = issue.get("counter")
        if not counter:
            out.append(issue)
            continue
        key, value = counter["key"], counter["value"]
        base = state["baseline"].get(key)
        if base is None:  # (never cleared: listed, without a count of times)
            out.append(issue)
            continue
        if value < base:  # (the counter started again: the switch restarted)
            state["baseline"][key] = base = value
        if value <= base:
            continue
        if not state["shown"].get(key):
            state["shown"][key] = True
            state["times"][key] = state["times"].get(key, 0) + 1
        times = state["times"][key]
        out.append(dict(issue, text="%s, returned %d time%s" % (
            issue["text"], times, "" if times == 1 else "s")))
    return out


def cleared(issues, state):
    """Clear Log: every counter's error listed now is hidden until its counter rises again."""
    for issue in issues:
        counter = issue.get("counter")
        if counter:
            state["baseline"][counter["key"]] = counter["value"]
            state["shown"][counter["key"]] = False
