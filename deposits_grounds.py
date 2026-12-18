"""Which ground a body is, and what a ground yields (DB 2.0.14).

The planet type alone does not decide what a spotter finds on a body: a Rocky body
with metallic magma carries sapphire and monazite, the same body without volcanism
carries neither. RhinoSpotter's plugin therefore sorts every landable body into one
of eleven grounds - the body class, and for a Rocky body its volcanism:

    metal-rich, high-metal-content,
    rock 80%+ [none | metallic magma | rocky magma | magma | silicate vapour geysers |
               silicate magma | other volcanism],
    rocky-ice, icy

`classify()` below is that same rule, kept identical to `rs_core/grounds.py` in
Fumlop/EDRhinoSpotter - the percentages in `mining_sheet.json` were measured over
the grounds it names, so a different rule would show them under the wrong body.

`mining_sheet.json` ships with this module (from the same repository, GPL-3.0):
per ground, the materials seen at its mining locations with the share of locations
that carried them (`pct`), their median sell price in Cr/t and the best seen, plus
how many locations the ground was measured over. It is read once and kept.

What the page shows from it:
  - the ground beside the body (`label()`),
  - how many mining locations the body has (Spansh's signal count, `body.locations`),
  - the best materials of that ground (`best()`), each with the plugin's value.

Nothing here talks to the network or the database.
"""
import json
import os

# The ground keys in display order: metal, rock, ice.
GROUND_ORDER = (
    'metal-rich',
    'high-metal-content',
    'rock 80%+ [none]',
    'rock 80%+ [metallic magma]',
    'rock 80%+ [rocky magma]',
    'rock 80%+ [magma]',
    'rock 80%+ [silicate vapour geysers]',
    'rock 80%+ [silicate magma]',
    'rock 80%+ [other volcanism]',
    'rocky-ice',
    'icy',
)

# Short enough for the line beside a body's name.
GROUND_LABEL = {
    'metal-rich': 'Metal-rich',
    'high-metal-content': 'HMC',
    'rock 80%+ [metallic magma]': 'Rocky [metallic magma]',
    'rock 80%+ [rocky magma]': 'Rocky [rocky magma]',
    'rock 80%+ [magma]': 'Rocky [magma]',
    'rock 80%+ [silicate vapour geysers]': 'Rocky [silicate]',
    'rock 80%+ [silicate magma]': 'Rocky [silicate magma]',
    'rock 80%+ [other volcanism]': 'Rocky [volcanic]',
    'rock 80%+ [none]': 'Rocky',
    'rocky-ice': 'Rocky ice',
    'icy': 'Icy',
}

# Ground keys written by older plugin versions; a stored one still reads right.
LEGACY = {
    'volcanic magma': 'rock 80%+ [magma]',
    'volcanic silicate': 'rock 80%+ [silicate vapour geysers]',
    'rock 80%+ [silicate geysers]': 'rock 80%+ [silicate vapour geysers]',
    'silicate magma': 'rock 80%+ [silicate magma]',
    'volcanic rocky': 'rock 80%+ [other volcanism]',
    'rocky': 'rock 80%+ [none]',
}
MAGMA = 'rock 80%+ [magma]'
MAGMA_SPLIT = ('rock 80%+ [metallic magma]', 'rock 80%+ [rocky magma]')

# Spansh's signal name for the mining locations of a body, and the journal's own.
MINING_SIGNAL = '$PlanetaryMiningLocation_Name;'

# Spansh gives gravity in g; the journal (and the page) in m/s2.
G = 9.80665

SHEET_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'mining_sheet.json')

# Cr/t: below this a material is not worth carrying home - the plugin's default too.
HIGH_VALUE_MIN = 50000

# Materials the sheet has no row for: Bromellite is not in it, this is its galaxy-wide
# average sell price (the same figure the plugin falls back to).
UNSHEETED = {'bromellite': 33396}


def canonical(ground):
    """LEGACY key -> current key. Current and unknown keys pass through."""
    return LEGACY.get(ground, ground)


_SILICATE = 'silicate'
# Tested before _SILICATE: the sheet keeps silicate magma apart, and both strings
# contain "silicate".
_SILICATE_MAGMA = 'silicate magma'


def classify(planet_class, volcanism, landable=True):
    """Planet class and volcanism -> ground key, or None when not landable.

    Must stay identical to `classify()` in the plugin's `rs_core/grounds.py` - the
    percentages were measured with that rule. `planet_class` as Spansh or the journal
    writes it ("Rocky body", "High metal content world"), `volcanism` as Spansh
    ("Major Rocky Magma") or the journal ("major rocky magma volcanism").
    """
    if not landable:
        return None

    planet = (planet_class or '').strip().lower()
    if not planet:
        return None

    if planet.startswith('metal rich') or planet.startswith('metal-rich'):
        return 'metal-rich'
    if planet.startswith('high metal'):
        return 'high-metal-content'
    if planet.startswith('rocky ice'):
        return 'rocky-ice'
    if planet.startswith('icy'):
        return 'icy'

    kind = ' '.join((volcanism or '').lower().split())
    if _SILICATE_MAGMA in kind:
        return 'rock 80%+ [silicate magma]'
    if _SILICATE in kind:
        return 'rock 80%+ [silicate vapour geysers]'
    if 'metallic' in kind:
        return 'rock 80%+ [metallic magma]'
    if 'rocky' in kind:
        return 'rock 80%+ [rocky magma]'
    if kind and kind != 'no volcanism':
        return 'rock 80%+ [other volcanism]'

    return 'rock 80%+ [none]'


def label(ground):
    """Ground key -> the short text beside a body's name ('' when unknown)."""
    return GROUND_LABEL.get(canonical(ground), '')


class Sheet:
    """`mining_sheet.json`, read once: locations, grounds, and the lookups the page needs.

    A missing or broken file leaves `.error` set and `.grounds` empty; every lookup
    then answers empty, and the page simply shows no materials - the bodies still
    come from the database.
    """

    def __init__(self, path=SHEET_PATH):
        self.path = path
        self.generated = None
        self.origin = None
        self.locations = {}
        self.grounds = {}
        self.error = None
        self._load()

    def _load(self):
        try:
            with open(self.path, encoding='utf-8') as handle:
                data = json.load(handle)
        except (OSError, ValueError) as exc:
            self.error = str(exc)

            return

        self.generated = data.get('generated')
        self.origin = data.get('origin')
        self.locations = {canonical(key): value
                          for key, value in (data.get('locations') or {}).items()}
        self.grounds = {canonical(key): value
                        for key, value in (data.get('grounds') or {}).items()}
        self._join_magma()

    def _join_magma(self):
        """Build the combined magma ground from the two split ones, when the sheet only
        carries the split rows - a body stored under the old combined key still reads."""
        split = [ground for ground in MAGMA_SPLIT if ground in self.grounds]
        if MAGMA in self.grounds or not split:
            return

        total = sum(self.locations.get(ground, 0) for ground in split)
        if not total:
            return

        hits, meta = {}, {}
        for ground in split:
            count = self.locations.get(ground, 0)
            for row in self.grounds[ground]:
                name = row['material']
                hits[name] = hits.get(name, 0) + row['pct'] * count / 100
                meta[name] = row

        self.grounds[MAGMA] = sorted(
            (dict(meta[name], pct=round(100 * share / total, 1)) for name, share in hits.items()),
            key=lambda row: -row['pct'])
        self.locations[MAGMA] = total

    @property
    def loaded(self):
        return bool(self.grounds)

    def _key(self, ground):
        """The key to look up: a split magma ground the sheet does not have reads from
        the combined rows."""
        ground = canonical(ground)
        if ground not in self.grounds and ground in MAGMA_SPLIT and MAGMA in self.grounds:
            return MAGMA

        return ground

    def sample(self, ground):
        """How many mining locations this ground was measured over (0: unknown)."""
        return self.locations.get(self._key(ground), 0)

    def rows(self, ground):
        """[{material, pct, median, best}] of that ground, pct descending."""
        return list(self.grounds.get(self._key(ground), []))

    def best(self, ground, limit=None, minimum=0.0):
        """The ground's materials sorted by what a location yields (pct x median price)
        descending - copper and haematite come often but pay little."""
        rows = sorted((row for row in self.grounds.get(self._key(ground), [])
                       if row['pct'] >= minimum),
                      key=lambda row: (-row['pct'] * (row.get('median') or 0),
                                       row['material']))

        return rows[:limit] if limit else rows

    def price(self, material):
        """Cr/t: the median of the best ground carrying `material` (0: unknown)."""
        name = (material or '').lower()
        price = UNSHEETED.get(name, 0)
        for rows in self.grounds.values():
            for row in rows:
                if row['material'].lower() == name:
                    price = max(price, row.get('median') or 0)

        return price

    def rate(self, ground, material):
        """pct for one material on that ground, or None when it has no row."""
        for row in self.grounds.get(self._key(ground), []):
            if row['material'].lower() == (material or '').lower():
                return row['pct']

        return None

    def worth(self, materials, minimum=HIGH_VALUE_MIN):
        """`materials` without those priced under `minimum`, order kept. A material the
        sheet does not price is kept: unpriced is not cheap."""
        price = {name.lower(): self.price(name) for name in materials}

        return tuple(name for name in materials
                     if not price[name.lower()] or price[name.lower()] >= minimum)


# Read once, on first use: the page asks it for every body it draws.
_SHEET = None


def sheet():
    """The shared Sheet (read on first use)."""
    global _SHEET
    if _SHEET is None:
        _SHEET = Sheet()

    return _SHEET


def ground_of(body):
    """A `body` row -> its ground key, or None. Uses the stored ground; a body from
    before 2.0.14 has none and is classified from its planet type and volcanism."""
    if body is None:
        return None

    stored = getattr(body, 'ground', None)
    if stored:
        return canonical(stored)

    return classify(getattr(body, 'planet_class', None), getattr(body, 'volcanism', None))
