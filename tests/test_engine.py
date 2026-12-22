"""The engine against the simulator, on random clouds."""
import itertools
import os
import random

import pytest
from random_cloud import make, packets
from simulator import travels

from onlydoor.reach import INTERNET, Reach
from onlydoor.region import Region, union

CLOUDS = int(os.environ.get("ONLYDOOR_CLOUDS", 400))


def compare(seed):
    c, r = make(seed), random.Random(seed)
    reach = Reach(c)
    checked = open_steps = 0
    for source, target in itertools.product([INTERNET, *c.endpoints], c.endpoints):
        if source == target or (source != INTERNET and (c.endpoints[source].kind == "data" or (c.endpoints[source].kind == "lb" and (source, target) not in c.forwards))):
            continue
        edge = reach.step(source, target)
        region = edge.region if edge else Region()
        if edge:
            open_steps += 1
            assert edge.why
            for box in region.boxes:  # every corner of every box the engine calls open must really get through
                for corner in (tuple(lo for lo, _ in box), tuple(hi for _, hi in box)):
                    assert travels(c, source, target, corner), (seed, source, target, corner)
        for p in packets(r, c, source, target, 60):
            assert region.has(p) == travels(c, source, target, p), (seed, source, target, p)
            checked += 1
    return checked, open_steps


@pytest.mark.parametrize("block", range(10))
def test_engine_agrees_with_simulator(block):
    totals = [compare(seed) for seed in range(block * CLOUDS // 10, (block + 1) * CLOUDS // 10)]
    assert sum(t[0] for t in totals) and sum(t[1] for t in totals)


def test_sets_behave_like_sets():
    r = random.Random(1)

    def box():
        return tuple(tuple(sorted((r.randint(0, 5), r.randint(0, 5)))) for _ in range(5))
    for _ in range(200):
        a, b = (Region(tuple(box() for _ in range(r.randint(0, 3)))) for _ in range(2))
        for _ in range(60):
            p = tuple(r.randint(0, 5) for _ in range(5))
            assert (a & b).has(p) == (a.has(p) and b.has(p))
            assert (a - b).has(p) == (a.has(p) and not b.has(p))
            assert union([a, b]).has(p) == (a.has(p) or b.has(p))
            assert a.reply().has(p) == a.has((p[0], p[2], p[1], p[4], p[3]))
