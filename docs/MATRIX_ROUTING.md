# Matrix Routing Configuration

## Problem

When both the stable and experimental cognitive agents run simultaneously with Matrix enabled, both agents respond to the same incoming messages. This creates duplicate responses and confusion.

## Solution

The experimental agent runs in "headless" mode by setting `MINI_ENABLE_MATRIX="false"`. This means:

- The experimental agent can **send** notifications (via MockMatrixClient)
- The experimental agent does **not poll** for incoming messages
- Only the stable agent receives and responds to Matrix messages

## Usage

Submit both jobs to Slurm:

```bash
# Submit stable agent (receives Matrix messages)
sbatch run_cognitive_stable.sh

# Submit experimental agent (headless mode)
sbatch run_cognitive_experimental.sh
```

## Configuration

| Script | MINI_ENABLE_MATRIX | Behavior |
|--------|-------------------|----------|
| `run_cognitive_stable.sh` | `"true"` | Full Matrix integration (send + receive) |
| `run_cognitive_experimental.sh` | `"false"` | Send-only mode (no message polling) |

## MockMatrixClient

When `ENABLE_MATRIX=false`, the pipeline uses `MockMatrixClient` instead of the real Matrix client. This mock implementation:

- Allows sending notifications (logged to console)
- Does not connect to Matrix homeserver for polling
- Prevents duplicate message handling

## Verification

Check that experimental agent has Matrix disabled:

```bash
grep "MINI_ENABLE_MATRIX" run_cognitive_experimental.sh
# Should output: export MINI_ENABLE_MATRIX="false"
```
