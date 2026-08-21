#!/usr/bin/env bash
# Shared SSH wait, sourced by run_experiment.sh and run_remote_loadgen.sh.
#
# The security group's port-22 rule is pinned to whatever public IP provisioned it, so an ISP
# that rotates the address locks the harness out mid-campaign. Rather than fail, authorise the
# current address once and carry on: it has already cost four sweeps.

SG_NAME="${SG_NAME:-magnet-faaskeeper}"

# Returns 0 only when it actually changed something, so the caller can retry immediately.
authorize_current_ip() {
    local region="$1" my_ip allowed
    my_ip="$(curl -s -m 10 https://checkip.amazonaws.com || true)"
    if [[ -z "$my_ip" ]]; then
        echo "      cannot determine this machine's public IP" >&2
        return 1
    fi
    allowed="$(aws ec2 describe-security-groups --region "$region" \
        --filters "Name=group-name,Values=${SG_NAME}" \
        --query 'SecurityGroups[0].IpPermissions[?FromPort==`22`].IpRanges[].CidrIp' \
        --output text 2>/dev/null || true)"
    if [[ "$allowed" == *"${my_ip}/32"* ]]; then
        echo "      $my_ip is already authorised on ${SG_NAME}; the block is elsewhere" >&2
        return 1
    fi
    echo "      public IP is $my_ip and is not authorised — adding it to ${SG_NAME}"
    if aws ec2 authorize-security-group-ingress --region "$region" \
        --group-name "$SG_NAME" --protocol tcp --port 22 --cidr "${my_ip}/32" >/dev/null 2>&1
    then
        return 0
    fi
    echo "      could not authorise ${my_ip}/32 — add it by hand:" >&2
    echo "        aws ec2 authorize-security-group-ingress --region $region \\" >&2
    echo "            --group-name $SG_NAME --protocol tcp --port 22 --cidr ${my_ip}/32" >&2
    return 1
}

# wait_for_ssh <user> <host> <region> <attempts> <ssh-opt>...
wait_for_ssh() {
    local user="$1" host="$2" region="$3" attempts="$4"
    shift 4
    local repaired=0 i
    for ((i = 1; i <= attempts; i++)); do
        if ssh "$@" -o BatchMode=yes "${user}@${host}" true 2>/dev/null; then
            [[ $i -eq 1 ]] || echo "      SSH ready after $i attempt(s)"
            return 0
        fi
        # Try the repair early rather than after the whole budget: a rotated address is the
        # usual cause, and a booting instance loses nothing by the extra check.
        if [[ $i -eq 2 && $repaired -eq 0 ]]; then
            repaired=1
            if authorize_current_ip "$region"; then
                echo "      retrying immediately"
                continue
            fi
        fi
        echo "      SSH to $host not ready (attempt $i/$attempts), retrying in 10s"
        sleep 10
    done

    echo "Error: cannot reach $host over SSH after $attempts attempts." >&2
    return 1
}
