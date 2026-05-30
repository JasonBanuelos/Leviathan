"""
Tests for the read-only bash validator (env_adapter.check_command_readonly).

Covers the briefing §46 fix: quote-aware redirect detection + naming the real
offending token in the rejection reason.

Run: python3 test_readonly_validator.py
"""

from env_adapter import check_command_readonly, is_command_readonly


def _ok(cmd):
    allowed, reason = check_command_readonly(cmd)
    assert allowed, f"expected ALLOWED: {cmd!r} (reason={reason!r})"


def _reject(cmd, must_contain=None):
    allowed, reason = check_command_readonly(cmd)
    assert not allowed, f"expected REJECTED: {cmd!r}"
    assert reason, f"rejection must carry a reason: {cmd!r}"
    if must_contain is not None:
        assert must_contain in reason, (
            f"reason {reason!r} should name {must_contain!r} for {cmd!r}"
        )


def test_quoted_redirect_is_allowed():
    # The headline bug: '>' inside a quoted arg must NOT read as a redirect.
    _ok("grep 'a->b' file.txt")
    _ok('grep "x -> y" file.txt')
    _ok("echo 'a > b'")
    _ok("grep '>' file.txt")
    _ok("awk '{print $1 \">\" $2}' file")


def test_real_redirects_rejected():
    _reject("cat foo > bar", must_contain=">")
    _reject("cat foo >> bar", must_contain=">>")
    _reject("grep x file 2> errors", must_contain=">")
    _reject("cat foo 1> bar", must_contain=">")
    _reject("cat < input", must_contain="<")


def test_heredoc_rejected():
    _reject("cat <<EOF", must_contain="<<")


def test_disallowed_command_names_real_offender():
    # The reason must name the offending command, not split()[0].
    _reject("rm -rf /tmp/x", must_contain="rm")
    # cd prefix must not mask the real offender further down the chain.
    _reject("cd /tmp && rm file", must_contain="rm")
    _reject("cat a | python evil.py", must_contain="python")


def test_allowed_chains_and_prefixes():
    _ok("cat a | grep b | sort")
    _ok("cd /tmp && grep x file")
    _ok("cd /tmp; ls -la")
    _ok("FOO=bar grep x file")
    _ok("ls -la")
    _ok("find . -name '*.py' | head")
    _ok("/usr/bin/grep x file")  # path-qualified allowed command


def test_pipe_into_disallowed():
    _reject("cat a | tee out.txt", must_contain="tee")


def test_bool_wrapper():
    assert is_command_readonly("ls -la") is True
    assert is_command_readonly("rm x") is False


def test_empty_command():
    ok, reason = check_command_readonly("   ")
    assert ok and reason is None


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    passed = 0
    for fn in fns:
        fn()
        print(f"  ✅ {fn.__name__}")
        passed += 1
    print(f"\n{passed}/{len(fns)} validator tests passed")
