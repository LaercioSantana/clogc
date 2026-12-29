# llamacpp-opencode-generate-config — Specification

Status: **Approved design** (captured from the design discussion). This is the source
spec for the `gen-configs.py` tool. Implementation plans must reference this file in a
`## Source Spec` section.

## 1. Purpose

A single tool (`gen-configs.py`) generates two configuration artifacts from one
source-of-truth catalog (`catalog.yaml`):

- The llama.cpp router preset file (`models.ini`), consumed by
  `llama-server --models-preset`.
- The opencode provider configuration (`opencode.json`), specifically its `provider`
  block.

The catalog removes duplication: a model family is defined once, and its variants
(server configs, quants, uploaders, LoRA, reasoning-effort presets) are expressed as
*deltas*. The generator keeps the model-ID contract consistent across both files.

## 2. Background / constraints (why generation is needed)

- llama.cpp's `--models-preset` INI parser (`common/preset.cpp`) supports exactly one
  inheritance level: the `[*]` global section is merged into every named section. There
  is **no** section-to-section inheritance (`extends` / `include`).
- The INI **section name is the model ID** the router exposes; opencode must use the
  same ID as its model key.
- `opencode.json` has no inheritance for `provider.*.models.*` entries.

A generator driven by a single catalog is therefore the approach that removes
duplication in both files and keeps the ID contract correct.

## 3. Scope

**In scope**

- CLI tool `gen-configs.py` (Python 3, stdlib + PyYAML).
- `catalog.yaml` schema (Section 4).
- Generation of `models.ini` (full rewrite) and patching of `opencode.json`
  (`provider` block only).
- CLI options: `--dry-run`, `--diff`, `--diff-out`, `--backup`, `--check`, logging,
  exit codes (Section 6).

**Out of scope (not approved / future)**

- `--only` selective generation — controlled instead by the `-o` / `-l` paths.
- `--strict`, `--provider`, `--family` filtering.
- Remote / Hugging Face preset support, `--models-dir` integration.
- Global `opencode_defaults` block (optional future extension; family-level
  `opencode` is the approved base).

## 4. Source of truth: `catalog.yaml`

### 4.1 Top-level keys

| Key | Type | Required | Meaning |
|---|---|---|---|
| `version` | int | yes | Schema version; currently `1`. Reserved for future use. |
| `providers` | map | yes | Defined opencode provider blocks. |
| `llama_defaults` | map | yes | Global llama.cpp params, emitted as `[*]`. |
| `families` | list | yes | Model families. |

### 4.2 `providers`

```yaml
providers:
  desktop:
    name: desktop
    npm: "@ai-sdk/openai-compatible"
    baseURL: http://192.168.2.56:8077/v1
  desktop-remote:
    name: desktop-remote
    npm: "@ai-sdk/openai-compatible"
    baseURL: http://100.67.203.40:8077/v1
```

- The map key is the provider reference name; `name` defaults to the key if omitted.
- `baseURL` is required. Extra opencode provider fields are passed through.
- One catalog can populate multiple providers (e.g. `desktop` and `desktop-remote`).
- Catalog providers are patched into `opencode.json` **by provider ID**; providers in
  `opencode.json` that are not defined in the catalog are preserved unchanged (§5.2).

### 4.3 `llama_defaults`

Map of llama.cpp option name → value, emitted verbatim as the `[*]` section. Values are
written as-is (strings / numbers / booleans); the generator preserves quoting where
needed (e.g. `reasoning-budget-message`).

### 4.4 `families`

Each family:

| Field | Type | Meaning |
|---|---|---|
| `id` | string | Family identifier (not necessarily a model ID). |
| `model` | string | Default GGUF path for profiles in this family. |
| `mmproj` | string | Default mmproj path. |
| `providers` | list | Default providers for profiles in this family. |
| `efforts` | list | Optional. Reasoning-effort presets for this family (e.g. `[xhigh, high, low, off]`). Becomes the opencode model entry's `variants`. A profile may override. **There is no global/default `efforts`:** a family that omits it yields models with no `variants`. |
| `set` | map | Shared llama.cpp params, inlined into each profile section. |
| `opencode` | map | Shared opencode model-entry fields (reasoning, tools, cost, limit defaults, etc.). |
| `profiles` | list | The model configurations (see 4.5). |

### 4.5 `profiles`

Each profile:

| Field | Type | Meaning |
|---|---|---|
| `id` | string | **Required.** The model ID. Must equal the INI section name and the opencode model key. Globally unique. |
| `providers` | list | Overrides family `providers`. An explicit empty list (`[]`) marks the profile as **models.ini-only**: it is emitted into `models.ini` but is not exposed under any opencode provider. |
| `set` | map | llama.cpp overrides. May include `model`, `mmproj`, `lora`, and any llama.cpp param. This is how multiple quants / uploaders / LoRA are expressed. |
| `opencode` | map | opencode overrides (`context`, `modalities`, etc.). |
| `efforts` | list | Overrides family `efforts` for this profile. |

A family with no `profiles` is invalid (a family must produce at least one model ID).

### 4.6 Precedence (later wins)

- **llama.cpp params:** `llama_defaults` → `family.set` → `profile.set`.
- **opencode model fields:** `family.opencode` → `profile.opencode`.
- **efforts:** `family.efforts` → `profile.efforts`. No default: if neither sets
  `efforts`, the model gets no `variants`.
- **providers:** `profile.providers` → `family.providers` → all defined providers.
  An explicit empty list (`providers: []`) is preserved as-is (models.ini-only); it is
  never replaced by the family/all-defined fallback.

### 4.7 The ID contract

`profile.id` is the single source of the model ID. It is used as:

- the INI section name in `models.ini`;
- the model key under each provider's `models` in `opencode.json`.

The generator MUST error (exit 1) if two profiles share an `id`, or if an `id` collides
with a provider key/name.

### 4.8 Reference example (approved shape)

```yaml
version: 1

providers:
  desktop:
    name: desktop
    npm: "@ai-sdk/openai-compatible"
    baseURL: http://192.168.2.56:8077/v1
  desktop-remote:
    name: desktop-remote
    npm: "@ai-sdk/openai-compatible"
    baseURL: http://100.67.203.40:8077/v1

llama_defaults:
  flash-attn: on
  cache-type-k: q8_0
  cache-type-v: q8_0
  threads: 14
  device: Vulkan0
  n-gpu-layers: 99
  parallel: 1
  reasoning: on
  reasoning-preserve: on
  mmproj-offload: false
  temp: 1.0
  top-k: 20
  top-p: 0.95
  min-p: 0
  jinja: on

families:
  - id: qwen4-35b-a3b
    model:  /run/host/home/laercio/disks/nvmeData/llm/Qwen4-35B-A3B/Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf
    mmproj: /run/host/home/laercio/disks/nvmeData/llm/Qwen4-35B-A3B/mmproj-UD-BF16.gguf
    providers: [desktop, desktop-remote]
    efforts: [xhigh, high, low, off]
    set:
      cache-type-k: q4_0
      cache-type-v: q4_0
      n-cpu-moe: 99
      spec-type: draft-mtp,ngram-mod
    opencode:
      reasoning: true
      tools: true
      cost: { input: 0.2, output: 1.2, cache_write: 0.25 }
    profiles:
      - id: Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS
        providers: [desktop, desktop-remote]
        set: { c: 262144, ub: 1024, b: 1024, moe-cache-mib: 8000 }
        opencode: { context: 262144 }

      - id: Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS__GUI
        providers: [desktop]
        set:
          c: 131072
          moe-cache-mib: 4000
          spec-draft-model: /run/host/home/laercio/disks/nvmeData/llm/Qwen4-35B-A3B/dflash-Qwen4-35B-A3B-Q8_0.gguf
          spec-type: draft-dflash,ngram-mod
        opencode: { context: 131072 }

      # different QUANT of the same base model -> override `model` in set
      - id: Qwen4-35B-A3B-UD-Q6_K
        set:
          model: /run/host/home/laercio/disks/nvmeData/llm/Qwen4-35B-A3B/Qwen4-35B-A3B-UD-Q6_K.gguf
          c: 262144
        opencode: { context: 262144 }

      # same quant, different UPLOADER + a LoRA -> override `model` + add `lora`
      - id: Qwen4-35B-A3B-UD-Q4_K_M-acme-uncensored
        set:
          model: /run/host/home/laercio/disks/nvmeData/llm/Qwen4-35B-A3B/acme/Qwen4-35B-A3B-UD-Q4_K_M.gguf
          lora:  /run/host/home/laercio/disks/nvmeData/llm/Qwen4-35B-A3B/acme/uncensored-LoRA.gguf
          c: 131072
        opencode: { context: 131072 }

  - id: muse-glimmer-1.5-30b
    model: /run/host/home/laercio/disks/nvmeData/llm/muse-glimmer-1.5/Muse-Glimmer-1.5-30B-UD-IQ3_XXS.gguf
    providers: [desktop]
    efforts: [xhigh, high, medium, low]   # different efforts than qwen4
    set:
      n-gpu-layers: 99
      c: 131072
      temp: 1
      top-k: 64
    opencode:
      reasoning: true
      tools: true
      cost: { input: 0.2, output: 1.2, cache_write: 0.25 }
    profiles:
      - id: Muse-Glimmer-1.5-30B-UD-IQ3_XXS
      - id: Muse-Glimmer-1.5-30B-UD-IQ3_XXS-atomicChat-uncensored
        set:
          lora: /run/host/home/laercio/disks/nvmeData/llm/muse-glimmer-1.5/Muse-Glimmer-1.5-30B-Uncensored-LoRA-AtomicChat.gguf
```

## 5. Generator behavior

### 5.1 `models.ini` (full rewrite)

- Emit `version = 1`.
- Emit `[*]` from `llama_defaults`.
- For each profile (catalog order: families in order, profiles in order), emit
  `[<profile.id>]` containing **only** the keys whose effective value differs from
  `llama_defaults` (delta vs `[*]`). Effective value =
  `merge(llama_defaults, family.set, profile.set)`.
- The generated file is authoritative; hand-written comments in the existing `models.ini`
  are **not** preserved on regeneration (use `--backup` to keep the old file).

### 5.2 `opencode.json` (patch, provider-by-ID)

- Read the existing `opencode.json`; preserve all top-level keys **except** `provider`.
- Patch the `provider` block **by provider ID** — do **not** regenerate it wholesale:
  - For each provider defined in the catalog (`providers`), replace that provider's
    entry (if present) or add it, using the generated block: `npm`, `name`,
    `options.baseURL` (plus any extra provider fields), and `models`.
  - Providers present in `opencode.json` but **absent from the catalog** are left
    untouched (e.g. a hand-maintained `desktop test`).
  - Under `models`, for each profile whose resolved `providers` includes this provider,
    set `models[<profile.id>]`:
    - `name` = `profile.id` (unless overridden in `opencode`).
    - `reasoning`, `tools`, `cost`, `modalities` from merged opencode fields.
    - `limit`: `context` sets both `limit.context` and `limit.input`; `limit.output`
      defaults to `32768` unless overridden.
    - `variants`: built from resolved `efforts` →
      `{ <effort>: { reasoningEffort: <effort> } }`. Emitted **only** when `efforts`
      is non-empty; a family that does not set `efforts` produces models with no
      `variants`.
- The same profile appears under **each** provider in its `providers` list with an
  identical model entry (the `baseURL` differs only at the provider level).
- A profile with an empty `providers` list (models.ini-only) is **not** added to any
  provider's `models`; it appears only in `models.ini`.

### 5.3 Idempotency

Running the generator twice with the same catalog produces identical output (no spurious
diff). This is a testable property and underpins `--check`.

## 6. CLI interface

### 6.1 Options

| Option | Short | Default | Description |
|---|---|---|---|
| `--catalog` | `-c` | `./catalog.yaml` | Path to `catalog.yaml`. |
| `--llamacpp-models` | `-l` | `./models.ini` | Path to `models.ini` to write. |
| `--opencode-config` | `-o` | `~/.config/opencode/opencode.json` | Path to opencode config to patch. |
| `--dry-run` | — | off | Validate + compute, **no writes**; print summary. |
| `--diff` | `-d` | off | Print unified diff to stdout. |
| `--diff-out` | — | stdout | Write diff/patch to a file instead of stdout. |
| `--backup` | — | off | Write a timestamped `<file>.<YYYYMMDD-HHMMSS>.bak` before overwriting (never clobbers a previous backup). |
| `--check` | — | off | Like `--dry-run`; exit non-zero if on-disk differs from generated. |
| `--verbose` | `-v` | off | Verbose logging. |
| `--quiet` | `-q` | off | Suppress summary. |
| `--help` | `-h` | — | Show help. |
| `--version` | — | — | Show version. |

Paths are **optional** (defaults above). Both outputs are always generated (no `--only`);
`-o` / `-l` control where they go.

### 6.2 Write / display truth table

| Invocation | Writes? | Summary | Diff |
|---|---|---|---|
| (default) | yes | yes | no |
| `--dry-run` | no | yes | no |
| `--diff` | yes | yes | yes |
| `--diff --dry-run` | no | yes | yes |

- `--diff` alone **writes and** shows the diff.
- `--diff --dry-run` shows the diff **without** writing (validation / inspection only).
- Summary goes to **stderr**; diff goes to **stdout**, so
  `gen-configs.py -c catalog.yaml --diff --dry-run | patch -p1` works cleanly.
- `--diff-out PATH` writes the diff to PATH instead of stdout.
- `--check` implies no writes; exits `2` if any target file would change.

### 6.3 Diff format

- Unified diff with `a/` and `b/` prefixes (compatible with `patch -p1` and `git apply`).
- One labeled diff per target file (`models.ini`, `opencode.json`).

### 6.4 Exit codes

| Code | Meaning |
|---|---|
| `0` | Success. With `--check`: target files are up to date. |
| `1` | Catalog invalid / validation error / missing required file / duplicate IDs. |
| `2` | `--check` only: changes are pending (files out of date). |

### 6.5 Logging

- Default: concise summary to stderr (files written / would-write, counts of
  models/providers, warnings).
- `-v`: add per-model / per-provider detail.
- `-q`: suppress the summary (diff still emitted to stdout if `--diff`).

## 7. Validation rules

Fatal (exit `1`):

- `catalog.yaml` exists and parses as YAML.
- `version` present and `== 1`.
- `providers` non-empty; each has a resolvable `baseURL`.
- Every profile has a non-empty `id`; IDs are globally unique; no `id` equals a provider
  key/name.
- Every profile resolves to a list of providers; referenced provider keys exist. An
  explicit empty list is allowed and means the profile is **models.ini-only** (emitted
  into `models.ini` but not exposed under any opencode provider).
- `efforts` entries are non-empty strings.
- Every family has at least one profile.

Non-fatal (warning to stderr, generation proceeds):

- A `model` / `mmproj` / `lora` path does not exist on disk. (A future `--strict` could
  make these fatal — out of scope for now.)

## 8. Acceptance criteria / test expectations

- `gen-configs.py -c catalog.yaml --dry-run` validates and reports without writing.
- `gen-configs.py -c catalog.yaml` writes `models.ini` and patches `opencode.json`,
  preserving non-`provider` top-level keys **and** providers in `provider` that are
  not defined in the catalog (patched provider-by-ID).
- `--diff` and `--diff --dry-run` produce unified diffs; piping to `patch -p1` reproduces
  the change.
- Idempotent: a second run yields no diff; `--check` exits `0` when up to date and `2`
  when pending.
- `--backup` creates a timestamped `<file>.<YYYYMMDD-HHMMSS>.bak` before overwriting;
  repeated runs never clobber earlier backups (a numeric suffix is added on collision).
- Duplicate profile IDs → exit `1`.
- Exit codes `0` / `1` / `2` as specified in 6.4.

## 9. Decisions log (approved)

1. Truth table confirmed: `--diff` alone **writes and shows** the diff;
   `--diff --dry-run` shows the diff **without** writing.
2. Paths are optional with defaults: `-c ./catalog.yaml`, `-l ./models.ini`,
   `-o ~/.config/opencode/opencode.json`.
3. Use short options `-o` and `-l` (not `-oc` / `-lc`).
4. No `--only`; both outputs are always generated, controlled by `-o` / `-l`.
5. Implement `--backup` and `--check`.
6. Logging (`-v` / `-q`) and exit codes as specified.
7. Diff format: unified with `a/` / `b/` prefixes to stdout, plus optional `--diff-out`.
8. `opencode.json` is patched **provider-by-ID**: only catalog-defined providers are
   replaced/added; providers present in `opencode.json` but absent from the catalog
   (e.g. `desktop test`) are preserved untouched.
9. `efforts` is an explicit per-family attribute with **no global default**; a family
   that omits `efforts` produces models with no `variants`.
10. A profile may be **models.ini-only** via an explicit empty `providers` list (`[]`):
    it is emitted into `models.ini` but not exposed under any opencode provider. This
    lets models served by llama.cpp but not surfaced to the agent coexist in one catalog.
11. `--backup` writes **timestamped** backups (`<file>.<YYYYMMDD-HHMMSS>.bak`) and never
    clobbers a previous backup; a numeric suffix is appended when generated names collide.

## 10. Future / not in scope

- `--strict` (fatal on missing files / warnings).
- `--provider` / `--family` filtering.
- Global `opencode_defaults` block.
- `--models-dir` integration and Hugging Face presets.