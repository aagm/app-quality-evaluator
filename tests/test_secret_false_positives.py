"""SEC-001 without the usual false positives: user-facing messages assigned to `password` fields and
local test-database URLs in committed `.env.test*` files. Real secrets are still reported."""

from __future__ import annotations

from pathlib import Path
import unittest

from qeval.evaluators.security_rules import scan_secrets_in_file
from qeval.models import Severity
from qeval.scanner import ScannedFile

# Fake credentials, built at runtime so this file holds no literal credential URL.
_USER, _PASSWORD = "app-db", "s3cr3t-Pa55w0rd-Zq9"


def _url(host: str) -> str:
    return "postgres://" + _USER + ":" + _PASSWORD + "@" + host + ":5432/app"


def _secrets(rel_path: str, content: str) -> list[tuple[Severity, str]]:
    scanned = ScannedFile(
        path=Path(rel_path), rel_path=rel_path, category="config", language="unknown",
        content=content, lines=content.splitlines(),
    )
    return [(f.severity, f.title) for f in scan_secrets_in_file(scanned)]


class MessageIsNotASecretTests(unittest.TestCase):
    """Text with spaces that ends in punctuation is a message; a bare passphrase is still a secret."""

    def test_user_facing_messages(self) -> None:
        source = (
            "return { fieldErrors: { currentPassword: 'Enter your old password.' } };\n"
            "const errors = { password: 'Your new password must be different from your current one!' };\n"
        )
        self.assertEqual(_secrets("src/actions.ts", source), [])

    def test_real_literals_are_still_reported(self) -> None:
        source = (
            'password = "Kx9 purple Mango Z7q rides wQ2"\n'  # passphrase: spaces, no closing punctuation
            'api_key = "Zr8vQ2mN5pL0tW7yK3hB6dF1"\n'
        )
        self.assertEqual([sev for sev, _ in _secrets("app/settings.py", source)], [Severity.HIGH, Severity.HIGH])


class TestEnvironmentUrlTests(unittest.TestCase):
    """A credentialed URL is LOW only in a test env file and only towards a local or internal host."""

    def test_local_test_databases_are_low(self) -> None:
        for name in (".env.test", ".env.test.containers", ".env.test.native", ".env.ci", "api/.env.e2e"):
            for host in ("localhost", "127.0.0.1", "database", "host.docker.internal"):
                with self.subTest(name=name, host=host):
                    found = _secrets(name, f"DATABASE_URL={_url(host)}\n")
                    self.assertEqual(len(found), 1)
                    self.assertEqual(found[0][0], Severity.LOW)

    def test_remote_hosts_and_other_files_stay_critical(self) -> None:
        cases = [
            (".env.test", "db.prod.acme-corp.net"),  # test file, but a real server
            (".env", "localhost"),  # local server, but not a test file
            (".env.production", "database"),
            (".env.testdata", "localhost"),  # not a test env name
            ("config/settings.py", "localhost"),
        ]
        for name, host in cases:
            with self.subTest(name=name, host=host):
                self.assertEqual(_secrets(name, f"DATABASE_URL={_url(host)}\n")[0][0], Severity.CRITICAL)


if __name__ == "__main__":
    unittest.main()
