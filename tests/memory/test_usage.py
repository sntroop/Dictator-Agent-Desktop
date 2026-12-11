import datetime as dt

from dictator.memory.usage import DAY, TelegramUsage


def test_consent_deduplication_daily_summary_and_retention(tmp_path):
    now = dt.datetime(2026, 6, 10, 12).timestamp()
    usage = TelegramUsage(tmp_path, lambda: now)
    assert not usage.record("chat", "Work", "group")
    assert not list(tmp_path.iterdir())
    usage.set_enabled(True)
    consent = usage.marker.read_text()
    assert usage.record("chat", "Work", "group", consent)
    assert not usage.record("chat", "Work", "group", consent)
    assert not usage.record("feature", "untrusted feature", "")
    now += 121
    assert usage.record("chat", "Work", "group", consent)
    assert usage.record("feature", "Search", "", consent)
    assert not usage.digests()
    now += DAY
    day, summary = usage.digests()[0]
    assert day == "2026-06-10" and "Work — 2" in summary and "Search — 1" in summary
    assert not usage.digests(after=day)
    now += 31 * DAY
    assert not usage.digests()
    usage.set_enabled(False)
    assert not list(tmp_path.iterdir())
    usage.set_enabled(True)
    assert not usage.record("feature", "Profile", "", consent)
    assert usage.record("feature", "Profile", "")
    usage.clear()
    assert usage.enabled and not usage.digests(include_today=True)
