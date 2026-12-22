"""When a scanned issue came out, from what its archive and its title say.

The archives' dates are not all issue dates: Wikimedia Commons gives a file's upload or scan
time, and the Internet Archive's search pads a year or a month to the first day of it. The same
reading serves new records and those kept before these rules.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone

ARCHIVES = frozenset({"internet_archive", "wikimedia_commons", "library_of_congress", "gallica"})
# An archive's issue is a current one while it is this new.
CURRENT_ISSUE_DAYS = 60
YEAR = r"(?:1[5-9]\d{2}|20\d{2})"
MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
         r"sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
# A number that only looks like a year: "2000 AD" (the comic), "No. 1520", "Issue 1732".
_NOT_YEAR = re.compile(rf"(?<!\d)2000\s*AD\b|(?:\b(?:no|nr|issue|prog|number|vol(?:ume)?)\b\.?|#)\s*{YEAR}(?!\d)",
                       re.IGNORECASE)
_TITLE_YEAR = re.compile(rf"(?<!\d)({YEAR})(?!\d|s\b)")
_TITLE_DAY = re.compile(rf"(?<!\d)({YEAR})[-._]([01]\d)[-._]([0-3]\d)(?!\d)")
_TITLE_MONTH = re.compile(rf"\b({MONTH})\.?,?\s+(?:(\d{{1,2}})(?:st|nd|rd|th)?,?\s+)?({YEAR})(?!\d)", re.IGNORECASE)
# "October/November 2025", "Jun Jul 2019", "May and June 2020": an issue of both months.
MONTH_RANGE = re.compile(rf"\b{MONTH}\.?\s*(?:and\b|[-–/&,\s])\s*{MONTH}\.?,?\s+{YEAR}(?!\d)", re.IGNORECASE)
# "15 January 1922" at a title's end, but not "No. 5 May 1951".
DAY_FIRST = re.compile(rf"(?<![\w#.])(?<!\bno )(?<!\bno\. )(?<!\bvol )(?<!\bvol\. )(?<!\bvolume )(?<!\bissue )"
                       rf"\d{{1,2}}(?:st|nd|rd|th)?\s+{MONTH}\.?,?\s+{YEAR}$", re.IGNORECASE)
_CLOCK_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}[T ](?!00:00:00)\d{2}:\d{2}")
_PADDED_DAY = re.compile(r"^(\d{4})-(\d{2})-01T00:00:00Z$")
_ISO_DATE = re.compile(r"^(\d{4})-(\d{2})(?:-(\d{2}))?(?!\d)")


def year_in(text):
    """The first year named in a date text, or None."""
    match = re.search(r"(?<!\d)(1[5-9]\d{2}|20\d{2}|2100)(?!\d)", str(text or ""))
    return int(match.group(1)) if match else None


def _title_years(title):
    # A year still to come is a name ("Cyberpunk 2077"), though next year's first issues are out by now.
    newest = datetime.now(timezone.utc).year + 1
    years = {int(year) for year in _TITLE_YEAR.findall(_NOT_YEAR.sub(" ", str(title or "")))}
    return {year for year in years if year <= newest}


def title_year(title):
    """The year a title names; None when it names none, or more than one."""
    years = _title_years(title)
    return years.pop() if len(years) == 1 else None


def title_date(title, year):
    """"1916-04" or "1922-01-15" when the title dates the issue within ``year``, else ""."""
    text = str(title or "")
    match = _TITLE_DAY.search(text)
    if match:
        named, month, day = (int(part) for part in match.groups())
    else:
        match = None if MONTH_RANGE.search(text) else _TITLE_MONTH.search(text)
        if not match:
            return ""
        named, month = int(match.group(3)), _MONTHS.index(match.group(1).lower()[:3]) + 1
        day = int(match.group(2) or 0)
    if named != year:
        return ""
    try:
        date(named, month, day or 1)
    except ValueError:
        return ""
    return f"{named}-{month:02d}-{day:02d}" if day else f"{named}-{month:02d}"


def issue_dating(provider, issue_date, year, title):
    """(issue date, year) an archive's record really gives. Applied to its own result it changes
    nothing, so kept records can be read through it every time."""
    issue_date = str(issue_date or "")
    if provider == "wikimedia_commons":
        if _CLOCK_TIME.match(issue_date):
            # The moment a file was uploaded or scanned.
            issue_date, year = "", None
        dated, named = year_in(issue_date), _title_years(title)
        if dated and len(named) == 1 and max(named) < dated:
            issue_date, year = "", max(named)
    elif provider == "internet_archive":
        padded = _PADDED_DAY.match(issue_date)
        if padded:
            issue_date = padded.group(1) if padded.group(2) == "01" else f"{padded.group(1)}-{padded.group(2)}"
    else:
        return issue_date, year
    return issue_date, year or title_year(title)


def temporal_class(year):
    """The bank's two shelves: "latest" for this year's and last year's issues."""
    return "latest" if year is not None and year >= datetime.now(timezone.utc).year - 1 else "historical"


def is_current(issue_date, today):
    """Whether an issue dated to the month or day is ``today``'s or a recent one."""
    match = _ISO_DATE.match(str(issue_date or ""))
    if not match:
        return False
    try:
        issued = date(int(match.group(1)), int(match.group(2)), int(match.group(3) or 1))
    except ValueError:
        return False
    return abs((today - issued).days) <= CURRENT_ISSUE_DAYS
