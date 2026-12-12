"""Internal marker for an explicitly qualified before-send transport failure."""
import httpx2


class BeforeSendFailure(httpx2.TransportError):
    """A test transport established that no request bytes were sent."""


def is_before_send(exc):
    """Inspect exception identity only; never expose exception text or chains."""
    pending = [exc]
    seen = set()
    while pending and len(seen) < 32:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, BeforeSendFailure):
            return True
        for linked in (current.__cause__, current.__context__):
            if linked is not None:
                pending.append(linked)
    return False
