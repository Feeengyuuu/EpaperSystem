"""A ledger page's canvas that remembers what was drawn, for the layout tests of the pages set on it."""

from utils.ledger_page import LedgerCanvas


class Recorder(LedgerCanvas):
    """A canvas that notes every text it writes as (x, y, text, colour) and every line it draws."""

    def __init__(self, mode="day", family=None):
        super().__init__(mode in ("night", True), family=family)
        self.texts, self.lined = [], []

    def write(self, x, y, text, size=13, weight="bold", color="ink", align="left", width=None):
        text = str(text) if width is None else self.shorten(text, size, width, weight)
        room = self.measure(text, size, weight)
        self.texts.append((x - (room if align == "right" else room / 2 if align == "middle" else 0), y, text, color))
        self.reach = max(getattr(self, "reach", 0), self.texts[-1][0] + room)
        return super().write(x, y, text, size, weight, color, align)

    def line(self, box, values, *args, **kwargs):
        self.lined.append((box, list(values)))
        return super().line(box, values, *args, **kwargs)

    def words(self):
        return [text for _x, _y, text, _colour in self.texts]

    def tone(self, text):
        return next(colour for _x, _y, value, colour in self.texts if value == text)
