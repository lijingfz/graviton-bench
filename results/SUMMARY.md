# 全部运行汇总

每列是一次完整运行（主测法，5 遍中位数）。由 `tools/report.py --summary` 生成。

| 项 | 截图 m7g.large | m7g.large<br>`20270101T075127Z` | m7g.large<br>`20270101T081628Z` | m7i.large<br>`20270101T075711Z` | m8g.large<br>`20270101T075708Z` |
|---|---:|---:|---:|---:|---:|
| sysbench CPU 单核 | 3,020 次/s | 3,015 次/s | 3,015 次/s | 3,083 次/s | 3,331 次/s |
| sysbench CPU 全部 vCPU | 6,032 次/s | 6,030 次/s | 6,029 次/s | 3,182 次/s | 6,656 次/s |
| sysbench CPU 加速比 | 1.997× | 2.000× | 2.000× | 1.032× | 1.998× |
| FP32 矩阵乘法 单核 | 54.00 GFLOPS | 52.34 GFLOPS | 52.57 GFLOPS | 175.61 GFLOPS | 43.46 GFLOPS |
| FP32 矩阵乘法 全部 vCPU | 101.51 GFLOPS | 98.48 GFLOPS | 98.80 GFLOPS | 175.19 GFLOPS | 79.03 GFLOPS |
| FP32 矩阵乘法 加速比 | 1.88× | 1.881× | 1.880× | 0.998× | 1.819× |
| FP64 矩阵乘法 单核 | 26.56 GFLOPS | 25.82 GFLOPS | 25.94 GFLOPS | 88.75 GFLOPS | 20.91 GFLOPS |
| FP64 矩阵乘法 全部 vCPU | 49.57 GFLOPS | 48.76 GFLOPS | 48.88 GFLOPS | 88.26 GFLOPS | 37.60 GFLOPS |
| FP64 矩阵乘法 加速比 | 1.87× | 1.888× | 1.884× | 0.994× | 1.798× |
| 7-Zip 综合评分 单核 | 4,971 MIPS | 4,334 MIPS | 4,440 MIPS | 4,554 MIPS | 4,862 MIPS |
| 7-Zip 综合评分 全部 vCPU | 11,507 MIPS | 11,075 MIPS | 11,249 MIPS | 8,247 MIPS | 12,924 MIPS |
| 7-Zip 综合评分 加速比 | 2.31× | 2.555× | 2.534× | 1.811× | 2.658× |
| STREAM Copy 全部 vCPU 带宽 | 84.47 GB/s | 84.79 GB/s | 102.63 GB/s | 17.18 GB/s | 67.26 GB/s |
| STREAM Triad 全部 vCPU 带宽 | 78.44 GB/s | 78.00 GB/s | 95.96 GB/s | 16.78 GB/s | 67.19 GB/s |
| L1 访问延迟 | 1.54 ns | 1.54 ns | 1.54 ns | 1.40 ns | 1.43 ns |
| L2 访问延迟 | 5.40 ns | 5.45 ns | 5.43 ns | 5.74 ns | 5.26 ns |
| 内存随机访问延迟（1 GiB） | 145.40 ns | 161.14 ns | 151.55 ns | 160.01 ns | 156.21 ns |
| 核间通信往返延迟（CPU0↔CPU1） | 185.30 ns | 239.63 ns | 202.11 ns | 38.61 ns | 188.59 ns |

L1/L2 延迟的测试大小按各机型缓存自动识别（L1d÷2、L2÷2），见各自报告。x86 机型的“全部 vCPU”是超线程。

m7g.large 开了 2 次机器。开机之间相差超过 10% 的项：STREAM Copy 全部 vCPU 带宽 21%、STREAM Triad 全部 vCPU 带宽 23%、核间通信往返延迟（CPU0↔CPU1） 19%。同一台机器 5 遍之间的波动见各报告第 5 节。


各次运行的报告：

- [m7g.large / 20270101T075127Z-m7g-large](m7g.large/20270101T075127Z-m7g-large/report.md)
- [m7g.large / 20270101T081628Z-m7g-large](m7g.large/20270101T081628Z-m7g-large/report.md)
- [m7i.large / 20270101T075711Z-m7i-large](m7i.large/20270101T075711Z-m7i-large/report.md)
- [m8g.large / 20270101T075708Z-m8g-large](m8g.large/20270101T075708Z-m8g-large/report.md)
