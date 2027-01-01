#!/usr/bin/env bash
# Usage: ./run.sh <instance-type>        e.g. ./run.sh m7g.large
#
# One run, end to end, in us-west-2:
#   IAM role + instance profile (per run) -> own VPC with a NAT gateway
#   -> security group with no inbound rules
#   -> Ubuntu 24.04 instance -> SSM online -> upload bench/ -> run bench
#   -> fetch raw logs -> terminate and delete everything this run created
#   -> build the report from the raw logs.
# Every resource carries Project=graviton-bench and RunId=<run id>.
set -Eeuo pipefail

TYPE=${1:-}
if [[ ! $TYPE =~ ^[a-z0-9]+\.[a-z0-9]+$ ]]; then
    echo "usage: ./run.sh <instance-type>   (e.g. m7g.large)" >&2
    exit 2
fi

export AWS_REGION=us-west-2 AWS_DEFAULT_REGION=us-west-2 AWS_PAGER=""
ROOT=$(cd "$(dirname "$0")" && pwd)
RUNID=$(date -u +%Y%m%dT%H%M%SZ)-${TYPE//./-}
NAME=graviton-bench-$RUNID
OUTDIR=$ROOT/results/$TYPE/$RUNID
TMP=$(mktemp -d)
mkdir -p "$OUTDIR"

ACCT=$(aws sts get-caller-identity --query Account --output text)
# Every line this script prints goes through the account-number filter before the log file.
# A terminal Ctrl-C sends SIGINT to the whole process group; the filter ignores INT/TERM/HUP
# so it stays alive, and the cleanup below can still log and run.
exec > >(trap '' INT TERM HUP; sed -u "s/$ACCT/<ACCOUNT>/g" | tee -a "$OUTDIR/run.log") 2>&1

log() { echo "[$(date -u +%FT%TZ)] $*"; }
TAGS_JSON="[{Key=Project,Value=graviton-bench},{Key=RunId,Value=$RUNID}]"
IAM_TAGS=(Key=Project,Value=graviton-bench "Key=RunId,Value=$RUNID")
IID="" SG="" ROLE_CREATED="" PROFILE_CREATED="" POLICY_ATTACHED="" CLEANED=""
VPC="" IGW="" IGW_ATTACHED="" EIP="" NAT="" RT_PUB="" RT_PRIV="" SUBNETS_CREATED=()
LAUNCH_TIME="" TERMINATED_AT="" NAT_CREATED_AT="" NAT_DELETED_AT=""

cleanup() {
    [[ -n $CLEANED ]] && return 0
    CLEANED=1
    set +e
    # A second Ctrl-C or a broken log pipe must not stop the cleanup halfway.
    trap '' INT TERM HUP PIPE
    log "cleanup start"
    if [[ -n $IID ]]; then
        aws ec2 terminate-instances --instance-ids "$IID" >/dev/null
        aws ec2 wait instance-terminated --instance-ids "$IID"
        TERMINATED_AT=$(date -u +%FT%TZ)
        log "instance $IID terminated"
    fi
    if [[ -n $SG ]]; then
        for _ in 1 2 3 4 5 6 7 8 9 10 11 12; do
            aws ec2 delete-security-group --group-id "$SG" >/dev/null 2>&1 && { log "security group $SG deleted"; break; }
            sleep 10
        done
    fi
    if [[ -n $NAT ]]; then
        aws ec2 delete-nat-gateway --nat-gateway-id "$NAT" >/dev/null
        aws ec2 wait nat-gateway-deleted --nat-gateway-ids "$NAT"
        NAT_DELETED_AT=$(date -u +%FT%TZ)
        log "nat gateway $NAT deleted"
    fi
    if [[ -n $EIP ]]; then
        for _ in 1 2 3 4 5 6; do aws ec2 release-address --allocation-id "$EIP" 2>/dev/null && break; sleep 10; done
        log "elastic ip $EIP released"
    fi
    for s in "${SUBNETS_CREATED[@]}"; do aws ec2 delete-subnet --subnet-id "$s"; done
    for rt in $RT_PUB $RT_PRIV; do aws ec2 delete-route-table --route-table-id "$rt"; done
    if [[ -n $IGW_ATTACHED ]]; then aws ec2 detach-internet-gateway --internet-gateway-id "$IGW" --vpc-id "$VPC"; fi
    if [[ -n $IGW ]]; then aws ec2 delete-internet-gateway --internet-gateway-id "$IGW"; fi
    if [[ -n $VPC ]]; then aws ec2 delete-vpc --vpc-id "$VPC" && log "vpc $VPC and its subnets, route tables, internet gateway deleted"; fi
    if [[ -n $PROFILE_CREATED ]]; then
        aws iam remove-role-from-instance-profile --instance-profile-name "$NAME" --role-name "$NAME" 2>/dev/null
        aws iam delete-instance-profile --instance-profile-name "$NAME" && log "instance profile deleted"
    fi
    if [[ -n $POLICY_ATTACHED ]]; then
        aws iam detach-role-policy --role-name "$NAME" --policy-arn arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore
    fi
    if [[ -n $ROLE_CREATED ]]; then
        aws iam delete-role --role-name "$NAME" && log "role deleted"
    fi
    if [[ -n $IID ]]; then
        jq -n --arg type "$TYPE" --arg run "$RUNID" --arg launch "$LAUNCH_TIME" --arg term "$TERMINATED_AT" \
            --arg nc "$NAT_CREATED_AT" --arg nd "$NAT_DELETED_AT" \
            '{instance_type: $type, run_id: $run, launch_time: $launch, terminated_at: $term, nat_created_at: $nc, nat_deleted_at: $nd}' >"$OUTDIR/timing.json"
    fi
    rm -rf "$TMP"
    log "cleanup done"
}
trap cleanup EXIT
trap 'log "interrupted"; exit 130' INT TERM

# ssm_run <script-file> <timeout-seconds>: run a shell script on the instance, print its stdout.
ssm_run() {
    local params cmd status out
    params=$(jq -n --rawfile s "$1" --arg t "$2" '{commands: [$s], executionTimeout: [$t]}')
    cmd=$(aws ssm send-command --instance-ids "$IID" --document-name AWS-RunShellScript \
        --parameters "$params" --timeout-seconds 600 --query Command.CommandId --output text)
    while true; do
        sleep 5
        status=$(aws ssm get-command-invocation --command-id "$cmd" --instance-id "$IID" \
            --query Status --output text 2>/dev/null) || status=Pending
        case $status in
        Pending | InProgress | Delayed) continue ;;
        Success)
            aws ssm get-command-invocation --command-id "$cmd" --instance-id "$IID" \
                --query StandardOutputContent --output text
            return 0
            ;;
        *)
            log "ssm command $cmd ended with $status"
            aws ssm get-command-invocation --command-id "$cmd" --instance-id "$IID" \
                --query '[StandardOutputContent,StandardErrorContent]' --output text | tail -40
            return 1
            ;;
        esac
    done
}

log "run $RUNID start ($TYPE, us-west-2)"
ARCH=$(aws ec2 describe-instance-types --instance-types "$TYPE" \
    --query 'InstanceTypes[0].ProcessorInfo.SupportedArchitectures' --output text)
if [[ $ARCH == *arm64* ]]; then UARCH=arm64; else UARCH=amd64; fi
AMI=$(aws ssm get-parameter --name "/aws/service/canonical/ubuntu/server/24.04/stable/current/$UARCH/hvm/ebs-gp3/ami-id" \
    --query Parameter.Value --output text)
ROOTDEV=$(aws ec2 describe-images --image-ids "$AMI" --query 'Images[0].RootDeviceName' --output text)
mapfile -t AZS < <(aws ec2 describe-instance-type-offerings --location-type availability-zone \
    --filters "Name=instance-type,Values=$TYPE" --query 'InstanceTypeOfferings[].Location' --output text | tr '\t' '\n' | sort)
((${#AZS[@]})) || { log "$TYPE is not offered in us-west-2"; exit 1; }
log "arch=$UARCH ami=$AMI azs=${AZS[*]}"

aws iam create-role --role-name "$NAME" --tags "${IAM_TAGS[@]}" --assume-role-policy-document \
    '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"ec2.amazonaws.com"},"Action":"sts:AssumeRole"}]}' >/dev/null
ROLE_CREATED=1
aws iam attach-role-policy --role-name "$NAME" --policy-arn arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore
POLICY_ATTACHED=1
aws iam create-instance-profile --instance-profile-name "$NAME" --tags "${IAM_TAGS[@]}" >/dev/null
PROFILE_CREATED=1
aws iam add-role-to-instance-profile --instance-profile-name "$NAME" --role-name "$NAME"
log "iam role and instance profile $NAME created"

# Network: this account blocks inbound internet-gateway traffic (VPC Block Public Access,
# block-ingress), so a public IP gets no return traffic. Each run builds its own small VPC:
# a public subnet holding a NAT gateway, and private subnets for the instance.
tagspec() { echo "ResourceType=$1,Tags=$TAGS_JSON"; }
VPC=$(aws ec2 create-vpc --cidr-block 10.77.0.0/16 --tag-specifications "$(tagspec vpc)" --query Vpc.VpcId --output text)
aws ec2 wait vpc-available --vpc-ids "$VPC"
IGW=$(aws ec2 create-internet-gateway --tag-specifications "$(tagspec internet-gateway)" \
    --query InternetGateway.InternetGatewayId --output text)
aws ec2 attach-internet-gateway --internet-gateway-id "$IGW" --vpc-id "$VPC"
IGW_ATTACHED=1
PUB=$(aws ec2 create-subnet --vpc-id "$VPC" --cidr-block 10.77.0.0/24 --availability-zone "${AZS[0]}" \
    --tag-specifications "$(tagspec subnet)" --query Subnet.SubnetId --output text)
SUBNETS_CREATED+=("$PUB")
RT_PUB=$(aws ec2 create-route-table --vpc-id "$VPC" --tag-specifications "$(tagspec route-table)" \
    --query RouteTable.RouteTableId --output text)
aws ec2 create-route --route-table-id "$RT_PUB" --destination-cidr-block 0.0.0.0/0 --gateway-id "$IGW" >/dev/null
aws ec2 associate-route-table --route-table-id "$RT_PUB" --subnet-id "$PUB" >/dev/null
EIP=$(aws ec2 allocate-address --domain vpc --tag-specifications "$(tagspec elastic-ip)" --query AllocationId --output text)
NAT=$(aws ec2 create-nat-gateway --subnet-id "$PUB" --allocation-id "$EIP" --tag-specifications "$(tagspec natgateway)" \
    --query NatGateway.NatGatewayId --output text)
NAT_CREATED_AT=$(date -u +%FT%TZ)
RT_PRIV=$(aws ec2 create-route-table --vpc-id "$VPC" --tag-specifications "$(tagspec route-table)" \
    --query RouteTable.RouteTableId --output text)
SUBNETS=()
i=0
for az in "${AZS[@]}"; do
    sn=$(aws ec2 create-subnet --vpc-id "$VPC" --cidr-block "10.77.$((16 + i)).0/24" --availability-zone "$az" \
        --tag-specifications "$(tagspec subnet)" --query Subnet.SubnetId --output text)
    SUBNETS_CREATED+=("$sn")
    SUBNETS+=("$sn")
    aws ec2 associate-route-table --route-table-id "$RT_PRIV" --subnet-id "$sn" >/dev/null
    i=$((i + 1))
done
aws ec2 wait nat-gateway-available --nat-gateway-ids "$NAT"
aws ec2 create-route --route-table-id "$RT_PRIV" --destination-cidr-block 0.0.0.0/0 --nat-gateway-id "$NAT" >/dev/null
log "vpc $VPC with nat gateway $NAT and ${#SUBNETS[@]} private subnets ready"

SG=$(aws ec2 create-security-group --group-name "$NAME" --description "graviton-bench $RUNID, no inbound rules" \
    --vpc-id "$VPC" --tag-specifications "ResourceType=security-group,Tags=$TAGS_JSON" --query GroupId --output text)
log "security group $SG created (no inbound rules)"

# The instance shuts itself down after 90 minutes no matter what (again after any reboot);
# shutdown means terminate. Two minutes after boot it copies the SSM agent log tail to the
# serial console, so a registration problem can be read with get-console-output.
cat >"$TMP/user-data.sh" <<'UD'
#!/bin/bash
printf '#!/bin/bash\nshutdown -h +90\n' >/var/lib/cloud/scripts/per-boot/gb-safety.sh
chmod +x /var/lib/cloud/scripts/per-boot/gb-safety.sh
shutdown -h +90
nohup bash -c 'sleep 120; { echo "=== gb ssm diag"; tail -n 25 /var/log/amazon/ssm/amazon-ssm-agent.log; tail -n 10 /var/log/amazon/ssm/errors.log; } >/dev/ttyS0 2>&1' >/dev/null 2>&1 &
UD
BDM='[{"DeviceName":"'"$ROOTDEV"'","Ebs":{"VolumeSize":16,"VolumeType":"gp3","DeleteOnTermination":true}}]'
for subnet in "${SUBNETS[@]}"; do
    for attempt in $(seq 1 12); do
        NIC='[{"DeviceIndex":0,"SubnetId":"'"$subnet"'","Groups":["'"$SG"'"],"AssociatePublicIpAddress":false,"DeleteOnTermination":true}]'
        if IID=$(aws ec2 run-instances --image-id "$AMI" --instance-type "$TYPE" --count 1 \
            --network-interfaces "$NIC" --iam-instance-profile "Name=$NAME" \
            --instance-initiated-shutdown-behavior terminate \
            --metadata-options HttpTokens=required,HttpEndpoint=enabled \
            --block-device-mappings "$BDM" --user-data "file://$TMP/user-data.sh" \
            --tag-specifications "ResourceType=instance,Tags=$TAGS_JSON" "ResourceType=volume,Tags=$TAGS_JSON" \
            "ResourceType=network-interface,Tags=$TAGS_JSON" \
            --query 'Instances[0].InstanceId' --output text 2>"$TMP/err"); then
            break 2
        fi
        IID=""
        if grep -qi 'iam instance profile\|iamInstanceProfile' "$TMP/err"; then
            log "instance profile not visible yet (attempt $attempt), retrying"
            sleep 10
            continue
        fi
        log "run-instances in $subnet failed: $(head -c 300 "$TMP/err")"
        continue 2
    done
done
[[ -n $IID ]] || { log "could not launch $TYPE in any subnet"; exit 1; }
aws ec2 wait instance-running --instance-ids "$IID"
read -r LAUNCH_TIME AZ < <(aws ec2 describe-instances --instance-ids "$IID" \
    --query 'Reservations[0].Instances[0].[LaunchTime,Placement.AvailabilityZone]' --output text)
log "instance $IID running in $AZ since $LAUNCH_TIME"

for i in $(seq 1 60); do
    ping=$(aws ssm describe-instance-information --filters "Key=InstanceIds,Values=$IID" \
        --query 'InstanceInformationList[0].PingStatus' --output text 2>/dev/null || true)
    [[ $ping == Online ]] && break
    sleep 10
done
if [[ $ping != Online ]]; then
    log "SSM agent did not come online in 10 minutes; serial console tail:"
    aws ec2 get-console-output --instance-id "$IID" --latest --query Output --output text | grep -A40 'gb ssm diag' | cut -c1-300 | tail -40
    exit 1
fi
log "ssm online"

tar czf - -C "$ROOT" bench | base64 -w0 >"$TMP/payload.b64"
split -b 8000 -d -a 3 "$TMP/payload.b64" "$TMP/chunk."
first=1
for c in "$TMP"/chunk.*; do
    op='>>'
    [[ -n $first ]] && op='>' && first=""
    printf 'mkdir -p /opt/gb && printf %%s %s %s /opt/gb/payload.b64\n' "'$(cat "$c")'" "$op" >"$TMP/step.sh"
    ssm_run "$TMP/step.sh" 60 >/dev/null
done
echo 'cd /opt/gb && rm -rf bench && base64 -d payload.b64 | tar xz && ls bench' >"$TMP/step.sh"
ssm_run "$TMP/step.sh" 60
log "bench uploaded"

echo 'cd /opt/gb/bench && REPS=5 bash run_bench.sh >/opt/gb/bench.log 2>&1; rc=$?; tail -c 4000 /opt/gb/bench.log; exit $rc' >"$TMP/step.sh"
ssm_run "$TMP/step.sh" 4500
log "bench finished"

echo 'stat -c %s /opt/gb/out.b64; cat /opt/gb/out.sha256' >"$TMP/step.sh"
meta=$(ssm_run "$TMP/step.sh" 60)
SIZE=$(sed -n 1p <<<"$meta")
SUM=$(sed -n 2p <<<"$meta" | tr -d '[:space:]')
: >"$TMP/out.b64"
for ((off = 0; off < SIZE; off += 20000)); do
    echo "tail -c +$((off + 1)) /opt/gb/out.b64 | head -c 20000" >"$TMP/step.sh"
    ssm_run "$TMP/step.sh" 60 | tr -d '\n' >>"$TMP/out.b64"
done
base64 -d "$TMP/out.b64" >"$TMP/out.tgz"
[[ $(sha256sum "$TMP/out.tgz" | cut -d' ' -f1) == "$SUM" ]] || { log "checksum mismatch on fetched results"; exit 1; }
tar xzf "$TMP/out.tgz" -C "$OUTDIR" --strip-components=1
{ grep -rl "$ACCT" "$OUTDIR" 2>/dev/null || true; } | xargs -r sed -i "s/$ACCT/<ACCOUNT>/g"
log "results fetched to results/$TYPE/$RUNID ($SIZE base64 bytes)"

cleanup
python3 "$ROOT/tools/report.py" "$OUTDIR"
python3 "$ROOT/tools/report.py" --summary "$ROOT/results"
log "report: results/$TYPE/$RUNID/report.md"
