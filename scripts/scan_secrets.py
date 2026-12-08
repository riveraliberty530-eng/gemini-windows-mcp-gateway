#!/usr/bin/env python3
"""Automated sensitive-information & desensitization scanner for the repository.

Checks all tracked/plain files for:
- IPv4 addresses (excluding loopback 127.0.0.1 and 0.0.0.0)
- Private key headers (PEM / OpenSSH) & forbidden private key filenames
- Common API keys / tokens / JWTs / AWS keys
- Email addresses
- Windows absolute drive paths (e.g., C:\\..., D:\\..., E:\\..., F:\\...)
- Custom sensitive keyword patterns supplied via --keywords
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "dist", "build", ".pytest_cache", "_backups"}
SKIP_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".exe", ".dll", ".zip", ".pyc", ".woff", ".woff2"}
FORBIDDEN_KEY_EXTENSIONS = {".pem", ".key", ".p12", ".pfx"}

RULES: list[tuple[str, re.Pattern[str]]] = [
    (
        "ipv4_address",
        re.compile(r"\b(?!127\.0\.0\.1\b)(?!0\.0\.0\.0\b)(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b"),
    ),
    (
        "private_key_header",
        re.compile(r"-----BEGIN\s+(?:RSA|DSA|EC|OPENSSH|PGP|PRIVATE)\s+PRIVATE\s+KEY-----"),
    ),
    (
        "api_key_or_token",
        re.compile(
            r"\b(?:sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
            r"AIza[0-9A-Za-z\-_]{30,}|xox[baprs]-[0-9A-Za-z\-]{10,}|AKIA[0-9A-Z]{16}|"
            r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})\b"
        ),
    ),
    (
        "email_address",
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    ),
    (
        "windows_drive_path",
        re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/][^\s\"'`<>|]+"),
    ),
]


def scan_directory(root: Path, extra_keywords: list[str] | None = None) -> tuple[int, list[dict[str, object]]]:
    findings: list[dict[str, object]] = []
    scanned_files = 0
    keyword_patterns = [
        (f"keyword:{kw}", re.compile(re.escape(kw), re.IGNORECASE))
        for kw in (extra_keywords or [])
        if kw.strip()
    ]
    all_rules = RULES + keyword_patterns

    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue

        rel = path.relative_to(root).as_posix()
        if path.suffix.lower() in FORBIDDEN_KEY_EXTENSIONS or path.name in {".env", "config.json", "id_rsa", "id_ed25519"}:
            findings.append({"file": rel, "line": 0, "rule": "forbidden_secret_file", "match": path.name})
            scanned_files += 1
            continue

        if path.suffix.lower() in SKIP_EXTENSIONS:
            continue

        if rel == "scripts/scan_secrets.py":
            scanned_files += 1
            continue

        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue

        scanned_files += 1
        for line_no, line in enumerate(text.splitlines(), start=1):
            for rule_name, pattern in all_rules:
                for match in pattern.finditer(line):
                    findings.append(
                        {
                            "file": rel,
                            "line": line_no,
                            "rule": rule_name,
                            "match": match.group(0),
                        }
                    )

    return scanned_files, findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scan repository for leaked secrets, IPs, emails, and local paths.")
    parser.add_argument("target", nargs="?", default=".", help="Directory to scan.")
    parser.add_argument(
        "--keywords",
        nargs="*",
        default=[],
        help="Additional case-insensitive sensitive keywords to check.",
    )
    args = parser.parse_args(argv)

    root = Path(args.target).resolve()
    scanned_files, findings = scan_directory(root, extra_keywords=args.keywords)

    print(f"Scanned files: {scanned_files}")
    print(f"Total findings: {len(findings)}")
    if findings:
        for item in findings:
            print(f"[FAIL] {item['file']}:{item['line']} ({item['rule']}) -> {item['match']}")
        return 1

    print("[PASS] Zero sensitive findings detected.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
