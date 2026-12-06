"""scripts/verify-release.sh checks a detached SSH signature (and checksum) on a release archive."""

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "verify-release.sh"
BASH = shutil.which("bash")
SSH_KEYGEN = shutil.which("ssh-keygen")
PRINCIPAL = "release@example.invalid"  # dummy principal; never a real identity
NAMESPACE = "vesselstack-release"


@unittest.skipUnless(BASH and SSH_KEYGEN, "bash and ssh-keygen are required")
class VerifyRelease(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.env = {k: v for k, v in os.environ.items() if k not in ("SSH_AUTH_SOCK", "TMPDIR")}
        self.key = self.dir / "key"
        subprocess.run([SSH_KEYGEN, "-q", "-t", "ed25519", "-N", "", "-C", "", "-f", str(self.key)],
                       check=True, env=self.env, capture_output=True)
        pub = (self.dir / "key.pub").read_text().split()
        self.signers = self.dir / "allowed_signers"
        self.signers.write_text(
            "# test signers\n\n"
            f'{PRINCIPAL} namespaces="git,{NAMESPACE}" {pub[0]} {pub[1]}\n')
        self.archive = self.dir / "vesselstack-0.0.0.tar.gz"
        self.archive.write_bytes(b"release payload\n" * 64)

    def sign(self, namespace=NAMESPACE):
        subprocess.run([SSH_KEYGEN, "-q", "-Y", "sign", "-f", str(self.key), "-n", namespace,
                        str(self.archive)], check=True, env=self.env, capture_output=True)

    def write_sha256(self, digest=None):
        digest = digest or hashlib.sha256(self.archive.read_bytes()).hexdigest()
        (self.dir / (self.archive.name + ".sha256")).write_text(f"{digest}  {self.archive.name}\n")

    def verify(self, *extra, signers=None):
        args = [BASH, str(SCRIPT), str(self.archive), "--allowed-signers", str(signers or self.signers), *extra]
        return subprocess.run(args, capture_output=True, text=True, env=self.env, cwd=self.dir)

    def test_valid_signature_and_checksum(self):
        self.sign()
        self.write_sha256()
        proc = self.verify()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Signature OK", proc.stdout)
        self.assertIn("Checksum OK", proc.stdout)

    def test_principal_read_from_first_entry(self):
        self.sign()
        proc = self.verify()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(PRINCIPAL, proc.stdout)

    def test_tampered_archive_fails(self):
        self.sign()
        with self.archive.open("ab") as fh:
            fh.write(b"x")
        proc = self.verify()
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotEqual(proc.returncode, 2)
        self.assertIn("FAILED", proc.stderr)

    def test_wrong_namespace_fails(self):
        self.sign(namespace="git")
        proc = self.verify()
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotEqual(proc.returncode, 2)

    def test_key_restricted_to_git_namespace_fails(self):
        self.sign()
        pub = (self.dir / "key.pub").read_text().split()
        git_only = self.dir / "git_only_signers"
        git_only.write_text(f'{PRINCIPAL} namespaces="git" {pub[0]} {pub[1]}\n')
        proc = self.verify(signers=git_only)
        self.assertEqual(proc.returncode, 1)
        self.assertIn(NAMESPACE, proc.stderr)

    def test_missing_signature_exits_2(self):
        self.write_sha256()
        proc = self.verify()
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("this release has no signature; the checksum only proves the download is intact, "
                      "not who made it", proc.stderr)

    def test_bad_checksum_fails_even_with_valid_signature(self):
        self.sign()
        self.write_sha256("0" * 64)
        proc = self.verify()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("checksum mismatch", proc.stderr)

    def test_help_shows_maintainer_signing_command(self):
        proc = subprocess.run([BASH, str(SCRIPT), "--help"], capture_output=True, text=True, env=self.env)
        self.assertEqual(proc.returncode, 0)
        self.assertIn(f"ssh-keygen -Y sign -f <key> -n {NAMESPACE} vesselstack-X.tar.gz", proc.stdout)
        self.assertNotIn("@", proc.stdout)

    def test_usage_error_is_not_exit_2(self):
        proc = subprocess.run([BASH, str(SCRIPT)], capture_output=True, text=True, env=self.env)
        self.assertEqual(proc.returncode, 64)


class RepositorySigners(unittest.TestCase):
    """The committed release signers file must allow tag and archive signatures."""

    def test_release_key_allows_git_and_release_namespaces(self):
        lines = [line.strip() for line in (ROOT / ".github" / "allowed_signers").read_text().splitlines()]
        entries = [line for line in lines if line and not line.startswith("#")]
        self.assertTrue(entries, "no key lines in .github/allowed_signers")
        for entry in entries:
            match = re.search(r'(?:^|\s)namespaces="([^"]*)"', entry)
            self.assertIsNotNone(match, "release key line has no namespaces option")
            allowed = set(match.group(1).split(","))
            self.assertIn("git", allowed)
            self.assertIn(NAMESPACE, allowed)


if __name__ == "__main__":
    unittest.main()
