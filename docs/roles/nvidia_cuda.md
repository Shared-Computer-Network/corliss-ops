# Role: `nvidia_cuda`

Installs an NVIDIA node's driver and CUDA toolkit, at the exact versions of
the node's stack, on Debian 13 (Trixie).

- **Source:** [`ansible/roles/nvidia_cuda/`](../../ansible/roles/nvidia_cuda/)
- **Applied by:** [`inference.yml`](../../ansible/inference.yml) (`hosts: nvidia_nodes`, `become: true`); alone with `--tags nvidia_cuda`
- **Target:** an NVIDIA inference node (registered with `node-config`, vendor `nvidia`) with a stack recorded, over SSH as the `ansible` user

## Purpose

The [`inference`](inference.md) role builds llama.cpp against a CUDA toolkit
and runs it on the NVIDIA driver. Which driver and toolkit a node gets depends
on its cards, so it is config: the node records a **stack**, and the stacks,
with their exact versions, are in
[`group_vars/nvidia_nodes.yml`](../../ansible/group_vars/nvidia_nodes.yml).

| Stack | Cards | Driver | Toolkit |
| ----- | ----- | ------ | ------- |
| `current` | Turing and newer (orca's 3090s) | NVIDIA's debian13 repository: `nvidia-open` + `cuda-drivers` 620.70.10, held there by NVIDIA's `nvidia-driver-pinning-620.70.10` | `cuda-toolkit-13-5`, the newest 13.5 build, at `/usr/local/cuda-13.5` |
| `pascal` | Pascal (owl's 1080 Ti, salmon) | Debian's `nvidia-driver` 550.163.01, held with `dpkg` | CUDA 12.9.1 from NVIDIA's runfile, toolkit only, at `/usr/local/cuda-12.9` |

Two stacks because CUDA 13 dropped Maxwell, Pascal and Volta, and the 580
branch is the last driver for them. NVIDIA's debian13 repository has neither
580 nor the 12.9 toolkit, so a Pascal node stays on Debian's driver and takes
its toolkit from the runfile.

```bash
node-config nonint set-gpu-stack orca current
node-config nonint set-gpu-stack owl pascal
```

**Nothing is removed, and only the toolkit's build floats.** The driver is
installed at its pinned version. An apt toolkit is installed by name, which
fixes its release (`cuda-toolkit-13-5` is 13.5), so the build within it floats:
point builds are bug fixes the driver supports, needing no reboot and no
llama.cpp rebuild. This is a deliberate gap: the build that ran is in the
facts record, and node-health holds the release. Before installing, the role simulates the install, and if apt
would remove any package the run fails and names them, before anything
changes. Only a driver or kernel-headers change reboots the node. A toolkit
change never does.

## Tasks

| Task | Module | Why |
| ---- | ------ | --- |
| Require a stack for this node | `assert` | No stack, no versions to install. The message says how to record one. |
| Enable `contrib` + `non-free` | `replace` | Trixie's minimal install enables only `main non-free-firmware`; Debian's NVIDIA packages live in contrib/non-free. |
| Download and install NVIDIA's repository keyring | `get_url` (sha256), `apt: deb` | `current` only. The keyring package writes the repository's sources entry and key; checksummed, since it decides what root trusts. |
| Update the APT cache | `apt` | Forced when a component or the keyring changed; otherwise at most hourly. |
| Install curl and mokutil, check Secure Boot | `apt`, `command: mokutil --sb-state`, `assert` | Unsigned NVIDIA modules won't load under Secure Boot: fail before installing a driver that would never load. |
| List the stack's packages | `set_fact` | `name=version` for the driver, then `linux-headers-amd64` and the toolkit's packages by name. |
| Simulate the install | `command: apt-get -s install …` (`check_mode: false`) | What apt would do, as root, without doing it. |
| Refuse an install that would remove packages | `assert` | Any `Remv` line fails the run with the names. This guard is what makes the role safe on a hand-built node. |
| Install the driver and kernel headers | `apt`, notifies `reboot` | The headers metapackage follows `linux-image-amd64`, so DKMS builds the module for every kernel apt installs, including one not yet booted. |
| Install the driver's pinning package | `apt` | `current`: NVIDIA's `nvidia-driver-pinning-<release>` (`pin_packages`), an apt preferences file that holds the driver on its release. Changes no module, so it never reboots. |
| Hold the driver | `dpkg_selections` | `pascal`: so an `apt upgrade` can't move Debian's driver. `current` holds through NVIDIA's pinning package instead. |
| Reboot now if the driver changed | `meta: flush_handlers` | The build after this needs the module loaded. |
| Verify the NVIDIA driver loaded, show the GPUs | `command: nvidia-smi` | Fails the run if the driver doesn't answer. |
| Install the CUDA toolkit | `apt` (`present`) | `current`: `cuda-toolkit-13-5`, the newest 13.5 build on a fresh install, left alone after; `apt-upgrade.yml` moves it on. No reboot. |
| Install the CUDA toolkit from NVIDIA's runfile | `get_url` (sha256), `command: sh <runfile> --silent --toolkit --toolkitpath=…`, `file: absent` | `pascal`: only when the toolkit's `version.json` doesn't already show `runfile_version`. Toolkit only: the runfile's own driver is never installed. |
| Patch the toolkit's math header for glibc 2.41 | `command: getconf GNU_LIBC_VERSION`, `slurp`, `assert`, `copy` (`remote_src`), `replace`, `assert` | `pascal` (a runfile toolkit) on glibc 2.41 or newer, only where the header has the bug. CUDA 12.9's `crt/math_functions.h` declares `sinpi`, `sinpif`, `cospi`, `cospif` without `noexcept` and glibc 2.41 declares them `noexcept(true)`, so no nvcc compile works. Counts the four declarations, patched or not, and fails before changing anything if there aren't four. Keeps the original as `math_functions.h.orig`, adds `noexcept (true)`, then fails unless exactly four are patched. An already patched header is left alone. See Notes. |
| Verify the toolkit | `command: <path>/bin/nvcc --version` | Shows the release in the run's output. |

### Handler

| Handler | Action |
| ------- | ------ |
| `reboot` | `ansible.builtin.reboot` with `nvidia_reboot_timeout` |

## Variables

The stacks are in [`group_vars/nvidia_nodes.yml`](../../ansible/group_vars/nvidia_nodes.yml):

| Key | Meaning |
| --- | ------- |
| `repo_keyring_url`, `repo_keyring_sha256` | NVIDIA's keyring package (`current`). |
| `driver` | Package → exact version. Installed together with `linux-headers-amd64`. |
| `pin_packages` | Package → exact version: a package that holds the driver (`current`), installed apart from it so it never reboots. |
| `hold` | Packages held with `dpkg` after the install. |
| `toolkit.version`, `toolkit.path` | What builds and scripts name: never `/usr/local/cuda`. |
| `toolkit.packages` | Package names (`current`), no versions: the name fixes the release and the build floats. Recorded in the facts (`gpu_stack_packages`), not in `gpu_stack_pins`. |
| `toolkit.runfile_url`, `runfile_sha256`, `runfile_version` | The runfile (`pascal`), and the `version.json` value that means it is installed. |
| `llama_cmake_flags` | Read by the [`inference`](inference.md) role's build. |

`nvidia_stack_def` is the node's stack, and `gpu_stack_pins` its driver's
packages and their versions, which [`node-health.yml`](../../ansible/node-health.yml)
checks. It checks the toolkit by release (`toolkit.version`).

Defined in [`defaults/main.yml`](../../ansible/roles/nvidia_cuda/defaults/main.yml):

| Variable | Default | Meaning |
| -------- | ------- | ------- |
| `nvidia_reboot_timeout` | `300` | Seconds to wait for the node after a reboot. |
| `nvidia_runfile_dir` | `/var/tmp` | Where the runfile is downloaded, then deleted. |

## Dependencies

- Runs before [`inference`](inference.md) in `inference.yml`.
- **Before the first run:**
  - The **`ansible` user, its NOPASSWD sudo and CT 100's key** come from
    `node-config`'s Prepare a node, and the node is registered with vendor
    `nvidia` ([Inference nodes](../README.md#inference-nodes)).
  - **A stack recorded:** `node-config nonint set-gpu-stack <node> <stack>`.
  - **Secure Boot disabled** in firmware (the role asserts it; it can't change
    it). This is a known gap in the sense of
    [ADR-0014](../decisions/0014-node-config.md): a firmware setting no config
    can carry. In a Proxmox VM it is the OVMF setting, not the board's.
  - On Trixie, `systemd-networkd` needs a `.network` file (e.g.
    `/etc/systemd/network/20-wired.network` with `DHCP=yes`) to get an address,
    so the node is reachable at its registered address.

## Verify

```bash
# from CT 100: what a run would change, without changing it
ansible-playbook inference.yml --limit orca --tags nvidia_cuda --check --diff
node-config nonint health orca     # driver sees the GPUs, toolkit release, stack matches the pins
```

## Notes

- **Moving a stack** (a newer driver, or a new toolkit release such as 13.6)
  is an edit to its stack in `group_vars/nvidia_nodes.yml`, run on one node
  with `--check` first. A
  driver change reboots; a toolkit change installs beside the old one, and the
  `inference` role builds a new llama.cpp for it.
- **Routine package upgrades** go through `apt-upgrade.yml`, which never moves
  the driver and does move the toolkit to a newer build of its release. A
  running model keeps the old libraries loaded until it is restarted.
- **`/usr/local/cuda` is never set by the role.** On `current`, apt's
  alternatives point it at the newest toolkit installed, which is harmless
  here: the role and the instance scripts use the stack's path. Anything else
  on the node that uses `/usr/local/cuda` (SwarmUI on orca) moves with it.
- **CUDA 12.9's math header is patched for glibc 2.41**
  (`<toolkit>/targets/x86_64-linux/include/crt/math_functions.h`). Without it,
  the `inference` build stops at CMake's CUDA compiler check ("exception
  specification is incompatible with that of previous function cospi").
  The edit is the one q02b got by hand, `sed -E
  '/^extern/s/((sin|cos)pif?\((double|float) x\));/\1 noexcept (true);/'`, so
  q02b shows no change. `math_functions.h.orig` is the header as the runfile
  installed it: refreshed when an unpatched header is found (a reinstall at
  the same path), never overwritten by a partly patched one. CUDA 13
  (`current`) already declares these with the right specifiers, so it is never
  touched. **glibc 2.42** also declares `rsqrt` and `rsqrtf` (C23), which CUDA
  12.9 declares the same unguarded way. A 2.42 host would need those two
  patched too, and the refuse step would not catch it, since it counts only
  the four. They are left out because no supported NVIDIA OS has 2.42 (Debian
  13 has 2.41). Add them, and make the count six, before a Pascal node moves
  to a newer release.
- The `contrib`/`non-free` edit assumes the classic `/etc/apt/sources.list`
  format. A deb822-only node would need that handled differently.
- Secure Boot is a manual firmware step, like the Proxmox-side prerequisites
  elsewhere in this repo; see the [Known gotchas](../gotchas.md).
