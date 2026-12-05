# Moving the site from Vercel to Oracle Cloud

The site runs on one Oracle Cloud "Always Free" virtual machine: the app in a Docker
container, and Caddy in front of it for HTTPS (`deploy/compose.yml`, `deploy/Caddyfile`).
The accounts database stays where it is (Neon Postgres); only the app moves. Vercel keeps
serving the old address until the last step, so nothing breaks while this is set up.

What changes for the people who use the site is in step 9.

## 1. An Oracle Cloud account

Sign up at cloud.oracle.com. A card is asked for to check who you are; the Always Free
resources cost nothing.

The **home region** cannot be changed later, and the free Ampere (ARM) machines are only
in the home region. Pick it by the database, not by the visitors: every request asks Neon
several times, so the app should sit next to it. Neon's region is in its console (project >
Settings) and in the database's host name (`…eu-central-1.aws.neon.tech` = Frankfurt). For
Frankfurt take Germany Central (Frankfurt); if it has no free ARM machine, Amsterdam or
Zurich are about 10 ms away. Oracle has no region in Central Asia, and traffic from
Kazakhstan mostly reaches Europe through Russia anyway.

## 2. The machine

Compute > Instances > Create instance:

- **Image:** Canonical Ubuntu 24.04.
- **Shape:** Ampere > `VM.Standard.A1.Flex`, 2 OCPU and 12 GB memory (the free allowance is
  4 OCPU and 24 GB in all, so half is left for something else).
- **Networking:** the default new network, with "Assign a public IPv4 address" on.
- **SSH keys:** paste your public key (`~/.ssh/id_ed25519.pub`).

"Out of capacity" means no free ARM machine is left in that availability domain right now:
pick another availability domain, or try again later.

Oracle may take back an Always Free machine that stays nearly idle for a week. Upgrading the
account to Pay As You Go stops that; the free resources stay free.

Then, so that the address never changes: Networking > IP management > Reserved public IPs,
reserve one and put it on the machine's network interface in place of the ephemeral one.

## 3. Open ports 80 and 443 in the cloud's firewall

Networking > Virtual cloud networks > the machine's network > its subnet > Default Security
List > Add ingress rules, source `0.0.0.0/0`:

| Protocol | Destination port | For |
| --- | --- | --- |
| TCP | 80 | HTTP, and Caddy getting its certificate |
| TCP | 443 | HTTPS |
| UDP | 443 | HTTP/3 |

The machine's own firewall is opened by `deploy/setup.sh` (step 4).

## 4. Set the machine up

```sh
ssh ubuntu@<the machine's address>
curl -fsSL https://raw.githubusercontent.com/rsuvbe/sdu_campus_assistant/main/deploy/setup.sh | bash
exit        # and log in again, so the docker group applies
```

It installs Docker, opens ports 80 and 443 on the machine, and clones the repository to
`/srv/sdu-campus-assistant`, with `deploy/.env` copied from `deploy/env.example`.

## 5. An address

Caddy needs a name to get an HTTPS certificate. Point the name's DNS **A record** at the
machine's address. With no domain of your own, a free name works too (DuckDNS, for one).

## 6. The settings, and the first start

On the machine, fill `/srv/sdu-campus-assistant/deploy/.env`. The values are the Vercel
project's: Settings > Environment Variables, Production. `SITE_ADDRESS` is the name from
step 5, and `CAMPUS_PUBLIC_URL` is `https://` plus that name.

```sh
cd /srv/sdu-campus-assistant
nano deploy/.env
docker compose -f deploy/compose.yml up -d --build
curl -s https://<the name>/api/health
```

`docker compose -f deploy/compose.yml logs -f` shows what the app and Caddy are doing.

## 7. Deploy on every push to main

`.github/workflows/deploy-oracle.yml` deploys main once the tests on that commit have
passed. It does nothing until these are set. On your laptop:

```sh
ssh-keygen -t ed25519 -f ~/.ssh/sdu_deploy -N "" -C "github deploy"
ssh-copy-id -i ~/.ssh/sdu_deploy.pub ubuntu@<the machine's address>
ssh-keyscan <the machine's address>         # the ORACLE_KNOWN_HOSTS value
```

Then in the repository on GitHub, Settings > Secrets and variables > Actions:

| Kind | Name | Value |
| --- | --- | --- |
| Secret | `ORACLE_SSH_KEY` | the contents of `~/.ssh/sdu_deploy` (the private key) |
| Secret | `ORACLE_KNOWN_HOSTS` | the output of `ssh-keyscan` |
| Variable | `ORACLE_HOST` | the machine's address |
| Variable | `ORACLE_USER` | `ubuntu` |
| Variable | `SITE_URL` | `https://<the name>` |

Actions > deploy-oracle > Run workflow deploys by hand, to check it.

## 8. Check the new address

Sign in, search, take a route, open the timetable, /admin as an administrator; run
`python3 tools/measure.py --base https://<the name>`.

## 9. Switch over

- **Sign-in:** a session belongs to its address, so everyone signs in once on the new one.
- **E-mail links** (confirmation, password reset, the developer's report link) use
  `CAMPUS_PUBLIC_URL`, so they lead to the new address from the first start.
- **Calendar subscriptions** made before the switch point at the Vercel address. Keep the
  Vercel site up and send it on to the new address with a redirect in `vercel.json`
  (below), or those calendars stop updating.

```json
{
  "redirects": [
    { "source": "/(.*)", "destination": "https://<the name>/$1", "permanent": true }
  ]
}
```

- **Vercel's own deploys:** once the redirect is live, Vercel needs no new deploys; it can
  stay connected to the repository or be disconnected (Vercel project > Settings > Git).
- **Never delete the Vercel project or its Neon integration.** The Neon database was created
  through Vercel's integration and is managed from there: removing either deletes the
  database, with every account, report and timetable. To leave Vercel entirely, first move
  the database to a Neon account of its own (Neon > Settings > Transfer project, or a dump
  and restore).

## Going back

Vercel keeps working until step 9. If the new server has trouble before then, nothing needs
undoing; after it, remove the redirect from `vercel.json` and push.
