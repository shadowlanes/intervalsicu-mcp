# intervals.icu MCP server, self-hosted

A single Docker container that gives Claude (claude.ai web, Desktop, mobile, and
Claude Code) access to **your own** intervals.icu account, on the free plan.

```
Claude ──HTTPS──▶ mcp-auth-proxy ──stdio──▶ intervals-icu-mcp ──HTTPS──▶ intervals.icu API
                  (OAuth 2.1, password       (70 tools: activities, streams,
                   login, Let's Encrypt)      wellness, calendar, gear, ...)
```

- **[mcp-auth-proxy](https://github.com/sigbit/mcp-auth-proxy)** `2.11.1`: the
  container's entrypoint. It's an OAuth 2.1 authorization server (DCR, PKCE S256)
  with a password login page and automatic Let's Encrypt TLS. It runs the MCP
  server below as a child process and serves it at `/mcp`.
- **[intervals-icu-mcp](https://github.com/hhopke/intervals-icu-mcp)** `5.10.0`:
  the MCP server itself, reached over stdio. It talks to intervals.icu with your
  personal API key.

The only outbound connections are to intervals.icu (the API) and Let's Encrypt (the
certificate). There's no user database and no third-party login: single user, one
password.

> **Upstream note:** intervals-icu-mcp was **retired at 5.10.0** (November 2026).
> It gets no further updates, but every tool keeps working. Its server instructions
> ask Claude to mention this to you once, so expect one remark about it in a new
> chat. All its Python dependencies are pinned in `requirements.lock` to the versions
> upstream tested with, so a rebuild stays reproducible.

## Why OAuth

claude.ai connects to MCP servers from Anthropic's cloud, so the server has to be on a
public URL. Without auth, anyone who found the URL could read your training and health
data and call the write and delete tools. The hostname will be found: Let's Encrypt
certificates are published in Certificate Transparency logs, and scanners watch them.
claude.ai custom connectors support OAuth or no auth (static bearer headers are beta-only),
so OAuth it is. In practice you type the password once per client, and Claude stores and
refreshes the token after that.

## What's in the repo

| File | Purpose |
|---|---|
| `Dockerfile` | mcp-auth-proxy base image plus intervals-icu-mcp, both pinned |
| `launcher.py` | Child command: removes the login password from the MCP process's env; optional read-only mode |
| `requirements.lock` | Exact Python dependency set (pip constraints) |
| `docker-compose.yml` | **Production**: ports 80/443, automatic Let's Encrypt TLS |
| `docker-compose.local.yml` | Override for **local testing** on `http://localhost:8080` (no TLS) |
| `docker-compose.behind-proxy.yml` | Override for running **behind an existing reverse proxy** |
| `docker-compose.coolify.yml` | Standalone file for **Coolify** (port 18734, named `/data` volume, healthcheck) |
| `.env.example` | Template for `.env` (secrets; never committed, never in the image) |
| `scripts/stdio_smoke_test.py` | Tests the MCP server over stdio, no proxy |
| `scripts/oauth_e2e_test.py` | Tests the full OAuth flow and an MCP tool call over HTTP(S) |

Secrets stay out of the image: `.dockerignore` is an allowlist (only `launcher.py` and
`requirements.lock` enter the build context), and `.env`, `data/` and `data-local/` are
git-ignored.

## Configuration (`.env`)

```sh
cp .env.example .env && chmod 600 .env
```

| Variable | Required | Meaning |
|---|---|---|
| `EXTERNAL_URL` | yes | Public base URL, no path or trailing slash, e.g. `https://intervals.example.com`. The MCP endpoint is `EXTERNAL_URL/mcp`. An `https://` URL turns on automatic Let's Encrypt for that host. |
| `PASSWORD` | yes* | Login password for the consent page. Generate one with `openssl rand -base64 32`. |
| `PASSWORD_HASH` | yes* | Alternative to `PASSWORD`: a bcrypt hash. See [Hardening](#optional-hardening). |
| `INTERVALS_ICU_API_KEY` | yes | intervals.icu → Settings → Developer Settings → API key |
| `INTERVALS_ICU_ATHLETE_ID` | yes | Your athlete ID, `i123456` format (same page) |
| `INTERVALS_MCP_READ_ONLY` | no | `true`: expose only read tools. Default `false`. |
| `INTERVALS_ICU_DELETE_MODE` | no | Upstream delete gate when not read-only: `safe` (default), `full`, `none` |
| `TRUSTED_PROXIES` | no | Only behind a reverse proxy: its IP or CIDR |

\* Set exactly one of `PASSWORD` or `PASSWORD_HASH`.

### Read-only mode (recommended for production)

intervals-icu-mcp exposes 70 tools: 39 read-only and 31 that create, update or delete
(events, workouts, wellness, gear, sport settings, and so on). Upstream's own
`INTERVALS_ICU_DELETE_MODE` only gates the delete tools. Set

```
INTERVALS_MCP_READ_ONLY=true
```

and `launcher.py` disables every tool that upstream doesn't annotate as
`readOnlyHint: true`. That leaves 39 tools, all `get` / `search` / `download`. Disabled
tools aren't listed and can't be called: a call returns `Unknown tool`. This is enforced
in the server process, so nothing the model sends can get around it. It's off by
default; turn it on with `docker compose up -d` after editing `.env` (no rebuild needed).

The container log confirms it at startup:
`read-only mode: disabled 31 write/delete tools, 39 read tools remain`.

## What the server can see

Garmin data reaches it through intervals.icu, not Garmin Connect: full activities
(streams, laps, intervals, best efforts, power/HR/pace curves, load and
fitness/fatigue/form), plus the wellness fields Garmin sends to intervals.icu
(resting HR, HRV, sleep, SpO2, VO2max, weight, ...). Garmin-only metrics (Body Battery,
Training Readiness, Training Status) are not available.

---

## Local testing (plain HTTP, `localhost:8080`)

```sh
cp .env.example .env && chmod 600 .env     # fill in your real key, athlete ID, password
docker compose -f docker-compose.yml -f docker-compose.local.yml up -d --build
```

The local override sets `EXTERNAL_URL=http://localhost:8080`, `NO_AUTO_TLS=true` and
`LISTEN=:8080`, publishes only `127.0.0.1:8080`, and keeps its OAuth state in
`./data-local` (separate from production's `./data`). `EXTERNAL_URL` from `.env` is
overridden, so the same `.env` works for both.

**1. Tools over stdio (no proxy, no OAuth):**

```sh
python3 scripts/stdio_smoke_test.py                       # tools/list with dummy credentials
python3 scripts/stdio_smoke_test.py --env-file .env \
    --call icu_get_recent_activities --args '{"limit": 3}'  # a real read with your key
python3 scripts/stdio_smoke_test.py --read-only --list    # the read-only tool set
```

**2. OAuth metadata by hand:**

```sh
curl -i http://localhost:8080/mcp                     # 401, WWW-Authenticate: Bearer resource_metadata="..."
curl http://localhost:8080/.well-known/oauth-protected-resource/mcp   # "resource":"http://localhost:8080/mcp"
curl http://localhost:8080/.well-known/oauth-authorization-server     # registration_endpoint, "S256"
```

(The unsuffixed `/.well-known/oauth-protected-resource` reports `resource` as the
site root. Clients use the URL from the `WWW-Authenticate` header, which is the
`/mcp`-suffixed one.)

**3. The full flow, scripted.** This runs DCR, then PKCE login with your password from
`.env`, consent, the token and refresh grants, then MCP `initialize`, `tools/list` and
one tool call over HTTP, and finally checks that a bogus token gets 401:

```sh
python3 scripts/oauth_e2e_test.py --url http://localhost:8080/mcp --env-file .env \
    --call icu_get_recent_activities --args '{"limit": 3}'
```

**4. With Claude Code:**

```sh
claude mcp add --transport http intervals-local http://localhost:8080/mcp
```

Then in a Claude Code session run `/mcp`, select `intervals-local`, and choose
**Authenticate**. A browser opens on the login page: enter the password, then
**Authorize**. Then ask, for example, "list my last 3 activities". Remove it afterwards
with `claude mcp remove intervals-local`.

Stop the local stack: `docker compose -f docker-compose.yml -f docker-compose.local.yml down`.

---

## Production on Hetzner (automatic TLS)

1. **DNS:** create an `A` record (and `AAAA` if the server has IPv6) such as
   `intervals.example.com` → the server's IP. Wait until it resolves.
2. **Firewall** (Hetzner Cloud Firewall and/or `ufw`): allow inbound TCP **80** and
   **443** from anywhere, plus SSH for yourself.
   - Port 80 must stay open: Let's Encrypt validates through it, and it redirects to HTTPS.
   - Don't restrict 443 to Anthropic's range (`160.79.104.0/21`) unless you accept that
     Claude Code from your own machine also connects to 443 directly, so your IP would
     need to be allowed too.
3. **Install Docker** with the Compose plugin (docs.docker.com/engine/install/debian or ubuntu).
4. **Copy this repo** to the server (`git clone` or `scp`), then:
   ```sh
   cd intervalsicu-mcp
   cp .env.example .env && chmod 600 .env
   nano .env      # EXTERNAL_URL=https://intervals.example.com, PASSWORD, API key, athlete ID,
                  # INTERVALS_MCP_READ_ONLY=true (recommended)
   docker compose up -d --build
   docker compose logs -f     # watch for the certificate being issued on the first request
   ```
   `TLS_ACCEPT_TOS=true` (set in `docker-compose.yml`) accepts the Let's Encrypt terms.
   The certificate is requested on the first HTTPS request and cached in `./data/certs`.
5. **Verify** from your laptop:
   ```sh
   curl -i https://intervals.example.com/mcp      # 401 with WWW-Authenticate resource_metadata
   python3 scripts/oauth_e2e_test.py --url https://intervals.example.com/mcp --env-file .env \
       --call icu_get_athlete_profile
   ```
   (`--password-prompt` instead of `--env-file` if your local `.env` doesn't hold the
   production password, or you use `PASSWORD_HASH`.)

### Variant: behind an existing reverse proxy

If Caddy, Traefik or nginx already terminates TLS on the box:

```sh
docker compose -f docker-compose.yml -f docker-compose.behind-proxy.yml up -d --build
```

This sets `NO_AUTO_TLS=true` and `LISTEN=:8080`, publishes **no** host ports, and
attaches the container to an external Docker network named `edge`. Rename `edge` in
the file to your reverse proxy's network. Then:

- Keep `EXTERNAL_URL=https://intervals.example.com` (the public URL, not the internal one).
- Set `TRUSTED_PROXIES` in `.env` to the reverse proxy's IP/CIDR on that network
  (`docker network inspect edge`).
- Route **every path** on that host to `http://intervals-mcp:8080`, not only `/mcp`. The
  OAuth endpoints (`/.idp/*`, `/.auth/*`) and `/.well-known/*` must be reachable too.
  Disable response buffering for `/mcp` (streaming responses). With Caddy:
  ```
  intervals.example.com {
      reverse_proxy intervals-mcp:8080 {
          flush_interval -1
      }
  }
  ```

### Variant: Coolify

Coolify's proxy (Traefik) owns ports 80/443 and handles the Let's Encrypt certificate,
so use `docker-compose.coolify.yml`. It publishes **no host ports**: the container
serves plain HTTP on the non-standard port **18734** inside Coolify's network. It sets
`NO_AUTO_TLS=true` and `LISTEN=:18734` itself.

1. **+ New → Resource →** your GitHub repo, build pack **Docker Compose**, with
   **Docker Compose location** `/docker-compose.coolify.yml`.
2. **Domain** for the `intervals-mcp` service: `https://intervals.example.com:18734`.
   The `:18734` tells Coolify which container port to route to. The public URL stays
   `https://intervals.example.com`, with no port.
3. **Environment variables** (Coolify lists them from the file; set them in its UI, not in a
   `.env` file). Make every one of them **runtime-only**: untick **Available at Buildtime**.
   Coolify passes build-time variables to the image build as build args, and their values
   then appear in plain text in `docker history` (tested). The image needs none of them to build.

   | Variable | Value |
   |---|---|
   | `EXTERNAL_URL` | `https://intervals.example.com` (required; the public URL, no port, no path) |
   | `PASSWORD` | long random password (or `PASSWORD_HASH`, see the note below) |
   | `INTERVALS_ICU_API_KEY` | your API key (required) |
   | `INTERVALS_ICU_ATHLETE_ID` | `i123456` (required) |
   | `INTERVALS_MCP_READ_ONLY` | defaults to **`true`** in this file; set `false` to allow writes |

4. **Deploy.** The healthcheck (`/healthz` on 18734) turns the service healthy in about 20 s.
   If a required variable is missing, the container exits and its log says which one:
   `config error: required setting(s) not set: ...`. (The compose file can't mark variables
   as required with `${VAR:?}`, because Coolify reads it at build time, when runtime-only
   variables are absent. The container checks at startup instead.)
5. **Verify** from your laptop, then connect claude.ai and Claude Code as described below:
   ```sh
   curl -i https://intervals.example.com/mcp      # 401 with WWW-Authenticate resource_metadata
   python3 scripts/oauth_e2e_test.py --url https://intervals.example.com/mcp --password-prompt \
       --call icu_get_athlete_profile
   ```

`/data` is the named volume `intervals-mcp-data`, which Coolify keeps across redeploys,
so logins survive. (Tested locally: a full down/up kept the same signing key, session
secret and client database.) To revoke every login, delete that volume in Coolify's
**Persistent Storage** tab (or `docker volume rm` it) and redeploy. Coolify handles the
certificate, so nothing else is lost. Updating = **Redeploy** after pulling changes.

Notes:
- To use a different port, change it in three places in the file (`LISTEN`, `expose`,
  the healthcheck) and in the Coolify domain.
- `PASSWORD_HASH` contains `$`. Coolify may expand `$...` in variable values. If it
  offers a "literal" option for the variable, enable it, and run the e2e test above to
  confirm the login works. Plain `PASSWORD` avoids the issue.
- `TRUSTED_PROXIES` is optional (it only affects client IPs in logs): the subnet of
  Coolify's network, from `docker network inspect coolify`.
- Don't deploy the default `docker-compose.yml` on Coolify: it publishes 80/443, which
  clash with Coolify's proxy.

### Connect claude.ai (also covers Desktop and mobile)

claude.ai → **Settings → Connectors → Add custom connector**:

- **Name:** `intervals`. Use no dot in the name: Desktop and mobile fail to load tools
  when the name contains one.
- **URL:** `https://intervals.example.com/mcp`
- **OAuth Client ID / Secret:** leave blank. claude.ai registers itself (DCR).

Click **Connect**. The login page opens: enter the password, then **Authorize**.
Connectors added on claude.ai sync to Claude Desktop and mobile.

> This step can only be tested once the server is live on a public HTTPS domain. The
> local tests cover the same OAuth flow (DCR, PKCE, the claude.ai callback URI is
> accepted at registration, form-urlencoded `/token`), but the claude.ai round trip
> itself is yours to verify after deploying.

### Connect Claude Code

```sh
claude mcp add --transport http --scope user intervals https://intervals.example.com/mcp
```

Then `/mcp` → `intervals` → **Authenticate** in a Claude Code session.

### Operations

- **Logs:** `docker compose logs -f`
- **Updating:** versions are pinned (`MCP_AUTH_PROXY_VERSION` and
  `INTERVALS_ICU_MCP_VERSION` in the `Dockerfile`). To pick up a rebuilt base image for
  the same tag: `docker compose build --pull && docker compose up -d`. To upgrade
  mcp-auth-proxy, check its releases page, bump `MCP_AUTH_PROXY_VERSION` (ghcr has both
  `2.11.1` and `v2.11.1` tags), and run the same command. intervals-icu-mcp is retired,
  so 5.10.0 is final.
- **Revoking every login** (all claude.ai / Claude Code tokens and registered clients):
  ```sh
  docker compose down && sudo rm -rf ./data && docker compose up -d
  ```
  This also deletes the cached TLS certificate, and a new one is requested. Don't do it
  repeatedly: Let's Encrypt allows 5 duplicate certificates per week. To revoke logins
  but keep the certificate, delete only the OAuth state (client registrations and tokens,
  the session secret, and the token-signing key):
  ```sh
  docker compose down && sudo rm -rf ./data/db ./data/secret ./data/private_key.pem && docker compose up -d
  ```
  Changing the password alone doesn't revoke issued tokens.
- **Changing the password:** edit `.env`, then `docker compose up -d`.
- **Back up** `.env` (secrets) and `./data` (tokens and certificate). Nothing else holds state.

## Optional hardening

None of this is enabled by default.

- **`PASSWORD_HASH` instead of `PASSWORD`**, so the plain password isn't stored on the server:
  ```sh
  htpasswd -nbBC 12 "" 'your-password' | tr -d ':\n'     # macOS built in; Debian: apt install apache2-utils
  ```
  Put it in `.env` **in single quotes**, and remove the `PASSWORD` line:
  ```
  PASSWORD_HASH='$2y$12$...'
  ```
  Without the quotes, Compose expands `$...` as variables and silently truncates the
  hash, and login then fails (tested: unquoted the hash arrived as 53 characters instead
  of 60). With `PASSWORD_HASH`, run the e2e script with `--password-prompt`.
  Either way, the launcher strips `PASSWORD`/`PASSWORD_HASH` from the MCP server
  process's environment; only the proxy sees them.
- **Healthcheck** (checks that the proxy answers; `/healthz` is served by mcp-auth-proxy).
  Add to the service in `docker-compose.yml`:
  ```yaml
      healthcheck:
        test: ["CMD", "curl", "-sS", "-o", "/dev/null", "http://127.0.0.1:80/healthz"]
        interval: 60s
        timeout: 5s
        retries: 3
  ```
  Use port `8080` for the local and behind-proxy variants. In auto-TLS mode port 80
  answers with a redirect, which still counts as alive. That's why `-f` isn't used.
- **Non-root user.** The base image runs as root, and the proxy binds 80/443. A possible
  approach (**untested**): add `user: "1000:1000"` and
  `sysctls: { net.ipv4.ip_unprivileged_port_start: 0 }` to the service, and
  `chown -R 1000:1000 ./data` first. Also `HOME` must be writable, or set `HOME=/data`.
- **Read-only mode** (`INTERVALS_MCP_READ_ONLY=true`), see above.
- Keep `.env` at `chmod 600`, and keep the server patched (`unattended-upgrades`).
