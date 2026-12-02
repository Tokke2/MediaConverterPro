"""Checks recovery tool wiring and update-file boundaries without Windows."""
import ast
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

class RecoveryUpdaterTests(unittest.TestCase):
    def test_recovery_and_app_updaters_share_allowlist(self):
        tree = ast.parse((ROOT / 'fotoverktyg.pyw').read_text(encoding='utf-8'))
        assignment = next(node for node in tree.body if isinstance(node, ast.Assign)
                          and any(isinstance(t, ast.Name) and t.id == 'UPDATEABLE_RELEASE_FILES' for t in node.targets))
        app_files = ast.literal_eval(assignment.value)
        script = (ROOT / 'Uppdatera_MediaForge.ps1').read_text(encoding='utf-8-sig')
        allowlist = script.split('$allowed = @(', 1)[1].split(')\n', 1)[0]
        recovery_files = set(re.findall(r"'([^']+)'", allowlist))
        self.assertEqual(app_files, recovery_files)
        self.assertTrue({'Uppdatera_MediaForge.ps1', 'Uppdatera_MediaForge.vbs'} <= app_files)
        self.assertFalse(any('/' in name or '\\' in name for name in recovery_files))

    def test_standalone_launcher_and_windows_encoding(self):
        ps = (ROOT / 'Uppdatera_MediaForge.ps1').read_bytes()
        self.assertTrue(ps.startswith(b'\xef\xbb\xbf'), 'Windows PowerShell 5.1 needs a UTF-8 BOM')
        vbs = (ROOT / 'Uppdatera_MediaForge.vbs').read_text(encoding='ascii')
        self.assertIn('Uppdatera_MediaForge.ps1', vbs)
        self.assertIn('shell.Run(command, 0, False)', vbs)
        script = ps.decode('utf-8-sig')
        self.assertIn('https://api.github.com/repos/Tokke2/MediaConverterPro/releases/latest', script)
        self.assertIn("@('main', 'master')", script)
        self.assertIn('Get-FileHash', script)
        self.assertIn('EnsureAppClosed', script)

if __name__ == '__main__': unittest.main()
