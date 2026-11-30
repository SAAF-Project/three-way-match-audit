"""Publish the explicitly approved upstream commit to the configured fork."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


UPSTREAM = "SAAF-Project/three-way-match-audit"
BRANCH = "refs/heads/master"
ENVIRONMENT = "fork-release"
COMMIT = re.compile(r"[0-9a-f]{40}")
REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9][A-Za-z0-9_.-]*")


class ReleaseError(Exception):
    pass


def git(checkout, *args, env=None):
    completed = subprocess.run(
        [
            "git", "--no-replace-objects",
            "-c", "http.followRedirects=false",
            "-c", "credential.helper=",
            "-c", "credential.https://github.com.helper=!gh auth git-credential",
            *args,
        ],
        cwd=checkout,
        env=env,
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return completed.stdout


def branch_head(checkout, remote):
    fields = git(checkout, "ls-remote", "--exit-code", "--refs", remote, BRANCH).split()
    if len(fields) != 2 or fields[1] != BRANCH or not COMMIT.fullmatch(fields[0]):
        raise ReleaseError("Could not verify the release branch on the remote.")
    return fields[0]


def require_approval(reviews, actor, actor_id):
    if not actor or not actor_id.isdecimal() or not isinstance(reviews, list):
        raise ReleaseError("Release review history is unavailable.")
    matching = [
        review for review in reviews
        if any(environment.get("name") == ENVIRONMENT for environment in review["environments"])
    ]
    if not matching or any(
        review["state"] != "approved" or review["user"]["type"] != "User"
        or not review["user"]["login"]
        or review["user"]["login"].casefold() == actor.casefold()
        or type(review["user"]["id"]) is not int
        or review["user"]["id"] <= 0
        or str(review["user"]["id"]) == actor_id
        for review in matching
    ):
        raise ReleaseError("This run requires a recorded release approval by another person.")


def pre_push(remote_name, remote_url):
    source = os.environ["SAAF_RELEASE_SOURCE"]
    target = os.environ["SAAF_RELEASE_TARGET"]
    expected_url = os.environ["SAAF_RELEASE_FORK_URL"]
    updates = [line.split() for line in sys.stdin]
    if remote_name != expected_url or remote_url != expected_url:
        raise ReleaseError("Git selected a different destination.")
    if updates != [[source, source, BRANCH, target]]:
        raise ReleaseError("The destination changed or Git proposed a different ref update.")
    if branch_head(Path.cwd(), os.environ["SAAF_RELEASE_UPSTREAM_URL"]) != source:
        raise ReleaseError("The upstream branch moved before transfer.")


def publish(checkout, upstream, fork, source, target):
    if branch_head(checkout, upstream) != source:
        raise ReleaseError("The upstream branch no longer matches the approved commit.")
    if branch_head(checkout, fork) != target:
        raise ReleaseError("The fork branch no longer matches the approved starting commit.")
    if source == target:
        if branch_head(checkout, upstream) != source:
            raise ReleaseError("The upstream branch moved while checking the approved no-op.")
        return "Already at the approved commit. No push attempted."

    try:
        git(checkout, "merge-base", "--is-ancestor", target, source)
    except subprocess.CalledProcessError as error:
        raise ReleaseError("The approved update is not a verified fast-forward.") from error

    with tempfile.TemporaryDirectory(prefix="saaf-release-hooks-") as directory:
        hook = Path(directory) / "pre-push"
        hook.write_text(
            '#!/bin/sh\nexec "$SAAF_RELEASE_PYTHON" -I "$SAAF_RELEASE_SCRIPT" --pre-push "$@"\n',
            encoding="utf-8",
        )
        hook.chmod(0o700)
        env = dict(
            os.environ,
            SAAF_RELEASE_PYTHON=sys.executable,
            SAAF_RELEASE_SCRIPT=str(Path(__file__).resolve()),
            SAAF_RELEASE_SOURCE=source,
            SAAF_RELEASE_TARGET=target,
            SAAF_RELEASE_UPSTREAM_URL=upstream,
            SAAF_RELEASE_FORK_URL=fork,
        )
        try:
            push_result = git(
                checkout, "-c", f"core.hooksPath={directory}", "push", "--porcelain",
                "--no-follow-tags", "--recurse-submodules=no", fork, f"{source}:{BRANCH}",
                env=env,
            )
            updates = [line.split("\t")[:2] for line in push_result.splitlines() if "\t" in line]
            if updates != [[" ", f"{source}:{BRANCH}"]]:
                raise ReleaseError("Git did not report one fast-forward to the approved commit.")
            if branch_head(checkout, fork) != source:
                raise ReleaseError("The fork readback differs from the approved commit.")
            observed_upstream = branch_head(checkout, upstream)
        except (subprocess.CalledProcessError, OSError, ReleaseError) as error:
            raise ReleaseError(
                "Release state not verified after the push attempt. Check the fork before a new dispatch."
            ) from error
    if observed_upstream != source:
        raise ReleaseError(
            "The fork received the approved commit, but upstream moved during transfer. "
            "Review the release before a new dispatch."
        )
    return "The source and fork readback match the approved commit."


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("approvals", type=Path)
    args = parser.parse_args()

    if (
        os.environ.get("GITHUB_REPOSITORY") != UPSTREAM
        or os.environ.get("GITHUB_REF") != BRANCH
        or os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
        or os.environ.get("GITHUB_RUN_ATTEMPT") != "1"
    ):
        raise ReleaseError("Use a fresh manual run on the upstream master branch.")

    source = os.environ["APPROVED_SOURCE"]
    target = os.environ["EXPECTED_TARGET"]
    fork = os.environ["APPROVED_FORK"]
    if not all(COMMIT.fullmatch(commit) for commit in (source, target)):
        raise ReleaseError("Enter both full Git commit SHAs.")
    if not REPOSITORY.fullmatch(fork) or fork.casefold() == UPSTREAM.casefold():
        raise ReleaseError("Enter a valid fork repository name.")
    if fork != os.environ["FORK_REPO"]:
        raise ReleaseError("The selected fork is different from the configured destination.")
    if source != os.environ["GITHUB_SHA"] or git(Path.cwd(), "rev-parse", "HEAD").strip() != source:
        raise ReleaseError("The dispatch and checkout must both match the approved source.")
    require_approval(
        json.loads(args.approvals.read_bytes()), os.environ["GITHUB_ACTOR"], os.environ["GITHUB_ACTOR_ID"],
    )
    if not os.environ.get("GH_TOKEN"):
        raise ReleaseError("The release environment has no fork credential.")

    upstream_url = f"https://github.com/{UPSTREAM}.git"
    fork_url = f"https://github.com/{fork}.git"
    outcome = publish(Path.cwd(), upstream_url, fork_url, source, target)
    print(f"{outcome} Destination {fork}, previous {target}, approved {source}.")


if __name__ == "__main__":
    try:
        if sys.argv[1:2] == ["--pre-push"]:
            pre_push(*sys.argv[2:])
        else:
            main()
    except ReleaseError as error:
        sys.exit(str(error))
    except (KeyError, TypeError, AttributeError, ValueError, OSError, subprocess.CalledProcessError):
        sys.exit("Release contract could not be verified. Check the inputs and remote state.")
