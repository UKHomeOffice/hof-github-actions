from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

WORKFLOW_PATH = Path(__file__).resolve().parents[1] / ".github/workflows/promote-image-to-uat.yml"
SHA = "0123456789abcdef0123456789abcdef01234567"


class UpdateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        workflow = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
        job, = workflow["jobs"].values()
        step, = (step for step in job["steps"] if step.get("id") == "change")
        lines = step["run"].splitlines(keepends=True)
        start = lines.index("""python3 - "$VALUES_FILE" "$IMAGE_TAG" <<'PY' || rc=$?\n""") + 1
        end = lines.index("PY\n", start)
        cls.updater = "".join(lines[start:end])

    def assert_update(self, path, tag, expected_code, expected_bytes):
        result = subprocess.run(
            [sys.executable, "-", str(path), tag],
            input=self.updater.encode("utf-8"),
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, expected_code, result.stderr)
        self.assertEqual(path.read_bytes(), expected_bytes)

    def assert_update_text(self, text, tag, expected_code, expected_text):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "values.yaml"
            path.write_bytes(text.encode("utf-8"))
            self.assert_update(path, tag, expected_code, expected_text.encode("utf-8"))

    def test_changes_only_top_level_image_tag_and_preserves_formatting(self):
        text = (
            "other:\r\n  image:\r\n    tag: untouched\r\n"
            "image: # service image\r\n  repository: repo/example\r\n"
            "  tag: 'latest'  # managed by CI\r\n  pullPolicy: Always"
        )
        expected = text.replace("'latest'", f'"{SHA}"')
        self.assert_update_text(text, SHA, 0, expected)

    def test_detects_four_space_image_children_and_ignores_nested_tag(self):
        text = (
            "image:\n  # managed by CI\n    metadata:\n        tag: untouched\n"
            "    tag: latest  # UAT\nother:\n  tag: unchanged\n"
        )
        expected = text.replace("tag: latest", f'tag: "{SHA}"')
        self.assert_update_text(text, SHA, 0, expected)

    def test_already_current_is_noop(self):
        for tag in (SHA, f"'{SHA}'", f'"{SHA}"'):
            with self.subTest(tag):
                text = f"image:\n  tag: {tag}\n"
                self.assert_update_text(text, SHA, 3, text)

    def test_rejects_invalid_or_ambiguous_input(self):
        cases = (
            ("image:\n  tag: latest\n", SHA + "\n"),
            ("app:\n  image:\n    tag: latest\n", SHA),
            ("image:\n  tag: latest\nimage:\n  tag: other\n", SHA),
            ("image:\n  repository: example\n", SHA),
            ("image:\n  tag: latest\n  tag: other\n", SHA),
            ("image:\n  tag: |\n    latest\n", SHA),
            ("image:\n  tag: [latest]\n", SHA),
            ("image:\n  tag:latest\n", SHA),
        )
        for text, sha in cases:
            with self.subTest(text=text, sha=sha):
                self.assert_update_text(text, sha, 1, text)

    def test_cli_exit_codes_and_file_contents(self):
        original = b"image:\r\n  tag: latest\r\n"
        expected = f'image:\r\n  tag: "{SHA}"\r\n'.encode()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "values.yaml"
            path.write_bytes(original)
            for tag, expected_code, expected_bytes in (
                ("bad", 1, original),
                (SHA, 0, expected),
                (SHA, 3, expected),
            ):
                with self.subTest(code=expected_code):
                    self.assert_update(path, tag, expected_code, expected_bytes)
