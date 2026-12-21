"""Single-line forecasts for BART's recurring, explicitly timed delay notices."""

import re


# Names and abbreviations from BART's orig=ALL departure feed. The shorter
# airport name SFO is also used verbatim in BART's own service advisories.
_STATIONS = {
    "12th st oakland city center": "12TH", "16th st mission": "16TH", "19th st oakland": "19TH",
    "24th st mission": "24TH", "antioch": "ANTC", "ashby": "ASHB", "balboa park": "BALB",
    "bay fair": "BAYF", "berryessa/north san jose": "BERY", "castro valley": "CAST",
    "civic center/un plaza": "CIVC", "colma": "COLM", "coliseum": "COLS", "concord": "CONC",
    "daly city": "DALY", "downtown berkeley": "DBRK", "el cerrito del norte": "DELN",
    "dublin/pleasanton": "DUBL", "el cerrito plaza": "PLZA", "embarcadero": "EMBR",
    "fremont": "FRMT", "fruitvale": "FTVL", "glen park": "GLEN", "hayward": "HAYW",
    "lafayette": "LAFY", "lake merritt": "LAKE", "macarthur": "MCAR", "millbrae": "MLBR",
    "milpitas": "MLPT", "montgomery st": "MONT", "north berkeley": "NBRK",
    "north concord/martinez": "NCON", "orinda": "ORIN", "pittsburg center": "PCTR",
    "pittsburg/bay point": "PITT", "pleasant hill/contra costa centre": "PHIL",
    "powell st": "POWL", "richmond": "RICH", "rockridge": "ROCK", "san bruno": "SBRN",
    "san francisco int'l airport": "SFIA", "san leandro": "SANL", "sfo": "SFO",
    "south hayward": "SHAY", "south san francisco": "SSAN", "union city": "UCTY",
    "warm springs/south fremont": "WARM", "walnut creek": "WCRK", "west oakland": "WOAK",
    "west dublin/pleasanton": "WDUB",
}
_STATIONS.update({code.lower(): code for code in _STATIONS.values()})
_DAYS = dict(zip("monday tuesday wednesday thursday friday saturday sunday".split(), "一二三四五六日"))

# Only consume a known work description at the end. A date, an exception
# or additional instructions must fall back to the original announcement.
_DELAY = re.compile(
    r"expect (?P<delay>[1-9][0-9]?)[ -]min(?:ute)?s? delays? starting at "
    r"(?P<hour>0?[1-9]|1[0-2])(?::(?P<minutes>[0-5][0-9]))? ?(?P<period>[ap])\.?m\.? "
    r"(?:each night )?on (?P<first>[a-z]+)(?:(?: ?[-–] ?| through )(?P<last>[a-z]+))? "
    r"(?:for (?:riders|passengers) travell?ing )?"
    r"between (?P<stations>.+?) stations"
    r"(?: due to (?:(?:planned|scheduled|train|control|modernization|construction|track|maintenance) )*"
    r"(?:work|construction|maintenance|repairs|upgrades))?\.?"
)


def compact_delay(text: str) -> str | None:
    """Keep the days, start time, full station list and expected delay, or decline to summarize."""
    match = _DELAY.fullmatch(" ".join(text.lower().split()))
    if not match or match["first"] not in _DAYS or (match["last"] and match["last"] not in _DAYS):
        return None
    names = re.split(r", (?:and )?| and ", match["stations"])
    codes = [_STATIONS.get(name.replace("st.", "st")) for name in names]
    if None in codes or not 2 <= len(codes) <= 3 or len(set(codes)) != len(codes):
        return None
    days = "周" + _DAYS[match["first"]]
    if match["last"]:
        days += "–周" + _DAYS[match["last"]]
    hour = int(match["hour"]) % 12 + (12 if match["period"] == "p" else 0)
    clock = f"{hour:02d}:{match['minutes']}" if match["minutes"] else f"{hour:02d}时"
    return f"{days} {clock}起 {'/'.join(codes)} 预计延误{match['delay']}分"
