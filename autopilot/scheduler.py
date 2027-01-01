"""Best posting times for each platform and the next free time slot."""

from datetime import datetime, timedelta

BEST_TIMES = {
    "instagram": ["11:00", "19:00"],
    "facebook": ["12:00", "20:00"],
    "tiktok": ["12:00", "18:00", "21:00"],
    "youtube": ["15:00", "20:00"],
    "pinterest": ["09:00", "21:00"],
    "x": ["09:00", "13:00", "17:00"],
}
DEFAULT_TIMES = ["10:00", "18:00"]


def best_times(platform):
    """Return the local times (HH:MM) that usually work well on a platform."""
    return list(BEST_TIMES.get(platform, DEFAULT_TIMES))


def next_slot(platforms, now=None, taken=None):
    """Return the next local datetime that fits the best times of the platforms.

    Times in 'taken' (ISO strings) are skipped so two posts do not land together.
    """
    now = now or datetime.now()
    taken = set(taken or [])
    times = sorted({t for platform in platforms for t in best_times(platform)}) or DEFAULT_TIMES
    for day in range(8):
        for text in times:
            hour, minute = (int(part) for part in text.split(":"))
            slot = (now + timedelta(days=day)).replace(hour=hour, minute=minute, second=0, microsecond=0)
            if slot > now and slot.isoformat(timespec="seconds") not in taken:
                return slot
    return now + timedelta(hours=1)
