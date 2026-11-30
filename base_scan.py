"""Read-only two-venue Base route comparison, pinned to a single block."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import time

from quote import calldata, path_bytes, rpc, word
from scan import batch_call, wallet_floor

URL = "https://base-rpc.publicnode.com"
WETH = "0x4200000000000000000000000000000000000006"
ASSETS = {
    "USDC": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
    "cbBTC": "0xcbB7C0000aB88B473b1f5aFd9ef808440eed33Bf",
    "AERO": "0x940181a94A35A4569E4529A3CDfB74e38FD98631",
}
UNI_FACTORY = "0x33128a8fC17869897dcE68Ed026d694621f6FDfD"
QUOTER = "0x3d4e44Eb1374240CE5F1B871ab261CD16335B76a"
AERO_FACTORY = "0x420DD381b31aEf6683db6B902084cB0FFECe40Da"
ORACLE = "0x420000000000000000000000000000000000000F"
SIZES = (10**15, 10**16, 10**17, 10**18, 5*10**18, 10**19)
# Demonstration budget, pending target-contract simulation.
GAS_LIMIT, TIP, UNSIGNED_BYTES, MIN_PROFIT = 650_000, 10**7, 1024, 10**12

def address_word(value):
    return word(int(value, 16))

def scan(url):
    started = time.monotonic()
    if int(rpc(url, "eth_chainId", []), 16) != 8453:
        raise ValueError("Expected Base mainnet")
    block = rpc(url, "eth_getBlockByNumber", ["latest", False])
    tag = {"blockHash": block["hash"], "requireCanonical": True}
    def call(to, data):
        return rpc(url, "eth_call", [{"to": to, "data": data}, tag])

    l1 = int(call(ORACLE, "0xf1c7a58b"+word(UNSIGNED_BYTES).hex()),16)
    l2 = GAS_LIMIT * (2*int(block["baseFeePerGas"],16)+TIP)
    budget = l1+l2
    errors = []

    def quotes(jobs, workers):
        groups = {}
        for key, to, payload in jobs:
            groups.setdefault(to, []).append((key, payload))
        chunks = [(to, group[i:i+15]) for to,group in groups.items()
                  for i in range(0,len(group),15)]
        def run(chunk):
            to, pairs = chunk
            try:
                answers = batch_call(url,to,[payload for _,payload in pairs],tag)
            except (OSError,ValueError,KeyError) as exc:
                answers = [{"error":str(exc)}]*len(pairs)
            result, failed = {}, []
            for (key,_), response in zip(pairs,answers):
                raw = response.get("result","")
                if len(raw)>=66 and (len(raw)-2)%64==0:
                    result[key] = int(raw[2:66],16)
                else:
                    failed.append({"request":key,"error":response.get("error","Malformed reply")})
            return result,failed
        output = {}
        for result, failed in workers.map(run,chunks):
            output.update(result)
            errors.extend(failed)
        return output

    def create(key, venue, token, pool, tier, buy, amount):
        token_in, token_out = (WETH, ASSETS[token]) if buy else (ASSETS[token], WETH)
        if venue == "Uniswap V3":
            return key,QUOTER,calldata(path_bytes([token_in,token_out],[tier]),amount)
        return key,pool,"0xf140a35a"+(word(amount)+address_word(token_in)).hex()

    with ThreadPoolExecutor(max_workers=4) as workers:
        discovery = []
        for token,address in ASSETS.items():
            args = address_word(WETH)+address_word(address)
            discovery.append(((token,"Aerodrome volatile",0),AERO_FACTORY,"0x79bc57d5"+(args+word(0)).hex()))
            for tier in (100,500,3000):
                discovery.append(((token,"Uniswap V3",tier),UNI_FACTORY,"0x1698ee82"+(args+word(tier)).hex()))
        pools = {key:f"0x{pool:040x}" for key,pool in quotes(discovery,workers).items() if pool}
        routes = [(a,b) for a in pools for b in pools if a[0]==b[0] and a[1]!=b[1]]
        first = dict.fromkeys((a,size) for a,_ in routes for size in SIZES)
        initial = quotes([create((a,size),a[1],a[0],pools[a],a[2],True,size)
                          for a,size in first],workers)
        second = dict.fromkeys((b,initial[a,size]) for a,b in routes for size in SIZES
                               if initial.get((a,size),0)>0)
        final = quotes([create((b,amount),b[1],b[0],pools[b],b[2],False,amount)
                        for b,amount in second],workers)

    rows = []
    for a,b in routes:
        for size in SIZES:
            intermediate = initial.get((a,size),0)
            output = final.get((b,intermediate),0)
            if not output:
                continue
            minimum,passes = wallet_floor(size,output,30,budget,MIN_PROFIT)
            rows.append(dict(asset=a[0], buy=a[1], sell=b[1], fees_v3=[a[2],b[2]],
                             pools=[pools[a],pools[b]], input_wei=size, output_wei=output,
                             gross_wei=output-size, net_budget_wei=output-size-budget,
                             min_output_wei=minimum, passes_profit_floor=passes))
    rows.sort(key=lambda r:r["net_budget_wei"],reverse=True)
    head = rpc(url,"eth_getBlockByNumber",["latest",False])
    return dict(chain_id=8453,block=int(block["number"],16),block_hash=block["hash"],
                fresh_at_finish=head["hash"]==block["hash"], elapsed_seconds=round(time.monotonic()-started,3),
                gas_l2_budget_wei=l2, l1_data_budget_wei=l1, assumed_unsigned_bytes=UNSIGNED_BYTES,
                total_budget_wei=budget, target_profit_wei=MIN_PROFIT,
                attempted=len(routes)*len(SIZES), quoted=len(rows),
                gross_positive=sum(r["gross_wei"]>0 for r in rows),
                passes=sum(r["passes_profit_floor"] for r in rows),
                best=rows[0] if rows else None, errors=errors, rows=rows)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rpc",default=URL)
    args=parser.parse_args()
    print(json.dumps(scan(args.rpc),indent=2))
