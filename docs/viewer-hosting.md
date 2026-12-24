# Read a citation from another computer

Bookmark `https://reader.example.org/viewer/` and sign in with a dedicated
viewer key. By default the viewer serves one citation selected on the server.
You can also [enable search](#enable-search-and-navigation). It needs
no MCP installation, provider account or client token.

| Starting point | Setup |
| --- | --- |
| A laptop, no VPS or domain | Run [the local demo](configuration.md#open-a-citation-in-your-browser) on that laptop. |
| A Linux VPS with no website, HTTPS server or certificate | [Start with Docker Compose](#fresh-vps). |
| A site already serving HTTPS with nginx | [Add the viewer to nginx](#existing-nginx-site). |

## Fresh VPS

You need a Linux VPS with Git, [Docker Engine](https://docs.docker.com/engine/install/)
and the Compose v2 plugin (2.24.4 or newer). Check with `docker compose version`.
Run these commands as a user who can use Docker on the VPS.

1. Choose a hostname you control. Replace `reader.example.org` throughout.
   In your DNS provider's dashboard, point an A record to the server's public
   IPv4 address. Only add AAAA if the same server is reachable over IPv6.
2. Allow inbound TCP **80 and 443** in the VPS provider's firewall and on the
   host. They must be free. The stack starts its own web server on these ports.
   If another site already uses them, use the existing proxy instructions below.
3. From a fresh checkout, put just the hostname in `.env`, without a protocol,
   port, path or quotes. The file contains no credentials.

```sh
git clone https://github.com/pcristin/second-brain-mcp.git
cd second-brain-mcp/deploy/viewer
printf 'VIEWER_HOST=reader.example.org\n' > .env
docker compose up -d --wait
docker compose ps
```

The stack starts a disposable Moon Garden wiki. It mounts no personal vault.
[Caddy](https://caddyserver.com/docs/automatic-https) obtains and renews the
certificate, and redirects HTTP to HTTPS. The first certificate can take a
little time. The reader runs without a network interface and communicates
with Caddy through a private Unix socket. Only the proxy publishes ports.

### First sign-in

In a **private terminal** on the server, display the generated key once.

```sh
docker compose exec viewer python /app/start.py key
```

Go to `https://reader.example.org/viewer/` in your browser. Check the hostname
and certificate before entering the key. Never bypass a certificate warning.
Save the key in your password manager. Keep it out of links, screenshots,
chat, logs and shell arguments. Bookmark the page.

You should see **Moon garden markers**. Expand **What was verified?** to
check the source. Open the bookmark in a separate private window and confirm
it asks for a key. The browser needs no proxy settings or tunnels.

### Use your own citation

The hosted mode uses the [same eligibility and digest checks](configuration.md#read-a-wiki-citation-offline)
as the local reader. Use the real wiki path and the SHA-256 from a citation.
For a project scope add `--scope` and the exact scope to the command array.
The server rechecks the digest on each read. A changed or hidden page stays
unavailable until you verify and select a current citation.

Create a private `compose.override.yaml` beside `compose.yaml`. Replace the
three example values below. The source is the absolute path **to the wiki
directory**. The viewer runs as UID and GID 10001 and needs read and directory
traversal permission. Use a dedicated read-only copy or narrow permissions,
without making a private vault world-readable.

```yaml
services:
  viewer:
    command: ["--vault", "/vault", "--open", "wiki/decisions/markers.md", "--sha256", "REPLACE_WITH_64_LOWERCASE_HEX_DIGITS"]
    volumes:
      - type: bind
        source: /absolute/path/to/vault/wiki
        target: /vault/wiki
        read_only: true
        bind:
          create_host_path: false
```

Run `docker compose up -d --wait` after changing the selection. The browser
cannot select other files. Anyone with the key can read the selected page.
Remove the override and run the same command to return to the demo.

### Enable search and navigation

Anyone with the viewer key can browse **every eligible page in the selected
scopes**, including pages added later. Choose a dedicated copy of the wiki
if you want a fixed collection. The browser filters only narrow results.
Linked pages can come from any scope enabled on the server.

For a disposable search demo, use this `compose.override.yaml` with no vault
mount. If you previously added a private mount, remove it from the override.

```yaml
services:
  viewer:
    command: ["--demo", "--browse"]
```

Run `docker compose up -d --wait`, then sign in and [browse folders and dates](configuration.md#search-and-browse-a-wiki).
For your own pages use the read-only volume from [the citation example](#use-your-own-citation)
and replace its command with the following, choosing your exact scope names.

```yaml
    command: ["--vault", "/vault", "--browse", "--scope", "global", "--scope", "garden"]
```

For `--vault`, omitting `--scope` includes only `global`. The disposable
browse demo includes both `global` and `garden` automatically. Apply the change
with `docker compose up -d --wait`. For an upgrade, recreate the proxy as
well with `docker compose up -d --force-recreate --wait` to load the new
Caddyfile. Bookmark `/viewer/` because result links expire with the session.
Return to a single citation by restoring the pinned command and recreating
the viewer. Rotate the key before widening access if you have shared it.

### Manage access

- One session lasts ten minutes. A new sign-in replaces the previous one.
  **Sign out** revokes it immediately. Close tabs with previously displayed
  content, which can remain visible even after the session ends.
- `docker compose restart viewer` ends the session and preserves the key.
- `docker compose down` stops the service. Keep the named volumes. The
  `state` volume holds the viewer key and `certificates` holds private TLS data.
- To replace a lost or exposed key, run the following in a private terminal
  and update your password manager. The restart applies the new key.

```sh
docker compose exec viewer python /app/start.py rotate-key
docker compose restart viewer
docker compose exec viewer python /app/start.py key
```

If the browser cannot connect, check DNS, including stale AAAA records, and
inbound ports. Check `docker compose ps` and `docker compose logs --tail 30 proxy`
locally. If the viewer is unhealthy, verify the hostname, mount permissions,
scope and digest with the local reader. Avoid posting private paths or logs.

## Existing nginx site

This is an alternative to running the Compose stack. Use an HTTPS origin
you control and trust. Other applications on the same origin share its
browser security boundary. Prefer a dedicated hostname when possible.

The example targets Linux with systemd, Python 3.12, nginx workers in group
`www-data` and an existing certificate. From a trusted checkout, install a
read-only copy of the application and create a separate, random viewer key.
Start anywhere inside the Second Brain checkout. The first command switches
to the repository root, including when you are in `deploy/viewer`. These
first-install commands assume the target paths are unused.

```sh
cd "$(git rev-parse --show-toplevel)"
sudo install -d -m 0755 /opt/second-brain-viewer/current
git archive HEAD scripts second_brain_mcp | sudo tar -x -C /opt/second-brain-viewer/current
sudo install -d -m 0700 /etc/second-brain-viewer
sudo sh -c 'set -C; umask 077; openssl rand -hex 32 > /etc/second-brain-viewer/viewer.key'
sudo install -m 0644 deploy/second-brain-viewer.service /etc/systemd/system/
sudo install -m 0644 deploy/nginx/wiki-viewer.inc /etc/nginx/snippets/
sudoedit /etc/systemd/system/second-brain-viewer.service
```

Set `--https-origin` to the exact origin such as `https://reader.example.org`
without a path. Adjust the group if needed. The service uses a temporary
demo wiki and a private runtime directory. For an existing citation replace
`--demo` with `--vault`, `--open`, `--sha256` and optionally `--scope`.
To [enable browsing](#enable-search-and-navigation), use `--demo --browse` or
`--vault /var/lib/viewer-vault --browse --scope garden` in `ExecStart` and
keep the HTTPS, socket and key options. On upgrades, install the updated
nginx snippet as well as the new application files, run
`sudo systemctl daemon-reload`, restart the viewer and validate and reload
nginx as below.
The unit hides home directories and `/srv`. This includes the default
`~/.local/share/second-brain` vault. For a vault there, either use the
[Compose read-only mount](#use-your-own-citation) or prepare a dedicated
copy of the intended wiki at `/var/lib/viewer-vault/wiki` and set
`--vault /var/lib/viewer-vault`. Keep the same relative path and exact file
bytes. Give a dedicated read-only group directory traversal and file read
access to that copy, then add `SupplementaryGroups=` with that group's name
to the unit's `[Service]` section. Keep the proxy group out of the vault.
The viewer verifies the copy. Refresh it and check the new digest when the
original changes.

Add this once inside nginx's `http` block.

```nginx
limit_req_zone $binary_remote_addr zone=second_brain_viewer:1m rate=5r/s;
```

Add the following inside the matching **TLS** server block. Keep other
routes unchanged. Preserve the original Host and Origin. The included proxy
sets the HTTPS marker, limits requests and disables request logging.

```nginx
include /etc/nginx/snippets/wiki-viewer.inc;
```

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now second-brain-viewer
sudo nginx -t && sudo systemctl reload nginx
sudo systemctl is-active second-brain-viewer
```

Visit `/viewer/` on the configured HTTPS origin. Read the key in a private
terminal with `sudo cat /etc/second-brain-viewer/viewer.key` and follow
[the same sign-in check](#first-sign-in). To rotate the key, replace the
file with a fresh 32-byte hex value, keep it owner-only and restart
`second-brain-viewer`. To undo the installation, remove the include and rate
zone, validate and reload nginx, then run
`sudo systemctl disable --now second-brain-viewer`.
