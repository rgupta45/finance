# Runbook: set up the AWS server (milestone 0.3)

For the owner. Every command here runs **on your Mac, with your own AWS login**
(`finance-owner`). Claude never runs these: its role is read-only and can't read secrets
(D-126). Nothing in this repository deploys anything until you do the steps below.

Templates: [`deploy/aws/bootstrap.yaml`](../../deploy/aws/bootstrap.yaml) (once) and
[`deploy/aws/stack.yaml`](../../deploy/aws/stack.yaml) (the server). Decisions: D-069,
D-071, D-126, D-127, D-129, D-136.

## 0. Before you start

```bash
brew install --cask session-manager-plugin   # lets `aws ssm start-session` open a shell
export AWS_PROFILE=finance-owner AWS_REGION=us-east-2
aws login                                     # if your session has expired
aws sts get-caller-identity --query Arn       # should show AccountFullAccessRole
```

You also need, from the 0.3b runbook: a deSEC account and name, a Cloudflare R2 bucket
and keys, and two healthchecks.io check URLs.

## 1. Bootstrap stack (once)

Creates the GitHub trust (OIDC), the `finance-api` image repository, and three narrowly
scoped roles: one for app deploys, one for infrastructure change sets, and the role
CloudFormation itself uses. Any role the server stack creates must carry the
`finance-server-boundary` permissions boundary, so a template change can never create an
admin role.

```bash
aws cloudformation deploy --stack-name finance-bootstrap \
  --template-file deploy/aws/bootstrap.yaml --capabilities CAPABILITY_NAMED_IAM
aws cloudformation update-termination-protection --stack-name finance-bootstrap \
  --enable-termination-protection
aws cloudformation describe-stacks --stack-name finance-bootstrap \
  --query 'Stacks[0].Outputs' --output table
```

If the account already has a GitHub OIDC provider, add
`--parameter-overrides CreateOidcProvider=false`.

## 2. Secrets (before the server starts)

Each command stores one value as `/finance/prod/<name>` (SecureString). Typed values are
hidden; generated ones are never shown.

```bash
# Generated here, never shown:
for n in postgres_password app_migrate_password app_rw_password master_kek blind_index_key restic_password; do
  deploy/scripts/put-secret.sh --generate "$n"
done
# Copied from Bitwarden / provider dashboards (you type or paste them):
for n in domain desec_token r2_access_key_id r2_secret_access_key r2_bucket_url \
         healthchecks_backup_url healthchecks_heartbeat_url \
         alpaca_key alpaca_secret finnhub_key fred_key x_bearer bluesky_app_password; do
  deploy/scripts/put-secret.sh "$n"
done
# anthropic_api_key comes later (milestone 1a.2).
```

**Copy `master_kek` and `restic_password` into Bitwarden now** (the script prints the
one-time command). Without them, encrypted data and backups can't be recovered.

## 3. Server stack

```bash
VPC_ID=$(aws ec2 describe-vpcs --filters Name=is-default,Values=true --query 'Vpcs[0].VpcId' --output text)
AMI_ID=$(aws ssm get-parameter --name /aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-arm64 \
  --query Parameter.Value --output text)
EXEC_ROLE=$(aws cloudformation describe-stacks --stack-name finance-bootstrap \
  --query "Stacks[0].Outputs[?OutputKey=='StackExecutionRoleArn'].OutputValue" --output text)
BOUNDARY=$(aws cloudformation describe-stacks --stack-name finance-bootstrap \
  --query "Stacks[0].Outputs[?OutputKey=='InstanceBoundaryArn'].OutputValue" --output text)

aws cloudformation deploy --stack-name finance --template-file deploy/aws/stack.yaml \
  --role-arn "$EXEC_ROLE" --capabilities CAPABILITY_NAMED_IAM --tags Project=finance \
  --parameter-overrides ImageId="$AMI_ID" VpcId="$VPC_ID" AvailabilityZone=us-east-2a \
    InstanceBoundaryArn="$BOUNDARY"
aws cloudformation update-termination-protection --stack-name finance --enable-termination-protection
aws cloudformation describe-stacks --stack-name finance --query 'Stacks[0].Outputs' --output table
```

The server installs Docker, mounts the data volume at `/srv/finance`, turns on automatic
security updates and clones this repository to `/opt/finance` (log:
`/var/log/finance-bootstrap.log`).

## 4. Point the name at the server

Set your deSEC name's A record to the stack's `PublicIp` output (the Elastic IP, which
doesn't change). The 0.3b scripts can keep it updated with `desec_token`.

## 5. GitHub repository variables (not secrets)

```bash
gh variable set AWS_REGION --body us-east-2
gh variable set AWS_APP_DEPLOY_ROLE_ARN --body "<AppDeployRoleArn output>"
gh variable set AWS_INFRA_DEPLOY_ROLE_ARN --body "<InfraDeployRoleArn output>"
gh variable set AWS_CFN_EXEC_ROLE_ARN --body "$EXEC_ROLE"
gh variable set STACK_IMAGE_ID --body "$AMI_ID"
gh variable set STACK_VPC_ID --body "$VPC_ID"
gh variable set STACK_AVAILABILITY_ZONE --body us-east-2a
gh variable set STACK_INSTANCE_BOUNDARY_ARN --body "$BOUNDARY"
gh variable set DEPLOY_ENABLED --body true          # turns on the Deploy app workflow
gh variable set INFRA_DEPLOY_ENABLED --body true    # turns on the Deploy infrastructure workflow
# Optional: deploy automatically after CI passes on main (otherwise you start each deploy).
# gh variable set AUTO_DEPLOY --body true
```

These identify roles; they grant nothing by themselves. Only workflows running on `main`
of this repository can assume the roles.

## 6. Connect and deploy

```bash
INSTANCE=$(aws cloudformation describe-stacks --stack-name finance \
  --query "Stacks[0].Outputs[?OutputKey=='InstanceId'].OutputValue" --output text)
aws ssm start-session --target "$INSTANCE"     # a shell on the server; no SSH, no port 22
```

First deploy: GitHub → Actions → **Deploy app** → Run workflow (on `main`).

Later infrastructure changes: **Deploy infrastructure** → Run workflow with `execute`
off to preview the change set, then again with `execute` on.

## Expected monthly cost (on demand, us-east-2)

Prices from the AWS Price List API (`aws pricing get-products`), checked 2026-12-22.

| Item | Price | Per month |
|---|---|---|
| EC2 t4g.medium | $0.0336/hour | $24.53 |
| EBS gp3, 10 GB root + 20 GB data | $0.08/GB-month | $2.40 |
| Public IPv4 address (the Elastic IP) | $0.005/hour | $3.65 |
| ECR image storage, about 1–2 GB | $0.10/GB-month | $0.10–0.20 |
| CloudWatch recovery alarm | $0.10/alarm-month | $0.10 (may fall in the free tier) |
| Session Manager, Parameter Store standard, OIDC, IAM | free | $0 |
| **Total** | | **about $31** |

- This is **above the $20–24 in D-069/D-070**, which assumed the 1-year plan. That plan
  is unavailable in this account type until go-live (D-127). The $100 credit covers about
  three months.
- **The $30 monthly budget alert (D-126) will fire** on the forecast. Either raise it to
  about $35, or accept the alerts until go-live.
- A final snapshot of the data volume is kept if the stack is deleted ($0.05/GB-month
  of data stored).
- Outbound data transfer: AWS includes 100 GB a month free (from its data-transfer pricing page, not re-checked here), far above our use.

## Tear down (if ever needed)

```bash
aws cloudformation update-termination-protection --stack-name finance --no-enable-termination-protection
aws ec2 modify-instance-attribute --instance-id "$INSTANCE" --no-disable-api-termination
aws cloudformation delete-stack --stack-name finance   # keeps a final snapshot of the data volume
```
