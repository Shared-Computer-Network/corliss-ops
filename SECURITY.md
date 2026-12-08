# Security posture

This is infrastructure-as-code for a single-tenant, local-first AI cluster
(and the pilot for COAI, a replicable version of the same model). This
document states the trust model deliberately, rather than leaving it as an
accident of implementation. See [ADR-0004](docs/decisions/0004-vault-trust-boundary.md)
for the full reasoning.

## Trust boundary: the control node, not the vault

The Proxmox API token is stored encrypted (Ansible Vault) in
`ansible/group_vars/all/vault.yml`, and the vault password lives at
`/root/.vault_pass` on the control node (CT 100), `0600`, so Ansible
auto-decrypts. **Vault encryption protects the git repository, not the
running box**: an accidental commit/push of `vault.yml` exposes ciphertext,
not the secret. It does not stop anyone who already has root on CT 100 from
reading the password file and decrypting the vault themselves.

That's intentional. This repo's architecture already treats **Proxmox host
root as game over by design** — host root can `pct exec` into any container,
including CT 100, regardless of vault posture. CT 100 is the real perimeter;
the vault's encryption-at-rest is a git-hygiene control, not a second
security boundary inside the box.

The same posture applies to `/root/.zai-secrets` on CT 100 (the
auto-generated object-store key and restic repository password): plaintext
on the box, `0600`, no manual entry required.

## Other controls in place

- **SSH**: service containers and inference nodes are reached via a root
  `ed25519` key generated on CT 100 and injected at create time — key-only
  login, no passwords.
- **API auth**: the Proxmox API token is scoped to a dedicated `ZaiProvision`
  role (`ansible@pve`), not `root@pam`. Its privileges are one list in
  `ansible/files/bootstrap-host.sh`, set on every run, so widening it is a reviewed change to
  that list, never a hand `pveum` edit. Reading a VM's guest agent
  (`VM.GuestAgent.Audit`) is on it for `node-vm.yml`'s ping; nothing executes
  commands in a guest through the agent.
- **Host key checking**: `ansible.cfg` uses trust-on-first-use
  (`StrictHostKeyChecking=accept-new`) with a pinned `known_hosts`, not
  `host_key_checking=False`.
- **Secrets never touch process argv**: `ansible/files/bootstrap-host.sh` pipes secrets over
  stdin into `pct exec`, since command-line arguments are readable via
  `/proc/<pid>/cmdline` for the life of the process.
- **Internal-only network**: the control node and all service containers
  except the edge proxy sit on `vmbr1` (`10.1.1.0/24`, no uplink) with no LAN
  exposure; the proxy is the only dual-homed container. Operators reach the
  control node with `pct enter` from the host.
- **Edge-blocked paths**: the proxy answers 404 for upstream paths meant only
  for inside the cluster: Corliss's `/admin/` and `/membership/events`, the sync
  relay's `/internal/*`, and the Beszel hub's superuser surfaces.
- **SSH logins**: key-only everywhere Ansible reaches. Root is key-only on
  every machine, the Proxmox hosts included. On CT 100 and the inference nodes,
  `tasks/sshd_keys_only.yml` turns password SSH off for every account
  ([#56](https://github.com/Shared-Computer-Network/corliss-ops/issues/56));
  on the Proxmox hosts, `host-config init` does
  (`/etc/ssh/sshd_config.d/00-no-password.conf`).
- **Admins**: a person's account exists on the Proxmox host and on the
  inference nodes, never in a container, with no password. They log in with
  their SSH key, and sudo is approved by the same key through their forwarded
  agent (`libpam-ssh-agent-auth`); each key approves sudo only for its own
  account once the shared key file is retired. Keys are added on the host by
  pasting, after the fingerprint is read back on a call (`host-config`,
  [ADR-0015](docs/decisions/0015-host-config.md)). The nodes get them only by
  publishing down: the host pushes one checked file into CT 100 and never
  runs anything there or reads from it, and `node-config` applies it. A
  removed admin loses sudo and login on each node at its next apply.
- **Nothing inside the cluster logs in to the host**: `host-config init`
  refuses SSH from `10.1.1.0/24` (`DenyUsers *@10.1.1.0/24`), so CT 100 and
  the service CTs can't even try.

## Accepted risks

- **Agent forwarding to inference nodes.** Sudo by key on a node needs the
  admin's agent forwarded there, and the same key logs in to the Proxmox
  hosts. Root on a compromised node could time a signing request to the
  admin's own sudo and get a Touch-ID-approved login to a host. Covered by
  practice: forward to a node only when you need sudo there, and tap only
  prompts you just caused ([`docs/operators.md`](docs/operators.md#agent-forwarding)).
  Restricting host logins to admin networks was considered and not done: it
  adds a list to keep right and a lockout risk.
- **Revocation on a node is at its next apply**, and can't evict an
  ex-admin who planted access while they had root: rebuild the node.

## What the cluster trusts outside itself

- **GitHub.** The zai-ops checkout on CT 100 runs as root there and on every
  CT once pulled; the autodeploy timer deploys the newest `vX.Y.Z` tag of
  Corliss and scn-chat within five minutes. So whoever can push a tag to
  those repos can reach production. (Admins' SSH keys no longer come from
  GitHub: they are pasted and checked on a call.) Nothing on
  GitHub restricts that today
  ([#55](https://github.com/Z-Space-Society/zai-ops/issues/55)).
- **Package sources.** Debian (and backports for Caddy), PyPI, npm and
  crates.io through each app's lockfile, release tarballs checked by sha256,
  and rustup's installer, fetched unpinned
  ([#60](https://github.com/Z-Space-Society/zai-ops/issues/60)).
- **The edge's certificates and names.** Let's Encrypt issues them; DNS is at
  Cloudflare, DNS-only.

## Recovery

A rebuild is the repo plus restored state: the vault, `/root/.vault_pass`,
`/root/.zai-secrets`, CT 100's SSH key and `inventory/local.yml`, backed up
nightly by `zai-backup`. That backup is on the same disk as everything else, so
it covers losing a container and not losing the host, and restoring it needs
`/root/.zai-secrets` from somewhere other than the backup itself. Nothing puts
those files off the box yet
([#57](https://github.com/Z-Space-Society/zai-ops/issues/57)), and a failing
backup alerts nobody
([#58](https://github.com/Z-Space-Society/zai-ops/issues/58)).

## Upgrade path for stricter deployments

A Steward deployment handling client data may want a stronger posture than
the pilot default. This works today with **zero code changes** — it's an
operational switch:

1. Remove `vault_password_file` from `ansible/ansible.cfg`.
2. Run Ansible interactively with `--ask-vault-pass`; keep the password only
   in a password manager (never written to disk on the control node).

`bootstrap-host.sh` already prints the vault password once, for off-box backup, so
this mode has no bootstrap-side dependency.

## Reporting a vulnerability

Open a [private security advisory](https://github.com/Z-Space-Society/zai-ops/security/advisories/new)
on this repository, or contact the maintainer directly. Please don't open a
public issue for anything that could compromise a running deployment.
