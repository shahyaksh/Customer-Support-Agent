#!/usr/bin/env bash
# One-time AWS setup for the CI/CD workflow. Run it once, locally, after `aws login` and `gh auth login`:
#
#   ./infra/aws-bootstrap.sh                          # optional: BUDGET_EMAIL=you@example.com for a cost alert
#
# It reads GOOGLE_API_KEY, DEEPGRAM_API_KEY, NEON_DATABASE_URL and NEON_DATABASE_URL_DIRECT (and GROQ_API_KEY if
# set) from the repo's .env. It never prints the values. Then it creates:
#   • an ECR repository that keeps the 3 newest images
#   • the keys as SecureString parameters under /support-agent/ in Parameter Store (standard tier: free)
#   • one t3.small (2 vCPU, 2 GB) running Amazon Linux 2023, with an Elastic IP and HTTPS on <ip>.sslip.io. Only
#     ports 80 and 443 are open. There is no SSH: administration goes through Systems Manager.
#   • the SSM document support-agent-deploy (infra/aws/deploy-document.yaml): pull an image, run it behind Caddy
#   • GitHub OIDC trust: the workflow's production environment, restricted to main, gets short-lived
#     credentials for a role that can only push to that ECR repo and run that document on that instance.
#     No AWS key is stored anywhere.
#   • the GitHub variables and the secret the workflow reads (with gh)
# Safe to re-run: existing resources are reused, parameters are overwritten and the document gets a new version.
set -euo pipefail

REGION="${AWS_REGION:-us-east-2}"  # Ohio: the same AWS region as the Neon database
NAME=support-agent
INSTANCE_TYPE="${INSTANCE_TYPE:-t3.small}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="${ENV_FILE:-$ROOT/.env}"
REPO_SLUG="${GITHUB_REPOSITORY:-$(gh repo view --json nameWithOwner -q .nameWithOwner)}"
export AWS_REGION="$REGION" AWS_PAGER=""

env_value() { grep -E "^$1=" "$ENV_FILE" 2>/dev/null | head -1 | cut -d= -f2- || true; }
ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
chmod 700 "$TMP"

echo "▶ ECR repository $NAME (keeps the 3 newest images)"
aws ecr describe-repositories --repository-names "$NAME" >/dev/null 2>&1 ||
  aws ecr create-repository --repository-name "$NAME" --image-scanning-configuration scanOnPush=true >/dev/null
aws ecr put-lifecycle-policy --repository-name "$NAME" --lifecycle-policy-text '{"rules": [{"rulePriority": 1,
  "description": "Keep the 3 newest images", "selection": {"tagStatus": "any", "countType": "imageCountMoreThan",
  "countNumber": 3}, "action": {"type": "expire"}}]}' >/dev/null
ECR_URI="$ACCOUNT.dkr.ecr.$REGION.amazonaws.com/$NAME"

echo "▶ Parameter Store /$NAME/* (SecureString, encrypted with the AWS managed key)"
put_param() {  # env name in the app, value
  local name="$1" value="$2"
  [ -n "$value" ] || { echo "  - $name not set in .env, skipped"; return 0; }
  printf %s "$value" > "$TMP/value"
  aws ssm put-parameter --name "/$NAME/$name" --type SecureString --overwrite --value "file://$TMP/value" >/dev/null
  rm -f "$TMP/value"
  echo "  ✓ $name"
}
put_param GOOGLE_API_KEY "$(env_value GOOGLE_API_KEY)"
put_param DEEPGRAM_API_KEY "$(env_value DEEPGRAM_API_KEY)"
put_param DATABASE_URL "$(env_value NEON_DATABASE_URL)"
put_param GROQ_API_KEY "$(env_value GROQ_API_KEY)"

echo "▶ SSM document $NAME-deploy"
if aws ssm describe-document --name "$NAME-deploy" >/dev/null 2>&1; then
  # shellcheck disable=SC2016  # '$LATEST' is the literal version name SSM expects
  if version="$(aws ssm update-document --name "$NAME-deploy" --document-format YAML --document-version '$LATEST' \
       --content "file://$ROOT/infra/aws/deploy-document.yaml" --query DocumentDescription.DocumentVersion \
       --output text 2>"$TMP/err")"; then
    aws ssm update-document-default-version --name "$NAME-deploy" --document-version "$version" >/dev/null
    echo "  ✓ version $version"
  elif grep -q DuplicateDocumentContent "$TMP/err"; then
    echo "  ✓ unchanged"
  else
    cat "$TMP/err" >&2; exit 1
  fi
else
  aws ssm create-document --name "$NAME-deploy" --document-type Command --document-format YAML \
    --content "file://$ROOT/infra/aws/deploy-document.yaml" >/dev/null
fi

echo "▶ Instance role: Systems Manager, ECR pull, /$NAME/* parameters"
cat > "$TMP/ec2-trust.json" <<'JSON'
{"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Principal": {"Service": "ec2.amazonaws.com"},
  "Action": "sts:AssumeRole"}]}
JSON
cat > "$TMP/instance-policy.json" <<JSON
{"Version": "2012-10-17", "Statement": [
  {"Sid": "EcrLogin", "Effect": "Allow", "Action": "ecr:GetAuthorizationToken", "Resource": "*"},
  {"Sid": "EcrPull", "Effect": "Allow",
   "Action": ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:BatchCheckLayerAvailability"],
   "Resource": "arn:aws:ecr:$REGION:$ACCOUNT:repository/$NAME"},
  {"Sid": "ReadAppKeys", "Effect": "Allow", "Action": ["ssm:GetParametersByPath", "ssm:GetParameters"],
   "Resource": ["arn:aws:ssm:$REGION:$ACCOUNT:parameter/$NAME", "arn:aws:ssm:$REGION:$ACCOUNT:parameter/$NAME/*"]}
]}
JSON
aws iam get-role --role-name "$NAME-instance" >/dev/null 2>&1 ||
  aws iam create-role --role-name "$NAME-instance" --assume-role-policy-document "file://$TMP/ec2-trust.json" \
    --description "EC2 instance running the support agent" >/dev/null
aws iam attach-role-policy --role-name "$NAME-instance" \
  --policy-arn arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore
aws iam put-role-policy --role-name "$NAME-instance" --policy-name app \
  --policy-document "file://$TMP/instance-policy.json"
if ! aws iam get-instance-profile --instance-profile-name "$NAME" >/dev/null 2>&1; then
  aws iam create-instance-profile --instance-profile-name "$NAME" >/dev/null
  aws iam add-role-to-instance-profile --instance-profile-name "$NAME" --role-name "$NAME-instance"
  aws iam wait instance-profile-exists --instance-profile-name "$NAME"
  sleep 10  # the new profile takes a few seconds to become usable by EC2
fi

echo "▶ Security group: 80 and 443 from anywhere, nothing else"
VPC="$(aws ec2 describe-vpcs --filters Name=is-default,Values=true --query 'Vpcs[0].VpcId' --output text)"
SG="$(aws ec2 describe-security-groups --filters Name=group-name,Values="$NAME-web" Name=vpc-id,Values="$VPC" \
  --query 'SecurityGroups[0].GroupId' --output text)"
if [ "$SG" = None ]; then
  SG="$(aws ec2 create-security-group --group-name "$NAME-web" --vpc-id "$VPC" \
    --description "Support agent: HTTP (ACME + redirect) and HTTPS" --query GroupId --output text)"
  aws ec2 authorize-security-group-ingress --group-id "$SG" --ip-permissions \
    'IpProtocol=tcp,FromPort=80,ToPort=80,IpRanges=[{CidrIp=0.0.0.0/0}]' \
    'IpProtocol=tcp,FromPort=443,ToPort=443,IpRanges=[{CidrIp=0.0.0.0/0}]' \
    'IpProtocol=udp,FromPort=443,ToPort=443,IpRanges=[{CidrIp=0.0.0.0/0,Description=HTTP/3}]' >/dev/null
fi

echo "▶ Instance ($INSTANCE_TYPE, Amazon Linux 2023, 20 GB gp3, IMDSv2 only)"
INSTANCE="$(aws ec2 describe-instances --filters Name=tag:Name,Values="$NAME" \
  Name=instance-state-name,Values=pending,running,stopping,stopped \
  --query 'Reservations[0].Instances[0].InstanceId' --output text)"
if [ "$INSTANCE" = None ]; then
  INSTANCE="$(aws ec2 run-instances --instance-type "$INSTANCE_TYPE" \
    --image-id resolve:ssm:/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64 \
    --iam-instance-profile Name="$NAME" --security-group-ids "$SG" \
    --block-device-mappings 'DeviceName=/dev/xvda,Ebs={VolumeSize=20,VolumeType=gp3,Encrypted=true,DeleteOnTermination=true}' \
    --metadata-options HttpTokens=required,HttpPutResponseHopLimit=1,HttpEndpoint=enabled \
    --credit-specification CpuCredits=unlimited \
    --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=$NAME}]" \
    "ResourceType=volume,Tags=[{Key=Name,Value=$NAME}]" \
    --query 'Instances[0].InstanceId' --output text)"
  echo "  launched $INSTANCE"
fi
aws ec2 wait instance-running --instance-ids "$INSTANCE"

echo "▶ Elastic IP (a stable address, so the HTTPS hostname never changes)"
ALLOC="$(aws ec2 describe-addresses --filters Name=tag:Name,Values="$NAME" --query 'Addresses[0].AllocationId' \
  --output text)"
if [ "$ALLOC" = None ]; then
  ALLOC="$(aws ec2 allocate-address --domain vpc \
    --tag-specifications "ResourceType=elastic-ip,Tags=[{Key=Name,Value=$NAME}]" --query AllocationId --output text)"
fi
aws ec2 associate-address --allocation-id "$ALLOC" --instance-id "$INSTANCE" --allow-reassociation >/dev/null
IP="$(aws ec2 describe-addresses --allocation-ids "$ALLOC" --query 'Addresses[0].PublicIp' --output text)"
APP_URL="https://${IP//./-}.sslip.io"

echo "▶ Waiting for the instance to register with Systems Manager"
for _ in $(seq 1 60); do
  ping="$(aws ssm describe-instance-information --filters Key=InstanceIds,Values="$INSTANCE" \
    --query 'InstanceInformationList[0].PingStatus' --output text 2>/dev/null || true)"
  [ "$ping" = Online ] && break
  sleep 5
done
[ "$ping" = Online ] || { echo "  $INSTANCE is not online in Systems Manager yet; re-run this script in a minute."; exit 1; }
echo "  ✓ $INSTANCE online"

echo "▶ GitHub OIDC: environment 'production' of $REPO_SLUG (main only) → role $NAME-github-deployer"
OIDC_ARN="arn:aws:iam::$ACCOUNT:oidc-provider/token.actions.githubusercontent.com"
aws iam get-open-id-connect-provider --open-id-connect-provider-arn "$OIDC_ARN" >/dev/null 2>&1 ||
  aws iam create-open-id-connect-provider --url https://token.actions.githubusercontent.com \
    --client-id-list sts.amazonaws.com >/dev/null
# A job that names an environment gets the token subject "<prefix>:environment:<name>". The prefix is
# "repo:<owner>/<repo>", or with GitHub's immutable subjects "repo:<owner>@<owner-id>/<repo>@<repo-id>", which a
# renamed or re-created repo can't reuse. The environment's branch policy (below) lets only main deploy to it.
SUB_PREFIX="$(gh api "repos/$REPO_SLUG/actions/oidc/customization/sub" -q '.sub_claim_prefix // empty' 2>/dev/null || true)"
SUB_PREFIX="${SUB_PREFIX:-repo:$REPO_SLUG}"
cat > "$TMP/github-trust.json" <<JSON
{"Version": "2012-10-17", "Statement": [{"Effect": "Allow",
  "Principal": {"Federated": "$OIDC_ARN"}, "Action": "sts:AssumeRoleWithWebIdentity",
  "Condition": {"StringEquals": {
    "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
    "token.actions.githubusercontent.com:sub": "$SUB_PREFIX:environment:production"}}}]}
JSON
cat > "$TMP/deployer-policy.json" <<JSON
{"Version": "2012-10-17", "Statement": [
  {"Sid": "EcrLogin", "Effect": "Allow", "Action": "ecr:GetAuthorizationToken", "Resource": "*"},
  {"Sid": "EcrPushPull", "Effect": "Allow", "Action": ["ecr:BatchCheckLayerAvailability", "ecr:InitiateLayerUpload",
     "ecr:UploadLayerPart", "ecr:CompleteLayerUpload", "ecr:PutImage", "ecr:BatchGetImage",
     "ecr:GetDownloadUrlForLayer"],
   "Resource": "arn:aws:ecr:$REGION:$ACCOUNT:repository/$NAME"},
  {"Sid": "RunTheDeployDocumentOnTheInstance", "Effect": "Allow", "Action": "ssm:SendCommand",
   "Resource": ["arn:aws:ssm:$REGION:$ACCOUNT:document/$NAME-deploy",
                "arn:aws:ec2:$REGION:$ACCOUNT:instance/$INSTANCE"]},
  {"Sid": "ReadTheResult", "Effect": "Allow", "Action": ["ssm:GetCommandInvocation", "ssm:ListCommandInvocations"],
   "Resource": "*"}
]}
JSON
if aws iam get-role --role-name "$NAME-github-deployer" >/dev/null 2>&1; then
  aws iam update-assume-role-policy --role-name "$NAME-github-deployer" \
    --policy-document "file://$TMP/github-trust.json"
else
  aws iam create-role --role-name "$NAME-github-deployer" --assume-role-policy-document "file://$TMP/github-trust.json" \
    --max-session-duration 3600 --description "GitHub Actions deploys of $REPO_SLUG" >/dev/null
fi
aws iam put-role-policy --role-name "$NAME-github-deployer" --policy-name deploy \
  --policy-document "file://$TMP/deployer-policy.json"
DEPLOY_ROLE_ARN="arn:aws:iam::$ACCOUNT:role/$NAME-github-deployer"

echo "▶ GitHub environment, variables and secret for $REPO_SLUG"
gh api -X PUT "repos/$REPO_SLUG/environments/production" --input - >/dev/null <<'JSON'
{"deployment_branch_policy": {"protected_branches": false, "custom_branch_policies": true}}
JSON
gh api "repos/$REPO_SLUG/environments/production/deployment-branch-policies" -q '.branch_policies[].name' |
  grep -qx main ||
  gh api -X POST "repos/$REPO_SLUG/environments/production/deployment-branch-policies" \
    -f name=main -f type=branch >/dev/null
gh variable set AWS_REGION --body "$REGION"
gh variable set AWS_DEPLOY_ROLE_ARN --body "$DEPLOY_ROLE_ARN"
gh variable set AWS_ECR_REPOSITORY --body "$ECR_URI"
gh variable set AWS_INSTANCE_ID --body "$INSTANCE"
gh variable set APP_URL --body "$APP_URL"
direct="$(env_value NEON_DATABASE_URL_DIRECT)"
if [ -n "$direct" ]; then printf %s "$direct" | gh secret set DATABASE_URL_DIRECT; fi

if [ -n "${BUDGET_EMAIL:-}" ]; then
  echo "▶ Budget: an email at 80% of \$25/month of usage (credits excluded, so the alert tracks what they pay for)"
  cat > "$TMP/budget.json" <<'JSON'
{"BudgetName": "support-agent", "BudgetType": "COST", "TimeUnit": "MONTHLY",
 "BudgetLimit": {"Amount": "25", "Unit": "USD"},
 "CostTypes": {"IncludeCredit": false, "IncludeRefund": false}}
JSON
  cat > "$TMP/notify.json" <<JSON
[{"Notification": {"NotificationType": "ACTUAL", "ComparisonOperator": "GREATER_THAN", "Threshold": 80,
   "ThresholdType": "PERCENTAGE"}, "Subscribers": [{"SubscriptionType": "EMAIL", "Address": "$BUDGET_EMAIL"}]},
 {"Notification": {"NotificationType": "FORECASTED", "ComparisonOperator": "GREATER_THAN", "Threshold": 100,
   "ThresholdType": "PERCENTAGE"}, "Subscribers": [{"SubscriptionType": "EMAIL", "Address": "$BUDGET_EMAIL"}]}]
JSON
  aws budgets describe-budget --account-id "$ACCOUNT" --budget-name support-agent >/dev/null 2>&1 ||
    aws budgets create-budget --account-id "$ACCOUNT" --budget "file://$TMP/budget.json" \
      --notifications-with-subscribers "file://$TMP/notify.json"
fi

cat <<EOF

Done. The app will be served at $APP_URL
Deploy now with:  gh workflow run ci-cd.yml -f reload_corpus=true
(after that, every green push to main deploys). Logs:  aws ssm start-session --target $INSTANCE, then
sudo docker logs -f app   (needs the Session Manager plugin)
EOF
