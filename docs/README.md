# zai-ops documentation

Infrastructure-as-code for the Z-Space AI Cluster (ZAI). This directory is the
reference manual: how the cluster bootstraps itself, how it's wired, and what
each Ansible role does.

The guiding goal is **full reproducibility** — flash Proxmox onto a host, run
one script, and the stack rebuilds itself from this repo.

## Contents

- [Operator's guide](operators.md): the three commands, and adding or removing an admin
- [Diagrams](diagrams.md) — topology, provision flow, and the member login path
- [Using the system monitor](monitoring.md): the admin's guide to Beszel (dashboard, alerts, adding a machine)
- [Bootstrap process](#bootstrap-process)
- [Architecture](#architecture)
- [Networking](#networking)
- [Generic repo vs runtime data](#generic-repo-vs-runtime-data)
- [Service CTID assignment](#service-ctid-assignment)
- [Inference nodes](#inference-nodes)
- [Playbooks](#playbooks)
- [Roles](#roles)
- [Secrets & trust model](#secrets--trust-model)
- [Backups](#backups)
- [Known gotchas](gotchas.md)

---

## Bootstrap process

> **The whole path, end to end**, is drawn in [Diagrams → Build and provision
> flow](diagrams.md#build-and-provision-flow) — the five phases from bare host to
> steady state, and which orderings are real data dependencies.

The host bootstrap is `host-config nonint bootstrap` (the script it runs is
[`ansible/files/bootstrap-host.sh`](../ansible/files/bootstrap-host.sh)), run as
root on a freshly-flashed Proxmox host from the host's own clone of this repo.
Everything after the control node exists is driven by Ansible from inside it.
Base Proxmox has no git, so installing it is the one manual step (see
[ADR-0008](decisions/0008-host-scripts-from-host-clone.md) and
[The Proxmox host: host-config](#the-proxmox-host-host-config)):

```bash
apt-get update; apt-get install -y git   # 401s from the enterprise repo are expected; step 1 disables it
git clone https://github.com/Shared-Computer-Network/corliss-ops.git /root/corliss-ops
/root/corliss-ops/bin/host-config nonint bootstrap
# override the CT ID (default 100):
# /root/corliss-ops/bin/host-config nonint bootstrap 199
```

What it does, in order (each phase prints a numbered banner):

1. **Configure apt repositories** — disable the enterprise/Ceph repos, add
   `pve-no-subscription`, update.
2. **Upgrade host packages** — `apt-get full-upgrade`.
3. **Suppress the subscription nag** — patch `proxmox-widget-toolkit` so the
   "No valid subscription" popup never fires, and install a dpkg post-invoke
   hook (`/etc/apt/apt.conf.d/00-zai-no-nag`) so the patch is re-applied after
   any upgrade that ships a fresh `proxmoxlib.js`. See [Known gotchas](gotchas.md).
4. **Create the internal network** — adds the `vmbr1` bridge (no uplink) with
   the host at `10.1.1.1`, plus a NAT/masquerade rule so internal-only CTs can
   reach the internet. See [Networking](#networking).
5. **Enable IPv4 forwarding** — persisted in `/etc/sysctl.d/99-zai-forward.conf`.
6. **Prepare the container template** — if no `debian-13-standard` amd64 template
   is on `local`, download the newest one in the `pveam` index. Resolved by
   pattern, not pinned (see [Known gotchas](gotchas.md)).
7. **Create the control node** — CT 100 (`ansible-control`), unprivileged,
   2 cores / 2 GB / 8 GB, `net1` on `vmbr1` at `10.1.1.100` (gw `10.1.1.1`),
   `nesting=1`. If it already exists the create is skipped, and it only gets
   `nesting=1` and a restart if it lacks it.
8. **Keep it on the internal network only** — re-assert the `vmbr1` NIC and its
   gateway, then drop a `net0` LAN NIC if an older bootstrap left one. CT 100
   has no LAN leg; operators reach it with `pct enter` from the host.
9. **Provision the control node** — fix the locale (must happen before Ansible
   can run at all), install `ansible`, `git` and `whiptail`, clone this repo to `/opt/corliss-ops`,
   install the pinned Ansible collections (`community.proxmox >=1.6.0`, so
   `provision.yml` works before `site.yml` — the bundled 1.3.0 can't set the API
   timeout), and put the repo's [`bin/`](#operator-commands) on PATH (so a fresh
   `pct enter` can run `scn-config`/`zai-backup` before `site.yml` has run).
10. **Mint the Proxmox API token + vault** — create the `ansible@pve` user, the
   `ZaiProvision` role, and a token; write the credentials into an encrypted
   Ansible Vault on CT 100. See [Secrets & trust model](#secrets--trust-model).
   The role's privileges are one list in the script, set on every run, so a
   rerun brings an older host's role up to date without minting a new token.
   The list includes `VM.GuestAgent.Audit`, which `node-vm.yml` pings the
   guest agent with, and `Mapping.Audit` and `Mapping.Use`, which it finds
   and attaches the model share with. `VM.GuestAgent.Audit` is a Proxmox VE 9
   name, so bootstrap fails on 8.x.
11. **Record the Proxmox node name** — capture the host's `hostname` into CT 100's
   runtime inventory (`proxmox_node_name`, via `set-node.yml`) so `provision.yml`
   targets the right node. Nothing about the node is committed.

The script prints a **vault password** on its last line — back it up off-box.

After it finishes, continue inside the control node:

```bash
pct enter 100
scn-config                                      # work down the menu:
                                                #   1 Control Node Setup    site.yml, then verify-proxmox.yml
                                                #   2 Cluster Settings      the domain, the membership registry
                                                #   3 Container Assignment  each service its CTID
                                                #   4 Provision Containers  create + configure
cd /opt/corliss-ops/ansible
ansible-playbook provision.yml --limit proxy    # or provision one by hand
```

---

## Architecture

> **Drawn in full** in [Diagrams → Cluster topology](diagrams.md#cluster-topology)
> — every CT by tier, the proxy's public routes, and the service-to-service
> calls that stay on `vmbr1`. The prose below is the same picture in words.

- **CT 100** creates and configures every other container over the Proxmox API
  (create) and SSH (configure). It is the only machine that holds secrets.
- **CT 110 (proxy — Caddy)** is the only LAN-facing service; it reverse-proxies
  the internal services. Its routes are declarative in git ([`proxy`
  role](roles/proxy.md)) — rendered into a `Caddyfile` from `caddy_proxy_hosts`,
  not held in a UI database — so the CT holds nothing that needs backing up. Only
  one public hostname should point at a given proxy at a time (controlled in
  DNS).
- **Every other CT** (postgres, redis, happyview, litellm, scn-notes, pds,
  corliss, scn-chat, beszel) lives only on the internal network and is
  reached through the proxy. [`scn-notes`](roles/scn_notes.md) serves SCN Notes at
  `notes.<domain>` (MCP at `/mcp`, the plugin at `/v1/`) and, until they
  retire, at `sync.<domain>` and `mcp.<domain>`; `/internal/` is left
  unrouted. [`beszel`](roles/beszel.md), the
  monitoring hub at `monitor.<domain>`, has PocketBase's superuser paths and
  first-user endpoint answered 404 at the edge.
- **CT 101** (object-store, Garage) is internal-only too — it's the restic
  backend the [`backup`](#backups) job writes to, not a user-facing service.
- **Inference nodes** are machines with GPUs that CT 100 reaches over SSH (bare
  metal, or a VM with passed-through cards). They run `llama-server` only,
  behind the gateway, and are registered with `node-config`. See
  [Inference nodes](#inference-nodes).

---

## Networking

An isolated internal network keeps everything except the reverse proxy off the
LAN.

| Host                 | LAN (`vmbr0`) | Internal (`vmbr1`, `10.1.1.0/24`) |
| -------------------- | ------------- | --------------------------------- |
| Proxmox host         | physical NIC  | `10.1.1.1` (NAT gateway)          |
| CT 100 control node  | —             | `10.1.1.100` (gw `10.1.1.1`)      |
| CT 101 object-store  | —             | `10.1.1.101` (gw `10.1.1.1`)      |
| CT 102 postgres      | —             | `10.1.1.102` (gw `10.1.1.1`)      |
| CT 110 proxy (Caddy) | DHCP          | `10.1.1.110`                      |
| CT 12X apps          | —             | `10.1.1.12X` (gw `10.1.1.1`)      |

- `vmbr1` has **no uplink** — it's a pure virtual switch. The host masquerades
  internal traffic out via `vmbr0`, so internal-only CTs can still `apt`/`pip`.
- Service CTs get **static** internal IPs, so CT 100 always knows where to SSH
  (no DHCP guessing).
- The proxy CT is **dual-homed** (LAN + internal) — it's the edge; every other
  service is internal-only.

**CTID tiers (a convention, not enforced).** The example numbers follow a tiered
layout so the CTID itself signals where a service sits in the dependency stack —
and the gaps leave room to grow a tier without renumbering:

| Range       | Tier         | Examples                                   |
| ----------- | ------------ | ------------------------------------------ |
| `100`–`109` | Core infra   | control (100), object-store (101), postgres (102), [`redis`](roles/redis.md) (103) |
| `110`–`119` | Platform     | proxy/edge (110), registry (111, the [`happyview`](roles/happyview.md) role), gateway (112), sync relay (113, the [`scn_notes`](roles/scn_notes.md) role), PDS (114, the [`pds`](roles/pds.md) role) |
| `120`–`129` | Applications | [`corliss`](roles/corliss.md) (120), [`scn-chat`](roles/scn_chat.md) (122), [`beszel`](roles/beszel.md) (123), … other user-facing apps |

What separates the last two tiers is **who talks to it**: platform CTs are
consumed by other services, application CTs are consumed by members. `corliss`
is an application despite being the thing that does authentication — it is also
the membership surface and the page a member lands on. `happyview` is the
inverse: no one signs in to it, it is the registry `corliss` reads.

"Consumed by members" means a surface a member **lands on**, not merely a port a
member's device opens a socket to. `litellm` and `scn_notes` are both
platform even though a member's own client connects to each of them directly,
authenticated as that member: neither has a page, neither has a login, and both
are reached *through* an application rather than being one. Reading the rule as
"do member devices talk to it" puts both in the wrong tier.

That rule does **not** separate core from platform, and reaching for it there
puts things in the wrong tier — `postgres` and `redis` are also "consumed by
services, not members", and both are core. What separates *those* two is what
core infra is: the **data foundations**, storage with no logic of its own.
Platform holds services *with* logic — the edge, the AppView, the gateway.

The dependency arrows point **downward** (apps → platform → core), and the line
between core and platform doubles as a trust line: the data foundations stay off
the LAN, while the only internet-facing box (the proxy) sits one tier out.

- The specific numbers above are this cluster's **assigned** layout, not committed
  identity — each is bound with `scn-config` and could differ on another host.
  What's fixed is the `10.1.1.{ctid}` convention and the tier ranges above. See
  [Service CTID assignment](#service-ctid-assignment).

---

## Generic repo vs runtime data

This repo is meant to rebuild *any* cluster, not just this one. The committed
tree holds only generic automation and blueprint constants; **this-cluster facts
live in the git-ignored `ansible/inventory/local.yml` on the control node**. The
inventory is loaded as a directory, so that file merges with the committed
`hosts.yml` automatically.

| Runtime fact | Written by |
| ------------ | ---------- |
| Service CTIDs | `scn-config` ([Service CTID assignment](#service-ctid-assignment)) |
| `cluster_domain` | `scn-config`, [Cluster Settings](#cluster-settings) |
| Membership-registry identity | `scn-config`, [Cluster Settings](#cluster-settings) |
| `proxmox_node_name` | `bootstrap-host.sh` (from the host's `hostname`); corrected in `scn-config`, [Cluster Settings](#cluster-settings) |
| `caddy_tls_mode` | `scn-config`, Set TLS ([Cluster TLS mode](#cluster-tls-mode)) |
| Inference nodes (address, GPU vendor and count, serving config, VMID for a VM node) | `node-config`, Register and Configure a VM ([Inference nodes](#inference-nodes)) |

What stays committed is what every cluster shares: the `10.1.1.0/24` net, the
`10.1.1.{ctid}` addressing convention, and each service's create specs and
*suggested* `default_ctid`.

A control-node rebuild is therefore **repo + restored runtime data**, so
`local.yml` is backed up alongside the vault (see [Backups](#backups)). The
decision is pinned in [ADR-0001](decisions/0001-repo-stays-generic.md).

---

## Service CTID assignment

The blueprint names services generically (`proxy`, `litellm`, …). Which container
ID each one gets is decided per cluster with `scn-config`, on the control node:

```bash
scn-config                                 # the menu
scn-config nonint show-ctid                # service / CTID / default table
scn-config nonint assign-ctid-defaults     # give every unassigned service its default
scn-config nonint assign-ctid proxy 110    # assign one
```

The menu lists the unassigned services, each ticked and pre-filled with its
`default_ctid` from the blueprint. Untick any to leave for later, or change the
numbers before confirming. Nothing is created: the numbers are recorded in
`inventory/local.yml` by [`assign.yml`](#playbooks), which refuses a CTID that
is outside 100–999, in `reserved_ctids`, or already taken.

From then on every playbook resolves the service to `ctid` and a derived
`ansible_host` of `10.1.1.{ctid}`. `provision.yml --limit <service>` creates
exactly that CT, and fails fast if the service was never assigned. The menu's
**Provision Containers** entry runs that for each ticked service, one at a time
in dependency order (core, then platform, then apps), stopping at the first
failure. It asks Proxmox what exists first, marks each service `action: create` or
`action: rebuild`, and refuses a CTID held by a container that isn't that
service's.

**An assignment is set once.** The CTID is the container's VMID and its address,
so changing it after provisioning moves nothing: the next provision creates a
second, empty container, the old one keeps the data, and every other service
still points at the old address. The menu therefore shows assigned services as
locked. To correct a number *before* the service has been provisioned:
`scn-config nonint assign-ctid <service> <ctid> --reassign`. See
[ADR-0010](decisions/0010-scn-config.md).

**`reserved_ctids`** (in [`group_vars/all/main.yml`](../ansible/group_vars/all/main.yml))
lists CTIDs that are never handed out. The default is `[100]`, the control node.
On a **brownfield** host, widen it to every live CTID *before* assigning
anything, so no run can stomp a container the cluster didn't create.

> **Control-node exception.** The `10.1.1.{ctid}` convention is for **service
> containers only**. The control node's internal IP is pinned to `10.1.1.100` by
> `bootstrap-host.sh` regardless of its CTID (which may be 199 on a brownfield box), so
> it carries no `ctid` in the inventory and is never assigned.

### Cluster settings

Five more values are per-cluster data in the same file. `scn-config`'s
**Cluster Settings** entry lists each with what is recorded; scripted:

```bash
scn-config nonint show-proxmox-host
scn-config nonint set-proxmox-host asusnuc
scn-config nonint show-domain
scn-config nonint set-domain zai.cascadia.design
scn-config nonint set-handle-domain example.net     # --no-cluster-domain: only there
scn-config nonint clear-handle-domain               # handles back under the domain
scn-config nonint show-registry
scn-config nonint set-registry service_did did:plc:…
scn-config nonint set-registry client_key hvc_…
```

| Setting | Variable | Playbook | Read by |
| ------- | -------- | -------- | ------- |
| Proxmox host name | `proxmox_node_name` | `set-node.yml` | `provision.yml`, as the `node:` of every API call |
| Domains: cluster domain | `cluster_domain` | `set-domain.yml` | every service's public URLs and the proxy's routes (e.g. `api.{{ cluster_domain }}`) |
| Domains: handle domain | `pds_handle_domain`, `pds_handle_allow_cluster_domain` | `set-handle-domain.yml` | the [pds](roles/pds.md), for the handle domains it issues. Unset follows the cluster domain |
| Registry service DID | `scn_service_did` | `set-registry.yml` | [corliss](roles/corliss.md) and the [pds](roles/pds.md) play, to find the admin roster |
| Registry client key | `registry_client_key` | `set-registry.yml` | corliss's admin writes on `/manage/`. Reads work without it |
| scn-chat admin key | `scn_chat_admin_key` | `set-scn-chat-key.yml` | the [scn-chat](roles/scn_chat.md#cron) cron timer. A secret, so it lives in `/root/.zai-secrets`, not `local.yml`. Unset leaves cron off |

Each playbook validates its value and writes only its own key, so everything
else in `local.yml` survives. Re-recording the current value is a no-op, and an
empty registry value records none.

Changing one changes nothing that is running:

- **Proxmox host name.** `bootstrap-host.sh` records it from the host's `hostname`,
  so this is only ever a correction. A wrong name fails every create with HTTP
  595; see [gotchas](gotchas.md).
- **Domain.** Each service renders its public URLs when it is provisioned, so
  every provisioned service keeps the old addresses until it is provisioned
  again. The menu says so before it saves.
- **Handle domain.** Read by the PDS when it is provisioned, and the menu offers
  to run that. Clearing it puts handles back under the cluster domain.
- **Registry.** Corliss reads both values when it is provisioned, and the menu
  offers to run that. The PDS reads the roster on its own next provision.
- **scn-chat admin key.** Read by scn-chat when it is provisioned, and the menu
  offers to run that. Setting it starts the cron timer; clearing it stops it.

### Cluster TLS mode

How the [`proxy`](roles/proxy.md) edge gets its certificate depends on what sits
in front of it, so it is per-cluster data too, set with `scn-config`'s **Set
TLS** entry, or scripted:

```bash
scn-config nonint show-tls                          # what is recorded, or the default
scn-config nonint set-tls acme ops@example.org      # explicit acme, optional Let's Encrypt contact
scn-config nonint set-tls none                      # external edge in front, or pre-DNS smoke test
```

`acme` is the role default, so a cluster that never sets it is its own edge and
Caddy obtains and renews Let's Encrypt certs. Both are a front end to
[`set-tls.yml`](#playbooks), which accepts only the two modes, and an email only
with `acme`. Switching away from `acme`, or re-running `acme` without an email,
removes a recorded contact. The proxy reads the mode when it is provisioned: the
menu offers to run that once a mode is saved, and a scripted change needs
`ansible-playbook provision.yml --limit proxy`.

---

## Inference nodes

An inference node is any machine with GPUs that CT 100 reaches over SSH: bare
metal on the LAN, or a VM with passed-through cards. corliss-ops treats the two
the same over SSH and builds neither the hardware nor the VM: creating a VM,
PCI passthrough and the host's IOMMU setup sit outside it. A VM on this
cluster's Proxmox host can record its VMID, and then corliss-ops also asserts
that VM's settings (Configure a VM, below). The nodes serve models with
llama.cpp, one `inference@<name>` unit per model (no double duty, the
vault's ADR-001), and are reached for inference by the LiteLLM gateway. The
*baseline embedding* model is **not** on them: it runs as an always-on CPU
`llama-server` in the `litellm` CT (see [`litellm`](roles/litellm.md)), so
embeddings survive any node being down.

Some production nodes (salmon, GX10, picard) are still built by hand. orca
(2× RTX 3090) and owl (GTX 1080 Ti), in heron's CT 100, were built by hand
and are **fully managed since 2026-12-15**: each records its NVIDIA stack
(`current` and `pascal`), and the [`nvidia_cuda`](roles/nvidia_cuda.md) and
[`inference`](roles/inference.md) roles give them a standard base, adopting
what was there (the `inference` user, the `ai` group, `/etc/inference`,
`/srv/ai-models`, the API key) rather than replacing it. **The models are run
by hand**: each `/etc/inference/<name>.sh` is written by a person and names the
build it runs; nothing here writes, starts or restarts one. The apps beside them (SwarmUI on orca, parascribe and kokoro on owl) are not
managed. Run a node's roles one at a time with their tags (`--tags
nvidia_cuda`, then `--tags inference`) and `--check` first; a hand-run
`ansible-playbook inference.yml` still takes `--limit`.

### Version, config, data

A node is recreated from three things, as everything in corliss-ops is
([ADR-0014](decisions/0014-node-config.md)):

- **Version**: the corliss-ops tag CT 100 is on (`ops_version`).
- **Config**: the node's entry in `inventory/local.yml`. `node-config` is the
  only thing that writes it; nothing is edited by hand on CT 100 or the node.
- **Data**: the facts history in `/var/lib/corliss-ops/nodes/` on CT 100,
  backed up with the config by `zai-backup`. Model weights are not backed up;
  they are re-fetched from what the config records.

| Config field | Set by | Meaning |
| ------------ | ------ | ------- |
| node name | node-config, Register | The inventory name; the key for its facts records. |
| `ansible_host` | node-config, Register | Whatever reaches the node: a LAN IP, a DNS name, a Tailscale 100.x. |
| `ansible_user` | enroll (always `ansible`) | The user Prepare creates. |
| `gpu_vendor` | node-config, Register | `nvidia` or `intel`. Puts the node in `nvidia_nodes` or `intel_xpu_nodes`, which decides its driver stack. |
| `xpu_power_limit` | node-config, Power Limit (`set-power-limit`) | Watts per card on an Intel Max node, 150 or more (the lowest `xpu-smi` accepts; the default). Applied by the next `inference.yml` run without a reboot. |
| `gpu_count` | node-config, Register | How many GPUs the node should show; the health check fails a node that shows another number. |
| `vmid` | node-config, Configure a VM (`configure-vm`) | The node's VMID on this cluster's Proxmox host (`proxmox_node_name`); marks it as a VM whose settings `node-vm.yml` owns. Bare-metal nodes have none. |
| `nvidia_stack` | node-config (`set-gpu-stack`) | An NVIDIA node's driver and CUDA toolkit: `current`, or `pascal` for cards CUDA 13 dropped. The stacks and their pinned versions are in `group_vars/nvidia_nodes.yml` ([`nvidia_cuda`](roles/nvidia_cuda.md)). |

Anything a node needs that cannot be written as one of these is a **gap**: it
is named in the role's doc, not handed over as a runbook step. Known gaps
today: Secure Boot must be off in firmware (NVIDIA), the GGUFs are staged by
hand, the models are run by hand (each node's `/etc/inference/*.sh`), and
LiteLLM's routes to the nodes live in its database. Both vendors' driver
stacks are pinned (`gpu_stack_pins`); an NVIDIA toolkit from apt is pinned to
its release, its build floating. llama.cpp builds a pinned release tag. See each role's doc for the rest.

### Operator flow

From inside CT 100, with `node-config` (menu, or `nonint` as below):

```bash
node-config nonint print-node-prep    # paste the output on the new node, as root or a sudo user
node-config nonint register q02b 192.168.6.82 nvidia 4   # record it, check SSH, record facts
node-config nonint health q02b        # record facts again, then check them against the config
node-config nonint show-nodes         # each node's config, its last facts and health
node-config nonint set-gpu-stack q02b current          # NVIDIA: which driver and toolkit
ansible-playbook inference.yml --limit q02b              # NVIDIA: nvidia_cuda + inference
ansible-playbook inference.yml --limit q02b --tags nvidia_cuda --check --diff   # the driver and toolkit alone
ansible-playbook inference.yml --limit q02b --tags inference     # the llama.cpp build, unit and key alone
ansible-playbook inference.yml --limit q02b --tags sudo_by_key   # any node: sudo by SSH key alone
node-config nonint apply-admins --check q02b             # the Proxmox host's admins, key-only SSH
node-config nonint drop-shared q01                       # retire a hand setup's shared sudo key file
node-config nonint set-power-limit q02a 150              # Intel Max: watts per card, before its run
ansible-playbook inference.yml --limit q02a              # Intel Max: intel_xpu (reboots up to twice)
node-config nonint configure-vm q02a 201                 # a VM node: record its VMID, configure the VM
```

**Prepare** prints one block, with CT 100's root public key filled in, that
creates the `ansible` user with NOPASSWD sudo and installs the key. It is
idempotent and works the same on Debian and Ubuntu. **Register** writes the
config through [`enroll-inference-node.yml`](../ansible/enroll-inference-node.yml),
then runs [`node-facts.yml`](../ansible/node-facts.yml) on that node: an
unreachable node shows up in its PLAY RECAP. Registering again updates the
entry in place, and a different vendor moves it. **Remove** drops the entry and
leaves the node and its facts history alone.

**SSH and sudo on a node.** Before any vendor role, every `inference.yml` play
turns off password SSH ([`tasks/sshd_keys_only.yml`](../ansible/tasks/sshd_keys_only.yml), #56)
and sets up sudo by SSH key ([`tasks/sudo_by_key.yml`](../ansible/tasks/sudo_by_key.yml)),
the same mechanism host-config sets up on the Proxmox hosts
([Admin access](#admin-access)): `libpam-ssh-agent-auth`, the sudoers drop-in
that keeps `SSH_AUTH_SOCK` (checked with `visudo`), `/etc/security/sudo_keys.d/`,
and `auth sufficient pam_ssh_agent_auth.so file=/etc/security/sudo_keys.d/%u`
directly above `@include common-auth` in `/etc/pam.d/sudo`, and in `sudo-i`
where it has its own auth stack (Debian 13). The PAM edit goes through the
`pam_agent_auth` filter, which refuses a `pam_ssh_agent_auth` line it did not
write and fails unless nothing else in the file changes. A hand setup with a
shared `/etc/security/sudo_keys` is adopted: its line stays, below the
per-user one, until `node-config nonint drop-shared <node>` retires it (on
the inference nodes, below). Each run backs up what it changes under
`/var/lib/corliss-ops/sudo-by-key/backups/` on the node, puts it back if a
later step fails, and ends by checking that the `ansible` user's NOPASSWD sudo
still works. The task holds no identities. The admins' accounts and keys
come next, from `tasks/admin_accounts.yml`
([On the inference nodes](#on-the-inference-nodes)); until a node has them,
the per-user line finds no key file and sudo falls through as before.

A facts record holds the node's config, `ops_version`, OS, kernel, held
packages, every display device `lspci` lists, the GPUs among them from the
registered vendor (by PCI vendor ID, `gpu_pci_vendor_ids` in
`group_vars/inference_nodes.yml`, so a VM's own virtual display adapter is not
counted), the driver's own view and device count (`nvidia-smi` or `xpu-smi`),
the installed versions of the vendor's driver stack (`gpu_stack_packages`),
an NVIDIA node's CUDA toolkit release (from its stack's `nvcc`), any failed
systemd units, each `inference@` unit's state, and each script in
`/etc/inference` with the `llama-server` it runs. Each run
writes a timestamped file and `latest.json`, so two runs can be diffed.

**Health Check** ([`node-health.yml`](../ansible/node-health.yml)) records the
facts, then judges them against the config. A node passes when its config has
a `gpu_count`, `lspci` and the driver both see that many of its vendor's GPUs,
no unit has failed, every enabled `inference@` unit is active, an NVIDIA node's toolkit is its stack's release, and the
driver stack is at the versions its vendor group pins (`gpu_stack_pins`),
where there are pins. Each node gets a Summary of PASS/FAIL lines, the
result goes to `health.json` beside the facts, and a failing node fails the
run. A node with no driver yet fails, which is the point: it is not ready.

**Configure a VM** ([`node-vm.yml`](../ansible/node-vm.yml)) is for a node
that is a VM on this cluster's Proxmox host. It records the VMID, then holds
every VM-level setting corliss-ops owns, so a new one is a task there rather
than a new command. Today that is the QEMU guest agent, in an order that
matters: an agent enabled on the VM with nothing answering in the guest stalls
backups and shutdowns. So it first installs `qemu-guest-agent` in the guest
(started once its device exists; the unit is static), and only for a guest
that got through that does it set `agent: enabled=1,fstrim_cloned_disks=1`
on the VM over the API. The agent's device appears only when the QEMU process
starts again, and the play never stops or restarts a VM: its Summary says
which VM **needs a full shutdown and start from Proxmox** (a reboot inside the
guest is not enough). After that, running it again is the check: the agent
answers a ping and nothing is pending. The ping needs the token's agent
privilege, which `bootstrap-host.sh` adds (rerun it on a host bootstrapped
earlier; it widens the role without re-minting the token).

It also attaches the **shared model drive**. If the Proxmox host has a
directory mapping named `models` with an entry for this node, the play sets
`virtiofs0: models` on the VM and puts the share in the guest's fstab at
`/opt/models`, read-write and `nofail`, so `inference.yml`
can fetch models onto it. The disks, the pool and the mapping are the host's
build, like passthrough: corliss-ops doesn't create them, and a host without
the mapping is left alone (the Summary says so). The device appears with the
same full shutdown and start as the agent; the next run mounts it. Models can
be downloaded again, so the share is not backed up. Attaching needs the
token's `Mapping.Audit` and `Mapping.Use`, which a `bootstrap-host.sh` rerun adds.

Each node reports to the cluster's monitor through the Beszel agent, which
`inference.yml` installs as each node play's last role
([`monitor_agent`](roles/monitor_agent.md#inference-nodes)). `node-config
nonint apply-monitor-agent <node>` installs it alone, with nothing else from
the play; see [Using the system monitor](monitoring.md#adding-a-machine).

On Debian 13, `systemd-networkd` needs a `.network` file to DHCP (e.g.
`/etc/systemd/network/20-wired.network` with `DHCP=yes`) so the node is
reachable at its registered address. That is part of the OS install, before
Prepare.

---

## Playbooks

| Playbook              | Runs on        | Purpose                                              |
| --------------------- | -------------- | --------------------------------------------------- |
| `site.yml`            | CT 100 (local) | Configure the control node (applies `control_node`). Run by `scn-config`'s Control Node Setup |
| `verify-proxmox.yml`  | CT 100 (local) | Read-only check that the API token authenticates. Run by Control Node Setup, after `site.yml` |
| `assign.yml`          | CT 100 (local) | Record service → CTID assignments in runtime inventory (the `scn-config` engine) |
| `rename-service.yml`  | CT 100 (local) + SSH | Move a service the blueprint renamed (`-e old=<name> -e new=<name>`): its CTID in runtime inventory, its deploy records in Garage, and its Beszel system, which is deleted so the new name enrolls fresh. Run once per cluster before the first provision on the release that renames it; `provision.yml` refuses to start while a CTID is recorded under a name the blueprint dropped. Not in `scn-config`: a one-time migration, not an operator flow |
| `retire-service.yml`  | CT 100 (local) + SSH | Forget a service the blueprint dropped (`-e service=<name>`): its CTID in runtime inventory, its `<name>.json` manifest in Garage, and its Beszel system (agent stopped first). Keeps its deploy records as history, and touches no container or database: destroying the CT and dropping its data are the release's own steps. Run once per cluster, ideally while the CT is still up (a destroyed CT only skips the agent stop), before the first provision on the release that drops it; `provision.yml` refuses to start until then. Not in `scn-config`, for the same reason as `rename-service.yml` |
| `set-domain.yml`      | CT 100 (local) | Record the cluster's public base domain in runtime inventory (the engine behind `scn-config`'s Cluster Settings, Domains row) |
| `set-handle-domain.yml` | CT 100 (local) | Record where the PDS issues member handles (`pds_handle_domain`) in runtime inventory, or clear it (the engine behind `scn-config`'s Cluster Settings, Domains row) |
| `set-tls.yml`         | CT 100 (local) | Record the proxy's TLS mode, and the acme contact email, in runtime inventory (the engine behind `scn-config`'s Set TLS) |
| `set-node.yml`        | CT 100 (local) | Record the Proxmox host's name (`proxmox_node_name`) in runtime inventory (the engine behind `scn-config`'s Cluster Settings, Proxmox host name row; `bootstrap-host.sh` calls it automatically) |
| `set-registry.yml`    | CT 100 (local) | Record the membership registry's per-cluster identity in runtime inventory (the engine behind `scn-config`'s Cluster Settings, the two Registry rows). `-e key=migrate` moves a client key still recorded as `console_client_key` to `registry_client_key`, which every other run also does first |
| `set-smtp.yml`        | CT 100 (local) | Set, clear or show the cluster's outbound mail relay in `/root/.zai-secrets/smtp_url` (the engine behind `scn-config`'s Set SMTP). The URL is taken from the environment, never an argument. Also sets or clears the alert recipient (`smtp_action=set-alert-email -e alert_email=…`, `clear-alert-email`), recorded as `alert_email` in `inventory/local.yml`; the monitoring hub's alerts are off unless both are set |
| `set-scn-chat-key.yml` | CT 100 (local) | Set, clear or show scn-chat's admin API key in `/root/.zai-secrets/scn_chat_admin_key` (the engine behind `scn-config`'s Cluster Settings row). The key is taken from the environment, never an argument. See [`scn_chat`](roles/scn_chat.md#cron) |
| `rotate-key.yml`      | CT 100 (local) | Rotate, retire or show a signing key under `/root/.zai-secrets` (the engine behind `scn-config`'s Signing Keys; [ADR-0011](decisions/0011-signing-keys.md)). The change reaches the service on its next provision |
| `set-version.yml`     | CT 100 (local) | Record which release scn-chat or Corliss deploys, a tag or `latest`, in `inventory/local.yml`, or show every service's version: what it is set or pinned to (the role's own pin for a service that isn't settable, `-` for Redis, which tracks Debian's package), the newest release, and what its manifest says is deployed (the engine behind `scn-config`'s Versions; [ADR-0012](decisions/0012-release-versions-are-runtime-data.md)). The change reaches the app on its next provision |
| `provision.yml`       | CT 100 → API/SSH | Create service CTs over the API, then configure them. Ends by importing `monitor-agent.yml`, so every CT it touched also gets its monitoring agent, then `ct-health.yml`, which fails the run if one of those CTs has a failed unit |
| `monitor-agent.yml`   | CT 100 (local) + SSH | Install or update the Beszel agent ([`monitor_agent`](roles/monitor_agent.md)) on CT 100 and every service CT, plus each one's daily apt list refresh (the engine behind `scn-config`'s Monitoring Agents). A host is skipped while the hub is unassigned or not answering. A last play puts the alert policy on every system the hub knows, including the Proxmox host and the inference nodes. Inference nodes get their agent from `inference.yml` instead (`node-config nonint apply-monitor-agent`), since this playbook runs inside every provision. Run it after a new cluster's provisions, after a `beszel_version` bump, after a hub rebuild and after a CT 100 rebuild |
| `apt-upgrade.yml`     | CT 100 → SSH   | Upgrade the Debian packages on the service CTs, CT 100 (its line is `control`) and the inference nodes (`-e upgrade_action=apply`), or with no argument only report what is pending. Ends with a Summary for the CTs and one for the nodes, a line per machine: `current` only when nothing is pending, no pinned package is behind and no node is waiting on a reboot. A package a role pins to an exact version (Caddy, in the [`proxy`](roles/proxy.md) role) is never moved: the summary says when the archive has a newer one, or no longer carries the pinned one. Apply never removes a package, so anything left needs a deliberate dist-upgrade. It runs on every CT at once, and a Postgres upgrade restarts Postgres under every app that uses it, so stage with `--limit`. Daemons installed from a tarball or a venv keep an upgraded shared library's old copy loaded until they restart. On a node, the GPU stack's pins (`gpu_stack_pins`) are guarded: apply refuses a node where the upgrade would move one or remove any package, and the others still upgrade. A node is never rebooted; its line says when a newer kernel is waiting and whether DKMS built the driver for it. After an apply that upgraded something, the machine's Beszel agent is restarted so the dashboard's Updates count is current at once. The Proxmox host is updated by hand |
| `ct-health.yml`       | CT 100 → API/SSH | Fail if the control node or a service CT has a failed systemd unit, or is running without `ct_features`. Clears the one known stale failure first (`wtmpdb-rotate.timer`, see [Known gotchas](gotchas.md)). `provision.yml` ends with it, so a `--limit` run checks that CT and a deploy can fail on it; run it alone with no limit to check them all |
| `ct-status.yml`       | CT 100 (local) | Read-only: list the containers on the node, so `scn-config` can mark each service as new or existing |
| `admins.yml`          | corliss (SSH) | Show, add or remove a cluster admin by running Corliss's `list_admins` / `make_admin` on its CT, or re-apply the roster to Corliss's own copy (`sync_admins`, `admin_action=apply`). The roster record is the authority; nothing is stored in zai-ops (the engine behind `scn-config`'s Cluster Admins) |
| `enroll-inference-node.yml` | CT 100 (local) | Record an inference node's config in the runtime inventory, in its vendor group, or drop it (`-e state=absent`). Records only (the engine behind `node-config`'s Register and Remove; [ADR-0014](decisions/0014-node-config.md)) |
| `node-facts.yml`      | CT 100 → SSH   | Read-only: record each inference node's OS, kernel, held packages, GPUs, driver view, CUDA toolkit, failed units, `inference@` units and scripts, and its Beszel agent (the name it enrolled with, and whether its fingerprint is the one for the node's registered name), against its config and `ops_version`, in `/var/lib/corliss-ops/nodes/<node>/` (the engine behind `node-config`'s Register and Collect Facts) |
| `node-health.yml`     | CT 100 → SSH   | Record the facts, then check each node against its config (GPU count on the bus and in the driver, failed units, enabled `inference@` units active, the CUDA toolkit, the stack's pins, an agent enrolled under another name); writes `health.json` and fails a node that misses a check (the engine behind `node-config`'s Health Check) |
| `node-vm.yml`         | CT 100 → SSH + API | For each node with a recorded `vmid`: install the QEMU guest agent in the guest, then enable it on the VM over the API; attach the host's `models` directory mapping as virtiofs and mount it at `/opt/models`; report which VMs need a full shutdown and start, whether the agent answers and whether the share is mounted. Never restarts a VM. Every VM-level setting goes here (the engine behind `node-config`'s Configure a VM) |
| `inference.yml`       | CT 100 → SSH   | Configure the inference nodes, one play per vendor group, each starting with key-only SSH: `nvidia_nodes` get `nvidia_cuda` + `inference` (alone: `--tags nvidia_cuda`, `--tags inference`), `intel_xpu_nodes` get `intel_xpu`, and both end with `monitor_agent` (alone: `--tags monitor_agent`, which `node-config nonint apply-monitor-agent` runs) |
| `backup.yml`          | CT 100 (local) | Install restic + a daily timer backing up control-node runtime state to the object store |

`provision.yml` has two plays: a **create** play (`connection: local`, talks to
the Proxmox API) and a **configure** play (SSH into the new CT, applies its
role). A `when: ct_netif is defined` guard skips any service host whose create
specs aren't filled in yet, so a no-`--limit` run is safe.

---

## Operator commands

The things an operator *runs by hand* live in the repo's [`bin/`](../bin/): one
front end per thing managed (`scn-config` the cluster, `node-config` the
inference nodes, `host-config` the Proxmox host), plus a few single-purpose
commands. `bin/` is on PATH on CT 100 (when the control node is configured) and
on the host (`host-config nonint init`), and each command refuses to run on the
wrong machine. See [ADR-0015](decisions/0015-host-config.md). The convention:

- **Named for what they do, not the tool underneath** — `zai-backup`, not
  `zai-restic`; restic is an implementation detail hidden behind the command.
- **Run in place from git.** Nothing is copied to `/usr/local/bin`, so the command
  you run is always the one in the checkout — a `git pull` is the whole update
  story, no playbook replay (the [prime directive](../CLAUDE.md): pull = live).

| Command | Does | Backed by |
| ------- | ---- | --------- |
| `scn-config` | Menu-driven cluster configuration, in the order a new cluster needs it: configure the control node and check the API token, record the [cluster settings](#cluster-settings) (Proxmox host name, domain, membership registry, scn-chat admin key), assign each service its CTID ([Service CTID assignment](#service-ctid-assignment)), provision the assigned services in dependency order, manage the cluster's admins, set the outbound mail relay, set the [TLS mode](#cluster-tls-mode), rotate signing keys, choose which release scn-chat and Corliss deploy, and install the monitoring agents | [`assign.yml`](#playbooks), [`provision.yml`](#playbooks), [`admins.yml`](#playbooks), [`set-smtp.yml`](#playbooks), [`set-scn-chat-key.yml`](#playbooks), [`rotate-key.yml`](#playbooks), [`set-version.yml`](#playbooks), [`monitor-agent.yml`](#playbooks), and `site.yml`, `verify-proxmox.yml`, `set-domain.yml`, `set-handle-domain.yml`, `set-registry.yml`, `set-node.yml`, `set-tls.yml` |
| `scn-config nonint <command>` | The same, scripted: `setup`; `show-proxmox-host`, `set-proxmox-host <name>`; `show-domain`, `set-domain <domain>`, `set-handle-domain <domain> [--no-cluster-domain]`, `clear-handle-domain`; `show-registry`, `set-registry <client_key\|service_did> <value>`; `show-ctid`, `assign-ctid <service> <ctid>`, `assign-ctid-defaults`; `show-admins`, `add-admin <handle-or-did> [--admit] [--tier T]`, `remove-admin <handle-or-did>`, `apply-admins [corliss] [pds] [beszel]` (gives the roster as it stands to everything that keeps a copy; all of them when none is named); `show-smtp`, `set-smtp` (URL on stdin), `clear-smtp`; `show-scn-chat-key`, `set-scn-chat-key` (key on stdin), `clear-scn-chat-key`; `show-tls`, `set-tls <acme\|none> [email]`; `set-alert-email <address>`, `clear-alert-email`; `apply-monitor-agents [host…]` (the control node and every container when none is named; inference nodes are node-config's `apply-monitor-agent`) | the same playbooks |
| `node-config` | Menu-driven inference node configuration: print the block that prepares a new node, register a node (name, address, GPU vendor and count) and record its facts, list each node's config against its last facts, check every node against its config, collect facts again, configure a VM node's VM (guest agent, model share), set an Intel Max node's power limit, remove a node. See [Inference nodes](#inference-nodes) and [ADR-0014](decisions/0014-node-config.md) | [`enroll-inference-node.yml`](#playbooks), [`node-facts.yml`](#playbooks), [`node-health.yml`](#playbooks), [`node-vm.yml`](#playbooks) |
| `node-config nonint <command>` | The same, scripted: `print-node-prep`; `register <name> <address> <nvidia\|intel> [gpu_count]`; `show-nodes`; `health [node…]` and `collect-facts [node…]` (every node when none is named); `set-power-limit <name> <watts>`; `configure-vm <name> [vmid]` (records the VMID the first time, then runs `node-vm.yml` for that node); `apply-monitor-agent [--check] <node>…` (the Beszel agent alone, `inference.yml --tags monitor_agent`, then the node's alerts; named nodes only); `remove <name>` | the same playbooks |
| `host-config` | Menu-driven Proxmox host configuration, run as root on the host: bootstrap CT 100, set up admin access (sudo by SSH key, SSH by key only), add, remove and list admins, test sudo by key, move from the shared sudo key file to per-user files, and install the host's monitoring agent. See [The Proxmox host: host-config](#the-proxmox-host-host-config) and [ADR-0015](decisions/0015-host-config.md) | `ansible/files/bootstrap-host.sh`, `ansible/files/install-monitor-agent.sh` |
| `host-config nonint <command>` | The same, scripted: `bootstrap [ctid]`; `init`; `add <user>` (key on stdin); `remove <user>`; `list`; `test [user]`; `prove-peruser [user]`; `drop-shared [user]`; `install-monitor-agent [ctid]`; `rollback [backup]` | the same |
| `zai-backup [run]` | Run the control-node backup (also the timer's `ExecStart`) | restic |
| `zai-backup <restic subcmd>` | Ad-hoc query/restore against the repo (`snapshots`, `check`, `restore …`) | restic |
| `zai-autodeploy run` | Provision each app set to `latest` whose newest release tag isn't deployed yet (also the timer's `ExecStart`, every minute). See [ADR-0013](decisions/0013-autodeploy-on-a-timer.md) | [`set-version.yml`](#playbooks), [`provision.yml`](#playbooks) |
| `zai-litellm-key create <name>` | Mint a per-person raw-API LiteLLM virtual key, printed once | litellm `/key/generate` |
| `zai-litellm-key list` | List virtual keys by alias/spend/budget/status | litellm `/key/list` |
| `zai-litellm-key revoke <name>` | Delete a virtual key by its alias | litellm `/key/delete` |

Deployed *service* tooling (the `garage` binary, `garage-init.sh`) is a different
category — it lives on its service CT, and isn't an operator command. Only
operator commands belong in `bin/`.

### The Proxmox host: host-config

`host-config` is the host's own front end, a whiptail menu plus `nonint`
commands like `scn-config`. It runs as root on the Proxmox host, in place from
the host's clone at `/root/corliss-ops` (`/root/zai-ops` on a host cloned before
#101; both work), and refuses to run anywhere else: in a container, from CT
100's clone (`/opt/corliss-ops`), or where there is no `/etc/pve`. CT 100 talks
to Proxmox only through the API token and has no SSH path to the host, so
anything needing host accounts, `pct` or `pveum` belongs here. The host's clone
and CT 100's are independent, so `git pull` on the host first. See
[ADR-0015](decisions/0015-host-config.md).

| Command | Does |
| ------- | ---- |
| `host-config nonint bootstrap [ctid]` | Build CT 100 and hand it the API token (`ansible/files/bootstrap-host.sh`). See [Bootstrap process](#bootstrap-process) |
| `host-config nonint init [--yes]` | Set up [admin access](#admin-access). Adopts what is already there; safe to rerun |
| `host-config nonint add <user>` | An admin from a pasted public key (stdin). Shows its fingerprint; where the key came from is the operator's check |
| `host-config nonint remove <user> [--yes] [--force]` | Their keys, sudo key file and account; the home is kept. Refuses your own account, and the last admin with a sudo key unless `--force` |
| `host-config nonint remove-key <user> <fingerprint> [--yes]` | One key out of their login and sudo keys, named by its fingerprint or its last 8+ characters; the account and their other keys stay. Refuses their last key for login or sudo |
| `host-config nonint list` | Each sudo account with its login and sudo key fingerprints |
| `host-config nonint test [user]` | `ssh-add -l` through the admin's forwarded agent, then `sudo -k; sudo true` as them, live |
| `host-config nonint publish-admins [ctid]` | Push each admin's sudo keys into CT 100 (`/var/lib/corliss-ops/admins.list`) for the inference nodes. `add`, `remove`, `remove-key` and `init` do it themselves; this is for after CT 100 was down. See [On the inference nodes](#on-the-inference-nodes) |
| `host-config nonint prove-peruser [user]` | Show that per-user sudo key files work on this host (below) |
| `host-config nonint drop-shared [user]` | Retire the shared sudo key file |
| `host-config nonint install-monitor-agent [ctid]` | Install or update the Beszel agent on the host (`ansible/files/install-monitor-agent.sh`). It reads the hub's address, the agent token and the pins from CT 100 (CTID 100 unless given) as data, and never runs anything CT 100 produces. See [`monitor_agent`](roles/monitor_agent.md#the-proxmox-host) |
| `host-config nonint rollback [backup]` | List the backups taken before each PAM, sudoers, sshd or key-file edit, or restore one |

#### Admin access

An admin is a person with an account on the Proxmox host and on the
inference nodes, in the sudo group, with **no password**. Never in a
container: from the host, `sudo pct enter 100` reaches CT 100. The step-by-step
for adding and removing someone is in the [operator's guide](operators.md). They log in with their SSH key, and
sudo is approved by the same key through their forwarded agent
(`libpam-ssh-agent-auth`); with [Secretive](https://github.com/maxgoedjen/secretive)
every use is a Touch ID tap. Password SSH is off.

host-config keeps **no list of admins**: the system is the record. The sudo
group says who; `~/.ssh/authorized_keys` holds each admin's login keys;
`/etc/security/sudo_keys.d/<user>` (root-owned, 0644) holds the keys that
approve their sudo, so a key only approves sudo for its own account. Every
change is logged: `journalctl -t host-config`.

What `init` sets up, adopting each piece if it is already there:

| Piece | What |
| ----- | ---- |
| `libpam-ssh-agent-auth`, `sudo` | installed |
| `/etc/sudoers.d/ssh-agent-auth` | `Defaults env_keep += "SSH_AUTH_SOCK"`, 0440, checked with `visudo -cf` and then `visudo -c`, put back if either fails |
| `/etc/pam.d/sudo` (and `sudo-i` when it has its own auth stack) | `auth sufficient pam_ssh_agent_auth.so file=/etc/security/sudo_keys.d/%u` directly above `@include common-auth`, then the shared-file line until `drop-shared` |
| `/etc/security/sudo_keys.d/` | root, 0755; each key in the shared file is copied to the file of the one sudo account whose `authorized_keys` holds it |
| `/etc/ssh/sshd_config.d/00-no-internal.conf` | `DenyUsers *@10.1.1.0/24`: nothing on the internal network (CT 100, the service CTs) logs in to the host. Adopted when `sshd -T` shows it, else written, `sshd -t`, `try-restart` |
| `/etc/ssh/sshd_config.d/00-no-password.conf` | `PasswordAuthentication no`, `KbdInteractiveAuthentication no`; adopted when `sshd -T` already says so, else written, `sshd -t`, `systemctl try-restart ssh` |
| PATH | `/etc/profile.d/corliss-ops.sh` puts the clone's `bin/` on root's PATH; `/usr/local/sbin/host-config` links to it so `sudo host-config` works |

**Safety.** Keep a second root session open before `init`, `prove-peruser` or
`drop-shared`. Every PAM, sudoers, sshd and key-file edit is backed up first, in
`/var/lib/corliss-ops/host-config/backups/<time>/`, and written by temp file
plus rename. A PAM edit is refused unless it changes nothing but its
`pam_ssh_agent_auth` lines, and a `pam_ssh_agent_auth` line host-config did
not write is never guessed about. Keys are taken only as one line, of a type in
`ssh -Q key`, and checked with `ssh-keygen -lf` before and after they are
written; a pasted private key is refused and never echoed.

**From the shared file to per-user files.** Heron and Ronchamp were set up by
hand on 2026-12-07 with one shared key file, `/etc/security/sudo_keys`. `init`
keeps it working behind the per-user line until it is retired:

1. `prove-peruser` (on Ronchamp first) arms a timer that restores everything
   in 10 minutes, then puts the per-user line alone in `/etc/pam.d/sudo`. It
   runs `sudo -k; sudo true` as the admin: it must pass with their own file,
   and fail with the same key under another name. Then it restores the files.
2. `drop-shared` takes the shared line out, checks `sudo` and (when it has its
   own stack) `sudo -i` by key at once, puts everything back if either fails,
   then removes the shared file.

**Proven on Ronchamp, 2026-12-07:** `libpam-ssh-agent-auth` 0.10.3-11 expands
`%u`. The admin's own file approved them, and with the same key filed under
another name the module found no file, did not ask the agent to sign (so no
Touch ID prompt), and refused. Debian 13's `/etc/pam.d/sudo-i` has its own
auth stack, so `sudo -i` needs the same lines; `init` adds them. Ronchamp has
retired its shared file.

#### On the inference nodes

The host's admins get the same access on the inference nodes, by being
published down: the host never reads anything from CT 100, and CT 100 never
reaches the host.

1. **The host publishes.** `host-config` writes
   `/var/lib/corliss-ops/admins.list` into CT 100 with `pct push`, after every
   `add`, `remove`, `remove-key` and `init` (or `publish-admins`). The file is one
   `<user> <key>` line per sudo key, taken from `sudo_keys.d/<user>`, never
   from `authorized_keys`, and ends with `# end <count> <sha256>`. It is not a
   stored list: it is regenerated from the host's record each time, and
   zai-backup keeps a copy with CT 100's state.
2. **node-config applies it.** `node-config nonint apply-admins [node...]`
   runs `inference.yml --tags sudo_by_key,admin_accounts`
   ([`tasks/admin_accounts.yml`](../ansible/tasks/admin_accounts.yml)), and
   every full `inference.yml` run does the same. It refuses a file whose
   trailer doesn't match, an empty list, and any name or key line host-config
   wouldn't write. Then, for each admin:
   - an account with no password, adopted only if it has no usable password
     (PAM would fall through to password sudo);
   - the sudo group;
   - their keys appended to `authorized_keys` **as the user**;
   - `/etc/security/sudo_keys.d/<user>` with exactly their keys, root-owned
     and marked `# Managed by corliss-ops`, read back with `ssh-keygen -lf`.
3. **Removal and rotation.** The managed key file is the node's record of
   what it was given. A key no longer listed comes out of `authorized_keys`.
   An admin no longer listed loses every key corliss-ops installed, their
   sudo key file and the sudo group, and **keeps the account** (delete it by
   hand).
4. **Reported, never changed:** accounts and key files corliss-ops didn't
   make (flagged when a password gives them password sudo), a shared
   `/etc/security/sudo_keys` from a hand setup, and any login key in an
   admin's `authorized_keys` that host-config didn't publish for them, by
   fingerprint. Such a key (one from before the node was managed, or one they
   added) was never in a managed file, so rotation and removal never take it
   out: remove it by hand if it shouldn't be there.
5. **Retiring a shared key file.** `node-config nonint drop-shared <node>...`
   (named nodes only) runs `--tags sudo_by_key -e drop_shared=true`. It
   refuses, changing nothing, while any key in `/etc/security/sudo_keys` is in
   no one's `sudo_keys.d` file, so run `apply-admins` first. Then it takes the
   shared line out of sudo's PAM files and deletes the file, both backed up
   and put back if a later step fails. Nothing recreates it.

**Proven on q02a (Ubuntu 24.04), 2026-12-08:** with no shared file, sudo by
key through `sudo_keys.d/jsayles` worked, so Ubuntu's
`libpam-ssh-agent-auth` 0.10.3 expands `%u` too.

Limits, from ADR-0015:
- a node that is off keeps a removed admin's keys until an apply reaches it;
- revocation can't evict an ex-admin who planted access; rebuild instead;
- forwarding your agent to a node lets its root ask for signatures, so use
  `ssh -A` there only when you need sudo
  ([Agent forwarding](operators.md#agent-forwarding)).

Fetching keys from each admin's PDS, pinning them, and revoking them by a sync
timer is a follow-up (see the Admin Access spec).

---

## Roles

| Role                                       | Applied to | What it does                                            |
| ------------------------------------------ | ---------- | ------------------------------------------------------- |
| [`control_node`](roles/control_node.md)    | CT 100     | Base config for the Ansible control node                |
| [`proxy`](roles/proxy.md)                  | `proxy`    | Caddy reverse proxy — the LAN-facing edge; single apt package, git-tracked routes |
| [`nvidia_cuda`](roles/nvidia_cuda.md)      | `nvidia_nodes` | NVIDIA driver + CUDA toolkit (Debian 13) at the node's stack's pins (`current`, or `pascal` for 10-series cards); refuses an install that would remove a package |
| [`intel_xpu`](roles/intel_xpu.md)          | `intel_xpu_nodes` | Intel Max 1100 on Ubuntu 24.04: pinned 6.8 kernel, LTS 2523 stack, i915 loaded by `scn-pvc-init`, power cap by `scn-pvc-powercap` |
| [`inference`](roles/inference.md)          | `nvidia_nodes` | llama.cpp at a pinned release, built per node for its cards and toolkit; the `inference@` unit template, user and group; the API key kept on CT 100. The models are run by hand |
| [`object_store`](roles/object_store.md)    | `object-store` | Single-node Garage (S3-compatible) — the on-box backup target |
| [`postgres`](roles/postgres.md)            | `postgres` | PostgreSQL 17 (Debian-native) — the internal database server |
| [`redis`](roles/redis.md)                  | `redis`    | Redis (Debian-native) — the revocation store that lets Open WebUI invalidate an already-issued session JWT, so a corliss back-channel logout actually ends a chat session. **Once wired, an outage takes chat down and quietly turns revocation off** |
| [`corliss`](roles/corliss.md)            | `corliss` | ATProto→OIDC login bridge (Django, venv) — Postgres-backed, cloned from [Shared-Computer-Network/corliss-web](https://github.com/Shared-Computer-Network/corliss-web) at a release tag (`latest` by default), fronted by Caddy at the **apex** domain; the sole identity provider for Open WebUI. Also serves the cluster console at `/manage/` — the cluster's only admin write surface since the `manage_console` SPA was deleted — reconciles its membership cache from the registry, and is where a non-member applies to join, the application written to the applicant's own PDS, never to the registry |
| [`litellm`](roles/litellm.md)              | `litellm`  | LiteLLM proxy (venv) — OpenAI-compatible gateway, Postgres-backed; + an always-on CPU floor embedder (`nomic-embed-text`) |
| [`happyview`](roles/happyview.md)          | `happyview` | HappyView AT Protocol AppView platform (Rust binary, built from source) — Postgres-backed, fronted by Caddy |
| [`scn_notes`](roles/scn_notes.md) | `scn-notes` | The SCN Notes service, `scn-notes` (Rust binary, built from source) — the server end of the automerge-repo WebSocket protocol behind shared notes, and its MCP service, Postgres-backed. Verifies Corliss-issued access tokens. Routed at `notes.<domain>` from `0.7.0`, and at `sync.<domain>` and `mcp.<domain>` until they retire. See [ADR-0007](decisions/0007-sync-relay-and-space-membership.md) |
| [`pds`](roles/pds.md)                      | `pds`      | In-house AT Protocol PDS (atproto-pds, Rust binary, built from source at a pinned revision): hosts the cluster's atproto accounts. SQLite on disk, no Postgres. Fronted by Caddy at `pds.<domain>` |
| [`scn_chat`](roles/scn_chat.md)            | `scn-chat` | SCN AI-assistant chat app (Node 24, built from source at a pinned tag): atproto OAuth sign-in against each member's own PDS. SQLite on disk, **not backed up**. Fronted by Caddy at `chat.<domain>` |
| [`beszel`](roles/beszel.md)                | `beszel`   | Beszel monitoring hub (Go binary from a checksummed release): per-machine metrics and pending OS updates. SQLite on disk, **not backed up**: Ansible re-asserts the hub key, logins and agent token every run, so a rebuild loses only metrics history. Fronted by Caddy at `monitor.<domain>` |
| [`monitor_agent`](roles/monitor_agent.md)  | CT 100 + every service CT + every inference node | Beszel agent (Go binary from a checksummed release) in WebSocket mode, dialling the hub over vmbr1 (inference nodes: through the proxy) and enrolling with the agent token, so no system is added by hand. Plus a daily apt list refresh, so its pending-updates count stays current |
| [`backup`](roles/backup.md)                | CT 100     | restic + daily timer backing up runtime state to the object store |
| [`manifest`](roles/manifest.md)            | every service play (last task) | Writes `<service>.json` to Garage: installed version, zai-ops revision, timestamp. Read by Corliss's `/systems/`. See [ADR-0009](decisions/0009-service-manifests-in-garage.md) |

Adding a service? Follow [Adding a service](adding-a-service.md): a role is not
done until it writes a manifest and Corliss has a health check for it.

---

## Secrets & trust model

See [SECURITY.md](../SECURITY.md) for the full operator-facing statement of
this model, and [ADR-0004](decisions/0004-vault-trust-boundary.md) for the
decision record.

- The Proxmox API token lives in `ansible/group_vars/all/vault.yml`, encrypted
  with Ansible Vault and git-ignored.
- The vault password sits at `/root/.vault_pass` on CT 100 so Ansible
  auto-decrypts. This is deliberate: **host root is the trust boundary** —
  anyone with host root can `pct exec` into CT 100 anyway. Encryption-at-rest
  here protects the git tree, not the running box.
- For stricter deployments, drop `vault_password_file` from `ansible.cfg` and
  run with `--ask-vault-pass` (the password is printed at bootstrap for backup).
- Service CTs are reached via a root **ed25519 key** generated on CT 100 and
  injected at create time (key-only login). Inference nodes are reached with the
  same key as a dedicated `ansible` user (see [Inference nodes](#inference-nodes)).
- The inference-node roster (`ansible/inventory/local.yml`) is git-ignored
  runtime state, like the vault — backed up with the control node by the
  [`backup`](#backups) job. See [Generic repo vs runtime data](#generic-repo-vs-runtime-data).
- The object-store key and restic repo password are **auto-generated** on first
  run by `password` lookups (see `group_vars/all/main.yml`) and persisted under
  `/root/.zai-secrets` on CT 100 — same plaintext-on-the-box posture as
  `/root/.vault_pass`, no manual entry. They're part of restored state: a fresh
  CT 100 regenerates different values, so restore `/root/.zai-secrets` before
  re-running Ansible.
- The two [service manifest](roles/manifest.md) keys
  (`manifest_writer_*`, `manifest_reader_*`) follow the same pattern. The writer
  stays on CT 100; the reader is rendered into Corliss's env. Neither has any
  grant on `zai-backups`.
- corliss's break-glass local admin password (`corliss_admin_password`)
  follows the same auto-generated, `/root/.zai-secrets`-persisted pattern —
  it's **DR-critical**: the only way into corliss's `/admin/` if ATProto/OIDC
  login is ever broken. See [`roles/corliss.md`](roles/corliss.md#secrets).
- Corliss's LiteLLM provisioner key (`corliss_litellm_provisioner_key`) is
  persisted the same way, but unlike every secret above it isn't a
  `password`/`pipe` lookup: it can only be produced by calling litellm's live
  API, so it's minted by an Ansible task, at
  `/root/.zai-secrets/corliss_litellm_provisioner_key`, and is the one place in
  the cluster outside CT 100 that holds an **admin-scoped** LiteLLM credential —
  Corliss mints and deletes members' API keys on their behalf, which `/key/*`
  will not let a plain virtual key do. It belongs to a `proxy_admin` *user*
  rather than being the master key, so a compromised Corliss costs one
  revocation instead of a proxy-wide rotation. What makes that defensible is on
  the Corliss side: no request ever chooses whose keys it acts on. See
  [`roles/corliss.md`](roles/corliss.md#secrets).
- scn-chat's admin API key (`scn_chat_admin_key`) is at
  `/root/.zai-secrets/scn_chat_admin_key`, written by `set-scn-chat-key.yml`.
  Like the registry client key it can only be minted in the app's own admin
  (scn-chat's Admin > API keys), so nothing generates it. Unlike that key it
  holds admin over scn-chat, which is why it is a secret here rather than
  runtime inventory. It reaches only the scn-chat CT's `/etc/scn-chat/cron.env`
  (`0600`), which the cron timer reads. See [`roles/scn_chat.md`](roles/scn_chat.md#cron).
- The Beszel hub's SSH key (`beszel_hub_key`) is generated once by `ssh-keygen`
  into `/root/.zai-secrets/beszel_hub_key` and placed in the hub's data dir
  before its first start. Agents trust its public half, so it is what lets a
  rebuilt hub keep its agents. The hub's superuser and admin passwords are
  generate-once `password` lookups beside it, re-asserted on every run. See
  [`roles/beszel.md`](roles/beszel.md).
- The Beszel agent token (`beszel_agent_token`) is a generate-once `password`
  lookup in `/root/.zai-secrets/beszel_agent_token`. The beszel role writes it
  to the hub every run, and every agent enrolls with it, so a rebuilt hub takes
  its agents back untouched. Whoever holds it can add systems to the hub, whose
  agent route is public. It reaches each host only in the root-only
  `/etc/beszel-agent.env`. See [`roles/monitor_agent.md`](roles/monitor_agent.md).
- CT 100 also holds `/etc/zai-litellm/admin.env` (`0600`, rendered by the
  `litellm` role) — the LiteLLM master key + API base that
  [`zai-litellm-key`](#operator-commands) uses to mint/list/revoke per-person
  raw-API keys. Same plaintext-on-CT-100 posture as everything else here; not
  generate-once state, just re-rendered every run.

---

## Backups

Recovery is meant to be **repo + restored state**: reflash, run `bootstrap-host.sh`,
restore the runtime state, re-run Ansible. The [`backup`](roles/backup.md) role
makes the "restore" half real — it backs up the unreproducible bits (the vault,
`/root/.vault_pass`, the root SSH key, and `inventory/local.yml`) with
[restic](https://restic.net/) on a **daily systemd timer**.

The restic repository is the cluster **object store**: a single-node
[Garage](roles/object_store.md) (S3-compatible) in the `object-store` CT,
internal-only on `vmbr1`. restic encrypts and deduplicates, so the vault password
and SSH key are safe at rest in the bucket.

```bash
# Object store is the restic backend, so it comes up first (assign it with
# scn-config if it has no CTID yet):
ansible-playbook provision.yml --limit object-store
ansible-playbook backup.yml
```

The backup is one command, [`zai-backup`](#operator-commands) — `zai-backup` runs
it (also what the timer fires), and any restic subcommand (`zai-backup snapshots`,
`zai-backup check`, `zai-backup restore …`) is forwarded against the repo. restic
is an implementation detail; operators never invoke it directly.

**Tiers.** Tier 1 (control-node state) is live today. Tier 2 pulls service-CT
state into the same repo: **Postgres** (a cluster-wide `pg_dumpall` streamed
over SSH straight into the repo, tag `zai-postgres`) is **on** —
`postgres_enabled=true` in [`bin/zai-backup`](../bin/zai-backup) — since
Postgres now holds unreproducible state with no other backup path: LiteLLM's
virtual keys/spend (`litellm`'s `STORE_MODEL_IN_DB`, including the per-person
raw-API keys `zai-litellm-key` mints) and Open WebUI's users/chats. Losing
the postgres CT without this tier means losing every issued API key and every
member's chat history, not just config.
The proxy CT needs no Tier-2 backup: its routes are in git and Caddy obtains
its own certificates again, so it holds nothing that cannot be rebuilt. See [`backup`](roles/backup.md).

> **Scope caveat — this is not yet disaster recovery.** The object store sits on
> the *same physical disk* as everything else, so today's backup guards
> **CT-level** loss (restore a clobbered service container) but **not whole-host**
> loss (dead disk, stolen box, fire). Closing that gap is a second, **off-site**
> restic target plus an escrow of the secrets a restore needs:
> [#57](https://github.com/Z-Space-Society/zai-ops/issues/57).

---

## Known gotchas

Problems that were debugged the hard way live in their own file:
**[gotchas.md](gotchas.md)**. Check it before chasing a Proxmox API, apt, PATH
or TLS oddity, and add to it when you learn a new one.
