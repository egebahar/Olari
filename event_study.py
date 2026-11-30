"""Historical event detector. No transaction construction or submission."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json

from quote import MAINNET_QUOTER, calldata, path_bytes, rpc, word
from scan import FACTORY, RPC, TOKENS, batch_call, wallet_floor

WETH = TOKENS["WETH"]
V2 = "0x5c69bee701ef814a2b6a3edd4b1652cb9cc5aa6f"
SYNC = "0x1c411e9a96e071241c2f21f7726b17ae89e3cab4c78be50e062b03a9fffbbad1"
V3_SWAP = "0xc42079f94a6350d7e6235f29174924f928cc2ac818eb64fed8004e115fbcca67"
SIZES = (10**13, 5*10**13, 10**14, 10**15, 10**16, 10**17)
GAS_LIMIT = 500_000
TIP = 10**9
TARGET = 10**14

def encoded(value):
    return word(int(value,16))

def scan_block(url, number):
    head = rpc(url,"eth_getBlockByNumber",[hex(number),False])
    if head is None:
        raise ValueError(f"Block {number} is unavailable.")
    receipts = rpc(url,"eth_getBlockReceipts",[head["hash"]])
    if any(r["blockHash"]!=head["hash"] for r in receipts):
        raise ValueError("Receipt block mismatch")
    tag = {"blockHash":head["parentHash"],"requireCanonical":True}
    budget = GAS_LIMIT*(2*int(head["baseFeePerGas"],16)+TIP)
    events = {}
    touches = {}
    v3_events = {}
    for receipt in sorted(receipts,key=lambda r:int(r["transactionIndex"],16)):
        index = int(receipt["transactionIndex"],16)
        for log in receipt["logs"]:
            pool = log["address"].lower()
            touches.setdefault(pool, index)
            topics = log["topics"]
            if topics == [SYNC] and len(log["data"])==130:
                payload = log["data"]
                # Latest reserve event for each pool within this transaction.
                events[pool,index] = (int(payload[2:66],16),int(payload[66:],16))
            if topics and topics[0]==V3_SWAP:
                v3_events.setdefault(pool,[]).append(index)

    def call(to,data):
        return rpc(url,"eth_call",[{"to":to,"data":data},tag])

    def identify(pool):
        try:
            factory = call(pool,"0xc45a0155")
            if len(factory)!=66 or "0x"+factory[-40:].lower()!=V2:
                return pool,None
            left = "0x"+call(pool,"0x0dfe1681")[-40:].lower()
            right = "0x"+call(pool,"0xd21220a7")[-40:].lower()
            if WETH not in (left,right):
                return pool,None
            token = right if left==WETH else left
            peer = call(V2,"0xe6a43905"+(encoded(left)+encoded(right)).hex())
            if len(peer)!=66 or "0x"+peer[-40:].lower()!=pool:
                return pool,None
            peers=[]
            for fee in (100,500,3000,10000):
                found=call(FACTORY,"0x1698ee82"+(encoded(WETH)+encoded(token)+word(fee)).hex())
                if len(found)==66 and int(found,16):
                    peers.append(("0x"+found[-40:].lower(),fee))
            return pool,(token,left==WETH,peers)
        except (ValueError,OSError,KeyError):
            return pool,None

    with ThreadPoolExecutor(max_workers=6) as workers:
        known = dict(workers.map(identify,sorted({pool for pool,_ in events})))
        jobs = []
        stale_legs = 0
        for (buy,index), reserves in sorted(events.items(),key=lambda x:(x[0][1],x[0][0])):
            asset = known[buy]
            if not asset:
                continue
            token,weth_first,peers = asset
            x,y = reserves if weth_first else reserves[::-1]
            if not min(x,y):
                continue
            for sell,fee in peers:
                # If the V3 pool already emitted any event, its parent-block
                # state cannot safely be substituted for the event-time state.
                if touches.get(sell, 2**256)<=index:
                    stale_legs += 1
                    continue
                path=path_bytes([token,WETH],[fee])
                for amount in SIZES:
                    weighted=amount*997
                    mid=weighted*y//(1000*x+weighted)
                    if mid:
                        jobs.append((buy,index,sell,fee,token,amount,mid,calldata(path,mid)))

        def price(chunk):
            try:
                answers=batch_call(url,MAINNET_QUOTER,[job[-1] for job in chunk],tag)
            except (ValueError,OSError,KeyError):
                return [],len(chunk)
            rows=[]
            for job,answer in zip(chunk,answers):
                raw=answer.get("result","")
                if len(raw)<258 or len(raw)%64!=2:
                    continue
                buy,index,sell,fee,token,amount,mid,_=job
                output=int(raw[2:66],16)
                floor,passed=wallet_floor(amount,output,30,budget,TARGET)
                rows.append(dict(trigger_index=index,buy=buy,sell=sell,fee=fee,asset=token,
                    amount_in_wei=amount,intermediate_raw=mid,quote_out_wei=output,
                    minimum_out_wei=floor,net_after_budget_wei=output-amount-budget,
                    passes=passed,
                    same_block_later_v3_swaps=[i for i in v3_events.get(sell,[]) if i>index]))
            return rows,len(chunk)-len(rows)

        results=[]
        errors=0
        for rows,failures in workers.map(price,[jobs[i:i+15] for i in range(0,len(jobs),15)]):
            results.extend(rows)
            errors += failures
    return dict(block=number,block_hash=head["hash"],parent_hash=head["parentHash"],
                receipt_count=len(receipts),sync_events=len(events),
                canonical_weth_v2_pools=sum(v is not None for v in known.values()),
                excluded_already_touched_v3_legs=stale_legs,quoted=len(results),quote_errors=errors,
                gas_budget_wei=budget,profit_target_wei=TARGET,
                passes=sum(r["passes"] for r in results),
                results=results)

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rpc",default=RPC)
    parser.add_argument("blocks",nargs="+",type=int)
    args=parser.parse_args()
    if int(rpc(args.rpc,"eth_chainId",[]),16)!=1:
        parser.error("Ethereum mainnet required.")
    print(json.dumps([scan_block(args.rpc,n) for n in args.blocks],indent=2))
