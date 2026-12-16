# corliss-ops

The control node for the Z-Space AI Cluster (ZAI) — both the
infrastructure-as-code that builds a cluster and the control app that operates
it. A local-first shared AI infrastructure deployment at Z-Space, a coworking
space in Vancouver, BC.

The goal of this repo is full reproducibility: flash Proxmox onto any
compatible host, run the bootstrap script, and the full stack rebuilds
itself from this repo.

## How it works

1. Flash Proxmox onto the target host.

2. SSH in as root, install git, clone this repo onto the host, and run the
   bootstrap from that clone with `host-config`, the host's own front end. Base
   Proxmox has no git, so installing it is the one manual step. The bootstrap
   creates CT 100, the Ansible control node, fixes its locale, installs Ansible
   + this repo, and mints a Proxmox API token for Ansible (stored in an
   encrypted vault on the control node). See
   [ADR-0008](docs/decisions/0008-host-scripts-from-host-clone.md) and
   [ADR-0015](docs/decisions/0015-host-config.md).

   ```bash
   apt-get update; apt-get install -y git   # 401s from the enterprise repo are expected; the bootstrap disables it
   git clone https://github.com/Shared-Computer-Network/corliss-ops.git /root/corliss-ops
   /root/corliss-ops/bin/host-config nonint bootstrap
   ```

   to override the CT ID (default 100), pass it as an argument:

   ```bash
   /root/corliss-ops/bin/host-config nonint bootstrap 199
   ```

   The script prints a **vault password** on its last line. Back it up
   off-box — it's also stored on the control node at `/root/.vault_pass`.

3. Enter the control node, configure CT 100 itself, verify the API token, and
   record this cluster's identity: the public base domain and the membership
   registry.

   ```bash
   pct enter 100
   scn-config    # the menu; its first two entries, in order:
                 #   1 Control Node Setup  site.yml, then verify-proxmox.yml
                 #   2 Cluster Settings    the domain and the membership registry
   ```

   - **Control Node Setup** runs `site.yml` (configure CT 100) and then
     `verify-proxmox.yml` (confirm the API token authenticates), stopping if
     the first fails. Scripted: `scn-config nonint setup`.
   - **Cluster Settings** lists four values with what is recorded for each:
     - **Proxmox host name**: `bootstrap-host.sh` already recorded it from the
       host's `hostname`. Change it only to correct it, for example after
       renaming the host.
     - **Domain**: required before provisioning the proxy. Its Caddy routes
       are built from `cluster_domain`, and every service's public URL
       (`chat.`, `api.`, `view.`, …) derives from it, so setting it once moves
       them all together. Scripted: `scn-config nonint set-domain example.com`.
     - **Registry service DID**: the account whose repo holds the public admin
       roster. Provisioning succeeds without it and nobody is an admin, so it
       is the one to check when admin links don't appear. Scripted:
       `scn-config nonint set-registry service_did did:plc:…`.
     - **Registry client key**: the registry's public HappyView client key.
       Reads work without it, but admins can't approve, change tiers or
       revoke on `/manage/` until it is set. Scripted:
       `scn-config nonint set-registry client_key hvc_…`.
       [corliss](docs/roles/corliss.md) reads both registry values.
     - **scn-chat admin key**: set after scn-chat is up and an admin has
       minted a key holding `admin` in its Admin > API keys. It runs scn-chat's
       cron, which is how revoked members lose access. Scripted:
       `scn-config nonint set-scn-chat-key` (key on stdin).

   The first four are stored in git-ignored runtime state
   ([`inventory/local.yml`](docs/README.md#cluster-settings)), which is what
   keeps the committed tree free of this cluster's identity. The scn-chat key
   holds admin, so it goes in `/root/.zai-secrets` instead.

   Two settings further down the menu matter before you provision:

   - **Set SMTP**: the outbound mail relay. It is a secret, so it is kept out
     of that file. Set it before provisioning the PDS, or the PDS runs with
     mail off. See [Outbound email](docs/roles/pds.md#outbound-email-smtp).
     Its **Alert recipient** is where the monitoring hub emails its alerts;
     see [Using the system monitor](docs/monitoring.md#alerts).
   - **Set TLS**: how the proxy gets its certificate. Skip it and the cluster
     is its own edge (`acme`: Caddy obtains and renews Let's Encrypt certs, so
     public `:80` and `:443` must reach the proxy CT). Choose `none` to stand
     the proxy up HTTP-only before DNS exists or behind another edge.
     Scripted: `scn-config nonint set-tls <mode>`. See
     [TLS modes](docs/roles/proxy.md#tls-modes).

4. Build the service containers in two passes: **assign** every service its
   container ID, then **provision** them.

   ```bash
   scn-config    # Container Assignment: accept the defaults (or untick and renumber), then Assign
   ```

   Assigning only records numbers in git-ignored runtime state; nothing is
   created. Assign every service before provisioning any, because services
   reference each other's addresses (the proxy skips the route of any service
   that has no CTID yet, so a service assigned later needs a proxy re-run). The defaults follow the tier convention: **100–109 core
   infra, 110–119 platform, 120–129 applications** (see
   [Networking](docs/README.md#networking)).

   An assignment is **set once**. The menu will not change one, because
   renumbering does not move a provisioned container. The scripted equivalent of
   accepting the defaults is `scn-config nonint assign-ctid-defaults`; see
   [Service CTID assignment](docs/README.md#service-ctid-assignment).

   Then provision. `scn-config`'s **Provision Containers** entry runs the
   commands below for the services you tick, in this order, stopping at the
   first failure. By hand:

   ```bash
   cd /opt/corliss-ops/ansible
   # provision each — create over the API, configure over SSH.
   #    object store first: it's the restic backend the backup job writes to.
   #    postgres before happyview/litellm/scn-notes/corliss —
   #    each of those roles creates its own role + database on the postgres CT.
   ansible-playbook provision.yml --limit object-store
   ansible-playbook provision.yml --limit postgres
   ansible-playbook provision.yml --limit redis
   ansible-playbook provision.yml --limit proxy
   ansible-playbook provision.yml --limit happyview
   ansible-playbook provision.yml --limit litellm
   ansible-playbook provision.yml --limit scn-notes # ~15-30 min: builds
                                                  #   from source on a cold CT
   ansible-playbook provision.yml --limit pds        # ~15-30 min: builds
                                                  #   from source on a cold CT
   ansible-playbook provision.yml --limit corliss
   ansible-playbook provision.yml --limit beszel     # the monitoring hub
   ansible-playbook monitor-agent.yml   # then every agent: services provisioned
                                        #   before the hub skipped theirs
   ```

   `scn-config`'s **Monitoring Agents** entry is that last line. The Proxmox
   host and the inference nodes get their agents separately; see
   [Using the system monitor](docs/monitoring.md#adding-a-machine).

   (`scn-config`, `zai-backup`, … are operator commands in the repo's
   [`bin/`](bin/), on `PATH` on the control node. They run in place from git, so
   a `git pull` updates them.)

5. Turn on backups. The control node backs up the unreproducible runtime state
   to the object store on a daily timer. The backup is one command, `zai-backup`:

   ```bash
   ansible-playbook backup.yml          # install the daily timer + run once now
   zai-backup                           # run a backup by hand (what the timer fires)
   zai-backup snapshots                 # list snapshots (any restic subcommand works)
   zai-backup check                     # verify repository integrity
   ```

   Each run captures the control-node state (Tier 1) and a cluster-wide
   `pg_dumpall` from the postgres CT (Tier 2). See
   [Backups](docs/README.md#backups).

6. Register the inference nodes with `node-config`: machines with GPUs that CT
   100 reaches over SSH, bare metal or a VM with passed-through cards. Prepare
   prints a block to paste on the node (an `ansible` user with sudo and CT
   100's key); Register records the node's config in the git-ignored runtime
   inventory and its facts; Health Check compares what the node shows against
   that config. NVIDIA nodes are then configured with `inference.yml`. A node
   that is a VM on this Proxmox host also gets Configure a VM: it records the
   VMID and sets the VM up (today the QEMU guest agent and the shared model drive). It never restarts the
   VM; when the VM needs a full shutdown and start from Proxmox it says so, and
   running it again afterwards is the check. See
   [docs](docs/README.md#inference-nodes).

   ```bash
   node-config nonint print-node-prep             # paste the output on the node
   node-config nonint register q02b 192.168.6.82 nvidia 4
   node-config nonint health q02b
   ansible-playbook inference.yml --limit q02b
   node-config nonint configure-vm q02b 202       # a VM node: its VMID on this host
   ```

7. Give a person admin access. Admins have an account on the Proxmox host
   and on the inference nodes, never inside containers (CT 100 is reached from
   the host with `sudo pct enter 100`). The account has no password: they log
   in with their SSH key, and sudo is approved by the same key through their
   forwarded agent (with Secretive, a Touch ID tap). On the host, as root, once
   per host, then once per person:

   ```bash
   host-config nonint init                 # keep a second root session open first
   host-config nonint add jsayles < key.pub    # shows the key's fingerprint;
                                           #   then publishes the admins to CT 100
   sudo host-config nonint test            # from the admin's own session: sudo by key, live
   ```

   Then in CT 100, give them the inference nodes:

   ```bash
   node-config nonint apply-admins         # every node, or name some
   ```

   Step by step, including removing someone: the
   [operator's guide](docs/operators.md). Reference: [Admin access](docs/README.md#admin-access).

8. Keep the Debian packages current on the containers (the service CTs and
   CT 100 itself) and the inference nodes. Check first, then apply. The summaries give one line per
   machine. They name any package a role pins (Caddy, a node's GPU stack) when
   the archive has moved past the pin, and any node waiting on a reboot into a
   newer kernel.

   ```bash
   ansible-playbook apt-upgrade.yml                           # report only
   ansible-playbook apt-upgrade.yml -e upgrade_action=apply   # upgrade, then report
   ansible-playbook apt-upgrade.yml -e upgrade_action=apply --limit postgres   # one CT at a time
   ansible-playbook apt-upgrade.yml -e upgrade_action=apply --limit orca       # one node
   ```

   Apply refuses a node where the upgrade would move a pinned package. It never
   reboots: reboot a node by hand, only when its line says the drivers are built
   for the new kernel, then start its models again. The Proxmox host is updated
   by hand.

## Networking

The bootstrap creates an isolated internal bridge `vmbr1` (`10.1.1.0/24`, no
uplink) and makes the host its NAT gateway (`10.1.1.1`), so service containers
can reach the internet for package installs without being exposed on the LAN.

- The control node (CT 100) sits at `10.1.1.100` on `vmbr1` only and reaches
  every service at its static internal IP. It has no LAN NIC; reach it with
  `pct enter` from the host.
- proxy (Caddy) is the only LAN-facing container: dual-homed on `vmbr0` (DHCP)
  for inbound traffic and `vmbr1` (`10.1.1.110`) to reach upstreams.
- The remaining services live on `vmbr1` only and route out through the host.

## Secrets

See [SECURITY.md](SECURITY.md) for the full trust model (why the vault
password lives on the same box as the vault, and the upgrade path for
stricter deployments).

The Proxmox API token lives in `ansible/group_vars/all/vault.yml`, encrypted
with Ansible Vault and git-ignored (it's host-specific and never committed).
Ansible decrypts it automatically via `/root/.vault_pass`. To view or edit:

```bash
ansible-vault edit group_vars/all/vault.yml
```

## Documentation

Full reference docs live in [`docs/`](docs/README.md) — the bootstrap process,
architecture, networking, and a note for every role. Day-to-day operation (the
three commands, adding and removing admins) is in the
[operator's guide](docs/operators.md).

## Principles

- No Docker on LXC service containers — all services run natively under
  systemd
- Inference nodes run llama-server only, nothing else
- The LiteLLM gateway owns all routing and policy
- This repo is the control node: the single source of truth for the cluster's
  infrastructure and its operating control app

## Structure

- `ansible/`
  - the playbooks, listed in the [Playbooks table](docs/README.md#playbooks)
  - `inventory/` — committed blueprint (`hosts.yml`) + git-ignored runtime roster (`local.yml`)
  - `group_vars/all/` — shared vars (`main.yml`) and the encrypted `vault.yml`
  - `roles/`: one per service, each with a note in [`docs/roles/`](docs/roles/)
- `bin/`: the operator commands, each refusing to run on the wrong machine:
  `host-config` on the Proxmox host (bootstrap, admin access, its monitoring
  agent); `scn-config`, `node-config`, `zai-backup`, `zai-autodeploy` and
  `zai-litellm-key` on CT 100
- `ansible/files/`: scripts host-config runs on the host (`bootstrap-host.sh`,
  `install-monitor-agent.sh`, which CT 100 also wraps for inference nodes)

No application source lives here. The control app (ATProto-handle login, OIDC
for Open WebUI) is [Shared-Computer-Network/corliss-web](https://github.com/Shared-Computer-Network/corliss-web);
the `corliss` role clones it onto its CT at a release tag, `latest` by default
in [`defaults/main.yml`](ansible/roles/corliss/defaults/main.yml), which the
autodeploy timer follows. See
[ADR-0006](docs/decisions/0006-corliss-standalone-apex.md).

## Contributing

Work in feature branches. Nothing merges to `main` without review.
