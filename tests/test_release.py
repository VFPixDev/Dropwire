from scripts.release_version import git, plan


def test_version_order_release_retries_and_older_commits(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    git("init", "--initial-branch=main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.com")
    git("config", "commit.gpgsign", "false")
    git("config", "tag.gpgsign", "false")
    main = "refs/heads/main"
    git("commit", "--allow-empty", "-m", "init")
    git("tag", "v1.4.9")
    git("tag", "v1.4.10")
    git("tag", "v2.0.0-rc.1")
    assert plan(main) is None
    assert plan("refs/tags/v1.4.10") == "v1.4.10"
    assert plan("refs/tags/v1.4.9") is None
    git("commit", "--allow-empty", "-m", "fix: metadata")
    assert plan(main) == "v1.4.11"
    git("commit", "--allow-empty", "-m", "feat(video): support reels")
    assert plan(main) == "v1.5.0"
    git("tag", "v1.5.0")
    assert plan(main) is None
    git("commit", "--allow-empty", "-m", "feat(api)!: change contract")
    assert plan(main) == "v2.0.0"
    assert plan("refs/heads/feature") is None
    git("checkout", "--detach", "HEAD~2")
    assert plan(main) is None
