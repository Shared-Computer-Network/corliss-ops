# Operator's guide

How to run an SCN cluster day to day: which command to use where, and how
people get admin access. The reference tables are in
[`docs/README.md`](README.md); the reasoning is in
[ADR-0015](decisions/0015-host-config.md) (admin access) and
[ADR-0014](decisions/0014-node-config.md) (inference nodes).

## The three commands

Each machine type has one front end. Each is a menu (run it with no
arguments) plus `nonint` commands for scripts. Each checks first that it is on
the right machine and refuses to run anywhere else, so running one in the
wrong place does nothing.

| Command | Manages | Runs on | Getting there |
| ------- | ------- | ------- | ------------- |
| `host-config` | The Proxmox host: building CT 100, **machine admins**, the host's monitoring agent | The Proxmox host, as root | `ssh <you>@<host>`, then `sudo host-config` |
| `scn-config` | The cluster: CT 100's setup, settings, containers, **cluster admins**, mail, TLS, signing keys, versions | CT 100 | from the host: `sudo pct enter 100`, then `scn-config` |
| `node-config` | Inference nodes: preparing, registering, health, VM settings, **admin access on the nodes** | CT 100 | from the host: `sudo pct enter 100`, then `node-config` |

They run from git checkouts, so `git pull` is the update. The host and
CT 100 have separate checkouts (`/root/corliss-ops` on the host,
`/opt/corliss-ops` in CT 100), so pull both.

**host-config's menu:**
1. Bootstrap
2. Init Admin Access
3. Add Admin
4. Remove Admin
5. List Admins
6. Test
7. Per-user Keys
8. Publish Admins
9. Monitoring Agent

**node-config's menu:**
1. Prepare a Node
2. Register a Node
3. Nodes
4. Health Check
5. Collect Facts
6. Configure a VM
7. Admin Access
8. Power Limit
9. Remove a Node

**scn-config's menu:**
1. Control Node Setup
2. Cluster Settings
3. Container Assignment
4. Provision Containers
5. Cluster Admins
6. Set SMTP
7. Set TLS
8. Signing Keys
9. Versions
10. Monitoring Agents

`<command> nonint` with no arguments prints the command's `nonint` usage.

## Two kinds of admin

"Admin" means two unrelated things here. Nothing keeps the two lists in step.

| | Machine admin | Cluster admin |
| - | ------------- | ------------- |
| What it is | A Unix account with sudo, by SSH key | A member who can approve members and run the PDS |
| Where it applies | The Proxmox host and the inference nodes. Never inside containers. | Corliss, the PDS and scn-chat |
| Identified by | Account name and SSH key | atproto handle or DID |
| Managed with | `host-config`, then `node-config` | `scn-config` → Cluster Admins |
| Stored in | The host itself: the sudo group and `/etc/security/sudo_keys.d/` | The public roster record that Corliss writes |

The rest of this guide is about machine admins.

## Adding a machine admin

Each person gets one account, the same name everywhere: lowercase letters,
digits and `-`, for example `jsayles`. The account has no password. The
person logs in with their SSH key, and the same key approves their sudo,
through their forwarded agent.

**1. They make a key.**
- **Mac:** [Secretive](https://github.com/maxgoedjen/secretive). Create a key
  with "Require Authentication", type ecdsa-384. Every use is then a Touch ID tap.
- **Other platforms:** Bitwarden's SSH agent (ed25519), or a YubiKey
  (`ssh-keygen -t ed25519-sk`).

They send you the **public** key: one line, starting with its type, for
example `ecdsa-sha2-nistp384 AAAA… jacob@picard`. A private key is never sent,
and host-config refuses one.

**2. On the Proxmox host:**

```bash
sudo host-config nonint add <user>     # paste the key, Enter, then Ctrl-D
```

Take the key only from a channel you trust to be them. host-config doesn't
check where it came from. It shows the key's fingerprint, then:
- creates the account;
- installs the key for login and for sudo;
- reads both back with `ssh-keygen`;
- **publishes the admins to CT 100**, so the nodes can be given them (`publish … done`).

If CT 100 was down and the publish warned, run
`sudo host-config nonint publish-admins` once it is up.

Every Proxmox host has its own admins and its own CT 100, so repeat this on each host they need.

**3. Give them the inference nodes.** In that host's CT 100:

```bash
node-config nonint apply-admins          # every node; or name some: apply-admins q02a q02b
```

Each node's Summary lists the admins it now has, and anything on the node
corliss-ops didn't make (see below).

If the node was set up by hand with a shared `/etc/security/sudo_keys`, the
`sudo_by_key` Summary says so. Once each admin's sudo works there
(`sudo -k; sudo true`, step 5), retire it:

```bash
node-config nonint drop-shared <node>    # refuses while a key in it has no per-user file
```

**4. They set up SSH.** In their `~/.ssh/config`:

```
# The Proxmox hosts: forward the agent, so sudo can ask for a tap.
Host heron ronchamp q02
  ForwardAgent yes

# Inference nodes: no forwarding by default (see "Agent forwarding").
Host q02a q02b
  ForwardAgent no
```

On a Mac with Secretive, add the `IdentityAgent` and `ForwardAgent` socket
lines from the Admin Access notes.

**5. They check, while you're still on the call.**

```bash
ssh <user>@<host>                  # a Touch ID tap to log in
sudo host-config nonint test       # sudo by key through their agent: PASS

ssh -A <user>@<node>
sudo -k; sudo true                 # one Touch ID tap, no password prompt
```

## Removing a machine admin

From **another** admin's session (host-config won't let you remove yourself),
on each host:

```bash
sudo host-config nonint remove <user>    # shows what goes, then asks
```

On the host, their keys and their sudo key file are removed, their sessions
end, and the account is deleted. The home directory is kept. host-config
publishes the shorter list to CT 100. Then, in CT 100:

```bash
node-config nonint apply-admins
```

On each node it reaches, their keys come out of `authorized_keys`, their sudo
key file is deleted, and they leave the sudo group. **Their account is kept.**
Delete it by hand once you're sure: `sudo userdel -r <user>`. Only the keys
corliss-ops installed are removed, never keys the person added themselves.

What this does **not** cover:
- **A node that is off or unreachable** keeps their keys until an
  `apply-admins` reaches it. The first line of a node's Summary, `From: …`,
  says which publish it last got.
- **Someone you no longer trust.** They had root on these machines and could
  have left another way in. Rebuild the nodes from their config (`inference.yml`) and treat the hosts the same way.

## Changing someone's key

On each host, add the new key, then take out the old one:

```bash
sudo host-config nonint add <user>                  # the new key, as above
sudo host-config nonint remove-key <user> <old fp>  # SHA256:… or its last 8 characters
```

`add` puts the new key in next to the old one. `remove-key` takes the old one
out of their login and sudo keys, and keeps the account and their other keys.
`host-config nonint list` shows each key's fingerprint. `remove-key` refuses to
take someone's last key; to take away their access, use `remove`. A session
already logged in with the old key stays open until it ends. Then run
`node-config nonint apply-admins` in CT 100, so the nodes drop the old key too.

## Agent forwarding

Sudo by key works by asking your agent, on your laptop, to sign. So the agent
must be forwarded to the machine you run sudo on. That has a cost: while your
agent is forwarded, root on that machine can ask it to sign other things too.
One of those could be a login to a Proxmox host with your key. Secretive asks
for Touch ID every time, but an attacker can time their request to match the
sudo you just ran.

Inference nodes run more exposed software than the hosts do, so:
- forward to a node (`ssh -A`) only when you need sudo there;
- tap only prompts you just caused, and treat two prompts for one sudo as a warning.

The hosts refuse SSH from the internal network (CT 100 and the service CTs),
but a node on the LAN could still try (ADR-0015).

## If you're locked out

| Of | Way back |
| -- | -------- |
| A Proxmox host | The console: the Proxmox web UI's shell as `root@pam`, or a keyboard. If an edit caused it: `host-config nonint rollback`, then pick the backup. |
| CT 100 | From the host: `sudo pct enter 100`. |
| An inference node | From CT 100: `ssh ansible@<node>`. `ansible` has passwordless sudo, which never asks your agent, and nothing here changes it. |

Keep a second key, a file key or a YubiKey, on every host as recovery.
Secretive's keys can't be copied off the Mac.

## Messages you'll see

| Message | Meaning, and what to do |
| ------- | ----------------------- |
| sudo asks for a password (`[sudo] password for <user>:`) | The key check found no forwarded agent with your key, and fell through to a password you don't have. Reconnect with `ssh -A <node>` (nodes don't forward by default), and check that `ssh-add -l` lists the key host-config has for you. Ctrl-C the prompt. |
| `Login keys not from host-config, left alone: hadsie SHA256:… (ED25519)` | A key in that admin's `authorized_keys` on the node that the host didn't publish: often their old key, from before the node was managed. corliss-ops never installed it, so it never removes it. If it shouldn't be there, take it out on the node, as that user. |
| `jacob (sudo group, HAS A PASSWORD: password sudo)` | An account corliss-ops didn't make, which a password unlocks for sudo. Once the person's own managed account works, remove it by hand. |
| `no admins have been published here yet` | Run `sudo host-config nonint publish-admins` on the host. |
| `admins.list does not match its trailer` | The file in CT 100 was cut short or changed. Publish again from the host. Nothing on the nodes was changed. |
| `<user> already exists with a password` | The node has an account of that name with a password. Lock it on the node (`sudo passwd -l <user>`), then apply again. |
| `CT 100 is '…', not the control node` | This host's control node has another CTID: `host-config nonint publish-admins <ctid>`. |
