# Family inheritance (`extends`) — Specification Amendment

Status: **Approved** (reviewed 2026-12-29). This file amends
`specs/gen-configs-spec.md` (the source spec for `gen-configs.py`). Where this file
is silent, the base spec applies unchanged. Implementation plans must reference both
files in their `## Source Spec` section.

## 1. Purpose

Add optional **family-level inheritance** to `catalog.yaml` via an `extends` key, so
that closely-related families (e.g. `qwen4-35b-a3b`, `qwen4-35b-a3b-gui`,
`qwen4-35b-a3b-fast`) can share family-level configuration (`set`, `opencode`,
`efforts`, `providers`, `model`, `mmproj`) without re-declaring it.

Motivation (from the design discussion): splitting `qwen4-35b-a3b` into GUI / FAST /
LoRA-variant families removes per-profile duplication, but without inheritance every
new family would have to repeat the base family's `temp`, `top-k`, `top-p`, `min-p`,
`jinja`, spec-draft defaults, `opencode.cost`, and `efforts`. `extends` removes that
duplication.

## 2. Schema changes

### 2.1 New family field: `extends`

| Field | Type | Required | Meaning |
|---|---|---|---|
| `extends` | string | no | `id` of the parent family. The child inherits the parent's configuration as a base layer (Section 3). |

- Single parent only (no multiple inheritance). A list is **not** allowed.
- `extends` is optional; a family without it behaves exactly as today.
- No new top-level keys; no changes to the `profiles` schema (profile-level
  inheritance is explicitly **out of scope**, Section 7).

### 2.2 Schema version

`version` stays `1`. The change is purely additive and backward compatible: a catalog
without `extends` produces byte-identical output to today's generator. Validation
still requires `version == 1`.

### 2.3 New validation: family id uniqueness

Family `id` values must be globally unique (currently only profile ids are checked for
duplicates). Duplicate family ids are fatal (exit `1`). This is required because
`extends` resolves parents by family id.

## 3. Resolution semantics

### 3.1 Inheritance chain

A family may extend another family, which may itself extend another (multi-level).
The generator resolves each family into an **ordered chain** from root-most ancestor
to the family itself:

```
chain(qwen4-35b-a3b-fast) = [qwen4-35b-a3b, qwen4-35b-a3b-fast]
```

Families may be declared in any order: `extends` references are resolved after the
whole `families` list is loaded, not positionally.

### 3.2 Precedence (later wins)

Extends the base spec's Section 4.6 precedence. Full resolution order, with chain
members applied root-most first:

- **llama.cpp params:**
  `llama_defaults` → `chain[0].set` → `chain[1].set` → … → `family.set` →
  `profile.set`.
  Family-level `model` / `mmproj` shortcut fields participate the same way: a
  `model`/`mmproj` set by any chain member (via its `set` or its top-level
  `model`/`mmproj` field) is overridden by later chain members and by `profile.set`.
- **opencode model fields:**
  `chain[0].opencode` → … → `family.opencode` → `profile.opencode`.
- **efforts:** `profile.efforts` → `family.efforts` → nearest ancestor family with
  `efforts`. No global default (unchanged): if no chain member sets `efforts`, the
  model gets no `variants`.
- **providers:** `profile.providers` → `family.providers` → nearest ancestor family
  with `providers` → all defined providers. An explicit empty list is still preserved
  as-is (models.ini-only).

### 3.3 Merge style: shallow at every level (approved decision)

Merges remain **shallow**, identical to today's `merge_dicts`, applied uniformly at
every hop of the chain:

- Nested maps are **replaced wholesale**, never merged key-by-key. If a profile (or
  child family) declares `opencode.modalities`, that block fully replaces any
  `modalities` inherited from an ancestor — inherited keys not re-declared are lost.
- Lists are **replaced wholesale**, never concatenated. A child family's `efforts`
  replaces the parent's list; it is never unioned with it.

Rationale (user decision): with shallow merge, reading one entry tells you the whole
truth for its nested blocks — a profile's `modalities` entry is complete information,
not a partial patch over an invisible inherited base. This keeps the catalog
readable by hand, which the file header explicitly optimizes for.

The same shallow rule already applies to today's `family.set` → `profile.set` merge;
this amendment introduces **no change** to merge style, only to the number of layers.

## 4. Validation rules (additions to base spec Section 7)

Fatal (exit `1`):

- `extends`, when present, must be a non-empty string.
- `extends` must reference an existing family `id`. Unknown parent → error naming the
  child family and the missing parent.
- No family may extend itself.
- **Cycle detection:** walking the `extends` chain must not revisit a family. A cycle
  (e.g. `a extends b`, `b extends a`) → error naming the cycle path.
- Family `id` values must be globally unique (new rule, Section 2.3).

Non-fatal: unchanged (missing `model`/`mmproj`/`lora` paths remain warnings).

## 5. Generator behavior

- Output formats are **unchanged**: `models.ini` sections remain the delta of the
  resolved profile params vs `llama_defaults` (`[*]`); `opencode.json` model entries
  are built from resolved opencode fields exactly as in base spec Section 5.2.
- **Idempotency and stability:** for a catalog with no `extends` keys, generated
  output must be byte-identical to the output of the current implementation.
  Migration of an existing catalog into `extends` families must be verifiable by
  comparing generated output before and after the restructure: identical except
  possibly for **key order within INI sections** (merged profile keys are appended
  after family keys; INI key order carries no semantics for the preset parser).
  Equivalence is checked on parsed sections, not raw bytes.
- Resolution of chains happens once per run in `resolve_profiles`; the resolved
  per-profile record shape is unchanged (extra internal chain data is not emitted).

## 6. Reference example (approved shape)

Restructure of the current `qwen4-35b-a3b` family into base + GUI + FAST. Each LoRA
variant costs one profile block of two lines; each family repeats only its own deltas.

```yaml
families:
  - id: qwen4-35b-a3b
    efforts: [xhigh, high, low, 'off']
    opencode:
      reasoning: true
      tools: true
      cost: { input: 0.2, output: 1.2, cache_write: 0.25 }
    set:
      temp: 1.0
      top-k: 20
      top-p: 0.95
      min-p: 0
      jinja: 'on'
      spec-draft-n-max: 2
      spec-draft-type-k: q8_0
      spec-draft-type-v: q8_0
      spec-draft-ngl: all
      spec-draft-device: Vulkan0
      cache-type-k: q4_0
      cache-type-v: q4_0
      mmproj: /run/host/home/laercio/disks/nvmeData/llm/Qwen4-35B-A3B/mmproj-UD-BF16.gguf
      spec-draft-n-cpu-moe: 0
    profiles:
      - id: Qwen4-35B-A3B-UD-IQ4_XS__GUI
        providers: []
        set:
          spec-type: draft-mtp,ngram-mod
          model: /run/host/home/laercio/disks/nvmeData/llm/Qwen4-35B-A3B/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf
          n-cpu-moe: 99
          moe-cache-mib: 7000
          c: 131072
      - id: Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS
        set:
          model: /run/host/home/laercio/disks/nvmeData/llm/Qwen4-35B-A3B/Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf
          ub: 1024
          b: 1024
          n-cpu-moe: 99
          moe-cache-mib: 8000
          c: 262144
          spec-type: draft-mtp,ngram-mod
        opencode:
          context: 262144

  - id: qwen4-35b-a3b-gui
    extends: qwen4-35b-a3b
    set:
      model: /run/host/home/laercio/disks/nvmeData/llm/Qwen4-35B-A3B/Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf
      spec-draft-model: /run/host/home/laercio/disks/nvmeData/llm/Qwen4-35B-A3B/dflash-Qwen4-35B-A3B-Q8_0.gguf
      spec-type: draft-dflash,ngram-mod
      n-cpu-moe: 99
      moe-cache-mib: 4000
      c: 131072
    opencode:
      context: 131072
    profiles:
      - id: Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS__GUI
      - id: Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS_Spellbreak__GUI
        set:
          lora: /run/host/home/laercio/disks/nvmeData/llm/Qwen4-35B-A3B/Qwen4-35B-A3B-uncensored-spellbreak.gguf
      - id: Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS_AtomicChat__GUI
        set:
          lora: /run/host/home/laercio/disks/nvmeData/llm/Qwen4-35B-A3B/Qwen4-35B-A3B-uncensored-AtomicChat.gguf

  - id: qwen4-35b-a3b-fast
    extends: qwen4-35b-a3b
    set:
      model: /run/host/home/laercio/disks/nvmeData/llm/Qwen4-35B-A3B/Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf
      ub: 1024
      b: 1024
      spec-draft-model: /run/host/home/laercio/disks/nvmeData/llm/Qwen4-35B-A3B/dflash-Qwen4-35B-A3B-Q8_0.gguf
      spec-type: draft-dflash,ngram-mod
      n-cpu-moe: 0
      moe-cache-mib: 0
      c: 131072
    opencode:
      context: 131072
      modalities:
        input: [image, text]
        output: [text]
    profiles:
      - id: Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS__FAST
      # future LoRA variants of FAST cost exactly one block each:
      # - id: Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS_AtomicChat__FAST
      #   set:
      #     lora: /run/host/home/laercio/disks/nvmeData/llm/Qwen4-35B-A3B/Qwen4-35B-A3B-uncensored-AtomicChat.gguf
```

Note the shallow-merge consequence visible in the example: the FAST family declares
`modalities` completely (both `input` and `output`) because a child cannot merge into
an inherited nested block — there is none here, but a profile overriding `modalities`
would have to declare the whole block.

A three-level chain is legal, e.g. `qwen4-35b-a3b-gui` → child `qwen4-35b-a3b-gui-small`
with `extends: qwen4-35b-a3b-gui`, inheriting through both ancestors.

## 7. Out of scope

- **Profile-level `extends`** (a profile inheriting from another profile). Deferred:
  with family inheritance, profiles within a family already share the family `set`,
  so LoRA variants need only `set: { lora: ... }`. Revisit only if a real case
  appears where profiles across *different* families share most config.
- Multiple inheritance / `extends` lists.
- Deep merge of nested `opencode` blocks (explicitly rejected — see 3.3).
- Emitting inheritance metadata into `models.ini` or `opencode.json` (llama.cpp's
  preset parser supports only one inheritance level: `[*]`).

## 8. Acceptance criteria / test expectations

Additions to base spec Section 8:

- A family with `extends` resolves params through the full ancestor chain; the child's
  values override the parent's; unset keys come from the nearest ancestor that defines
  them.
- Multi-level chains (3+ levels) resolve correctly, root-most first.
- `extends` referencing an unknown family → exit `1` with an error naming child and
  missing parent.
- Self-extends (`a extends a`) and cycles (`a extends b`, `b extends a`) → exit `1`
  naming the cycle path.
- Duplicate family ids → exit `1`.
- Shallow-merge behavior verified by test: child family / profile declaring a nested
  block (e.g. `opencode.modalities`) replaces the inherited block wholesale; lists
  (`efforts`, `providers`) are replaced, not concatenated.
- `efforts` / `providers` fallback walks ancestors before falling back to family-less
  defaults (no variants / all providers).
- Regression: a catalog without any `extends` produces byte-identical output to the
  pre-amendment implementation; the migrated `qwen4-35b-a3b` catalog (Section 6)
  produces output identical to the current catalog's output on **parsed sections**
  (verified 2026-12-29: `opencode.json` byte-identical; `models.ini` identical
  except key order within the two sections whose profiles gained a profile-level
  `lora`).
- Idempotency preserved (base spec 5.3).

## 9. Decisions log (approved in design discussion)

1. Family-level `extends` with **multi-level chains** is approved; cycles and unknown
   parents are fatal errors.
2. Merge style stays **shallow at every level** (nested blocks and lists are replaced
   wholesale). Rationale: a single entry must carry complete information for its
   nested blocks; the catalog stays hand-editable and readable.
3. Schema `version` remains `1` (additive, backward-compatible change).
4. Family ids become globally unique (new validation, required by `extends` lookup).
5. Profile-level `extends` is deferred (out of scope until a real use case appears).
6. Migration of `qwen4-35b-a3b` into `qwen4-35b-a3b` + `-gui` + `-fast` (Section 6)
   is the first application, to be validated by diff-free regeneration.
7. (Implemented 2026-12-29) Migration verified on parsed sections: `opencode.json`
   byte-identical; `models.ini` identical except key order within sections where a
   profile-level `lora` is appended after the inherited family keys. Spec §5/§8
   wording updated accordingly (INI key order is not semantic).