"""Decide which outdated casks can be upgraded without a person watching.

The rules follow nanobrew's cask upgrade gate (src/cask/upgrade.zig,
unsupportedReason), tightened for an unattended job: only official taps,
only checksummed downloads, and only artifacts and uninstall directives
that cannot write outside the cask's own files or run a script.

Every check is fail-closed. A cask this module does not understand is
skipped with a reason, never upgraded on the assumption that the unknown
part is harmless.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

DOWNLOAD_SUFFIXES = (".dmg", ".zip", ".tar.gz", ".tgz", ".tar.xz")
PAYLOAD_ARTIFACTS = frozenset({"app", "binary", "command_wrapper"})
IGNORED_ARTIFACTS = frozenset({"uninstall", "zap", "target"})
# Uninstall directives that only touch the cask's own bundle or the user's
# login items, and do nothing dangerous during an upgrade. `launchctl` is
# allowed separately after its service name is checked. Everything else -
# pkgutil, kext, script, early_script, delete, trash, rmdir - is rejected.
ALLOWED_UNINSTALL_DIRECTIVES = frozenset({"quit", "signal", "login_item"})
APP_TARGET_ROOTS = ("/Applications/", "~/Applications/", "$APPDIR/")
SINGLE_BINARY_COUNTS = {"app": 0, "binary": 1, "command_wrapper": 0}
# brew's own package name pattern, minus a leading dash: a token starting
# with "-" would be read by brew as a command-line flag. \A..\Z rather than
# ^..$ so a trailing newline cannot slip through and reach the log.
TOKEN_RE = re.compile(r"\A[A-Za-z0-9_+.@][A-Za-z0-9_+\-.@]*\Z")
# A launchctl service name becomes a path segment under LaunchAgents and a
# regex in brew's wildcard lookup, so only plain identifiers are allowed.
LAUNCHCTL_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._+-]*\Z")
# A command wrapper is written into a bash script by brew inside double
# quotes; these characters would end the quoted string and run a command.
SCRIPT_META = frozenset('"`$\\\n\r\0')
# Path placeholders brew substitutes before writing the script; a `$` is
# expected only as part of one of these.
SCRIPT_PLACEHOLDERS = ("$APPDIR", "$HOMEBREW_PREFIX", "$HOMEBREW_CELLAR", "/$HOME")

Cask = dict[str, Any]

# Receipt artifact kinds brew never acts on during an upgrade: it passes an
# empty zap list, so a zap stanza recorded in the receipt cannot run.
RECEIPT_NEVER_RUN_ARTIFACTS = frozenset({"zap"})

# Receipt artifact kinds brew only removes from its own directories during an
# upgrade. They are safe as long as every path they carry is a single path
# component: brew resolves such a name under its own directory, while an
# absolute or `~` target, or one with a separator, lands anywhere.
# generate_completions_from_executable is deliberately absent: brew runs its
# install phase with the recorded command when an upgrade is rolled back.
RECEIPT_REMOVAL_ARTIFACTS = frozenset(
    {
        "font",
        "manpage",
        "bash_completion",
        "zsh_completion",
        "fish_completion",
        "pwsh_completion",
    }
)

# Distinguishes "the caller did not supply a receipt" from "the receipt
# exists but could not be parsed", which are handled differently.
NO_RECEIPT = object()


@dataclass(frozen=True)
class GateContext:
    """Machine facts the gate needs, all obtained from brew at run time."""

    official_taps: frozenset[str]
    caskroom: str

    @property
    def prefix(self) -> str:
        """Homebrew prefix, derived from the caskroom path brew reported."""
        return self.caskroom.rstrip("/").rsplit("/", 1)[0]


@dataclass(frozen=True)
class Skipped:
    """An outdated cask left out of the unattended upgrade, and why."""

    token: str
    reason: str


@dataclass(frozen=True)
class Selection:
    """Outdated casks split into upgradable tokens and skipped entries."""

    allowed: tuple[str, ...]
    skipped: tuple[Skipped, ...]


def _component(value: object) -> bool:
    """True for a single safe path component.

    `~` is rejected too: brew expands a leading tilde to the home directory
    instead of resolving it under the directory it meant.
    """
    return (
        isinstance(value, str)
        and value not in ("", ".", "..", "~")
        and not value.startswith("~")
        and not set(value) & set("/\\\0")
    )


def _relative(value: object) -> bool:
    """True for a relative path whose parts are all safe components."""
    if not isinstance(value, str) or not value or value[0] in "/$":
        return False
    return all(_component(part) for part in value.split("/"))


def _items(value: object) -> list[object]:
    """Normalise a stanza value that may be a single item or a list."""
    return value if isinstance(value, list) else [value]


def _inside(path: str, root: str) -> bool:
    """True when path is strictly below root and has no traversal segment."""
    root = root.rstrip("/")
    return bool(root) and path.startswith(root + "/") and ".." not in path.split("/")


def _in_payload(value: object, context: GateContext, token: str, app_targets: tuple[str, ...]) -> bool:
    """True when the path points inside this cask's staged payload or its apps.

    Local `brew info` expands $APPDIR and $HOMEBREW_PREFIX to absolute paths,
    while the API JSON keeps the placeholders, so both spellings are accepted.
    The caskroom root alone is not enough: another cask's payload is not
    covered by this cask's checksum.
    """
    if not isinstance(value, str) or not value:
        return False
    if _relative(value):
        return True
    # $APPDIR is the app directory itself, so a relative path below it is as
    # contained as the app targets checked below.
    if value.startswith("$APPDIR/"):
        return _relative(value[len("$APPDIR/") :])
    if value.startswith("$HOMEBREW_PREFIX/Caskroom/"):
        rest = value[len("$HOMEBREW_PREFIX/Caskroom/") :]
        return rest.startswith(token + "/") and _relative(rest)
    if _inside(value, f"{context.caskroom}/{token}"):
        return True
    return any(_inside(value, target) for target in app_targets)


def _inline_targets(value: object) -> list[object]:
    """Return the inline target options carried inside an artifact's value list.

    brew serialises `app "Lark.app", target: "Feishu.app"` as
    `["Lark.app", {"target": "Feishu.app"}]`, and the installed receipt keeps
    that shape without a top-level target key.
    """
    return [item["target"] for item in _items(value) if isinstance(item, dict) and "target" in item]


def _app_target_ok(text: str) -> bool:
    """True when brew resolves this app target under an Applications root.

    brew expands a leading `~` to the home directory instead of resolving it
    under the app directory, so `~/evil.app` would land in `$HOME`.
    """
    if text.startswith(APP_TARGET_ROOTS):
        return True
    return _relative(text) and text.split("/", 1)[0] != "~"


def _app_targets(artifacts: list[object]) -> tuple[str, ...]:
    """Return the .app targets declared by this cask, inline or not.

    A relative target such as `target: "Feishu.app"` resolves under the app
    directory, so both Applications roots are added for it. A `~` target is
    skipped: it resolves to the home directory, not to an app directory.
    """
    targets: list[str] = []
    for entry in artifacts:
        if not isinstance(entry, dict) or not isinstance(entry.get("app"), list):
            continue
        candidates = [entry.get("target"), *_inline_targets(entry["app"])]
        for candidate in candidates:
            if not isinstance(candidate, str) or not candidate:
                continue
            if candidate.startswith("/"):
                targets.append(candidate)
            elif _relative(candidate) and candidate.split("/", 1)[0] != "~":
                targets.extend(f"{root}{candidate}" for root in APP_TARGET_ROOTS if root.endswith("/"))
    return tuple(targets)


def _launchctl_name_ok(value: object) -> bool:
    """True for launchctl service names that cannot escape LaunchAgents.

    brew expands a `*` in the name into a regex over every running service
    and removes each match, so wildcards are rejected here.
    """
    names = _items(value)
    return bool(names) and all(isinstance(name, str) and LAUNCHCTL_RE.match(name) for name in names)


def _skip_uninstall(value: object) -> str | None:
    """Return a reason when the uninstall stanza could touch files or run code.

    `quit` and `signal` are inert on the upgrade path: the cask step passes
    --no-quit, and brew skips `signal` unless the stanza asks for `on_upgrade`,
    which is not an allowed directive here. Their values are therefore not
    restricted further — real casks use wildcards such as `com.x.*` there.
    `launchctl` does run, so its names are checked.
    """
    disallowed: set[str] = set()
    for entry in _items(value):
        if not isinstance(entry, dict):
            return "uninstall stanza is not a mapping"
        for directive, argument in entry.items():
            if directive in ALLOWED_UNINSTALL_DIRECTIVES:
                continue
            if directive == "launchctl" and _launchctl_name_ok(argument):
                continue
            disallowed.add(directive)
    if not disallowed:
        return None
    return f"uninstall uses {', '.join(sorted(disallowed))}"


def _skip_app(value: object, targets: list[object]) -> str | None:
    """Return a reason when an app artifact could land outside Applications."""
    # A stanza may carry an inline target option next to the app name, as in
    # `app "Lark.app", target: "Feishu.app"`; only the names are paths.
    names = [item for item in _items(value) if isinstance(item, str)]
    if not names:
        return "app artifact without a source"
    for app in names:
        if not _relative(app) or not app.endswith(".app"):
            return "app path is not a relative .app bundle"
    for target in targets:
        if target is None:
            continue
        text = str(target)
        if not text.endswith(".app") or ".." in text.split("/"):
            return "app target is not a .app bundle"
        # A relative target such as `target: "Feishu.app"` resolves under the
        # app directory, which is one of the allowed roots; a `~` target
        # resolves to the home directory instead.
        if not _app_target_ok(text):
            return f"app target {text} is outside Applications"
    return None


def _skip_link_target(text: str, context: GateContext, kind: str) -> str | None:
    """Return a reason when a link would be created outside the bin directories.

    Shared by `binary` and `command_wrapper`: both make a symlink whose
    target is a path brew writes without further checks.
    """
    if "/" not in text:
        return None if _component(text) else f"unsafe {kind} target"
    if ".." in text.split("/"):
        return f"unsafe {kind} target"
    if text.startswith("$HOMEBREW_PREFIX/bin/") or _inside(text, f"{context.prefix}/bin"):
        return None
    return f"{kind} target {text} is outside the Homebrew bin directory"


def _skip_binary(
    value: object, targets: list[object], context: GateContext, token: str, app_targets: tuple[str, ...]
) -> str | None:
    """Return a reason when a binary links something the upgrade cannot roll back."""
    sources = [item for item in _items(value) if isinstance(item, str)]
    if not sources:
        return "binary artifact without a source"
    for source in sources:
        if not _in_payload(source, context, token, app_targets):
            return "binary source outside the cask payload"
    for target in targets:
        if target is not None:
            reason = _skip_link_target(str(target), context, "binary")
            if reason:
                return reason
    return None


def _skip_wrapper(
    value: object, targets: list[object], context: GateContext, token: str, app_targets: tuple[str, ...]
) -> str | None:
    """Return a reason when a command wrapper could write a script or link elsewhere.

    brew interpolates the executable and the env values into a bash script
    inside double quotes, so a `"`, a backtick, a `$` or a backslash would
    break out of the string; it also links the wrapper into the bin
    directory. An inline `content` script is rejected outright: it is not
    covered by the download checksum.
    """
    name, executable, content = "", "", ""
    env: object = None
    for item in _items(value):
        if isinstance(item, str):
            name = name or item
        elif isinstance(item, dict):
            executable = item.get("executable") or executable
            content = item.get("content") or content
            env = item.get("env", env)
    checks: list[tuple[bool, str]] = [
        (not _component(name), "unsafe command wrapper name"),
        (not content and not executable, "command wrapper has neither content nor executable"),
        (bool(content), "command wrapper carries an inline script"),
        (not _safe_in_script(executable), "command wrapper executable contains shell metacharacters"),
        (env is not None and not _safe_env(env), "command wrapper env contains shell metacharacters"),
        (
            not _in_payload(executable, context, token, app_targets),
            "command wrapper executable outside the cask payload",
        ),
    ]
    reason = next((reason for failed, reason in checks if failed), None)
    if reason:
        return reason
    for target in targets:
        if target is not None:
            reason = _skip_link_target(str(target), context, "command wrapper")
            if reason:
                return reason
    return None


def _safe_in_script(value: object) -> bool:
    """True for a string brew can put inside double quotes in a bash script.

    The path placeholders brew expands before writing the script are stripped
    first; they are the only reason a `$` is expected in a value.
    """
    if not isinstance(value, str) or not value:
        return False
    stripped = value
    for placeholder in SCRIPT_PLACEHOLDERS:
        stripped = stripped.replace(placeholder, "")
    return not (set(stripped) & SCRIPT_META)


def _safe_env(value: object) -> bool:
    """True when every env key and value is safe for brew's double-quoted script."""
    if not isinstance(value, dict):
        return False
    return all(isinstance(key, str) and key.isidentifier() and _safe_in_script(item) for key, item in value.items())


def _skip_identity(cask: Cask, context: GateContext) -> str | None:
    """Return a reason when the cask as a whole is not a candidate at all."""
    tap = cask.get("tap") or ""
    using = (cask.get("url_specs") or {}).get("using")
    sha = cask.get("sha256")
    checks: list[tuple[bool, str]] = [
        (bool(cask.get("auto_updates")), "auto_updates app updates itself"),
        (tap not in context.official_taps, f"tap {tap or 'unknown'} is not official"),
        (bool(cask.get("disabled")), "cask is disabled"),
        (bool(cask.get("deprecated")), "cask is deprecated"),
        (str(cask.get("version")) == "latest", "version :latest has no fixed checksum"),
        (not isinstance(sha, str) or sha in ("", "no_check"), "download has no checksum"),
        (bool((cask.get("depends_on") or {}).get("cask")), "depends on another cask"),
        (bool(using), f"download needs a {using} request"),
    ]
    return next((reason for failed, reason in checks if failed), None)


def _artifact_check(
    entry: object, context: GateContext, token: str, app_targets: tuple[str, ...]
) -> tuple[list[str], str | None]:
    """Check one artifact entry; return (payload artifact keys counted, skip reason)."""
    if not isinstance(entry, dict):
        return [], "unrecognised artifact entry"
    counted: list[str] = []
    for key, value in entry.items():
        if key in IGNORED_ARTIFACTS:
            if key == "uninstall":
                reason = _skip_uninstall(value)
                if reason:
                    return [], reason
            continue
        if key not in PAYLOAD_ARTIFACTS:
            return [], f"artifact type {key} needs manual review"
        # A target may sit at the entry level or inline in the value list;
        # the installed receipt keeps only the inline form.
        targets = [entry.get("target"), *_inline_targets(value)]
        if key == "app":
            reason = _skip_app(value, targets)
        elif key == "binary":
            reason = _skip_binary(value, targets, context, token, app_targets)
        else:
            reason = _skip_wrapper(value, targets, context, token, app_targets)
        if reason:
            return [], reason
        counted.append(key)
    return counted, None


def _download_url(cask: Cask) -> str:
    """Return the cask's download URL without its query string, lowercased."""
    return (cask.get("url") or "").split("?", 1)[0].lower()


def _is_extensionless(url: str) -> bool:
    """True when the last URL path segment has no file extension."""
    name = url.rsplit("/", 1)[-1]
    return bool(name) and "." not in name


def _skip_artifacts(cask: Cask, context: GateContext, token: str) -> str | None:
    """Return a reason when the cask's artifacts or download cannot be rolled back."""
    artifacts = cask.get("artifacts") or []
    app_targets = _app_targets(artifacts)
    counts = {"app": 0, "binary": 0, "command_wrapper": 0}
    for entry in artifacts:
        counted, reason = _artifact_check(entry, context, token, app_targets)
        if reason:
            return reason
        for key in counted:
            counts[key] += 1
    if sum(counts.values()) == 0:
        return "no app or binary artifact"
    url = _download_url(cask)
    if url.endswith(DOWNLOAD_SUFFIXES):
        return None
    # Only a download with no file extension is accepted here, and only when
    # it carries exactly one binary artifact; any other suffix is unknown.
    if _is_extensionless(url) and counts == SINGLE_BINARY_COUNTS:
        return None
    return "unknown download format"


def _removal_source_ok(value: object, key: str) -> bool:
    """True when brew resolves this removal artifact source inside its directory.

    brew takes `File.basename` of the source for the path it deletes, so a
    path is fine as long as its last component is a bare name. A `font` is a
    Moved artifact: brew also joins the source string onto the staged path,
    so an absolute path, a `~` or a `..` segment would point outside it. A
    manpage or completion is Symlinked and only unlinks the target, which
    brew derives from the basename unless the name starts with `_`; that one
    is used verbatim.
    """
    if not isinstance(value, str) or not value:
        return False
    if value.startswith("_"):
        return _component(value)
    if key == "font" and (value.startswith(("/", "~")) or ".." in value.split("/")):
        return False
    return _component(value.rsplit("/", 1)[-1])


def _removal_targets_ok(value: object, key: str, entry_target: object = None) -> bool:
    """True when every path a removal artifact carries stays in its directory.

    brew derives the path it deletes from the stanza's own arguments as well
    as from its `target` option. A bare name is resolved under brew's own
    directory, while a target with a separator or a `~` lands anywhere.
    """
    if entry_target is not None and not (isinstance(entry_target, str) and _component(entry_target)):
        return False
    for item in _items(value):
        if isinstance(item, dict):
            target = item.get("target")
            if target is not None and not (isinstance(target, str) and _component(target)):
                return False
        elif not _removal_source_ok(item, key):
            return False
    return True


def _skip_receipt_entry(entry: object, context: GateContext, token: str, app_targets: tuple[str, ...]) -> str | None:
    """Check one receipt artifact entry; return a skip reason or None.

    brew writes one artifact per entry with no entry-level target, so an
    entry-level target is only consulted when the entry carries a single
    artifact key; otherwise it belongs to the entry, not to this kind.
    """
    if not isinstance(entry, dict):
        return "installed receipt: unrecognised artifact entry"
    artifact_keys = [key for key in entry if key != "target"]
    checked: dict[str, object] = {}
    for key, value in entry.items():
        if key in RECEIPT_NEVER_RUN_ARTIFACTS:
            continue
        if key in RECEIPT_REMOVAL_ARTIFACTS:
            entry_target = entry.get("target") if len(artifact_keys) == 1 else None
            if not _removal_targets_ok(value, key, entry_target):
                return f"installed receipt: {key} target is not a bare name"
            continue
        checked[key] = value
    if not checked:
        return None
    _, reason = _artifact_check(checked, context, token, app_targets)
    return f"installed receipt: {reason}" if reason else None


def _skip_receipt(receipt: object, cask: Cask, context: GateContext, token: str) -> str | None:
    """Return a reason when the installed receipt records a dangerous artifact.

    brew runs the uninstall directives and the artifact removals recorded in
    the installed receipt during an upgrade, not the ones in the current tap
    definition, so the gate has to check both. The receipt's own app targets
    are what its binary sources were installed against.

    A zap stanza never runs on upgrade. The kinds in
    RECEIPT_REMOVAL_ARTIFACTS only remove a file brew placed in one of its
    own directories, so they pass when their targets are bare names. Every
    other kind is checked like the definition, so an unknown kind - including
    the uninstall step kinds, whose uninstall phase runs their commands -
    skips the cask.
    """
    if receipt is NO_RECEIPT:
        return None
    if receipt is None:
        return "installed receipt cannot be read"
    app_targets = _app_targets(cask.get("artifacts") or []) + _app_targets(receipt)
    for entry in receipt:
        reason = _skip_receipt_entry(entry, context, token, app_targets)
        if reason:
            return reason
    return None


def skip_reason(cask: Cask, context: GateContext, receipt: object = NO_RECEIPT) -> str | None:
    """Return why a cask is unsafe to upgrade unattended, or None when it is safe."""
    identity = _skip_identity(cask, context)
    if identity:
        return identity
    token = cask.get("token")
    if not isinstance(token, str) or not token:
        return "cask has no token"
    # An installer download is rejected on its URL alone: some casks wrap the
    # .pkg in a .dmg, so the artifact check below would otherwise only see the
    # pkg artifact for those.
    url = _download_url(cask)
    if url.endswith((".pkg", ".sh")):
        return "installer download cannot be rolled back"
    reason = _skip_artifacts(cask, context, token)
    if reason:
        return reason
    return _skip_receipt(receipt, cask, context, token)


def select(
    outdated: list[Cask],
    context: GateContext,
    receipts: dict[str, list[object] | None],
) -> Selection:
    """Split outdated cask records into safe tokens and skipped entries with reasons.

    `receipts` maps each token to the uninstall artifacts recorded in its
    installed receipt: a list, or None when the receipt could not be read.
    A token with no entry is checked against its definition only.
    """
    allowed: list[str] = []
    skipped: list[Skipped] = []
    for cask in outdated:
        token = cask.get("token")
        if not isinstance(token, str) or not token:
            skipped.append(Skipped("<no token>", "cask has no token"))
            continue
        if not TOKEN_RE.match(token):
            skipped.append(Skipped(token, "token is not a plain package name"))
            continue
        if cask.get("pinned"):
            skipped.append(Skipped(token, "pinned by the user"))
            continue
        reason = skip_reason(cask, context, receipts.get(token, NO_RECEIPT))
        if reason:
            skipped.append(Skipped(token, reason))
        else:
            allowed.append(token)
    return Selection(tuple(allowed), tuple(skipped))
