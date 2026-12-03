import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import sync_fork


class ForkReleaseTests(unittest.TestCase):
    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(scratch)
        self.checkout = self.root / "checkout"
        self.upstream = str(self.root / "source.git")
        self.fork = str(self.root / "fork.git")
        self.git = sync_fork.git
        self.enterContext(patch.dict(os.environ, {
            "GIT_ALLOW_PROTOCOL": "file",
            "GIT_AUTHOR_NAME": "Fixture",
            "GIT_COMMITTER_NAME": "Fixture",
            "GIT_AUTHOR_EMAIL": "fixture@example.test",
            "GIT_COMMITTER_EMAIL": "fixture@example.test",
        }))
        self.git(self.root, "init", "--initial-branch=master", str(self.checkout))
        for message in ("first", "middle", "approved"):
            self.git(self.checkout, "commit", "--allow-empty", "-m", message)
        self.source, self.middle, self.target = self.git(
            self.checkout, "rev-list", "HEAD",
        ).splitlines()
        self.git(self.checkout, "tag", "-a", "local-tag", "-m", "Fixture tag")
        for remote in (self.upstream, self.fork):
            self.git(self.root, "clone", "--bare", "--no-local", str(self.checkout), remote)
        self.set_head(self.fork, self.target)
        self.git(self.root, "-C", self.fork, "update-ref", "-d", "refs/tags/local-tag")
        self.git(self.checkout, "config", "push.followTags", "true")

    def set_head(self, remote, commit):
        self.git(self.root, "-C", remote, "update-ref", sync_fork.BRANCH, commit)

    def release(self, target=None):
        return sync_fork.publish(
            self.checkout, self.upstream, self.fork, self.source, target or self.target,
        )

    def move_during_push(self, remote, commit):
        def git_with_race(checkout, *args, env=None):
            if "push" in args:
                self.set_head(remote, commit)
            return self.git(checkout, *args, env=env)
        return patch.object(sync_fork, "git", side_effect=git_with_race)

    def test_exact_fast_forward_and_readback(self):
        self.assertEqual("The source and fork readback match the approved commit.", self.release())
        self.assertEqual(sync_fork.branch_head(self.checkout, self.fork), self.source)
        self.assertEqual(self.git(self.root, "-C", self.fork, "tag").strip(), "")

    def test_approved_noop(self):
        self.set_head(self.fork, self.source)
        self.assertIn("No push attempted", self.release(target=self.source))

    def test_approved_noop_checks_upstream_again(self):
        self.set_head(self.fork, self.source)
        real_head = sync_fork.branch_head

        def branch_head(checkout, remote):
            if remote == self.fork:
                self.set_head(self.upstream, self.middle)
            return real_head(checkout, remote)

        with patch.object(sync_fork, "branch_head", side_effect=branch_head):
            with self.assertRaisesRegex(sync_fork.ReleaseError, "checking the approved no-op"):
                self.release(target=self.source)
        self.assertEqual(real_head(self.checkout, self.fork), self.source)

    def test_source_drift_before_start(self):
        self.set_head(self.upstream, self.middle)
        with self.assertRaisesRegex(sync_fork.ReleaseError, "upstream branch no longer matches"):
            self.release()
        self.assertEqual(sync_fork.branch_head(self.checkout, self.fork), self.target)

    def test_target_drift_before_start(self):
        self.set_head(self.fork, self.middle)
        with self.assertRaisesRegex(sync_fork.ReleaseError, "starting commit"):
            self.release()
        self.assertEqual(sync_fork.branch_head(self.checkout, self.fork), self.middle)

    def test_target_drift_after_first_check(self):
        with self.move_during_push(self.fork, self.middle):
            with self.assertRaisesRegex(sync_fork.ReleaseError, "not verified"):
                self.release()
        self.assertEqual(sync_fork.branch_head(self.checkout, self.fork), self.middle)

    def test_target_arrives_at_approved_commit_during_push_setup(self):
        with self.move_during_push(self.fork, self.source):
            with self.assertRaisesRegex(sync_fork.ReleaseError, "not verified"):
                self.release()
        self.assertEqual(sync_fork.branch_head(self.checkout, self.fork), self.source)

    def test_source_drift_after_first_check(self):
        with self.move_during_push(self.upstream, self.middle):
            with self.assertRaisesRegex(sync_fork.ReleaseError, "not verified"):
                self.release()
        self.assertEqual(sync_fork.branch_head(self.checkout, self.fork), self.target)

    def test_target_compare_and_swap_after_advertisement(self):
        hook = Path(self.fork) / "hooks/pre-receive"
        hook.write_text(
            "#!/bin/sh\n"
            "unset GIT_QUARANTINE_PATH GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES\n"
            f"git update-ref {sync_fork.BRANCH} {self.middle} {self.target}\n",
            encoding="utf-8",
        )
        hook.chmod(0o700)
        with self.assertRaisesRegex(sync_fork.ReleaseError, "not verified"):
            self.release()
        self.assertEqual(sync_fork.branch_head(self.checkout, self.fork), self.middle)

    def test_source_advance_after_pre_push_transfers_only_approved_commit(self):
        tree = self.git(self.checkout, "rev-parse", "HEAD^{tree}").strip()
        future = self.git(self.checkout, "commit-tree", tree, "-p", self.source,
                          "-m", "Source advance after approval").strip()
        self.git(self.checkout, "push", self.upstream, f"{future}:refs/heads/future")
        hook = Path(self.fork) / "hooks/pre-receive"
        hook.write_text(
            "#!/bin/sh\n"
            "unset GIT_QUARANTINE_PATH GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES\n"
            f"git --git-dir={shlex.quote(self.upstream)} update-ref {sync_fork.BRANCH} {future} {self.source}\n",
            encoding="utf-8",
        )
        hook.chmod(0o700)
        with self.assertRaisesRegex(sync_fork.ReleaseError, "upstream moved during transfer"):
            self.release()
        self.assertEqual(sync_fork.branch_head(self.checkout, self.fork), self.source)
        self.assertEqual(sync_fork.branch_head(self.checkout, self.upstream), future)

    def test_fork_divergence_is_rejected(self):
        tree = self.git(self.checkout, "rev-parse", "HEAD^{tree}").strip()
        divergent = self.git(self.checkout, "commit-tree", tree, "-p", self.target,
                             "-m", "Independent fork commit").strip()
        self.git(self.checkout, "push", self.fork, f"{divergent}:refs/heads/divergent")
        self.set_head(self.fork, divergent)
        with self.assertRaisesRegex(sync_fork.ReleaseError, "not a verified fast-forward"):
            self.release(target=divergent)
        self.assertEqual(sync_fork.branch_head(self.checkout, self.fork), divergent)

    def test_uncertain_readback_does_not_report_success_or_retry(self):
        real_head = sync_fork.branch_head
        target_reads = 0

        def branch_head(checkout, remote):
            nonlocal target_reads
            if remote == self.fork:
                target_reads += 1
                if target_reads == 2:
                    raise subprocess.CalledProcessError(1, "readback")
            return real_head(checkout, remote)

        with patch.object(sync_fork, "branch_head", side_effect=branch_head):
            with self.assertRaisesRegex(sync_fork.ReleaseError, "Check the fork before a new dispatch"):
                self.release()
        self.assertEqual(target_reads, 2)
        self.assertEqual(real_head(self.checkout, self.fork), self.source)

    def test_dispatch_environment_and_second_approval(self):
        environment = {
            "GITHUB_REPOSITORY": sync_fork.UPSTREAM,
            "GITHUB_REF": sync_fork.BRANCH,
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GITHUB_RUN_ATTEMPT": "1",
            "GITHUB_SHA": self.source,
            "GITHUB_ACTOR": "requester",
            "GITHUB_ACTOR_ID": "123",
            "APPROVED_SOURCE": self.source,
            "EXPECTED_TARGET": self.target,
            "APPROVED_FORK": "example/fork",
            "FORK_REPO": "example/fork",
            "GH_TOKEN": "fake-fixture",
        }
        approval = {
            "state": "approved",
            "environments": [{"name": "fork-release"}],
            "user": {"type": "User", "login": "reviewer", "id": 456},
        }
        review_file = self.root / "reviews.json"
        review_file.write_text(json.dumps([approval]), encoding="utf-8")
        with patch.object(sys, "argv", ["sync_fork.py", str(review_file)]):
            with patch.dict(os.environ, environment), patch.object(Path, "cwd", return_value=self.checkout):
                with patch.object(sync_fork, "publish", return_value="Verified") as publish:
                    with contextlib.redirect_stdout(io.StringIO()):
                        sync_fork.main()
                    publish.assert_called_once_with(
                        self.checkout, f"https://github.com/{sync_fork.UPSTREAM}.git",
                        "https://github.com/example/fork.git", self.source, self.target,
                    )
                    publish.reset_mock()
                    variants = [
                        {"GITHUB_EVENT_NAME": "push"}, {"GITHUB_RUN_ATTEMPT": "2"},
                        {"GITHUB_REF": "refs/tags/master"}, {"GITHUB_SHA": self.middle},
                        {"FORK_REPO": "example/other"}, {"GH_TOKEN": ""},
                        {"GITHUB_ACTOR": "REVIEWER"}, {"GITHUB_ACTOR_ID": "456"},
                        {"EXPECTED_TARGET": "1234567"},
                    ]
                    for changed in variants:
                        with self.subTest(changed=changed), patch.dict(os.environ, changed):
                            with self.assertRaises(sync_fork.ReleaseError):
                                sync_fork.main()
                    for reviews in ([], [{**approval, "state": "rejected"}],
                                    [{**approval, "environments": [{"name": "other"}]}],
                                    [{**approval, "user": {"type": "Bot", "login": "bot"}}]):
                        with self.subTest(reviews=reviews):
                            review_file.write_text(json.dumps(reviews), encoding="utf-8")
                            with self.assertRaises(sync_fork.ReleaseError):
                                sync_fork.main()
                    publish.assert_not_called()


if __name__ == "__main__":
    unittest.main()
