"""HBT V2: goal difference and goal total as two small Bayesian ridge ratings.

margin = home advantage + strength(home) - strength(away) + noise
total  = league level   + tempo(home)    + tempo(away)    + noise

V2 knows that a team new in the league is weaker, damps heavy defeats and expects more goals in uneven matches.
Standard library only. One model object per league. Offline; no network code.
"""
import math
from hbt_runtime import CONFIG

VERSION = "hbt-v2-margin-total"


# Production parameters are loaded at runtime from the private data repository.
DRAW_FACTOR = CONFIG["draw_factor"]


class Config:
    half_life = CONFIG["model"]["half_life"]
    half_life_total = CONFIG["model"]["half_life_total"]
    season_total = CONFIG["model"]["season_total"]
    max_age = CONFIG["model"]["max_age"]
    prior_margin = CONFIG["model"]["prior_margin"]
    prior_total = CONFIG["model"]["prior_total"]
    newcomer = tuple(CONFIG["model"]["newcomer"])
    margin_cap = CONFIG["model"]["margin_cap"]
    home = tuple(CONFIG["model"]["home"])
    level = tuple(CONFIG["model"]["level"])
    noise_margin = CONFIG["model"]["noise_margin"]
    noise_total = CONFIG["model"]["noise_total"]
    noise_weight = CONFIG["model"]["noise_weight"]
    spread = CONFIG["model"]["spread"]
    uneven = tuple(CONFIG["model"]["uneven"])


def season(when):
    return when.year - (when.month < 7)


def _solve(a, columns):
    """Solve a*x=b for a symmetric positive matrix, several right sides."""
    n = len(a)
    m = [row[:] + [c[i] for c in columns] for i, row in enumerate(a)]
    for i in range(n):
        pivot = m[i][i]
        m[i] = [v / pivot for v in m[i]]
        for j in range(n):
            if j != i and m[j][i]:
                f = m[j][i]
                m[j] = [x - f * y for x, y in zip(m[j], m[i])]
    return [[m[i][n + k] for i in range(n)] for k in range(len(columns))]


class _Ridge:
    """y = base + team(home) + sign*team(away), Gaussian priors, weighted rows."""

    def __init__(self, sign, base, team_sd, noise_sd, noise_weight):
        self.sign, self.base, self.team_sd = sign, base, team_sd
        self.noise0, self.noise_weight = noise_sd ** 2, noise_weight

    def prior(self, team):
        return self.other if self.settled and team not in self.settled else (0.0, self.team_sd)

    def fit(self, rows, settled=(), other=None):
        """rows: home, away, y, weight and, on a neutral court, the share of the base. A team outside settled gets the other prior."""
        self.settled, self.other = settled if other else (), other
        self.ix = {t: i + 1 for i, t in enumerate(sorted({t for r in rows for t in r[:2]}))}
        n = len(self.ix) + 1
        self.var = self.noise0
        for _ in range(3):
            a = [[0.0] * n for _ in range(n)]
            b = [0.0] * n
            a[0][0] = 1 / self.base[1] ** 2
            start = [self.base[0]] + [self.prior(t)[0] for t in self.ix]
            for t, i in self.ix.items():
                a[i][i] = 1 / self.prior(t)[1] ** 2
            for h, w, y, weight, *at in rows:
                q = weight / self.var
                x = ((0, at[0] if at else 1.0), (self.ix[h], 1.0), (self.ix[w], self.sign))
                rest = y - sum(u * start[i] for i, u in x)
                for i, u in x:
                    b[i] += q * u * rest
                    for j, v in x:
                        a[i][j] += q * u * v
            unit = [[float(i == j) for i in range(n)] for j in range(n)]
            solved = _solve(a, [b] + unit)
            self.beta, self.cov = [s + v for s, v in zip(start, solved[0])], solved[1:]
            # Expected squared residual, including parameter uncertainty.
            sse = tot = 0.0
            for h, w, y, weight, *at in rows:
                mean, extra = self._raw(h, w, *at)
                sse += weight * ((y - mean) ** 2 + extra)
                tot += weight
            self.var = (self.noise_weight * self.noise0 + sse) / (self.noise_weight + tot)
        return self

    def _raw(self, h, w, at=1.0):
        x, extra, mean = [(0, at)], 0.0, 0.0
        for t, s in ((h, 1.0), (w, self.sign)):
            if t in self.ix:
                x.append((self.ix[t], s))
            else:
                mean += s * self.prior(t)[0]
                extra += self.prior(t)[1] ** 2
        mean += sum(s * self.beta[i] for i, s in x)
        return mean, extra + sum(s * u * self.cov[i][j] for i, s in x for j, u in x)

    def predict(self, h, w, at=1.0):
        mean, extra = self._raw(h, w, at)
        return mean, math.sqrt(self.var + extra)


def cdf(x, mean, sd):
    return 0.5 * math.erfc((mean - x) / (sd * math.sqrt(2)))


class Model:
    def __init__(self, config=Config):
        self.c = config

    def fit(self, rows, as_of):
        """rows: hbt score rows of one league that finished before as_of."""
        c, m, t = self.c, [], []
        self.games, last = {}, set()
        before = 0
        for e in rows:
            if e["start_utc"] >= as_of:
                raise ValueError("training row is not in the past")
            age = (as_of - e["start_utc"]).total_seconds() / 86400
            if age > c.max_age:
                continue
            h, a, hg, ag = (e[k] for k in ("home_team_id", "away_team_id", "home_goals", "away_goals"))
            seasons = season(as_of) - season(e["start_utc"])
            margin = hg - ag
            over = max(0.0, abs(margin) - c.margin_cap)
            m.append((h, a, margin - math.copysign(over / 2, margin), 0.5 ** (age / c.half_life), e.get("at", 1.0)))
            t.append((h, a, hg + ag, 0.5 ** (age / c.half_life_total) * c.season_total ** seasons))
            if seasons:
                before += 1
                last |= {h, a}
            for team in (h, a):
                self.games[team] = self.games.get(team, 0) + 1
        self.margin = _Ridge(-1.0, c.home, c.prior_margin, c.noise_margin, c.noise_weight).fit(
            m, last if before > 50 and c.newcomer else (), c.newcomer)
        self.total = _Ridge(1.0, c.level, c.prior_total, c.noise_total, c.noise_weight).fit(t)
        return self

    def predict(self, home, away, at=1.0):
        """at: 1 the first team is at home, 0 neutral court, -1 the second one is at home."""
        mm, ms = self.margin.predict(home, away, at)
        tm, ts = self.total.predict(home, away)
        c = self.c
        return {"margin": mm, "margin_sd": ms * c.spread, "total": tm + c.uneven[0] * (abs(mm) - c.uneven[1]),
                "total_sd": ts * c.spread,
                "games": min(self.games.get(home, 0), self.games.get(away, 0))}


def outcomes(p, draw_factor=DRAW_FACTOR):
    """1X2 in regulation time; a draw is a rounded margin of zero, scaled up."""
    lo, hi = (cdf(x, p["margin"], p["margin_sd"]) for x in (-0.5, 0.5))
    draw = (hi - lo) * draw_factor
    whole = 1 - hi + draw + lo
    return {"home": (1 - hi) / whole, "draw": draw / whole, "away": lo / whole}


def totals(p, line):
    """Over, under and push for a half or whole goal line."""
    if float(line).is_integer():
        lo, hi = (cdf(line + d, p["total"], p["total_sd"]) for d in (-0.5, 0.5))
        return {"under": lo, "over": 1 - hi, "push": hi - lo}
    under = cdf(line, p["total"], p["total_sd"])
    return {"under": under, "over": 1 - under, "push": 0.0}
