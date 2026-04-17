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
from typing import Optional, List, Dict, Any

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


def is_command_readonly(command: str) -> bool:
    """
    Check if a command is safe for read-only mode.

    Parses the first token of the command (handling cd prefixes and &&-chains)
    and checks against the allowlist. This is a best-effort safety check,
    not a security boundary — the brainstormer is trusted code, not adversarial.
    """
    # Strip common prefixes like env var assignments and cd
    stripped = command.strip()

    # Reject any command with output redirects — these write to disk
    import re
    if re.search(r'[^2]?>|>>|[12]>', stripped):
        return False

    # Also reject heredocs
    if '<<' in stripped:
        return False

    # Handle pipes and chains — check each segment
    # Split on pipes and && and || and ;
    segments = re.split(r'\s*(?:\|\||&&|[|;])\s*', stripped)

    for segment in segments:
        segment = segment.strip()
        if not segment:
            continue

        # Skip env var assignments at the start (e.g., "MY_VAR=val cmd")
        tokens = segment.split()
        cmd_token = None
        for token in tokens:
            if '=' in token and not token.startswith('-'):
                continue  # env var assignment
            if token == "cd":
                # cd with any arguments is safe in a subshell — skip entire segment
                cmd_token = "cd"
                break
            cmd_token = token
            break

        if cmd_token is None or cmd_token == "cd":
            continue

        # Extract the base command name (strip path)
        base_cmd = cmd_token.split('/')[-1]

        if base_cmd not in READONLY_COMMANDS:
            return False

    return True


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
        if readonly and not is_command_readonly(command):
            return json.dumps({
                "returncode": 1,
                "output": f"Command rejected: read-only mode does not allow '{command.split()[0]}'. "
                          f"Allowed commands: {', '.join(sorted(READONLY_COMMANDS))}",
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
