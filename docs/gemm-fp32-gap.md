# 矩阵乘法（FP32/FP64）Graviton 与 Intel 差距分析

写于 2027-01-01。数据来自本仓库 `results/` 里 2027-01-01 的 4 次运行：m7g.large 两次，m8g.large 和 m7i.large 各一次。

**一句话总结：** m7i（Intel）在矩阵乘法上大幅领先是正常的。原因是 Intel 的向量更宽、频率更高，x86 上的软件库也更成熟。m8g（Graviton4）比 m7g（Graviton3）还低不正常，多半是 OpenBLAS 用的内核没有为 Graviton4 调好，不是芯片本身的问题。这一条还没有实测验证。

## 1. 前因：为什么会看这一项

1. 起点是一张参考截图：有人在 m7g.large 上测了一组 CPU 和内存指标，要求照着复现。
2. 本仓库用 `./run.sh <机型>` 在 us-west-2 复现，每项跑 5 遍取中位数。除了 m7g，还加测了 m8g.large 和 m7i.large 做对照。
3. 矩阵乘法用的是 numpy `matmul`。主测法是 pip numpy 2.2.6 自带的 OpenBLAS 0.3.29，N = 4096，先预热一次，再计时一次（见 `README.md` 和 `config/main-method.json`）。
4. 汇总表 `results/SUMMARY.md` 里，FP32 矩阵乘法这一行的差距最大：m7i 单核是 m7g 的 3.4 倍，也是 m8g 的 4 倍。而且 m8g 作为新一代，反而比 m7g 低。本文解释这两个现象。

## 2. 现象：实测数字

| 项（GFLOPS） | 截图 m7g | m7g 第 1 次 | m7g 第 2 次 | m8g | m7i |
|---|---:|---:|---:|---:|---:|
| FP32 单核 | 54.00 | 52.34 | 52.57 | 43.46 | 175.61 |
| FP32 全部 vCPU | 101.51 | 98.48 | 98.80 | 79.03 | 175.19 |
| FP64 单核 | 26.56 | 25.82 | 25.94 | 20.91 | 88.75 |
| FP64 全部 vCPU | 49.57 | 48.76 | 48.88 | 37.60 | 88.26 |

同一台机器上 5 遍之间的波动都在 0.5% 以内。两台 m7g 之间相差不到 1%。所以这些差距不是测量噪声。

## 3. 原因一：硬件理论上限不同

矩阵乘法几乎只考一件事：每个周期能做多少次乘加（FMA）。

| | m7g | m8g | m7i |
|---|---|---|---|
| CPU | Graviton3（Neoverse V1） | Graviton4（Neoverse V2） | Xeon Platinum 8488C（Sapphire Rapids） |
| 频率 | 2.6 GHz，不睿频 | 2.8 GHz，不睿频 | 基础 2.4 GHz，全核睿频最高约 3.2 GHz |
| 向量乘加单元 | 4×128 位 NEON，或 2×256 位 SVE | 4×128 位 NEON/SVE | 2×512 位 AVX-512 |
| FP32 每核每周期 | 32 次浮点运算 | 32 | 64 |
| FP64 每核每周期 | 16 | 16 | 32 |
| 单核 FP32 峰值 | 83.2 GFLOPS | 89.6 | 约 204.8（按 3.2 GHz） |
| 单核 FP64 峰值 | 41.6 | 44.8 | 约 102.4 |
| .large 的物理核数 | 2 | 2 | 1（2 个超线程） |

Graviton 的频率和 SIMD 宽度取自 [AWS Graviton 技术指南](https://github.com/aws/aws-graviton-getting-started)。m7i 的频率是估算，这次没有实测。

结论：每个核每周期，Intel 的算力是 Graviton 的 2 倍，频率又高约 1.1–1.2 倍。

## 4. 原因二：软件库的利用率不同

| | m7g | m8g | m7i |
|---|---:|---:|---:|
| FP32 单核占峰值 | 63% | 49% | 约 86% |
| FP64 单核占峰值 | 62% | 47% | 约 87% |

1. x86 上，OpenBLAS 有打磨多年的 AVX-512 内核，跑到峰值的八成多。
2. Graviton 上，OpenBLAS 0.3.29 给 Neoverse V1 和 V2 用的都是同一个通用 SVE 内核。证据在源码里：[`KERNEL.NEOVERSEV1`](https://github.com/OpenMathLib/OpenBLAS/blob/v0.3.29/kernel/arm64/KERNEL.NEOVERSEV1) 和 [`KERNEL.NEOVERSEV2`](https://github.com/OpenMathLib/OpenBLAS/blob/v0.3.29/kernel/arm64/KERNEL.NEOVERSEV2) 都只有一行 `include $(KERNELDIR)/KERNEL.ARMV8SVE`。[`KERNEL.ARMV8SVE`](https://github.com/OpenMathLib/OpenBLAS/blob/v0.3.29/kernel/arm64/KERNEL.ARMV8SVE) 用的是 `sgemm_kernel_sve_v2x$(SGEMM_UNROLL_N).S`。运行时选哪个内核由 [`dynamic_arm64.c`](https://github.com/OpenMathLib/OpenBLAS/blob/v0.3.29/driver/others/dynamic_arm64.c) 决定：CPU 编号 0xd40 选 NEOVERSEV1，0xd4f 选 NEOVERSEV2。
3. 每台机器上，系统自带的 OpenBLAS 0.3.26 和 pip 轮子的 0.3.29 测出来几乎一样（见各报告的附录 A）。所以这不是某个版本碰巧不好。
4. 这里没有用到 AMX。AMX 只算 BF16 和 INT8，FP32 走的是 AVX-512。佐证：175 GFLOPS 已经超过 AVX2 的上限（2×256 位 × 3.2 GHz ≈ 102），只能是 AVX-512。

## 5. 把单核 3.4 倍拆开

```
m7i ÷ m7g = 175.61 ÷ 52.34 = 3.36 倍
  ≈ 2.46 倍（硬件峰值 204.8 ÷ 83.2）× 1.37 倍（利用率 86% ÷ 63%）
      ├─ 每周期宽度：64 ÷ 32 = 2 倍
      └─ 频率：3.2 ÷ 2.6 ≈ 1.23 倍

m7i ÷ m8g = 175.61 ÷ 43.46 = 4.04 倍
  ≈ 2.29 倍（硬件峰值 204.8 ÷ 89.6）× 1.77 倍（利用率 86% ÷ 49%）
```

## 6. 原因三："全部 vCPU"这一列为什么差距变小：超线程

| | 单核 → 全部 vCPU | 原因 |
|---|---|---|
| m7g | 52.34 → 98.48（1.88 倍） | 2 个 vCPU 是 2 个真的物理核 |
| m8g | 43.46 → 79.03（1.82 倍） | 同上 |
| m7i | 175.61 → 175.19（1.00 倍） | 2 个 vCPU 是同一个物理核的 2 个超线程，共用同一组乘加单元 |

所以单核那一列，Intel 是一个物理核独占全部乘加单元。按整台 .large 比，m7i 对 m7g 从 3.4 倍缩到 1.8 倍，对 m8g 是 2.2 倍。x86 的 .large 都是这样，这是正常现象。

## 7. m8g 为什么比 m7g 还低（推测）

从硬件看，m8g 每周期算力和 m7g 一样，频率还高 8%，本来应该快约 8%。实测反而低 17%。

最可能的解释（推测，没有实测验证）：

```
OpenBLAS 对 V1 和 V2 用同一个通用 SVE 内核
  → Graviton3 的 SVE 向量是 256 位：每条乘加指令算 8 个 FP32
  → Graviton4 的 SVE 向量只有 128 位：每条只算 4 个 FP32
  → 算同样多的数，要多发一倍的乘加、加载和广播指令
  → 内核的寄存器分块是按 2×256 位那种形状写的，喂不满 4 条 128 位管线
```

有一个数字很吻合：m8g 的 FP32 单核 43.46，约等于"只用一半管线"的峰值 44.8 的 97%。FP64 的 20.91 也约等于半峰值 22.4 的 93%。

## 8. 是不是正常

| 现象 | 正常吗 | 原因 |
|---|---|---|
| m7i 单核是 Graviton 的 3–4 倍 | 正常 | 向量宽 2 倍，频率更高，x86 内核更成熟 |
| m7i 全部 vCPU 不涨 | 正常 | 2 个 vCPU 是 1 个核的超线程 |
| Graviton3 只跑到峰值的 63% | 偏低，但用通用 OpenBLAS 很常见 | 没有专为 V1 调优的内核 |
| m8g 比 m7g 低 17% | 不正常 | 多半是库的问题（第 7 节，推测） |
| 截图的 54.00 / 101.51 和我们的 m7g 接近 | 说得通 | 截图方多半也用了通用 OpenBLAS（推测） |

要放在全表里看：矩阵乘法是唯一 Intel 明显领先的项。sysbench 单核三台接近（m7g 3,015，m8g 3,331，m7i 3,083），7-Zip 全部 vCPU 是 m7g 领先（11,075 对 8,247），STREAM 差得更多（84.8 对 17.2 GB/s）。

只看这项测试的性价比，Intel 也领先（按 `config/prices.json` 里的 us-west-2 按需价估算）：

| | 全部 vCPU FP32 | 按需价 $/h | 每美元每小时的 GFLOPS |
|---|---:|---:|---:|
| m7g.large | 98.48 | 0.0816 | 1,207 |
| m8g.large | 79.03 | 0.0898 | 880 |
| m7i.large | 175.19 | 0.1008 | 1,738 |

## 9. 可能的情况汇总

| 编号 | 说法 | 现在的把握 | 依据 |
|---|---|---|---|
| H1 | Intel 每核每周期的乘加能力是 Graviton 的 2 倍 | 硬件事实 | 2×512 位对 4×128 位 |
| H2 | m7i 跑 AVX-512 时频率约 3.2 GHz | 估算 | 没有实测；真实频率可能更低，那样 Intel 的利用率会更高 |
| H3 | x86 上 OpenBLAS 利用率高（约 86%） | 有数据 | 实测值 ÷ 估算峰值 |
| H4 | Graviton 上 OpenBLAS 用通用 SVE 内核 | 有源码证据 | 第 4 节的源码链接；两个 OpenBLAS 版本结果一样 |
| H5 | m8g 偏低是因为通用内核放到 128 位 SVE 上效率减半 | 推测 | 实测值约等于半峰值；没有做对照实验 |
| H6 | FP32 没有走 AMX | 推断 | 175 GFLOPS 超过 AVX2 上限；AMX 不支持 FP32 |
| H7 | 截图方也用了通用 OpenBLAS | 推测 | 数字接近；但截图方的测法未知 |
| H8 | m8g 偏低是那一台机器的问题 | 可能性低，未排除 | 矩阵乘法只用核内资源，5 遍波动只有 0.0–0.2%；但 m8g 只开了一台 |

## 10. 怎么验证（还没做）

1. 在 m8g 上加 `OPENBLAS_VERBOSE=2`，打印 OpenBLAS 实际选了哪个内核。
2. 在 m8g 上加 `OPENBLAS_CORETYPE=NEOVERSEN2`，强制改用 NEON 内核，看能不能超过 43 GFLOPS。这个变量的可用取值要先核对 `dynamic_arm64.c`。
3. 在 m7g 和 m8g 上试 Arm Performance Libraries（ArmPL）这类专门调优过的 BLAS，看 Graviton 实际能跑到峰值的多少。
4. 再开一台 m8g，排除 H8。
5. 在 m7i 上用 `perf stat` 或 `turbostat` 测跑 AVX-512 时的真实频率，修正 H2。
6. 把 BLAS 内核名写进每次运行的 `env.txt`，以后不用再猜。

每台 .large 跑一次约 20 分钟，估算约 $0.06–0.07（含 NAT 网关）。

## 11. 数据在哪

| 内容 | 位置 |
|---|---|
| 汇总表 | `results/SUMMARY.md` |
| 各变体（库 × N）的数字 | 各次 `report.md` 的附录 A |
| 原始输出 | `results/<机型>/<运行编号>/raw/gemm-fp32__*` 和 `gemm-fp64__*` |
| 环境（CPU 型号、OpenBLAS 和 numpy 版本） | `results/<机型>/<运行编号>/env.txt`、`lscpu.txt`、`numpy-*-config.txt` |
| 测法代码 | `bench/gemm.py`、`bench/run_bench.sh` |
