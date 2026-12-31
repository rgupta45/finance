# C0: Platform foundation

Status: **Approved** (2026-12-19) · **Amended 2026-12-19 by D-080 (per-user data keys) and D-081 (budget per user); 2026-12-20 by D-110 (credits first, 1-year plan at go-live); 2026-12-21 by D-126 (new-experience account in us-east-2, owner and Claude access, $30 budget alert) and D-127 (no 1-year discount in this account type; decide at go-live, Free plan ends Jun 20, 2027), D-129 (plain CloudFormation template, deployed through GitHub OIDC); 2026-12-22 by D-136 (Session Manager, no SSH) and D-137 (DuckDNS instead of deSEC); 2026-12-28 by D-138 (the bootstrap stack runs under its own CloudFormation role) and D-139 (Paid plan early, $40 hard spend limit); 2026-12-31 by D-146 (read-only app_ro account and SSM tunnel for the owner's SQL client)** · Related decisions: D-004, D-007, D-013, D-029, D-035, D-043, D-045, D-069 to D-074

## 1. Purpose
C0 covers where and how everything runs:
- environments, the server and packaging
- networking, secrets and encryption
- security, background jobs and the budget guard
- the watchdog, deployment, upgrades and logs

It provides the shared ground every other component runs on.

## 2. Environments (D-069)
| Environment | Where | Runs on | Purpose |
|---|---|---|---|
| **Development** | Owner's Mac | **Colima** (MIT), with the normal `docker` / `docker compose` commands. Docker Desktop is not used because it is not open source | Building and testing. During development, missed alerts don't matter |
| **Production** | **AWS EC2, us-east-2** (assigned by AWS, D-126) | Docker Engine and Docker Compose (Apache 2.0) on Linux | Live 24/7 operation |

Both use the **same images** and the same `docker compose` file. Both are ARM64: an Apple-silicon Mac and an AWS Graviton server.

## 3. Production server (D-069)
- **EC2 `t4g.medium`:** 2 vCPU, **4 GB RAM**, ARM (Graviton), in **us-east-2** (assigned by the new AWS sign-up, D-126; about 10–15 ms from us-east-1, so no material difference for the exchanges and data APIs).
- **A 1-year commitment** (savings plan or reserved instance). Estimated cost: about $14–18/month for compute, plus about $2–3 for disk and about $4 for the public IPv4 address, so **about $20–24/month in total**. To be confirmed at sign-up (Q15).
- **Disk:** gp3, about 30 GB, **encrypted** with AWS disk encryption.
- **Resize** if C7 adopts Ghostfolio (D-066), which needs about +1 GB.
- AWS's starting credits for new accounts (reportedly up to $200) may cover the first months (Q15).

## 4. Services (one `docker compose` file)
| Service | Purpose |
|---|---|
| `postgres` (+ Apache AGE) | All data (C2), the graph, and the job queue |
| `worker-*` | Python workers: stream ingestion, pollers, signals, risk, alerting, chat webhook |
| `scheduler` | Periodic jobs (Procrastinate) |
| `ntfy` | Push notifications (C6) |
| `caddy` | HTTPS gateway, with automatic free TLS certificates |
| `firefly` | Firefly III for C8 (D-065), in its own database inside the same Postgres |

## 5. Network
- **Web address (D-074, D-137):** a **free DuckDNS subdomain** (e.g. `myfinance.duckdns.org`), at **$0**. deSEC was the first choice but stopped new dedyn.io sign-ups. **Caddy** handles HTTPS (free Let's Encrypt certificates, renewed automatically) and routes traffic to the app's webhooks, ntfy and Firefly III.
- **Later upgrade:** our own domain on **AWS Route 53** (about $1.70/month). Switching means updating Caddy, the WhatsApp webhook and the voice-service webhook.
- **Risk:** the free subdomain service comes with no guarantees. An outage would affect incoming messages, such as button presses and trade replies, but not outgoing alerts.
- **AWS firewall (security group):** open only for HTTPS (443, plus 80 for the redirect and certificate checks). **No SSH**: the owner connects through AWS Session Manager with their AWS login and MFA (D-136).
- **Network:** the account's default VPC. No private subnet or NAT gateway, which would cost about $32/month for no gain with one server (D-136).
- **Postgres and internal services are never exposed to the internet.**

## 6. Secrets (D-071)
- **The app's secrets** (Claude, WhatsApp, X, Alpaca, voice service and email credentials, and the database encryption key) live in **AWS Systems Manager Parameter Store**, standard tier, as `SecureString` values. This is **free**; decryption calls cost very little.
- **The server reads them through an EC2 instance role.** No AWS keys are stored on the server.
- **Recovery keys go in the owner's free password manager** (e.g. Bitwarden, KeePassXC or Proton Pass):
  - the AWS account login and its multi-factor recovery codes
  - the restic backup password and the Cloudflare R2 keys
  - **a copy of the database encryption key**

  Backups live outside AWS (D-029), so restoring them must not depend on the AWS account.
- Secrets are never committed to git.

## 7. Encryption (D-072)
| Layer | How |
|---|---|
| **Sensitive data in the database** (holdings, transactions, loan details) | **AES-256-GCM, applied by the app** before saving (Python `cryptography`, Apache/BSD). The key comes from Parameter Store and is **never stored in the database** |
| Server disk | AWS disk encryption |
| Backups | restic: AES-256 with authentication, before upload to R2 (D-029) |
| Network traffic | HTTPS (TLS) through Caddy |

## 8. Security (D-073)
- **AWS account:**
  - multi-factor login
  - the root user is not used day to day; a separate admin user is used instead
  - billing alerts on
- **Server:**
  - no SSH and no key pair; shell access through Session Manager only (D-136)
  - instance metadata: IMDSv2 only, unreachable from containers
  - automatic security updates
  - containers run as non-root where supported
- **Webhooks:** every incoming WhatsApp and voice-service webhook is checked for its signature, and only the owner's phone number is accepted (D-063).

## 9. Jobs, schedules and the budget guard (D-073)
- **Procrastinate** (MIT) provides the job queue and the periodic schedules inside Postgres (D-004). No extra broker is needed.
- **One budget checkpoint:** every paid call (Claude, X, WhatsApp, voice) goes through one wrapper. It records the cost, blocks calls once a cap is reached, and sends the 80% alerts (D-043, D-070).

## 10. Watchdog (D-073)
- **healthchecks.io** (open-source code, hosted free tier): the server checks in every minute.
- If it goes silent, the owner gets an email and a push notification.
- This covers "the whole server is down", which the server can't report about itself.

## 11. Deployment and upgrades (D-073)
- The code is in a public GitHub repo, so nothing secret is ever committed. **GitHub Actions runs the tests on every change**, using its free minutes.
- Deploys: GitHub Actions builds the image, pushes it to ECR and runs the server's deploy script through SSM Run Command (D-129, D-136). Started by hand unless automatic deploys are switched on.
- **Deployment is one command:** pull the new images and restart the services. The owner decides when.
- **Before upgrading Postgres or AGE,** the latest backup is restored to a test copy and checked. This closes C2's R1.
- Postgres and AGE versions are pinned together.

## 12. Logs and time (D-073)
- Structured logs, kept **30 days**. Errors that need the owner become System alerts (C6).
- **UTC everywhere internally.** Market time zones (ET for quiet time, IST for NSE) are applied only where needed.

## 13. Technology choices
| Need | Choice | License / type |
|---|---|---|
| Containers on the Mac | Colima | MIT |
| Containers on the server | Docker Engine, Docker Compose | Apache 2.0 |
| HTTPS gateway | Caddy | Apache 2.0 |
| Web address | DuckDNS free subdomain (duckdns.org), D-137 | Free hosted service |
| Job queue and schedules | Procrastinate | MIT |
| App-level encryption | Python `cryptography` | Apache 2.0 / BSD |
| Backups | restic | BSD |
| Watchdog | healthchecks.io | BSD (code); hosted free tier |
| Server, disk, secrets | AWS EC2, EBS, SSM Parameter Store | Paid service; Parameter Store standard tier is free |

## 14. Risks and open questions
| # | Item | Mitigation / next step | Owner |
|---|---|---|---|
| R17 | Losing access to the AWS account | Multi-factor login, recovery codes in the password manager, backups and keys kept outside AWS | C0 |
| R18 | A component without an ARM64 image | Check every image when building. All current components publish ARM64 images or can be built for it | C0 |
| R19 | Running out of memory on 4 GB | Memory alerts; resize the server (no code change, D-045) | C0 |
| Q15 | Confirm AWS prices, which 1-year plan type, and the starting credits for new accounts | Check at sign-up | Owner |

## 15. Decisions made
D-069 to D-074. See [decisions.md](decisions.md).
