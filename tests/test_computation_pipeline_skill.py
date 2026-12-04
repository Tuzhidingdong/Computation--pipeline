"""Lightweight consistency checks for the top-level Computation Pipeline Agent Skill."""
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
CLI_PATH = ROOT / "pipeline_contracts" / "cli.py"
SKILL_PATH = ROOT / "skills" / "computation-pipeline" / "SKILL.md"
README_PATH = ROOT / "README.md"


class ComputationPipelineSkillContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cli = CLI_PATH.read_text(encoding="utf-8")
        cls.skill = SKILL_PATH.read_text(encoding="utf-8")

    def assert_project_command(self, command):
        self.assertIn("project_sub.add_parser", self.cli)
        self.assertIn(f'"{command}"', self.cli)
        self.assertIn(f"project {command}", self.skill)

    def test_skill_exists_and_is_indexed(self):
        self.assertTrue(SKILL_PATH.is_file())
        readme = README_PATH.read_text(encoding="utf-8")
        self.assertIn("skills/computation-pipeline/SKILL.md", readme)

    def test_owner_facing_scientific_only_gate_is_mandatory(self):
        for required in (
            "Owner-Facing Scientific-Only Gate",
            "Never ask the Owner",
            "owner_authorizer factory path",
            "CLI argument/flag names",
            "JSON Schema",
            "single-target or multi-target batches",
            "question_zh / question_en",
            "Word/source clue",
            "A/B/C options",
            "core-hour/resource consumption",
            "recommended option",
            "Fast / Balanced / High-Accuracy",
            "1A, 2B",
            "system, not the Owner, assembles",
            "Freeze",
            "--authorize-submit",
        ):
            self.assertIn(required, self.skill)

        self.assertIn(
            "Inspect pipeline_contracts/",
            self.skill,
        )
        self.assertIn(
            "pending_questions[].owner_facing.question_zh",
            self.skill,
        )
        self.assertIn(
            "Do not ask the Owner to author, paste, debug, or format a Project Profile JSON file.",
            self.skill,
        )

    def test_skill_does_not_request_owner_to_supply_implementation_json(self):
        self.assertNotIn(
            "Ask the user to provide the existing approved local Project Profile JSON",
            self.skill,
        )
        self.assertIn("do not convert it into an Owner question.", self.skill)

    def test_project_intake_commands_modes_and_options_match_cli(self):
        for command in ("start-input", "resume-input", "start-text", "resume-text"):
            self.assert_project_command(command)

        for mode in (
            "DOCX",
            "TEXT",
            "STRUCTURE_ONLY",
            "STRUCTURE_AND_INPUTS",
            "RESULT_FILE",
        ):
            self.assertIn(f'"{mode}"', self.cli)
            self.assertIn(f"`{mode}`", self.skill)

        for option in (
            "--profile-file",
            "--selected-model-candidate-id",
            "--state-db",
            "--output-root",
        ):
            self.assertIn(option, self.cli)
            self.assertIn(option, self.skill)

    def test_project_lifecycle_entrypoints_match_cli(self):
        for command in (
            "structure-inventory",
            "select-structures",
            "evidence-review",
            "bind-secondary-evidence",
            "approve-evidence-owner",
            "generate-models",
            "freeze-plan",
            "prepare-inputs",
            "confirm",
            "plan",
            "research",
            "decisions",
            "submit-owner-decision",
            "revoke-owner-decision",
            "approve-decision",
            "attach-validation-reports",
            "approve",
        ):
            self.assert_project_command(command)

        self.assertIn(
            '("preflight-prepared-inputs", "execute-prepared-inputs")',
            self.cli,
        )
        self.assertIn('("status","review","report")', self.cli)
        for command in (
            "preflight-prepared-inputs",
            "execute-prepared-inputs",
            "status",
            "review",
            "report",
        ):
            self.assertIn(f"project {command}", self.skill)

    def test_input_generation_three_tier_contract_is_mandatory_and_documented(self):
        for token in (
            "input-generation-options",
            "--input-generation-tier",
            "--input-generation-overrides-file",
            "Fast",
            "Balanced",
            "High-Accuracy",
        ):
            self.assertIn(token, self.cli)
            self.assertIn(token, self.skill)

        self.assertIn("requires_scientific_revalidation", self.skill)
        self.assertIn("input_generation", self.cli)
        self.assertIn("vacuum", self.skill.lower())
        self.assertIn("CUTOFF", self.skill)
        self.assertIn("EPS_SCF", self.skill)
        self.assertIn("not model approval", self.skill.lower())

    def test_user_supplied_actions_and_approval_flags_match_cli(self):
        self.assertIn("user_sub.add_parser", self.cli)
        for action in ("import", "validate", "confirm", "run", "resume"):
            self.assertIn(f'"{action}"', self.cli)
            self.assertIn(f"user-supplied {action}", self.skill)

        for option in ("--confirm-exact-package", "--authorize-submit"):
            self.assertIn(option, self.cli)
            self.assertIn(option, self.skill)


if __name__ == "__main__":
    unittest.main()
