"""Run inside ./run-tests.sh. Compare a shadow grant with the real resolve request."""
import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "plugin"))
sys.path.insert(0, str(Path.cwd()))  # the temporary runtime and its fake Linear fixtures
from test_owner_grant import signer  # noqa: F401
from test_resolve import F, RESOLVE, call, esc, jobs, prompts  # noqa: F401


@pytest.mark.parametrize("prefix", [[], ["--repo", "nous"]])
def test_resolve_shadow(signer, esc, jobs, monkeypatch, prefix):
    note = jobs / "note.md"
    note.write_text("Synthetic approval note.")
    argv = [*prefix, "resolve", "j", *RESOLVE, "--note", str(note)]
    monkeypatch.setattr(sys, "argv", ["factory", *argv])
    asked = prompts(monkeypatch)  # fake the OS authentication, never call sudo
    original = F.is_owner
    seen = []

    def context():
        d = esc.get("j")
        return {"argv": sys.argv[1:], "repo": F.job_repo(d), "job": d["id"], "linear": d["linear"],
                "phase": d["phase"], "rev": d["rev"], "head": d["pushed_head"], "details": asked[0],
                "state_sha256": hashlib.sha256(json.dumps(d, sort_keys=True).encode()).hexdigest()}

    def shadow(d, *lines):
        accepted = original(d, *lines)
        if accepted and not F._OWNER_GRANT["job"]:
            # Resolve has validated the inputs and nothing has been written.
            assert not esc.events and len(asked) == 1
            assert "note sha256 " + hashlib.sha256(note.read_bytes()).hexdigest() in asked[0]
            grant = signer.issue(context(), lambda text: True)
            seen.append(grant["nonce"])
            esc.docs["j"]["round"] += 1
            with pytest.raises(ValueError, match="signature"):
                signer.redeem(context(), grant)
            esc.docs["j"]["round"] -= 1
            signer.redeem(context(), grant)
            with pytest.raises(ValueError, match="redeemed"):
                signer.redeem(context(), grant)
        return accepted

    monkeypatch.setattr(F, "is_owner", shadow)
    # main() selects the repository before dispatch. is_owner still sees the raw argv.
    assert call(F.dispatch, F.repo_flag(argv)) == 0
    assert esc.events == ["waive", "comment", "answers", "reopen", "label"]
    assert len(seen) == len(asked) == 1 and F._OWNER_GRANT["job"] is None
