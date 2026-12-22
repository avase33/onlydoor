"""python tests/compare.py 20000  -> engine and simulator on that many random clouds."""
import multiprocessing
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from test_engine import compare  # noqa: E402

if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 20000
    with multiprocessing.Pool() as pool:  # compare() stops the run at the first disagreement
        totals = pool.map(compare, range(n), chunksize=100)
    print(f"{n:,} random clouds, {sum(t[0] for t in totals):,} packets compared, {sum(t[1] for t in totals):,} open connections, 0 disagreements")
