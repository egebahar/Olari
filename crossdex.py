"""Read-only, block-pinned WETH arbitrage study across three mainnet DEX deployments."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from itertools import permutations
import json
import time

from quote import MAINNET_QUOTER, calldata, path_bytes, rpc, word
from scan import FACTORY, RPC, TOKENS, batch_call, wallet_floor

FACTORIES = {
    "Uniswap V2": "0x5C69bEe701ef814a2B6a3EDD4B1652CB9cc5aA6f",
    "SushiSwap V2": "0xC0AEe478e3658e2610c5F7A4A2E1777cE9e4f2Ac",
    "Uniswap V3": FACTORY,
}
ASSETS = TOKENS | {
    "WBTC": "0x2260fac5e5542a773aa44fbcfedf7c193bc2c599",
    "LINK": "0x514910771af9ca656af840dff83e8264ecf986ca",
    "UNI": "0x1f9840a85d5af5bf1d1762f925bdaddc4201f984",
}
SIZES = (10**15, 10**16, 10**17, 10**18, 5*10**18, 10**19)

@dataclass(frozen=True)
class Pool:
    venue: str
    token: str
    address: str
    tier: int = 0
    weth_reserve: int = 0
    token_reserve: int = 0

def amount_out_v2(amount, reserve_in, reserve_out):
    if min(amount, reserve_in, reserve_out) <= 0:
        return 0
    weighted = amount * 997
    return weighted * reserve_out // (1000 * reserve_in + weighted)

def decode(result, count):
    raw = bytes.fromhex(result[2:])
    if len(raw) < 32 * count or len(raw) % 32:
        raise ValueError("Invalid ABI output length")
    return tuple(int.from_bytes(raw[i*32:(i+1)*32], "big") for i in range(count))

def study(url, gas_limit, tip, target):
    start = time.monotonic()
    if int(rpc(url, "eth_chainId", []), 16) != 1:
        raise ValueError("Expected Ethereum mainnet")
    block = rpc(url, "eth_getBlockByNumber", ["latest", False])
    number = int(block["number"], 16)
    tag = {"blockHash": block["hash"], "requireCanonical": True}
    base = int(block["baseFeePerGas"], 16)
    gas_budget = gas_limit * (2 * base + tip)
    errors = []

    def call(to, data):
        return rpc(url, "eth_call", [{"to": to, "data": data}, tag])

    def resolve(job):
        venue, token, tier = job
        try:
            args = word(int(ASSETS["WETH"], 16)) + word(int(ASSETS[token], 16))
            is_v3 = venue == "Uniswap V3"
            data = "0x1698ee82" + (args + word(tier)).hex() if is_v3 else "0xe6a43905" + args.hex()
            value, = decode(call(FACTORIES[venue], data), 1)
            if value == 0:
                return None, None
            if value >= 2**160:
                raise ValueError("Invalid pool address")
            pool = f"0x{value:040x}"
            if is_v3:
                return Pool(venue, token, pool, tier), None
            first, second, _ = decode(call(pool, "0x0902f1ac"), 3)
            left, right = (first, second) if ASSETS["WETH"] < ASSETS[token] else (second, first)
            if min(left, right) <= 0:
                return None, None
            return Pool(venue, token, pool, weth_reserve=left, token_reserve=right), None
        except (OSError, ValueError, KeyError) as e:
            return None, dict(stage="discovery", venue=venue, token=token, tier=tier, error=str(e))

    def quotes(keys):
        output = {}
        delayed = []
        for pool, buy, size in keys:
            if pool.tier:
                names = ("WETH", pool.token) if buy else (pool.token, "WETH")
                encoded = path_bytes([ASSETS[name] for name in names], [pool.tier])
                delayed.append(((pool, buy, size), calldata(encoded, size)))
            else:
                left, right = pool.weth_reserve, pool.token_reserve
                if not buy:
                    left, right = right, left
                output[pool, buy, size] = amount_out_v2(size, left, right)

        def group_quote(group):
            values, failures = {}, []
            try:
                results = batch_call(url, MAINNET_QUOTER, [data for _,data in group], tag)
            except (ValueError, OSError, KeyError) as e:
                results = [{"error": str(e)}] * len(group)
            for (key, _), result in zip(group, results):
                try:
                    if "result" not in result:
                        raise ValueError(str(result.get("error", "Missing result")))
                    values[key] = decode(result["result"], 4)[0]
                except (ValueError, KeyError, TypeError) as e:
                    p, buy, size = key
                    failures.append(dict(stage="quote", pool=p.address, buy=buy, input=size, error=str(e)))
            return values, failures

        groups = [delayed[i:i+15] for i in range(0,len(delayed),15)]
        for values, failures in workers.map(group_quote, groups):
            output.update(values)
            errors.extend(failures)
        return output

    with ThreadPoolExecutor(max_workers=6) as workers:
        jobs = [(venue, token, tier) for token in ASSETS if token != "WETH"
                for venue in FACTORIES for tier in ((100,500,3000) if venue=="Uniswap V3" else (0,))]
        pools = []
        for found, error in workers.map(resolve, jobs):
            if found:
                pools.append(found)
            if error:
                errors.append(error)
        routes = [(first, second) for first,second in permutations(pools,2)
                  if first.token == second.token and first.venue != second.venue and first.address != second.address]
        first_quotes = quotes(dict.fromkeys((first, True, size) for first,_ in routes for size in SIZES))
        pending = [(first,second,size,first_quotes[first,True,size])
                   for first,second in routes for size in SIZES if first_quotes.get((first,True,size),0)>0]
        second_quotes = quotes(dict.fromkeys((second,False,amount) for _,second,_,amount in pending))
    head = rpc(url, "eth_getBlockByNumber", ["latest", False])
    outcomes = []
    for first, second, size, intermediate in pending:
        output = second_quotes.get((second,False,intermediate),0)
        if not output:
            continue
        minimum, passes = wallet_floor(size,output,30,gas_budget,target)
        gross = output-size
        outcomes.append(dict(asset=first.token, venues=[first.venue,second.venue],
            pools=[first.address,second.address], tiers=[first.tier,second.tier],
            input_wei=size, intermediate_raw=intermediate, output_wei=output, gross_wei=gross,
            net_budget_wei=gross-gas_budget, minimum_output_wei=minimum, passes_profit_floor=passes,
            break_even_gas_price_wei=max(0,gross)//gas_limit))
    outcomes.sort(key=lambda r:r["net_budget_wei"], reverse=True)
    fresh = head["hash"] == block["hash"]
    return dict(block=number, block_hash=block["hash"], fresh_at_end=fresh,
                elapsed_seconds=round(time.monotonic()-start,3),
                pools=[vars(pool) for pool in pools], routes=len(routes), requested=len(routes)*len(SIZES),
                quoted=len(outcomes), errors=errors, gas_limit=gas_limit, priority_wei=tip,
                base_fee_wei=base, fee_cap_wei=2*base+tip, gas_budget_wei=gas_budget,
                profit_target_wei=target, gross_positive=sum(r["gross_wei"]>0 for r in outcomes),
                passes_profit_floor=sum(r["passes_profit_floor"] for r in outcomes),
                candidates_for_simulation=[r for r in outcomes if fresh and not errors and r["passes_profit_floor"]],
                best=outcomes[0] if outcomes else None, outcomes=outcomes)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rpc", default=RPC)
    parser.add_argument("--gas-limit", type=int, default=500000)
    parser.add_argument("--tip-wei", type=int, default=10**9)
    parser.add_argument("--profit-target-wei", type=int, default=10**14)
    args = parser.parse_args()
    if args.gas_limit <= 0 or args.tip_wei < 0 or args.profit_target_wei <= 0:
        parser.error("Invalid gas budget or profit target")
    report = study(args.rpc,args.gas_limit,args.tip_wei,args.profit_target_wei)
    print(json.dumps(report,indent=2))
    return 0 if report["quoted"] else 1

if __name__ == "__main__":
    raise SystemExit(main())
