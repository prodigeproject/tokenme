"""lint_overlap negative fixture: a router literal copied verbatim from a
benchmark ticket (benchmark/provider_total/mechanism_tasks.py). Never import."""
import re

_TOOL_HEAVY = re.compile(r"\b(inspect the workspace before editing: list the tree)\b")
