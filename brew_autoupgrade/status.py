"""Summarize launchd and the latest logged pass."""

from __future__ import annotations

import datetime as dt
import plistlib
import re
import shutil
import textwrap
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo


def _timezone() -> str:
    localtime = Path("/etc/localtime")
    try:
        with localtime.open("rb") as source:
            zoneinfo = ZoneInfo.from_file(source)
    except (OSError, ValueError):
        return "system time zone unavailable"
    offset = dt.datetime.now(zoneinfo).strftime("%z")
    utc = f"UTC{offset[:3]}:{offset[3:]}"
    zone = localtime.resolve().as_posix().partition("/zoneinfo/")[2]
    return f"{zone}, {utc}" if zone else utc


def _schedule(plist: Path) -> str:
    try:
        interval = plistlib.loads(plist.read_bytes())["StartCalendarInterval"]
        hour, minute = interval["Hour"], interval["Minute"]
    except (OSError, ValueError, plistlib.InvalidFileException, KeyError, TypeError):
        return "unknown"
    if type(hour) is not int or type(minute) is not int or not (hour in range(24) and minute in range(60)):
        return "unknown"
    return f"daily at {hour:02d}:{minute:02d} ({_timezone()})"


_STAMP = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)([+-]\d{4})? (.*)$")
_START = "=== start ==="
_DONE = "=== done ==="
_LOCK = "another run holds the lock; exiting"
_ERROR = "error:"
_CASK_LIST_ERROR = "error: cannot list outdated casks:"
_BREW_FAILURE = re.compile(r"[^:]+: (exited -?\d+|timed out after \d+s|could not start|did not print JSON)(?=:|$)")
_EMPTY = "no outdated casks"
_NONE_ALLOWED = "no outdated cask passed the safety gate"
_STEP_START = re.compile(r"--- ([a-z][a-z -]*): (.+)")
_STEP_EXIT = re.compile(r"--- ([a-z][a-z -]*) exit=(-?\d+)")
_STEP_TIMEOUT = re.compile(r"--- ([a-z][a-z -]*) timed out after \d+(?:\.\d+)?s; killing process group")
_ANSI_COLOR = re.compile(r"\x1b\[[0-9;]*m")
_MISE_PHASE = "mise checking tracked configs"


@dataclass
class _Step:
    label: str
    started: str = ""
    ended: str = ""
    code: int | None = None
    timeout: str = ""
    mise_upgrade: bool = False
    bump: bool = False
    output: list[str] = field(default_factory=list)


_CONFIG_ERROR = re.compile(
    r"error: (?:could not load configuration:.*|"
    r".+/config\.json (?:is not valid JSON:.*|must contain a JSON object)|"
    r"post_upgrade_commands (?:must be a list of argv arrays|entries must be lists of strings|"
    r"entry must be non-empty argv:.*))"
)
_UPDATE = "--- brew update: "


@dataclass
class _LoggedRun:
    lines: list[str] = field(default_factory=list)
    started: bool = False
    updated: bool = False
    finished: bool = False
    uncertain: bool = False


@dataclass
class _RunLog:
    owner: _LoggedRun = field(default_factory=_LoggedRun)
    waiting: int = 0
    candidate: str = ""
    standalone: str = ""

    def start(self, line: str, *, locked: bool) -> None:
        self.standalone = ""
        if locked:
            self.waiting = 0
            self.candidate = ""
        if locked or not self.owner.started or (self.owner.finished and not self.waiting):
            self.owner = _LoggedRun([line], started=True)
        else:
            # Older runners wrote start before attempting to acquire the lock.
            self.candidate = "" if self.waiting else line
            self.waiting += 1
            self.owner.lines.append(line)

    def lock_busy(self, line: str) -> None:
        if self.waiting:
            self.waiting -= 1
            self.owner.uncertain |= not self.owner.updated
        elif not self.owner.lines or self.owner.finished:
            self.standalone = line
            return
        self.owner.lines.append(line)

    def update(self) -> None:
        if self.waiting and (self.owner.updated or self.owner.finished):
            # Brew update is the first step run under the lock. The earlier
            # owner's trailing done and output stay with that owner.
            uncertain = not self.candidate or self.owner.uncertain
            self.owner = _LoggedRun([self.candidate] if self.candidate else [], started=True, uncertain=uncertain)
            self.waiting = 0
            self.candidate = ""
        elif self.waiting or self.owner.updated:
            self.owner.uncertain = True
        self.owner.updated = True

    def record(self, line: str, message: str) -> None:
        if message.startswith(_UPDATE):
            self.update()
        if self.owner.finished:
            if not message.startswith(_ERROR):
                return
            self.owner = _LoggedRun()
        self.standalone = ""
        self.owner.lines.append(line)
        if message == _DONE or (message.startswith(_ERROR) and not message.startswith(_CASK_LIST_ERROR)):
            self.owner.uncertain |= bool(self.waiting) and not self.owner.updated
            self.owner.finished = True


def _latest_run(lines: list[str]) -> _LoggedRun:
    log = _RunLog()
    for line in lines:
        match = _STAMP.match(line)
        if not match:
            if not log.owner.finished and not log.standalone:
                log.owner.lines.append(line)
            continue
        message = match[3]
        if message == _START:
            # The offset was introduced with start markers written under the lock.
            log.start(line, locked=match[2] is not None)
        elif message == _LOCK:
            log.lock_busy(line)
        elif _CONFIG_ERROR.fullmatch(message):
            log.standalone = line
        else:
            log.record(line, message)
    return _LoggedRun([log.standalone]) if log.standalone else log.owner


def latest(lines: list[str]) -> list[str]:
    """Return the retained log lines for the latest run or standalone failure."""
    return _latest_run(lines).lines


def _seconds(first: str, last: str) -> int:
    try:
        start = dt.datetime.fromisoformat(first)
        end = dt.datetime.fromisoformat(last)
    except ValueError:
        return -1
    if start.tzinfo is None and end.tzinfo is None:
        utc_start, utc_end = start.astimezone(dt.timezone.utc), end.astimezone(dt.timezone.utc)
        # A local clock time can occur twice or be skipped when the offset changes.
        if utc_start != start.replace(fold=1).astimezone(dt.timezone.utc):
            return -1
        if utc_end != end.replace(fold=1).astimezone(dt.timezone.utc):
            return -1
        start, end = utc_start, utc_end
    if (start.tzinfo is None) != (end.tzinfo is None):
        return -1
    return int((end - start).total_seconds())


def _duration(seconds: int) -> str:
    hours, remaining = divmod(seconds, 3600)
    minutes, seconds = divmod(remaining, 60)
    if hours:
        return f"{hours}h {minutes:02d}m {seconds:02d}s"
    if minutes:
        return f"{minutes}m {seconds:02d}s"
    return f"{seconds}s"


def _mise_bump(args: list[str]) -> bool:
    for arg in args:
        if arg == "--":
            break
        if arg == "--bump" or re.fullmatch(r"-[ginqvy]*[bl][bginlqvy]*", arg):
            return True
    return False


def _steps(records: list[tuple[str, str]]) -> list[_Step]:
    steps = []
    current = None
    for stamp, text in records:
        if match := _STEP_START.fullmatch(text):
            label = match[1]
            argv = match[2].split()
            mise = label == "post-upgrade command" and argv[1:2] == ["upgrade"] and argv[0].rsplit("/", 1)[-1] == "mise"
            current = _Step(label, started=stamp, mise_upgrade=mise, bump=mise and _mise_bump(argv[2:]))
            steps.append(current)
        elif (exit_match := _STEP_EXIT.fullmatch(text)) or (timeout_match := _STEP_TIMEOUT.fullmatch(text)):
            match = exit_match or timeout_match
            if current is None or current.label != match[1]:
                current = _Step(match[1])
                steps.append(current)
            if exit_match:
                current.ended, current.code = stamp, int(exit_match[2])
                current = None
            else:
                current.timeout = text
        elif current is not None and text.startswith("    "):
            current.output.append(_ANSI_COLOR.sub("", text[4:]))
    return steps


def _step_report(steps: list[_Step]) -> tuple[list[str], str]:
    warnings = []
    slowest = -1
    name = ""
    for step in steps:
        if step.timeout:
            warnings.append(f"Warning: {step.timeout}")
            # A historical runner logged its buffered output after the timeout marker.
            if step.mise_upgrade and any(re.match(rf"^{_MISE_PHASE}(?:\s|$)", line) for line in step.output):
                warnings.append(f"  Last known phase: {_MISE_PHASE}")
        elif step.code not in (None, 0):
            warnings.append(f"Warning: --- {step.label} exit={step.code}")
        if step.started and step.ended and (duration := _seconds(step.started, step.ended)) > slowest:
            slowest, name = duration, "mise upgrade" if step.mise_upgrade else step.label
    return warnings, f"Slowest step: {name} ({_duration(slowest)})" if name else ""


def _error_phase(text: str, *, started: bool) -> str:
    if text.startswith(_CASK_LIST_ERROR):
        detail = text[len(_CASK_LIST_ERROR) :].lstrip()
        match = _BREW_FAILURE.match(detail)
        return f"cannot list outdated casks ({match[1]})" if match else "cannot list outdated casks"
    if text.startswith("error: brew executable not found "):
        return "brew executable not found"
    if _CONFIG_ERROR.fullmatch(text) or not started:
        return "could not load configuration"
    return "run setup failed"


def _records(lines: list[str]) -> list[tuple[str, str]]:
    records: list[tuple[str, str]] = []
    for line in lines:
        if match := _STAMP.match(line):
            stamp, offset, message = match.groups()
            if records and message in (_START, _LOCK):
                continue
            if offset:
                stamp += f"{offset[:3]}:{offset[3:]}"
            records.append((stamp, message))
    return records


def _run(run: _LoggedRun, *, verbose: bool) -> list[str]:
    records = _records(run.lines)
    if not records:
        return ["Last run: unknown"]
    stamp, first = records[0]
    last, final = records[-1]
    steps = _steps(records)
    warnings, slowest = _step_report(steps)
    errors = [text for _, text in records if text.startswith(_ERROR)]
    warnings.extend(f"Warning: {text if verbose else _error_phase(text, started=first == _START)}" for text in errors)
    if first == final == _LOCK:
        warnings.append(f"Warning: {_LOCK}")
    complete = final == _DONE and all(step.started and step.ended for step in steps)
    if run.uncertain:
        return ["Last run: unknown — incomplete (ambiguous run markers)"]
    if first != _START and not (len(records) == 1 and (errors or first == _LOCK)):
        result = "incomplete (missing start)"
        stamp = "unknown"
    elif warnings:
        result = "failed"
    else:
        result = "succeeded" if complete else "incomplete"
    if first == _START and (complete or final.startswith(_ERROR)) and (elapsed := _seconds(stamp, last)) >= 0:
        result += f" ({_duration(elapsed)} total)"
    output = [f"Last run: {stamp} — {result}", *warnings]
    if slowest:
        output.append(slowest)
    output.extend(_packages(steps, verbose=verbose))
    output.extend(_skips(records, verbose=verbose))
    output.extend(_mise_notes(steps))
    return output


_SKIP_TARGET = re.compile(
    r"^((?:installed receipt: )?(app|binary|command wrapper) target) "
    r"(?!is not a (?:\.app bundle|bare name)$).*"
)


def _skip_target_reason(match: re.Match[str]) -> str:
    # A legacy logger could split the reason at a newline inside the target.
    directory = "Applications" if match[2] == "app" else "the Homebrew bin directory"
    return f"{match[1]} is outside {directory}"


def _skips(records: list[tuple[str, str]], *, verbose: bool) -> list[str]:
    groups: dict[str, list[str]] = {}
    output = []
    for _, text in records:
        if text == _EMPTY:
            output.append("No outdated casks")
        elif text == _NONE_ALLOWED:
            output.append("All outdated casks skipped" if groups else "No casks selected (legacy log)")
        elif text.startswith("skip "):
            token, _, reason = text[5:].partition(": ")
            if not verbose:
                reason = _SKIP_TARGET.sub(_skip_target_reason, reason)
            label = {
                "auto_updates app updates itself": "App handles its own updates",
                "pinned by the user": "Version pinned by user",
                "artifact type artifact needs manual review": "Manual review required for Homebrew `artifact`",
            }.get(reason, reason or "Reason not recorded")
            groups.setdefault(label, []).append(token)
    if groups:
        output.append("Skipped casks:")
        automatic = ("App handles its own updates", "Version pinned by user")
        ordered = sorted(groups, key=lambda reason: reason in automatic)
        output.extend(f"  {reason}: {', '.join(groups[reason])}" for reason in ordered)
    return output


def _mise_notes(steps: list[_Step]) -> list[str]:
    timed_out: dict[str, None] = {}
    unchecked: dict[str, None] = {}
    for line in (line for step in steps if step.mise_upgrade for line in step.output):
        match = re.match(r"^mise\s+WARN\s+(.+)", line)
        if not match:
            continue
        detail = re.fullmatch(r"Error getting latest version for (\S+): (.+)", match[1])
        if detail:
            target = timed_out if "timed out" in detail[2] else unchecked
            target[detail[1]] = None
        elif group := re.fullmatch(r"Could not check \d+ tools? for updates: (.+)", match[1]):
            unchecked.update(dict.fromkeys(group[1].split(", ")))
    notes = []
    if timed_out:
        notes.append(f"mise: Update check timed out for {', '.join(timed_out)}")
    remaining = [tool for tool in unchecked if tool not in timed_out]
    if remaining:
        notes.append(f"mise: Update check failed for {', '.join(remaining)}")
    return notes


_VERSION_CHANGE = r"\S+ (?:->|→) \S+"
_BREW_UPGRADE = re.compile(rf"==> Upgrading (?:Cask )?([\w@+./-]+)(?: ({_VERSION_CHANGE}))?")
_INSTALL_BADGE = r"(?:.*?  )?"
_FORMULA_INSTALLED = re.compile(
    _INSTALL_BADGE + r"/(?:[^/:\x00-\x1f]+/)*Cellar/([^/\s]+)/([^/\s:]+): "
    r"(?:[\d,]+ files?, )?\d+(?:\.\d+)? ?[KMGT]?B(?:, built in .+)?",
)
_CASK_INSTALLED = re.compile(_INSTALL_BADGE + r"([\w@+./-]+) was successfully (?:upgraded|installed)[.!]")
_BREW_SUMMARY = re.compile(r"==> Upgraded ([1-9]\d*) (?:(?:requested )?outdated packages?|dependents?)")
_BREW_SUMMARY_ROW = re.compile(r"([\w@+./-]+)[ \t]+(?:(\S+)[ \t]+->[ \t]+)?(latest HEAD|\S+)")
_MISE_HEADER = re.compile(r"Upgraded ([1-9]\d*) tools?:")
_MISE_VERSION = re.compile(rf"  ([\w:@+./-]+) ({_VERSION_CHANGE})")


def _brew_packages(step: _Step) -> dict[str, str]:
    pending: dict[str, str] = {}
    confirmed: dict[str, str] = {}
    current = ""
    for raw in step.output:
        line = raw.strip()
        if match := _BREW_UPGRADE.fullmatch(line):
            current = match[1]
            pending[current] = match[2] or ""
        elif line.startswith("==> Upgrading "):
            current = ""
        elif current and re.fullmatch(_VERSION_CHANGE, line):
            pending[current] = line
        elif current and _brew_confirmed(step.label, line, current, pending[current]):
            confirmed[current] = pending[current]
    packages = pending if step.code == 0 else confirmed
    packages.update(_brew_summary(step.output))
    return packages


def _brew_summary(lines: list[str]) -> dict[str, str]:
    upgraded: dict[str, str] = {}
    pending: dict[str, str] = {}
    remaining = 0
    for raw in lines:
        line = raw.strip()
        if match := _BREW_SUMMARY.fullmatch(line):
            pending.clear()
            remaining = int(match[1])
        elif remaining and (match := _BREW_SUMMARY_ROW.fullmatch(line)):
            old, new = match[2], match[3]
            pending[match[1]] = f"{old} -> {new}" if old else new
            remaining -= 1
            if not remaining:
                upgraded.update(pending)
        else:
            remaining = 0
    return upgraded


def _brew_confirmed(label: str, line: str, name: str, change: str) -> bool:
    if label == "brew upgrade casks":
        return bool((match := _CASK_INSTALLED.fullmatch(line)) and match[1] == name)
    if not (match := _FORMULA_INSTALLED.fullmatch(line)) or match[1] != name.rsplit("/", 1)[-1]:
        return False
    return not change or match[2] == change.rsplit(maxsplit=1)[-1]


def _mise_packages(lines: list[str]) -> dict[str, str]:
    upgraded: dict[str, str] = {}
    pending: dict[str, str] = {}
    remaining = 0
    for line in lines:
        if match := _MISE_HEADER.fullmatch(line.strip()):
            pending.clear()
            remaining = int(match[1])
        elif line.startswith(("mise Newer versions are available", "Run `mise outdated --bump`")):
            remaining = 0
        elif remaining and (match := _MISE_VERSION.fullmatch(line.rstrip())):
            pending[match[1]] = match[2]
            remaining -= 1
            if not remaining:
                upgraded.update(pending)
    return upgraded


_BREW_SOURCES = {"brew upgrade formulae": "Homebrew formulae", "brew upgrade casks": "Homebrew casks"}


def _packages(steps: list[_Step], *, verbose: bool) -> list[str]:
    upgraded: dict[tuple[str, str], str] = {}
    for step in steps:
        if source := _BREW_SOURCES.get(step.label):
            packages = _brew_packages(step)
        elif step.mise_upgrade and step.code == 0 and not step.bump:
            source, packages = "mise", _mise_packages(step.output)
        else:
            continue
        upgraded.update(((source, name), version) for name, version in packages.items())
    if not upgraded:
        return []
    groups: dict[str, list[str]] = {}
    multiple_sources = len({source for source, _ in upgraded}) > 1
    for (source, name), version in upgraded.items():
        label = f"Upgraded ({source})" if multiple_sources else "Upgraded"
        groups.setdefault(label, []).append(f"{name} ({version})" if verbose and version else name)
    return [f"{label}: {', '.join(names)}" for label, names in groups.items()]


def summary(raw: str, plist: Path, lines: list[str], *, verbose: bool = False) -> str:
    """Keep launchd's exit status separate from manual runs in the shared log."""
    state = re.search(r"^\s*state = (.+)$", raw, re.MULTILINE)
    code = re.search(r"last exit code = (-?\d+)", raw)
    current = state[1] if state else "not loaded or unavailable"
    if current == "not running":
        current = "idle"
    output = [f"Job: {current}", f"Schedule: {_schedule(plist)}"]
    if code and int(code[1]):
        output.append(f"Warning: last launchd exit code {code[1]}")
    output.extend(_run(_latest_run(lines), verbose=verbose))
    width = max(1, shutil.get_terminal_size(fallback=(100, 24)).columns)
    indent = "    "
    if width <= len(indent):
        indent = ""
    return "\n".join(textwrap.fill(line, width, subsequent_indent=indent, break_on_hyphens=False) for line in output)
