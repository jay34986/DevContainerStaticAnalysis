import json
from datetime import datetime, timezone
from unittest.mock import Mock

import pytest

from scripts import merge_once as m

BASE, HEAD, MERGE, TREE, TIP = (c * 40 for c in "abcde")
NOW = datetime(2027, 1, 1, tzinfo=timezone.utc)


@pytest.mark.parametrize("case", """
ok stopped disabled hold wrong_pr wrong_base wrong_head malformed replay changed
forbidden absent error late elapsed swapped candidate_policy trusted_ci vulnerability_delta revalidation strict bypass missing codeql api head base merge other run attempt
codeql_attempt expired raced rejected lost external parents tree response unreadable
""".split())
def test_once(monkeypatch, case):
    monkeypatch.setattr(m.sys, "stdin", Mock(isatty=lambda: case != "disabled"))
    monkeypatch.setattr(m.sys, "stdout", Mock(isatty=lambda: True))
    monkeypatch.setattr(m.secrets, "token_hex", Mock(side_effect=["one", "two"]))
    start = f"START 246:{BASE}:{HEAD} one"
    finish = f"MERGE 246:{BASE}:{HEAD} two"
    first = dict(stopped="", wrong_pr=start.replace("246", "247"), wrong_base=start.replace(BASE, TIP),
                 wrong_head=start.replace(HEAD, TIP), malformed="START", replay=start.replace("one", "old"))
    second = dict(changed=finish.replace(HEAD, TIP), late="STOP")
    prompt = Mock(side_effect=[first.get(case, start), second.get(case, finish)])
    monkeypatch.setattr("builtins.input", prompt)
    subject = dict(number=246, base_sha=BASE, develop_sha=BASE, head_sha=HEAD, merge_sha=MERGE)
    if case == "swapped":
        subject["head_sha"] = TIP
    ci = dict(run=1, attempt=1, codeql_attempt=1)
    gates = dict.fromkeys("candidate_policy trusted_ci approval vulnerability_delta revalidation".split(), "pass:test")
    if case in gates:
        gates[case] = "hold"
    if case == "hold":
        gates["approval"] = "hold"
    result = dict(evaluation="PASS", subject=subject, gates=gates, delta_policy=3, tree_sha=TREE,
                  paths=["workflow"], ci_digest=m.gate.evidence.digest(ci),
                  expires_at=NOW.isoformat() if case == "expired" else "2027-01-01T00:05:00Z")
    monkeypatch.setattr(m.gate, "evaluate", Mock(return_value=result))
    if case in ci:
        ci[case] += 1
    monkeypatch.setattr(m.gate.ci, "inspect", Mock(return_value=ci))
    policy = dict(id=m.RULESET, source=m.REPOSITORY, target="branch", enforcement="active",
                  bypass_actors=[1] if case == "bypass" else [])
    checks = dict(strict_required_status_checks_policy=case != "strict", required_status_checks=[
        dict(context="PR Validation Gate", integration_id=15368)])
    scanning = dict(code_scanning_tools=[] if case == "codeql" else [
        dict(tool="CodeQL", security_alerts_threshold="high_or_higher", alerts_threshold="errors")])
    rules = [dict(type=k, parameters=v, ruleset_source=m.REPOSITORY, ruleset_source_type="Repository",
                  ruleset_id=m.RULESET) for k, v in dict(pull_request={}, deletion={}, non_fast_forward={},
                  required_status_checks=checks, code_scanning=scanning).items()]
    pr = dict(state="open", draft=False, mergeable=True, mergeable_state="clean", auto_merge=None,
              user=dict(login="human" if case == "other" else "dependabot[bot]"),
              head=dict(sha=TIP if case in ("head", "swapped") else HEAD), base=dict(ref="develop", sha=TIP if case == "base" else BASE),
              merge_commit_sha=TIP if case == "merge" else MERGE, merged=False)
    send = Mock(return_value=dict(merged=True, sha=BASE if case == "response" else TIP))
    if case in ("lost", "external", "rejected"):
        send.side_effect = TimeoutError
    tips = iter([BASE, TIP if case == "raced" else BASE, BASE if case == "rejected" else TIP, TIP])

    def get(path):
        if path.startswith("git/ref"):
            return dict(object=dict(sha=next(tips)))
        if path.startswith("rulesets"):
            if case == "api":
                raise OSError
            return policy
        if path == "rules/branches/develop":
            return [] if case == "missing" else rules
        if path == "pulls/246":
            if case in ("forbidden", "absent", "error"):
                raise OSError(dict(forbidden=403, absent=404, error=500)[case])
            if case == "swapped" and not prompt.called:
                return dict(head=dict(sha=HEAD))
            if not send.called or case == "rejected":
                return pr
            if case == "unreadable":
                raise OSError
            return dict(pr, state="closed", merged=True, merge_commit_sha=BASE if case == "external" else TIP)
        assert path == f"git/commits/{TIP}"
        return dict(parents=[dict(sha=MERGE if case == "parents" else BASE), dict(sha=HEAD)],
                    tree=dict(sha=HEAD if case == "tree" else TREE))

    writer = Mock(return_value="fake")
    monkeypatch.setattr(m.gate.read_probe, "Reader", Mock(return_value=Mock(get=get)))
    monkeypatch.setattr(m, "_put_merge", send)
    execute = m.execute
    def clock():
        return NOW.replace(minute=5) if case == "elapsed" and prompt.call_count == 2 else NOW

    monkeypatch.setattr(m, "execute", lambda *args: execute(*args, clock=clock))
    status = m.run_once(246, BASE, "read", writer)
    if case in first or case == "disabled":
        m.gate.evaluate.assert_not_called()
    if case in second:
        assert prompt.call_count == 2
    expected = dict(ok="MERGED", rejected="HOLD_OPEN", lost="HOLD_MERGED_OBSERVED",
                    **dict.fromkeys("external parents tree response unreadable".split(), "HOLD_UNKNOWN"))
    assert status == expected.get(case, "HOLD")
    if case in expected:
        writer.assert_called_once_with()
        send.assert_called_once_with(246, HEAD, "fake")
    else:
        writer.assert_not_called()
        send.assert_not_called()


def test_wire(monkeypatch):
    connection = Mock()
    monkeypatch.setattr(m, "HTTPSConnection", Mock(return_value=connection))
    connection.getresponse.return_value.status = 409
    assert m._put_merge(246, HEAD, "fake") is None
    method, path, body, _ = connection.request.call_args.args
    assert (method, path) == ("PUT", f"/repos/{m.REPOSITORY}/pulls/246/merge")
    assert json.loads(body) == dict(sha=HEAD, merge_method="merge")
    assert connection.request.call_count == 1
