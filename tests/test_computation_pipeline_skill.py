"""Lightweight consistency checks for the top-level Computation Pipeline Agent Skill."""
from pathlib import Path
import re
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

    def test_skill_exists_and_is_indexed(self):
        self.assertTrue(SKILL_PATH.is_file())
        readme = README_PATH.read_text(encoding="utf-8")
        self.assertIn("skills/computation-pipeline/SKILL.md", readme)

    def test_project_cli_commands_match_skill(self):
        for command in ("start-input", "resume-input", "start-text", "resume-text"):
            self.assertRegex(
                self.cli,
                rf"project_sub\.add_parser\(\s*['\"]{re.escape(command)}['\"]",
            )
            self.assertIn(f"project {command}", self.skill)

        for mode in (
            "DOCX",
            "TEXT",
            "STRUCTURE_ONLY",
            "STRUCTURE_AND_INPUTS",
            "RESULT_FILE",
        ):
            self.assertIn(f'"{mode}"', self.cli)
            self.assertIn(f"`{mode}`", self.skill)

        for option in ("--profile-file", "--selected-model-candidate-id", "--state-db", "--output-root"):
            self.assertIn(option, self.cli)
            self.assertIn(option, self.skill)

    def test_user_supplied_actions_and_approval_flags_match_cli(self):
        for action in ("import", "validate", "confirm", "run", "resume"):
            self.assertRegex(
                self.cli,
                rf"user_sub\.add_parser\(\s*['\"]{re.escape(action)}['\"]",
            )
            self.assertIn(f"user-supplied {action}", self.skill)

        for option in ("--confirm-exact-package", "--authorize-submit"):
            self.assertIn(option, self.cli)
            self.assertIn(option, self.skill)


if __name__ == "__main__":
    unittest.main()
