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

You also need, from the 0.3b runbook: a DuckDNS account and subdomain (D-137), a Cloudflare R2 bucket
and keys, and two healthchecks.io check URLs.

## 1. Bootstrap stack (once)

Creates the GitHub trust (OIDC), the `finance-api` image repository, the **server's own
role** (read `/finance/prod/*`, pull images, Session Manager), and three narrowly scoped
roles: app deploys, infrastructure change sets, and the role CloudFormation itself uses.
The server's role lives here, in the stack only you deploy, so a change to the server
template can never change who may use that role or what it may do.

CloudFormation can't create IAM roles with the session credentials from `aws login`
("The security token included in the request is invalid"). So the stack runs under its own
role, `finance-bootstrap-deployer`, which you create once by hand (D-138). Its trust and
permissions are in [`deploy/aws/bootstrap-deployer/`](../../deploy/aws/bootstrap-deployer/):
only CloudFormation may use it, and it can manage only this stack's resources.

```bash
# Once: the role CloudFormation uses for the bootstrap stack (D-138).
ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
aws iam create-role --role-name finance-bootstrap-deployer \
  --description "Used only by CloudFormation to manage the finance-bootstrap stack (D-138)" \
  --assume-role-policy-document file://deploy/aws/bootstrap-deployer/trust-policy.json
policy=$(mktemp)   # the AWS CLI can't read a policy from a pipe, so use a file
sed "s/ACCOUNT_ID/$ACCOUNT_ID/g" deploy/aws/bootstrap-deployer/permissions-policy.json > "$policy"
aws iam put-role-policy --role-name finance-bootstrap-deployer \
  --policy-name manage-bootstrap-resources --policy-document "file://$policy"
rm -f "$policy"
DEPLOYER_ROLE=$(aws iam get-role --role-name finance-bootstrap-deployer --query Role.Arn --output text)

aws cloudformation deploy --stack-name finance-bootstrap --role-arn "$DEPLOYER_ROLE" \
  --template-file deploy/aws/bootstrap.yaml --capabilities CAPABILITY_NAMED_IAM
aws cloudformation update-termination-protection --stack-name finance-bootstrap \
  --enable-termination-protection
aws cloudformation describe-stacks --stack-name finance-bootstrap \
  --query 'Stacks[0].Outputs' --output table
```

**Later changes to the bootstrap stack** go through a change set, so you see the effect
before applying it. Keep every parameter's current value (in zsh, write each one out:
zsh doesn't split a variable into words):

```bash
aws cloudformation create-change-set --stack-name finance-bootstrap --change-set-name <name> \
  --template-body file://deploy/aws/bootstrap.yaml --role-arn "$DEPLOYER_ROLE" \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameters ParameterKey=ServerStackName,UsePreviousValue=true \
               ParameterKey=CreateOidcProvider,UsePreviousValue=true \
               ParameterKey=GitHubSubjectPrefix,UsePreviousValue=true
aws cloudformation wait change-set-create-complete --stack-name finance-bootstrap --change-set-name <name>
aws cloudformation describe-change-set --stack-name finance-bootstrap --change-set-name <name> \
  --query 'Changes[].ResourceChange.[Action,LogicalResourceId,Replacement]' --output table
# Apply only if it shows what you expect:
aws cloudformation execute-change-set --stack-name finance-bootstrap --change-set-name <name>
```

If the account already has a GitHub OIDC provider, add
`--parameter-overrides CreateOidcProvider=false`.

Only `main` of one repository may assume the deploy roles. GitHub identifies it by its
immutable OIDC subject, which includes numeric owner and repository ids (the template's
default is this repository's). For a fork or a different repository, make sure the
immutable subject is on (it may be off by default), then look up the prefix and pass
`GitHubSubjectPrefix=<sub_claim_prefix>`:

```bash
gh api -X PUT repos/<owner>/<repo>/actions/oidc/customization/sub \
  -F use_default=true -F use_immutable_subject=true
gh api repos/<owner>/<repo>/actions/oidc/customization/sub --jq .sub_claim_prefix
```

Don't turn the immutable subject off later: GitHub's tokens would then carry
`repo:<owner>/<repo>:...`, which neither deploy role accepts.

## 2. Secrets (before the server starts)

Each command stores one value as `/finance/prod/<name>` (SecureString). Typed values are
hidden; generated ones are never shown.

```bash
# Generated here, never shown:
for n in postgres_password app_migrate_password app_rw_password master_kek blind_index_key restic_password; do
  deploy/scripts/put-secret.sh --generate "$n"
done
# Copied from Bitwarden / provider dashboards (you type or paste them):
for n in domain duckdns_token r2_access_key_id r2_secret_access_key r2_bucket_url \
         healthchecks_backup_url healthchecks_heartbeat_url healthchecks_restore_url \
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

aws cloudformation deploy --stack-name finance --template-file deploy/aws/stack.yaml \
  --role-arn "$EXEC_ROLE" --capabilities CAPABILITY_NAMED_IAM --tags Project=finance \
  --parameter-overrides ImageId="$AMI_ID" VpcId="$VPC_ID" AvailabilityZone=us-east-2a
aws cloudformation update-termination-protection --stack-name finance --enable-termination-protection
# Only once the stack is CREATE_COMPLETE: protect the instance itself from termination.
# (Not set in the template, so a failed first boot can still roll back cleanly.)
INSTANCE=$(aws cloudformation describe-stacks --stack-name finance \
  --query "Stacks[0].Outputs[?OutputKey=='InstanceId'].OutputValue" --output text)
aws ec2 modify-instance-attribute --instance-id "$INSTANCE" --disable-api-termination
aws cloudformation describe-stacks --stack-name finance --query 'Stacks[0].Outputs' --output table
```

The server installs Docker, mounts the data volume at `/srv/finance`, turns on automatic
security updates and clones this repository to `/opt/finance` (log:
`/var/log/finance-bootstrap.log`). The stack only reports success once that first boot has
finished and signalled; if any step fails, the stack fails and rolls back instead of
leaving a half-built server.

## 4. Point the name at the server

On duckdns.org, set your subdomain's IP to the stack's `PublicIp` output (the Elastic IP,
which doesn't change). The 0.3b scripts can keep it updated with `duckdns_token`. Caddy then
gets a free Let's Encrypt certificate over port 80, so the site is served over HTTPS.

## 5. GitHub repository settings

The repo is public, so its workflow logs are too. GitHub prints each step's inputs, so the
three role ARNs (which contain the account id) are stored as **secrets**, shown as `***` in
logs. They grant nothing by themselves. Everything else is a plain variable.

```bash
gh secret set AWS_APP_DEPLOY_ROLE_ARN --body "<AppDeployRoleArn output>"
gh secret set AWS_INFRA_DEPLOY_ROLE_ARN --body "<InfraDeployRoleArn output>"
gh secret set AWS_CFN_EXEC_ROLE_ARN --body "$EXEC_ROLE"
gh variable set AWS_REGION --body us-east-2
gh variable set STACK_IMAGE_ID --body "$AMI_ID"
gh variable set STACK_VPC_ID --body "$VPC_ID"
gh variable set STACK_AVAILABILITY_ZONE --body us-east-2a
gh variable set DEPLOY_ENABLED --body true          # turns on Deploy app (needs 0.3b's deploy.sh on main)
gh variable set INFRA_DEPLOY_ENABLED --body true    # turns on the Deploy infrastructure workflow
# Optional: deploy automatically after CI passes on main (otherwise you start each deploy).
# gh variable set AUTO_DEPLOY --body true
```

Only workflows running on `main` of this repository can assume the roles. Both AWS steps
also set `mask-aws-account-id`, which hides the account id in everything logged after them
(for example the ECR image address).

## 6. Connect and deploy

```bash
INSTANCE=$(aws cloudformation describe-stacks --stack-name finance \
  --query "Stacks[0].Outputs[?OutputKey=='InstanceId'].OutputValue" --output text)
aws ssm start-session --target "$INSTANCE"     # a shell on the server; no SSH, no port 22
```

First deploy: GitHub → Actions → **Deploy app** → Run workflow (on `main`).

Later infrastructure changes: **Deploy infrastructure** → Run workflow with `execute`
off to preview the change set, then again with `execute` on.

## Rebuild the server (new OS image)

Security updates are applied in place, so this is rarely needed. Changing `ImageId` or the
zone **replaces** the server, which a plain update can't do while the data volume is
attached and termination protection is on. Instead, rebuild from a snapshot. **First raise
the $40 hard spend limit** in the billing settings (for example to $60) so the new server can
launch, and set it back afterwards (D-139):

```bash
# 1. Take a fresh backup (0.3b's backup script) and note the data volume id.
# 2. Delete the stack: the data volume gets a final snapshot (DeletionPolicy: Snapshot).
aws cloudformation update-termination-protection --stack-name finance --no-enable-termination-protection
aws ec2 modify-instance-attribute --instance-id "$INSTANCE" --no-disable-api-termination
aws cloudformation delete-stack --stack-name finance
aws cloudformation wait stack-delete-complete --stack-name finance
SNAP=$(aws ec2 describe-snapshots --owner-ids self --filters Name=volume-id,Values=<old data volume id> \
  --query 'reverse(sort_by(Snapshots,&StartTime))[0].SnapshotId' --output text)
# 3. Create the stack again (step 3 above) with the new AMI and DataSnapshotId="$SNAP".
# 4. The Elastic IP is new: update the DuckDNS record (step 4).
```

Changing `InstanceType` is different: it's an in-place stop and start, not a rebuild.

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
  is unavailable in this account type until go-live (D-127). The $120 credit covers the
  build period (server mostly stopped, about $5–6/month) and about three months of 24/7.
- **The account must be on the Paid plan** (D-139): the Free plan refuses `t4g.medium`
  ("not eligible for Free Tier"). Upgrade by hand in the console's billing page, which keeps
  the remaining credit. A **$40/month hard spend limit** pauses the project if it's reached.
  Keep "pause idle resources" and "pause top cost drivers" off: they would stop the server.
  Reaching the limit stops it too, so act on the 75% and 90% alerts. **Raise the limit before
  a rebuild** (two servers run for a while, and new launches are blocked about 7 days before
  the forecast reaches the limit), then set it back.
- **The monthly budget alert (D-126) is $35** (raised from $30 on 2026-12-22), just above the
  ~$31 expected, so it only fires if something costs more than planned.
- A final snapshot of the data volume is kept if the stack is deleted ($0.05/GB-month
  of data stored).
- Outbound data transfer: AWS includes 100 GB a month free (from its data-transfer pricing page, not re-checked here), far above our use.

## Tear down (if ever needed)

```bash
aws cloudformation update-termination-protection --stack-name finance --no-enable-termination-protection
aws ec2 modify-instance-attribute --instance-id "$INSTANCE" --no-disable-api-termination
aws cloudformation delete-stack --stack-name finance   # keeps a final snapshot of the data volume
```
