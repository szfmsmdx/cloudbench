import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pybench.agentx_setup import setup_agentx


class AgentXSetupTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.manifest = self.root / "requirements-agentx.txt"
        self.manifest.write_text("agentx-harness==9.8.7\n", encoding="utf-8")
        self.env = self.root / ".venv-agentx"
        bin_dir = self.env / ("Scripts" if os.name == "nt" else "bin")
        self.python = bin_dir / ("python.exe" if os.name == "nt" else "python")
        self.agentx = bin_dir / ("agentx.exe" if os.name == "nt" else "agentx")

    @patch("pybench.agentx_setup.subprocess.run")
    @patch("pybench.agentx_setup.venv.EnvBuilder")
    @patch("pybench.agentx_setup.sys.version_info", (3, 13))
    @patch("pybench.agentx_setup.installed_version", side_effect=[None, "9.8.7"])
    @patch("pybench.agentx_setup.shutil.which", return_value=None)
    def test_first_setup_builds_isolated_environment_and_checks_version(self, which, version, builder, run):
        self.assertEqual(setup_agentx(self.root), self.agentx)
        builder.assert_called_once_with(with_pip=True)
        builder.return_value.create.assert_called_once_with(self.env)
        run.assert_called_once_with(
            [str(self.python), "-m", "pip", "install", "-r", str(self.manifest)], check=True)
        self.assertEqual(version.call_count, 2)

    @patch("pybench.agentx_setup.subprocess.run")
    @patch("pybench.agentx_setup.installed_version", side_effect=[None, "9.8.7"])
    @patch("pybench.agentx_setup.shutil.which", return_value="uv")
    def test_uv_installs_into_the_existing_isolated_environment(self, which, version, run):
        self.python.parent.mkdir(parents=True)
        self.python.touch()
        self.assertEqual(setup_agentx(self.root), self.agentx)
        run.assert_called_once_with(
            ["uv", "pip", "install", "--python", str(self.python), "-r", str(self.manifest)], check=True)

    @patch("pybench.agentx_setup.subprocess.run")
    @patch("pybench.agentx_setup.installed_version", return_value="9.8.7")
    def test_matching_project_environment_needs_no_install(self, version, run):
        self.assertEqual(setup_agentx(self.root), self.agentx)
        version.assert_called_once_with(self.agentx)
        run.assert_not_called()

    @patch("pybench.agentx_setup.subprocess.run")
    @patch("pybench.agentx_setup.installed_version", return_value="9.8.6")
    @patch("pybench.agentx_setup.shutil.which")
    def test_wrong_manual_version_is_not_changed(self, which, version, run):
        which.return_value = str(self.agentx)
        with self.assertRaisesRegex(RuntimeError, "9.8.7"):
            setup_agentx(self.root, "manual-agentx")
        run.assert_not_called()
