# ADR-0015: `host-config`, the Proxmox host's front end, and admin access by SSH key

> Status: **Accepted** (2026-12-07). **Amended 2026-12-08**: admins get
> accounts on the inference nodes too (decision 5), and decisions 9 to 11
> were added. **Amended again 2026-12-08**: no fingerprint read-back at
> `add` (decision 5), and a node's shared key file can be retired. Supersedes part of ADR-0008 (the `host/` directory and its
> "never on PATH" rule; the host clone stays). Follows the shape of ADR-0010
> (`scn-config`) and ADR-0014 (`node-config`).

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
   Remove, List, Test, Per-user Keys, Publish Admins) and the host's Monitoring Agent. `host/`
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
   *(Note 2026-12-15: CT 100 no longer wraps it. Inference nodes get the
   agent from the `monitor_agent` role in `inference.yml`
   (`node-config nonint apply-monitor-agent`), and the template is gone.
   The script serves only the host, which is reason enough to keep it here
   with the other scripts host-config runs.)*
5. **Admin access.** A person's account exists on the Proxmox host and on
   the inference nodes, and **never in a container**: CT 100 is
   `sudo pct enter 100` away from the host, and the service CTs are reached
   from CT 100. *(Amended 2026-12-08. As first written this said "only on the
   host", which was meant for containers. A node is a separate machine, often
   bare metal: reaching it only as Ansible's `ansible` user records every
   action as `ansible` rather than as the person, and makes CT 100's key the
   only way in.)* The `github_user` role, `add-github-user.yml` and
   `import-github-user.sh` are deleted. The account has no password. Login is
   by SSH key, password SSH is off (`00-no-password.conf`), and sudo is
   approved by the same key, read from `/etc/security/sudo_keys.d/<user>`. A
   key added is pasted, never fetched. host-config shows its fingerprint;
   where the key came from is the operator's check. *(Until 2026-12-08 the
   operator also typed the fingerprint's last 8 characters as the person read
   them on a call. In practice the call didn't happen, so the check proved
   nothing and was dropped.)*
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
9. **Nothing on the internal network logs in to the host.** CT 100 has no
   business on the host's SSH: everything that runs on the host runs through
   host-config, there. `init` writes
   `/etc/ssh/sshd_config.d/00-no-internal.conf`, `DenyUsers *@10.1.1.0/24`,
   so a container that is broken into can't even try a key or a relayed
   signature. A plain `DenyUsers`, not a `Match` block, which would run on
   into the rest of `sshd_config`. The LAN, and root between cluster peers,
   are not affected. *(2026-12-08)*
10. **The admins reach the nodes by being published down.** `host-config
    nonint publish-admins [ctid]` writes one file, `/var/lib/corliss-ops/admins.list`
    in CT 100, from each sudo member's `sudo_keys.d/<user>`: root-owned, and
    written only by `add`. `authorized_keys` is never the source,
    because its owner can write it. It runs after every `add`, `remove`, `remove-key` and
    `init`, and on its own after CT 100 was down. Trust flows down only: the
    file goes in with `pct push`, and the host runs nothing in CT 100 and reads
    nothing back. The file ends with `# end <count> <sha256>`, so a torn or
    truncated copy is refused rather than read as "these admins were removed".
    It is not a stored admin list (decision 6): it is regenerated from the
    host's record every time, and nothing on the host reads it. zai-backup
    keeps it with CT 100's state. *(2026-12-08)*
11. **node-config applies them.** `node-config nonint apply-admins [node...]`
    (and every `inference.yml` run) runs `tasks/sudo_by_key.yml`, the same
    mechanism as on the host, then `tasks/admin_accounts.yml`. For each listed
    admin: an account with no password (an existing one is adopted only if it
    has no usable password, since PAM would fall through to password sudo),
    the sudo group, their keys appended to `authorized_keys` as the user (so a
    symlink in their home can't turn a root write against the system), and
    `sudo_keys.d/<user>` with exactly their keys, marked as managed. That
    root-owned file is the node's record of what was installed, so nothing is
    lost with CT 100: a key no longer listed comes out of `authorized_keys`,
    and an admin no longer listed loses every key it installed, their sudo key
    file and the sudo group. **The account is kept.** Accounts and key files
    not made this way are reported, never changed. *(2026-12-08)*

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
- **Restrict admin logins on the host to admin networks** (2026-12-08), to
  stop the agent relay below. Rejected: one more list to keep right, and a
  lockout when an admin connects from somewhere new. The relay risk is
  written down instead.
- **CT 100 holding the list, or a record of what each node got.** CT 100 is
  below the host, so the host must never read from it, and a record there is
  lost with a restore from an older backup. The node's own managed key file
  is the record.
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
  not removed by deleting the role. On the nodes, `apply-admins` reports
  them, flagging any with a password (which gives password sudo); they are
  removed by hand, once.
- **The agent relay (accepted).** Sudo by key on a node needs the admin's
  agent forwarded there, and the same key logs in to the Proxmox host. Root on
  a compromised node could time a signing request to the admin's own sudo
  and get a Touch-ID-approved login to the host. Covered by practice, not
  code: forward the agent to a node (`ssh -A`) only when you need sudo there,
  and never tap a prompt you didn't just cause. Two prompts for one sudo are
  a warning sign.
- **Revocation is at the next run.** A node that is off or unreachable keeps
  a removed admin's keys until `apply-admins` reaches it.
- **Revocation can't evict an ex-admin who meant harm.** They had root, so
  they could have planted another way in. The remedy is to rebuild the node
  from its config (ADR-0014).
- **A shared key file still on a node** (a hand setup, like Q01) lets any key
  in it approve sudo for any account until it is retired with
  `node-config nonint drop-shared <node>`. That refuses while any key in the
  file is in no one's `sudo_keys.d` file, so retiring it takes no one's sudo;
  the PAM line goes, then the file, backed up first.
- The host is not in `zai-backup`. host-config's backups are on the host only,
  and are meant for rollback, not disaster recovery.

## References

- `bin/host-config`, `ansible/files/bootstrap-host.sh`,
  `ansible/files/install-monitor-agent.sh`
- `bin/node-config` (`apply-admins`), `ansible/tasks/sudo_by_key.yml`,
  `ansible/tasks/admin_accounts.yml`, `ansible/filter_plugins/pam_agent_auth.py`,
  `ansible/filter_plugins/admin_accounts.py`
- [`docs/operators.md`](../operators.md): adding and removing an admin, step by step
- [`docs/README.md`](../README.md#the-proxmox-host-host-config): The Proxmox host
- The Admin Access spec (SCN Development notes, Projects/Admin Access)
