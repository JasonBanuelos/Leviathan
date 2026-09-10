# ==============================================================
# DEAD as of 2026-09-10. Imported by nothing; a loose patch fragment,
# not a module -- it defines a replacement _handle_new_project that no
# longer matches handler.py's live signature usage.
#
# Notable only because line 11 is the ONLY writer of tasks.status
# 'paused' anywhere in the tree, which is why that status can never
# occur in the live database (STATE_TRANSITION_AUDIT §5b, proposal #45).
# Delete once #45 decides that status's fate.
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
