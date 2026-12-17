"""Fit the pair model and choose its two thresholds, each on its own data.

  train world       -> model weights
  validation world  -> thresholds (auto-link precision target, miss-rate cap)
  test world        -> the numbers that get reported; never used to choose anything

Run:  python -m claim_intake.train
"""
import collections
import itertools
import math
import json
from pathlib import Path

import numpy as np
from sklearn.linear_model import LogisticRegression

from claim_intake.features import FEATURES, Scorer, pair_features
from claim_intake.normalize import InvalidClaim, blocking_keys, normalize
from claim_intake.synth import World

MODEL_PATH = Path(__file__).with_name('model.json')
PRECISION_TARGET = 0.995   # of pairs linked without a human, this share must be right
MISS_CAP = 0.01            # at most this share of true matches may fall below the review line
SEEDS = {'train': 11, 'validation': 23, 'test': 37}


def candidate_pairs(claims):
    """Every pair of claims that shares a blocking key, with features and the true answer."""
    records, blocks = [], collections.defaultdict(list)
    for claim in claims:
        try:
            n = normalize(claim)
        except InvalidClaim:
            continue
        n['truth'] = claim['_truth']['person_id']
        records.append(n)
        for key in blocking_keys(n):
            blocks[key].append(len(records) - 1)
    pairs = set()
    for members in blocks.values():
        if len(members) <= 200:      # a key shared by hundreds of claims is not evidence of anything
            pairs.update(itertools.combinations(members, 2))
    pairs = sorted(pairs)
    x = np.array([pair_features(records[i], records[j]) for i, j in pairs]) if pairs else np.zeros((0, len(FEATURES)))
    y = np.array([records[i]['truth'] == records[j]['truth'] for i, j in pairs])
    truth = collections.Counter(r['truth'] for r in records)
    total_true = sum(v * (v - 1) // 2 for v in truth.values())
    return x, y, total_true, len(records)


def pick_thresholds(prob, y):
    """Lowest auto-link line that still meets the precision target; highest review line within the miss cap."""
    order = np.argsort(-prob)
    hits = np.cumsum(y[order])
    precision = hits / np.arange(1, len(order) + 1)
    ok = np.where(precision >= PRECISION_TARGET)[0]
    auto = float(prob[order][ok[-1]]) if len(ok) else 1.0
    positives = np.sort(prob[y])
    allowed = int(np.floor(MISS_CAP * len(positives)))
    review = float(positives[allowed]) if len(positives) else 0.5
    auto = math.ceil(auto * 1e4) / 1e4          # round up, never down: rounding must not let extra pairs through
    return auto, min(math.floor(review * 1e4) / 1e4, auto)


def measure(prob, y, total_true, auto, review):
    linked, queued = prob >= auto, (prob >= review) & (prob < auto)
    found = int(y.sum())
    return {
        'candidate_pairs': int(len(y)), 'true_pairs': int(total_true),
        'blocking_recall': round(found / total_true, 4) if total_true else None,
        'auto_link_pairs': int(linked.sum()),
        'auto_link_precision': round(float(y[linked].mean()), 4) if linked.any() else None,
        'auto_link_recall': round(float(y[linked].sum()) / total_true, 4) if total_true else None,
        'review_pairs': int(queued.sum()),
        'review_true_share': round(float(y[queued].mean()), 4) if queued.any() else None,
        'recall_with_review': round(float(y[linked | queued].sum()) / total_true, 4) if total_true else None,
        'missed_pairs': int(total_true - y[linked | queued].sum()),
    }


def main(people=4000):
    data = {name: candidate_pairs(list(World(seed=seed, people=people).claims())) for name, seed in SEEDS.items()}
    x, y, _, _ = data['train']
    fit = LogisticRegression(max_iter=2000, class_weight='balanced').fit(x, y)
    xv, yv, _, _ = data['validation']
    auto, review = pick_thresholds(fit.predict_proba(xv)[:, 1], yv)
    model = {
        'features': FEATURES, 'intercept': round(float(fit.intercept_[0]), 5),
        'weights': {name: round(float(w), 5) for name, w in zip(FEATURES, fit.coef_[0])},
        'thresholds': {'auto_link': auto, 'review': review},
        'targets': {'auto_link_precision': PRECISION_TARGET, 'miss_cap': MISS_CAP},
        'trained_on': {'people_per_world': people, 'seeds': SEEDS},
    }
    # the price of each precision target, on validation: how much still links without a person
    pv = fit.predict_proba(xv)[:, 1]
    order = np.argsort(-pv)
    running = np.cumsum(yv[order]) / np.arange(1, len(order) + 1)
    model['tradeoff'] = []
    for target in (0.999, 0.995, 0.99, 0.985, 0.98, 0.95):
        ok = np.where(running >= target)[0]
        k = int(ok[-1]) + 1 if len(ok) else 0
        model['tradeoff'].append({'precision_target': target,
                                  'auto_link_recall': round(float(yv[order][:k].sum()) / data['validation'][2], 4)})
    scorer = Scorer(model)
    for name in ('validation', 'test'):
        xs, ys, total, _ = data[name]
        prob = np.array([scorer.probability(row) for row in xs])   # the same pure-Python scorer the service runs
        model[name] = measure(prob, ys, total, auto, review)
    MODEL_PATH.write_text(json.dumps(model, indent=2) + '\n', encoding='utf-8')
    return model


if __name__ == '__main__':
    result = main()
    print(json.dumps({k: result[k] for k in ('thresholds', 'weights', 'validation', 'test')}, indent=1))
