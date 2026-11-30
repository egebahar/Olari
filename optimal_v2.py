"""Bound gross WETH gain across all sizes of a two-pool V2 route."""
from itertools import permutations
import json
from math import isqrt
from pathlib import Path
import sys

from crossdex import amount_out_v2

def bound(buy, sell):
    x, y = buy["weth_reserve"], buy["token_reserve"]
    u, v = sell["token_reserve"], sell["weth_reserve"]
    # Continuous two-leg output is A * size / (B + C * size).
    # Dropping both integer round-downs upper-bounds actual output.
    a = 997**2 * y * v
    b = 1000**2 * x * u
    c = 997 * 1000 * u + 997**2 * y
    if a <= b:
        return 0, 0, 0
    root = isqrt(a*b)
    center = (root-b)//c
    upper = (a+b-2*root)//c

    def gross(size):
        return amount_out_v2(amount_out_v2(size, x, y), u, v)-size

    size = max((0, center, center+1), key=gross)
    return size, gross(size), upper

def main():
    blocks = {}
    for filename in sys.argv[1:]:
        data = json.loads(Path(filename).read_text())
        if data["block_hash"] in blocks:
            continue
        pools = [p for p in data["pools"] if not p["tier"]]
        routes = []
        for buy, sell in permutations(pools, 2):
            if buy["token"] != sell["token"] or buy["venue"] == sell["venue"]:
                continue
            size, gain, upper = bound(buy, sell)
            routes.append(dict(asset=buy["token"], buy=buy["venue"], sell=sell["venue"],
                               near_optimal_size_wei=size, tested_gain_wei=gain,
                               gross_upper_bound_wei=upper,
                               net_upper_bound_at_budget_wei=upper-data["gas_budget_wei"]))
        blocks[data["block_hash"]] = dict(block=data["block"], routes=routes)
    print(json.dumps(list(blocks.values()), indent=2))

if __name__ == "__main__":
    main()
