# Deploying RepoGraph on Oracle Cloud Always Free (ARM64)

This guide deploys RepoGraph + Caddy (automatic HTTPS) on an Oracle Cloud Always Free **Ampere A1** instance (`VM.Standard.A1.Flex`, e.g., 2 OCPU / 12 GB RAM, Ubuntu 22.04 or 24.04 ARM64).

---

## 1. Open Ports 80 & 443 in Oracle Cloud VCN

1. In the OCI Console, open **Compute → Instances → Your Instance → Virtual Cloud Network → Security Lists → Default Security List**.
2. Add two **Ingress Rules**:
   - **Source CIDR:** `0.0.0.0/0`, **IP Protocol:** `TCP`, **Destination Port Range:** `80`
   - **Source CIDR:** `0.0.0.0/0`, **IP Protocol:** `TCP`, **Destination Port Range:** `443`

---

## 2. Unlock Ubuntu's Host `iptables` Firewall (Critical on OCI)

Oracle's Ubuntu images ship with restrictive `iptables` rules that drop ports `80` and `443` even when VCN rules are open. Run on the VM:

```bash
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 80 -j ACCEPT
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 443 -j ACCEPT
sudo netfilter-persistent save
```

*(If `ufw` is also enabled, run `sudo ufw allow 80/tcp && sudo ufw allow 443/tcp`.)*

---

## 3. Install Docker & Docker Compose Plugin (ARM64)

```bash
sudo apt-get update
sudo apt-get install -y ca-certificates curl git
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker "$USER"
newgrp docker

docker --version
docker compose version
```

---

## 4. Clone, Configure `.env`, and Prewarm Showcase Cache

```bash
git clone https://github.com/<your-org>/repograph.git
cd repograph

cp .env.example .env
# Edit .env and set:
#   REPOGRAPH_DOMAIN=repograph.yourdomain.com   (or <VM_PUBLIC_IP>.nip.io)
#   REPOGRAPH_GITHUB_TOKEN=ghp_...              (optional, increases GitHub API limit to 5000/hr)
nano .env
```

Build the image and prewarm the default showcase repositories (`karpathy/nanoGPT`, `expressjs/express`, `auth0/java-jwt`) into the persistent `repograph_cache` volume before opening traffic:

```bash
docker compose build
docker compose run --rm repograph repograph prewarm
```

---

## 5. Start the Production Stack

```bash
docker compose up -d
docker compose ps
```

Verify health locally and externally:

```bash
docker compose exec repograph python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/api/healthz').read().decode())"
curl -fsS https://"$REPOGRAPH_DOMAIN"/api/healthz
```

Caddy automatically provisions and renews Let's Encrypt TLS certificates and forwards `X-Real-IP` to RepoGraph.

---

## 6. Zero-Downtime Updates

To roll out a new commit:

```bash
git pull --ff-only
docker compose up -d --build
docker compose run --rm repograph repograph prewarm
```
