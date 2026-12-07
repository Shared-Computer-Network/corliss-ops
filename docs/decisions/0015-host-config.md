# ADR-0015: `host-config`, the Proxmox host's front end, and admin access by SSH key

> Status: **Accepted** (2026-12-07). Supersedes part of ADR-0008 (the `host/`
> directory and its "never on PATH" rule; the host clone stays). Follows the
> shape of ADR-0010 (`scn-config`) and ADR-0014 (`node-config`).

## Context

The Proxmox host had no front end. Its jobs were loose scripts in `host/`, run
by path: `bootstrap.sh`, `install-monitor-agent.sh`, and
`import-github-user.sh`, which made sudo accounts from GitHub keys with a
temporary password. CT 100 and the inference nodes got the same kind of account
from the `github_user` role.

That model had three problems (the Admin Access spec, December 2026): the sudo
password people type many times a day drifts to an easy one, GitHub is a
dependency anyone who takes over an admin's GitHub account can use, and the
temporary password sits in a message until first login.

On 2026-12-07 Heron and Ronchamp were moved, by hand, to sudo approved by the
admin's SSH key through their forwarded agent (`libpam-ssh-agent-auth`; with
Secretive, a Touch ID tap per use), a shared root-owned key file
`/etc/security/sudo_keys`, and password SSH off. That was a hand edit, which
the prime directive forbids, and the shared file lets any admin's key approve
sudo for any admin's account.

The split between `bin/` and `host/` had also grown by reaction, not design:
`bin/` meant "CT 100's commands" and `host/` "the host's scripts".

## Decision

1. **One front end per thing managed, all in `bin/`.** `scn-config` manages the
   cluster, `node-config` the inference nodes, and `host-config` the Proxmox
   host. They are named for their target, and each has a whiptail menu plus
   `nonint` commands. host-config's rows are Bootstrap, admin access (Init, Add,
   Remove, List, Test, Per-user Keys) and the host's Monitoring Agent. `host/`
   is removed.
2. **Every command checks it is on the right machine, first.** host-config
   refuses in a container (`systemd-detect-virt --container`), when run from
   CT 100's clone (`/opt/corliss-ops`), or with no `/etc/pve`. The CT 100
   commands refuse where `/etc/pve` exists. There is no override flag.
3. **`bin/` is on PATH on both machines.** `host-config init` writes
   `/etc/profile.d/corliss-ops.sh` on the host for root's shells, and links
   `/usr/local/sbin/host-config`, because sudo's `secure_path` ignores
   profile.d. Both point into the clone, so `git pull` is the update, as on
   CT 100.
4. **Scripts host-config runs live in `ansible/files/`.** `bootstrap-host.sh`
   is kept on its own because of its size, and `install-monitor-agent.sh`
   because CT 100 also wraps it for inference nodes
   (`templates/monitor-agent-install.sh.j2`).
5. **Admin access.** A person's account exists only on the host: CT 100 is
   `sudo pct enter 100` away, and the nodes are reached by Ansible's `ansible`
   user. So the `github_user` role, `add-github-user.yml` and
   `import-github-user.sh` are deleted. The account has no password. Login is
   by SSH key, password SSH is off (`00-no-password.conf`), and sudo is
   approved by the same key, read from `/etc/security/sudo_keys.d/<user>`. A
   key added is pasted, never fetched, and the operator types the last 8
   characters of its fingerprint as the person reads them on a call.
6. **No stored admin list.** The sudo group, `authorized_keys` and the sudo key
   files are the record, and the journal (`-t host-config`) is the audit
   trail. The only state host-config keeps is backups of the files it edits.
7. **PAM and sudoers are never edited unchecked.** sudoers: `visudo -cf` on
   the new file, then `visudo -c`, put back on failure. PAM, which has no
   validator: the edit may change nothing but its `pam_ssh_agent_auth` lines,
   they must sit directly above `@include common-auth`, and an unknown
   `pam_ssh_agent_auth` line stops it. sshd: `sshd -t`, then `try-restart`.
   Each file is backed up first and written by temp file plus rename, and
   `rollback` restores a run.
8. **The shared key file is retired only once per-user files are proven.**
   Whether `libpam-ssh-agent-auth` 0.10.3 expands `%u` was not verified when
   this was decided. (It does: proven on Ronchamp the same day with
   0.10.3-11, and Ronchamp's shared file is retired.) `init` puts the per-user line above the shared one (a failed per-user check
   falls through, so nothing breaks). `prove-peruser` tests it with the
   per-user line alone (pass with the admin's own file, fail with the same key
   under another name), behind a 10-minute restore timer. `drop-shared`
   removes the shared line, checks sudo by key at once, and puts everything
   back if that fails. Ronchamp first, then Heron.

## Options weighed and rejected

- **Keep `host/`, add `host/scn-admin`.** A second folder rule ("where it
  runs") for one tool, run by path. The guard in each command enforces where
  it runs better than a directory does.
- **A separate admin tool beside a host setup tool.** Bootstrap and admin
  access are both "configure this host"; splitting setup from administration
  doesn't fit how node-config already works.
- **Keys from the admin's PDS now** (`sh.tangled.publicKey`, pinned by DID and
  `at://` URI, revoked by a sync timer). This is the spec's end state, but it
  needs a per-host record of pinned keys, with a home and a backup story. It
  is deferred to a follow-up issue so the MVP stores nothing.
- **Fold `install-monitor-agent.sh` into host-config.** It would leave two
  copies, because the inference-node installer embeds this file verbatim.

## Consequences

- A rebuilt host gets admin access back from the repo: `init`, then `add` for
  each person. Nothing is set up by hand.
- Each admin's key approves sudo only for their own account, once
  `drop-shared` has run.
- There is no password fallback for sudo. If the agent isn't forwarded, sudo
  fails; break-glass is the host console. Keep a second key on every host (a
  file key or YubiKey) as recovery.
- Accounts the `github_user` role made on CT 100 and the inference nodes are
  not removed by deleting the role. They are found with `getent group sudo`
  and cleaned up once.
- The host is not in `zai-backup`. host-config's backups are on the host only,
  and are meant for rollback, not disaster recovery.

## References

- `bin/host-config`, `ansible/files/bootstrap-host.sh`,
  `ansible/files/install-monitor-agent.sh`
- [`docs/README.md`](../README.md#the-proxmox-host-host-config): The Proxmox host
- The Admin Access spec (SCN Development notes, Projects/Admin Access)
