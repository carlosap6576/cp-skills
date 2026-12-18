#!/usr/bin/env python3
"""
selftest.py — offline unit tests for code_validation.py.

Stdlib only. No network, no LM Studio. Run:

    python3 skills/code-validation/scripts/selftest.py -v

Covers:
  render: substitutes {{PATH}} with the absolute path; exit 3 on an unknown
          {{FOO}} token in a custom --template; exit 1 on a missing/unreadable
          --template; exit 1 (no traceback) on a non-UTF-8 --template.
          With no --template flag, resolves the default to
          {skill_dir}/prompts/validate-code.md.
  plan-check: passes on a real stepped .md and prints an absolute path;
          exits 2 on a missing file, an empty file, a non-.md file, a .md
          with no "### " headings, an empty flag value, a directory, and a
          binary *.md (no traceback); the .md suffix gate runs before the read.
  SKILL.md: the shell blocks assign no zsh-reserved variable names (the
          `status=$?` regression) and stay POSIX-parseable.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

# Make the script under test importable regardless of cwd.
SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))

import code_validation  # noqa: E402  (after sys.path insert above)


# ---------------------------------------------------------------------------
# stdout/stderr capture helper
# ---------------------------------------------------------------------------

class _Captured:
    def __init__(self):
        self.code: int | None = None
        self.stdout = ""
        self.stderr = ""


class io_StringIO:
    """Minimal StringIO stand-in so we don't need the io module's full API."""
    def __init__(self):
        self._parts = []
    def write(self, s):
        self._parts.append(s)
    def flush(self):
        pass
    def getvalue(self):
        return "".join(self._parts)


def io_capture(fn, argv):
    """Run code_validation.main(argv) with stdout/stderr captured. main() returns
    the int exit code; we also intercept sys.stdout/sys.stderr writes."""
    cap = _Captured()
    out_buf = io_StringIO()
    err_buf = io_StringIO()
    old_out, old_err = sys.stdout, sys.stderr
    sys.stdout = out_buf
    sys.stderr = err_buf
    try:
        cap.code = int(fn(argv))
    except SystemExit as exc:
        cap.code = int(exc.code) if isinstance(exc.code, int) else 1
    finally:
        sys.stdout = old_out
        sys.stderr = old_err
    cap.stdout = out_buf.getvalue()
    cap.stderr = err_buf.getvalue()
    return cap


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class RenderTests(unittest.TestCase):

    def test_render_substitutes_path_with_absolute(self):
        template = "The plan to validate is at: {{PATH}}\n"
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp) / "tmpl.md"
            tpath.write_text(template, encoding="utf-8")
            ppath = Path(tmp) / "plan.md"
            ppath.write_text("### Step 1\n", encoding="utf-8")
            out = io_capture(code_validation.main, [
                "render", "--template", str(tpath), "--plan", str(ppath),
            ])
            self.assertEqual(out.code, 0, out.stderr)
            self.assertNotIn("{{", out.stdout)
            # PATH resolves to the absolute path of the plan file.
            self.assertIn(str(ppath.resolve()), out.stdout)

    def test_render_rejects_unsubstituted_token(self):
        """A custom template carrying an unknown {{FOO}} token must exit 3."""
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp) / "tmpl.md"
            tpath.write_text("A {{FOO}} B {{PATH}}\n", encoding="utf-8")
            ppath = Path(tmp) / "plan.md"
            ppath.write_text("### Step 1\n", encoding="utf-8")
            out = io_capture(code_validation.main, [
                "render", "--template", str(tpath), "--plan", str(ppath),
            ])
            self.assertEqual(out.code, 3, out.stderr)
            self.assertIn("FOO", out.stderr)

    def test_render_exits_1_on_missing_template(self):
        with tempfile.TemporaryDirectory() as tmp:
            ppath = Path(tmp) / "plan.md"
            ppath.write_text("### Step 1\n", encoding="utf-8")
            out = io_capture(code_validation.main, [
                "render", "--template", str(Path(tmp) / "nope.md"),
                "--plan", str(ppath),
            ])
            self.assertEqual(out.code, 1, out.stderr)
            self.assertIn("cannot read template", out.stderr)

    def test_render_exits_1_on_binary_template(self):
        """A non-UTF-8 template must exit 1 cleanly, never raise
        UnicodeDecodeError as a traceback."""
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp) / "tmpl.md"
            tpath.write_bytes(b"\xff\xfe\x00binary\x00{{PATH}}\n")
            ppath = Path(tmp) / "plan.md"
            ppath.write_text("### Step 1\n", encoding="utf-8")
            out = io_capture(code_validation.main, [
                "render", "--template", str(tpath), "--plan", str(ppath),
            ])
            self.assertEqual(out.code, 1, out.stderr)
            self.assertIn("cannot read template", out.stderr)
            self.assertEqual(out.stdout, "")

    def test_render_default_template_resolves_to_validate_code_md(self):
        """With no --template flag, render resolves the default to
        prompts/validate-code.md under the skill dir. We point --skill-dir at a
        temp dir containing a prompts/validate-code.md with a {{PATH}} token and
        confirm it is used."""
        with tempfile.TemporaryDirectory() as tmp:
            skill_root = Path(tmp) / "skill"
            prompts_dir = skill_root / "prompts"
            prompts_dir.mkdir(parents=True)
            (prompts_dir / "validate-code.md").write_text(
                "AUDIT PROMPT {{PATH}}\n", encoding="utf-8"
            )
            ppath = Path(tmp) / "plan.md"
            ppath.write_text("### Step 1\n", encoding="utf-8")
            # --skill-dir is a top-level flag (before the subcommand); --plan
            # belongs to the render subcommand (after). argparse enforces this
            # ordering for subparsers.
            out = io_capture(code_validation.main, [
                "--skill-dir", str(skill_root),
                "render",
                "--plan", str(ppath),
            ])
            self.assertEqual(out.code, 0, out.stderr)
            self.assertIn("AUDIT PROMPT", out.stdout)
            self.assertIn(str(ppath.resolve()), out.stdout)
            self.assertNotIn("{{", out.stdout)


class PlanCheckTests(unittest.TestCase):

    def _write(self, tmp, name, body):
        p = Path(tmp) / name
        p.write_text(body, encoding="utf-8")
        return p

    def test_plan_check_passes_on_stepped_md(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._write(tmp, "good.md", "# Title\n\n### Step 1\n\ndo thing\n")
            out = io_capture(code_validation.main, ["plan-check", "--plan", str(p)])
            self.assertEqual(out.code, 0, out.stderr)
            # Prints the absolute path.
            printed = out.stdout.strip()
            self.assertTrue(printed.endswith("good.md"))
            self.assertTrue(os.path.isabs(printed), f"not absolute: {printed}")

    def test_plan_check_exits_2_on_missing_file(self):
        out = io_capture(code_validation.main, [
            "plan-check", "--plan", "/nonexistent/code-validation-selftest.md",
        ])
        self.assertEqual(out.code, 2, out.stderr)
        self.assertIn("does not exist", out.stderr)

    def test_plan_check_exits_2_on_empty_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._write(tmp, "empty.md", "")
            out = io_capture(code_validation.main, ["plan-check", "--plan", str(p)])
            self.assertEqual(out.code, 2, out.stderr)
            self.assertIn("empty", out.stderr)

    def test_plan_check_exits_2_on_non_md_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._write(tmp, "plan.txt", "### Step 1\n\ndo thing\n")
            out = io_capture(code_validation.main, ["plan-check", "--plan", str(p)])
            self.assertEqual(out.code, 2, out.stderr)
            self.assertIn(".md", out.stderr)

    def test_plan_check_exits_2_on_md_without_step_headings(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._write(tmp, "readme.md", "# A README\n\nSome prose only.\n")
            out = io_capture(code_validation.main, ["plan-check", "--plan", str(p)])
            self.assertEqual(out.code, 2, out.stderr)
            self.assertIn("### ", out.stderr)

    def test_plan_check_exits_2_on_empty_flag_value(self):
        """`-p ""` counts as not provided (SKILL.md Step 1) — clean exit 2,
        not an argparse traceback."""
        out = io_capture(code_validation.main, ["plan-check", "--plan", ""])
        self.assertEqual(out.code, 2, out.stderr)
        self.assertIn("no plan file given", out.stderr)

    def test_plan_check_exits_2_on_directory(self):
        """A directory is not a plan file — is_file() gate, no traceback."""
        with tempfile.TemporaryDirectory() as tmp:
            out = io_capture(code_validation.main, ["plan-check", "--plan", tmp])
            self.assertEqual(out.code, 2, out.stderr)
            self.assertEqual(out.stdout, "")

    def test_plan_check_exits_2_on_binary_md(self):
        """A binary file named *.md must exit 2 cleanly. Before the fix this
        raised UnicodeDecodeError and dumped a traceback at exit 1."""
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "binary.md"
            p.write_bytes(b"### Step 1\n\xd8\xff\x00\x80not utf8\n")
            out = io_capture(code_validation.main, ["plan-check", "--plan", str(p)])
            self.assertEqual(out.code, 2, out.stderr)
            self.assertIn("not UTF-8", out.stderr)
            self.assertEqual(out.stdout, "")

    def test_plan_check_suffix_gate_precedes_read(self):
        """A non-.md binary is rejected on the cheap suffix gate — we never
        slurp it. Guards the check-ordering fix."""
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "blob.bin"
            p.write_bytes(b"\x00\xff" * 32)
            out = io_capture(code_validation.main, ["plan-check", "--plan", str(p)])
            self.assertEqual(out.code, 2, out.stderr)
            self.assertIn(".md", out.stderr)
            self.assertNotIn("UTF-8", out.stderr)


class DefaultPlanTests(unittest.TestCase):
    """Auto-discovery for an omitted -p: exactly one *.md in <repo-root>/.plan
    resolves with zero prompts, and so does the one plan the pipeline signals
    single out; missing/empty/ambiguous all exit 2, which SKILL.md turns into
    a STOP with a failed signal (never a question). A regression that guesses
    here would validate the wrong plan."""

    def _in_tmp(self, build, cwd_rel="."):
        """Create a temp tree via build(root), chdir to root/cwd_rel, run
        default-plan, restore cwd. Returns the captured result."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build(root)
            prev = os.getcwd()
            os.chdir(root / cwd_rel)
            try:
                return io_capture(code_validation.main, ["default-plan"]), root
            finally:
                os.chdir(prev)

    def test_single_plan_resolves_with_zero_prompts(self):
        def build(root):
            (root / ".git").mkdir()
            d = root / ".plan"
            d.mkdir()
            (d / "only-plan.md").write_text("### Step 1\n", encoding="utf-8")
        out, _ = self._in_tmp(build)
        self.assertEqual(out.code, 0)
        self.assertTrue(out.stdout.strip().endswith("only-plan.md"))

    def test_single_plan_resolves_from_a_subdirectory(self):
        def build(root):
            (root / ".git").mkdir()
            (root / "src").mkdir()
            d = root / ".plan"
            d.mkdir()
            (d / "only-plan.md").write_text("### Step 1\n", encoding="utf-8")
        out, _ = self._in_tmp(build, cwd_rel="src")
        self.assertEqual(out.code, 0)
        self.assertTrue(out.stdout.strip().endswith("only-plan.md"))

    def test_missing_plan_folder_exits_2(self):
        out, _ = self._in_tmp(lambda root: (root / ".git").mkdir())
        self.assertEqual(out.code, 2)
        self.assertIn("no .plan/ folder", out.stderr)
        self.assertIn("-p", out.stderr)

    def test_empty_plan_folder_exits_2(self):
        def build(root):
            (root / ".git").mkdir()
            (root / ".plan").mkdir()
            (root / ".plan" / "notes.txt").write_text("x", encoding="utf-8")
        out, _ = self._in_tmp(build)
        self.assertEqual(out.code, 2)
        self.assertIn("no plan files", out.stderr)

    def test_two_plans_exits_2_and_lists_candidates(self):
        def build(root):
            (root / ".git").mkdir()
            d = root / ".plan"
            d.mkdir()
            (d / "a-plan.md").write_text("### Step 1\n", encoding="utf-8")
            (d / "b-plan.md").write_text("### Step 1\n", encoding="utf-8")
        out, _ = self._in_tmp(build)
        self.assertEqual(out.code, 2)
        self.assertIn("2 plans", out.stderr)
        self.assertIn("a-plan.md", out.stderr)
        self.assertIn("b-plan.md", out.stderr)

    def _signal(self, root, stem, stage, status="success", at="2026-11-11T10:00:00+00:00"):
        import json
        d = root / ".plan" / ".signals"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{stem}.{stage}.json").write_text(
            json.dumps({"status": status, "written_at": at}), encoding="utf-8")

    def _two_plans(self, root):
        (root / ".git").mkdir()
        d = root / ".plan"
        d.mkdir()
        (d / "a-plan.md").write_text("### Step 1\n", encoding="utf-8")
        (d / "b-plan.md").write_text("### Step 1\n", encoding="utf-8")

    def test_signals_single_out_the_one_pending_plan(self):
        def build(root):
            self._two_plans(root)
            self._signal(root, "a-plan", "execute")
            self._signal(root, "a-plan", "validate", at="2026-11-11T11:00:00+00:00")
            self._signal(root, "b-plan", "execute")
        out, _ = self._in_tmp(build)
        self.assertEqual(out.code, 0, out.stderr)
        self.assertTrue(out.stdout.strip().endswith("b-plan.md"))
        self.assertIn("NOTE:", out.stderr)

    def test_a_newer_upstream_signal_makes_the_plan_pending_again(self):
        def build(root):
            self._two_plans(root)
            self._signal(root, "a-plan", "validate", at="2026-11-10T09:00:00+00:00")
            self._signal(root, "a-plan", "execute", at="2026-11-11T09:00:00+00:00")
        out, _ = self._in_tmp(build)
        self.assertEqual(out.code, 0, out.stderr)
        self.assertTrue(out.stdout.strip().endswith("a-plan.md"))

    def test_two_pending_plans_still_exit_2(self):
        def build(root):
            self._two_plans(root)
            self._signal(root, "a-plan", "execute")
            self._signal(root, "b-plan", "execute")
        out, _ = self._in_tmp(build)
        self.assertEqual(out.code, 2)
        self.assertIn("2 plans", out.stderr)

    def test_failed_or_malformed_signals_never_select_a_plan(self):
        def build(root):
            self._two_plans(root)
            self._signal(root, "a-plan", "execute", status="failed")
            (root / ".plan" / ".signals" / "b-plan.execute.json").write_text(
                "not json", encoding="utf-8")
        out, _ = self._in_tmp(build)
        self.assertEqual(out.code, 2)

    def test_repo_root_walks_up_from_the_plan_without_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / ".git").mkdir()
            (root / "docs" / "plans").mkdir(parents=True)
            plan = root / "docs" / "plans" / "p.md"
            plan.write_text("### Step 1\n", encoding="utf-8")
            out = io_capture(code_validation.main, ["repo-root", "--plan", str(plan)])
            self.assertEqual(out.code, 0, out.stderr)
            self.assertEqual(out.stdout.strip(), str(root))

    def test_repo_root_without_git_is_the_parent_of_dot_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / ".plan").mkdir()
            plan = root / ".plan" / "p.md"
            plan.write_text("### Step 1\n", encoding="utf-8")
            out = io_capture(code_validation.main, ["repo-root", "--plan", str(plan)])
            self.assertEqual(out.stdout.strip(), str(root))

    def test_skill_md_pins_the_zero_prompt_contract(self):
        raw = (SCRIPTS_DIR.parent / "SKILL.md").read_text(encoding="utf-8")
        # Collapse the markdown line wrapping so the pinned phrases match
        # regardless of where the prose happens to break.
        flat = re.sub(r"\s+", " ", raw)
        self.assertIn("default-plan", flat)
        self.assertIn("Do NOT ask for confirmation", flat,
                      "a single discovered plan must run without a prompt")


class SkillMdShellTests(unittest.TestCase):
    """The SKILL.md bash blocks are copy-pasted verbatim into a live shell by the
    agent running the skill. That shell is whatever the user runs — commonly zsh.
    These guard the contract those blocks must honor."""

    SKILL_MD = Path(__file__).resolve().parent.parent / "SKILL.md"

    # zsh makes these read-only specials (or ties them to another variable), so
    # assigning to one aborts the block mid-gate. `status` is the one that bit:
    # `status=$?` errored, `$status` then read the FAILED assignment's code, and
    # a perfectly valid plan was falsely rejected before Step 3 ever ran.
    ZSH_RESERVED = {
        "status", "pipestatus", "path", "argv",
        "LINENO", "PPID", "ZSH_VERSION", "ZSH_NAME",
    }

    _FENCE = re.compile(r"```(?:bash|sh)\n(.*?)```", re.DOTALL)
    _ASSIGN = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)=", re.MULTILINE)

    def _blocks(self):
        self.assertTrue(self.SKILL_MD.is_file(), f"missing {self.SKILL_MD}")
        blocks = self._FENCE.findall(self.SKILL_MD.read_text(encoding="utf-8"))
        self.assertTrue(blocks, "SKILL.md has no bash blocks — contract changed?")
        return blocks

    def test_skill_md_assigns_no_zsh_reserved_names(self):
        offenders = []
        for block in self._blocks():
            for name in self._ASSIGN.findall(block):
                if name in self.ZSH_RESERVED:
                    offenders.append(name)
        self.assertEqual(
            offenders, [],
            f"SKILL.md assigns zsh-reserved name(s) {sorted(set(offenders))}; "
            "the block breaks under zsh. Use `rc` for exit codes.",
        )

    def test_skill_md_blocks_parse_under_sh(self):
        """Every block must at least be syntactically valid POSIX shell."""
        for i, block in enumerate(self._blocks()):
            with self.subTest(block=i):
                proc = subprocess.run(
                    ["sh", "-n"], input=block, text=True,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)


class ProductionCleanupContractTests(unittest.TestCase):
    """Tripwires for LAW 5 (production cleanup). The sweep lives in prose —
    the template and SKILL.md — so a hand-edit that drops it would fail
    silently at audit time. These pin the load-bearing phrases offline."""

    SKILL_DIR = Path(__file__).resolve().parent.parent

    @classmethod
    def setUpClass(cls):
        cls.template = (cls.SKILL_DIR / "prompts" / "validate-code.md").read_text(
            encoding="utf-8")
        cls.skill_md = (cls.SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")

    def test_template_has_cleanup_phase_before_final_report(self):
        cleanup = self.template.find("## Phase 5 — Production Cleanup Sweep")
        report = self.template.find("## Phase 6 — Final Report")
        self.assertNotEqual(cleanup, -1, "cleanup phase heading missing")
        self.assertNotEqual(report, -1, "final report is no longer Phase 6")
        self.assertLess(cleanup, report, "cleanup must precede the report")

    def test_template_names_the_debris_classes(self):
        for marker in ("console.log", "debugger", "TODO/FIXME",
                       "commented-out code", "Unused code", "imports"):
            self.assertIn(marker, self.template,
                          f"debris class {marker!r} dropped from the sweep")

    def test_template_reverifies_after_sweep_and_bans_git(self):
        self.assertIn("re-run the Phase 4 verification", self.template)
        self.assertIn("no commits, no branches", self.template)

    def test_template_nonnegotiable_pins_the_sweep(self):
        self.assertIn("Never leave developer debris", self.template)

    def test_skill_md_carries_law_5_and_the_c_counter(self):
        self.assertIn("LAW 5", self.skill_md)
        self.assertIn("{C} files production-cleaned", self.skill_md)

    def test_template_keeps_the_single_path_placeholder(self):
        tokens = set(re.findall(r"\{\{[A-Z_]+\}\}", self.template))
        self.assertEqual(tokens, {"{{PATH}}"},
                         "render substitutes exactly one token — {{PATH}}")


class PrCleanContractTests(unittest.TestCase):
    """Tripwires for the v1.6 PR-clean rules: the Phase 5a scaffolding
    teardown (generated tests/mocks/stubs are deleted after proving the
    work), the 5b zero-comment production polish, and the 5c .gitignore/.plan
    repo hygiene gate. All three live in prose, so a hand-edit that drops one
    would fail silently at audit time."""

    SKILL_DIR = Path(__file__).resolve().parent.parent

    @classmethod
    def setUpClass(cls):
        cls.template = (cls.SKILL_DIR / "prompts" / "validate-code.md").read_text(
            encoding="utf-8")
        cls.skill_md = (cls.SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        cls.readme = (cls.SKILL_DIR / "README.md").read_text(encoding="utf-8")

    def test_phase5_has_three_ordered_passes_before_the_report(self):
        teardown = self.template.find("### 5a — Test scaffolding teardown")
        polish = self.template.find("### 5b — Production polish")
        hygiene = self.template.find("### 5c — Repo hygiene gate")
        report = self.template.find("## Phase 6 — Final Report")
        for pos, name in ((teardown, "5a teardown"), (polish, "5b polish"),
                          (hygiene, "5c hygiene"), (report, "Phase 6")):
            self.assertNotEqual(pos, -1, f"{name} heading missing")
        self.assertLess(teardown, polish, "teardown must precede polish")
        self.assertLess(polish, hygiene, "polish must precede the hygiene gate")
        self.assertLess(hygiene, report, "the sweep must precede the report")

    def test_teardown_is_strict_and_names_the_scaffolding_classes(self):
        for marker in ("mock", "stub", "fixture", "harness", "DELETED"):
            self.assertIn(marker, self.template,
                          f"scaffolding class {marker!r} dropped from 5a")
        self.assertIn("zero tolerance", self.template)
        self.assertIn("pre-date this change", self.template,
                      "the pre-existing-tests survivor rule is load-bearing")
        self.assertIn("explicitly names as a deliverable", self.template,
                      "the plan-named-deliverable survivor rule is load-bearing")

    def test_template_encourages_test_creation_before_teardown(self):
        self.assertIn("encouraged", self.template,
                      "creating proof tests must stay encouraged — the rule "
                      "is teardown-after-proof, not no-tests")

    def test_zero_comment_policy_pinned(self):
        self.assertIn("zero-comment policy", self.template)
        self.assertIn("AI-generated notes", self.template)
        self.assertIn("User-facing output is NOT debris", self.template,
                      "CLI/interface informational output must stay exempt")

    def test_repo_hygiene_gate_pinned(self):
        for marker in (".plan", ".gitignore", "git rm -r --cached",
                       "read-only inspection"):
            self.assertIn(marker, self.template,
                          f"hygiene-gate marker {marker!r} dropped from 5c")

    def test_skill_md_and_readme_carry_the_s_counter(self):
        self.assertIn("{S} scaffolding files removed", self.skill_md)
        self.assertIn("{S} scaffolding files removed", self.readme)
        self.assertIn("Scaffolding teardown", self.skill_md)
        self.assertIn("Repo hygiene gate", self.readme)


class ImprovementMandateContractTests(unittest.TestCase):
    """Tripwires for LAW 7 (improve, don't just approve). The executor runs a
    lower-tier model, so validation must refactor its output to production
    grade — the mandate lives in prose, so pin its load-bearing phrases."""

    SKILL_DIR = Path(__file__).resolve().parent.parent

    @classmethod
    def setUpClass(cls):
        cls.template = (cls.SKILL_DIR / "prompts" / "validate-code.md").read_text(
            encoding="utf-8")
        cls.skill_md = (cls.SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")

    def test_phase3_has_three_ordered_passes_before_verification(self):
        fix = self.template.find("### 3a — Fix & fill")
        refactor = self.template.find("### 3b — Refactor to production grade")
        gate = self.template.find("### 3c — Staff-review gate")
        verify = self.template.find("## Phase 4 — Verify Everything Works")
        for pos, name in ((fix, "3a"), (refactor, "3b"), (gate, "3c"),
                          (verify, "Phase 4")):
            self.assertNotEqual(pos, -1, f"{name} heading missing")
        self.assertLess(fix, refactor)
        self.assertLess(refactor, gate)
        self.assertLess(gate, verify, "refactors must be proven by Phase 4")

    def test_template_frames_executor_output_as_a_first_draft(self):
        self.assertIn("lower-tier", self.template)
        self.assertIn("Improve, don't just approve", self.template)
        self.assertIn("Never approve executor code as-is", self.template)
        self.assertIn("zero comments", self.template)

    def test_refactors_name_their_property_and_skip_churn(self):
        self.assertIn("churn", self.template)
        self.assertIn("names the property it improves", self.template)

    def test_skill_md_carries_law_7_and_the_r_counter(self):
        self.assertIn("LAW 7", self.skill_md)
        self.assertIn("{R} improvements made", self.skill_md)


class PlanDeletionContractTests(unittest.TestCase):
    """Tripwires for LAW 6 (end-of-run plan deletion). The close-out lives in
    SKILL.md prose, so a hand-edit that drops it would fail silently — the
    plan would linger and the user would never see the ready signal."""

    SKILL_DIR = Path(__file__).resolve().parent.parent

    @classmethod
    def setUpClass(cls):
        cls.skill_md = (cls.SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        cls.readme = (cls.SKILL_DIR / "README.md").read_text(encoding="utf-8")

    def test_skill_md_carries_law_6_and_the_deletion_line(self):
        self.assertIn("LAW 6", self.skill_md)
        self.assertIn("PLAN DELETED —", self.skill_md)
        self.assertIn("same session", self.skill_md,
                      "the same-session continuation note is part of the contract")

    def test_integrity_check_precedes_the_deletion_step(self):
        check = self.skill_md.find("## Step 5")
        close_out = self.skill_md.find("## Step 7")
        self.assertNotEqual(check, -1, "Step 5 integrity check heading missing")
        self.assertNotEqual(close_out, -1, "Step 7 close-out heading missing")
        self.assertLess(check, close_out,
                        "the mtime check must run before the plan is deleted")

    def test_failed_audits_keep_the_plan(self):
        self.assertIn("NEVER deletes the plan", self.skill_md,
                      "a failed/aborted audit must keep its plan for the re-run")

    def test_readme_documents_the_close_out(self):
        self.assertIn("PLAN DELETED —", self.readme)

    def test_skill_md_routes_the_deletion_through_close_out(self):
        """The prose must call the subcommand, not hand-roll `rm`.

        The regression this pins: Step 7 used to be a `rm -f` the model had to
        remember plus a sentence it wrote itself. Those are uncoupled, so the
        sentence got emitted without the deletion. The line must now come from
        close-out's stdout.
        """
        self.assertIn("close-out", self.skill_md,
                      "Step 7 must invoke the close-out subcommand")
        self.assertNotIn('rm -f "$PLAN_ABS"', self.skill_md,
                         "the hand-rolled rm is what let the claim outrun the act")
        self.assertIn("verbatim", self.skill_md,
                      "the closing line must be relayed, not composed")
        self.assertIn("Never type the `PLAN DELETED` line yourself", self.skill_md)


class CloseOutTests(unittest.TestCase):
    """Behavioural coverage for `close-out` — the subcommand that makes the
    LAW 6 announcement a consequence of the deletion instead of a claim about
    it. Prose tripwires cannot catch 'announced but never deleted'; these can,
    because the line only ever reaches stdout when the file is really gone."""

    def test_deletes_the_plan_and_prints_the_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = Path(tmp) / "plan.md"
            plan.write_text("### Step 1\n", encoding="utf-8")
            out = io_capture(code_validation.main, ["close-out", "--plan", str(plan)])
            self.assertEqual(out.code, 0, out.stderr)
            self.assertFalse(plan.exists(), "the plan file must actually be gone")
            self.assertIn("PLAN DELETED —", out.stdout)
            self.assertIn(str(plan.resolve()), out.stdout)
            self.assertIn("same session", out.stdout,
                          "the continuation note is part of the contract")

    def test_stdout_is_the_whole_announcement_on_one_line(self):
        """The model relays stdout verbatim as its final line, so stdout must
        be exactly that line — nothing to trim, nothing to reassemble."""
        with tempfile.TemporaryDirectory() as tmp:
            plan = Path(tmp) / "plan.md"
            plan.write_text("### Step 1\n", encoding="utf-8")
            out = io_capture(code_validation.main, ["close-out", "--plan", str(plan)])
            lines = [ln for ln in out.stdout.splitlines() if ln.strip()]
            self.assertEqual(len(lines), 1, f"expected one line, got {lines!r}")
            self.assertTrue(lines[0].startswith("PLAN DELETED — "))
            self.assertTrue(lines[0].endswith("continue right here."))

    def test_undeletable_plan_prints_no_success_line(self):
        """The load-bearing property: a failed deletion yields EMPTY stdout, so
        there is no line to relay and the run cannot claim a deletion."""
        with tempfile.TemporaryDirectory() as tmp:
            holder = Path(tmp) / "locked"
            holder.mkdir()
            plan = holder / "plan.md"
            plan.write_text("### Step 1\n", encoding="utf-8")
            os.chmod(holder, 0o500)  # read+execute: cannot unlink children
            try:
                out = io_capture(code_validation.main, ["close-out", "--plan", str(plan)])
                if out.code == 0:
                    self.skipTest("filesystem/user ignores directory write perms (root?)")
                self.assertEqual(out.code, 1)
                self.assertEqual(out.stdout.strip(), "",
                                 "a failed deletion must print NOTHING to stdout")
                self.assertIn("WARN: could not delete", out.stderr)
                self.assertTrue(plan.exists())
            finally:
                os.chmod(holder, 0o700)

    def test_already_absent_is_idempotent_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = Path(tmp) / "gone.md"
            out = io_capture(code_validation.main, ["close-out", "--plan", str(plan)])
            self.assertEqual(out.code, 0, out.stderr)
            self.assertIn("PLAN DELETED —", out.stdout)
            self.assertIn("already absent", out.stderr,
                          "stderr must be honest that we did not do the removing")

    def test_refuses_a_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "dot-plan.md"
            target.mkdir()
            out = io_capture(code_validation.main, ["close-out", "--plan", str(target)])
            self.assertEqual(out.code, 2)
            self.assertEqual(out.stdout.strip(), "")
            self.assertIn("refusing to delete a directory", out.stderr)
            self.assertTrue(target.is_dir(), "the directory must survive")

    def test_refuses_a_non_md_file(self):
        """A mis-set PLAN_ABS must not be able to delete arbitrary files."""
        with tempfile.TemporaryDirectory() as tmp:
            victim = Path(tmp) / "important.db"
            victim.write_text("payload", encoding="utf-8")
            out = io_capture(code_validation.main, ["close-out", "--plan", str(victim)])
            self.assertEqual(out.code, 2)
            self.assertEqual(out.stdout.strip(), "")
            self.assertIn("refusing to delete a non-.md file", out.stderr)
            self.assertTrue(victim.exists(), "a non-plan file must survive")

    def test_only_the_named_file_is_touched(self):
        """Sibling plans and the containing folder must survive the close-out."""
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / ".plan"
            plan_dir.mkdir()
            target = plan_dir / "a.md"
            sibling = plan_dir / "b.md"
            target.write_text("### Step 1\n", encoding="utf-8")
            sibling.write_text("### Step 1\n", encoding="utf-8")
            out = io_capture(code_validation.main, ["close-out", "--plan", str(target)])
            self.assertEqual(out.code, 0, out.stderr)
            self.assertFalse(target.exists())
            self.assertTrue(sibling.exists(), "sibling plans must survive")
            self.assertTrue(plan_dir.is_dir(), "the .plan folder must survive")


class SweepScanTests(unittest.TestCase):
    """`sweep-scan` turns the checkable half of the Phase 5 sweep into a tool
    result: BLOCK findings exit 1, REVIEW findings are listed and exit 0."""

    DIFF_HEAD = "--- a/{p}\n+++ b/{p}\n@@ -1,0 +5,{n} @@\n"

    def _scan(self, path, added, new_files=None, plan=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            diff = root / "c.diff"
            diff.write_text(self.DIFF_HEAD.format(p=path, n=len(added))
                            + "".join(f"+{line}\n" for line in added),
                            encoding="utf-8")
            argv = ["sweep-scan", "--diff", str(diff)]
            if new_files is not None:
                lst = root / "new.txt"
                lst.write_text("\n".join(new_files) + "\n", encoding="utf-8")
                argv += ["--files-from", str(lst)]
            if plan is not None:
                pl = root / "plan.md"
                pl.write_text(plan, encoding="utf-8")
                argv += ["--plan", str(pl)]
            return io_capture(code_validation.main, argv)

    def test_clean_change_exits_zero(self):
        out = self._scan("src/a.py", ["def total(items):", "    return sum(items)"])
        self.assertEqual(out.code, 0, out.stdout)
        self.assertIn("0 blocking, 0 to review", out.stdout)

    def test_blocking_debris_exits_one_with_file_and_line(self):
        out = self._scan("src/a.ts", [
            "console.log(x);", "it.only('a', () => {});", "// TODO: later",
            "<<<<<<< HEAD", "Co-Authored-By: Claude <x@y>", "debugger;"])
        self.assertEqual(out.code, 1)
        for marker in ("BLOCK debug src/a.ts:5", "BLOCK focused-test src/a.ts:6",
                       "BLOCK note src/a.ts:7", "BLOCK conflict-marker src/a.ts:8",
                       "BLOCK ai-note src/a.ts:9", "BLOCK debug src/a.ts:10"):
            self.assertIn(marker, out.stdout)

    def test_secrets_block_and_are_never_echoed(self):
        key = "AKIA" + "ABCDEFGHIJKLMNOP"
        out = self._scan("cfg.py", [f'KEY = "{key}"'])
        self.assertEqual(out.code, 1)
        self.assertIn("BLOCK secret cfg.py:5: [redacted]", out.stdout)
        self.assertNotIn(key, out.stdout)

    def test_review_tier_lists_but_does_not_fail(self):
        out = self._scan("src/a.py", [
            "# explains the next line", "print(total)", "x = 1  # noqa: E501",
            "#!/usr/bin/env python3", "# type: ignore"])
        self.assertEqual(out.code, 0, out.stdout)
        self.assertIn("REVIEW comment src/a.py:5", out.stdout)
        self.assertIn("REVIEW output src/a.py:6", out.stdout)
        self.assertIn("REVIEW suppression src/a.py:7", out.stdout)
        self.assertNotIn("src/a.py:8", out.stdout)
        self.assertNotIn("comment src/a.py:9", out.stdout)

    def test_markdown_headings_are_not_comments(self):
        out = self._scan("README.md", ["# Title", "-- not sql"])
        self.assertIn("0 blocking, 0 to review", out.stdout)

    def test_generated_scaffolding_blocks_unless_the_plan_names_it(self):
        plan = "## Test deliverables\n- `tests/test_keep.py`\n\n## Risks\nNone.\n"
        out = self._scan("src/a.py", ["x = 1"],
                         new_files=["tests/test_keep.py", "tests/test_drop.py",
                                    "src/__mocks__/api.ts", "notes.bak"],
                         plan=plan)
        self.assertEqual(out.code, 1)
        self.assertIn("BLOCK scaffolding tests/test_drop.py", out.stdout)
        self.assertIn("BLOCK scaffolding src/__mocks__/api.ts", out.stdout)
        self.assertIn("BLOCK scratch-file notes.bak", out.stdout)
        self.assertNotIn("test_keep.py", out.stdout)

    def test_removed_and_context_lines_are_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            diff = Path(tmp) / "c.diff"
            diff.write_text("--- a/a.js\n+++ b/a.js\n@@ -1,2 +1,2 @@\n"
                            "-console.log(1);\n console.log(2);\n+ok();\n",
                            encoding="utf-8")
            out = io_capture(code_validation.main, ["sweep-scan", "--diff", str(diff)])
        self.assertEqual(out.code, 0, out.stdout)

    def test_no_input_is_a_usage_error(self):
        self.assertEqual(io_capture(code_validation.main, ["sweep-scan"]).code, 2)


class SignalTests(unittest.TestCase):
    """Pipeline stage signal (v1.7.0): one atomic JSON file per stage under
    <repo-root>/.plan/.signals/, so external automation can drive the
    plan → execute → validate pipeline without parsing chat. The validate
    signal is the pipeline's terminal marker — written before close-out, it
    survives the plan deletion."""

    STAGE = "validate"
    SKILL = "code-validation"

    def _run(self, argv, build=None, cwd_rel="."):
        """Run `signal` inside a temp repo; return (captured, {name: json})
        for every file left in .plan/.signals/."""
        import json
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            if build:
                build(root)
            prev = os.getcwd()
            os.chdir(root / cwd_rel)
            try:
                cap = io_capture(code_validation.main, argv)
            finally:
                os.chdir(prev)
            files = {}
            sig_dir = root / ".plan" / ".signals"
            if sig_dir.is_dir():
                for f in sorted(sig_dir.iterdir()):
                    if f.name.endswith(".json"):
                        files[f.name] = json.loads(f.read_text(encoding="utf-8"))
                    else:
                        files[f.name] = None  # a leftover .tmp is a bug
            return cap, files

    def test_success_signal_has_the_full_schema(self):
        def build(root):
            (root / "a-plan.md").write_text("### Step\n", encoding="utf-8")
        cap, files = self._run(
            ["signal", "--status", "success", "--plan", "a-plan.md",
             "--detail", "VALIDATION COMPLETE — 12 plan items verified, 2 fixed,"
             " 1 gaps filled, 4 improvements made, 5 files production-cleaned, 3 scaffolding files removed."],
            build=build)
        self.assertEqual(cap.code, 0, cap.stderr)
        name = f"a-plan.{self.STAGE}.json"
        self.assertEqual(list(files), [name])
        sig = files[name]
        self.assertEqual(sig["schema"], 1)
        self.assertEqual(sig["skill"], self.SKILL)
        self.assertEqual(sig["stage"], self.STAGE)
        self.assertEqual(sig["status"], "success")
        self.assertTrue(os.path.isabs(sig["plan"]))
        self.assertTrue(sig["plan"].endswith("a-plan.md"))
        self.assertIn("VALIDATION COMPLETE", sig["detail"])
        self.assertTrue(sig["written_at"])
        # The signal path is printed for the harness, and no .tmp remains.
        self.assertTrue(cap.stdout.strip().endswith(name))

    def test_failed_signal_without_plan_uses_pipeline_stem(self):
        cap, files = self._run(
            ["signal", "--status", "failed", "--detail", "plan-check rejected"])
        self.assertEqual(cap.code, 0, cap.stderr)
        name = f"pipeline.{self.STAGE}.json"
        self.assertEqual(list(files), [name])
        self.assertEqual(files[name]["status"], "failed")
        self.assertEqual(files[name]["plan"], "")

    def test_signal_survives_close_out(self):
        """The terminal-marker guarantee: signal first, close-out second —
        the plan file is gone, the verdict is not."""
        import json
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            plan = root / ".plan" / "done-plan.md"
            plan.parent.mkdir()
            plan.write_text("### Step 1\n", encoding="utf-8")
            prev = os.getcwd()
            os.chdir(root)
            try:
                sig = io_capture(code_validation.main, [
                    "signal", "--status", "success", "--plan", str(plan)])
                out = io_capture(code_validation.main, [
                    "close-out", "--plan", str(plan)])
            finally:
                os.chdir(prev)
            self.assertEqual(sig.code, 0, sig.stderr)
            self.assertEqual(out.code, 0, out.stderr)
            self.assertFalse(plan.exists())
            sig_file = root / ".plan" / ".signals" / f"done-plan.{self.STAGE}.json"
            self.assertTrue(sig_file.is_file(),
                            "the validate signal must survive close-out")
            payload = json.loads(sig_file.read_text(encoding="utf-8"))
            self.assertEqual(payload["status"], "success")

    def test_signals_dir_never_counts_as_a_plan(self):
        """default-plan must keep resolving the single *.md even with a
        .signals directory (and its JSON) sitting inside .plan/."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            d = root / ".plan"
            d.mkdir()
            (d / "only-plan.md").write_text("### Step\n", encoding="utf-8")
            (d / ".signals").mkdir()
            (d / ".signals" / f"only-plan.{self.STAGE}.json").write_text(
                "{}", encoding="utf-8")
            prev = os.getcwd()
            os.chdir(root)
            try:
                out = io_capture(code_validation.main, ["default-plan"])
            finally:
                os.chdir(prev)
            self.assertEqual(out.code, 0, out.stderr)
            self.assertTrue(out.stdout.strip().endswith("only-plan.md"))

    def test_signal_resolves_repo_root_from_subdir(self):
        def build(root):
            (root / "src").mkdir()
        cap, files = self._run(
            ["signal", "--status", "failed"], build=build, cwd_rel="src")
        self.assertEqual(cap.code, 0, cap.stderr)
        # Landed at the repo ROOT's .plan/.signals even though cwd was src/.
        self.assertEqual(list(files), [f"pipeline.{self.STAGE}.json"])

    def test_invalid_status_is_rejected(self):
        cap, files = self._run(["signal", "--status", "done"])
        self.assertEqual(cap.code, 2)
        self.assertEqual(files, {})


class DocsContractTests(unittest.TestCase):
    """Pins the expert-awareness contract added in v1.5.0: the gstack expert
    roster ships with the skill, carries a verifiable gstack version pin
    (install.sh's doctor greps it for drift detection), SKILL.md actually
    routes to it, and the two version declarations stay in lockstep."""

    SKILL_DIR = SCRIPTS_DIR.parent

    def test_gstack_experts_file_exists_with_version_pin(self):
        experts = self.SKILL_DIR / "prompts" / "gstack-experts.md"
        self.assertTrue(experts.is_file(), "prompts/gstack-experts.md missing")
        text = experts.read_text(encoding="utf-8")
        # Same single-line shape install.sh's doctor greps for; the HIGHEST
        # version found is the effective pin (mirrors its `sort -V | tail`).
        versions = re.findall(r"gstack (\d+\.\d+(?:\.\d+)*)", text)
        self.assertTrue(versions, "no 'gstack X.Y.Z' pin in gstack-experts.md")
        pin = max(tuple(int(p) for p in v.split(".")) for v in versions)
        # The pin must be 1.68+ (the roster facts — /review dispatch rules,
        # guardrail fail-closed, evidence binding — were verified there).
        self.assertGreaterEqual(pin[:2], (1, 68))

    def test_skill_md_references_the_experts_file(self):
        text = (self.SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("gstack-experts.md", text)

    def test_experts_file_names_the_review_specialists(self):
        """The /review mechanics section must keep the full specialist set —
        the force-flag advisory in SKILL.md Step 6 depends on it."""
        text = (self.SKILL_DIR / "prompts" / "gstack-experts.md").read_text(
            encoding="utf-8")
        for specialist in ("testing", "maintainability", "security",
                           "performance", "data-migration", "api-contract",
                           "design", "state-machines", "simplification",
                           "cross-cutting", "--army", "--all-specialists"):
            self.assertIn(specialist, text, f"missing specialist: {specialist}")

    def test_experts_file_covers_the_shared_code_tier(self):
        """gstack 1.89 split shared-code advice from defects; the roster must
        carry /deslop-shared-libs and the ASK-only advisory contract."""
        text = (self.SKILL_DIR / "prompts" / "gstack-experts.md").read_text(
            encoding="utf-8")
        self.assertIn("`/deslop-shared-libs`", text)
        self.assertIn("[ADVISORY]", text)

    CHAIN_SAFE = ("qa-only", "build-check", "deslop-shared-libs", "test-audit",
                  "health", "complexity-killer", "ci-audit")

    def _doc(self, *parts):
        return self.SKILL_DIR.joinpath(*parts).read_text(encoding="utf-8")

    def _prompt_docs(self):
        docs = [self.SKILL_DIR / "SKILL.md"]
        docs += sorted((self.SKILL_DIR / "agents").glob("*.yaml"))
        docs += [p for p in sorted((self.SKILL_DIR / "prompts").glob("*.md"))
                 if p.name != "gstack-contract.md"]
        return docs

    def test_no_document_tells_the_agent_to_delete_recursively(self):
        """gstack's always-on destructive-command check asks a person before a
        recursive delete, which stalls an unattended run."""
        for doc in self._prompt_docs():
            self.assertNotRegex(doc.read_text(encoding="utf-8"),
                                r"(?<!git )\brm\s+-[a-zA-Z]*[rR]", doc.name)

    def test_cleanup_deletes_named_files_then_the_empty_folder(self):
        text = self._doc("SKILL.md")
        self.assertIn('rm -f "${TMP:?}/', text)
        self.assertIn('rmdir "$TMP"', text)

    def test_retired_and_harness_owned_names_are_never_routed_to(self):
        for doc in self._prompt_docs():
            hits = re.findall(r"`/(?:cso|verify|ship|investigate|connect-chrome)\b",
                              doc.read_text(encoding="utf-8"))
            self.assertEqual(hits, [], doc.name)

    def test_chain_safe_tier_is_the_same_in_skill_and_experts_file(self):
        skill = self._doc("SKILL.md")
        tier = skill[skill.index("**Chain-safe**"):skill.index("**Explicit-only**")]
        row = next(line for line in self._doc("prompts", "gstack-experts.md").splitlines()
                   if line.startswith("| Chain-safe |"))
        for name in self.CHAIN_SAFE:
            self.assertIn(f"`{name}`", tier)
            self.assertIn(f"`/{name}`", row)
        for name in ("qa", "gstack-ship", "document-release", "land-and-deploy"):
            self.assertNotIn(f"`{name}`", tier)
            self.assertNotIn(f"`/{name}`", row)

    def test_git_writer_scan_is_checked_before_the_chain_safe_tier(self):
        skill = self._doc("SKILL.md")
        self.assertLess(skill.index("**Git writer wins**"), skill.index("**Chain-safe**"))

    def test_chained_experts_start_spawned_and_are_never_installed(self):
        for text in (self._doc("SKILL.md"), self._doc("prompts", "gstack-experts.md")):
            self.assertIn("GSTACK_SESSION_KIND=spawned", text)
            self.assertIn("SESSION_KIND: spawned", text)
        self.assertIn("not installed: /<skill>", self._doc("SKILL.md"))
        self.assertIn("Never run that", self._doc("prompts", "gstack-experts.md"))

    def test_guardrail_denials_stay_final(self):
        for text in (self._doc("SKILL.md"), self._doc("prompts", "gstack-experts.md")):
            flat = " ".join(text.split()).lower()
            self.assertIn("never rephrase the command", flat)
            self.assertIn("/freeze", flat)

    def test_teardown_and_gate_integrity_rules_in_template(self):
        text = self._doc("prompts", "validate-code.md")
        for needle in ("Delete by name, never recursively", "Gate integrity",
                       "more than zero tests", "Improve, don't just approve"):
            self.assertIn(needle, text)

    def test_versions_in_lockstep(self):
        import json
        skill_text = (self.SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        m = re.search(r'^version:\s*"([^"]+)"', skill_text, re.MULTILINE)
        assert m is not None, "no version in SKILL.md frontmatter"
        plugin = json.loads(
            (self.SKILL_DIR / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(m.group(1), plugin["version"],
                         "SKILL.md and plugin.json versions drifted")

    def test_residual_risk_evidence_rule_in_template(self):
        """Phase 6's Residual-risks item must keep the evidence requirement
        (gstack ≥ 1.65: a claimed limitation needs the verbatim probe)."""
        text = (self.SKILL_DIR / "prompts" / "validate-code.md").read_text(
            encoding="utf-8")
        self.assertIn("verbatim probe output", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
