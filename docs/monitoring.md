# Using the system monitor

For cluster admins: how to use the cluster's monitor day to day. It covers what
it shows, how to read it, how alerts reach you, and how to add, remove or fix a
machine. How it is built is in the role docs: [`beszel`](roles/beszel.md) (the
hub) and [`monitor_agent`](roles/monitor_agent.md) (the agents).

Commands marked **CT 100** run on the control node (`pct enter 100` from the
Proxmox host). Commands marked **host** run on the Proxmox host as root.

## What it is

[Beszel](https://beszel.dev) shows every machine in the cluster on one page:
CPU, memory, disk, network, temperatures, systemd services, and the OS updates
waiting on each machine. It also emails an alert when a machine goes down or
runs short of disk or memory.

It lives at `https://monitor.<domain>`, for example
https://monitor.sharedcomputer.network on Heron. On Ronchamp it is reachable
only from CT 100 (`http://10.1.1.123:8090`) until
[#48](https://github.com/Z-Space-Society/zai-ops/issues/48) lands.

There is one row per machine:

| Row | Machine | How its agent gets there |
| --- | ------- | ------------------------ |
| `proxy`, `postgres`, … `beszel` | each service container | automatically, when the container is provisioned |
| `control` | CT 100, the control node | Monitoring Agents in `scn-config` |
| the Proxmox host's name (`heron`) | the Proxmox host | `host-config nonint install-monitor-agent` |
| `mink`, `orca`, … | the inference nodes | `node-config nonint apply-monitor-agent <node>`, or a full `inference.yml` run |

## Signing in

Cluster admins sign in through Corliss: the button under the password form
names the cluster's domain. Anyone not on the admin roster is refused at
Corliss. Your first sign-in creates your user on the hub, and you see every
system.

Removing someone as an admin reaches the hub when it is next provisioned:
`scn-config` → Cluster Admins → Apply does that, and deletes their hub user,
which signs them out.

The password login, `admin@<domain>`, stays as a backup for when Corliss is
down. Its password is on CT 100:

```sh
cat /root/.zai-secrets/beszel_admin_password      # CT 100
```

Rebuilding the hub signs everyone out. Sign in again with the same password.

A sign-in from a new address or browser sends `admin@<domain>` a "Login from a
new location" email. That's the hub's own security notice: if it wasn't you,
tell the other admins and provision `beszel`, which puts the password back.

## Reading the dashboard

Most columns are what they say. Four need a note:

- **The dot before a name** is green when the machine is reporting, and red
  when it has stopped (the agent is down, or the machine is).
- **Updates** counts the packages waiting on that machine. The dot beside it is
  **red** when any of them is a security update, **yellow** when some are
  waiting but none is a security update, and **green** with "Up to date" when
  nothing is waiting. Click a machine to see the list.
- **Agent** is the agent's version. Every agent should match the hub's version,
  in the footer.
- **Services** is the number of systemd units. A failed one sends an alert
  (below).

Two limits of the Updates count:

- **It can be up to a day old.** Each machine refreshes its package lists once a
  day, and the count is taken from those lists. To see the current count for the
  containers and the inference nodes, run the report below.
- **Pinned packages don't show.** Caddy on the `proxy` container is pinned to an
  exact version, so a newer Caddy never shows as waiting, nor does a held
  package of a node's GPU stack. `apt-upgrade.yml`'s summary is the authority
  for pins: it says when the archive has a newer one.

## Acting on pending updates

For the containers, CT 100 itself included, and the inference nodes (**CT 100**):

```sh
cd /opt/corliss-ops/ansible
ansible-playbook apt-upgrade.yml                                         # report only
ansible-playbook apt-upgrade.yml -e upgrade_action=apply --limit redis   # upgrade one
```

Upgrade a few at a time with `--limit`. Upgrading Postgres restarts it under
every app that uses it. The report ends with one line per container, and
`current` means nothing is waiting and no pin is behind. Apply never removes a
package, so if anything is left, it needs a deliberate `apt full-upgrade` on
that container.

On a node, apply refuses if the upgrade would move a package of its GPU stack,
and it never reboots. When a node's line says a reboot is pending and its
drivers are built for the new kernel, reboot it by hand, one node at a time, and
start its models again. If the line says a driver is *not* built, don't reboot:
run the node's vendor role (`inference.yml --limit <node> --check` first).

The Proxmox host is upgraded by hand, with `apt update && apt full-upgrade`.

After an apply that upgraded something, the playbook restarts that machine's
agent, so its row shows the new count straight away. Otherwise the count
updates on the agent's next hourly check, or when you restart the agent on that
machine (`systemctl restart beszel-agent`).

## Alerts

Every machine is watched for:

| Alert | Sends when |
| ----- | ---------- |
| Status | the machine has been down for 5 minutes, and again when it is back |
| Disk | disk use has been over 90% for 10 minutes |
| Memory | memory use has been over 90% for 10 minutes |
| Failed service | any systemd unit has failed, checked every 10 minutes. A unit that failed without ever starting (a failed `Type=oneshot`) is not counted; see [gotchas](gotchas.md) |

**Who gets them:** one address, the alert recipient. Alerts are emailed through
the cluster's mail relay, so they are **off** unless both the relay and the
recipient are set.

**Setting the recipient** (**CT 100**): `scn-config` → Set SMTP → Alert
recipient. Then let it provision the monitoring hub when it offers. Scripted:

```sh
scn-config nonint set-alert-email ops@example.org
scn-config nonint show-smtp          # shows the relay and the recipient
ansible-playbook provision.yml --limit beszel
```

**Changing what is watched:** the list above is `beszel_alerts` in
[`roles/beszel/defaults/main.yml`](../ansible/roles/beszel/defaults/main.yml).
Change it in a pull request, then run Monitoring Agents. Don't change a
threshold in the hub's UI: the next run puts it back. An extra alert you add in
the UI stays, but only you get it, and it isn't rebuilt with the hub.

**Silencing for maintenance:** Settings → Notifications → Quiet Hours in the
hub. Ansible leaves quiet hours alone.

## Adding a machine

Never use "Add System" in the hub. Each kind of machine has its own way in, and
each way also gives the machine its alerts.

- **A new service container:** nothing to do. Provisioning it installs its
  agent.
- **A new cluster:** the containers provisioned before the hub skip their agent,
  with a message saying so. After the last provision, run `scn-config` →
  Monitoring Agents (**CT 100**).
- **The Proxmox host** (**host**):

  ```sh
  git -C /root/corliss-ops pull
  host-config nonint install-monitor-agent    # add the control node's CTID if it isn't 100
  ```

  It reads what it needs from CT 100, ends with `connected to …`, and puts the
  host's alerts on.

- **An inference node:** register it with `node-config` first. A full
  `inference.yml` run on it installs the agent as its last step. To install
  or update only the agent (**CT 100**):

  ```sh
  node-config nonint apply-monitor-agent --check mink   # what it would change
  node-config nonint apply-monitor-agent mink           # the agent, then its alerts
  ```

  It runs `inference.yml --limit mink --tags monitor_agent`, which touches
  nothing else on the node, then puts the node's alerts on. Name each node:
  it never runs on all of them at once. The node reaches the hub through
  `https://monitor.<domain>`, so the public route must be working. On an
  **Intel Max node** the same run also sets up GPU usage and temperatures
  ([below](#intel-max-1100-nodes)), with one agent restart for both. Run it
  again whenever you like: it reports `changed=0` once the node is set up.

- **A node whose agent came from the old printed script** (mink, orca, owl,
  and any other node that ran it): the same command adopts it. It keeps
  the node's row and history, rewrites only the env file and restarts the
  agent once. First check that the node is registered under the name its
  agent enrolled with (**CT 100**):

  ```sh
  node-config nonint collect-facts orca
  ```

  The `beszel-agent:` line should say `fingerprint matches`. If it says `NOT
  the fingerprint`, the agent enrolled as another name: `node-config nonint
  remove orca`, register it again under the name the line shows, and check
  again. Then:

  ```sh
  node-config nonint apply-monitor-agent --check orca   # expect only the env file to change
  node-config nonint apply-monitor-agent orca
  node-config nonint apply-monitor-agent orca           # changed=0
  ```

  This is how orca and owl moved over. It runs only the agent's tasks, never
  the driver or serving roles.

## Intel Max 1100 nodes

An Intel Max node (registered with `node-config` as vendor `intel`) shows
**GPU usage, but not GPU power**, by default. No one source shows both on this card, and Beszel uses only one
per machine:

| Collector | Usage | Power | Set with |
| --------- | ----- | ----- | -------- |
| `intel_gpu_top` (default, `auto`) | yes | no: `intel_gpu_top` prints no power for this card | nothing |
| `intel_sysfs` | always 0%: i915 has no `gpu_busy_percent` here | yes, from i915's energy counters | `node-config nonint set-gpu-collector <node> intel_sysfs` |

After changing the setting, run `node-config nonint apply-monitor-agent <node>`
to apply it (`auto` switches a node back). The two collectors name the GPU differently,
so switching starts a new set of GPU charts, and the old ones stop.

Reading the usage chart: `intel_gpu_top` reports the card's **Compute** engine
class, averaged over the card's compute engines. One llama.cpp stream that
keeps the card fully busy reads about **25%**, not 100%.

**GPU temperatures** are in the Temperature chart, one set per card:

| Sensor | What it is |
| ------ | ---------- |
| `xpu0_gt` | The hottest point in the compute engines (GT). Level Zero Sysman reports this value as the GPU temperature. |
| `xpu0_tile` | The hottest point anywhere on the tile, usually a few degrees above `gt`. |
| `xpu0_hbm` | The hottest memory (HBM) stack. Level Zero Sysman reports this value as the memory temperature. |

The i915 driver reports energy only, not temperatures. So `scn-pvc-temps`
reads them every 10 s from the card's PMT telemetry
(`/sys/class/intel_pmt/telem*/telem`): the same place Intel's Level Zero
Sysman, and so `xpu-smi`, reads them on this card. Beszel reads temperatures
from `/sys/class/hwmon`, so the script writes them into a copy of that,
`/run/scn-sensors`, which the agent reads instead (`SYS_SENSORS`). The copy
links to every real sensor, so the CPU and NVMe temperatures stay. The
dashboard's single temperature is the hottest sensor, which is now usually the
GPU.

If the card stops answering, its `xpu0_*` sensors disappear, rather than
showing an old value. They come back on the next good read.

They read a few degrees under a one-off `xpu-smi stats`. On idle mink, `xpu-smi`
said core 38 °C and memory 35 °C, while `gt`, `tile` and `hbm` said 33, 35 and 33.
Part of the gap is timing: the mirror can be up to 10 s old, and `xpu-smi`
wakes the card as it reads. Use them for trends and alerts, and `xpu-smi` when
a degree matters.

Nothing here polls `xpu-smi`. Polling it every few seconds keeps the card out
of idle (about 60 W instead of 30 to 36 W), and it can hang if the card wedges.
Two things do run all the time, and neither keeps the card awake: `intel_gpu_top`
at Beszel's 3.3 s (the card idled at 28 W on mink), and the PMT read every 10 s,
which is a plain file read. The agent reads temperatures only when the hub asks,
about once a minute, so a shorter interval makes the values fresher, not the
chart finer.

What the play changes on the node (`roles/intel_xpu/tasks/monitor_agent.yml`):

- It installs `intel-gpu-tools`.
- It adds a drop-in, `/etc/systemd/system/beszel-agent.service.d/intel-gpu.conf`.
  This gives the agent `CAP_PERFMON`: Ubuntu's `perf_event_paranoid=4` shuts
  i915's perf counters to everyone else, and without them `intel_gpu_top`
  crashes. The drop-in also sets `SYS_SENSORS=/run/scn-sensors`, starts the
  agent after `scn-pvc-temps`, and sets `GPU_COLLECTOR` when the collector
  isn't `auto`.
- It installs `scn-pvc-temps` (in `/usr/local/sbin`) and its 10 s timer.
- It restarts the agent only when the package or the drop-in changed, through
  the [`monitor_agent`](roles/monitor_agent.md) role's handler. That role runs
  next and installs or updates the agent, so the drop-in is in place before
  the agent's one restart.

It leaves the agent's own unit alone: the unit is the `monitor_agent` role's,
and the drop-in sits beside it.

What this costs, knowingly:

- **The agent can read performance counters system-wide.** `CAP_PERFMON` opens
  `perf_event_open` for the whole machine, not only the GPU's counters:
  profiling of other processes and the kernel. That's the view Ubuntu's
  `perf_event_paranoid=4` closes, and part of what keeps the kernel's
  address layout hidden. Every process the agent starts inherits it. The agent
  talks to the hub over the network, so a flaw in it would hand an attacker
  that view (not root). The narrower grants don't work: a file capability on
  `intel_gpu_top` alone is ignored under the agent's `NoNewPrivileges=true`,
  and lowering `perf_event_paranoid` opens the counters to every user. If
  GPU usage isn't worth it on a node, `set-gpu-collector <node> intel_sysfs`
  doesn't need it, but the drop-in still grants it today.
- **All of the node's temperatures depend on `scn-pvc-temps`,** not only the
  GPU's: the agent reads CPU and NVMe sensors through the same mirror. If the
  timer is disabled or the script removed, the mirror is empty after the next
  reboot and the node shows no temperatures at all. To take it out, delete the
  drop-in's `SYS_SENSORS` line too.
- **The telemetry layout is Intel's, read by offset.** A firmware or driver
  update that changes it should come with a new GUID. The script then finds
  no card and the `xpu0_*` sensors are just missing, with no alert. Values
  outside 1 to 149 °C are dropped, so a layout change shows up as missing data
  rather than wrong numbers.
- **`scn-pvc-temps` runs as root every 10 s**, because the telemetry is
  root-only. Its unit drops every capability, has no network, and can write
  only `/run/scn-sensors`.

## Removing a machine

1. On the machine: `systemctl disable --now beszel-agent`.
2. In the hub, open the row's menu (the `…` at the end) and delete it.

This is the one thing done in the UI. A row for a machine that no longer exists
isn't configuration, so there is nothing for Ansible to keep. If you skip step 1,
the machine comes back on its own.

## Routine operations

| After | Do |
| ----- | -- |
| a `beszel_version` bump (a PR that changes it and the two checksums) | provision `beszel`, run Monitoring Agents, re-run `host-config nonint install-monitor-agent` on the host, and run `node-config nonint apply-monitor-agent <node>` for each inference node |
| a hub rebuild | run Monitoring Agents. The agents come back on their own, and this run puts their alerts back. The metrics history is gone |
| a CT 100 rebuild | run Monitoring Agents, which reinstalls CT 100's own agent |
| a container rebuild | nothing: provisioning reinstalls its agent, and it returns to its old row with its history |
| an inference node rebuild | register it under the same name, then `node-config nonint apply-monitor-agent <node>`: it returns to its old row with its history |

## When something looks wrong

| You see | Check |
| ------- | ----- |
| A row is red (down) | On that machine: `systemctl status beszel-agent`, then `journalctl -u beszel-agent -n 50` |
| A Monitoring Agents run says a host "gets no agent this run" | The hub was not answering. Check the `beszel` row, provision `beszel` if needed, then run it again |
| The Updates count looks stale | On that machine: `systemctl list-timers apt-lists-refresh.timer` (on the host, `pve-daily-update.timer`) |
| No alert email arrives | `scn-config nonint show-smtp` should show a relay and a recipient. Then provision `beszel`. The hub's log names the failure: `ssh root@10.1.1.123 'journalctl -u beszel -n 30 --no-pager'` (**CT 100**) |
| An Intel Max node has no `xpu0_*` temperatures | On the node: `systemctl status scn-pvc-temps.timer`, then `sudo /usr/local/sbin/scn-pvc-temps` (it says why a card gave nothing) and `ls /run/scn-sensors/class/hwmon/`. No `hwmon-xpu0` means the card's PMT telemetry isn't there: `ls /sys/class/intel_pmt/` |
| An Intel Max node has no temperatures at all | The agent reads them from `/run/scn-sensors`. Run `sudo /usr/local/sbin/scn-pvc-temps` on the node to rebuild it, then check `systemctl status scn-pvc-temps.timer` |
| An Intel Max node's GPU usage is flat 0% | On the node: `systemctl show -p AmbientCapabilities beszel-agent` should list `cap_perfmon`. If not, run `node-config nonint apply-monitor-agent <node>` on CT 100. If it does, `systemctl cat beszel-agent \| grep GPU_COLLECTOR` should show nothing: `GPU_COLLECTOR=intel_sysfs` has no usage, see [Intel Max 1100 nodes](#intel-max-1100-nodes). Then `sudo journalctl -u beszel-agent -n 50 \| grep -i gpu` |
| `apply-monitor-agent` fails at "Refuse to re-enroll an inference node under a new name" | The node's agent enrolled under another name than the node is registered with. `node-config nonint collect-facts <node>` shows the name; register the node under it. Nothing on the node was changed |
| `apply-monitor-agent` fails at "Wait for the hub to show this system up" | The agent can't reach `https://monitor.<domain>` from the node. On the node: `journalctl -u beszel-agent -n 50`, and `curl -sI https://monitor.<domain>/api/health` |
| An NVIDIA node shows no GPU | On the node: `command -v nvidia-smi` and `ls -l /dev/nvidia0` (should be `crw-rw-rw-`). The agent runs `nvidia-smi` as `beszel-agent` |
| A machine appears twice | An old row from before a reinstall under another name. Delete the one that is down |
| You can't sign in | `cat /root/.zai-secrets/beszel_admin_password` on CT 100. A provision of `beszel` resets the login if it drifted |
