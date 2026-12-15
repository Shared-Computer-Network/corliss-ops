# Role: `redis`

Installs [Redis](https://redis.io/) **natively** as the cluster's revocation
store for OIDC back-channel logout from [`corliss`](corliss.md).

> **Status: no consumer.** Redis was built for Open WebUI, which has been
> removed. Nothing reads or writes it today; only Corliss's `/systems/` health
> probe reaches it. It is kept, unchanged, pending a separate decision on
> whether to retire the CT. Before pointing a new relying party at it, re-read
> [the trade](#the-trade-a-client-makes) below against that client's own
> failure behaviour.

- **Source:** [`ansible/roles/redis/`](../../ansible/roles/redis/)
- **Applied by:** [`provision.yml`](../../ansible/provision.yml) (configure play, `hosts: redis`, immediately after the postgres play)
- **Target:** the `redis` CT (whatever CTID it was assigned — **core infra, 100–109**), over SSH, internal-only on `vmbr1`

## Purpose

One apt package and one config file. Redis runs under systemd directly — **no
Docker** (per the [prime directive](../../CLAUDE.md)) — from Debian 13's own
repo, so there's no third-party apt key to manage (same reasoning as
[`postgres`](postgres.md) taking PG 17 from the distro rather than PGDG).

**What it is actually for**, because "we added a cache" would be the wrong
story and would invite someone to point other things at it:

A relying party that mints its own session JWT after the OIDC exchange
authenticates from it thereafter, so corliss is **not consulted again** until
that token expires. corliss enforces membership at `/oidc/authorize` (GATE),
which such an RP only reaches when it has no valid session of its own — so
revoking a member would leave them signed in until the RP's token ran out.
corliss POSTs a signed `logout_token` on sign-out and on revocation, and the RP
must then **invalidate the JWT the browser is authenticating with**, which
needs somewhere to write "every token issued for this user before now is dead".
Redis is that place.

So the contents are a handful of TTL'd markers (a few kilobytes, 30-day
expiry). Nothing is derived from anything, and nothing anyone can miss once the
relying party's own tokens have aged out.

### Why core infra (100–109) and not platform

The tier rule in the [main docs](../README.md#ctid-tiers) that separates
platform from applications — *who talks to it* — doesn't settle core vs.
platform, and by itself would put Redis in either. The rule that does settle it
is what core infra **is**: the data foundations, with the dependency arrows
pointing downward. Redis is storage with no logic of its own, consumed by an
app — exactly the shape [`postgres`](postgres.md) and
[`object_store`](object_store.md) have. The platform tier holds services *with*
logic: the edge, the AppView, the gateway.

**One thing "core infra" would otherwise imply and shouldn't here: this CT is
deliberately outside the backup set.** Its data is disposable by design (see
persistence below), so [`backup`](backup.md) has nothing to take from it. That
is a property of the data, not an oversight.

## Tasks

| Task | Module | Why |
| ---- | ------ | --- |
| Install Redis | `apt` | Debian's `redis-server` package. It creates the `redis` user, `/var/lib/redis`, and the `redis-server` unit; the template below replaces the config it ships. |
| Deploy `redis.conf` | `template` (`0640 root:redis`, `no_log`) | Full-file, not a drop-in — see notes. `0640` root:redis because it carries `requirepass`: the daemon must read it and nobody else should. Notifies restart. |
| Ensure started + enabled | `ansible.builtin.service` | Running now + on boot. |
| Flush handlers | `meta: flush_handlers` | Bring the daemon up on the final config *before* proving it works — otherwise the checks below can pass against the still-running old config and report a bind or auth change that never took. Same idiom as [`postgres`](postgres.md). |
| Verify PING on the internal address | `command` → `redis-cli -h {{ ansible_host }}` (`failed_when`), password via `REDISCLI_AUTH` | The listener on the **internal** address is the feature being shipped: a client reaches it from a different CT, so a loopback PING would prove nothing about the thing that has to work. Authenticating proves `requirepass` and the shared group_vars password a client would use agree. The password rides an env var rather than `-a` so it stays out of `ps` on the CT — and so the task needs no `no_log`, which would hide the error in the one run where it matters. |
| Assert `maxmemory-policy` | `command` → `config get` (`failed_when`) | The one setting whose wrong value fails **silently and dangerously** — see below. Asserted against the *running server*, not assumed from the template having rendered. |
| Read the installed package version | `command` → `dpkg-query -W -f='${Version}' {{ redis_package }}` (`changed_when: false`, `check_mode: false`) | Records what apt actually installed rather than a pin, so a Debian point release shows up as drift on `/systems/` without failing a replay. |
| Record the manifest | `include_role: manifest` (`installed version`) | Last task, after the smoke test, so a service that failed it never claims a version. Writes `redis.json` to Garage for Corliss's `/systems/`. Warns and carries on if the write fails. See [`manifest`](manifest.md). |

### Handlers

| Handler | Action |
| ------- | ------ |
| `restart redis` | `service: name=redis-server state=restarted` — bind/port/`requirepass` are none of them re-read on SIGHUP |

## Variables

Defined in [`defaults/main.yml`](../../ansible/roles/redis/defaults/main.yml):

| Variable | Default | Meaning |
| -------- | ------- | ------- |
| `redis_port` | `6379` | Listen port. |
| `redis_bind` | `* -::*` | Wildcard **on purpose** — see [Notes](#notes). Redis's all-interfaces form: all IPv4, IPv6 optional (the `-` prefix), which matters on this IPv4-only CT. |
| `redis_package` / `redis_service` / `redis_config_file` | `redis-server` / `redis-server` / `/etc/redis/redis.conf` | Debian's names, held in variables so the tasks read as intent. |
| `redis_maxmemory` | `64mb` | Two orders of magnitude above what actually lives here — a guard against a runaway, not a capacity plan. |
| `redis_maxmemory_policy` | `noeviction` | **Load-bearing. Do not change to an LRU/TTL policy** — see below. |
| `redis_password` | `{{ redis_auth_password }}` | Wraps the shared group_vars secret, so a client role reads the same value. |

### Two config choices that are load-bearing, not tuning

Both are places where the obvious setting **fails open**, quietly.

**`maxmemory-policy noeviction`.** Every eviction policy silently drops keys
under memory pressure, and the keys here are *revocations* — so `volatile-ttl`
or `allkeys-lru` would mean a full Redis quietly restores a revoked member's
chat access, with nothing anywhere reporting it. `noeviction` makes the write
fail instead: the RP errors on the logout POST, corliss logs a delivery
failure, and the problem is visible. Fail-visible over fail-open. The role
asserts the *running* value rather than trusting the template.

**No persistence (`save ""`, `appendonly no`).** Correct — this is TTL'd state
that nothing can rebuild and nobody needs once the relying party's tokens have
aged out, and it is what keeps the CT free of unreproducible state. But be
clear-eyed about the direction it fails: **a `redis-server` restart resurrects
every revoked member's session**, because the marker that killed their token is
gone. That window is bounded by the RP's own token lifetime and by nothing
else, which is the single sharpest reason a client must keep that short.

### Secret (auto-generated — no manual step)

`redis_auth_password` is generated on first run by the `password` lookup in
[`group_vars/all/main.yml`](../../ansible/group_vars/all/main.yml) and persisted
under `/root/.zai-secrets` on CT 100 (same posture as the litellm/garage/restic
secrets, **not** the vault). Because the lookup runs on the control node, this
role's `requirepass` and any client role's `REDIS_URL` resolve to the identical
value, and both stay stable across rebuilds. Hex, so it needs no
percent-encoding inside a URL.

## Dependencies

**None of its own** — one apt package and one config file, no database, no other
CT. Its position after [`postgres`](postgres.md) in `provision.yml` groups the
two data stores; it isn't an ordering requirement.

Nothing depends on it today. [`corliss`](corliss.md) probes it for `/systems/`
(`corliss_redis_url`) and never otherwise talks to Redis: the RP, not corliss,
is what writes revocation markers.

## The trade a client makes

Learned on Open WebUI (0.11–0.12), and the thing to check against any future
client before pointing it here: **once an RP depends on Redis for revocation,
an unreachable Redis either takes the RP down or quietly turns revocation
off**, depending on how that RP handles the error. Open WebUI accepted tokens
when the revocation read failed (members stayed signed in and nobody could be
revoked) and failed chat replies outright, because it also kept its task
registry here. Its client timeouts were unset upstream, so a CT that was down
hung every request for the OS TCP timeout (~130 s) until zai-ops set them to
2 s.

The trade was accepted then because both CTs share one Proxmox host and one
`vmbr1` bridge, so there is no network between them to partition, and
co-locating Redis inside the client CT would break the one-service-per-CT
convention. A new client should get the same failure analysis, written in its
own role doc, before it gets a `REDIS_URL`.

## Verify

**`redis-cli` is on the redis CT, not on CT 100.** It arrives with the
`redis-server` package, and CT 100 is the control node — nothing installs redis
tooling there. So these run *on the CT*, reading the password out of the config
file beside them, which also keeps it off the wire and out of CT 100's shell
history:

```bash
ssh root@10.1.1.<ctid>
export REDISCLI_AUTH=$(awk '/^requirepass/{print $2}' /etc/redis/redis.conf)

systemctl is-active redis-server
redis-cli ping                              # PONG
redis-cli config get maxmemory-policy
# → noeviction. Anything else is a silent fail-open; see above.

# What clients have written. Empty db0 is expected while nothing consumes it.
redis-cli info keyspace
```

With a client configured, the end-to-end check is the only one that proves the
point of the role: with a test member signed in to that client, revoke them in
the console and confirm their session ends within seconds. Corliss logs a
delivery failure when its leg breaks:

```bash
ssh root@<corliss-ip> "journalctl -u corliss --since '1 hour ago' | grep -i back-channel"
```

## Notes

- **The config is a full file, not a drop-in, and Debian's defaults are NOT
  inherited.** Redis has no `conf.d` include directory the way Postgres does, so
  the choice was a rendered file or in-place edits to a 2000-line vendor file;
  a rendered file is the one that keeps configuration in git and makes a drifted
  CT impossible (same reasoning as the [`proxy`](proxy.md) role's git-tracked
  Caddyfile). The cost is real: anything the template doesn't say takes
  **Redis's own built-in default**, not the distro's, so add settings there
  rather than assuming Debian's are in force.
- **`bind` is the wildcard, and must stay that way.** Naming the CT's internal
  address literally loses a race with `systemd-networkd` on a cold boot: the
  address doesn't exist yet, and Redis treats a failed bind as **fatal** and
  refuses to start. That's the loud version of the race — it lands in `systemctl
  --failed`, unlike [`postgres`](postgres.md#notes), which hit the identical race
  and merely warned before serving loopback only. Loud is not harmless, though:
  a missing revocation store fails in the direction that *resurrects* revoked
  members' sessions (see the persistence trade above). `* -::*` binds whatever
  exists whenever it exists, deleting the ordering dependency rather than
  sequencing around it with `After=network-online.target`. Use that exact form,
  not a bare `*`: the `-` prefix makes a failed IPv6 bind non-fatal, and this CT
  is IPv4-only. See [Known gotchas](../gotchas.md).
- **`protected-mode yes` is not what's protecting this.** With an explicit
  `bind` and a `requirepass`, protected mode never comes into play — the actual
  boundary is the `vmbr1`-only NAT network with no LAN route, reinforced by the
  password. Same posture as [`postgres`](postgres.md). The wildcard `bind`
  doesn't change that: protected mode only engages when there is *no* password,
  and there is one.
- **Nothing should be pointed at this without re-reading the trade above.**
  It is sized and configured for one job: revocation markers. A client that
  wants it for anything else (task queues, websockets) widens the runtime
  coupling beyond what this role's failure analysis covers.
- For how the CT is assigned a CTID, created and reached, see
  [`provision.yml`](../../ansible/provision.yml) and the
  [main docs](../README.md#service-ctid-assignment).
