"""Offline comparison of report formula hypotheses; never generates trades."""
import argparse
import json
from statistics import mean
from math import isfinite


def audit(report):
    side = report['direction'].lower()
    if side not in ('long', 'short'):
        raise ValueError('direction must be long or short')
    sign = 1 if side == 'long' else -1
    lo, hi = map(float, report['entry'])
    stop, target, reference = (float(report[k]) for k in ('stop', 't1', 'reference'))
    if not all(isfinite(x) and x > 0 for x in (lo, hi, stop, target, reference)) or lo > hi:
        raise ValueError('invalid price range')
    if not all(sign * (e - stop) > 0 and sign * (target - e) > 0 for e in (lo, hi)):
        raise ValueError('stop and target must bracket the full entry zone in the correct direction')
    votes = [(v['direction'].lower(), float(v['score'])) for v in report['votes']]
    if not votes or any(d not in ('long', 'short') or not isfinite(s) or not 0 <= s <= 100 for d, s in votes):
        raise ValueError('invalid votes')
    same = [s for d, s in votes if d == side]
    other = [s for d, s in votes if d != side]
    midpoint = (lo + hi) / 2
    rr = lambda e: sign * (target - e) / (sign * (e - stop))
    hypotheses = {
        'mean_all': mean(s for _, s in votes),
        'mean_agreeing': mean(same) if same else None,
        'agreement_pct': 100 * len(same) / len(votes),
        'signed_mean': (sum(same) - sum(other)) / len(votes),
    }
    displayed = float(report['confidence'])
    if not isfinite(displayed) or not 0 <= displayed <= 100:
        raise ValueError('invalid displayed confidence')
    return {
        'midpoint': midpoint, 'gross_rr_t1': rr(midpoint),
        'gross_rr_range': sorted([rr(lo), rr(hi)]),
        'price_change_from_reference_pct': {k: (v / reference - 1) * 100 for k, v in
            [('entry_midpoint', midpoint), ('stop', stop), ('t1', target)]},
        'confidence_hypotheses': hypotheses,
        'confidence_absolute_errors': {k: abs(v - displayed) if v is not None else None for k, v in hypotheses.items()},
        'note': 'Uncalibrated scores and gross reward/risk; not win probabilities or trade recommendations.',
    }


def self_test():
    sample = dict(direction='short', entry=[100, 110], stop=120, t1=75, reference=99,
                  confidence=55, votes=[dict(direction='short', score=60), dict(direction='long', score=40)])
    result = audit(sample)
    assert result['gross_rr_t1'] == 2
    assert result['gross_rr_range'] == [1.25, 3.5]
    assert result['confidence_hypotheses'] == dict(mean_all=50, mean_agreeing=60, agreement_pct=50, signed_mean=10)
    long = dict(sample, direction='long', entry=[90, 100], stop=80, t1=125)
    assert audit(long)['gross_rr_t1'] == 2
    for bad in [dict(sample, stop=105), dict(sample, entry=[110, 100]), dict(sample, votes=[]), dict(sample, confidence=101)]:
        try:
            audit(bad)
        except ValueError:
            continue
        raise AssertionError('invalid input was accepted')
    print('self-test passed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('report', nargs='?', help='JSON file with direction, entry, stop, t1, reference, confidence, votes')
    parser.add_argument('--self-test', action='store_true')
    args = parser.parse_args()
    if args.self_test:
        self_test()
    elif args.report:
        with open(args.report, encoding='utf-8') as source:
            print(json.dumps(audit(json.load(source)), indent=2))
    else:
        parser.error('provide a report or --self-test')
