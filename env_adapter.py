"""
Environment adapter for the cognitive pipeline.

Wraps mini-swe-agent's LocalEnvironment (or SingularityEnvironment) and adds:
- Observation truncation (from mini's observation_template) to prevent context blowup
- Structured output formatting so the model gets reliable, parseable feedback
- Read-only mode for the brainstormer's exploratory access
- SWE-Bench integration methods for repository, environment, and test management

The adapter translates between our simple string-based interface and mini's
dict-based execute() method.
"""

import json
import shlex
from typing import Optional, List, Dict, Any, Tuple

# SWE-Bench imports with graceful fallback
try:
    from swe_bench import (
        RepositoryManager,
        EnvironmentManager,
        TestRunner,
        TestResult,
        RetryResult,
    )
    SWE_BENCH_AVAILABLE = True
except ImportError:
    SWE_BENCH_AVAILABLE = False
    RepositoryManager = None
    EnvironmentManager = None
    TestRunner = None
    TestResult = None
    RetryResult = None


# Commands allowed in read-only mode (brainstormer exploration)
READONLY_COMMANDS = {
    "ls", "cat", "head", "tail", "grep", "find", "wc", "file",
    "tree", "nl", "awk", "sort", "uniq", "diff", "which", "echo",
    "pwd", "env", "printenv", "realpath", "dirname", "basename",
    "stat", "du", "df",
    "search_web", "fetch_doc",
}

# Max output length before truncation kicks in
OUTPUT_TRUNCATION_THRESHOLD = 10000
# How many chars to keep from head and tail when truncating
OUTPUT_HEAD_SIZE = 5000
OUTPUT_TAIL_SIZE = 5000

# Shell operators that split a command line into independently-run segments.
# Each segment is checked against the allowlist on its own.
_CHAIN_OPS = {"|", "||", "&&", ";", "&", "(", ")"}
# Redirect / heredoc operators write to disk (or splice input) and are never
# allowed in read-only mode. shlex with punctuation_chars tokenizes a run of
# redirect punctuation (e.g. ">>", "<<") as a single token; a leading fd digit
# ("2>") tokenizes as a separate "2" word followed by ">". We therefore treat
# *any* token made solely of redirect punctuation as a redirect.
_REDIRECT_CHARS = set("<>")


def format_observation(result_dict: dict) -> str:
    """
    Format a command execution result into a structured observation string.

    Adapted from mini-swe-agent's observation_template:
    - If output < threshold: include full output with returncode
    - If output >= threshold: include head + tail + elided count + warning
    - Always include returncode and exception_info if present

    Returns a JSON string that the model can parse reliably.
    """
    returncode = result_dict.get("returncode", 0)
    output = str(result_dict.get("output", ""))
    exception_info = result_dict.get("exception_info", "")

    if len(output) < OUTPUT_TRUNCATION_THRESHOLD:
        obs = {
            "returncode": returncode,
            "output": output,
        }
    else:
        obs = {
            "returncode": returncode,
            "output_head": output[:OUTPUT_HEAD_SIZE],
            "output_tail": output[-OUTPUT_TAIL_SIZE:],
            "elided_chars": len(output) - OUTPUT_HEAD_SIZE - OUTPUT_TAIL_SIZE,
            "warning": "Output too long — showing first and last 5000 characters.",
        }

    if exception_info:
        obs["exception_info"] = str(exception_info)

    return json.dumps(obs)


def check_command_readonly(command: str) -> Tuple[bool, Optional[str]]:
    """
    Check if a command is safe for read-only mode.

    Tokenizes the command with shlex (quote-aware) and checks each
    chain-separated segment's command name against the allowlist, rejecting
    any redirect/heredoc. This is a best-effort safety check, not a security
    boundary — the brainstormer is trusted code, not adversarial.

    Returns (ok, reason). When ok is False, reason names the *actual*
    offending token — the disallowed command or the redirect operator — so
    the caller can tell the model what to fix. The earlier version used a
    regex that fired on '>' inside quoted args (e.g. ``grep 'a->b'``) and
    reported ``command.split()[0]`` rather than the real offender, telling the
    model "grep not allowed" when grep IS allowed (briefing §46).
    """
    stripped = command.strip()
    if not stripped:
        return True, None

    # Quote-aware tokenization. punctuation_chars=True makes shlex emit shell
    # operators (<>|&;()) as their own tokens. We use non-posix mode so quotes
    # are *preserved* on word tokens: `grep '>' file` yields the token `'>'`
    # (with quotes), which is distinguishable from a real redirect operator
    # token `>` — the whole point of the §46 fix. A bare operator token has no
    # quote characters; a quoted one does.
    try:
        lexer = shlex.shlex(stripped, posix=False, punctuation_chars=True)
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError as e:
        # Unbalanced quotes / malformed input. It wouldn't run cleanly anyway;
        # be conservative and reject with a useful reason.
        return False, f"could not parse command ({e})"

    # First pass: any *bare* redirect or heredoc operator token rejects
    # outright. Quoted occurrences carry their quote chars and won't match.
    for tok in tokens:
        if tok and set(tok) <= _REDIRECT_CHARS:
            return False, f"output redirection ('{tok}') writes to disk"

    # Split into chain segments and validate each segment's command name.
    segment: List[str] = []
    segments: List[List[str]] = []
    for tok in tokens:
        if tok in _CHAIN_OPS:
            segments.append(segment)
            segment = []
        else:
            segment.append(tok)
    segments.append(segment)

    for seg in segments:
        cmd_token = None
        for token in seg:
            # Skip leading env var assignments (e.g. "MY_VAR=val cmd").
            if "=" in token and not token.startswith("-"):
                continue
            cmd_token = token
            break

        if cmd_token is None:
            continue
        # Non-posix tokens keep any surrounding quotes; strip them so a quoted
        # command name still resolves against the allowlist.
        if len(cmd_token) >= 2 and cmd_token[0] in "'\"" and cmd_token[-1] == cmd_token[0]:
            cmd_token = cmd_token[1:-1]
        # `cd` with any arguments is safe in a subshell — skip the segment.
        if cmd_token == "cd":
            continue

        base_cmd = cmd_token.split("/")[-1]
        if base_cmd not in READONLY_COMMANDS:
            return False, f"'{base_cmd}' is not in the read-only allowlist"

    return True, None


def is_command_readonly(command: str) -> bool:
    """Boolean convenience wrapper around :func:`check_command_readonly`."""
    return check_command_readonly(command)[0]


class MiniSWEEnvAdapter:
    """
    Translates simple string commands into the dict format expected by
    mini-swe-agent's LocalEnvironment or SingularityEnvironment.

    Adds observation truncation and structured output formatting.
    Includes SWE-Bench integration methods for repository, environment,
    and test management.
    """

    def __init__(self, existing_mini_swe_env):
        self.env = existing_mini_swe_env

    def execute(self, command: str, readonly: bool = False) -> str:
        """
        Execute a bash command and return a formatted observation string.

        Args:
            command: The bash command to execute
            readonly: If True, reject commands that aren't in the read-only allowlist

        Returns:
            A JSON-formatted observation string with returncode, output (possibly
            truncated), and exception_info.
        """
        if readonly:
            ok, reason = check_command_readonly(command)
            if not ok:
                return json.dumps({
                    "returncode": 1,
                    "output": f"Command rejected: read-only mode does not allow this command "
                              f"({reason}). Allowed commands: {', '.join(sorted(READONLY_COMMANDS))}",
                })

        action = {"command": command}

        try:
            result_dict = self.env.execute(action)
            return format_observation(result_dict)

        except Exception as e:
            return json.dumps({
                "returncode": 1,
                "output": "",
                "exception_info": f"Environment adapter error: {str(e)}",
            })

    # ==================== SWE-Bench Repository Methods ====================

    def clone_repository(self, repo_url: str, target_dir: str, base_dir: str = "/tmp/repos") -> bool:
        """
        Clone a Git repository from the given URL.

        Args:
            repo_url: The URL of the Git repository to clone.
            target_dir: The target directory name (relative to base_dir).
            base_dir: The base directory for repository operations.

        Returns:
            True if cloning succeeded, False otherwise.

        Raises:
            RuntimeError: If SWE-Bench is not available.
        """
        if not SWE_BENCH_AVAILABLE:
            raise RuntimeError("SWE-Bench is not available. Cannot clone repository.")
        manager = RepositoryManager(base_dir)
        return manager.clone(repo_url, target_dir)

    def checkout_commit(self, commit_hash: str, repo_path: str) -> bool:
        """
        Checkout a specific commit in the managed repository.

        Args:
            commit_hash: The commit hash or reference to checkout.
            repo_path: Path to the Git repository.

        Returns:
            True if checkout succeeded, False otherwise.

        Raises:
            RuntimeError: If SWE-Bench is not available.
        """
        if not SWE_BENCH_AVAILABLE:
            raise RuntimeError("SWE-Bench is not available. Cannot checkout commit.")
        manager = RepositoryManager(repo_path)
        manager.set_repo(repo_path)
        return manager.checkout_commit(commit_hash)

    def get_repo_state(self, repo_path: str) -> Dict[str, Any]:
        """
        Get the current state of the repository.

        Args:
            repo_path: Path to the Git repository.

        Returns:
            A dictionary containing repository state information.

        Raises:
            RuntimeError: If SWE-Bench is not available.
        """
        if not SWE_BENCH_AVAILABLE:
            raise RuntimeError("SWE-Bench is not available. Cannot get repo state.")
        manager = RepositoryManager(repo_path)
        manager.set_repo(repo_path)
        return manager.get_current_state()

    def reset_repo(self, repo_path: str) -> bool:
        """
        Reset the repository to a clean state.

        Args:
            repo_path: Path to the Git repository.

        Returns:
            True if reset succeeded, False otherwise.

        Raises:
            RuntimeError: If SWE-Bench is not available.
        """
        if not SWE_BENCH_AVAILABLE:
            raise RuntimeError("SWE-Bench is not available. Cannot reset repo.")
        manager = RepositoryManager(repo_path)
        manager.set_repo(repo_path)
        return manager.reset_to_clean()

    def apply_patch(self, patch_content: str, repo_path: str) -> bool:
        """
        Apply a patch to the repository.

        Args:
            patch_content: The patch content as a string.
            repo_path: Path to the Git repository.

        Returns:
            True if patch application succeeded, False otherwise.

        Raises:
            RuntimeError: If SWE-Bench is not available.
        """
        if not SWE_BENCH_AVAILABLE:
            raise RuntimeError("SWE-Bench is not available. Cannot apply patch.")
        manager = RepositoryManager(repo_path)
        manager.set_repo(repo_path)
        return manager.apply_patch(patch_content)

    # ==================== SWE-Bench Environment Methods ====================

    def setup_conda_env(self, env_name: str, python_version: str = "3.9") -> bool:
        """
        Create a conda environment with the specified Python version.

        Args:
            env_name: The name of the conda environment to create.
            python_version: The Python version to use (e.g., "3.9", "3.10").

        Returns:
            True if environment creation succeeded, False otherwise.

        Raises:
            RuntimeError: If SWE-Bench is not available.
        """
        if not SWE_BENCH_AVAILABLE:
            raise RuntimeError("SWE-Bench is not available. Cannot setup conda env.")
        manager = EnvironmentManager(env_name=env_name)
        return manager.setup_conda_env(python_version)

    def install_requirements(self, requirements_file: str, env_name: str, working_dir: str = "") -> bool:
        """
        Install requirements from a requirements.txt file.

        Args:
            requirements_file: Path to the requirements.txt file.
            env_name: The name of the conda environment.
            working_dir: The working directory for the operation.

        Returns:
            True if installation succeeded, False otherwise.

        Raises:
            RuntimeError: If SWE-Bench is not available.
        """
        if not SWE_BENCH_AVAILABLE:
            raise RuntimeError("SWE-Bench is not available. Cannot install requirements.")
        manager = EnvironmentManager(working_dir=working_dir, env_name=env_name)
        return manager.install_requirements(requirements_file)

    def install_package(self, package_spec: str, env_name: str, working_dir: str = "") -> bool:
        """
        Install a package using pip in the conda environment.

        Args:
            package_spec: The package specification (e.g., "pytest", "requests==2.28.0").
            env_name: The name of the conda environment.
            working_dir: The working directory for the operation.

        Returns:
            True if installation succeeded, False otherwise.

        Raises:
            RuntimeError: If SWE-Bench is not available.
        """
        if not SWE_BENCH_AVAILABLE:
            raise RuntimeError("SWE-Bench is not available. Cannot install package.")
        manager = EnvironmentManager(working_dir=working_dir, env_name=env_name)
        return manager.install_package(package_spec)

    def get_env_info(self, env_name: str, working_dir: str = "") -> Dict[str, str]:
        """
        Get information about the conda environment.

        Args:
            env_name: The name of the conda environment.
            working_dir: The working directory for the operation.

        Returns:
            A dictionary containing environment information.

        Raises:
            RuntimeError: If SWE-Bench is not available.
        """
        if not SWE_BENCH_AVAILABLE:
            raise RuntimeError("SWE-Bench is not available. Cannot get env info.")
        manager = EnvironmentManager(working_dir=working_dir, env_name=env_name)
        return manager.get_env_info()

    # ==================== SWE-Bench Test Methods ====================

    def run_test(self, test_command: str, working_dir: str = "", timeout: int = 300) -> "TestResult":
        """
        Execute a test command using subprocess.

        Args:
            test_command: The command to execute (e.g., 'pytest test_file.py -v').
            working_dir: The working directory for test execution.
            timeout: Maximum time in seconds to wait for the command.

        Returns:
            A TestResult object containing execution results and parsed output.

        Raises:
            RuntimeError: If SWE-Bench is not available.
        """
        if not SWE_BENCH_AVAILABLE:
            raise RuntimeError("SWE-Bench is not available. Cannot run test.")
        runner = TestRunner(working_dir=working_dir)
        return runner.run_test(test_command, timeout)

    def run_test_file(self, test_file: str, working_dir: str = "", timeout: int = 300) -> "TestResult":
        """
        Run a specific test file using pytest.

        Args:
            test_file: The path to the test file to run.
            working_dir: The working directory for test execution.
            timeout: Maximum time in seconds to wait for the command.

        Returns:
            A TestResult object containing execution results and parsed output.

        Raises:
            RuntimeError: If SWE-Bench is not available.
        """
        if not SWE_BENCH_AVAILABLE:
            raise RuntimeError("SWE-Bench is not available. Cannot run test file.")
        runner = TestRunner(working_dir=working_dir)
        return runner.run_test_file(test_file, timeout)

    def retry_flaky_test(self, test_command: str, max_retries: int = 3, working_dir: str = "", timeout: int = 300) -> "RetryResult":
        """
        Retry a test command multiple times to handle flaky tests.

        Args:
            test_command: The command to execute.
            max_retries: Maximum number of retry attempts.
            working_dir: The working directory for test execution.
            timeout: Maximum time in seconds for each attempt.

        Returns:
            A RetryResult containing all attempts and flakiness information.

        Raises:
            RuntimeError: If SWE-Bench is not available.
        """
        if not SWE_BENCH_AVAILABLE:
            raise RuntimeError("SWE-Bench is not available. Cannot retry flaky test.")
        runner = TestRunner(working_dir=working_dir)
        return runner.retry_with_flaky(test_command, max_retries, timeout)

    def get_failing_tests(self, test_output: str, working_dir: str = "") -> List[str]:
        """
        Extract failing test names from pytest output.

        Args:
            test_output: The raw output from a pytest run.
            working_dir: The working directory for test execution.

        Returns:
            A list of failing test names in 'file::test_name' format.

        Raises:
            RuntimeError: If SWE-Bench is not available.
        """
        if not SWE_BENCH_AVAILABLE:
            raise RuntimeError("SWE-Bench is not available. Cannot get failing tests.")
        runner = TestRunner(working_dir=working_dir)
        return runner.get_failing_tests(test_output)


class ReadOnlyEnvAdapter:
    """
    Convenience wrapper that always executes in read-only mode.
    Used by the brainstormer.
    """

    def __init__(self, base_adapter: MiniSWEEnvAdapter):
        self.base = base_adapter

    def execute(self, command: str) -> str:
        return self.base.execute(command, readonly=True)
