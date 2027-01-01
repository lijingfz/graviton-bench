#!/bin/bash
# Runs ON the benchmark instance as root (sent by run.sh over SSM).
# Installs pinned tools, records the environment, runs every test REPS times
# and writes one raw log per run to /opt/gb/out/raw. Parsing happens later, on
# the local machine, in tools/report.py.
set -uo pipefail

REPS=${REPS:-5}
NUMPY_WHEEL=2.2.6
HERE=$(cd "$(dirname "$0")" && pwd)
W=/opt/gb
OUT=$W/out
RAW=$OUT/raw
rm -rf "$OUT" "$W/out.tgz" "$W/out.b64"
mkdir -p "$RAW"
NPROC=$(nproc)

log() { echo "[$(date -u +%FT%TZ)] $*" | tee -a "$OUT/progress.log"; }

install_tools() {
    export DEBIAN_FRONTEND=noninteractive
    cloud-init status --wait >/dev/null 2>&1 || true
    systemctl stop unattended-upgrades.service >/dev/null 2>&1 || true
    local apt=(apt-get -o DPkg::Lock::Timeout=600 -y -q)
    "${apt[@]}" update >/dev/null
    "${apt[@]}" install --no-install-recommends sysbench 7zip gcc libc6-dev libopenblas0-pthread \
        python3-numpy python3-venv python3-pip >/dev/null || return 1
    "${apt[@]}" install --no-install-recommends p7zip-full >/dev/null 2>&1 || log "p7zip-full not installed"
    python3 -m venv "$W/venv" && "$W/venv/bin/pip" install -q --disable-pip-version-check "numpy==$NUMPY_WHEEL"
}

cache_bytes() { # $1 = L1d | L2 | L3, prints bytes of one cache instance
    lscpu -B -C=NAME,ONE-SIZE 2>/dev/null | awk -v n="$1" '$1==n {print $2; exit}'
}

record_env() {
    local token
    token=$(curl -s -X PUT http://169.254.169.254/latest/api/token -H 'X-aws-ec2-metadata-token-ttl-seconds: 600')
    md() { curl -s -H "X-aws-ec2-metadata-token: $token" "http://169.254.169.254/latest/meta-data/$1"; }
    . /etc/os-release
    {
        echo "instance_type=$(md instance-type)"
        echo "region=$(md placement/region)"
        echo "az=$(md placement/availability-zone)"
        echo "ami_id=$(md ami-id)"
        echo "os=$PRETTY_NAME"
        echo "kernel=$(uname -r)"
        echo "arch=$(uname -m)"
        echo "nproc=$NPROC"
        echo "mem_total_kb=$(awk '/MemTotal/ {print $2}' /proc/meminfo)"
        echo "cpu_model=$(lscpu | awk -F: '/Model name/ {gsub(/^ +/, "", $2); print $2; exit}')"
        echo "threads_per_core=$(lscpu | awk -F: '/Thread\(s\) per core/ {gsub(/ /, "", $2); print $2; exit}')"
        echo "l1d_bytes=$L1D"
        echo "l2_bytes=$L2"
        echo "l3_bytes=$L3"
        echo "l1_test_bytes=$L1T"
        echo "l2_test_bytes=$L2T"
        echo "mem_test_bytes=$MEMT"
        echo "stream_compliant_n=$STREAM_N"
        echo "thp_enabled=$(cat /sys/kernel/mm/transparent_hugepage/enabled)"
        echo "thp_defrag=$(cat /sys/kernel/mm/transparent_hugepage/defrag)"
        echo "page_size=$(getconf PAGESIZE)"
        echo "gcc=$(gcc -dumpfullversion)"
        echo "sysbench=$(sysbench --version)"
        dpkg-query -W -f='pkg_${Package}=${Version}\n' sysbench 7zip p7zip-full libopenblas0-pthread python3-numpy 2>/dev/null
        echo "numpy_wheel=$("$W/venv/bin/python" -c 'import numpy; print(numpy.__version__)')"
        echo "numpy_system=$(/usr/bin/python3 -c 'import numpy; print(numpy.__version__)')"
        for b in "${SEVENZ_BINS[@]}"; do echo "sevenzip_${b}=$(sevenz_version "$b")"; done
    } >"$OUT/env.txt"
    lscpu >"$OUT/lscpu.txt"
    lscpu -e >"$OUT/lscpu-e.txt"
    lscpu -C >"$OUT/lscpu-caches.txt" 2>&1
    "$W/venv/bin/python" -c 'import numpy; numpy.show_config()' >"$OUT/numpy-wheel-config.txt" 2>&1
    /usr/bin/python3 -c 'import numpy; numpy.show_config()' >"$OUT/numpy-system-config.txt" 2>&1
    update-alternatives --display "libblas.so.3-$(gcc -dumpmachine)" >"$OUT/blas-alternatives.txt" 2>&1
}

sevenz_version() { "$1" 2>/dev/null | grep -m1 -o '7-Zip[^:]*[0-9][0-9.]*' | awk '{for (i=1;i<=NF;i++) if ($i ~ /^[0-9]+\.[0-9]+$/) {print $i; exit}}'; }

run_rep() { # item variant threads cmd...
    local item=$1 var=$2 t=$3 r f
    shift 3
    log "$item $var t=$t"
    for r in $(seq 1 "$REPS"); do
        f=$RAW/${item}__${var}__t${t}__r${r}.txt
        {
            echo "# cmd: $*"
            echo "# start: $(date -u +%FT%TZ)"
            "$@"
            echo "# exit: $?"
        } >"$f" 2>&1
    done
}

# Second safety net next to the user-data timer: power off (= terminate) in 80 minutes.
shutdown -h +80 >/dev/null 2>&1 || true

log "install start"
install_tools || { log "install failed"; exit 1; }
log "install done"

L1D=$(cache_bytes L1d)
L2=$(cache_bytes L2)
L3=$(cache_bytes L3)
: "${L3:=33554432}"
L1T=$((L1D / 2))
L2T=$((L2 / 2))
MEMT=$((1 << 30))
STREAM_N=$(((4 * L3 / 8 + 999999) / 1000000 * 1000000))
((STREAM_N < 10000000)) && STREAM_N=10000000

# 7-Zip: every distinct version found on PATH is measured once.
SEVENZ_BINS=()
seen=""
for b in 7zz 7z; do
    command -v "$b" >/dev/null || continue
    v=$(sevenz_version "$b")
    [[ -z $v || " $seen " == *" $v "* ]] && continue
    seen="$seen $v"
    SEVENZ_BINS+=("$b")
done

gcc -O2 -o "$W/latency" "$HERE/latency.c" || exit 1
gcc -O2 -pthread -o "$W/c2c" "$HERE/c2c.c" || exit 1
gcc -O3 -fopenmp -DNTIMES=10 -o "$W/stream_default" "$HERE/stream.c" || exit 1
gcc -O3 -fopenmp -DNTIMES=10 -DSTREAM_ARRAY_SIZE="$STREAM_N" -o "$W/stream_compliant" "$HERE/stream.c" || exit 1

record_env
log "env recorded: L1d=$L1D L2=$L2 L3=$L3 nproc=$NPROC"

THREADS=(1 "$NPROC")

for t in "${THREADS[@]}"; do
    run_rep sysbench default "$t" sysbench cpu --cpu-max-prime=10000 --time=10 --threads="$t" run
done

for lib in wheel system; do
    if [[ $lib == wheel ]]; then py=$W/venv/bin/python; else py=/usr/bin/python3; fi
    for n in 1024 2048 4096; do
        for dt in fp32 fp64; do
            for t in "${THREADS[@]}"; do
                run_rep "gemm-$dt" "$lib-n$n" "$t" env OPENBLAS_NUM_THREADS="$t" OMP_NUM_THREADS="$t" "$py" "$HERE/gemm.py" "$dt" "$n"
            done
        done
    done
done

for b in "${SEVENZ_BINS[@]}"; do
    v=$(sevenz_version "$b")
    for t in "${THREADS[@]}"; do
        run_rep 7zip "$b-$v" "$t" "$b" b -mmt"$t" -md25
    done
done

for v in default compliant; do
    for t in "${THREADS[@]}"; do
        run_rep stream "$v" "$t" env OMP_NUM_THREADS="$t" OMP_PROC_BIND=spread "$W/stream_$v"
    done
done

run_rep lat-l1 4k 1 "$W/latency" "$L1T" 0
run_rep lat-l2 4k 1 "$W/latency" "$L2T" 0
run_rep lat-mem 4k 1 "$W/latency" "$MEMT" 0
run_rep lat-mem 2m 1 "$W/latency" "$MEMT" 1
run_rep lat-l1 2m 1 "$W/latency" "$L1T" 1
run_rep lat-l2 2m 1 "$W/latency" "$L2T" 1

if ((NPROC >= 2)); then
    run_rep c2c cpu0-cpu1 2 "$W/c2c" 0 1
fi

log "bench done"
tar czf "$W/out.tgz" -C "$W" out
base64 -w0 "$W/out.tgz" >"$W/out.b64"
sha256sum "$W/out.tgz" | cut -d' ' -f1 >"$W/out.sha256"
echo "OUT_BYTES=$(stat -c %s "$W/out.b64")"
