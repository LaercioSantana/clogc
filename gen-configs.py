#!/usr/bin/env python3
"""gen-configs.py — generate llama.cpp ``models.ini`` and patch opencode's
``opencode.json`` from a single ``catalog.yaml`` source of truth.

See ``specs/gen-configs-spec.md`` for the full specification.

Quick start:
    gen-configs.py -c catalog.yaml --dry-run          # validate, no writes
    gen-configs.py -c catalog.yaml --diff --dry-run   # validate + show diff
    gen-configs.py -c catalog.yaml                    # write both targets
    gen-configs.py -c catalog.yaml --check            # exit 2 if out of date

Exit codes: 0 = ok (with --check: up to date); 1 = catalog/validation/file
error; 2 = --check with pending changes.
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import sys
from datetime import datetime
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - environment guard
    sys.stderr.write("gen-configs: PyYAML is required (pip install pyyaml)\n")
    sys.exit(1)

TOOL_VERSION = "0.2.0"
CATALOG_SCHEMA_VERSION = 1
DEFAULT_LIMIT_OUTPUT = 32768
DEFAULT_NPM = "@ai-sdk/openai-compatible"


class CatalogError(Exception):
    """Fatal catalog / validation error -> exit code 1."""


# --------------------------------------------------------------------------
# Catalog loading & validation
# --------------------------------------------------------------------------

def load_catalog(path: str) -> dict:
    p = Path(path)
    if not p.is_file():
        raise CatalogError(f"catalog not found: {path}")
    try:
        with p.open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
    except yaml.YAMLError as exc:
        raise CatalogError(f"catalog is not valid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise CatalogError("catalog must be a mapping at the top level")
    return data


def validate_catalog(cat: dict) -> None:
    """Raise CatalogError on any fatal condition (spec section 7)."""
    version = cat.get("version")
    if version != CATALOG_SCHEMA_VERSION:
        raise CatalogError(
            f"catalog 'version' must be {CATALOG_SCHEMA_VERSION} (got {version!r})"
        )

    providers = cat.get("providers")
    if not isinstance(providers, dict) or not providers:
        raise CatalogError("'providers' must be a non-empty mapping")
    for pname, pcfg in providers.items():
        if not isinstance(pcfg, dict):
            raise CatalogError(f"provider '{pname}' must be a mapping")
        if not pcfg.get("baseURL"):
            raise CatalogError(f"provider '{pname}' is missing 'baseURL'")

    llama_defaults = cat.get("llama_defaults")
    if not isinstance(llama_defaults, dict):
        raise CatalogError("'llama_defaults' must be a mapping")

    families = cat.get("families")
    if not isinstance(families, list) or not families:
        raise CatalogError("'families' must be a non-empty list")

    provider_names = set(providers.keys())
    seen_ids: set[str] = set()
    fam_by_id: dict[str, dict] = {}

    for fam in families:
        if not isinstance(fam, dict):
            raise CatalogError("each family must be a mapping")
        fam_id = fam.get("id")
        if not isinstance(fam_id, str) or not fam_id.strip():
            raise CatalogError("each family needs a non-empty string 'id'")
        if fam_id in fam_by_id:
            raise CatalogError(f"duplicate family id: '{fam_id}'")
        fam_by_id[fam_id] = fam
        profiles = fam.get("profiles")
        if not isinstance(profiles, list) or not profiles:
            raise CatalogError(f"family '{fam_id}' must have at least one profile")

        for prof in profiles:
            if not isinstance(prof, dict):
                raise CatalogError(f"family '{fam_id}': each profile must be a mapping")
            pid = prof.get("id")
            if not isinstance(pid, str) or not pid.strip():
                raise CatalogError(f"family '{fam_id}': each profile needs a non-empty string 'id'")
            if pid in seen_ids:
                raise CatalogError(f"duplicate profile id: '{pid}'")
            if pid in provider_names:
                raise CatalogError(f"profile id '{pid}' collides with a provider name")
            seen_ids.add(pid)

            # Providers: profile -> family -> all defined. An explicit empty
            # list marks the profile as *models.ini-only*: it is emitted into
            # models.ini but is not exposed under any opencode provider.
            prof_providers = prof.get("providers")
            if prof_providers is None:
                prof_providers = fam.get("providers")
            if prof_providers is None:
                prof_providers = list(providers.keys())
            if not isinstance(prof_providers, list):
                raise CatalogError(f"profile '{pid}': 'providers' must be a list")
            for pp in prof_providers:
                if pp not in providers:
                    raise CatalogError(
                        f"profile '{pid}' references unknown provider '{pp}'"
                    )

            # efforts: profile -> family (may be absent).
            efforts = prof.get("efforts")
            if efforts is None:
                efforts = fam.get("efforts")
            if efforts is not None:
                if not isinstance(efforts, list):
                    raise CatalogError(f"profile '{pid}': 'efforts' must be a list")
                for e in efforts:
                    if not isinstance(e, str) or not e.strip():
                        raise CatalogError(
                            f"profile '{pid}': efforts entries must be non-empty strings"
                        )

    # Family inheritance (family-extends-spec §4): extends must reference an
    # existing family, must not be self, and chains must be acyclic.
    for fam in families:
        fam_id = fam["id"]
        ext = fam.get("extends")
        if ext is None:
            continue
        if not isinstance(ext, str) or not ext.strip():
            raise CatalogError(f"family '{fam_id}': 'extends' must be a non-empty string")
        if ext == fam_id:
            raise CatalogError(f"family '{fam_id}' cannot extend itself")
        if ext not in fam_by_id:
            raise CatalogError(f"family '{fam_id}' extends unknown family '{ext}'")
        seen: set[str] = {fam_id}
        cur = ext
        while cur is not None:
            if cur in seen:
                raise CatalogError(
                    f"family '{fam_id}' has a circular 'extends' chain (cycle at '{cur}')"
                )
            seen.add(cur)
            cur = fam_by_id[cur].get("extends")


# --------------------------------------------------------------------------
# Resolution
# --------------------------------------------------------------------------

def merge_dicts(*dicts) -> dict:
    """Shallow-merge mappings, later wins; key order follows first occurrence."""
    out: dict = {}
    for d in dicts:
        if d:
            out.update(d)
    return out


def family_llama_base(fam: dict) -> dict:
    """Family-level llama params: ``set`` plus ``model``/``mmproj`` defaults."""
    base = dict(fam.get("set") or {})
    if fam.get("model") is not None and "model" not in base:
        base["model"] = fam["model"]
    if fam.get("mmproj") is not None and "mmproj" not in base:
        base["mmproj"] = fam["mmproj"]
    return base


def family_chain(fam_by_id: dict, fam: dict) -> list[dict]:
    """Ancestor chain for a family, root-most first, the family itself last.

    Validation guarantees extends targets exist and are acyclic; the visited
    set keeps resolution total even if that invariant were ever broken.
    """
    chain: list[dict] = []
    seen: set[str] = set()
    cur = fam
    while cur is not None:
        if cur["id"] in seen:
            raise CatalogError(f"circular 'extends' chain at family '{cur['id']}'")
        seen.add(cur["id"])
        chain.append(cur)
        ext = cur.get("extends")
        cur = fam_by_id.get(ext) if ext else None
    chain.reverse()
    return chain


def resolve_profiles(cat: dict) -> list[dict]:
    """Flatten families into resolved profile records (catalog order preserved).

    With family ``extends`` (family-extends-spec §3), each family resolves
    through its ancestor chain root-most first. Merges stay shallow at every
    level: nested blocks and lists are replaced wholesale, later wins.
    """
    llama_defaults = cat["llama_defaults"]
    all_providers = list(cat["providers"].keys())
    fam_by_id = {fam["id"]: fam for fam in cat["families"]}
    resolved: list[dict] = []

    for fam in cat["families"]:
        chain = family_chain(fam_by_id, fam)

        fam_base: dict = {}
        fam_opencode: dict = {}
        for member in chain:
            fam_base = merge_dicts(fam_base, family_llama_base(member))
            fam_opencode = merge_dicts(fam_opencode, member.get("opencode") or {})

        for prof in fam["profiles"]:
            llama = merge_dicts(llama_defaults, fam_base, prof.get("set") or {})

            opencode = merge_dicts(fam_opencode, prof.get("opencode") or {})

            efforts = prof.get("efforts")
            if efforts is None:
                for member in reversed(chain):
                    if member.get("efforts") is not None:
                        efforts = member["efforts"]
                        break

            providers = prof.get("providers")
            if providers is None:
                for member in reversed(chain):
                    if member.get("providers") is not None:
                        providers = member["providers"]
                        break
            if providers is None:
                providers = all_providers

            resolved.append({
                "id": prof["id"],
                "family": fam["id"],
                "llama": llama,
                "opencode": opencode,
                "efforts": efforts,
                "providers": providers,
            })
    return resolved


# --------------------------------------------------------------------------
# Value formatting (INI)
# --------------------------------------------------------------------------

def format_value(value) -> str:
    """Render a catalog value as an INI scalar.

    - bool   -> ``on`` / ``off``
    - int    -> integer literal
    - float  -> ``repr`` (preserves ``1.0`` vs ``1`` distinction via int/float)
    - str    -> verbatim (quoting is the catalog's responsibility, e.g.
                ``reasoning-budget-message`` keeps its surrounding quotes)
    """
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    return str(value)


def section_delta(effective: dict, defaults: dict) -> dict:
    """Keys whose effective value differs from ``llama_defaults`` (the ``[*]``)."""
    out: dict = {}
    for key, value in effective.items():
        if key not in defaults or defaults[key] != value:
            out[key] = value
    return out


# --------------------------------------------------------------------------
# models.ini generation
# --------------------------------------------------------------------------

def generate_models_ini(cat: dict, profiles: list[dict]) -> str:
    defaults = cat["llama_defaults"]
    lines: list[str] = ["version = 1", "", "[*]"]
    for key, value in defaults.items():
        lines.append(f"{key} = {format_value(value)}")

    for prof in profiles:
        lines.append("")
        lines.append(f"[{prof['id']}]")
        for key, value in section_delta(prof["llama"], defaults).items():
            lines.append(f"{key} = {format_value(value)}")

    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
# opencode provider block
# --------------------------------------------------------------------------

def build_model_entry(prof: dict) -> dict:
    oc = prof["opencode"]
    entry: dict = {}
    entry["name"] = oc.get("name", prof["id"])
    if "reasoning" in oc:
        entry["reasoning"] = oc["reasoning"]
    if "tools" in oc:
        entry["tools"] = oc["tools"]

    limit: dict = {}
    context = oc.get("context")
    if context is not None:
        limit["context"] = context
        limit["input"] = oc.get("input", context)
    if "output" in oc:
        limit["output"] = oc["output"]
    elif context is not None:
        limit["output"] = DEFAULT_LIMIT_OUTPUT
    if limit:
        entry["limit"] = limit

    if "modalities" in oc:
        entry["modalities"] = oc["modalities"]
    if "cost" in oc:
        entry["cost"] = oc["cost"]

    efforts = prof.get("efforts")
    if efforts:
        entry["variants"] = {e: {"reasoningEffort": e} for e in efforts}
    return entry


def build_provider_block(cat: dict, profiles: list[dict]) -> dict:
    providers_out: dict = {}
    for pname, pcfg in cat["providers"].items():
        block: dict = {
            "npm": pcfg.get("npm", DEFAULT_NPM),
            "name": pcfg.get("name", pname),
            "options": {"baseURL": pcfg["baseURL"]},
        }
        models: dict = {}
        for prof in profiles:
            if pname in prof["providers"]:
                models[prof["id"]] = build_model_entry(prof)
        block["models"] = models
        # Pass through any extra provider fields (other than the handled ones).
        for key, value in pcfg.items():
            if key not in ("npm", "name", "baseURL"):
                block[key] = value
        providers_out[pname] = block
    return providers_out


def patch_opencode(existing: dict, provider_block: dict) -> dict:
    """Merge catalog providers into the existing ``provider`` block by provider ID.

    - Providers defined in the catalog are replaced (if present) or added.
    - Providers present in ``opencode.json`` but absent from the catalog are
      preserved unchanged (e.g. a hand-maintained ``desktop test``).
    - All other top-level keys are preserved (order kept).
    """
    out = dict(existing)
    providers = dict(out.get("provider") or {})
    providers.update(provider_block)
    out["provider"] = providers
    return out


def render_json(obj) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False) + "\n"


# --------------------------------------------------------------------------
# Diff / IO helpers
# --------------------------------------------------------------------------

def read_text(path: Path) -> str | None:
    return path.read_text(encoding="utf-8") if path.is_file() else None


def backup_path_for(path: Path, when: datetime | None = None) -> Path:
    """Timestamped backup path ``<path>.<YYYYMMDD-HHMMSS>.bak``.

    Never clobbers an existing backup: if the generated name is already taken
    (e.g. two runs within the same second), a numeric suffix is appended.
    """
    ts = (when or datetime.now()).strftime("%Y%m%d-%H%M%S")
    candidate = Path(f"{path}.{ts}.bak")
    n = 1
    while candidate.exists():
        candidate = Path(f"{path}.{ts}-{n}.bak")
        n += 1
    return candidate


def compute_diff(old: str | None, new: str, name: str) -> str:
    old_lines = old.splitlines(keepends=True) if old is not None else []
    new_lines = new.splitlines(keepends=True)
    return "".join(
        difflib.unified_diff(old_lines, new_lines, fromfile=f"a/{name}", tofile=f"b/{name}")
    )


def collect_warnings(profiles: list[dict]) -> list[str]:
    """Non-fatal warnings for model/mmproj/lora paths that do not exist."""
    warnings: list[str] = []
    for prof in profiles:
        for key in ("model", "mmproj", "lora"):
            value = prof["llama"].get(key)
            if isinstance(value, str) and value and not Path(value).exists():
                warnings.append(f"profile '{prof['id']}': {key} path not found: {value}")
    return warnings


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="gen-configs",
        description="Generate llama.cpp models.ini and patch opencode.json from catalog.yaml.",
    )
    parser.add_argument("-c", "--catalog", default="./catalog.yaml", metavar="PATH",
                        help="path to catalog.yaml (default: ./catalog.yaml)")
    parser.add_argument("-l", "--llamacpp-models", default="./models.ini", metavar="PATH",
                        help="path to models.ini to write (default: ./models.ini)")
    parser.add_argument("-o", "--opencode-config", default="~/.config/opencode/opencode.json",
                        metavar="PATH",
                        help="path to opencode.json to patch (default: ~/.config/opencode/opencode.json)")
    parser.add_argument("--dry-run", action="store_true",
                        help="validate and compute without writing; print summary")
    parser.add_argument("-d", "--diff", action="store_true",
                        help="print unified diff (a/ b/ prefixes) to stdout")
    parser.add_argument("--diff-out", metavar="PATH", default=None,
                        help="write the diff to PATH instead of stdout")
    parser.add_argument("--backup", action="store_true",
                        help="write a timestamped <file>.bak before overwriting")
    parser.add_argument("--check", action="store_true",
                        help="like --dry-run; exit 2 if any target would change")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="verbose logging")
    parser.add_argument("-q", "--quiet", action="store_true",
                        help="suppress the summary")
    parser.add_argument("--version", action="version", version=f"gen-configs {TOOL_VERSION}")
    return parser.parse_args(argv)


def emit_summary(args, targets, changed, profiles, cat, warnings) -> None:
    """Concise summary to stderr (spec 6.5)."""
    verb = "would write" if (args.dry_run or args.check) else "wrote"
    print(f"gen-configs: {verb} {len(changed)}/{len(targets)} target file(s)", file=sys.stderr)
    for path, _ in targets:
        state = "changed" if path in changed else "up to date"
        print(f"  {path}: {state}", file=sys.stderr)
    print(
        f"  {len(profiles)} profiles / {len(cat['families'])} families / "
        f"{len(cat['providers'])} providers",
        file=sys.stderr,
    )
    if args.verbose:
        for prof in profiles:
            print(
                f"  [{prof['id']}] family={prof['family']} providers={','.join(prof['providers'])} "
                f"efforts={prof['efforts'] or '-'}",
                file=sys.stderr,
            )
    for warning in warnings:
        print(f"gen-configs: warning: {warning}", file=sys.stderr)


def main(argv=None) -> int:
    args = parse_args(argv)
    no_write = args.dry_run or args.check
    want_diff = args.diff or args.diff_out is not None

    try:
        cat = load_catalog(args.catalog)
        validate_catalog(cat)
    except CatalogError as exc:
        sys.stderr.write(f"gen-configs: error: {exc}\n")
        return 1

    profiles = resolve_profiles(cat)
    models_ini_content = generate_models_ini(cat, profiles)
    provider_block = build_provider_block(cat, profiles)

    oc_path = Path(os.path.expanduser(args.opencode_config))
    existing_oc_text = read_text(oc_path)
    if existing_oc_text is None:
        sys.stderr.write(f"gen-configs: error: opencode config not found: {oc_path}\n")
        return 1
    try:
        existing_oc = json.loads(existing_oc_text)
    except json.JSONDecodeError as exc:
        sys.stderr.write(f"gen-configs: error: opencode config is not valid JSON: {exc}\n")
        return 1
    opencode_content = render_json(patch_opencode(existing_oc, provider_block))

    ini_path = Path(os.path.expanduser(args.llamacpp_models))
    targets = [(ini_path, models_ini_content), (oc_path, opencode_content)]

    changed: list[Path] = []
    diff_chunks: list[str] = []
    for path, content in targets:
        old = read_text(path)
        if old != content:
            changed.append(path)
        if want_diff:
            diff_chunks.append(compute_diff(old, content, path.name))

    if not no_write:
        for path, content in targets:
            old = read_text(path)
            if old == content:
                continue
            if args.backup and old is not None:
                backup_path_for(path).write_text(old, encoding="utf-8")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")

    if want_diff:
        diff_text = "".join(diff_chunks)
        if args.diff_out:
            Path(args.diff_out).write_text(diff_text, encoding="utf-8")
        else:
            sys.stdout.write(diff_text)

    warnings = collect_warnings(profiles)
    if not args.quiet:
        emit_summary(args, targets, changed, profiles, cat, warnings)

    if args.check:
        return 2 if changed else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())