# Deploying AgentPay Guard on a free VM

One VM runs everything with Docker Compose (`docker-compose.prod.yml`): Caddy (dashboard + HTTPS),
the API (with the payment worker inside), Postgres and Redis. Only Caddy is reachable from the
internet. No real money: the simulated rail is used.

Cost: ₹0 on Oracle Cloud's Always Free tier. Oracle asks for a card to verify identity and doesn't
charge for Always Free resources. Stay on "Always Free eligible" shapes.

## 1. Create the VM (Oracle Cloud, about 15 minutes)
1. Sign up at cloud.oracle.com and pick a home region close to you (e.g. Mumbai or Hyderabad). The
   home region can't be changed later.
2. **Compute → Instances → Create instance.**
   - Image: **Canonical Ubuntu 24.04**.
   - Shape: **Ampere (VM.Standard.A1.Flex)**, 2 OCPU and 12 GB memory is plenty (free up to 4 / 24).
     If it says "out of capacity", retry later or try another availability domain.
   - Networking: keep "Assign a public IPv4 address".
   - SSH keys: upload your public key (or let it generate one and download it).
3. **Open ports 80 and 443** in the cloud firewall: on the instance page, click the subnet →
   Security List → **Add Ingress Rules**: source `0.0.0.0/0`, TCP, destination port `80`; and
   again for `443`. (Port 22 is already open.)

Fallback: Google Cloud e2-micro (Always Free in some US regions). It has only 1 GB of RAM: add 2 GB of
swap before building (`sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap
/swapfile && sudo swapon /swapfile`).

## 2. Install and start (about 10 minutes)
The repo must be **public** first (the clone below doesn't log in), and run `sudo apt install -y make`
so the everyday `make prod-*` commands work.
```bash
ssh ubuntu@<public-ip>
git clone https://github.com/Hatimkutarwadli/agentpay-guard.git && cd agentpay-guard
bash deploy/deploy.sh     # 1st run installs Docker; log out, log back in, run it again
```
The second run:
- writes `.env.prod` with random secrets (readable only by you) and the site name
  `<ip-with-dashes>.sslip.io`. **sslip.io** maps that name to your IP, so you don't need to buy a domain;
- opens 80/443 in the VM's own iptables (Oracle's Ubuntu images block them);
- builds and starts the stack. Caddy gets an HTTPS certificate from Let's Encrypt on its own;
- seeds the demo user, the four demo merchants and the ₹1,000 demo wallet.

Open `https://<ip-with-dashes>.sslip.io` and log in with the admin key:
`grep ADMIN_API_KEY .env.prod`. **Keep it private** (decided 2026-12-11): visitors get the README,
the demo video and the public anchors page (`/#/anchors`), which needs no key.

Optional, for the Policy Compiler and Explainer: add `GEMINI_API_KEY=...` to `.env.prod`, then
`make prod-up` and `docker compose --env-file .env.prod -f docker-compose.prod.yml exec api python -m app.explainer.ingest`.

## 3. Publish daily anchors (optional, about 10 minutes)
The ledger's daily fingerprints must live somewhere the database owner can't rewrite.
1. Create a public GitHub repo, e.g. `agentpay-guard-anchors`.
2. On the VM, give push access to that repo only: `ssh-keygen -t ed25519 -f ~/.ssh/anchors -N ""`,
   then add `~/.ssh/anchors.pub` as a **deploy key with write access** in the repo's settings.
3. Clone it: `GIT_SSH_COMMAND="ssh -i ~/.ssh/anchors" git clone git@github.com:<you>/agentpay-guard-anchors.git ~/anchors-repo`
   and run `git -C ~/anchors-repo config core.sshCommand "ssh -i ~/.ssh/anchors"`.
4. `crontab -e` and add (18:35 UTC = 00:05 in India; it anchors the day that just ended):
   ```
   35 18 * * * cd ~/agentpay-guard && ANCHOR_REPO_DIR=~/anchors-repo bash deploy/anchor-publish.sh >> ~/anchors.log 2>&1
   ```
Anyone can then compare the site's public anchors page with that repo: if a past day's fingerprint
differs, the ledger was rewritten after it was published. The verify command below also checks the
chain against the exported files.

## Everyday commands (on the VM, in the repo folder)
| What | Command |
|---|---|
| Update to the latest code | `git pull && make prod-up` |
| Logs | `make prod-logs` |
| Stop | `make prod-down` (data is kept in Docker volumes) |
| Verify the ledger chain + anchors | `docker compose --env-file .env.prod -f docker-compose.prod.yml exec api python -m app.ledger.cli verify` |
| Back up the database | `docker compose --env-file .env.prod -f docker-compose.prod.yml exec -T postgres pg_dump -U agentpay agentpay > backup.sql` |

If there's no `make`: `sudo apt install make`, or run the `docker compose --env-file .env.prod -f
docker-compose.prod.yml ...` commands from the Makefile directly.

## What was checked before shipping (on the laptop, 2026-12-11)
The same `docker-compose.prod.yml` with `SITE_ADDRESS=:80`: all four containers healthy; only Caddy
publishes ports; the dashboard sends a strict Content-Security-Policy; `/admin` without the key → 401;
the dev clock → 404; the API runs as a non-root user and its image has no dev tools; the
auto-approve browser test passes against it; the Explainer answers with citations; anchor + verify work.
