import json
from datetime import datetime, timezone
from unittest.mock import Mock

import pytest

from scripts import merge_once as m

BASE, HEAD, MERGE, TREE, TIP = (c * 40 for c in "abcde")
NOW = datetime(2027, 1, 1, tzinfo=timezone.utc)


@pytest.mark.parametrize("case", """
ok eof interrupt state digest stopped disabled hold wrong_pr wrong_base wrong_head malformed replay changed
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
    second = dict(changed=finish.replace(HEAD, TIP), late="STOP", eof=EOFError(), interrupt=KeyboardInterrupt())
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

    def after_merge():
        return prompt.call_count == 2

    def inspect(*args):
        if after_merge() and case in (*ci, "digest"):
            return {**ci, case: ci.get(case, 0) + 1}
        return ci

    monkeypatch.setattr(m.gate.ci, "inspect", inspect)
    policy = dict(id=m.RULESET, source=m.REPOSITORY, target="branch", enforcement="active",
                  bypass_actors=[])
    checks = dict(strict_required_status_checks_policy=True, required_status_checks=[
        dict(context="PR Validation Gate", integration_id=15368)])
    scanning = dict(code_scanning_tools=[] if case == "codeql" else [
        dict(tool="CodeQL", security_alerts_threshold="high_or_higher", alerts_threshold="errors")])
    rules = [dict(type=k, parameters=v, ruleset_source=m.REPOSITORY, ruleset_source_type="Repository",
                  ruleset_id=m.RULESET) for k, v in dict(pull_request={}, deletion={}, non_fast_forward={},
                  required_status_checks=checks, code_scanning=scanning).items()]
    pr = dict(state="open", draft=False, mergeable=True, mergeable_state="clean", auto_merge=None,
              user=dict(login="human" if case == "other" else "dependabot[bot]"),
              head=dict(sha=HEAD), base=dict(ref="develop", sha=BASE),
              merge_commit_sha=MERGE, merged=False)
    changes = dict(head=dict(head=dict(sha=TIP)), base=dict(base=dict(ref="develop", sha=TIP)),
                   merge=dict(merge_commit_sha=TIP), state=dict(state="closed"))
    send = Mock(return_value=dict(merged=True, sha=BASE if case == "response" else TIP))
    if case in ("lost", "external", "rejected"):
        send.side_effect = TimeoutError
    tips = iter([BASE if case == "rejected" else TIP, TIP])

    def get(path):
        if path.startswith("git/ref"):
            tip = TIP if after_merge() and case == "raced" else BASE
            return dict(object=dict(sha=next(tips) if send.called else tip))
        if path.startswith("rulesets"):
            if case == "api":
                raise OSError
            return dict(policy, bypass_actors=[1]) if after_merge() and case == "bypass" else policy
        if path == "rules/branches/develop":
            if after_merge() and case == "strict":
                checks["strict_required_status_checks_policy"] = False
            return [] if after_merge() and case == "missing" else rules
        if path == "pulls/246":
            if case in ("forbidden", "absent", "error"):
                raise OSError(dict(forbidden=403, absent=404, error=500)[case])
            if case == "swapped" and prompt.called:
                return dict(pr, head=dict(sha=TIP))
            if not send.called or case == "rejected":
                return dict(pr, **changes.get(case, {})) if after_merge() else pr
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
        return NOW.replace(minute=5) if case == "elapsed" and after_merge() else NOW

    monkeypatch.setattr(m, "execute", lambda *args: execute(*args, clock=clock))
    if case == "interrupt":
        with pytest.raises(KeyboardInterrupt):
            m.run_once(246, BASE, "read", writer)
        assert after_merge()
        writer.assert_not_called()
        send.assert_not_called()
        return
    status = m.run_once(246, BASE, "read", writer)
    if case in first or case == "disabled":
        m.gate.evaluate.assert_not_called()
    if case in second or case in changes or case in (*ci, "digest", "elapsed", "strict", "bypass", "missing", "raced"):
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
