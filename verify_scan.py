"""Check saved scan arithmetic and route membership without a network connection."""
import json
from pathlib import Path
import sys

from scan import BPS, TOKENS
from quote import path_bytes

def verify(path):
    report = json.loads(path.read_text())
    assumptions = report["assumptions"]
    budget = assumptions["gas_limit"] * assumptions["max_fee_per_gas_wei"] + assumptions["extra_cost_wei"]
    assert budget == assumptions["total_cost_budget_wei"]
    assert report["attempts"] == len(report["quotes"]) + len(report["errors"])
    assert report["quoted"] == len(report["quotes"])
    assert report["quote_errors"] == len(report["errors"])
    assert not report["ready_for_execution"]
    keys = set()
    gross_positive = 0
    qualifying = 0
    shortlist = []
    wallet = report["public_wallet"]
    for row in report["quotes"]:
        names, fees, size = row["route"], row["fees"], row["amount_in_wei"]
        assert names[0] == names[-1] == "WETH"
        key = (tuple(names), tuple(fees), size)
        assert key not in keys
        keys.add(key)
        assert row["path"] == "0x" + path_bytes([TOKENS[name] for name in names], fees).hex()
        quoted = row["amount_out_wei"]
        gross_positive += quoted > size
        assert row["quoted_net_after_budget_wei"] == quoted - size - budget
        floor = max(quoted * (BPS - assumptions["slippage_bps"]) // BPS,
                    size + budget + assumptions["minimum_profit_wei"])
        assert row["minimum_output_wei"] == floor
        assert row["passes_profit_floor"] == (quoted >= floor)
        qualifying += quoted >= floor
        balance_covers = None if wallet is None else (
            wallet["weth_balance_wei"] >= size and wallet["eth_balance_wei"] >=
            assumptions["gas_limit"] * assumptions["max_fee_per_gas_wei"])
        assert row["wallet_budget_covers"] == balance_covers
        if (quoted >= floor and balance_covers is not False and
                report["still_at_sampled_head"] and not report["errors"]):
            shortlist.append(row)
    assert shortlist == report["candidates_for_simulation"]
    assert report["passes_at_sampled_block"] == qualifying
    assert report["best"] == max(report["quotes"], key=lambda row: row["quoted_net_after_budget_wei"], default=None)
    print(f"{path.name}: {len(keys)} offers, {gross_positive} positive before gas, "
          f"{qualifying} pass cost and profit gate.")

if __name__ == "__main__":
    for filename in sys.argv[1:]:
        verify(Path(filename))
