"""Time one N x N matrix multiply with numpy after one untimed warm-up call.

usage: python gemm.py <fp32|fp64> <N>
Thread count comes from OPENBLAS_NUM_THREADS / OMP_NUM_THREADS set by the caller.
GFLOPS = 2 * N^3 / seconds / 1e9.
"""

import sys
import time

import numpy as np

dtype = {"fp32": np.float32, "fp64": np.float64}[sys.argv[1]]
n = int(sys.argv[2])
rng = np.random.default_rng(0)
a = rng.random((n, n)).astype(dtype)
b = rng.random((n, n)).astype(dtype)
np.matmul(a, b)
t0 = time.perf_counter()
np.matmul(a, b)
seconds = time.perf_counter() - t0
print(f"numpy={np.__version__}")
print(f"RESULT dtype={sys.argv[1]} n={n} seconds={seconds:.6f} gflops={2 * n**3 / seconds / 1e9:.3f}")
