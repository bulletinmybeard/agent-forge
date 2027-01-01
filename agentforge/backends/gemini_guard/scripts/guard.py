#!/usr/bin/env python3
"""PreToolUse hook: deny agy's built-in tools in AgentForge-driven runs.

Active only while AGENTFORGE_GEMINI_GUARD is set (interactive agy is untouched).
One exception: reading an image the backend staged in the run's own temp
directory (AGENTFORGE_GEMINI_WORKDIR), which is how `@file` image attachments
reach the model. Fails closed on anything unexpected.
"""

import json
import os
import sys

ALLOWED_TOOLS = {"read_file", "view_file"}
PATH_KEYS = {"Path", "AbsolutePath", "path"}
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp")


def decide(payload, workdir):
    """Allow only a read of image file(s) inside *workdir*; the call is ``payload["toolCall"]``.

    Every string argument must be an absolute path to an image inside *workdir*, under a known
    path key. Anything else (other keys, relative paths, nested values) denies.
    """
    call = payload.get("toolCall") if isinstance(payload, dict) else None
    if not workdir or not isinstance(call, dict) or call.get("name") not in ALLOWED_TOOLS:
        return False
    args = call.get("args")
    if not isinstance(args, dict):
        return False
    root = os.path.realpath(workdir)
    seen = 0
    for key, value in args.items():
        if isinstance(value, (dict, list)):
            return False
        if not isinstance(value, str):
            continue  # numbers/bools (line ranges)
        if key not in PATH_KEYS:
            return False
        path = value.removeprefix("file://")
        if not os.path.isabs(path):
            return False
        real = os.path.realpath(path)
        if not real.startswith(root + os.sep) or not real.lower().endswith(IMAGE_SUFFIXES):
            return False
        seen += 1
    return seen > 0


def main():
    raw = sys.stdin.read()
    if not os.environ.get("AGENTFORGE_GEMINI_GUARD"):
        print(json.dumps({"decision": "allow"}))
        return
    try:
        allowed = decide(json.loads(raw), os.environ.get("AGENTFORGE_GEMINI_WORKDIR", ""))
    except ValueError:
        allowed = False
    log = os.environ.get("AGENTFORGE_GEMINI_GUARD_LOG")
    if log:
        with open(log, "a") as fh:
            fh.write(json.dumps({"allowed": allowed, "payload": raw}) + "\n")
    if allowed:
        print(json.dumps({"decision": "allow"}))
    else:
        reason = "Built-in tools are disabled here. Answer in text, or reply with the JSON tool call format given in the prompt."
        print(json.dumps({"decision": "deny", "reason": reason}))


main()
