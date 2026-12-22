"""Read-only comparison for the isolated per-Mac mode experiment. No CLI."""
from dataclasses import dataclass
from pathlib import Path
import stat
from typing import Optional


@dataclass(frozen=True)
class ModeTarget:
    """Trusted fixture configuration, supplied independently of a confirmation."""
    root: Path
    host: str
    repo: str
    github: str
    argv: tuple

    def setting(self):
        names = {"verify-mode": ("VERIFY_MODE_FILE", "verify.mode"),
                 "ci-stale": ("CI_STALE_MODE_FILE", "ci-stale.mode"),
                 "parallel": ("PAR_MODE_FILE", "parallel.mode")}
        if (not self.root.is_absolute() or not self.host or not self.repo or not self.github
                or type(self.argv) is not tuple or len(self.argv) < 4
                or self.argv[:2] != ("--repo", self.repo) or self.argv[2] not in names
                or not all(type(arg) is str and arg for arg in self.argv)):
            raise ValueError("expected a fixed per-Mac mode command")
        field, filename = names[self.argv[2]]
        return field, self.root / filename

    def current(self, engine):
        field, path = self.setting()
        if (engine.FACTORY != self.root or getattr(engine, field) != path
                or engine.host() != self.host or engine.CTX.REPO_NAME != self.repo
                or engine.CTX.GH_REPO != self.github or tuple(engine.sys.argv[1:]) != self.argv
                or not engine.owner_terminal() or engine._OWNER_GRANT["job"] is not None):
            raise ValueError("unexpected mode destination or caller")
        feature = {"verify-mode": "verify", "ci-stale": "ci_stale"}.get(self.argv[2])
        if feature and not engine.feature(feature):
            raise ValueError("mode disabled for this profile")
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("expected an ordinary mode file")
        return path.read_bytes()


@dataclass(frozen=True)
class ModeChange:
    target: ModeTarget
    previous: Optional[bytes]
    replacement: bytes

    def check(self, engine, staged):
        if self.target.current(engine) != self.previous or staged.read_bytes() != self.replacement:
            raise ValueError("mode changed during confirmation")
        # The native dispatcher chooses today's date only for a new parallel
        # activation or an implicit verify gate. Reject a midnight rollover.
        args = self.target.argv[2:]
        activating = args[:2] == ("parallel", "on") and engine.par_mode()[0] != "on"
        if args == ("verify-mode", "gate") or activating:
            if self.replacement.split()[-1] != engine.dt.date.today().isoformat().encode():
                raise ValueError("effective date changed")
