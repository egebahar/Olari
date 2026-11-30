"""Compare Ethereum Uniswap V3 WETH cycles at one canonical block."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from itertools import permutations, product
import json
import time

from quote import MAINNET_QUOTER, address, calldata, path_bytes, rpc, word
from urllib.request import Request, urlopen

RPC = "https://ethereum-rpc.publicnode.com"
FACTORY = "0x1F98431c8aD98523631AE4a59f267346ea31F984"
TOKENS = {
    "WETH": "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2",
    "USDC": "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48",
    "USDT": "0xdac17f958d2ee523a2206206994597c13d831ec7",
    "DAI": "0x6b175474e89094c44da98b954eedeac495271d0f",
}
FEE_TIERS = (100, 500, 3000)
BPS = 10_000

def pair(left, right):
    return tuple(sorted((left, right)))

def supported_fees(call, workers):
    def lookup(job):
        (left, right), fee = job
        args = b"".join(word(int(TOKENS[token], 16)) for token in (left, right))
        raw = bytes.fromhex(call(FACTORY, "0x1698ee82" + (args + word(fee)).hex())[2:])
        if len(raw) != 32 or any(raw[:12]):
            raise ValueError("Malformed factory response")
        return (left, right), fee, any(raw[12:])

    keys = sorted({pair(left, right) for left, right in permutations(TOKENS, 2)})
    jobs = [(key, fee) for key in keys for fee in FEE_TIERS]
    result = {key: [] for key in keys}
    for key, fee, exists in workers.map(lookup, jobs):
        if exists:
            result[key].append(fee)
    return result

def wallet_floor(amount_in, amount_out, tolerance, gas_budget, min_profit):
    slippage_floor = amount_out * (BPS - tolerance) // BPS
    profit_floor = amount_in + gas_budget + min_profit
    minimum = max(slippage_floor, profit_floor)
    return minimum, amount_out >= minimum

def batch_call(url, to, calls, tag):
    requests = [
        dict(jsonrpc="2.0", id=i, method="eth_call",
             params=[{"to": to, "data": data}, tag])
        for i, data in enumerate(calls)
    ]
    request = Request(url, data=json.dumps(requests).encode(),
                      headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=15) as connection:
        response = json.load(connection)
    if not isinstance(response, list):
        raise ValueError("RPC provider did not accept this batch.")
    by_id = {item["id"]: item for item in response}
    if len(response) != len(calls) or set(by_id) != set(range(len(calls))):
        raise ValueError("Missing or duplicate RPC response IDs.")
    return [by_id[i] for i in range(len(calls))]

def scan(args):
    begin = time.monotonic()
    if int(rpc(args.rpc, "eth_chainId", []), 16) != 1:
        raise ValueError("This scanner expects Ethereum mainnet.")
    block = rpc(args.rpc, "eth_getBlockByNumber", ["latest", False])
    number = int(block["number"], 16)
    timestamp = int(block["timestamp"], 16)
    tag = {"blockHash": block["hash"], "requireCanonical": True}
    base_fee = int(block["baseFeePerGas"], 16)
    priority = args.priority_wei
    # Assumed maxFeePerGas and gas limit for an eventual EIP-1559 transaction.
    # QuoterV2 gas is never substituted for the actual transaction limit.
    max_fee = 2 * base_fee + priority
    budget = args.gas_limit * max_fee + args.extra_cost_wei

    def call(to, data):
        return rpc(args.rpc, "eth_call", [{"to": to, "data": data}, tag])

    def read_quote(job, path, response):
        names, fees, size = job
        row = dict(route=names, fees=fees, amount_in_wei=size)
        try:
            if "result" not in response:
                raise ValueError(str(response.get("error", "Missing result")))
            raw = bytes.fromhex(response["result"][2:])
            if len(raw) < 128 or len(raw) % 32:
                raise ValueError("Malformed QuoterV2 response")
            output = int.from_bytes(raw[:32], "big")
            if output == 0:
                raise ValueError("Zero quote")
        except (ValueError, OSError) as exc:
            # Response errors may be provider failures or pool reverts.
            return row | {"error": str(exc)}
        floor, qualifies = wallet_floor(size, output, args.slippage_bps, budget, args.min_profit_wei)
        return row | dict(
            path="0x" + path.hex(), amount_out_wei=output,
            quoted_net_after_budget_wei=output-size-budget,
            minimum_output_wei=floor, passes_profit_floor=qualifies,
            quote_gas=int.from_bytes(raw[96:128], "big"))

    def quote_chunk(jobs):
        paths = [path_bytes([TOKENS[token] for token in names], fees)
                 for names, fees, _ in jobs]
        calls = [calldata(path, job[2]) for path, job in zip(paths, jobs)]
        try:
            responses = batch_call(args.rpc, MAINNET_QUOTER, calls, tag)
        except (ValueError, OSError, KeyError) as exc:
            responses = [{"error": str(exc)}] * len(jobs)
        return [read_quote(job, path, response)
                for job, path, response in zip(jobs, paths, responses)]

    wallet = None
    if args.wallet:
        owner = address(args.wallet)
        token_result = call(TOKENS["WETH"], "0x70a08231" + word(int(owner, 16)).hex())
        if len(token_result) != 66:
            raise ValueError("Unexpected WETH balance result.")
        wallet = dict(address=owner, weth_balance_wei=int(token_result, 16),
                      eth_balance_wei=int(rpc(args.rpc, "eth_getBalance", [owner, tag]), 16))

    with ThreadPoolExecutor(max_workers=4) as workers:
        available = supported_fees(call, workers)
        others = [token for token in TOKENS if token != "WETH"]
        routes = [("WETH", *window, "WETH")
                  for length in (1, 2) for window in permutations(others, length)]
        jobs = []
        for names in routes:
            buckets = [available[pair(a, b)] for a, b in zip(names, names[1:])]
            for fees in product(*buckets):
                if len(names) == 3 and fees[0] == fees[1]:
                    continue
                jobs.extend((names, fees, size) for size in args.amount_in_wei)
        chunks = [jobs[i:i+args.batch_size] for i in range(0, len(jobs), args.batch_size)]
        quotes = [row for chunk in workers.map(quote_chunk, chunks) for row in chunk]
    # Track freshness independently of the profit test. A sweep is research
    # evidence at its pinned block even if a newer block arrived meanwhile.
    end_block = rpc(args.rpc, "eth_getBlockByNumber", ["latest", False])
    successes = [q for q in quotes if "error" not in q]
    successes.sort(key=lambda q: q["quoted_net_after_budget_wei"], reverse=True)
    errors = [q for q in quotes if "error" in q]
    qualifies = sum(q["passes_profit_floor"] for q in successes)
    fresh = end_block["hash"] == block["hash"]
    for row in successes:
        row["wallet_budget_covers"] = None if wallet is None else (
            wallet["weth_balance_wei"] >= row["amount_in_wei"]
            and wallet["eth_balance_wei"] >= args.gas_limit * max_fee)
    shortlist = [row for row in successes if fresh and not errors and row["passes_profit_floor"]
                 and row["wallet_budget_covers"] is not False]
    return dict(
        chain_id=1, block=number, block_hash=block["hash"], block_timestamp_utc=timestamp,
        head_at_end=int(end_block["number"], 16), still_at_sampled_head=fresh,
        elapsed_seconds=round(time.monotonic()-begin, 3),
        assumptions=dict(gas_limit=args.gas_limit, max_fee_per_gas_wei=max_fee,
                         priority_wei=priority, extra_cost_wei=args.extra_cost_wei,
                         total_cost_budget_wei=budget, slippage_bps=args.slippage_bps,
                         minimum_profit_wei=args.min_profit_wei),
        attempts=len(jobs), quoted=len(successes), quote_errors=len(errors),
        passes_at_sampled_block=qualifies, ready_for_execution=False,
        candidates_for_simulation=shortlist, public_wallet=wallet,
        best=successes[0] if successes else None, quotes=successes, errors=errors)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rpc", default=RPC)
    parser.add_argument("--amount-in-wei", nargs="+", type=int, default=[10**16, 10**17])
    parser.add_argument("--gas-limit", type=int, default=500_000)
    parser.add_argument("--priority-wei", type=int, default=10**9)
    parser.add_argument("--slippage-bps", type=int, default=30)
    parser.add_argument("--min-profit-wei", type=int, default=10**14)
    parser.add_argument("--extra-cost-wei", type=int, default=0)
    parser.add_argument("--batch-size", type=int, default=15)
    parser.add_argument("--wallet", help="Public Ethereum address for optional balance screening")
    args = parser.parse_args()
    if not 1 <= args.batch_size <= 30 or len(args.amount_in_wei) > 10:
        parser.error("Batch size must be 1–30 and at most ten input sizes are supported.")
    if len(set(args.amount_in_wei)) != len(args.amount_in_wei) or any(
            not 0 < n < 2**255 for n in args.amount_in_wei):
        parser.error("Specify distinct positive amounts within the signed int256 limit.")
    if not 0 <= args.slippage_bps < BPS or args.gas_limit <= 0 or args.min_profit_wei <= 0:
        parser.error("Specify valid slippage, positive gas limit and positive target profit.")
    if min(args.priority_wei, args.extra_cost_wei) < 0:
        parser.error("Negative costs are invalid.")
    try:
        report = scan(args)
    except (ValueError, OSError, KeyError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(report, indent=2))
    return 0 if report["quoted"] > 0 else 1

if __name__ == "__main__":
    raise SystemExit(main())
