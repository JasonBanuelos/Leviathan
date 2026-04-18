# Loop Trap Registry

## Master Reference for Loop Vulnerabilities in the Leviathan Cognitive Pipeline

---

## 1. Executive Summary

This document provides a comprehensive registry of all identified loop vulnerabilities in the Leviathan cognitive pipeline. Loop traps are patterns of execution that cause the system to cycle indefinitely or consume resources without making meaningful progress toward task completion.

### Statistics

| Metric | Count |
|--------|-------|
| **Total Loop Traps Documented** | 6 |
| **Critical Severity** | 1 |
| **High Severity** | 2 |
| **Medium Severity** | 2 |
| **Documentation Pending** | 1 |

### Prevention Philosophy

The loop prevention strategy follows three core principles:

1. **Visibility First**: All state changes that affect decision-making must be visible to the cognitive layer through the message system, not just console output.

2. **Hard Thresholds**: Every loop vulnerability has defined thresholds where mandatory action must be taken (switch_project, needs_human, or graceful termination).

3. **Resource Awareness**: All components must be aware of their resource constraints (step budgets, timeouts) and design their operations accordingly.

### Document Purpose

This registry serves as:
- A quick reference for developers identifying loop vulnerabilities
- A comprehensive guide for understanding loop mechanisms
- A prevention checklist for code reviews
- An integration point with detailed documentation in `loop_prevention_guide.md`

---

## 2. Quick Reference Table

| # | Trap Name | Location | Severity | Prevention Strategy | Cross-Reference |
|---|-----------|----------|----------|---------------------|-----------------|
| 1 | Silent Project Reactivation Loop | `db.py:406-425` (orchestrator reactivation logic) | **Critical** | Always use `save_message()` for state transitions; check `reactivated_at` timestamp before `project_complete` | Section 6, Prevention Guidelines 1-4 |
| 2 | Confirmation Polling Step Limit Trap | `poll_for_confirmation.py` | **High** | Move polling outside worker tasks; use two-phase pattern (send then check separately); limit polling to <30 seconds | Section 10, Prevention Strategies 1-5 |
| 3 | Stuck Escalation Without Progress Loop | `prompts/brainstormer.yaml:155-181` | **High** | Force decisions at ≥4 stuck_iterations (switch_project or needs_human); enforce "No Idle With Failures" constraint | Section 11, Prevention Guidelines 1-4 |
| 4 | Orchestrator Duplicate Invocation Loop | `run_cognitive.py:257-284` | **Medium** | Implement processed message tracking in main loop; include recent message history in agent context | Section 12, Prevention Strategies 1-4 |
| 5 | False Failure Due to Verification Timing | Worker verification phases | **Medium** | Reserve steps 11-15 for verification; use incremental verification; separate verification into distinct task | Section 13, Prevention Strategies 1-6 |
| 6 | Retry Loop Without Strategy Change | *Documentation pending* | TBD | *Guidelines pending documentation* | Placeholder |

---

## 3. Detailed Loop Trap Sections

### Trap 1: Silent Project Reactivation Loop

**Severity:** Critical  
**Location:** `db.py:406-425` (orchestrator reactivation logic)

#### Overview

This trap occurs when a project with incomplete children gets marked as done, then the orchestrator silently reactivates it without clear notification to the Brainstormer, leading to repeated `project_complete` attempts. The Brainstormer sees the project as ready for completion, attempts to complete it, but the system reactivates it behind the scenes, creating an invisible loop.

#### Mechanism

The reactivation logic at lines 406-425 only printed to console without saving a system message:

```python
# VULNERABLE CODE (Before Fix):
if has_incomplete:
    self.update_task_status(root["id"], "active")
    # ... timestamp update ...
    # ❌ VULNERABILITY: Only console print - Brainstormer never sees this!
    print(f"⚠️  Reactivated root task {root['id']} — has incomplete children")
    return self.get_task(root["id"])
```

The critical issue: console output is invisible to the Brainstormer, which only sees messages from the database via `get_messages()`. The project status changed from "done" back to "active" without the cognitive layer being informed.

#### Prevention Strategy

1. **Never rely solely on console output for critical state changes**
   - Console output is for human operators, not the cognitive layer
   - Always use `save_message()` for state transitions that affect decision-making

2. **Always save system messages for state transitions**
   - Any status change that could alter the Brainstormer's strategy must be logged
   - Use the `system` role for infrastructure-level notifications

3. **Track reactivation history via the `reactivated_at` timestamp field**
   - Schema location: `db.py` lines 119-120
   - Check this field before attempting `project_complete`
   - Escalate to human if a project has been reactivated multiple times

4. **Check for reactivation history before attempting `project_complete`**
   - Query the `reactivated_at` field to detect previous reactivations
   - If `reactivated_at` is not NULL, investigate why the project was reactivated

#### Cross-Reference

- Full documentation: `loop_prevention_guide.md` Section 6
- Related schema: `db.py:119-120` (reactivated_at field)
- Fix location: `db.py:418` (save_message call)

---

### Trap 2: Confirmation Polling Step Limit Trap

**Severity:** High  
**Location:** `poll_for_confirmation.py`, `send_file_and_poll_confirmation.py`

#### Overview

This trap occurs when polling for human confirmation exceeds the worker's step budget, causing technical success (file uploads complete, MXC URIs generated) but confirmation failure due to step exhaustion. The polling mechanism uses blocking `time.sleep()` which consumes steps without making progress toward the actual goal.

#### Mechanism

The polling loop waits for human confirmation with parameters that exceed worker timeout constraints:

```python
max_duration = 180  # 3 minutes
interval = 10       # seconds between polls

while elapsed < max_duration:
    response = check_for_confirmation()
    if response:
        return response
    time.sleep(interval)  # Blocks but doesn't pause step counting
    elapsed += interval
```

**Timeout Mismatch:**
- Polling duration: 180-300 seconds (3-5 minutes)
- Worker command timeout: 30 seconds
- Result: Polling is always interrupted by timeout before completion

**Step Budget Exhaustion:**
- Each poll iteration consumes steps
- `time.sleep()` blocks execution but step counting continues
- Worker hits step limit while technically idle, waiting for human response

#### Prevention Strategy

1. **Async Polling Outside Worker Tasks**
   - Move confirmation polling to external processes or async tasks
   - Workers should initiate but not wait for confirmation

2. **Shorter Confirmation Windows Under Timeout**
   - Limit polling duration to 20-25 seconds (under 30s timeout)
   - Accept that some confirmations will timeout

3. **External Polling Scripts**
   - Use standalone scripts like `poll_for_confirmation.py` outside the worker
   - Workers send files and exit immediately

4. **Two-Phase Pattern (Send Then Check Separately)**
   - Phase 1: Send file, record MXC URI and Event ID, exit
   - Phase 2: Separate task checks for confirmation response

5. **Event-Driven Webhooks Instead of Polling**
   - Replace polling with webhook callbacks
   - Matrix bot notifies system when confirmation received

#### Cross-Reference

- Full documentation: `loop_prevention_guide.md` Section 10
- Related configuration: `prompts/worker.yaml:14` (max_steps: 15)
- Case studies: Memory mem_989301be, mem_35a2ae8e

---

### Trap 3: Stuck Escalation Without Progress Loop

**Severity:** High  
**Location:** `prompts/brainstormer.yaml:155-181` (STUCK ESCALATION section)

#### Overview

This trap occurs when the stuck escalation mechanism creates a pseudo-loop where the system cycles through "explore harder" phases indefinitely without making concrete decisions. Each exploration cycle consumes steps but doesn't advance the project state, leading to resource exhaustion without progress.

#### Mechanism

The system tracks `stuck_iterations` (consecutive assessment passes with no progress) to detect when the Brainstormer is spinning without making decisions:

| Iterations | Required Response |
|------------|-------------------|
| 0-1 | Normal operation - keep working, try different approaches |
| 2-3 | Explore harder - use search_web, recall() from other projects, lateral inspiration |
| ≥4 (other projects exist) | MUST switch_project - no exceptions |
| ≥4 (no other projects) | Deep thinking mode with full 30-step budget, then needs_human |

**The Pseudo-Loop Pattern:**
1. System is stuck (no progress on current project)
2. `stuck_iterations` increments to 2-3
3. System "explores harder" but doesn't make a concrete decision
4. Next iteration: still stuck, still no progress
5. `stuck_iterations` stays at 2-3 or increments
6. System explores harder again (same tools, same approach)
7. **Repeat indefinitely** - exploration without progress

#### Prevention Strategy

1. **Define Hard Thresholds**
   - 0-1 normal, 2-3 explore harder, ≥4 mandatory action
   - No option to continue exploring at ≥4 threshold

2. **Force Decisions at ≥4 Iterations**
   - If other projects exist: MUST use `switch_project`
   - If no alternatives: MUST use `needs_human` after deep exploration
   - No exceptions

3. **Enforce "No Idle With Failures" Constraint (Line 466)**
   - `idle_ack` forbidden when failed/stuck tasks exist
   - Must re-strategize, ask Jason, or switch projects

4. **Step Limit Enforcement**
   - Decision required by step 30 (Brainstormer max_steps)
   - Cannot use remaining steps for more exploration

#### Cross-Reference

- Full documentation: `loop_prevention_guide.md` Section 11
- Related constraint: `prompts/brainstormer.yaml:466` (CONSTRAINT 6)
- Escalation logic: `prompts/brainstormer.yaml:155-181`

---

### Trap 4: Orchestrator Duplicate Invocation Loop

**Severity:** Medium  
**Location:** `run_cognitive.py:257-284` (main orchestrator loop)

#### Overview

This vulnerability occurs when the orchestrator invokes the same cognitive agent multiple times for the same Jason message, resulting in duplicate responses sent minutes apart. The issue is upstream in the orchestrator's main loop, which lacks proper tracking of processed messages.

#### Mechanism

The orchestrator's main loop polls for new messages and dispatches them to cognitive agents:

```python
while True:  # Line 257
    messages = get_new_messages()
    for message in messages:
        response = cognitive_agent.process(message)  # No duplicate check!
        send_response(response)
```

**The Vulnerability:**
- The main loop lacks tracking of which messages have already been processed
- Without processed message tracking, the same message can be picked up in subsequent polling iterations
- Observed behavior: duplicate invocations occur at approximately 5-minute intervals

**Root Cause:**
1. No processed message tracking in the main loop
2. Polling without deduplication
3. Stateless dispatch without checking if agent already processed the same message

#### Prevention Strategy

1. **Update Orchestrator Prompts for Context Awareness**
   - Include recent message history in the agent's context window
   - The agent can see its own prior responses to the same message

2. **Implement Processed Message Tracking in Main Loop**
   ```python
   processed_message_ids = set()
   while True:
       messages = get_new_messages()
       for message in messages:
           if message.id in processed_message_ids:
               continue
           processed_message_ids.add(message.id)
           response = cognitive_agent.process(message)
           send_response(response)
   ```

3. **Include Recent Message History in Agent Context**
   - Last N messages from the conversation thread
   - Agent's own prior responses

4. **Database-Level Deduplication**
   - Store processed message IDs with timestamps
   - Query before processing to detect duplicates

#### Cross-Reference

- Full documentation: `loop_prevention_guide.md` Section 12
- Related: `handler.py` deduplication (lines 232, 246, 277, 323, 369, 409, 448, 469, 492)
- Main loop: `run_cognitive.py:257-284`

---

### Trap 5: False Failure Due to Verification Timing

**Severity:** Medium  
**Location:** Worker verification phases (various worker prompts)

#### Overview

This trap occurs when verification phases consume the entire step budget AFTER all substantive work is already complete. The worker finishes the actual task (code changes, file writes, system restarts) but runs out of steps during the verification/validation phase where it checks that the work was done correctly. The result is a FAILED status for a task that actually succeeded.

#### Mechanism

The worker execution follows this pattern:

```
Step 1-5:   Task analysis and planning
Step 6-10:  Substantive work (code changes, file writes, system commands)
Step 11-15: Verification phase (checking results, running tests, confirming state)
```

The trap occurs when:
1. Substantive work completes successfully
2. Verification begins to confirm the work was done correctly
3. Step budget is exhausted during verification
4. Task is marked FAILED despite work being complete

**Critical Distinction:**

| Work Failure | Verification Artifact |
|--------------|----------------------|
| Implementation is wrong, incomplete, or broken | Work is correct and complete |
| Actual task requirements not met | Task requirements fully satisfied |
| Would fail even with unlimited steps | Would pass if verification had more steps |
| Requires rework | Requires re-verification only |

#### Prevention Strategy

1. **Verification Step Budgeting**
   - Reserve steps 11-15 for verification
   - If substantive work exceeds step 10, reduce verification scope

2. **Incremental Verification**
   - Break verification into smaller chunks
   - Early verification steps provide value even if later ones fail

3. **Evidence-Based Verification**
   - Require concrete artifacts in deliverables that prove work completion
   - Evidence survives step exhaustion

4. **Graceful Degradation**
   - Allow partial verification with clear indication of what was checked
   - Each verification sub-task checks remaining steps before executing

5. **Post-Hoc Verification**
   - Separate verification into a distinct task that runs after the main task
   - Work completion and verification are decoupled

6. **Step Limit Awareness**
   - Workers should check remaining steps before expensive verification
   - Adjust verification scope based on available steps

#### Cross-Reference

- Full documentation: `loop_prevention_guide.md` Section 13
- Related configuration: `prompts/worker.yaml:14` (max_steps: 15), `prompts/swe_bench_worker.yaml:12` (max_steps: 50)
- Case studies: task_3ca796bd, ProBaselineRunner verification

---

### Trap 6: Retry Loop Without Strategy Change

**Severity:** TBD  
**Location:** TBD

#### Overview

This trap occurs when a task fails and is retried without any meaningful change to the approach or strategy. The same failed approach is attempted repeatedly, consuming resources without increasing the probability of success.

#### Status

**Documentation Pending**

This loop trap has been identified as a potential vulnerability category but detailed documentation is pending. The general pattern involves:

- Task fails with a specific error
- Task is retried with identical parameters
- No analysis of failure root cause
- No strategy adjustment between attempts
- Repeated failures with identical error patterns

#### Placeholder Prevention Guidelines

1. **Root Cause Analysis Before Retry**
   - Analyze why the previous attempt failed
   - Identify whether the failure is transient or systemic

2. **Strategy Adjustment Requirements**
   - Each retry must include a modified approach
   - Document what changed and why

3. **Retry Limit Enforcement**
   - Hard limits on retry attempts without human intervention
   - Escalation to `needs_human` after threshold exceeded

4. **Failure Pattern Detection**
   - Track failure patterns across retries
   - Detect identical errors as indicator of strategy failure

#### Cross-Reference

- Status: Documentation pending
- Related concepts: Task retry chains (Section 3 in loop_prevention_guide.md)

---

## 4. Prevention Guidelines Checklist

### Design-Time Prevention

Use this checklist during system design and code review:

- [ ] **State Change Visibility**: Does every status transition have a corresponding `save_message()` call?
- [ ] **Recovery Mechanism Logging**: Are recovery mechanisms logged to the message system?
- [ ] **Threshold Definition**: Are hard thresholds defined for escalation (stuck_iterations ≥4, etc.)?
- [ ] **Resource Budgeting**: Are step budgets allocated between substantive work and verification?
- [ ] **Timeout Alignment**: Do polling durations align with worker timeout constraints?
- [ ] **Deduplication Strategy**: Is message deduplication implemented at the orchestrator level?
- [ ] **Context Window Design**: Does the agent receive sufficient message history for context awareness?

### Runtime Prevention

Use this checklist for runtime monitoring and intervention:

- [ ] **Reactivation Tracking**: Check `reactivated_at` timestamp before `project_complete`
- [ ] **Stuck Iteration Monitoring**: Alert when `stuck_iterations` reaches 2-3
- [ ] **Step Budget Monitoring**: Track step consumption during verification phases
- [ ] **Polling Duration Monitoring**: Alert when polling exceeds 25 seconds
- [ ] **Duplicate Response Detection**: Monitor for multiple responses to the same message
- [ ] **False Failure Detection**: Check if failures occur in verification phase with complete artifacts
- [ ] **Retry Pattern Analysis**: Detect identical errors across retry attempts

### Recovery Prevention

Use this checklist when recovering from loop conditions:

- [ ] **Visibility Gap Fix**: Ensure all state changes are visible to the cognitive layer
- [ ] **Threshold Enforcement**: Verify mandatory actions at defined thresholds
- [ ] **Resource Reallocation**: Adjust step budgets if verification consistently fails
- [ ] **Deduplication Implementation**: Add processed message tracking if duplicates detected
- [ ] **Strategy Change Verification**: Confirm retry attempts include modified approaches
- [ ] **Human Escalation**: Use `needs_human` when automated recovery fails

---

## 5. Integration with Existing Documentation

### Relationship to loop_prevention_guide.md

This Loop Trap Registry serves as a **synthesized reference** that consolidates information from the comprehensive `loop_prevention_guide.md`. The relationship between the documents is:

| Document | Purpose | Audience |
|----------|---------|----------|
| **loop_trap_registry.md** (this document) | Quick reference, summary, checklist | Developers needing rapid lookup, code reviewers |
| **loop_prevention_guide.md** | Detailed analysis, case studies, code examples | Engineers implementing fixes, debugging loops |

### Cross-Reference Mapping

| Registry Section | Prevention Guide Section | Content Type |
|------------------|-------------------------|--------------|
| Trap 1: Silent Project Reactivation | Section 6 | Full detail with before/after code |
| Trap 2: Confirmation Polling | Section 10 | Case studies with memory IDs |
| Trap 3: Stuck Escalation | Section 11 | Escalation thresholds and constraints |
| Trap 4: Duplicate Invocation | Section 12 | Root cause analysis and remediation |
| Trap 5: False Failure | Section 13 | Detection heuristics and case studies |
| Trap 6: Retry Without Strategy | *Pending* | Placeholder for future documentation |

### When to Use Each Document

**Use this Registry when:**
- You need a quick overview of all loop vulnerabilities
- You're conducting a code review and need a checklist
- You want to understand severity levels at a glance
- You need to reference multiple traps simultaneously

**Use loop_prevention_guide.md when:**
- You're implementing a fix for a specific vulnerability
- You need to understand the full mechanism with code examples
- You're debugging an active loop condition
- You need case studies with specific memory/task IDs

### Additional Documentation

Other related documents in the `docs/` directory:

- `ENVIRONMENT_CONFIGURATION.md`: Environment setup and configuration
- `MATRIX_ROUTING.md`: Matrix message routing documentation

---

## 6. Severity Assessment Framework

### Severity Levels Defined

| Level | Description | Response Time | Example |
|-------|-------------|---------------|---------|
| **Critical** | Causes infinite loops or resource exhaustion without any progress; system cannot recover without intervention | Immediate fix required | Silent Project Reactivation Loop |
| **High** | Significantly impacts system efficiency or causes repeated failures; workarounds exist but are costly | Fix in next sprint | Confirmation Polling, Stuck Escalation |
| **Medium** | Causes occasional inefficiencies or false negatives; system continues operating but with degraded performance | Fix when convenient | Duplicate Invocation, False Failure |
| **Low** | Minor inefficiencies or rare edge cases; minimal impact on system operation | Document and monitor | *None currently documented* |

### Severity Determination Criteria

#### Critical Severity Indicators
- [ ] Loop has no natural termination condition
- [ ] Loop consumes resources without any progress
- [ ] Cognitive layer is unaware of the loop condition
- [ ] Human intervention required to break the loop
- [ ] Data corruption or state inconsistency risk

#### High Severity Indicators
- [ ] Loop causes repeated failures of the same task
- [ ] Significant resource consumption relative to progress
- [ ] Workaround exists but requires architectural changes
- [ ] Affects critical system functions (file sending, task completion)
- [ ] Occurs frequently under normal operation

#### Medium Severity Indicators
- [ ] Loop causes occasional inefficiencies
- [ ] System can recover automatically but with delays
- [ ] Workaround exists and is straightforward
- [ ] Affects non-critical functions
- [ ] Occurs infrequently or under specific conditions

#### Low Severity Indicators
- [ ] Loop causes minor inefficiencies
- [ ] Minimal resource impact
- [ ] Easy workaround or automatic recovery
- [ ] Rare occurrence
- [ ] No impact on core functionality

### Severity Escalation

A trap's severity may be escalated if:
1. Frequency of occurrence increases significantly
2. Impact on system performance worsens
3. New dependencies make the trap more critical
4. Workarounds become insufficient

### Current Severity Distribution

```
Critical:  ████████░░░░░░░░░░░░  17% (1/6)
High:      ███████████████░░░░░  33% (2/6)
Medium:    ███████████████░░░░░  33% (2/6)
TBD:       █████░░░░░░░░░░░░░░░  17% (1/6)
```

---

## Document Information

| Property | Value |
|----------|-------|
| **Version** | 1.0.0 |
| **Last Updated** | 2025-04-07 |
| **Author** | Leviathan Documentation Team |
| **Source Document** | loop_prevention_guide.md (1390 lines) |
| **Total Traps Documented** | 6 |

---

*End of Loop Trap Registry*
