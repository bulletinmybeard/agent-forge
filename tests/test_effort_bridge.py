"""Session effort reaches the in-process turn and the worker job."""

from agentforge.config import get_request_effort, set_request_effort


def test_effort_bridge_sets_request_and_pops_job_override():
    from web.server.queue.jobs_saq import apply_job_effort
    from web.server.ws_endpoint import apply_session_effort

    try:
        apply_session_effort("high")
        assert get_request_effort() == "high"
        apply_session_effort(None)
        assert get_request_effort() is None

        overrides = {"_effort": "high", "keep": 1}
        apply_job_effort(overrides)
        assert overrides == {"keep": 1}
        assert get_request_effort() == "high"
    finally:
        set_request_effort(None)
