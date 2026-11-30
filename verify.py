"""Offline reconciliation of saved cross-venue route results."""
import json
from pathlib import Path
import sys

from crossdex import amount_out_v2

for filename in sys.argv[1:]:
    data = json.loads(Path(filename).read_text())
    pools = {p["address"]: p for p in data["pools"]}
    budget = data["gas_limit"] * (2*data["base_fee_wei"]+data["priority_wei"])
    assert budget == data["gas_budget_wei"]
    routes = []
    for row in data["outcomes"]:
        buy, sell = [pools[address] for address in row["pools"]]
        assert buy["venue"] != sell["venue"] and buy["token"] == sell["token"] == row["asset"]
        entry, intermediate, output = row["input_wei"], row["intermediate_raw"], row["output_wei"]
        if not buy["tier"]:
            assert intermediate == amount_out_v2(entry,buy["weth_reserve"],buy["token_reserve"])
        if not sell["tier"]:
            assert output == amount_out_v2(intermediate,sell["token_reserve"],sell["weth_reserve"])
        assert output-entry == row["gross_wei"]
        assert output-entry-budget == row["net_budget_wei"]
        minimum = max(output*9970//10000,entry+budget+data["profit_target_wei"])
        assert minimum == row["minimum_output_wei"]
        assert row["passes_profit_floor"] == (output >= minimum)
        routes.append((tuple(row["pools"]),entry))
    assert len(set(routes)) == len(routes) == data["quoted"]
    assert data["gross_positive"] == sum(r["gross_wei"]>0 for r in data["outcomes"])
    assert data["passes_profit_floor"] == sum(r["passes_profit_floor"] for r in data["outcomes"])
    assert data["best"] == max(data["outcomes"], key=lambda r:r["net_budget_wei"])
    print(f'{filename}: block {data["block"]}, {len(routes)} routes and sizes reconciled')
