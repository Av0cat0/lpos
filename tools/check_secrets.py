"""Fail when a tracked file looks like it holds a secret or a private data file:  python tools/check_secrets.py

Scans every file git tracks (so ignored files such as .env and data/jobradar.db are out of scope, but a tracked one is a failure).
Deliberately simple and local: no third-party service sees the code. A line may carry `secret-scan: ignore` when a match is
a harmless example. This guards a PUBLIC repository; it is not a substitute for not putting secrets there.
"""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FORBIDDEN_NAMES = re.compile(r"(^|/)(\.env|\.env\.(?!example$)[^/]+|id_rsa|id_ed25519|credentials\.json|.*\.pem|.*\.p12|.*\.pfx|.*\.key)$|\.(db|sqlite3?)(-wal|-shm)?$", re.I)
PATTERNS = {
    "private key": re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY"),
    "AWS access key": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "GitHub token": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})\b"),
    "Anthropic key": re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}"),
    "API key (sk-...)": re.compile(r"\bsk-[A-Za-z0-9]{32,}\b"),
    "Slack token": re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"),
    "Google API key": re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"),
    "JSON web token": re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),
    "assigned secret": re.compile(r"""(?i)\b(?:api[_-]?key|secret|passw(?:or)?d|token|auth)\w*\s*[:=]\s*['"][^'"\s]{16,}['"]"""),
}
SKIP_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf", ".zip", ".woff", ".woff2"}
MAX_BYTES = 2_000_000


def tracked_files():
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
    return [p for p in out.decode("utf-8").split("\0") if p]


def scan(files, root=ROOT):
    """[(path, line number or 0, what)] for everything suspicious."""
    problems = []
    for rel in files:
        if FORBIDDEN_NAMES.search(rel.replace("\\", "/")):
            problems.append((rel, 0, "a file that must not be tracked (secrets or private data)"))
            continue
        path = Path(root) / rel
        if path.suffix.lower() in SKIP_SUFFIXES or not path.is_file() or path.stat().st_size > MAX_BYTES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for n, line in enumerate(text.splitlines(), 1):
            if "secret-scan: ignore" in line:
                continue
            for what, rx in PATTERNS.items():
                if rx.search(line):
                    problems.append((rel, n, what))
    return problems


def main():
    problems = scan(tracked_files())
    for rel, n, what in problems:
        print(f"{rel}{':' + str(n) if n else ''}: {what}")
    if problems:
        print(f"\n{len(problems)} problem(s). Remove the secret (and rotate it: it is in the git history), or add `secret-scan: ignore` to a harmless example.")
        return 1
    print("No secrets found in tracked files.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
