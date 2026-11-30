"""Read-only Uniswap V3 QuoterV2 route evaluation. Python 3.10+."""
import argparse
import json
import re
from urllib.request import Request, urlopen

MAX_INT = 2**255 - 1
MAINNET_QUOTER = "0x61fFE014bA17989E743c5F6cB21bF9697530B21e"

def address(value):
    if not re.fullmatch(r"0x[0-9a-fA-F]{40}", value) or int(value, 16) == 0:
        raise ValueError("Expected nonzero ERC-20 address. Use WETH within paths.")
    return value.lower()

def path_bytes(tokens, fees):
    tokens = [address(token) for token in tokens]
    if not fees or len(tokens) != len(fees) + 1:
        raise ValueError("Each hop requires one fee and two adjacent tokens.")
    path = bytes.fromhex(tokens[0][2:])
    seen = set()
    for left, right, fee in zip(tokens, tokens[1:], fees):
        if left == right or not 0 <= fee < 1_000_000:
            raise ValueError("Invalid hop.")
        key = (*sorted((left, right)), fee)
        if key in seen:
            raise ValueError("Repeated pool: independent hop quotes would miss its earlier price impact.")
        seen.add(key)
        path += fee.to_bytes(3, "big") + bytes.fromhex(right[2:])
    return path

def word(number):
    return number.to_bytes(32, "big")

def calldata(path, amount):
    # quoteExactInput(bytes,uint256), QuoterV2
    return "0xcdca1753" + (word(64)+word(amount)+word(len(path))
        + path + bytes((-len(path)) % 32)).hex()

def rpc(url, method, params):
    request = Request(url, data=json.dumps(dict(jsonrpc="2.0", method=method,
                      params=params, id=1)).encode(),
                      headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=15) as response:
        result = json.load(response)
    if "result" not in result:
        raise ValueError(f"{method}: {result.get('error')}")
    return result["result"]

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rpc", default="https://ethereum-rpc.publicnode.com")
    parser.add_argument("--tokens", nargs="+", required=True)
    parser.add_argument("--fees", nargs="+", type=int, required=True)
    parser.add_argument("--amount-in", type=int, required=True, help="Smallest units")
    parser.add_argument("--slippage-bps", type=int, default=30)
    parser.add_argument("--cost-in-input-units", type=int,
        help="Total transaction cost in smallest units of input token. Required to estimate net round-trip result.")
    args = parser.parse_args()
    if not 0 < args.amount_in <= MAX_INT or not 0 <= args.slippage_bps < 10_000:
        parser.error("Invalid amount or slippage.")
    cost = args.cost_in_input_units
    if cost is not None and cost < 0:
        parser.error("Cost cannot be negative.")
    try:
        path = path_bytes(args.tokens, args.fees)
        if int(rpc(args.rpc, "eth_chainId", []), 16) != 1:
            raise ValueError("This version requires Ethereum mainnet.")
        block = rpc(args.rpc, "eth_getBlockByNumber", ["latest", False])
        # Pin by hash to prevent quotes silently switching to a different block.
        tag = {"blockHash": block["hash"], "requireCanonical": True}
        result = rpc(args.rpc, "eth_call", [
            {"to": MAINNET_QUOTER, "data": calldata(path, args.amount_in)}, tag])
        raw = bytes.fromhex(result[2:])
        if len(raw) < 128 or len(raw) % 32:
            raise ValueError("Malformed QuoterV2 response.")
        quoted = int.from_bytes(raw[:32], "big")
        minimum = quoted * (10_000 - args.slippage_bps) // 10_000
        if minimum == 0:
            raise ValueError("Output floor rounded to zero.")
        cycle = args.tokens[0].lower() == args.tokens[-1].lower()
        print(json.dumps(dict(block=int(block["number"], 16), block_hash=block["hash"],
             path="0x"+path.hex(), amount_in=args.amount_in, amount_out=quoted,
             amount_out_min=minimum, quoter_gas=int.from_bytes(raw[96:128], "big"),
             round_trip=cycle, supplied_transaction_cost=cost,
             quoted_net=quoted-args.amount_in-cost if cycle and cost is not None else None,
             net_at_minimum=minimum-args.amount_in-cost if cycle and cost is not None else None), indent=2))
    except (ValueError, OSError) as error:
        parser.exit(1, f"{error}\n")

if __name__ == "__main__":
    main()
