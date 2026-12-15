# Role: `inference`

Builds llama.cpp for an NVIDIA node's cards and CUDA toolkit, and runs each
model the node serves as an instance of one systemd template,
`inference@<name>`.

- **Source:** [`ansible/roles/inference/`](../../ansible/roles/inference/)
- **Applied by:** [`inference.yml`](../../ansible/inference.yml) (`hosts: nvidia_nodes`, `become: true`), after [`nvidia_cuda`](nvidia_cuda.md); alone with `--tags inference`
- **Target:** an NVIDIA inference node with a stack recorded (`node-config nonint set-gpu-stack`)

## Purpose

An inference node's job is to serve models to the LiteLLM gateway. This role
keeps the convention orca and owl were built with by hand, so it adopts them
rather than replacing them:

- one unit template, `inference@.service`, whose instance `<name>` runs
  `/etc/inference/<name>.sh` as the `inference` user;
- the models in `/srv/ai-models`, the API key in `/etc/inference/llamacpp.key`;
- the `ai` group for the people and apps that read models and configs.

What a node serves is config: its `inference_instances`, set with `node-config
nonint set-instances`. Which llama.cpp it runs is config too:
`llama_cpp_version`, one release tag in the role's defaults, built per node for
its cards' architecture and its stack's toolkit.

## Config

`inference_instances` is a list on the node's entry in `inventory/local.yml`,
written only by `node-config nonint set-instances <node>` (YAML on stdin;
`enroll-inference-node.yml` validates it):

```yaml
- name: qwen38-27b            # the unit is inference@qwen38-27b
  port: 8001
  model: Qwen3.8-27B-Q8_0.gguf   # a file under /srv/ai-models
  args: [--alias, Qwen3.8-27B, -c, "262144", --tensor-split, "1,1", --jinja]
  env: {}                     # exported before llama-server starts
```

Each instance's script is rendered from it:

```bash
export LD_LIBRARY_PATH=<stack toolkit>/lib64
export <env…>
exec /opt/inference/llama.cpp/<tag>-sm<arch>-cu<toolkit>/bin/llama-server \
  -m /srv/ai-models/<model> --host 0.0.0.0 --port <port> \
  --api-key-file /etc/inference/llamacpp.key <args…>
```

`-m`, `--host`, `--port` and `--api-key-file` come from the role, so `args`
holds everything else. A path in `args` (an mmproj, a draft model) is written
in full.

## Tasks

| Task | Module | Why |
| ---- | ------ | --- |
| Require a stack for the build | `assert` | The build and the scripts name the stack's toolkit path; without a stack there is none. |
| Create the `ai` and `inference` groups and the `inference` user | `group`, `user` (system, nologin, `append`) | Adopts the hand-made ones as they are: their ids, and the `ai` group's other members, are left alone. |
| Create the config directory | `file` (`root:ai` 2750) | `/etc/inference`: the scripts and the key. Group `ai` reads it; only root writes. |
| Create the build directories | `file` (root 0755) | `/opt/inference`, its `src/` and `llama.cpp/`. Root-owned, so the binary a service runs can't be changed by the service. |
| Require the model store and each model | `stat`, `assert` | Models are staged by hand (a gap, below). An instance whose file is missing fails the run before anything restarts. |
| Read the GPUs' compute capability, name the build | `command: nvidia-smi`, `set_fact` | `8.6` → `sm86`. The build directory names the release, the architecture and the toolkit, so each combination is its own build. |
| Install the build toolchain | `apt` | `build-essential`, `cmake`, `git`, `ccache`. |
| Build llama.cpp | `git` (tag, depth 1), `shell: cmake` (`creates:`) | Only when that build's `bin/llama-server` is missing. Static (`BUILD_SHARED_LIBS=OFF`), `GGML_CUDA=ON`, the detected architecture, the stack's `nvcc`, and the stack's `llama_cmake_flags`. Installs into its own prefix. |
| Look for the key on CT 100, read it on the node, settle it | `stat` (delegated), `slurp`, `set_fact` | The key's record is CT 100's `/root/.zai-secrets/inference_key_<node>`. A key already on the node is adopted; a node with none gets a generated one. `no_log` throughout. |
| Refuse two different keys | `assert` | Both exist and differ: LiteLLM holds the node's, so overwriting it would cut the node off. Nothing is changed; the operator puts the right one in CT 100's file. |
| Record the node's key on CT 100 | `copy` (delegated, 0600) | First run on a hand-built node: CT 100 learns the key LiteLLM already has. |
| Install the key | `copy` (`root:inference` 0640) | What `--api-key-file` reads. |
| Install the `inference@` unit | `copy` | `files/inference@.service`. Notifies `reload systemd`. |
| Write each instance's script | `template` (`root:ai` 0755) | From `inference_instances`. |
| Enable and start each instance, restart the changed ones | `systemd` | A restart only when its script, the unit or the key changed, and not right after a start. |
| Wait for each instance to answer `/health` | `uri` (retries) | 200 once the model is loaded. A 27B model takes minutes; `inference_health_retries` × `inference_health_delay` is 10 minutes. |
| Report | `find`, `debug` | The build, the instances, and any `/etc/inference/*.sh` no instance owns. |

### Handler

| Handler | Action |
| ------- | ------ |
| `reload systemd` | `systemd: daemon_reload: true` |

## Variables

Defined in [`defaults/main.yml`](../../ansible/roles/inference/defaults/main.yml):

| Variable | Default | Meaning |
| -------- | ------- | ------- |
| `llama_cpp_version` | `v1.1.1` | The llama.cpp release tag every node builds. A bump builds beside the old one; setting it back is the rollback. |
| `llama_cpp_repo` | ggml-org/llama.cpp | Where the tag is fetched from. |
| `inference_instances` | `[]` | Per node, from `node-config nonint set-instances`. |
| `inference_root` | `/opt/inference` | Sources in `src/`, builds in `llama.cpp/`. |
| `inference_etc` | `/etc/inference` | Scripts and the key. |
| `inference_models_dir` | `/srv/ai-models` | Where each instance's `model` is. |
| `inference_key_file` | `/etc/inference/llamacpp.key` | The node's API key. |
| `inference_build_packages` | `build-essential`, `cmake`, `git`, `ccache` | Build toolchain. |
| `inference_health_retries` / `inference_health_delay` | `120` / `5` | How long to wait for `/health` after a start. |

The stack, from [`group_vars/nvidia_nodes.yml`](../../ansible/group_vars/nvidia_nodes.yml),
gives the toolkit's path and version and the build flags (`llama_cmake_flags`:
`GGML_CUDA_FA_ALL_QUANTS` on `current`, `GGML_CUDA_FORCE_MMQ` on `pascal`).

## Dependencies

- [`nvidia_cuda`](nvidia_cuda.md) first, in the same play: the driver for
  `nvidia-smi` and the toolkit for `nvcc`.
- The node's stack (`set-gpu-stack`) and instances (`set-instances`) recorded.
- The models staged in `/srv/ai-models`.

## Verify

```bash
node-config nonint health orca      # each instance active and /health 200
curl -s -H "Authorization: Bearer $(cat /root/.zai-secrets/inference_key_orca)" \
  http://<node>:8001/v1/models      # from CT 100
```

## Notes

- **Known gaps** (ADR-0014):
  - **Models are staged by hand** in `/srv/ai-models`; the role asserts they
    are there. Recording each model's source and checksum is the follow-up.
  - **LiteLLM's routes to the nodes are in its database** (`STORE_MODEL_IN_DB`),
    added in its admin UI, not in this repo.
  - **Old builds stay on disk.** Nothing deletes a build, a source tree or a
    hand-made checkout (`/srv/llama.cpp` on orca, `/opt/inference/llama.cpp-pascal`
    on owl). Delete them by hand once a node runs well on the managed build.
  - **Apps beside the instances are not managed:** SwarmUI on orca, parascribe
    and kokoro on owl. Their scripts in `/etc/inference` show in the report as
    unmanaged, and in the node's facts.
- **Rollback:** set `llama_cpp_version` back and run `--tags inference`. The
  previous build is still there, so nothing rebuilds; the scripts point back at
  it and the instances restart.
- **The CUDA runtime comes from the toolkit at run time** (`LD_LIBRARY_PATH`),
  not from `/usr/local/cuda`, so a node may have more than one toolkit and
  the default can point anywhere.
- The unit has no `PrivateDevices`: it needs `/dev/nvidia*`.
