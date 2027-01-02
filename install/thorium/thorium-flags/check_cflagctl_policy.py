#!/usr/bin/env python3
"""Deterministic policy checker compiled by 4ndr0neering 5.5 policy-compiler.

Enforces cflagctl-ux-contract.json (UX-001 through UX-006) against cflagctl.
Exits 0 only when every compiled rule passes; exits 1 with exact rule IDs on failure.
"""

import importlib.machinery
import importlib.util
import ast
import io
import json
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
CFLAGCTL_PATH = HERE / "cflagctl"
CONTRACT_PATH = HERE / "cflagctl-ux-contract.json"


def _load_cflagctl():
    loader = importlib.machinery.SourceFileLoader("cflagctl_policy_target", str(CFLAGCTL_PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def check_ux_001_facts_only(mod) -> list[str]:
    errs = []
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        prof = root / "prof"
        prof.mkdir()
        (prof / "Local State").write_text(
            json.dumps({"browser": {"enabled_labs_experiments": ["enable-drdc@2"]}}),
            encoding="utf-8",
        )
        fake_bin = root / "thorium"
        fake_bin.write_bytes(b"\x7fELFfake")
        catalog = {
            "supportedFeatures": [
                {
                    "internal_name": "enable-drdc",
                    "name": "Enable DrDc",
                    "description": "DrDc",
                    "options": [
                        {"internal_name": "enable-drdc@0", "description": "Default", "selected": True},
                        {"internal_name": "enable-drdc@1", "description": "Enabled", "selected": False},
                        {"internal_name": "enable-drdc@2", "description": "Disabled", "selected": False},
                    ],
                }
            ]
        }
        spec = {"comms": {"thorium"}, "profile": prof, "confs": [], "system_confs": []}
        buf = io.StringIO()
        with (
            mock.patch.object(mod, "load_catalog", return_value=catalog),
            mock.patch.object(mod, "scan_live_processes", return_value=[]),
            redirect_stdout(buf),
        ):
            mod.cmd_audit(
                mock.Mock(
                    sync=False,
                    json=True,
                    out_dir=None,
                    intent=str(root / "missing-intent.json"),
                    ledger=str(root / "decisions.json"),
                    fail_on_drift=False,
                    fail_on_pending=False,
                ),
                fake_bin,
                prof,
                spec,
            )
        rep = json.loads(buf.getvalue())
        if rep.get("intent_status") != "NONE_FACTS_ONLY":
            errs.append(f"UX-001: expected NONE_FACTS_ONLY, got {rep.get('intent_status')!r}")
        if rep.get("adjudication", {}).get("goal_alignment_counts", {}).get("UNCLASSIFIED") != 1:
            errs.append("UX-001: facts-only audit must classify all flags as UNCLASSIFIED")
    return errs


def check_ux_002_no_closed_enum_trap(mod) -> list[str]:
    errs = []
    for k, opts in mod.POSTURE_OPTIONS.items():
        if "unmanaged" not in opts:
            errs.append(f"UX-002: posture '{k}' missing 'unmanaged' escape option")
    if "disabled" not in mod.POSTURE_OPTIONS.get("gpu_mode", ()):
        errs.append("UX-002: gpu_mode posture missing 'disabled'")
    src = CFLAGCTL_PATH.read_text(encoding="utf-8")
    for sub in ('intent_sub.add_parser("pin"', 'intent_sub.add_parser("rule"'):
        if sub not in src:
            errs.append(f"UX-002: missing intent escape-hatch subcommand ({sub})")
    return errs


def check_ux_003_self_explaining_prompts(mod) -> list[str]:
    errs = []
    for k, opts in mod.POSTURE_OPTIONS.items():
        meta = mod.POSTURE_METADATA.get(k)
        if not meta or not str(meta.get("summary", "")).strip():
            errs.append(f"UX-003: posture '{k}' missing non-empty summary in POSTURE_METADATA")
            continue
        if not mod._patterns_for_posture(k):
            errs.append(f"UX-003: posture '{k}' has zero matched flag patterns")
        for o in opts:
            if not str(meta.get("choices", {}).get(o, "")).strip():
                errs.append(f"UX-003: posture '{k}' choice '{o}' missing explanation")

    # Run interactive intent init and verify BOTH postures AND notes prompt self-explain
    with tempfile.TemporaryDirectory() as td:
        intent_path = Path(td) / "intent.json"
        fake_stdin = mock.Mock(isatty=mock.Mock(return_value=True))
        answers = [""] * (len(mod.POSTURE_OPTIONS) + 1)
        buf = io.StringIO()
        buf.isatty = lambda: True
        args_dict = {
            "intent_cmd": "init",
            "intent": str(intent_path),
            "non_interactive": False,
            "notes": None,
        }
        for k in mod.POSTURE_OPTIONS:
            args_dict[k] = None
        with (
            mock.patch.object(sys, "stdin", fake_stdin),
            mock.patch("builtins.input", side_effect=answers),
            redirect_stdout(buf),
        ):
            mod.cmd_intent(mock.Mock(**args_dict))
        out = buf.getvalue()
        if "What it controls" not in out or "Flags matched" not in out:
            errs.append("UX-003: interactive intent init did not print posture explanations")
        # Check that notes prompt has an inline explanation (not a bare 'notes (current: ...):')
        if "Optional freeform memo" not in out and "no effect on flag matching" not in out.lower():
            errs.append("UX-003: interactive `notes` prompt lacks inline explanation of purpose & Enter-to-skip")
    return errs


def check_ux_004_next_step_discoverability(mod) -> list[str]:
    errs = []
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        intent_path = root / "intent.json"
        ledger_path = root / "decisions.json"
        prof = root / "prof"
        prof.mkdir()
        (prof / "Local State").write_text(
            json.dumps({"browser": {"enabled_labs_experiments": ["enable-drdc@1"]}}),
            encoding="utf-8",
        )
        fake_bin = root / "thorium"
        fake_bin.write_bytes(b"\x7fELFfake")
        catalog = {
            "supportedFeatures": [
                {
                    "internal_name": "enable-drdc",
                    "name": "Enable DrDc",
                    "description": "DrDc",
                    "options": [
                        {"internal_name": "enable-drdc@0", "description": "Default", "selected": True},
                        {"internal_name": "enable-drdc@1", "description": "Enabled", "selected": False},
                        {"internal_name": "enable-drdc@2", "description": "Disabled", "selected": False},
                    ],
                }
            ]
        }
        spec = {"comms": {"thorium"}, "profile": prof, "confs": [], "system_confs": []}

        # 1. intent init must print Next step:
        args_init = {
            "intent_cmd": "init",
            "intent": str(intent_path),
            "non_interactive": True,
            "gpu_mode": "disabled",
            "notes": None,
        }
        for k in mod.POSTURE_OPTIONS:
            args_init.setdefault(k, None)
        buf_init = io.StringIO()
        with redirect_stdout(buf_init):
            mod.cmd_intent(mock.Mock(**args_init))
        if "Next step:" not in buf_init.getvalue():
            errs.append("UX-004: `cflagctl intent init` missing `Next step:` guidance")

        # 2. interactive audit must offer inline resolution (zero second-command homework)
        buf_audit = io.StringIO()
        buf_audit.isatty = lambda: True
        fake_stdin = mock.Mock(isatty=mock.Mock(return_value=True))
        with (
            mock.patch.object(sys, "stdin", fake_stdin),
            mock.patch.object(mod, "load_catalog", return_value=catalog),
            mock.patch.object(mod, "scan_live_processes", return_value=[]),
            mock.patch("builtins.input", side_effect=["n"]),
            redirect_stdout(buf_audit),
        ):
            mod.cmd_audit(
                mock.Mock(
                    sync=False,
                    json=False,
                    out_dir=None,
                    intent=str(intent_path),
                    ledger=str(ledger_path),
                    fail_on_drift=False,
                    fail_on_pending=False,
                    no_interactive=False,
                ),
                fake_bin,
                prof,
                spec,
            )
        audit_out = buf_audit.getvalue()
        if "Next step: run `cflagctl review`" in audit_out:
            errs.append("UX-004: interactive `cflagctl audit` must resolve inline instead of assigning `cflagctl review` as homework")
        if "Local State untouched until [y/N]" not in audit_out or "dry-run" not in audit_out.lower():
            errs.append("UX-004: interactive `cflagctl audit` prompt must state read-only dry-run safeguard before asking to proceed")
    src_cflagctl = CFLAGCTL_PATH.read_text(encoding="utf-8")
    if "Action [k=Keep, r=Revert" in src_cflagctl:
        errs.append("UX-003: _prompt_single_flag must not use ambiguous `Action [k=Keep, r=Revert...]` wording; state Stage (dry-run only) explicitly")
    if "Stage (dry-run only; Local State unchanged)" not in src_cflagctl:
        errs.append("UX-003: _prompt_single_flag must explicitly state `Stage (dry-run only; Local State unchanged)`")
    return errs




def check_static_ast_undefined_names_and_stubs(_mod) -> list[str]:
    """Scope-aware AST undefined-name check + TODO/FIXME stub gate across cflagctl."""
    import ast as _ast
    import builtins as _builtins

    errs: list[str] = []
    src = CFLAGCTL_PATH.read_text(encoding="utf-8")
    tree = _ast.parse(src, filename=str(CFLAGCTL_PATH))
    builtin_names = set(dir(_builtins)) | {"__file__", "__name__", "__doc__", "__package__", "__spec__"}

    def _bound_in_stmt_list(stmts) -> set[str]:
        names: set[str] = set()
        for node in stmts:
            if isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef, _ast.ClassDef)):
                names.add(node.name)
            elif isinstance(node, _ast.Import):
                for a in node.names:
                    names.add(a.asname or a.name.split(".")[0])
            elif isinstance(node, _ast.ImportFrom):
                for a in node.names:
                    names.add(a.asname or a.name)
            elif isinstance(node, _ast.Global):
                names.update(node.names)
            elif isinstance(node, _ast.Nonlocal):
                names.update(node.names)
            else:
                # Walk non-scope children for Store/Del/ExceptHandler targets
                stack = [node]
                while stack:
                    cur = stack.pop()
                    if isinstance(cur, (_ast.FunctionDef, _ast.AsyncFunctionDef, _ast.ClassDef)):
                        names.add(cur.name)
                        continue
                    if isinstance(cur, _ast.Lambda):
                        continue
                    if isinstance(cur, _ast.Name) and isinstance(cur.ctx, (_ast.Store, _ast.Del)):
                        names.add(cur.id)
                    elif isinstance(cur, _ast.ExceptHandler) and cur.name:
                        names.add(cur.name)
                    elif isinstance(cur, (_ast.Import, _ast.ImportFrom)):
                        for a in cur.names:
                            names.add(a.asname or a.name.split(".")[0])
                    stack.extend(_ast.iter_child_nodes(cur))
        return names

    def _check_node(node, scope: set[str], fn_label: str) -> None:
        if isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
            for d in node.decorator_list:
                _check_node(d, scope, fn_label)
            for d in node.args.defaults + [x for x in node.args.kw_defaults if x is not None]:
                _check_node(d, scope, fn_label)
            params = {a.arg for a in node.args.posonlyargs + node.args.args + node.args.kwonlyargs}
            if node.args.vararg:
                params.add(node.args.vararg.arg)
            if node.args.kwarg:
                params.add(node.args.kwarg.arg)
            inner_scope = scope | params | _bound_in_stmt_list(node.body)
            for stmt in node.body:
                _check_node(stmt, inner_scope, node.name)
            return
        if isinstance(node, _ast.ClassDef):
            for b in node.bases:
                _check_node(b, scope, fn_label)
            for d in node.decorator_list:
                _check_node(d, scope, fn_label)
            cls_scope = scope | _bound_in_stmt_list(node.body)
            for stmt in node.body:
                _check_node(stmt, cls_scope, node.name)
            return
        if isinstance(node, _ast.Lambda):
            params = {a.arg for a in node.args.posonlyargs + node.args.args + node.args.kwonlyargs}
            if node.args.vararg:
                params.add(node.args.vararg.arg)
            if node.args.kwarg:
                params.add(node.args.kwarg.arg)
            _check_node(node.body, scope | params, fn_label)
            return
        if isinstance(node, (_ast.ListComp, _ast.SetComp, _ast.GeneratorExp, _ast.DictComp)):
            comp_scope = set(scope)
            for gen in node.generators:
                _check_node(gen.iter, comp_scope, fn_label)
                for sub in _ast.walk(gen.target):
                    if isinstance(sub, _ast.Name):
                        comp_scope.add(sub.id)
                for cond in gen.ifs:
                    _check_node(cond, comp_scope, fn_label)
            if isinstance(node, _ast.DictComp):
                _check_node(node.key, comp_scope, fn_label)
                _check_node(node.value, comp_scope, fn_label)
            else:
                _check_node(node.elt, comp_scope, fn_label)
            return
        if isinstance(node, _ast.Name) and isinstance(node.ctx, _ast.Load):
            if node.id not in scope:
                errs.append(f"STATIC-AST: cflagctl:{node.lineno} in {fn_label}(): undefined name '{node.id}'")
            return
        for child in _ast.iter_child_nodes(node):
            _check_node(child, scope, fn_label)

    mod_scope = builtin_names | _bound_in_stmt_list(tree.body)
    for stmt in tree.body:
        _check_node(stmt, mod_scope, "<module>")

    for lineno, line in enumerate(src.splitlines(), 1):
        if "# TODO" in line or "# FIXME" in line:
            errs.append(f"HYGIENE: cflagctl:{lineno} contains TODO/FIXME stub")
    return errs


def check_ux_005_zero_silent_drops(mod) -> list[str]:
    """UX-005: apply-decisions explicitly reports skipped/untouched buckets (zero silent drops)."""
    errs: list[str] = []
    src = CFLAGCTL_PATH.read_text(encoding="utf-8")
    for token in ("KEEP", "DEFER", "DRIFTED", "UNADJUDICATED"):
        if token not in src:
            errs.append(f"UX-005: cflagctl missing explicit reporting token {token!r}")
    return errs


def check_ux_006_non_tty_fail_fast(_mod) -> list[str]:
    """UX-006: Interactive commands fail fast in non-TTY without hanging."""
    errs: list[str] = []
    src = CFLAGCTL_PATH.read_text(encoding="utf-8")
    for fn_name in ("def cmd_intent(", "def cmd_adjudicate(", "def cmd_review("):
        if fn_name not in src:
            errs.append(f"UX-006: missing {fn_name}")
    if "requires an interactive TTY" not in src:
        errs.append("UX-006: missing non-TTY fail-fast error message")
    return errs


def check_ux_007_aligned_auto_settle(_mod) -> list[str]:
    """UX-007: cmd_review auto-settles active aligned flags without per-flag prompting."""
    errs: list[str] = []
    src = CFLAGCTL_PATH.read_text(encoding="utf-8")
    if "already aligned with intent.json" not in src:
        errs.append("UX-007: cmd_review missing zero-prompt auto-settlement for aligned active flags")
    return errs


def check_ux_008_ast_safe_destructive_defaults(_mod) -> list[str]:
    """UX-008: AST check that EVERY input(...) prompt applying to Local State uses [y/N] (default NO)."""
    errs: list[str] = []
    src = CFLAGCTL_PATH.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(CFLAGCTL_PATH))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "input":
            if not node.args:
                continue
            prompt_src = ast.get_source_segment(src, node.args[0]) or ""
            if "Apply" in prompt_src and "Local State" in prompt_src:
                if "[Y/n]" in prompt_src or "[y/N]" not in prompt_src:
                    errs.append(
                        f"UX-008: cflagctl:{node.lineno} destructive Local State apply prompt must use [y/N]"
                    )
    return errs


def main() -> int:
    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    mod = _load_cflagctl()
    checks = [
        ("UX-001", check_ux_001_facts_only),
        ("UX-002", check_ux_002_no_closed_enum_trap),
        ("UX-003", check_ux_003_self_explaining_prompts),
        ("UX-004", check_ux_004_next_step_discoverability),
        ("UX-005", check_ux_005_zero_silent_drops),
        ("UX-006", check_ux_006_non_tty_fail_fast),
        ("UX-007", check_ux_007_aligned_auto_settle),
        ("UX-008", check_ux_008_ast_safe_destructive_defaults),
        ("STATIC-AST", check_static_ast_undefined_names_and_stubs),
    ]
    all_errors: list[str] = []
    print(f"Policy contract: {CONTRACT_PATH.name} ({len(contract['rules'])} rules)")
    for rule_id, fn in checks:
        errs = fn(mod)
        if errs:
            print(f"  [FAIL] {rule_id}")
            for e in errs:
                print(f"         - {e}")
            all_errors.extend(errs)
        else:
            print(f"  [PASS] {rule_id}")
    if all_errors:
        print(f"\nPOLICY CHECK FAILED: {len(all_errors)} violation(s)")
        return 1
    print("\nPOLICY CHECK PASSED (0 violations)")
    return 0


if __name__ == "__main__":
    sys.exit(main())