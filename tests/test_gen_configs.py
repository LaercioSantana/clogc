#!/usr/bin/env python3
"""Tests for gen-configs.py (stdlib unittest; no pytest required).

Run:  python3 -m unittest discover -s tests -v
  or: python3 tests/test_gen_configs.py
"""
import contextlib
import copy
import io
import importlib.util
import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

# gen-configs.py has a hyphen, so load it explicitly by path.
MOD_PATH = Path(__file__).resolve().parent.parent / "gen-configs.py"
_spec = importlib.util.spec_from_file_location("gen_configs", MOD_PATH)
gen_configs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gen_configs)


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def minimal_catalog() -> dict:
    return {
        "version": 1,
        "providers": {
            "desktop": {
                "name": "desktop",
                "npm": "@ai-sdk/openai-compatible",
                "baseURL": "http://192.168.2.56:8077/v1",
            },
        },
        "llama_defaults": {"flash-attn": "on", "temp": 1.0},
        "families": [
            {
                "id": "demo",
                "model": "/tmp/demo.gguf",
                "providers": ["desktop"],
                "efforts": ["high", "low"],
                "set": {"cache-type-k": "q4_0"},
                "opencode": {
                    "reasoning": True,
                    "tools": True,
                    "cost": {"input": 0.2, "output": 1.2, "cache_write": 0.25},
                },
                "profiles": [
                    {"id": "demo-base", "set": {"c": 131072}, "opencode": {"context": 131072}},
                ],
            },
        ],
    }


def inheritance_catalog() -> dict:
    """Three-level extends chain: base -> child -> grandchild (spec §6 shape)."""
    cat = minimal_catalog()
    cat["llama_defaults"] = {"flash-attn": "on"}
    cat["families"] = [
        {
            "id": "base",
            "model": "/base.gguf",
            "efforts": ["high", "low"],
            "providers": ["desktop"],
            "set": {"temp": 1.0, "c": 1000, "n-cpu-moe": 99},
            "opencode": {
                "reasoning": True,
                "context": 1000,
                "cost": {"input": 0.2, "output": 1.2},
                "modalities": {"input": ["image", "text"], "output": ["text"]},
            },
            "profiles": [{"id": "base-model"}],
        },
        {
            "id": "child",
            "extends": "base",
            "set": {"c": 2000},
            "profiles": [{"id": "child-model"}],
        },
        {
            "id": "grandchild",
            "extends": "child",
            "opencode": {"context": 3000},
            "profiles": [{"id": "grandchild-model"}],
        },
    ]
    return cat


def run_main(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = gen_configs.main(argv)
    return code, out.getvalue(), err.getvalue()


class Env:
    """Temp workspace with catalog.yaml + opencode.json already written."""

    def __init__(self, catalog=None, opencode=None):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.catalog_path = self.dir / "catalog.yaml"
        self.ini_path = self.dir / "models.ini"
        self.oc_path = self.dir / "opencode.json"
        cat = catalog if catalog is not None else minimal_catalog()
        self.catalog_path.write_text(
            __import__("yaml").safe_dump(cat), encoding="utf-8"
        )
        oc = opencode if opencode is not None else {
            "permission": {"webfetch": "allow"},
            "provider": {},
            "mcp": {"chrome": {"enabled": False}},
            "compaction": {"prune": True},
        }
        self.oc_path.write_text(json.dumps(oc, indent=2) + "\n", encoding="utf-8")

    def argv(self, *extra):
        return [
            "-c", str(self.catalog_path),
            "-l", str(self.ini_path),
            "-o", str(self.oc_path),
            *extra,
        ]

    def cleanup(self):
        self._tmp.cleanup()


# --------------------------------------------------------------------------
# Unit: value formatting & delta
# --------------------------------------------------------------------------

class TestFormatValue(unittest.TestCase):
    def test_bool(self):
        self.assertEqual(gen_configs.format_value(True), "on")
        self.assertEqual(gen_configs.format_value(False), "off")

    def test_int(self):
        self.assertEqual(gen_configs.format_value(131072), "131072")
        self.assertEqual(gen_configs.format_value(0), "0")

    def test_float_preserves_representation(self):
        self.assertEqual(gen_configs.format_value(1.0), "1.0")
        self.assertEqual(gen_configs.format_value(0.6), "0.6")
        self.assertEqual(gen_configs.format_value(0.95), "0.95")

    def test_str_verbatim(self):
        self.assertEqual(gen_configs.format_value("q8_0"), "q8_0")
        self.assertEqual(gen_configs.format_value('{"a": true}'), '{"a": true}')


class TestSectionDelta(unittest.TestCase):
    def test_only_differs_from_defaults(self):
        defaults = {"flash-attn": "on", "temp": 1.0}
        effective = {"flash-attn": "on", "temp": 0.6, "c": 131072}
        self.assertEqual(
            gen_configs.section_delta(effective, defaults),
            {"temp": 0.6, "c": 131072},
        )

    def test_key_equal_to_default_is_omitted(self):
        defaults = {"temp": 1.0}
        effective = {"temp": 1.0}
        self.assertEqual(gen_configs.section_delta(effective, defaults), {})


# --------------------------------------------------------------------------
# Unit: validation
# --------------------------------------------------------------------------

class TestValidation(unittest.TestCase):
    def test_valid_catalog_passes(self):
        gen_configs.validate_catalog(minimal_catalog())  # no raise

    def test_bad_version(self):
        cat = minimal_catalog()
        cat["version"] = 2
        with self.assertRaises(gen_configs.CatalogError):
            gen_configs.validate_catalog(cat)

    def test_missing_baseurl(self):
        cat = minimal_catalog()
        del cat["providers"]["desktop"]["baseURL"]
        with self.assertRaises(gen_configs.CatalogError):
            gen_configs.validate_catalog(cat)

    def test_duplicate_profile_ids(self):
        cat = minimal_catalog()
        cat["families"][0]["profiles"].append(
            {"id": "demo-base", "set": {"c": 1}}
        )
        with self.assertRaises(gen_configs.CatalogError):
            gen_configs.validate_catalog(cat)

    def test_unknown_provider_reference(self):
        cat = minimal_catalog()
        cat["families"][0]["profiles"][0]["providers"] = ["nope"]
        with self.assertRaises(gen_configs.CatalogError):
            gen_configs.validate_catalog(cat)

    def test_empty_providers_allowed_models_ini_only(self):
        cat = minimal_catalog()
        cat["families"][0]["profiles"][0]["providers"] = []
        gen_configs.validate_catalog(cat)  # no raise: models.ini-only

    def test_empty_family_profiles(self):
        cat = minimal_catalog()
        cat["families"][0]["profiles"] = []
        with self.assertRaises(gen_configs.CatalogError):
            gen_configs.validate_catalog(cat)

    def test_profile_id_collides_with_provider(self):
        cat = minimal_catalog()
        cat["families"][0]["profiles"][0]["id"] = "desktop"
        with self.assertRaises(gen_configs.CatalogError):
            gen_configs.validate_catalog(cat)


class TestExtendsValidation(unittest.TestCase):
    def test_valid_deep_chain_passes(self):
        gen_configs.validate_catalog(inheritance_catalog())  # no raise

    def test_duplicate_family_ids(self):
        cat = minimal_catalog()
        cat["families"].append(copy.deepcopy(cat["families"][0]))
        with self.assertRaises(gen_configs.CatalogError) as ctx:
            gen_configs.validate_catalog(cat)
        self.assertIn("duplicate family id", str(ctx.exception))

    def test_extends_unknown_family(self):
        cat = minimal_catalog()
        cat["families"][0]["extends"] = "nope"
        with self.assertRaises(gen_configs.CatalogError) as ctx:
            gen_configs.validate_catalog(cat)
        self.assertIn("extends unknown family 'nope'", str(ctx.exception))

    def test_extends_self(self):
        cat = minimal_catalog()
        cat["families"][0]["extends"] = "demo"
        with self.assertRaises(gen_configs.CatalogError) as ctx:
            gen_configs.validate_catalog(cat)
        self.assertIn("cannot extend itself", str(ctx.exception))

    def test_extends_must_be_string(self):
        cat = minimal_catalog()
        cat["families"][0]["extends"] = ["demo"]
        with self.assertRaises(gen_configs.CatalogError) as ctx:
            gen_configs.validate_catalog(cat)
        self.assertIn("'extends' must be a non-empty string", str(ctx.exception))

    def test_extends_two_level_cycle(self):
        cat = minimal_catalog()
        cat["families"] = [
            {"id": "a", "extends": "b", "profiles": [{"id": "a-model"}]},
            {"id": "b", "extends": "a", "profiles": [{"id": "b-model"}]},
        ]
        with self.assertRaises(gen_configs.CatalogError) as ctx:
            gen_configs.validate_catalog(cat)
        self.assertIn("circular 'extends' chain", str(ctx.exception))

    def test_extends_longer_cycle(self):
        cat = minimal_catalog()
        cat["families"] = [
            {"id": "a", "extends": "b", "profiles": [{"id": "a-model"}]},
            {"id": "b", "extends": "c", "profiles": [{"id": "b-model"}]},
            {"id": "c", "extends": "a", "profiles": [{"id": "c-model"}]},
        ]
        with self.assertRaises(gen_configs.CatalogError):
            gen_configs.validate_catalog(cat)


# --------------------------------------------------------------------------
# Unit: resolution precedence
# --------------------------------------------------------------------------

class TestResolveProfiles(unittest.TestCase):
    def test_llama_precedence_defaults_family_profile(self):
        cat = minimal_catalog()
        cat["llama_defaults"] = {"a": 1, "b": 2}
        cat["families"][0]["set"] = {"b": 20}
        cat["families"][0]["profiles"][0]["set"] = {"b": 200, "c": 3}
        prof = gen_configs.resolve_profiles(cat)[0]
        # family.model ("/tmp/demo.gguf") flows through as a family-level default
        self.assertEqual(
            prof["llama"], {"a": 1, "b": 200, "model": "/tmp/demo.gguf", "c": 3}
        )

    def test_family_model_default_and_profile_override(self):
        cat = minimal_catalog()
        cat["families"][0]["model"] = "/base.gguf"
        cat["families"][0]["profiles"][0]["set"]["model"] = "/override.gguf"
        prof = gen_configs.resolve_profiles(cat)[0]
        self.assertEqual(prof["llama"]["model"], "/override.gguf")

    def test_efforts_profile_overrides_family(self):
        cat = minimal_catalog()
        cat["families"][0]["efforts"] = ["high", "low"]
        cat["families"][0]["profiles"][0]["efforts"] = ["xhigh"]
        prof = gen_configs.resolve_profiles(cat)[0]
        self.assertEqual(prof["efforts"], ["xhigh"])

    def test_providers_default_to_all(self):
        cat = minimal_catalog()
        cat["providers"]["remote"] = {"baseURL": "http://x/v1"}
        del cat["families"][0]["providers"]
        prof = gen_configs.resolve_profiles(cat)[0]
        self.assertEqual(set(prof["providers"]), {"desktop", "remote"})

    def test_opencode_precedence(self):
        cat = minimal_catalog()
        cat["families"][0]["opencode"] = {"reasoning": True, "context": 1000}
        cat["families"][0]["profiles"][0]["opencode"] = {"context": 2000}
        prof = gen_configs.resolve_profiles(cat)[0]
        self.assertEqual(prof["opencode"]["context"], 2000)
        self.assertTrue(prof["opencode"]["reasoning"])


class TestResolveProfilesExtends(unittest.TestCase):
    def _profiles(self):
        return {p["id"]: p for p in gen_configs.resolve_profiles(inheritance_catalog())}

    def test_child_inherits_family_set_and_overrides(self):
        profs = self._profiles()
        # inherited from base: n-cpu-moe; overridden in child: c; default temp absent
        self.assertEqual(profs["child-model"]["llama"]["n-cpu-moe"], 99)
        self.assertEqual(profs["child-model"]["llama"]["c"], 2000)

    def test_multilevel_chain_llama_resolution(self):
        profs = self._profiles()
        # grandchild declares no c -> child's 2000 wins over base's 1000
        self.assertEqual(profs["grandchild-model"]["llama"]["c"], 2000)
        self.assertEqual(profs["grandchild-model"]["llama"]["n-cpu-moe"], 99)

    def test_model_shortcut_inherited_through_chain(self):
        profs = self._profiles()
        for pid in ("child-model", "grandchild-model"):
            self.assertEqual(profs[pid]["llama"]["model"], "/base.gguf")

    def test_child_model_shortcut_overrides_ancestor(self):
        cat = inheritance_catalog()
        cat["families"][1]["model"] = "/child.gguf"
        profs = {p["id"]: p for p in gen_configs.resolve_profiles(cat)}
        self.assertEqual(profs["child-model"]["llama"]["model"], "/child.gguf")
        self.assertEqual(profs["grandchild-model"]["llama"]["model"], "/child.gguf")

    def test_opencode_inherited_through_chain(self):
        profs = self._profiles()
        gc = profs["grandchild-model"]["opencode"]
        self.assertEqual(gc["context"], 3000)          # grandchild override
        self.assertTrue(gc["reasoning"])               # inherited from base
        self.assertEqual(gc["cost"], {"input": 0.2, "output": 1.2})

    def test_efforts_falls_back_to_nearest_ancestor(self):
        profs = self._profiles()
        self.assertEqual(profs["child-model"]["efforts"], ["high", "low"])
        self.assertEqual(profs["grandchild-model"]["efforts"], ["high", "low"])

    def test_providers_falls_back_to_nearest_ancestor(self):
        profs = self._profiles()
        self.assertEqual(profs["child-model"]["providers"], ["desktop"])
        self.assertEqual(profs["grandchild-model"]["providers"], ["desktop"])

    def test_shallow_merge_nested_block_replaced_wholesale(self):
        cat = inheritance_catalog()
        cat["families"][1]["opencode"] = {"modalities": {"input": ["text"]}}
        profs = {p["id"]: p for p in gen_configs.resolve_profiles(cat)}
        # base declared input+output; child's block replaces it entirely
        self.assertEqual(profs["child-model"]["opencode"]["modalities"], {"input": ["text"]})

    def test_lists_replaced_not_concatenated(self):
        cat = inheritance_catalog()
        cat["families"][1]["efforts"] = ["xhigh"]
        profs = {p["id"]: p for p in gen_configs.resolve_profiles(cat)}
        self.assertEqual(profs["child-model"]["efforts"], ["xhigh"])

    def test_profile_overrides_child_family(self):
        cat = inheritance_catalog()
        cat["families"][1]["profiles"][0]["set"] = {"c": 4000}
        profs = {p["id"]: p for p in gen_configs.resolve_profiles(cat)}
        self.assertEqual(profs["child-model"]["llama"]["c"], 4000)


# --------------------------------------------------------------------------
# Unit: models.ini generation
# --------------------------------------------------------------------------

class TestGenerateModelsIni(unittest.TestCase):
    def test_structure_and_delta(self):
        cat = minimal_catalog()
        cat["llama_defaults"] = {"flash-attn": "on", "temp": 1.0}
        cat["families"][0]["set"] = {"cache-type-k": "q4_0"}
        cat["families"][0]["profiles"][0]["set"] = {"c": 131072}
        ini = gen_configs.generate_models_ini(cat, gen_configs.resolve_profiles(cat))
        self.assertIn("version = 1", ini)
        self.assertIn("[*]", ini)
        self.assertIn("[demo-base]", ini)
        # [*] carries the defaults
        self.assertIn("flash-attn = on", ini)
        # section carries only deltas (cache-type-k from family, c from profile)
        self.assertIn("cache-type-k = q4_0", ini)
        self.assertIn("c = 131072", ini)
        # temp equals the default -> must NOT be repeated in the section
        section = ini.split("[demo-base]", 1)[1]
        self.assertNotIn("temp =", section)

    def test_idempotent(self):
        cat = minimal_catalog()
        profiles = gen_configs.resolve_profiles(cat)
        self.assertEqual(
            gen_configs.generate_models_ini(cat, profiles),
            gen_configs.generate_models_ini(cat, gen_configs.resolve_profiles(cat)),
        )


# --------------------------------------------------------------------------
# Unit: opencode provider block
# --------------------------------------------------------------------------

class TestProviderBlock(unittest.TestCase):
    def test_model_entry_limit_and_variants(self):
        cat = minimal_catalog()
        prof = gen_configs.resolve_profiles(cat)[0]
        entry = gen_configs.build_model_entry(prof)
        self.assertEqual(entry["name"], "demo-base")
        self.assertEqual(entry["limit"], {"context": 131072, "input": 131072, "output": 32768})
        self.assertEqual(entry["variants"], {"high": {"reasoningEffort": "high"}, "low": {"reasoningEffort": "low"}})
        self.assertTrue(entry["reasoning"])
        self.assertTrue(entry["tools"])
        self.assertEqual(entry["cost"]["input"], 0.2)

    def test_output_override(self):
        cat = minimal_catalog()
        cat["families"][0]["profiles"][0]["opencode"] = {"context": 65536, "output": 8192}
        entry = gen_configs.build_model_entry(gen_configs.resolve_profiles(cat)[0])
        self.assertEqual(entry["limit"]["output"], 8192)
        self.assertEqual(entry["limit"]["context"], 65536)

    def test_no_variants_when_efforts_empty(self):
        cat = minimal_catalog()
        cat["families"][0]["efforts"] = []
        entry = gen_configs.build_model_entry(gen_configs.resolve_profiles(cat)[0])
        self.assertNotIn("variants", entry)

    def test_provider_selects_models(self):
        cat = minimal_catalog()
        cat["providers"]["remote"] = {"baseURL": "http://remote/v1"}
        cat["families"][0]["profiles"][0]["providers"] = ["desktop"]
        block = gen_configs.build_provider_block(cat, gen_configs.resolve_profiles(cat))
        self.assertIn("demo-base", block["desktop"]["models"])
        self.assertNotIn("demo-base", block["remote"]["models"])

    def test_extra_provider_fields_passthrough(self):
        cat = minimal_catalog()
        cat["providers"]["desktop"]["localModel"] = "qwen"
        block = gen_configs.build_provider_block(cat, gen_configs.resolve_profiles(cat))
        self.assertEqual(block["desktop"]["localModel"], "qwen")

    def test_models_ini_only_profile_excluded_from_opencode(self):
        cat = minimal_catalog()
        cat["providers"]["remote"] = {"baseURL": "http://remote/v1"}
        cat["families"][0]["profiles"][0]["providers"] = []
        profiles = gen_configs.resolve_profiles(cat)
        self.assertEqual(profiles[0]["providers"], [])
        block = gen_configs.build_provider_block(cat, profiles)
        self.assertNotIn("demo-base", block["desktop"]["models"])
        self.assertNotIn("demo-base", block["remote"]["models"])
        # still emitted into models.ini
        ini = gen_configs.generate_models_ini(cat, profiles)
        self.assertIn("[demo-base]", ini)


class TestPatchOpencode(unittest.TestCase):
    def test_merges_catalog_providers_and_preserves_others(self):
        existing = {
            "permission": {"a": 1},
            "provider": {
                "desktop test": {"name": "desktop test", "models": {"Model-test-8078": {}}},
                "desktop": {"name": "old-desktop", "models": {}},
            },
            "mcp": {"x": 1},
        }
        patched = gen_configs.patch_opencode(
            existing,
            {
                "desktop": {"name": "new-desktop", "models": {"demo-base": {}}},
                "desktop-remote": {"name": "remote", "models": {}},
            },
        )
        # non-provider top-level keys preserved
        self.assertEqual(patched["permission"], {"a": 1})
        self.assertEqual(patched["mcp"], {"x": 1})
        # catalog provider replaced in place
        self.assertEqual(patched["provider"]["desktop"]["name"], "new-desktop")
        # catalog provider added
        self.assertEqual(patched["provider"]["desktop-remote"]["name"], "remote")
        # non-catalog provider preserved untouched
        self.assertEqual(patched["provider"]["desktop test"]["name"], "desktop test")
        self.assertIn("Model-test-8078", patched["provider"]["desktop test"]["models"])


# --------------------------------------------------------------------------
# CLI integration
# --------------------------------------------------------------------------

class TestCli(unittest.TestCase):
    def setUp(self):
        self.env = Env()

    def tearDown(self):
        self.env.cleanup()

    def test_dry_run_does_not_write(self):
        code, out, err = run_main(self.env.argv("--dry-run"))
        self.assertEqual(code, 0)
        self.assertFalse(self.env.ini_path.exists())
        self.assertIn("would write", err)

    def test_default_writes_both(self):
        code, out, err = run_main(self.env.argv())
        self.assertEqual(code, 0)
        self.assertTrue(self.env.ini_path.exists())
        oc = json.loads(self.env.oc_path.read_text())
        self.assertIn("demo-base", oc["provider"]["desktop"]["models"])
        # non-provider keys preserved
        self.assertEqual(oc["permission"], {"webfetch": "allow"})
        self.assertEqual(oc["mcp"], {"chrome": {"enabled": False}})

    def test_catalog_providers_patch_only_keeps_others(self):
        env = Env(opencode={
            "provider": {
                "desktop test": {
                    "npm": "@ai-sdk/openai-compatible",
                    "name": "desktop test",
                    "options": {"baseURL": "http://localhost:8078/v1"},
                    "models": {"Model-test-8078": {"name": "Model-test-8078"}},
                },
            },
        })
        try:
            code, out, err = run_main(env.argv())
            self.assertEqual(code, 0)
            oc = json.loads(env.oc_path.read_text())
            # non-catalog provider untouched
            self.assertEqual(
                oc["provider"]["desktop test"]["models"]["Model-test-8078"]["name"],
                "Model-test-8078",
            )
            # catalog provider generated
            self.assertIn("demo-base", oc["provider"]["desktop"]["models"])
        finally:
            env.cleanup()

    def test_check_exit_codes(self):
        # out of date -> 2
        code, _, _ = run_main(self.env.argv("--check"))
        self.assertEqual(code, 2)
        # nothing written by --check
        self.assertFalse(self.env.ini_path.exists())
        # write
        run_main(self.env.argv())
        # now up to date -> 0
        code, _, _ = run_main(self.env.argv("--check"))
        self.assertEqual(code, 0)

    def test_backup(self):
        run_main(self.env.argv("--backup"))
        self.assertEqual(list(self.env.dir.glob("models.ini.*.bak")), [])
        baks = list(self.env.dir.glob("opencode.json.*.bak"))
        self.assertEqual(len(baks), 1)
        oc_bak = json.loads(baks[0].read_text())
        self.assertEqual(oc_bak["provider"], {})
        self.assertEqual(oc_bak["permission"], {"webfetch": "allow"})

    def test_backup_path_is_timestamped(self):
        ini = self.env.ini_path
        b1 = gen_configs.backup_path_for(ini, when=datetime(2026, 12, 28, 22, 30, 1))
        b2 = gen_configs.backup_path_for(ini, when=datetime(2026, 12, 28, 22, 30, 2))
        self.assertEqual(b1.name, "models.ini.20261228-223001.bak")
        self.assertEqual(b2.name, "models.ini.20261228-223002.bak")
        self.assertNotEqual(b1, b2)

    def test_backup_path_never_clobbers(self):
        when = datetime(2026, 12, 28, 22, 30, 1)
        first = gen_configs.backup_path_for(self.env.ini_path, when=when)
        first.write_text("x", encoding="utf-8")
        second = gen_configs.backup_path_for(self.env.ini_path, when=when)
        self.assertNotEqual(first, second)
        self.assertEqual(second.name, "models.ini.20261228-223001-1.bak")
        self.assertFalse(second.exists())

    def test_diff_to_stdout_and_no_write(self):
        code, out, err = run_main(self.env.argv("--diff", "--dry-run"))
        self.assertEqual(code, 0)
        self.assertIn("a/models.ini", out)
        self.assertIn("b/models.ini", out)
        self.assertIn("a/opencode.json", out)
        self.assertFalse(self.env.ini_path.exists())  # not written

    def test_diff_alone_writes(self):
        code, out, err = run_main(self.env.argv("--diff"))
        self.assertEqual(code, 0)
        self.assertIn("a/models.ini", out)
        self.assertTrue(self.env.ini_path.exists())  # written

    def test_diff_out_file(self):
        diff_path = self.env.dir / "changes.patch"
        code, out, err = run_main(self.env.argv("--diff", "--dry-run", "--diff-out", str(diff_path)))
        self.assertEqual(code, 0)
        self.assertEqual(out, "")  # nothing on stdout
        self.assertTrue(diff_path.exists())
        self.assertIn("a/models.ini", diff_path.read_text())

    def test_duplicate_id_exit_1(self):
        cat = minimal_catalog()
        cat["families"][0]["profiles"].append({"id": "demo-base"})
        env = Env(catalog=cat)
        try:
            code, out, err = run_main(env.argv("--dry-run"))
            self.assertEqual(code, 1)
            self.assertIn("duplicate profile id", err)
        finally:
            env.cleanup()

    def test_extends_cycle_exit_1(self):
        cat = minimal_catalog()
        cat["families"] = [
            {"id": "a", "extends": "b", "profiles": [{"id": "a-model"}]},
            {"id": "b", "extends": "a", "profiles": [{"id": "b-model"}]},
        ]
        env = Env(catalog=cat)
        try:
            code, out, err = run_main(env.argv("--dry-run"))
            self.assertEqual(code, 1)
            self.assertIn("circular 'extends' chain", err)
        finally:
            env.cleanup()

    def test_missing_opencode_exit_1(self):
        code, out, err = run_main([
            "-c", str(self.env.catalog_path),
            "-l", str(self.env.ini_path),
            "-o", str(self.env.dir / "does-not-exist.json"),
        ])
        self.assertEqual(code, 1)
        self.assertIn("opencode config not found", err)

    def test_idempotent_second_run_no_change(self):
        run_main(self.env.argv())
        code, _, _ = run_main(self.env.argv("--check"))
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)