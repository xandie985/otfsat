"""Simulated second faults: is the second bus found once the first failure's alarm flood is on?

For each of 4 first failures, 70% of its signals are on. Each other bus with SSR tables whose own signals the lost
buses don't predict adds 2-3 of them. Plain F1 over everything that is on is compared with the degraded-state
diagnosis (otfsat.sandbox.whatif_rollback). Drawn from the tables themselves, like the sweep: it shows the method
works, not field accuracy. Seeds are stable (crc32), so the numbers reproduce.

    python scripts/second_fault_sim.py
"""
import random
import zlib

from otfsat import demo
from otfsat.copilot import Copilot
from otfsat.sandbox import whatif_rollback

FIRST = ["MNA DA1", "MNB DA2", "AC1", "MNC FPC3"]
SIG = ("MATCH (:Bus {name: $b})-[:INDICATES]->(:Indication)-[:OF_SIGNAL]->(s:Signal) "
       "RETURN DISTINCT s.name AS s ORDER BY s")
BUSES = "MATCH (b:Bus) WHERE b.has_ssr AND (b)-[:INDICATES]->() RETURN b.name AS b ORDER BY b"


def main() -> None:
    n = plain_hits = tx_hits = 0
    with Copilot(demo.MASTER) as c:
        sig = lambda b: [x["s"] for x in c.q(SIG, b=b)]
        buses = [x["b"] for x in c.q(BUSES)]
        for first in FIRST:
            lost = set(c.whatif([first])["lost"])
            lost_sig = {s for b in lost for s in sig(b)}
            s1 = sig(first)
            flood = random.Random(1).sample(s1, int(0.7 * len(s1)))
            for b in buses:
                own = [s for s in sig(b) if s not in lost_sig]
                if b in lost or len(own) < 2:
                    continue
                new = random.Random(zlib.crc32(b.encode())).sample(own, min(3, len(own)))
                obs = flood + new
                plain = c.diagnose(obs)[0]["bus"]
                cands = whatif_rollback(demo.MASTER, [first], obs)["candidates"]
                n += 1
                plain_hits += plain == b
                tx_hits += bool(cands) and cands[0]["bus"] == b
    print(f"{n} cases: plain F1 finds the second bus {plain_hits} times, "
          f"degraded-state diagnosis {tx_hits} times ({100 * tx_hits / n:.0f}%)")


if __name__ == "__main__":
    main()
