# graviton-bench

一条命令在 AWS us-west-2 开一台 EC2，跑一组 CPU 和内存基准，取回结果，出中文报告，然后删掉这次建的所有东西。支持 ARM（Graviton）和 x86，系统是 Ubuntu 24.04。

```bash
./run.sh m7g.large
./run.sh m8g.large
./run.sh m7i.large
```

结果按机型分开存：`results/<机型>/<运行编号>/`，里面有 `report.md`（报告）、`raw/`（每项每遍的原始输出）、`env.txt`（环境指纹）、`run.log`（本机执行日志）、`timing.json`（开机和删除时间）。所有运行的对照表在 `results/SUMMARY.md`。

分析文档：[矩阵乘法 Graviton 与 Intel 差距分析](docs/gemm-fp32-gap.md)（为什么 m7i 领先很多、为什么 m8g 比 m7g 低、哪些是推测、怎么验证）。

## 一次运行做什么

| 步骤 | 做法 |
|---|---|
| 权限 | 每次运行新建 IAM 角色和实例配置文件 `graviton-bench-<运行编号>`，只挂 `AmazonSSMManagedInstanceCore`，跑完删除，不保留任何角色 |
| 网络 | 本账号在 us-west-2 开了 VPC 阻止公共访问（block-ingress），公网 IP 收不到回包。所以每次运行新建一个小 VPC：公有子网放 NAT 网关，实例放私有子网、不带公网 IP；安全组零入站规则；用 SSM 登录，不建密钥对。跑完全部删除 |
| 开机 | AMI 取自公开参数 `/aws/service/canonical/ubuntu/server/24.04/stable/current/<arm64\|amd64>/hvm/ebs-gp3/ami-id`，架构按机型自动判断；某个可用区没容量就换下一个 |
| 测试 | 把 `bench/` 分块传上去，机器上执行 `bench/run_bench.sh`：装固定版本的工具，每项跑 5 遍，每遍一个原始日志 |
| 取回 | 机器上打包成 base64，分段经 SSM 取回并校验 sha256；日志里的 12 位账号号码替换成 `<ACCOUNT>` |
| 清理 | 终止实例并等到 terminated，删安全组、NAT 网关、弹性 IP、子网、路由表、互联网网关、VPC，删实例配置文件和角色 |
| 报告 | `tools/report.py` 从 `raw/` 解析并生成报告；不手改数字 |

兜底：`run.sh` 用 `trap` 在任何退出（报错、Ctrl-C、`kill`）时清理。终端里的 Ctrl-C 会发给整个进程组，日志管道（`sed | tee`）忽略 INT/TERM/HUP，清理期间也忽略这些信号和 SIGPIPE，所以清理能跑完。被打断时本地只留 `run.log` 和 `timing.json`，没有报告，退出码 130。实例开机就执行 `shutdown -h +90`，关机行为是 terminate，本机脚本挂了机器也会在 90 分钟内自己删掉；根卷 `DeleteOnTermination=true`。所有资源都打 `Project=graviton-bench` 和 `RunId=<运行编号>` 标签。

## 测试项目

| 项目 | 工具和参数 | 主表取值 |
|---|---|---|
| sysbench CPU | `sysbench cpu --cpu-max-prime=10000 --time=10 --threads=1` 和 `--threads=<vCPU 数>` | events per second |
| FP32 / FP64 矩阵乘法 | `bench/gemm.py`：numpy `matmul`，预热一次后计时一次，GFLOPS = 2·N³÷秒；单核 `OPENBLAS_NUM_THREADS=1` | 见下面“主测法” |
| 7-Zip | `7z b -mmt1 -md25` 和 `7z b -mmt<vCPU 数> -md25`。Ubuntu 24.04 的 `7zip` 包（23.01）提供 `7z`；`p7zip-full` 只是指向同一个 23.01 的过渡包。脚本会先找 `7zz`，按版本去重，每个不同版本测一次 | “Tot:” 行的综合评分 |
| STREAM Copy / Triad | 官方 `stream.c` 5.10，`gcc -O3 -fopenmp -DNTIMES=10`，`OMP_PROC_BIND=spread` | 默认数组（1000 万个 double），全部 vCPU |
| L1 / L2 / 内存延迟 | `bench/latency.c`：单环随机指针追逐，每 64 字节一个节点，绑 CPU0，主测法强制 4K 页 | 测试大小自动识别：L1d÷2、L2÷2、1 GiB |
| 核间往返 | `bench/c2c.c`：CPU0 和 CPU1 在同一缓存行上乒乓 | 往返（同时记录单程 = 往返÷2） |

每项 5 遍取中位数；加速比 = 全部 vCPU 中位数 ÷ 单核中位数。

## 主测法

矩阵乘法和 7-Zip 的结果很依赖测法（库、矩阵大小、版本）。这两项的主测法，是在第一次 m7g.large 运行上跑几种变体，由 `tools/pick_main.py` 选出离参考截图最近的一个，写进 `config/main-method.json` 锁定。之后不再为接近截图改参数。所有变体的数字都在每份报告的附录 A。

所以：主测法是对着截图反推的，数字接近不证明客户就这么测。

其他项目的测法在第一次运行前就写死了（`config/main-method.json` 的 `fixed`）。

## 本机要求

- AWS CLI v2、`jq`、`python3`、`bash`；默认 AWS 凭证，需要 EC2、SSM、IAM（建删角色、`iam:PassRole`）权限。
- 只用 us-west-2（IAM 是全局服务）。

## 费用

us-west-2 按需价约 $0.08–0.10/小时，NAT 网关 $0.045/小时（`config/prices.json`），一次运行约 20 分钟（实测 16–21 分钟：建 VPC 和 NAT 约 2 分钟，装工具加测试约 14 分钟，清理约 2 分钟），每次估算费用写在报告附录 D。

## 查残留

```bash
aws ec2 describe-instances --region us-west-2 --filters Name=tag:Project,Values=graviton-bench \
  --query 'Reservations[].Instances[?State.Name!=`terminated`].InstanceId' --output text
aws ec2 describe-security-groups --region us-west-2 --filters Name=tag:Project,Values=graviton-bench --query 'SecurityGroups[].GroupId' --output text
aws ec2 describe-volumes --region us-west-2 --filters Name=tag:Project,Values=graviton-bench --query 'Volumes[].VolumeId' --output text
aws ec2 describe-network-interfaces --region us-west-2 --filters Name=tag:Project,Values=graviton-bench --query 'NetworkInterfaces[].NetworkInterfaceId' --output text
aws ec2 describe-vpcs --region us-west-2 --filters Name=tag:Project,Values=graviton-bench --query 'Vpcs[].VpcId' --output text
aws ec2 describe-subnets --region us-west-2 --filters Name=tag:Project,Values=graviton-bench --query 'Subnets[].SubnetId' --output text
aws ec2 describe-route-tables --region us-west-2 --filters Name=tag:Project,Values=graviton-bench --query 'RouteTables[].RouteTableId' --output text
aws ec2 describe-nat-gateways --region us-west-2 --filter Name=tag:Project,Values=graviton-bench Name=state,Values=pending,available,deleting,failed --query 'NatGateways[].NatGatewayId' --output text
aws ec2 describe-addresses --region us-west-2 --filters Name=tag:Project,Values=graviton-bench --query 'Addresses[].AllocationId' --output text
aws ec2 describe-internet-gateways --region us-west-2 --filters Name=tag:Project,Values=graviton-bench --query 'InternetGateways[].InternetGatewayId' --output text
aws iam list-roles --query "Roles[?starts_with(RoleName,'graviton-bench')].RoleName" --output text
aws iam list-instance-profiles --query "InstanceProfiles[?starts_with(InstanceProfileName,'graviton-bench')].InstanceProfileName" --output text
```

## 提交前

```bash
tools/check-secrets.sh   # 查独立的 12 位数字（0x 地址不算）、当前账号号码、访问密钥、图片文件；有命中就不提交
```

仓库里不放参考截图的图片，只在 `reference/screenshot-m7g.json` 放数字。
