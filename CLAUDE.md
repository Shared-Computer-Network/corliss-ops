# CLAUDE.md

Guidance for Claude when working in this repo (corliss-ops, formerly
zai-ops: infrastructure-as-code for the Z-Space AI Cluster).

**Prime directive:** full reproducibility. Flash Proxmox, clone this repo onto
it, run the bootstrap, and the stack rebuilds itself from this repo. Every change
must preserve that: nothing manual that isn't captured in `host-config` or
Ansible.

**A system is version + config + data** (ADR-0014). Given the corliss-ops tag
it ran, its config and its backed-up data, any system (cluster, service,
inference node) can be recreated, and nothing else may matter. So:

- **Every decision is config.** Which box, its name, its address, its
  architecture, which versions it runs: each is saved as data in
  `inventory/local.yml` or `/root/.zai-secrets`, set through a front end
  (`scn-config`, `node-config`) with a playbook underneath. Never a hand edit,
  never a one-off on the box.
- **Versions are pinned and recorded.** Something that floats (a HEAD clone,
  an unpinned download) is a gap until it is config. Every manifest and facts
  record carries `ops_version`.
- **Backups keep config and data together.** A new piece of runtime state goes
  into `zai-backup`'s paths in the same change.
- **What can't be config is a named gap,** written in the role's doc. Never a
  runbook step.

When adding anything, answer: where is each new decision stored, who sets it,
and do backups cover it?

**Naming:** new things get corliss-ops names (`node-config`, `ops_version`,
`/var/lib/corliss-ops`, the checkouts at `/opt/corliss-ops` and
`/root/corliss-ops`). Existing `zai` names (`zai-backup`, `/root/.zai-secrets`,
the buckets) stay until renaming one is cheap and contained; the `zai_ops` key
in manifests stays because Corliss reads it (#102).

## Documentation maintenance (IMPORTANT)

The [`docs/`](docs/README.md) tree is the source of truth for how the cluster
works. **Keep it in sync in the same change that alters behavior** — never leave
docs for "later":

- **New/changed/removed role** → update `docs/roles/<role>.md` and the roles
  table in `docs/README.md`. For a new role, create its note from the pattern in
  the existing role docs (purpose · task-by-task table with the *why* · variables
  · dependencies · verify · notes).
- **New service** → follow [`docs/adding-a-service.md`](docs/adding-a-service.md):
  the role ends with a manifest write, and Corliss gets a health check for it.
- **New/changed playbook** → update the Playbooks table in `docs/README.md` (and
  the run steps in the top-level `README.md` if the operator flow changes).
- **Networking, bootstrap phases, addressing, or trust model change** → update
  the relevant section of `docs/README.md` (and the table/diagram).
- **A new gotcha learned the hard way** → add it to
  [`docs/gotchas.md`](docs/gotchas.md) so it isn't re-debugged.

When you finish a task, double-check whether any doc above needs the same edit.

## Key decisions (pinned)

These are settled. Don't silently reverse them; if a change requires it, call it
out and update the docs.

- **The host runs `host-config` from its own clone, then Ansible.** The
  operator installs git on the Proxmox host and clones this repo to
  `/root/corliss-ops` there, the one manual step (`/root/zai-ops` on hosts
  cloned before #101; host-config locates itself, so both work). Deliberately
  not `/opt/corliss-ops`, which is CT 100's clone, so the two are never
  mistaken for each other. `host-config nonint bootstrap` (running
  `ansible/files/bootstrap-host.sh`) builds CT 100, the Ansible control node;
  everything after is driven by Ansible *from inside CT 100*. Everything else
  that must run on the host itself is a host-config command (admin access, the
  host's monitoring agent). There is no `host/` directory: a script host-config
  runs lives in `ansible/files/`. CT 100 still has no SSH path to the host. See
  ADR-0008 and ADR-0015.
- **Admin access is by SSH key, on the hosts and the inference nodes, never
  in containers** (ADR-0015, amended 2026-12-08). A person's account has no
  password. Login is their SSH key; sudo is approved by the same key through
  their forwarded agent (`libpam-ssh-agent-auth`), reading
  `/etc/security/sudo_keys.d/%u`. host-config stores no admin list: on the
  host, the sudo group, `authorized_keys` and the sudo key files are the
  record, and the journal (`-t host-config`) the audit trail. Keys are pasted
  (host-config shows the fingerprint; no read-back check since 2026-12-08);
  fetching them from the admin's PDS is a follow-up. **Trust flows down only:** `host-config` publishes the
  admins' sudo keys into CT 100 (`/var/lib/corliss-ops/admins.list`, `pct
  push`, a count+sha256 trailer; it never runs anything in CT 100 or reads
  from it), and `node-config nonint apply-admins` applies them to the nodes.
  The host refuses SSH from `10.1.1.0/24`. Never edit PAM or sudoers without
  a validation step and a backup. Operator steps: `docs/operators.md`.
- **CT 100 builds the rest over the API.** Service containers are *created* via
  the Proxmox API (`community.proxmox.proxmox`) and *configured* over SSH. No
  host-side per-CT scripting.
- **Proxmox auth = API token, not root@pam.** User `ansible@pve`, role
  `ZaiProvision` (privsep 0). Token is sufficient for the full create lifecycle
  (confirmed) — do not fall back to root@pam. The role's privileges are one
  list in `ansible/files/bootstrap-host.sh`, asserted on every run, so a new privilege is an
  edit to that list and a bootstrap rerun on each host, never a hand `pveum`.
- **Internal network on `vmbr1` (`10.1.1.0/24`, no uplink).** Host = `10.1.1.1`
  and is the NAT gateway for internal-only CTs. Addresses derive from the CTID
  (`10.1.1.{ctid}`, static); CTIDs follow a tiered convention — `100-109` core
  infra (control `.100`, object-store, postgres, redis), `110-119` platform
  (proxy/edge, registry, gateway), `120-129` apps. The split between the last two
  is **who talks to it**: platform CTs are consumed by other services, app CTs are
  consumed by members. `corliss` is an app despite doing auth — it is the
  membership surface and the page a member lands on, not a component something
  else calls. That rule does *not* separate core from platform, and reaching for
  it there misfiles things — postgres and redis are also consumed by services
  rather than members, and both are core. What separates those two is that core
  infra is the **data foundations**: storage with no logic of its own, versus
  platform's services *with* logic. `proxy` (Caddy) is the only LAN-facing CT
  (dual-homed on `vmbr0` + `vmbr1`); everything else, the control node
  included (reached with `pct enter` from the host), is internal-only and routes
  out via the host.
- **SSH into service CTs via an injected key.** CT 100's root ed25519 public key
  is injected at create time; key-only root login. No per-CT passwords.
- **No password SSH anywhere Ansible reaches (#56).** `tasks/sshd_keys_only.yml`
  installs `/etc/ssh/sshd_config.d/00-corliss-ops.conf` (named `00-` so it
  beats `50-cloud-init.conf`; sshd keeps the first value). Included by the
  `control_node` role and every inference node play; a new node play includes
  it too. On the Proxmox hosts, `host-config init` does the same with
  `00-no-password.conf`.
- **Inference nodes get the host's admins.** Every node play includes, after
  `sshd_keys_only.yml`, `tasks/sudo_by_key.yml` (the same PAM module, sudoers
  drop-in and `sudo_keys.d/%u` line host-config sets up on the hosts, with
  the same rules: visudo; the `pam_agent_auth` filter refuses foreign
  `pam_ssh_agent_auth` lines and any other change; backup first, rescue puts
  it back) and then `tasks/admin_accounts.yml` (accounts and keys from
  `admins.list`; `authorized_keys` written as the user; the managed
  `sudo_keys.d/<user>` file is the node's record, so a removed admin loses
  sudo and login there, and the account is kept). Logic lives in
  `filter_plugins/admin_accounts.py`. A hand setup's shared
  `/etc/security/sudo_keys` is adopted until `node-config nonint drop-shared
  <node>` (`-e drop_shared=true`) retires it, which refuses while a key in it
  is in no one's `sudo_keys.d` file. Never touches the `ansible` user or its
  NOPASSWD sudo, and only reports accounts it didn't make.
- **Cluster admins live in one place: the public roster record.** (These are
  app-level admins by DID, unrelated to the machine admins above.) It sits in the
  `scn_service_did` account's repo and only Corliss writes it. zai-ops stores
  no admin list: `admins.yml` runs Corliss's commands, and the PDS's
  `PDS_ADMIN_DIDS` is read from the roster by `tasks/roster.yml` each time the
  pds play runs, as scn-chat's `ADMIN_DIDS` is each time its play runs.
  Don't add a second list for a new service; derive it.
- **Secrets:** API token in `ansible/group_vars/all/vault.yml` (Ansible Vault,
  git-ignored). Vault password at `/root/.vault_pass` on CT 100 — host root is
  the trust boundary by design.
- **Signing keys are PEMs under `/root/.zai-secrets`, read through one
  lookup.** `query('signing_keys', '<name>')` generates once and returns current
  then previous; services that take JWKs render it with the `private_jwk`
  filter (kid = RFC 7638 thumbprint). Keys already in use are adopted, never
  regenerated. Rotation is `scn-config` → Signing Keys. A new service follows
  `docs/adding-a-service.md`, "A signing key". See ADR-0011.
- **Non-secret shared vars** go in `ansible/group_vars/all/main.yml` (e.g.
  `ct_rootfs_storage`) — never hardcode storage in playbooks, and don't put
  non-secrets in the vault. These are generic *blueprint* defaults only; no
  this-cluster identity lives there.
- **The Proxmox node name is runtime data, not committed.** Like the CTID
  assignments and `cluster_domain`, `proxmox_node_name` lives in the git-ignored
  `inventory/local.yml` — `bootstrap-host.sh` records it from the host's `hostname`
  (via `set-node.yml`), and `scn-config` corrects it (Cluster Settings, where
  the operator sees it as the Proxmox host name). `provision.yml`
  targets it as the `node:` of every API call; a stale value makes `pveproxy`
  proxy each create to a phantom node and time out (HTTP 595). Keeps the
  committed tree host-agnostic (ADR-0001).
- **Native services, no Docker on LXC.** Service containers run under systemd
  directly. CTs are unprivileged with `features: [nesting=1]`.
- **Template:** `debian-13-standard` for all CTs. Template storage `local`,
  rootfs storage `local-lvm` (overridable via `ct_rootfs_storage`). Never pin
  the point release: `pveam` drops old builds from its index, so `bootstrap-host.sh`
  and `provision.yml` both resolve the newest `debian-13-standard_*_amd64` by
  pattern.
- **Inventory is data-driven.** Per-CT create specs (cores/memory/disk/netif)
  live on the host entry in `inventory/hosts.yml`; the create play reads them.
- **CTIDs are assigned once, with `scn-config`.** The blueprint carries a
  *suggested* `default_ctid` per service and nothing else reads it; the
  assignment is runtime data in `inventory/local.yml`, written by `assign.yml`.
  `scn-config` (a whiptail menu patterned on raspi-config, plus `nonint`
  subcommands) is the cluster's front end (inference nodes have their own,
  `node-config`, below); its menu runs in the order a new cluster
  needs it: control node setup (`site.yml`, then `verify-proxmox.yml`) and
  Cluster Settings come before assignment. Cluster Settings is one screen for
  the plain per-cluster values: the domains (`set-domain.yml`, and
  `set-handle-domain.yml` for where member handles go), the membership
  registry's identity (`set-registry.yml`), the Proxmox host name
  (`set-node.yml`) and scn-chat's admin key (`set-scn-chat-key.yml`, a secret
  in `/root/.zai-secrets` because it is minted in the app, not generated). It also runs `provision.yml` per
  service, ordered by `default_ctid` because tier order is dependency order,
  manages cluster admins (`admins.yml`), sets the mail relay
  and the alert recipient (`set-smtp.yml`), the proxy's TLS mode (`set-tls.yml`), the signing keys
  (`rotate-key.yml`) and, under Versions, which release scn-chat and Corliss
  deploy, a tag or `latest` (`set-version.yml`, ADR-0012), and it installs
  the monitoring agents everywhere (`monitor-agent.yml`). A new plain value is a row in Cluster Settings and
  anything with its own flow is a menu entry. Either way it gets a `nonint`
  form and a playbook underneath, never a new `zai-set-*` command.
  The menu never changes a recorded
  assignment: the CTID is the container's VMID and address, so renumbering after
  provisioning strands the old container and its data. `nonint assign-ctid
  --reassign` exists only for correcting a number *before* provisioning. A new
  service gets a `default_ctid` in its tier's range. See ADR-0010.
- **Inference nodes are registered with `node-config`.** An inference node is
  any machine with GPUs CT 100 reaches over SSH as the `ansible` user, bare
  metal or a VM with passed-through cards; corliss-ops never creates the VM or
  touches passthrough. A VM on this cluster's Proxmox host records its `vmid`,
  and `node-vm.yml` (node-config, Configure a VM) owns every setting on that VM,
  today the guest agent and the model share (virtiofs from the host's `models` directory mapping); it reports a needed power-cycle, never does one. `node-config` (same shape as scn-config: whiptail menu +
  `nonint`) is the only writer of a node's config, its entry in
  `inventory/local.yml` via `enroll-inference-node.yml`. `gpu_vendor` puts it
  in `nvidia_nodes` or `intel_xpu_nodes`, and a vendor's playbook targets only
  its group. `node-facts.yml` records what each node runs against its config
  in `/var/lib/corliss-ops/nodes/<node>/` (timestamped, backed up), and
  `node-health.yml` judges that record against the config (GPU count, driver,
  failed units, serving, the monitoring agent's enrolled name). The one
  manual step per node is pasting `node-config nonint print-node-prep`.
  Some production nodes (salmon, GX10, picard) stay hand-built for now. orca
  and owl are fully managed (2026-12-15): an NVIDIA node records its stack
  (`nvidia_stack`: `current`, or `pascal` for cards CUDA 13 dropped; pins in
  `group_vars/nvidia_nodes.yml`), and `nvidia_cuda` then `inference` give it
  a standard base, adopting a hand build rather than replacing it: driver,
  toolkit, llama.cpp at a pinned tag, the `inference@` unit template, the
  `inference` user and `ai` group. **The models are run by hand:** each
  `/etc/inference/<name>.sh` is written by a person, and nothing here writes,
  starts or restarts one (a central instance config is a later design, not a
  list of flags). `nvidia_cuda` refuses an install
  whose apt simulation removes a package, and only a driver change reboots.
  Run a node's roles by tag with `--check` first; a hand-run `inference.yml`
  still takes `--limit`. Each node's llama.cpp API key is kept on CT 100
  (`/root/.zai-secrets/inference_key_<node>`), adopted from the node, never
  regenerated. Every node gets the agent from the
  `monitor_agent` role, last in each node play; the printed install script
  is gone, and `install-monitor-agent.sh` serves only the Proxmox host. Kept apart from scn-config because it manages
  machines over SSH rather than containers over the API. See ADR-0014.
- **Operator commands live in `bin/`, run in place from git.** Every command a
  human runs by hand lives in the repo's `bin/`: one front end per thing
  managed (`scn-config` the cluster, `node-config` inference nodes,
  `host-config` the Proxmox host) plus single-purpose commands (`zai-backup`).
  Each one checks first that it is on the machine it is for and refuses
  otherwise (host-config: not a container, not `/opt/corliss-ops`, `/etc/pve`
  present; the rest: no `/etc/pve`); a new command gets the same guard. On the
  host, `host-config init` puts `bin/` on root's PATH and links
  `/usr/local/sbin/host-config` (for `sudo host-config`). On CT 100 it is put on PATH via
  two hooks — `/etc/profile.d/corliss-ops.sh` for login/ssh shells, and the same
  snippet sourced from `/etc/bash.bashrc` for the interactive *non-login* shell
  `pct enter` gives (profile.d alone leaves `zai-*` not-found there; see Known
  gotchas). Seeded by `bootstrap-host.sh` so a fresh `pct enter` works pre-Ansible,
  re-asserted by the `control_node` role. *Nothing* is copied to `/usr/local/bin`,
  so `git pull` is the whole update story (pull = live; no playbook replay).
  Name them for what they *do*, not the tool underneath (`zai-backup`, not
  `zai-restic`; restic is hidden behind a subcommand dispatch). Roles render only
  the secret/host-specific bits an in-git script can't carry (e.g. creds + IPs in
  `/etc/zai-backup/restic.env`), and symlink — not copy — committed systemd units
  so unit edits are live on pull too. This generalizes the same rule that keeps the
  blueprint number-free: the artifact is the repo, never a deployed copy.

## community.proxmox gotchas

These recur on every new CT. Note the collection is **pinned to >=1.6.0** in
`ansible/requirements.yml`, seeded by `bootstrap-host.sh` and re-asserted by the
`control_node` role — *not* the 1.3.0 bundled with Debian 13's `ansible` 12 (see
the timeout gotcha below):

- **Create needs `api_timeout`, not just `timeout`.** The bundled 1.3.0 passes no
  connection timeout to proxmoxer, so it falls back to a 5s read timeout that the
  LXC-create POST exceeds on a fresh node ("Read timed out. (read timeout=5)").
  `timeout:` only bounds the module's task-wait loop, not the HTTP read — it does
  *not* fix this. The `api_timeout` option that does arrives in 1.6.0; that's why
  the collection is pinned. Both are set in `provision.yml`'s `module_defaults`.
- **Disk must be `storage:size`.** Use `disk: "local-lvm:8"`, never `disk: 8`
  with a separate `storage:` (renders a pathless rootfs → PVE rejects under
  token auth: "Only root can pass arbitrary filesystem paths").
- **Start tasks need `hostname`.** `state: started` with only `vmid` KeyErrors on
  `'name'` for freshly-created CTs ([issue #98]). Pass `hostname:` and add a
  small `retries`/`until` for the post-create race.
- **Systemd 257 wants nesting.** Every CT runs with `nesting=1`: `ct_features`
  for service CTs, `bootstrap-host.sh` for the control node. A change applies at the
  next CT restart.
- **Set `validate_certs: false` explicitly.** Proxmox serves a self-signed cert
  on 8006. <2.0.0 defaults this to false but warns; 2.0.0 flips the default to
  *true*, which would fail every API call. Pinned in `provision.yml`'s
  `module_defaults` and on `verify-proxmox.yml`'s task — not left to the default.

[issue #98]: https://github.com/ansible-collections/community.proxmox/issues/98

## Conventions

- **Idempotency is required.** Re-running a host-config command or any playbook must be
  safe. Guard host-level edits; prefer modules over shell.
- **Validate before declaring done.** YAML must parse; proxy changes run
  `caddy validate`. Don't claim a play works without the `PLAY RECAP` showing
  `failed=0`.
- **Match the surrounding style** — comments explain *why*, not *what*.
