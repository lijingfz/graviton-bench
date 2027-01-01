#!/usr/bin/env bash
# Scan tracked and staged files for things that must not be committed:
# standalone 12-digit numbers (AWS account ids), the current account id, access keys,
# secret keys, images.
# Exit 1 on any hit.
set -uo pipefail
cd "$(dirname "$0")/.."
files=$(git ls-files --cached --others --exclude-standard)
hits=0
acct=$(aws sts get-caller-identity --query Account --output text 2>/dev/null || true)
while IFS= read -r f; do
    [[ -f $f ]] || continue
    case $f in *.png | *.jpg | *.jpeg | *.gif | *.webp)
        echo "image file: $f"
        hits=1
        continue
        ;;
    esac
    # A standalone 12-digit number; digits glued to letters (0x... addresses, ids) do not count.
    if grep -nP '(?<![0-9A-Za-z])[0-9]{12}(?![0-9A-Za-z])' "$f" | head -3 | sed "s|^|$f: 12-digit number: |" | grep .; then
        hits=1
    fi
    if [[ -n $acct ]] && grep -q "$acct" "$f"; then
        echo "$f: contains the current AWS account number"
        hits=1
    fi
    [[ $f == .gitignore || $f == tools/check-secrets.sh ]] && continue
    if grep -nE 'AKIA[0-9A-Z]{16}|ASIA[0-9A-Z]{16}|aws_secret|SecretAccessKey|uploads/' "$f" | head -3 | sed "s|^|$f: |" | grep .; then
        hits=1
    fi
done <<<"$files"
if ((hits)); then
    echo "check-secrets: FAIL"
    exit 1
fi
echo "check-secrets: OK ($(wc -l <<<"$files") files)"
