"""Offline club replay. Caller supplies audited regulation results and runtime config."""
from collections import defaultdict
from datetime import datetime, time, timezone
from math import log
from random import Random

import hbt
import hbt_model
from hbt_feed import MIN_HISTORY
from hbt_offer import MIN_GAMES


def replay(rows, first, last, features):
    """Call features before revealing the current day's results, across all leagues."""
    history = defaultdict(list)
    for day, batch in hbt.batches(rows):
        if day > last:
            break
        batch = list(batch)
        if day >= first:
            start = datetime.combine(day, time.min, timezone.utc)
            models = {}
            for row in batch:
                league = row['league']
                past = history[league]
                if len(past) < MIN_HISTORY:
                    continue
                if league not in models:
                    models[league] = hbt_model.Model().fit(past, start)
                model = models[league]
                home, away = row['home_team_id'], row['away_team_id']
                pred = model.predict(home, away)
                if pred['games'] >= MIN_GAMES:
                    x = features(history, model, league, start, home, away)
                    yield row, pred, x
        for row in batch:
            history[row['league']].append(row)


def score(p, outcome, error):
    side = max(p, key=p.get)
    return (-log(max(p[outcome], 1e-15)), sum((v - (k == outcome)) ** 2
            for k, v in p.items()), p[side], int(side == outcome), abs(error), error)


def paired(days, draws=4000, seed=0):
    """Percentile interval on match-weighted differences, sampling whole UTC days."""
    if not days:
        raise ValueError('no paired days')
    clusters = [(sum(v), len(v)) for v in days.values()]
    rng = Random(seed)
    values = []
    for _ in range(draws):
        sample = rng.choices(clusters, k=len(clusters))
        values.append(sum(x for x, _ in sample) / sum(n for _, n in sample))
    values.sort()
    return values[int(draws * .025)], values[draws - 1 - int(draws * .025)]
