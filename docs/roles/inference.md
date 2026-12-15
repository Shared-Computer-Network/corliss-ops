# Role: `inference`

The base an NVIDIA node serves models on: llama.cpp built for the node's cards
and CUDA toolkit, the `inference@` unit template, the account and directories
it runs with, and the API key. The models themselves are run by hand.

- **Source:** [`ansible/roles/inference/`](../../ansible/roles/inference/)
- **Applied by:** [`inference.yml`](../../ansible/inference.yml) (`hosts: nvidia_nodes`, `become: true`), after [`nvidia_cuda`](nvidia_cuda.md); alone with `--tags inference`
- **Target:** an NVIDIA inference node with a stack recorded (`node-config nonint set-gpu-stack`)

## Purpose

This role keeps the convention orca and owl were built with by hand, and
adopts what is there rather than replacing it:

- one unit template, `inference@.service`, whose instance `<name>` runs
  `/etc/inference/<name>.sh` as the `inference` user;
- the models in `/srv/ai-models`, the API key in `/etc/inference/llamacpp.key`;
- the `ai` group for the people and apps that read models and configs.

**What a node serves is not managed here.** Each `/etc/inference/<name>.sh`
is written by a person, and names the llama.cpp build it runs. The role never
writes a script, and never enables, starts, stops or restarts an instance. A
central instance config, one that understands the settings and has an
interface for changing them, is a later design; a raw list of flags was tried
and cut (2026-12-15).

## Running a model

```bash
sudoedit /etc/inference/<name>.sh     # set BIN to the managed build, see below
sudo systemctl enable --now inference@<name>
journalctl -u inference@<name> -f
```

A script's shape (owl's `bge-m3.sh`, pointed at a managed build):

```bash
#!/usr/bin/env bash
set -euo pipefail
export LD_LIBRARY_PATH=/usr/local/cuda-12.9/lib64     # the stack's toolkit
export CUDA_VISIBLE_DEVICES=0
BIN=/opt/inference/llama.cpp/v1.1.1-sm61-cu12.9/bin/llama-server
exec "$BIN" -m /srv/ai-models/bge-m3-Q8_0.gguf --host 0.0.0.0 --port 8001 \
  --api-key-file /etc/inference/llamacpp.key --embeddings ...
```

The run's Report names the node's build path. Point `LD_LIBRARY_PATH` at the
stack's toolkit (`/usr/local/cuda-13.5/lib64` on `current`,
`/usr/local/cuda-12.9/lib64` on `pascal`): the build is static, but the CUDA
runtime comes from the toolkit.

## Tasks

| Task | Module | Why |
| ---- | ------ | --- |
| Require a stack for the build | `assert` | The build names the stack's toolkit; without a stack there is none. |
| Create the `ai` and `inference` groups and the `inference` user | `group`, `user` (system, nologin, `append`) | Adopts the hand-made ones as they are: their ids, and the `ai` group's other members, are left alone. |
| Create the config directory | `file` (`root:ai` 2750) | `/etc/inference`: the scripts and the key. Group `ai` reads it; writing a script takes sudo, since the key is there too. |
| Create the build directories | `file` | `/opt/inference` and its `src/` are `root:ai` 2775, the `ai` group's workspace as orca and owl were set up. `llama.cpp/` is root's alone (0755), so only this role changes the builds scripts run. The service writes none of it (`ProtectSystem=strict`). |
| Require the model store | `stat`, `assert` | `/srv/ai-models` must exist. Models are staged by hand (a gap, below). |
| Read the GPUs' compute capability, name the build | `command: nvidia-smi`, `set_fact` | `8.6` → `sm86`. The build directory names the release, the architecture and the toolkit, so each combination is its own build. |
| Install the build toolchain | `apt` | `build-essential`, `cmake`, `git`, `ccache`. |
| Build llama.cpp | `git` (tag, depth 1), `shell: cmake` (`creates:`) | Only when that build's `bin/llama-server` is missing, and not in `--check` (nothing is fetched there). Static (`BUILD_SHARED_LIBS=OFF`), `GGML_CUDA=ON`, the detected architecture, the stack's `nvcc`, and the stack's `llama_cmake_flags`. Installs into its own prefix. |
| Look for the key on CT 100, read it on the node, settle it | `stat` (delegated), `slurp`, `set_fact` | The key's record is CT 100's `/root/.zai-secrets/inference_key_<node>`. A key already on the node is adopted; a node with none gets a generated one. `no_log` throughout. |
| Refuse two different keys | `assert` | Both exist and differ: LiteLLM holds the node's, so overwriting it would cut the node off. Nothing is changed; the operator puts the right one in CT 100's file. |
| Record the node's key on CT 100 | `copy` (delegated, 0600) | First run on a hand-built node: CT 100 learns the key LiteLLM already has. |
| Install the key | `copy` (`root:inference` 0640) | What `--api-key-file` reads. |
| Install the `inference@` unit | `copy` | `files/inference@.service`. Notifies `reload systemd`; restarts nothing. |
| Report | `find`, `command: systemctl list-units`, `debug` | The build path, the key's source, every script and `inference@` unit, and, when the unit or key changed, that running instances need a restart to pick it up. |

### Handler

| Handler | Action |
| ------- | ------ |
| `reload systemd` | `systemd: daemon_reload: true` |

## Variables

Defined in [`defaults/main.yml`](../../ansible/roles/inference/defaults/main.yml):

| Variable | Default | Meaning |
| -------- | ------- | ------- |
| `llama_cpp_version` | `v1.1.1` | The llama.cpp release tag every node builds. A bump builds beside the old one, which stays. |
| `llama_cpp_repo` | ggml-org/llama.cpp | Where the tag is fetched from. |
| `inference_root` | `/opt/inference` | Sources in `src/`, builds in `llama.cpp/`. |
| `inference_etc` | `/etc/inference` | Scripts and the key. |
| `inference_models_dir` | `/srv/ai-models` | The model store. |
| `inference_key_file` | `/etc/inference/llamacpp.key` | The node's API key. |
| `inference_build_packages` | `build-essential`, `cmake`, `git`, `ccache` | Build toolchain. |

The stack, from [`group_vars/nvidia_nodes.yml`](../../ansible/group_vars/nvidia_nodes.yml),
gives the toolkit's path and version and the build flags (`llama_cmake_flags`:
`GGML_CUDA_FA_ALL_QUANTS` on `current`, `GGML_CUDA_FORCE_MMQ` on `pascal`).

## Dependencies

- [`nvidia_cuda`](nvidia_cuda.md) first, in the same play: the driver for
  `nvidia-smi` and the toolkit for `nvcc`.
- The node's stack recorded (`set-gpu-stack`), and `/srv/ai-models` present.

## Verify

```bash
node-config nonint health orca      # every enabled inference@ unit active
node-config nonint collect-facts orca   # each inference@ unit, and which build each script runs
```

## Notes

- **Known gaps** (ADR-0014):
  - **The models are run by hand.** What a node serves is its scripts, not
    config: a rebuilt node gets the base back, and its scripts come from a
    person (or a backup). Health checks only that every enabled
    `inference@` unit is active.
  - **Models are staged by hand** in `/srv/ai-models`.
  - **LiteLLM's routes to the nodes are in its database** (`STORE_MODEL_IN_DB`),
    added in its admin UI, not in this repo.
  - **Old builds stay on disk.** Nothing deletes a build, a source tree or a
    hand-made checkout (`/srv/llama.cpp` on orca, `/opt/inference/llama.cpp-pascal`
    on owl). Delete them by hand once no script names them; the facts show
    which build each script runs.
  - **Apps beside the instances are not managed:** SwarmUI on orca, parascribe
    and kokoro on owl.
- **A new llama.cpp:** bump `llama_cpp_version`, run `--tags inference` (it
  builds beside the current one), then move each script's `BIN` and restart
  that instance when you choose. Rolling back is pointing `BIN` back.
- **A unit or key change** reloads systemd and is reported; running instances
  keep the old one until someone restarts them.
- The unit has no `PrivateDevices`: it needs `/dev/nvidia*`.
