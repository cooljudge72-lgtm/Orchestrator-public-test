"""Stage-scope gate for staged pilot tasks (T-004 Stage 1, blocker G-1).

A pull request for stage N of a task may change only paths of stages 1..N
(from the task manifest on ``main``) and must change at least one path of
stage N. The stage is declared by the repository owner with a PR comment
whose body is exactly ``ORCHESTRATOR-STAGE <TASK_ID> <N>``.

Rules (all fail closed; any problem blocks):

* Every owner comment whose first line starts with ``ORCHESTRATOR-STAGE`` is
  a declaration, and every declaration must be valid: posted by the owner
  (login, REST type ``User``) directly (``performed_via_github_app`` present
  and ``null``), never edited (REST times equal; the GraphQL edit provenance
  shows no edit and no edit history), for this task, naming a manifest stage.
* Ordered by comment id, declared stages never decrease. The newest
  declaration is effective. Deleting declarations (which the REST API does
  not record) therefore leaves the same or a lower stage, or none: it can
  only tighten the rule or block, never widen it. To withdraw a stage
  authorization the owner closes the PR; lowering a declaration blocks.
* Snapshot freshness: the REST comments and the GraphQL edit records are
  read at different moments. Before declarations are picked out, every owner
  comment must have exactly one GraphQL record, no GraphQL edit may be newer
  than the REST version, and the owner's comments must be the same set in
  both reads. An owner comment that REST shows as never edited must show no
  edit at all in GraphQL (GitHub times have one-second resolution, so an
  edit in the same second as the REST read has an equal, not a later,
  time). The comments are also read through REST a second time, after the
  GraphQL read, and the owner's comments must be identical in both REST
  reads; this catches a same-second edit of an already edited comment.
  Otherwise an ordinary comment edited into (or a new comment posted as) a
  declaration between the reads could be missed.
* The manifest's ``stages`` are ``"1"``..``"k"``, each a non-empty list of
  unique paths, pairwise disjoint, whose union is exactly ``allowed_paths``.

The functions here are pure: they take facts already read (the complete
changed-file list and comment list, and the complete GraphQL comment edit
records) and never touch the network.
"""

import re

DECLARATION_PREFIX = "ORCHESTRATOR-STAGE"
DECLARATION = re.compile(r"ORCHESTRATOR-STAGE (T-\d{3}) ([1-9][0-9]*)")
TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


def manifest_stages(task):
    """(stages, problem): stages as {int: frozenset(paths)}, or None and a reason."""
    if not isinstance(task, dict):
        return None, "task manifest is missing"
    allowed, stages = task.get("allowed_paths"), task.get("stages")
    if (not isinstance(allowed, list) or not allowed
            or not all(isinstance(p, str) and p for p in allowed)
            or len(set(allowed)) != len(allowed)):
        return None, "task manifest allowed_paths are malformed"
    if not isinstance(stages, dict) or not stages:
        return None, "task manifest has no stages"
    if set(stages) != {str(n) for n in range(1, len(stages) + 1)}:
        return None, "task manifest stage numbers are not 1..k"
    result, seen = {}, set()
    for key in sorted(stages, key=int):
        paths = stages[key]
        if (not isinstance(paths, list) or not paths
                or not all(isinstance(p, str) and p for p in paths)
                or len(set(paths)) != len(paths)):
            return None, f"task manifest stage {key} is malformed"
        if seen & set(paths):
            return None, "task manifest stages overlap"
        seen |= set(paths)
        result[int(key)] = frozenset(paths)
    if seen != set(allowed):
        return None, "task manifest stages do not cover exactly allowed_paths"
    return result, ""


def _first_line(body):
    return body.split("\n", 1)[0].rstrip("\r")


def _graph_owner(node, owner):
    author = node.get("author")
    return (isinstance(author, dict) and author.get("__typename") == "User"
            and author.get("login") == owner)


def _unedited_record(node):
    edits = node.get("userContentEdits")
    if not isinstance(edits, dict):
        return False
    nodes, page = edits.get("nodes"), edits.get("pageInfo")
    return (node.get("lastEditedAt") is None and node.get("editor") is None
            and isinstance(nodes, list) and not nodes
            and isinstance(page, dict) and page.get("hasNextPage") is False
            and type(edits.get("totalCount")) is int and edits.get("totalCount") == 0)


def _graph_login(node):
    author = node.get("author")
    return author.get("login") if isinstance(author, dict) else None


def _freshness_problem(comments, records, owner):
    """'' if every owner comment read through REST is still current in the
    GraphQL read and the owner's comments are the same set in both."""
    rest_ids = []
    for c in comments:
        user = c.get("user")
        if not isinstance(user, dict) or user.get("login") != owner:
            continue
        cid = c.get("id")
        if type(cid) is not int:
            return "an owner comment has no valid id"
        rest_ids.append(cid)
        found = [n for n in records.get(cid, []) if _graph_login(n) == owner]
        if len(found) != 1:
            return f"owner comment {cid} has no matching provenance record"
        last = found[0].get("lastEditedAt")
        if last is not None:
            updated = c.get("updated_at")
            if (not isinstance(last, str) or not TIMESTAMP.fullmatch(last)
                    or not isinstance(updated, str) or not TIMESTAMP.fullmatch(updated)
                    or last > updated):
                return f"owner comment {cid} has an edit history newer than the REST read"
        created = c.get("created_at")
        rest_unedited = (isinstance(created, str) and TIMESTAMP.fullmatch(created) is not None
                         and created == c.get("updated_at"))
        if rest_unedited and not _unedited_record(found[0]):
            return f"owner comment {cid} has an edit history the REST read does not show"
    if len(set(rest_ids)) != len(rest_ids):
        return "owner comments have duplicate ids"
    graph_ids = {cid for cid, nodes in records.items()
                 for n in nodes if _graph_login(n) == owner}
    if graph_ids != set(rest_ids):
        return "owner comments differ between the REST and GraphQL reads"
    return ""


def _owner_versions(items, owner):
    """{id: version} of the owner's comments, or None if malformed."""
    out = {}
    for c in items:
        user = c.get("user")
        if not isinstance(user, dict) or user.get("login") != owner:
            continue
        cid = c.get("id")
        if type(cid) is not int or cid in out:
            return None
        app = c.get("performed_via_github_app")
        out[cid] = (c.get("body"), c.get("created_at"), c.get("updated_at"), user.get("type"),
                    "performed_via_github_app" in c, repr(app))
    return out


def _recheck_problem(comments, comments_recheck, owner):
    """'' if the owner's comments are identical in both REST reads."""
    if (not isinstance(comments_recheck, list)
            or not all(isinstance(c, dict) for c in comments_recheck)):
        return "the second comment read is missing or malformed"
    first, second = _owner_versions(comments, owner), _owner_versions(comments_recheck, owner)
    if first is None or second is None:
        return "owner comments have invalid or duplicate ids"
    if first != second:
        return "owner comments changed between the two REST reads"
    return ""


def declared_stage(comments, comment_records, owner, task_id, stages, *, comments_recheck):
    """(stage, problem) from the owner's stage declarations.

    ``comments``: the complete REST comment list. ``comment_records``: the
    complete GraphQL edit records of the PR's comments (by ``databaseId``).
    ``comments_recheck``: the complete REST comment list read again after
    the GraphQL read.
    """
    if not isinstance(comments, list) or not all(isinstance(c, dict) for c in comments):
        return None, "comment list is malformed"
    if not isinstance(comment_records, list) or not all(isinstance(n, dict) for n in comment_records):
        return None, "comment edit provenance is malformed"
    records = {}
    for node in comment_records:
        records.setdefault(node.get("databaseId"), []).append(node)
    problem = (_freshness_problem(comments, records, owner)
               or _recheck_problem(comments, comments_recheck, owner))
    if problem:
        return None, problem
    declarations = []
    for c in comments:
        user, body = c.get("user"), c.get("body")
        if not isinstance(user, dict) or user.get("login") != owner:
            continue
        if not isinstance(body, str) or not _first_line(body).startswith(DECLARATION_PREFIX):
            continue
        cid = c.get("id")
        if type(cid) is not int:
            return None, "a stage declaration has no valid id"
        declarations.append((cid, c))
    if not declarations:
        return None, "no owner stage declaration (ORCHESTRATOR-STAGE) on the pull request"
    declarations.sort(key=lambda item: item[0])
    if len({cid for cid, _ in declarations}) != len(declarations):
        return None, "stage declarations have duplicate ids"
    previous = 0
    for cid, c in declarations:
        m = DECLARATION.fullmatch(c["body"].rstrip())
        if not m:
            return None, f"stage declaration {cid} is malformed"
        if c.get("user", {}).get("type") != "User":
            return None, f"stage declaration {cid} is not from the owner's user account"
        if "performed_via_github_app" not in c or c["performed_via_github_app"] is not None:
            return None, f"stage declaration {cid} was not posted directly by the owner"
        created, updated = c.get("created_at"), c.get("updated_at")
        if (not isinstance(created, str) or not TIMESTAMP.fullmatch(created)
                or created != updated):
            return None, f"stage declaration {cid} was edited or has no valid times"
        found = records.get(cid, [])
        if len(found) != 1 or not _graph_owner(found[0], owner):
            return None, f"stage declaration {cid} has no matching provenance record"
        if not _unedited_record(found[0]):
            return None, f"stage declaration {cid} has an edit history"
        if m.group(1) != task_id:
            return None, f"stage declaration {cid} names another task"
        stage = int(m.group(2))
        if stage not in stages:
            return None, f"stage declaration {cid} names an unknown stage"
        if stage < previous:
            return None, (f"stage declaration {cid} lowers the stage; close the pull request "
                          "to withdraw a stage authorization")
        previous = stage
    return previous, ""


def path_problem(files, stages, stage):
    """'' if every changed path and rename source is in stages 1..stage and at
    least one changed path is in ``stage``; otherwise the first offending path."""
    if not isinstance(files, list) or not files or not all(isinstance(f, dict) for f in files):
        return "changed-file list is malformed"
    permitted = frozenset().union(*(stages[n] for n in stages if n <= stage))
    touched = []
    for f in files:
        name = f.get("filename")
        if not isinstance(name, str) or not name:
            return "changed-file list is malformed"
        touched.append(name)
        if "previous_filename" in f:
            source = f["previous_filename"]
            if not isinstance(source, str) or not source:
                return "changed-file list is malformed"
            touched.append(source)
    for path in touched:
        if path not in permitted:
            return f"path outside stages 1..{stage}: {path}"
    if not any(path in stages[stage] for path in touched):
        return f"no changed path belongs to stage {stage}"
    return ""


def stage_scope_problem(task, files, comments, comment_records, owner, task_id, *,
                        comments_recheck):
    """(stage, problem) for one PR snapshot; problem is '' when the gate passes."""
    stages, problem = manifest_stages(task)
    if problem:
        return None, problem
    stage, problem = declared_stage(comments, comment_records, owner, task_id, stages,
                                    comments_recheck=comments_recheck)
    if problem:
        return None, problem
    problem = path_problem(files, stages, stage)
    return (stage, "") if not problem else (None, problem)
