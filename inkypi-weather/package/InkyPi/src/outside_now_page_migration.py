"""Add 窗外此刻 to the owner's rotation once.

The owner asked for one page of what is happening outside at this moment (a live view of the Bay,
the matches a Chinese household follows, what five stations are playing, what the city is eating
and Tahoe's snow) and, having seen it drawn, to see it on the frame beside the other pages in the
DailyDoseOfDay playlist. It refreshes every fifteen minutes: its views and scores are only worth
showing while they are current. Like the pages before it, it is added at startup, only on the
owner's device, never twice and never beside an instance that already exists.
"""
from aggregate_pages_migration import add_pages_to_owner_rotation

MIGRATION_ID = "outside_now_page_playlist_v1"
PAGES = (("outside_now", "OutsideNow"),)
REFRESH_INTERVAL_SECONDS = {"outside_now": 15 * 60}


def apply_outside_now_page_migration(config):
    add_pages_to_owner_rotation(config, MIGRATION_ID, PAGES, REFRESH_INTERVAL_SECONDS, "窗外此刻 page")
