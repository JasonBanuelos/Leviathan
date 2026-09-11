# ==============================================================
# DEAD as of 2026-09-10. Imported by nothing; a loose patch fragment,
# not a module -- it defines a replacement _handle_new_project that no
# longer matches handler.py's live signature usage.
#
# CORRECTION 2026-09-11: an earlier version of this header called this
# file the ONLY writer of tasks.status 'paused' and concluded the status
# could never occur. Both wrong. handler.py:718 writes it on a routine
# path (_handle_switch_project: "Pause current project"), and the live
# database holds 4 such rows. The audit's search was truncated with
# head -8 and handler.py:718 sits at line 24 of it -- see
# ENGINEERING_PRACTICE §8 and STATE_TRANSITION_AUDIT §5b.
#
# So this file is a dead COPY of live logic, not the origin of anything.
# That makes it more dangerous, not less: a reader who greps for 'paused'
# can land here and mistake a stale fragment for the real handler.
# Census: docs/audit/LIVE_DEAD_CENSUS.md
# ==============================================================
# Modified _handle_new_project function
def _handle_new_project(output, db, matrix, worker_runner, reviewer_runner, loader, active_root):
    """Handle new_project mode - create a new root task."""
    if not output.project_goal:
        print("⚠️  new_project mode but no project_goal provided")
        return HandlerResult.NO_ACTION
    
    # Pause current project if requested
    if output.pause_current and active_root:
        try:
            db.update_task_status(active_root["id"], "paused")
        except Exception as e:
            print(f"⚠️  Failed to pause current project: {e}")
    
    # Fetch recent conversation context
    context_blob = ""
    try:
        recent_messages = db.get_recent_messages(limit=10)
        if recent_messages:
            formatted_messages = []
            for msg in recent_messages:
                sender = msg.get("sender", "unknown").capitalize()
                content = msg.get("content", "")
                formatted_messages.append(f"- {sender}: {content}")
            context_blob = "Conversation context: " + " ".join(formatted_messages)
    except Exception as e:
        print(f"⚠️  Failed to fetch recent messages: {e}")
        context_blob = ""  # Fallback to empty string
    
    # Create new project
    try:
        project_id = make_id("task")
        db.create_task(
            project_id,
            parent_id=None,
            goal=output.project_goal,
            context_blob=context_blob,
            domain="general",
            goal_id=output.goal_id,
        )
        msg = f"🆕 Created new project: {project_id}"
        # Use deduplication
        if _send_system_notification(matrix, db, msg):
            return HandlerResult.SWITCHED
        else:
            # Message was suppressed but project was still created
            return HandlerResult.SWITCHED
    except Exception as e:
        print(f"⚠️  Failed to create new project: {e}")
        return HandlerResult.NO_ACTION
