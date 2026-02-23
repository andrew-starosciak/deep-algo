#!/bin/bash
#
# Setup EventBridge Scheduler to start/stop the IB Options EC2 instance
# on market hours: Mon-Fri 8am-5pm ET
#
# Uses Amazon EventBridge Scheduler (not Lambda) — calls EC2 API directly.
# Handles DST automatically via America/New_York timezone.
# Allocates an Elastic IP so the address stays constant across stop/start.
#
# Usage:
#   ./scripts/setup-ec2-schedule.sh          # Create schedules + Elastic IP
#   ./scripts/setup-ec2-schedule.sh teardown  # Remove everything
#
# Cost savings: ~73% (45hrs/week vs 168hrs/week)
# Elastic IP: free while instance is running, $0.005/hr while stopped (~$3.60/mo)
#

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Load instance state
STATE_FILE="$SCRIPT_DIR/.ib-options.state"
if [[ ! -f "$STATE_FILE" ]]; then
    echo "Error: No EC2 deployment state found at $STATE_FILE"
    exit 1
fi
source "$STATE_FILE"

SCHEDULE_ROLE_NAME="ec2-scheduler-ib-options"
START_SCHEDULE_NAME="ib-options-ec2-start"
STOP_SCHEDULE_NAME="ib-options-ec2-stop"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
DIM='\033[2m'
NC='\033[0m'

info()  { echo -e "${GREEN}[+]${NC} $*"; }
warn()  { echo -e "${YELLOW}[!]${NC} $*"; }
error() { echo -e "${RED}[x]${NC} $*" >&2; }

# Helper to save state back (reuse format from ec2-common.sh)
_save_state() {
    cat > "$STATE_FILE" <<EOF
INSTANCE_ID=$INSTANCE_ID
KEY_NAME=$KEY_NAME
SECURITY_GROUP_ID=$SECURITY_GROUP_ID
PUBLIC_IP=$PUBLIC_IP
ALLOCATION_ID=${ALLOCATION_ID:-}
REGION=$REGION
INSTANCE_MARKET=${INSTANCE_MARKET:-on-demand}
EOF
}

# ─────────────────────────────────────────────────────────────────────────────
# Teardown
# ─────────────────────────────────────────────────────────────────────────────

if [[ "${1:-}" == "teardown" ]]; then
    echo -e "${CYAN}Removing EC2 schedules and Elastic IP...${NC}"

    aws scheduler delete-schedule \
        --name "$START_SCHEDULE_NAME" \
        --region "$REGION" 2>/dev/null && info "Deleted $START_SCHEDULE_NAME" || info "$START_SCHEDULE_NAME not found"

    aws scheduler delete-schedule \
        --name "$STOP_SCHEDULE_NAME" \
        --region "$REGION" 2>/dev/null && info "Deleted $STOP_SCHEDULE_NAME" || info "$STOP_SCHEDULE_NAME not found"

    # Detach policy then delete role
    ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
    POLICY_ARN="arn:aws:iam::${ACCOUNT_ID}:policy/ec2-start-stop-ib-options"
    aws iam detach-role-policy \
        --role-name "$SCHEDULE_ROLE_NAME" \
        --policy-arn "$POLICY_ARN" 2>/dev/null || true
    aws iam delete-policy \
        --policy-arn "$POLICY_ARN" 2>/dev/null || true
    aws iam delete-role \
        --role-name "$SCHEDULE_ROLE_NAME" 2>/dev/null && info "Deleted IAM role" || info "IAM role not found"

    # Release Elastic IP
    if [[ -n "${ALLOCATION_ID:-}" ]]; then
        aws ec2 disassociate-address \
            --allocation-id "$ALLOCATION_ID" \
            --region "$REGION" 2>/dev/null || true
        aws ec2 release-address \
            --allocation-id "$ALLOCATION_ID" \
            --region "$REGION" 2>/dev/null && info "Released Elastic IP ($PUBLIC_IP)" || info "Elastic IP already released"

        # Update state — get current dynamic IP
        ALLOCATION_ID=""
        PUBLIC_IP=$(aws ec2 describe-instances \
            --region "$REGION" \
            --instance-ids "$INSTANCE_ID" \
            --query 'Reservations[0].Instances[0].PublicIpAddress' \
            --output text 2>/dev/null || echo "None")
        _save_state
        if [[ "$PUBLIC_IP" != "None" ]]; then
            info "State updated with dynamic IP: $PUBLIC_IP"
        else
            warn "Instance not running — IP will be assigned on next start"
        fi
    else
        info "No Elastic IP to release."
    fi

    info "Teardown complete."
    exit 0
fi

# ─────────────────────────────────────────────────────────────────────────────
# Setup
# ─────────────────────────────────────────────────────────────────────────────

echo -e "${CYAN}+==================================================================+${NC}"
echo -e "${CYAN}|${NC}        EC2 Market Hours Schedule Setup"
echo -e "${CYAN}+==================================================================+${NC}"
echo ""
echo -e "  ${DIM}Instance:${NC}  $INSTANCE_ID ($PUBLIC_IP)"
echo -e "  ${DIM}Region:${NC}    $REGION"
echo -e "  ${DIM}Schedule:${NC}  Mon-Fri 8:00am - 5:00pm ET"
echo ""

ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)

# ─────────────────────────────────────────────────────────────────────────────
# Step 1: Elastic IP
# ─────────────────────────────────────────────────────────────────────────────

if [[ -n "${ALLOCATION_ID:-}" ]]; then
    info "Elastic IP already allocated ($PUBLIC_IP, $ALLOCATION_ID), reusing."
else
    info "Allocating Elastic IP..."
    ALLOCATION_ID=$(aws ec2 allocate-address \
        --domain vpc \
        --region "$REGION" \
        --query 'AllocationId' \
        --output text)

    EIP=$(aws ec2 describe-addresses \
        --allocation-ids "$ALLOCATION_ID" \
        --region "$REGION" \
        --query 'Addresses[0].PublicIp' \
        --output text)

    info "Allocated Elastic IP: $EIP ($ALLOCATION_ID)"

    info "Associating with instance $INSTANCE_ID..."
    aws ec2 associate-address \
        --instance-id "$INSTANCE_ID" \
        --allocation-id "$ALLOCATION_ID" \
        --region "$REGION" \
        --output text >/dev/null

    PUBLIC_IP="$EIP"
    _save_state
    info "State file updated with Elastic IP: $PUBLIC_IP"
fi

# ─────────────────────────────────────────────────────────────────────────────
# Step 2: IAM role for EventBridge Scheduler
# ─────────────────────────────────────────────────────────────────────────────

info "Creating IAM role..."

TRUST_POLICY=$(cat <<'TRUST'
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Principal": {
        "Service": "scheduler.amazonaws.com"
      },
      "Action": "sts:AssumeRole"
    }
  ]
}
TRUST
)

if aws iam get-role --role-name "$SCHEDULE_ROLE_NAME" &>/dev/null; then
    info "IAM role already exists, reusing."
else
    aws iam create-role \
        --role-name "$SCHEDULE_ROLE_NAME" \
        --assume-role-policy-document "$TRUST_POLICY" \
        --description "EventBridge Scheduler role for IB Options EC2 start/stop" \
        --output text --query 'Role.Arn' >/dev/null
    info "Created IAM role: $SCHEDULE_ROLE_NAME"
fi

# ─────────────────────────────────────────────────────────────────────────────
# Step 3: IAM policy for EC2 start/stop
# ─────────────────────────────────────────────────────────────────────────────

POLICY_DOC=$(cat <<POLICY
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "ec2:StartInstances",
        "ec2:StopInstances"
      ],
      "Resource": "arn:aws:ec2:${REGION}:${ACCOUNT_ID}:instance/${INSTANCE_ID}"
    }
  ]
}
POLICY
)

POLICY_ARN="arn:aws:iam::${ACCOUNT_ID}:policy/ec2-start-stop-ib-options"

if aws iam get-policy --policy-arn "$POLICY_ARN" &>/dev/null; then
    info "IAM policy already exists, reusing."
else
    aws iam create-policy \
        --policy-name "ec2-start-stop-ib-options" \
        --policy-document "$POLICY_DOC" \
        --output text --query 'Policy.Arn' >/dev/null
    info "Created IAM policy."
fi

aws iam attach-role-policy \
    --role-name "$SCHEDULE_ROLE_NAME" \
    --policy-arn "$POLICY_ARN" 2>/dev/null || true

ROLE_ARN="arn:aws:iam::${ACCOUNT_ID}:role/${SCHEDULE_ROLE_NAME}"

# Wait for IAM propagation
info "Waiting for IAM propagation..."
sleep 10

# ─────────────────────────────────────────────────────────────────────────────
# Step 4: Start schedule — Mon-Fri 8am ET
# ─────────────────────────────────────────────────────────────────────────────

info "Creating start schedule (Mon-Fri 8:00am ET)..."

START_TARGET=$(cat <<TARGET
{
  "Arn": "arn:aws:scheduler:::aws-sdk:ec2:startInstances",
  "RoleArn": "${ROLE_ARN}",
  "Input": "{\"InstanceIds\": [\"${INSTANCE_ID}\"]}"
}
TARGET
)

aws scheduler create-schedule \
    --name "$START_SCHEDULE_NAME" \
    --schedule-expression "cron(0 8 ? * MON-FRI *)" \
    --schedule-expression-timezone "America/New_York" \
    --target "$START_TARGET" \
    --flexible-time-window '{"Mode": "OFF"}' \
    --state ENABLED \
    --region "$REGION" \
    --output text --query 'ScheduleArn' 2>/dev/null && info "Start schedule created." || {
        aws scheduler update-schedule \
            --name "$START_SCHEDULE_NAME" \
            --schedule-expression "cron(0 8 ? * MON-FRI *)" \
            --schedule-expression-timezone "America/New_York" \
            --target "$START_TARGET" \
            --flexible-time-window '{"Mode": "OFF"}' \
            --state ENABLED \
            --region "$REGION" >/dev/null
        info "Start schedule updated."
    }

# ─────────────────────────────────────────────────────────────────────────────
# Step 5: Stop schedule — Mon-Fri 5pm ET
# ─────────────────────────────────────────────────────────────────────────────

info "Creating stop schedule (Mon-Fri 5:00pm ET)..."

STOP_TARGET=$(cat <<TARGET
{
  "Arn": "arn:aws:scheduler:::aws-sdk:ec2:stopInstances",
  "RoleArn": "${ROLE_ARN}",
  "Input": "{\"InstanceIds\": [\"${INSTANCE_ID}\"]}"
}
TARGET
)

aws scheduler create-schedule \
    --name "$STOP_SCHEDULE_NAME" \
    --schedule-expression "cron(0 17 ? * MON-FRI *)" \
    --schedule-expression-timezone "America/New_York" \
    --target "$STOP_TARGET" \
    --flexible-time-window '{"Mode": "OFF"}' \
    --state ENABLED \
    --region "$REGION" \
    --output text --query 'ScheduleArn' 2>/dev/null && info "Stop schedule created." || {
        aws scheduler update-schedule \
            --name "$STOP_SCHEDULE_NAME" \
            --schedule-expression "cron(0 17 ? * MON-FRI *)" \
            --schedule-expression-timezone "America/New_York" \
            --target "$STOP_TARGET" \
            --flexible-time-window '{"Mode": "OFF"}' \
            --state ENABLED \
            --region "$REGION" >/dev/null
        info "Stop schedule updated."
    }

# ─────────────────────────────────────────────────────────────────────────────
# Summary
# ─────────────────────────────────────────────────────────────────────────────

echo ""
echo -e "${GREEN}+==================================================================+${NC}"
echo -e "${GREEN}|${NC}        Schedule Active"
echo -e "${GREEN}+==================================================================+${NC}"
echo ""
echo -e "  ${DIM}Elastic IP:${NC}  $PUBLIC_IP (constant across stop/start)"
echo -e "  ${DIM}Start:${NC}       Mon-Fri 8:00am ET  ->  EC2 starts"
echo -e "  ${DIM}Stop:${NC}        Mon-Fri 5:00pm ET  ->  EC2 stops"
echo -e "  ${DIM}Weekends:${NC}    Off (stays stopped)"
echo -e "  ${DIM}Savings:${NC}     ~73% cost reduction"
echo ""
echo -e "  ${DIM}Teardown:${NC}    ./scripts/setup-ec2-schedule.sh teardown"
echo ""
