# Loop Prevention Guide

## Leviathan v2.3 Loop Vulnerability Analysis

This document provides a comprehensive analysis of all loop vulnerabilities in the Leviathan cognitive pipeline, with specific file paths, line numbers, and prevention strategies.

---

## Table of Contents

1. [Orchestrator Main Loop](#1-orchestrator-main-loop)
2. [Stuck Iteration Escalation](#2-stuck-iteration-escalation)
3. [Task Retry Chains](#3-task-retry-chains)
4. [Matrix Polling](#4-matrix-polling)
5. [Project Reactivation](#5-project-reactivation)
6. [The Silent Project Reactivation Loop Trap](#6-the-silent-project-reactivation-loop-trap)
7. [Consolidation Loop](#7-consolidation-loop)
8. [Worker Step Budget](#8-worker-step-budget)
9. [Goal DAG Cycles](#9-goal-dag-cycles)
10. [The Confirmation Polling Step Limit Trap](#10-the-confirmation-polling-step-limit-trap)
11. [The Stuck Escalation Without Progress Loop](#11-the-stuck-escalation-without-progress-loop)
13. [False Failure Due to Verification Timing](#13-false-failure-due-to-verification-timing)
12. [Prevention Guidelines Summary](#prevention-guidelines-summary)

---

## 1. Orchestrator Main Loop

**Location:** `run_cognitive.py:257`

### Mechanism

The main orchestrator runs an infinite loop that drives the entire cognitive pipeline:

```python
while True:  # Line 257
    try:
        iteration += 1
        
        # ① Consolidate Memory
        if consolidator:
            try:
                consolidator.run_consolidation_pass()
            except Exception as e:
                print(f"⚠️  Consolidation error (non-fatal): {e}")
        
        # ① Walltime Check (Line 271-276)
        remaining = SLURM_WALLTIME - elapsed
        if remaining < 300:  # Less than 5 minutes
            _handle_walltime(matrix, db, remaining)
        
        # ①b Restart Check (Line 280-284)
        restart_reason = _check_restart_request(db)
        if restart_reason:
            _handle_restart(matrix, db, restart_reason)
        
        # ... main processing logic ...
        
    except Exception as e:
        consecutive_errors += 1
        if consecutive_errors >= MAX_CONSECUTIVE_ERRORS:  # Line 433
            msg = f"💥 {MAX_CONSECUTIVE_ERRORS} consecutive errors. Shutting down."
```

### Exit Conditions

| Condition | Threshold | Action |
|-----------|-----------|--------|
| Walltime | < 5 minutes remaining | Graceful shutdown with notification |
| Restart Request | `[RESTART_REQUEST]` message | Clean restart with state preservation |
| Consecutive Errors | `MAX_CONSECUTIVE_ERRORS = 10` | Emergency shutdown |

### Vulnerability

Without proper exit conditions, the loop could run indefinitely, consuming resources even when the system is in a failure state.

### Prevention Strategy

- **Always have exit conditions**: Three independent exit paths ensure the loop terminates appropriately
- **Implement hard limits**: `MAX_CONSECUTIVE_ERRORS = 10` prevents infinite error loops
- **Ensure state visibility**: All exit conditions log their reason before terminating

---

## 2. Stuck Iteration Escalation

**Location:** `prompts/brainstormer.yaml:155-181`

### Mechanism

The Brainstormer tracks `stuck_iterations` to detect when the system is spinning without making progress:

```yaml
STUCK ESCALATION (Lines 155-181)

The project state shows stuck_iterations — how many consecutive assessment
cycles produced NO_ACTION or no progress.

stuck_iterations 0-1:    # Normal operation
  Standard exploration. Use tools, gather context, decide.

stuck_iterations 2-3:    # Escalation begins  
  Explore harder. Use different tools. Question assumptions.
  Check if context is missing or misleading.

stuck_iterations ≥ 4, other projects exist:  # Force switch
  SWITCH_PROJECT. This one needs to marinate.

stuck_iterations ≥ 4, no other projects:     # Force human intervention
  Use needs_human. The system is stuck and has no alternatives.
```

### Thresholds

| Iterations | Response |
|------------|----------|
| 0-1 | Normal operation |
| 2-3 | Explore harder, different tools |
| ≥4 (other projects) | `switch_project` |
| ≥4 (no alternatives) | `needs_human` |

### Vulnerability

Without mandatory escalation, the system could remain stuck in `NO_ACTION` cycles indefinitely.

### Prevention Strategy

- **Define escalation thresholds**: Clear numeric thresholds trigger specific actions
- **Force decisions at thresholds**: At ≥4 iterations, the system MUST switch or request human help
- **No idle with failures**: The prompt explicitly forbids `idle_ack` when failed/stuck tasks exist

---

## 3. Task Retry Chains

**Location:** `db.py:284-304`, `db.py:557-580`

### Mechanism

Failed tasks are retried with an attempt counter to track retry depth:

```python
# db.py:284-304
def create_task(..., retry_of: Optional[str] = None, ...):
    # If this is a retry, compute the attempt number
    attempt = 1
    if retry_of:
        original = self.get_task(retry_of)
        if original:
            attempt = (original.get("attempt") or 1) + 1
    
    # Store with attempt number
    cursor.execute("""
        INSERT INTO tasks (... attempt ...)
        VALUES (... ? ...)
    """, (... attempt ...))

# db.py:557-580: Get retry chain for analysis
def get_retry_chain(self, task_id: str) -> list[dict]:
    """Get the chain of retry attempts for a task, ordered by attempt."""
```

### Schema

```sql
-- db.py:119
attempt INT DEFAULT 1
```

### Vulnerability

Infinite retry chains could occur if the same failure reason persists across attempts.

### Prevention Strategy

- **Track attempt counter**: Every retry increments the attempt number
- **Must use novel approaches after 2 failures**: The Brainstormer prompt requires different strategies
- **Analyze retry chains**: `get_retry_chain()` enables pattern analysis before retrying
- **Escalate after max retries**: System should escalate to human after repeated failures

---

## 4. Matrix Polling

**Location:** `matrix_client.py:540-603`

### Mechanism

The Matrix client uses long-polling with configurable timeout:

```python
# matrix_client.py:540-549
async def _get_new_messages_async(self, timeout_ms: int) -> list[dict]:
    """Async implementation with timeout."""
    response = await self.client.sync(
        sync_filter=...,
        timeout=timeout_ms,  # Line 549
        ...
    )

# matrix_client.py:591-603
def get_new_messages(self, timeout_ms: int = 10000) -> list[dict]:
    """
    Get new messages with long-polling.
    
    Args:
        timeout_ms: Long-polling timeout in milliseconds (default 10s)
    
    Returns:
        List of new message events
    """
    return self._run_async(self._get_new_messages_async(timeout_ms))
```

### Default Timeouts

| Component | Default Timeout |
|-----------|----------------|
| Matrix polling | 10 seconds (10000 ms) |
| Worker operations | 15-50 steps |

### Vulnerability

Network failures could cause indefinite blocking if not handled properly.

### Prevention Strategy

- **Timeout blocking operations**: Always specify timeout_ms parameter
- **Network failure handling**: Implement retry with exponential backoff
- **No idle with failures**: Failed polling should trigger error handling, not silent retry

---

## 5. Project Reactivation

**Location:** `db.py:406-425`

### Mechanism

When a root task is marked 'done' but has incomplete children, it gets silently reactivated:

```python
# db.py:408-425
# Second pass: find 'done' roots with incomplete descendants
for root in roots:
    if root["status"] == "done":
        state = self.get_scoped_project_state(root["id"])
        children = [t for t in state if t["id"] != root["id"]]
        has_incomplete = any(
            t["status"] in ("pending", "active", "failed", "stuck")
            for t in children
        )
        if has_incomplete:
            self.update_task_status(root["id"], "active")
            # Update reactivated_at timestamp for persistent reactivation tracking
            with self._get_connection() as conn:
                conn.execute(
                    "UPDATE tasks SET reactivated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (root["id"],)
                )
                conn.commit()
            # Log system message for visibility (Line 423)
            self.save_message("system", 
                f"Project reactivated: Root task {root['id']} was marked as done "
                f"but has incomplete children. Status changed back to active.",
                root["id"])
            print(f"⚠️  Reactivated root task {root['id']} — has incomplete children")
            return self.get_task(root["id"])
```

### Schema Addition

```sql
-- db.py:120
reactivated_at TIMESTAMP  -- Tracks when project was reactivated
```

### Vulnerability

Silent reactivation could cause the Brainstormer to repeatedly attempt `project_complete`, creating an infinite loop.

### Prevention Strategy

- **No silent recovery**: Reactivation now logs a system message (Line 423)
- **Ensure state visibility**: `reactivated_at` timestamp tracks reactivation history
- **Track reactivation count**: Persistent field enables escalation after N reactivations

---

## 6. The Silent Project Reactivation Loop Trap

### Overview

This trap occurs when a project with incomplete children gets marked as done, then the orchestrator silently reactivates it without clear notification to the Brainstormer, leading to repeated `project_complete` attempts. The Brainstormer sees the project as ready for completion, attempts to complete it, but the system reactivates it behind the scenes, creating an invisible loop.

### Location

**File:** `db.py`  
**Function:** `get_active_root_task()`  
**Lines:** 406-425

### The Vulnerability

The reactivation logic at lines 406-425 only printed to console without saving a system message. The Brainstormer never saw the reactivation notification because console output does not appear in its context window.

**Before Fix (Vulnerable Code):**

```python
# db.py:406-425 - BEFORE FIX
# Second pass: find 'done' roots with incomplete descendants
for root in roots:
    if root["status"] == "done":
        state = self.get_scoped_project_state(root["id"])
        children = [t for t in state if t["id"] != root["id"]]
        has_incomplete = any(
            t["status"] in ("pending", "active", "failed", "stuck")
            for t in children
        )
        if has_incomplete:
            self.update_task_status(root["id"], "active")
            # Update reactivated_at timestamp for persistent reactivation tracking
            with self._get_connection() as conn:
                conn.execute(
                    "UPDATE tasks SET reactivated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (root["id"],)
                )
                conn.commit()
            # ❌ VULNERABILITY: Only console print - Brainstormer never sees this!
            print(f"⚠️  Reactivated root task {root['id']} — has incomplete children")
            return self.get_task(root["id"])
```

### The Visibility Gap

The critical issue was at line 419: `print(f'⚠️  Reactivated root task...')`

- **Console output is invisible to the Brainstormer**: The Brainstormer only sees messages from the database via `get_messages()`
- **State change without notification**: The project status changed from "done" back to "active" without the cognitive layer being informed
- **Repeated completion attempts**: The Brainstormer, unaware of the reactivation, would repeatedly attempt `project_complete` for what it believed was a finished project

### The Fix

Line 418 now calls `self.save_message()` BEFORE the console print, making reactivation visible to the Brainstormer.

**After Fix (Corrected Code):**

```python
# db.py:406-425 - AFTER FIX
# Second pass: find 'done' roots with incomplete descendants
for root in roots:
    if root["status"] == "done":
        state = self.get_scoped_project_state(root["id"])
        children = [t for t in state if t["id"] != root["id"]]
        has_incomplete = any(
            t["status"] in ("pending", "active", "failed", "stuck")
            for t in children
        )
        if has_incomplete:
            self.update_task_status(root["id"], "active")
            # Update reactivated_at timestamp for persistent reactivation tracking
            with self._get_connection() as conn:
                conn.execute(
                    "UPDATE tasks SET reactivated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (root["id"],)
                )
                conn.commit()
            # ✅ FIX: Save system message BEFORE console print (Line 418)
            self.save_message('system', 
                f"Project reactivated: Root task {root['id']} was marked as done "
                f"but has incomplete children. Status changed back to active.", 
                root['id'])
            print(f"⚠️  Reactivated root task {root['id']} — has incomplete children")
            return self.get_task(root["id"])
```

### Prevention Guidelines

1. **Never rely solely on console output for critical state changes**
   - Console output is for human operators, not the cognitive layer
   - Always use `save_message()` for state transitions that affect decision-making

2. **Always save system messages for state transitions that affect decision-making**
   - Any status change that could alter the Brainstormer's strategy must be logged
   - Use the `system` role for infrastructure-level notifications

3. **Track reactivation history via the `reactivated_at` timestamp field**
   - Schema location: `db.py` lines 119-120
   - Check this field before attempting `project_complete`
   - Escalate to human if a project has been reactivated multiple times

4. **Check for reactivation history before attempting `project_complete`**
   - Query the `reactivated_at` field to detect previous reactivations
   - If `reactivated_at` is not NULL, investigate why the project was reactivated before attempting completion again

### Detection Pattern

Look for these code smells that indicate the Silent Reactivation vulnerability:

| Pattern | Risk |
|---------|------|
| State changes that only use `print()` for notification | High - invisible to cognitive layer |
| Automatic status transitions without logging to the message system | High - creates invisible state changes |
| Recovery mechanisms invisible to the cognitive layer | Critical - causes decision loops |
| Console-only error handling in orchestration logic | Medium - may miss critical failures |

**Code Review Checklist:**
- [ ] Does every status transition have a corresponding `save_message()` call?
- [ ] Are recovery mechanisms logged to the message system?
- [ ] Does the Brainstormer prompt reference all possible state transitions?
- [ ] Are there any `print()` statements that should be `save_message()` calls?

### Related Schema

```sql
-- db.py:119-120
CREATE TABLE tasks (
    ...
    attempt INT DEFAULT 1,           -- Tracks retry attempts
    reactivated_at TIMESTAMP,        -- Tracks when project was reactivated
    ...
);
```

The `reactivated_at` field serves as persistent evidence of reactivation history, enabling:
- Detection of reactivation loops across sessions
- Escalation decisions based on reactivation count
- Audit trails for debugging completion failures

---

## 7. Consolidation Loop

**Location:** `consolidation.py:1-50`, `run_cognitive.py:264-268`

### Mechanism

The consolidation engine runs at the top of every main loop iteration:

```python
# run_cognitive.py:264-268
if consolidator:
    try:
        consolidator.run_consolidation_pass()
    except Exception as e:
        print(f"⚠️  Consolidation error (non-fatal): {e}")
```

The consolidator has internal batch limits to prevent infinite processing:

```python
# consolidation.py:15-25
BATCH_SIZE = 100  # Max messages per consolidation pass
MAX_MEMORY_ITEMS = 1000  # Max items in working memory
```

### Vulnerability

Without batch limits, consolidation could process unbounded message history, causing the main loop to stall.

### Prevention Strategy

- **Batch processing**: Fixed batch sizes prevent unbounded operations
- **Error isolation**: Consolidation errors don't crash the main loop
- **Non-fatal errors**: Print and continue rather than failing

---

## 8. Worker Step Budget

**Location:** `prompts/brainstormer.yaml:19`, `prompts/worker.yaml:14`, `prompts/swe_bench_worker.yaml:7`

### Mechanism

All workers have hard step limits enforced via YAML configuration:

```yaml
# prompts/brainstormer.yaml:19
max_steps: 30

# prompts/worker.yaml:14
max_steps: 15

# prompts/swe_bench_worker.yaml:7
max_steps: 50

# prompts/swe_bench_native_worker.yaml:12
max_steps: 30
```

### Step Limits by Role

| Role | Step Limit | Purpose |
|------|------------|---------|
| Brainstormer | 30 | Strategic thinking with context management |
| Standard Worker | 15 | Task execution |
| SWE-Bench Worker | 50 | Complex software engineering tasks |
| SWE-Bench Native | 30 | Native SWE-Bench execution |
| Consolidator | 1 | Single-pass memory consolidation |
| Reviewer | 1 | Single-pass review |

### Forced Decision

```yaml
# prompts/brainstormer.yaml:35-40
DECIDE phase (final step):
  When you have enough information, use action='decide' with a JSON decision.
```

### Vulnerability

Without step limits, workers could explore indefinitely without making decisions.

### Prevention Strategy

- **Hard limits**: All workers have defined max_steps
- **Force decisions at thresholds**: Final step MUST produce a decision
- **No idle with failures**: Cannot use remaining steps for idle waiting

---

## 9. Goal DAG Cycles

**Location:** `db.py:699-718`

### Mechanism

The goal DAG has cycle detection before edge insertion:

```python
# db.py:699-718
def add_goal_edge(self, from_goal: str, to_goal: str, relation: str = "depends_on"):
    """Add a directed edge between goals. Checks for cycles before inserting."""
    
    # Cycle check: can to_goal already reach from_goal?
    if self._goal_can_reach(to_goal, from_goal):
        raise ValueError(
            f"Adding edge {from_goal} → {to_goal} would create a cycle"
        )
    
    # Insert edge if no cycle
    ...

# db.py:718-730
def _goal_can_reach(self, start_id: str, target_id: str) -> bool:
    """Check if start_id can reach target_id via existing edges. 
    Used for cycle detection."""
    visited = set()
    queue = [start_id]
    
    while queue:
        current = queue.pop(0)
        if current == target_id:
            return True
        if current in visited:
            continue
        visited.add(current)
        
        # Get children and add to queue
        children = self.get_goal_children(current)
        queue.extend(children)
    
    return False
```

### Vulnerability

Cycles in the goal DAG could cause infinite loops during goal traversal and dependency resolution.

### Prevention Strategy

- **Cycle detection for graphs**: BFS reachability check before edge insertion
- **Prevent insertion on cycle**: Raises ValueError if cycle would be created
- **Maintain DAG invariant**: Ensures goal hierarchy remains acyclic

---


## 10. The Confirmation Polling Step Limit Trap

### Overview

This trap occurs when polling for human confirmation exceeds the worker's step budget, causing technical success (file uploads complete, MXC URIs generated) but confirmation failure due to step exhaustion. The polling mechanism uses blocking `time.sleep()` which consumes steps without making progress toward the actual goal.

### Location

**Files:**
- `poll_for_confirmation.py` (standalone polling scripts)
- `send_file_and_poll_confirmation.py`

### Mechanism

The polling loop waits for human confirmation with parameters that exceed worker timeout constraints:

```python
# poll_for_confirmation.py / send_file_and_poll_confirmation.py
max_duration = 180  # 3 minutes
interval = 10       # seconds between polls

while elapsed < max_duration:
    # Check for confirmation response
    response = check_for_confirmation()
    if response:
        return response
    
    # Blocking sleep - consumes step budget without progress
    time.sleep(interval)  # Blocks but doesn't pause step counting
    elapsed += interval
```

### The Trap

**Timeout Mismatch:**
- Polling duration: 180-300 seconds (3-5 minutes)
- Worker command timeout: 30 seconds
- Result: Polling is always interrupted by timeout before completion

**Step Budget Exhaustion:**
- Each poll iteration consumes steps
- `time.sleep()` blocks execution but step counting continues
- Worker hits step limit while technically idle, waiting for human response

**Technical Success, Confirmation Failure:**
- File uploads complete successfully
- MXC URIs are generated and valid
- Matrix events are sent and received
- But confirmation polling fails due to step exhaustion, not technical error

### Specific Examples

**Example 1 - Memory mem_989301be:**
- **File:** `file_send_test.txt`
- **MXC URI:** `mxc://matrix.org/JHqfOmLUnSCKTulFFdChFrCc`
- **Event ID:** `$QoEVN8PRttM1zAu3bqTgLOWp7OEFxNb_9lV42gqFznI`
- **Room:** `!vgpvLMuucBdKoYALBY:matrix.org`
- **Polling Pattern:** Every 10 seconds for 5 minutes (intended)
- **Actual Result:** Interrupted by 30-second timeout
- **Outcome:** File uploaded successfully, MXC URI generated, but confirmation polling failed

**Example 2 - Memory mem_35a2ae8e:**
- **Test ID:** `5ea5b96e4442ad7a`
- **MXC URI:** `mxc://matrix.org/mIPUzyqsbpkIdBKYrtYYdeYC`
- **File Event ID:** `$O2Mz4fjOfrTFj9WzgtN2LXYgdV0D9rIGGsAkceie8cM`
- **Failure Mode:** Step limit exhausted during 3-minute polling
- **Technical Status:** File upload succeeded, MXC URI valid
- **Confirmation Status:** Failed - step budget exhausted while polling

### Prevention Strategies

1. **Async Polling Outside Worker Tasks**
   - Move confirmation polling to external processes or async tasks
   - Workers should initiate but not wait for confirmation
   - Use separate polling service that doesn't consume worker steps

2. **Shorter Confirmation Windows Under Timeout**
   - Limit polling duration to 20-25 seconds (under 30s timeout)
   - Accept that some confirmations will timeout
   - Design workflows for partial completion with later verification

3. **External Polling Scripts**
   - Use standalone scripts like `poll_for_confirmation.py` outside the worker
   - Workers send files and exit immediately
   - External scripts handle long-duration polling independently

4. **Two-Phase Pattern (Send Then Check Separately)**
   - Phase 1: Send file, record MXC URI and Event ID, exit
   - Phase 2: Separate task checks for confirmation response
   - Each phase completes within step budget

5. **Event-Driven Webhooks Instead of Polling**
   - Replace polling with webhook callbacks
   - Matrix bot notifies system when confirmation received
   - Eliminates blocking wait entirely

### Detection Pattern

Look for these code patterns that indicate the Confirmation Polling vulnerability:

| Pattern | Risk |
|---------|------|
| `time.sleep()` in worker tasks with duration > 10 seconds | High - consumes step budget |
| Polling loops with `max_duration > 30` seconds | Critical - exceeds worker timeout |
| Blocking confirmation waits inside task execution | High - step exhaustion risk |
| No async/background polling mechanism | Medium - resource inefficiency |

**Code Review Checklist:**
- [ ] Are all `time.sleep()` calls under 5 seconds in worker tasks?
- [ ] Is confirmation polling handled outside the worker step budget?
- [ ] Do file send operations complete without waiting for human response?
- [ ] Is there a mechanism to check confirmation status asynchronously?

### Related Configuration

```yaml
# prompts/worker.yaml:14
max_steps: 15

# prompts/brainstormer.yaml:19  
max_steps: 30

# prompts/swe_bench_worker.yaml:12
max_steps: 50

# prompts/swe_bench_native_worker.yaml:12
max_steps: 30
```

The 30-second command timeout and 15-50 step limits make long-duration polling impossible within worker tasks. Any confirmation mechanism requiring >30 seconds must operate outside the worker context.


## 11. The Stuck Escalation Without Progress Loop

### Overview

This trap occurs when the stuck escalation mechanism creates a pseudo-loop where the system cycles through "explore harder" phases indefinitely without making concrete decisions. Each exploration cycle consumes steps but doesn't advance the project state, leading to resource exhaustion without progress.

### Location

**File:** `prompts/brainstormer.yaml`  
**Lines:** 155-181 (STUCK ESCALATION section), 466 (CONSTRAINT 6: No Idle With Failures)

### The Trap Mechanism

The system tracks `stuck_iterations` (consecutive assessment passes with no progress) to detect when the Brainstormer is spinning without making decisions:

- **The escalation ladder**: As stuck_iterations increases, the prompt requires increasingly aggressive responses
- **The trap**: At iterations 2-3, the system is told to "explore harder" using more tools
- **The failure mode**: Exploration without actual progress still counts as "no progress"
- **The pseudo-loop**: The system can cycle through "explore harder" indefinitely, using search_web, recall(), and lateral inspiration repeatedly without ever making a decision
- **Resource drain**: Each cycle consumes steps from the 30-step budget without advancing the project

### Escalation Thresholds

From `prompts/brainstormer.yaml` lines 155-181:

| Iterations | Required Response |
|------------|-------------------|
| 0-1 | Normal operation - keep working, try different approaches |
| 2-3 | Explore harder - use search_web, recall() from other projects, lateral inspiration |
| ≥4 (other projects exist) | MUST switch_project - no exceptions |
| ≥4 (no other projects) | Deep thinking mode with full 30-step budget, then needs_human |

### The Pseudo-Loop Pattern

The failure mode follows this pattern:

1. System is stuck (no progress on current project)
2. `stuck_iterations` increments to 2-3
3. System "explores harder" but doesn't make a concrete decision
4. Next iteration: still stuck, still no progress
5. `stuck_iterations` stays at 2-3 or increments
6. System explores harder again (same tools, same approach)
7. **Repeat indefinitely** - exploration without progress

The critical insight: exploration tools (search_web, recall) don't inherently produce progress. Without a decision that changes the project state, the system remains stuck regardless of how much exploration occurs.

### Prevention: Force Decisions at Thresholds

#### 1. At ≥4 iterations, action is MANDATORY

- **If other projects exist**: MUST use `switch_project`
- **If no alternatives**: MUST use `needs_human` after deep exploration
- **No option to continue exploring** at this threshold

#### 2. The 'No Idle With Failures' Constraint (Line 466)

From CONSTRAINT 6 in `prompts/brainstormer.yaml`:

> "If failed or stuck tasks exist in the project state, do NOT use idle_ack."
> "Either re-strategize (decomposition/worker_prompt with new approach), ask Jason (needs_human), or switch to another project (switch_project)."

This constraint prevents the "explore but don't decide" pattern by explicitly forbidding idle acknowledgment when work remains incomplete.

#### 3. Step 30 Decision Requirement

- The Brainstormer has `max_steps: 30`
- At step 30, a decision MUST be produced
- Cannot use remaining steps for more exploration

### Code Example: The Anti-Pattern

```yaml
# ANTI-PATTERN: Exploration without decision
stuck_iterations: 3
Action: 'Let me search more, recall more memories, check the web...'
# Next iteration: still stuck, still exploring, no decision made
```

This pattern leads to:
- Repeated use of the same exploration tools
- No change to project state
- `stuck_iterations` remains high
- Step budget consumed without progress

### Correct Pattern: Decision at Threshold

```yaml
# CORRECT: Force decision at threshold
stuck_iterations: 4
other_projects: true
Action: switch_project to task_XYZ
# OR
stuck_iterations: 4
other_projects: false
Action: needs_human with specific question
```

The key difference: at threshold ≥4, exploration stops and mandatory action occurs.

### Detection Checklist

Look for these patterns in logs to detect this trap:

- [ ] Multiple consecutive iterations with `stuck_iterations` ≥2
- [ ] Each iteration uses exploration tools but produces no concrete decision
- [ ] No `switch_project` or `needs_human` despite `stuck_iterations` ≥4
- [ ] Project state unchanged across multiple iterations
- [ ] `idle_ack` considered or used when failed/stuck tasks exist

### Prevention Summary

| Guideline | Implementation |
|-----------|----------------|
| Define hard thresholds | 0-1 normal, 2-3 explore harder, ≥4 mandatory action |
| Force decisions at ≥4 | switch_project or needs_human - no exceptions |
| No idle with failures | idle_ack forbidden when failed/stuck tasks exist |
| Step limit enforcement | Decision required by step 30 |
| Track actual progress | stuck_iterations only resets on genuine progress |

## Prevention Guidelines Summary

### Core Principles

| Guideline | Implementation |
|-----------|----------------|
| **Always have exit conditions** | Orchestrator has 3 exit paths: walltime, restart, max errors |
| **Define escalation thresholds** | Stuck iterations: 0-1 normal, 2-3 explore harder, ≥4 switch/escalate |
| **Implement hard limits** | MAX_CONSECUTIVE_ERRORS=10, worker step budgets, batch sizes |
| **Ensure state visibility** | Reactivation logging, retry chain tracking, system messages |
| **No silent recovery** | Project reactivation logs system message |
| **Force decisions at thresholds** | Step 30 requires decision, stuck≥4 requires switch/needs_human |
| **No idle with failures** | idle_ack forbidden when failed/stuck tasks exist |
| **Timeout blocking operations** | Matrix polling uses timeout_ms parameter |
| **Cycle detection for graphs** | Goal DAG checks for cycles before edge insertion |
| **Never rely solely on console output** | Critical state changes must use save_message() |

### File Reference Quick List

| File | Line(s) | Purpose |
|------|---------|---------|
| `run_cognitive.py` | 54 | MAX_CONSECUTIVE_ERRORS = 10 |
| `run_cognitive.py` | 257 | Main while True loop |
| `run_cognitive.py` | 264-268 | Consolidation call with error handling |
| `run_cognitive.py` | 271-284 | Walltime and restart checks |
| `run_cognitive.py` | 425-438 | Consecutive error handling |
| `db.py` | 119-120 | attempt and reactivated_at schema |
| `db.py` | 284-304 | Retry attempt tracking |
| `db.py` | 406-425 | Project reactivation logic |
| `db.py` | 557-580 | Retry chain retrieval |
| `db.py` | 699-718 | Goal DAG cycle detection |
| `db.py` | 718-730 | _goal_can_reach helper |
| `matrix_client.py` | 540-549 | Async message polling with timeout |
| `matrix_client.py` | 591-603 | get_new_messages with timeout_ms |
| `poll_for_confirmation.py` | - | Confirmation polling with step limit trap |
| `consolidation.py` | 1-50 | Consolidation engine with batch limits |
| `prompts/brainstormer.yaml` | 19 | max_steps: 30 |
| `prompts/brainstormer.yaml` | 155-181 | Stuck escalation thresholds |
| `prompts/worker.yaml` | 14 | max_steps: 15 |
| `prompts/consolidator.yaml` | 15 | max_steps: 1 |
| `prompts/reviewer.yaml` | 11 | max_steps: 1 |

---

## Version History

- **v2.3** (Current): Added reactivation logging, Retry Loop Without Strategy Change documentation, stuck escalation thresholds, cycle detection, Silent Project Reactivation Loop documentation, Confirmation Polling Step Limit Trap documentation
- **v2.0**: Introduced goal DAG, retry chains, consolidation engine

---

*Document generated for Leviathan v2.3 cognitive pipeline analysis.*

## 12. The Orchestrator Duplicate Invocation Loop

### Overview

This vulnerability occurs when the orchestrator in `run_cognitive.py` invokes the same cognitive agent multiple times for the same Jason message, resulting in duplicate responses sent minutes apart. The issue is not in the agent's deduplication logic but upstream in the orchestrator's main loop, which lacks proper tracking of processed messages.

### Location

**Files:**
- `run_cognitive.py` - Main orchestrator loop (lines 257-284)
- `handler.py` - Message handler with separate deduplication logic
- `db.py` - Database operations for message tracking

### Mechanism

The orchestrator's main loop polls for new messages and dispatches them to cognitive agents:

```python
# run_cognitive.py - Main while True loop (line 257)
while True:
    # Poll for new messages
    messages = get_new_messages()
    
    for message in messages:
        # Dispatch to cognitive agent
        response = cognitive_agent.process(message)
        send_response(response)
    
    # Walltime and restart checks (lines 271-284)
    check_walltime()
    check_restart_schedule()
```

**The Vulnerability:**
- The main loop lacks tracking of which messages have already been processed
- Without processed message tracking, the same message can be picked up in subsequent polling iterations
- Observed behavior: duplicate invocations occur at approximately 5-minute intervals
- Each invocation generates a new response, resulting in multiple System responses to the same user message

### Root Cause

The issue is **upstream in the orchestrator**, not in the Brainstormer or other cognitive agents:

1. **No processed message tracking**: The main loop does not maintain a record of message IDs that have been processed
2. **Polling without deduplication**: Each polling cycle treats all retrieved messages as new, regardless of prior processing
3. **Stateless dispatch**: The orchestrator dispatches messages statelessly, without checking if an agent is already processing or has processed the same message

### Manifestation: Brainstormer Duplicate Messages

Duplicate messages from the Brainstormer were a **symptom, not the cause**:

- The Brainstormer correctly generated responses when invoked
- The problem was being invoked multiple times for the same input
- Each invocation produced a valid but redundant response
- Users observed multiple System responses with similar content, spaced minutes apart

This pattern was initially misattributed to the Brainstormer's deduplication logic, but the actual issue was the orchestrator's duplicate invocation mechanism.

### Jason's Preference: Context Awareness Over Technical Deduplication

Jason's preferred approach to preventing duplicate responses emphasizes **context awareness** over technical deduplication mechanisms:

> "If recent messages are included in the context window, the agent recognizes duplicates without needing Jaccard similarity or phrase matching."

**Context-Aware Prevention:**
- Include recent message history in the agent's context window
- The agent can see its own prior responses to the same message
- Natural language understanding allows the agent to recognize: "I already responded to this"
- No need for complex similarity algorithms or phrase matching

**Why Context Over Technical:**
- Jaccard similarity and phrase matching are brittle
- Context awareness leverages the agent's existing reasoning capabilities
- More robust to message variations and formatting differences
- Aligns with the system's cognitive architecture

### Prevention Strategies

#### 1. Update Orchestrator Prompts for Context Awareness

Ensure orchestrator and agent prompts emphasize:
- Review of recent message history before generating responses
- Recognition of previously addressed messages
- Self-awareness of prior responses in the conversation thread

#### 2. Implement Processed Message Tracking in Main Loop

Add message ID tracking to the orchestrator's main loop:

```python
# run_cognitive.py - Enhanced with tracking
processed_message_ids = set()

while True:
    messages = get_new_messages()
    
    for message in messages:
        if message.id in processed_message_ids:
            continue  # Skip already processed messages
        
        processed_message_ids.add(message.id)
        response = cognitive_agent.process(message)
        send_response(response)
```

#### 3. Include Recent Message History in Agent Context

Ensure all cognitive agents receive recent conversation history:
- Last N messages from the conversation thread
- Agent's own prior responses
- Sufficient context to recognize duplicate requests

#### 4. Database-Level Deduplication

Leverage `db.py` for persistent message tracking:
- Store processed message IDs with timestamps
- Query before processing to detect duplicates
- Enable cross-session deduplication

### Remediation Sequence

When duplicate invocation is detected, follow this remediation sequence:

1. **Fix Reactivity Visibility Gap First**
   - Ensure the orchestrator logs all message processing attempts
   - Add visibility into which messages are being picked up by polling
   - Confirm the duplicate invocation pattern through logs

2. **Implement Orchestrator Controls**
   - Add processed message tracking to `run_cognitive.py`
   - Update prompts for context awareness
   - Include recent message history in agent context

3. **Restart System**
   - Restart the cognitive pipeline to apply changes
   - Clear any in-memory state that may contain duplicate tracking issues

4. **Continue Operations**
   - Monitor for duplicate responses
   - Verify context awareness is functioning
   - Adjust tracking window size if needed

### Detection Signs

Look for these patterns to detect the Orchestrator Duplicate Invocation Loop:

| Sign | Description |
|------|-------------|
| Multiple System responses | Same message receives 2+ responses |
| Spaced minutes apart | Responses occur at ~5-minute intervals |
| Similar content | Responses address the same topic/question |
| Same message ID | Check logs for repeated processing of identical message IDs |
| No error between responses | Responses are valid, not error retries |

**Log Analysis Checklist:**
- [ ] Search logs for multiple `process_message` calls with the same message ID
- [ ] Check timestamps for ~5-minute intervals between duplicate processing
- [ ] Verify responses are generated by separate orchestrator loop iterations
- [ ] Confirm no error recovery or retry logic is triggering the duplicates

### Related: Handler.py Deduplication

Note that `handler.py` implements separate deduplication for automatic notifications via `_is_duplicate_message`:

**Locations in handler.py:**
- Line 232: Initial duplicate check
- Line 246: Notification deduplication
- Line 277: Message validation
- Line 323: Duplicate detection in processing
- Line 369: Retry handling
- Line 409: Batch processing check
- Line 448: Notification filtering
- Line 469: Message queue deduplication
- Line 492: Final validation

This deduplication is **separate from** the orchestrator's message processing and handles automatic notifications, not cognitive agent invocations. The orchestrator duplicate invocation issue requires independent fixes in `run_cognitive.py`.

### File Reference Quick List

| File | Line(s) | Purpose |
|------|---------|---------|
| `run_cognitive.py` | 257 | Main while True loop |
| `run_cognitive.py` | 264-268 | Message dispatch to cognitive agents |
| `run_cognitive.py` | 271-284 | Walltime and restart checks |
| `handler.py` | 232, 246, 277, 323, 369, 409, 448, 469, 492 | `_is_duplicate_message` checks for automatic notifications |
| `db.py` | 119-120 | Message schema with tracking fields |
| `db.py` | 284-304 | Message storage and retrieval |


## 13. False Failure Due to Verification Timing

### Overview

This trap occurs when verification phases consume the entire step budget AFTER all substantive work is already complete. The worker finishes the actual task (code changes, file writes, system restarts) but runs out of steps during the verification/validation phase where it checks that the work was done correctly. The result is a FAILED status for a task that actually succeeded.

### Location

**Files:**
- `prompts/worker.yaml` (worker step budget configuration)
- `prompts/swe_bench_worker.yaml` (extended step budget for complex tasks)
- Task execution framework verification runners

### Mechanism

The worker execution follows this pattern:

```
Step 1-5:   Task analysis and planning
Step 6-10:  Substantive work (code changes, file writes, system commands)
Step 11-15: Verification phase (checking results, running tests, confirming state)
```

The trap occurs when:
1. Substantive work completes successfully (files written, code changed, services restarted)
2. Verification begins to confirm the work was done correctly
3. Step budget is exhausted during verification
4. Task is marked FAILED despite work being complete

### The Critical Distinction

| Work Failure | Verification Artifact |
|--------------|----------------------|
| Implementation is wrong, incomplete, or broken | Work is correct and complete |
| Actual task requirements not met | Task requirements fully satisfied |
| Would fail even with unlimited steps | Would pass if verification had more steps |
| Requires rework | Requires re-verification only |

**Key Insight:** Verification failure due to step exhaustion is NOT the same as work failure. The distinction is critical for proper task retry decisions.

### Case Studies

#### Case Study 1: task_3ca796bd (Project 'Absolutely go for that')

**Task Details:**
- **Task ID:** `task_3ca796bd`
- **Parent Project:** 'Absolutely go for that'
- **Substantive Work Completed:**
  - Code changes staged to `.staged/` directory
  - System restart triggered via `restart_system` mode
  - Restart completed successfully
- **Failure Mode:** Verification runner hit step limit while checking results
- **Actual Status:** SUCCESS (all work completed correctly)
- **Recorded Status:** FAILED (verification artifact)

**Timeline:**
1. Worker staged code changes to `.staged/db.py`
2. Worker triggered system restart via restart_system mode
3. System restart completed successfully
4. Verification began: checking restart status, validating staged files
5. Step limit reached during verification phase
6. Task marked FAILED despite successful completion

**Evidence of False Failure:**
- Staged files existed in `.staged/` directory
- System restart logs showed successful completion
- No errors in substantive work phase
- Failure occurred only in verification commands

#### Case Study 2: ProBaselineRunner Verification

**Task Details:**
- **Component:** ProBaselineRunner verification suite
- **Substantive Work:** Runner executed successfully, showed 'Example completed!'
- **Verification:** Combined verification commands executed
- **Failure Mode:** Verification process interrupted by step constraints
- **Actual Status:** Functional and correct
- **Recorded Status:** FAILED (verification incomplete)

**Timeline:**
1. ProBaselineRunner executed main task
2. Output showed 'Example completed!' - substantive work done
3. Verification commands began execution
4. Combined verification involved multiple checks
5. Step limit reached mid-verification
6. Task marked FAILED despite runner being functional

### Prevention Strategies

#### 1. Verification Step Budgeting

Reserve a portion of the step budget specifically for verification:

```yaml
# Worker prompt guidance
max_steps: 15

# Budget allocation:
# - Steps 1-10: Substantive work (code changes, file operations)
# - Steps 11-15: Verification (checking results, running tests)
# If substantive work exceeds step 10, reduce verification scope
```

**Implementation:**
- Workers should track remaining steps
- If steps < 5, skip extensive verification
- Focus verification on critical artifacts only

#### 2. Incremental Verification

Break verification into smaller chunks that can complete within step constraints:

```python
# Instead of one large verification block:
# ANTI-PATTERN: All verification in one step
verify_everything()  # May exceed step budget

# CORRECT: Incremental verification
verify_critical_files()      # Step 1: Check files exist
verify_file_contents()       # Step 2: Check content (if steps allow)
verify_system_state()        # Step 3: Check state (if steps allow)
```

**Benefits:**
- Early verification steps provide value even if later ones fail
- Partial verification is better than no verification
- Easier to identify which verification aspects are most important

#### 3. Evidence-Based Verification

Require concrete artifacts in deliverables that prove work completion:

```yaml
# Worker deliverables should include:
deliverables:
  - file_paths: [".staged/db.py", ".staged/config.yaml"]
  - command_output: "System restart completed successfully"
  - verification_commands:
      - "ls -la .staged/"
      - "cat .staged/db.py | head -20"
```

**Key Principle:** Evidence in deliverables serves as verification that survives step exhaustion. Even if the verification runner fails, the deliverables prove what was accomplished.

#### 4. Graceful Degradation

Allow partial verification with clear indication of what was checked:

```python
# Verification with graceful degradation
def verify_with_budget(remaining_steps):
    results = {}
    
    if remaining_steps >= 3:
        results['files_exist'] = check_files_exist()
    
    if remaining_steps >= 2:
        results['files_valid'] = check_file_contents()
    
    if remaining_steps >= 1:
        results['system_state'] = check_system_state()
    
    return results  # Partial results are still valuable
```

**Implementation:**
- Verification should return partial results, not fail entirely
- Each verification sub-task checks remaining steps before executing
- Results indicate which checks were skipped due to budget constraints

#### 5. Post-Hoc Verification

Separate verification into a distinct task that runs after the main task:

```
Task 1: Do the work
  - Substantive work only
  - Minimal verification (files exist)
  - Mark COMPLETED if work done

Task 2: Verify the work (separate task)
  - Full verification suite
  - Can have its own step budget
  - Failure here doesn't invalidate Task 1
```

**Benefits:**
- Work completion and verification are decoupled
- Verification can be retried independently
- No false failures from verification timing

#### 6. Step Limit Awareness

Workers should check remaining steps before expensive verification:

```python
# Pseudocode for step-aware verification
if remaining_steps < 3:
    # Minimal verification only
    verify_critical_files_exist()
    report_partial_verification()
elif remaining_steps < 6:
    # Moderate verification
    verify_files_and_basic_state()
else:
    # Full verification
    verify_comprehensive()
```

**Implementation in Worker Prompt:**
```yaml
Before running verification commands:
1. Check remaining steps
2. If steps < 3: Verify only critical artifacts exist
3. If steps 3-6: Verify artifacts and basic functionality
4. If steps > 6: Full verification suite
```

### Detection Heuristics

Use these heuristics to identify false failures vs. real failures:

| Indicator | False Failure (Verification Artifact) | Real Failure (Work Failure) |
|-----------|--------------------------------------|----------------------------|
| **Substantive work logs** | Show successful completion | Show errors or incomplete execution |
| **Artifact existence** | Files exist, changes staged | Files missing or incorrect |
| **Error location** | Error in verification phase | Error in work phase |
| **Error type** | Step limit exceeded, timeout | Logic error, exception, wrong output |
| **Deliverables content** | Evidence of completed work | Evidence of failed work |
| **Retry outcome** | Same work, passes on retry | Same error on retry |

**Log Analysis Checklist:**
- [ ] Check if substantive work phase completed without errors
- [ ] Verify that expected artifacts exist (files, database entries, etc.)
- [ ] Identify where in the execution the failure occurred
- [ ] Check deliverables for evidence of completed work
- [ ] Review if verification commands were interrupted mid-execution

**Automated Detection:**
```python
def is_false_failure(task_result):
    """Detect if failure is verification artifact vs work failure."""
    
    # Check 1: Did substantive work complete?
    if task_result.has_work_phase_errors:
        return False  # Real failure
    
    # Check 2: Do expected artifacts exist?
    if not artifacts_exist(task_result.expected_artifacts):
        return False  # Real failure
    
    # Check 3: Was failure in verification phase?
    if task_result.failure_phase == "verification":
        return True  # False failure
    
    # Check 4: Was error step limit exceeded?
    if task_result.error_type == "step_limit_exceeded":
        return True  # False failure
    
    return False  # Default to real failure
```

### Warning Indicators

**High Risk Conditions:**
- Tasks with complex verification requirements
- Tasks involving system restarts or state changes
- Tasks with multiple verification checkpoints
- Tasks running near step limit (steps 12-15 of 15)

**Warning Signs in Logs:**
```
# Warning: Verification starting late in step budget
Step 12/15: Starting verification phase...

# Warning: Multiple verification commands queued
Step 13/15: Running verification command 1 of 5...

# Critical: Verification interrupted
Step 15/15: Verification incomplete - step limit reached
```

### Severity Assessment

| Severity | Condition | Mitigation |
|----------|-----------|------------|
| **Critical** | Verification exceeds 50% of step budget | Restructure task, separate verification |
| **High** | Task consistently fails at verification phase | Implement incremental verification |
| **Medium** | Occasional verification failures | Add step awareness to verification |
| **Low** | Rare verification timing issues | Document and monitor |

### Related Configuration

```yaml
# prompts/worker.yaml:14
max_steps: 15

# prompts/swe_bench_worker.yaml:12
max_steps: 50

# prompts/swe_bench_native_worker.yaml:12
max_steps: 30
```

The 15-50 step limits make comprehensive verification challenging. Tasks requiring extensive verification should either:
1. Use the extended step budget (50 steps for SWE-bench tasks)
2. Separate verification into a distinct task
3. Implement incremental verification with graceful degradation

### Prevention Summary

| Strategy | Implementation | Effectiveness |
|----------|---------------|---------------|
| Verification Step Budgeting | Reserve steps 11-15 for verification | High |
| Incremental Verification | Break into smaller chunks | High |
| Evidence-Based Verification | Require artifacts in deliverables | Critical |
| Graceful Degradation | Allow partial verification | Medium |
| Post-Hoc Verification | Separate verification task | High |
| Step Limit Awareness | Check remaining steps before verification | Medium |


## 14. The Retry Loop Without Strategy Change

### Overview

This trap occurs when a failed task is retried without changing the underlying approach or worker strategy. The retry chain mechanism tracks attempts, but if each retry uses the same failing approach, the system wastes iterations without making progress toward the goal.

### Location

**Files:**
- `db.py` lines 284-304: Attempt counter computation during task creation
- `db.py` lines 557-580: Retry chain retrieval with recursive CTE

### The Trap Mechanism

The retry chain mechanism works as follows:

**db.py lines 284-304:** When creating a retry task, the system computes the attempt number by checking if `retry_of` is set, then getting the original task and incrementing its attempt counter:

```python
# Pseudocode from db.py:284-304
if retry_of:
    original_task = get_original_task(retry_of)
    attempt = original_task.attempt + 1
else:
    attempt = 1
```

**db.py lines 557-580:** The `get_retry_chain()` method walks back to find the original task, then uses a recursive CTE to find all tasks in the chain ordered by attempt:

```python
# Pseudocode from db.py:557-580
def get_retry_chain(task_id):
    # Walk back to find original task
    original = find_original_task(task_id)
    
    # Use recursive CTE to find all tasks in chain
    query = """
    WITH RECURSIVE retry_chain AS (
        SELECT * FROM tasks WHERE id = ?
        UNION ALL
        SELECT t.* FROM tasks t
        JOIN retry_chain rc ON t.retry_of = rc.id
    )
    SELECT * FROM retry_chain ORDER BY attempt
    """
    return execute_query(query, original.id)
```

### The Problem

The trap occurs when:

1. A task fails (`task_e5e219e8`, attempt 1, status: failed)
2. A retry is created (`task_705a6f28`, attempt 2, retry_of: `task_e5e219e8`, status: done)
3. **BUT** the retry uses the same approach/worker_prompt without strategic changes
4. This wastes iterations because the same underlying issue that caused the first failure likely causes subsequent failures

### Real Example from System

**Documented Case:**

| Task ID | Goal | Attempt | Status | retry_of |
|---------|------|---------|--------|----------|
| `task_e5e219e8` | Create comprehensive loop vulnerability analysis document at docs/loop_prevention_guide.md | 1 | **FAILED** | - |
| `task_705a6f28` | Same goal | 2 | **SUCCEEDED** | `task_e5e219e8` |

**The Key Difference:**

- `task_e5e219e8`: Failed because the approach did not meet the success criteria
- `task_705a6f28`: Succeeded because it used an **adjusted approach** that properly addressed the content requirements

This example demonstrates that simply retrying without strategy adjustment is insufficient. The successful retry required a different approach to meet the success criteria.

### Warning Signs in Logs

```
# Warning: Same approach being retried
[DB] Task task_xxx committed (attempt 3)
[Strategist] Creating retry of task_xxx without strategy adjustment

# Critical: Multiple retries with same failure mode
Task task_xxx failed: insufficient evidence for content criteria
Task task_yyy (retry attempt 2) failed: insufficient evidence for content criteria
Task task_zzz (retry attempt 3) failed: insufficient evidence for content criteria
```

**Pattern Recognition:**
- Same error message across multiple attempts
- No mention of "adjusted approach" or "strategy change" in retry logs
- Incrementing attempt numbers without changing worker_prompt
- Failure reason remains consistent across the retry chain

### Severity Assessment

| Severity | Condition | Mitigation |
|----------|-----------|------------|
| **Critical** | 3+ retries with same failure pattern | Require strategy change before retry |
| **High** | Retry without adjusted worker_prompt | Enforce adjusted_prompt requirement |
| **Medium** | Same failure mode on retry | Analyze failure before retrying |
| **Low** | Occasional retry without change | Document and monitor |

### Prevention Guidelines Summary

| Strategy | Implementation | Effectiveness |
|----------|---------------|---------------|
| **Require Strategy Change** | Enforce adjusted worker_prompt on retry | Critical |
| **Failure Analysis** | Analyze root cause before retrying | High |
| **Attempt Limits** | Cap retries at 3 attempts | Medium |
| **Escalation Path** | Switch to needs_human after 2 failures | High |

### Code References

| File | Lines | Purpose |
|------|-------|---------|
| `db.py` | 284-304 | Attempt counter computation during task creation |
| `db.py` | 557-580 | Retry chain retrieval with recursive CTE |

