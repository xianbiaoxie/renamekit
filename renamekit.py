#!/usr/bin/env python3
"""renamekit — safe batch renaming for creator assets.

Rename files from a template such as ``{date}_{scene}_{seq:03d}{ext}``.
The default mode is a dry run: it only prints the plan.  Nothing on disk
changes until ``--apply`` is passed (CLI) or :func:`apply_plan` is called
(API).

Safety rules
------------
* A plan is validated as a whole before anything is renamed.  If any
  target already exists, two sources map to the same target, or one
  file would overwrite another file in the batch, the entire plan is
  rejected and no file is touched.
* Files are renamed in place only.  A rendered name must be a plain
  file name — path separators are rejected, so a template can never
  move a file into another directory.
* :func:`apply_plan` re-validates the plan immediately before renaming
  and rolls back already-renamed files if a rename fails midway.

Only the Python standard library is used.  Requires Python 3.9+.

Template placeholders
---------------------
``{date}``       modification date, ``YYYY-MM-DD``
``{time}``       modification time, ``HHMMSS``
``{datetime}``   modification date and time, ``YYYYMMDD-HHMMSS``
``{year}`` / ``{month}`` / ``{day}``
                 parts of the modification date (zero-padded)
``{scene}``      the ``--scene`` value, or the parent folder name
``{parent}``     parent folder name
``{name}`` / ``{stem}``
                 original file name without its extension
``{filename}``   original file name including its extension
``{ext}``        original extension including the dot (``.jpg``),
                 or empty when the file has none
``{ext_no_dot}`` original extension without the dot (``jpg``)
``{seq}``        sequence number; supports format specs, e.g.
                 ``{seq:03d}`` -> ``007``.  ``{n}`` and ``{index}``
                 are aliases.

Literal braces can be written as ``{{`` and ``}}``.
"""

from __future__ import annotations

import argparse
import os
import string
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple, Union

__version__ = "0.1.0"

DEFAULT_TEMPLATE = "{date}_{scene}_{seq:03d}{ext}"

PathLike = Union[str, "os.PathLike[str]"]

# Names that are reserved on Windows; rejecting them keeps a batch
# portable when assets move between machines.
_WINDOWS_RESERVED = (
    {"con", "prn", "aux", "nul"}
    | {"com%d" % i for i in range(1, 10)}
    | {"lpt%d" % i for i in range(1, 10)}
)

_PLACEHOLDERS = frozenset(
    {
        "date",
        "time",
        "datetime",
        "year",
        "month",
        "day",
        "scene",
        "parent",
        "name",
        "stem",
        "filename",
        "ext",
        "ext_no_dot",
        "seq",
        "n",
        "index",
    }
)


class TemplateError(ValueError):
    """The template is invalid or renders an unsafe file name."""


class ConflictError(Exception):
    """The rename plan has conflicts; nothing may be renamed.

    ``conflicts`` holds one human-readable line per problem found.
    """

    def __init__(self, conflicts: Sequence[str]) -> None:
        self.conflicts: Tuple[str, ...] = tuple(conflicts)
        super().__init__(
            "refusing to rename; %d conflict(s):\n%s"
            % (len(self.conflicts), "\n".join("  - " + c for c in self.conflicts))
        )


@dataclass(frozen=True)
class PlannedRename:
    """One planned rename: ``source`` becomes ``target`` (same folder)."""

    source: Path
    target: Path

    @property
    def unchanged(self) -> bool:
        """True when the rendered name equals the current name."""
        return self.source.name == self.target.name


# --------------------------------------------------------------------------
# Template rendering
# --------------------------------------------------------------------------


def _validate_template(template: str) -> None:
    if not template:
        raise TemplateError("template must not be empty")
    try:
        parsed = list(string.Formatter().parse(template))
    except ValueError as exc:  # unbalanced braces
        raise TemplateError("invalid template %r: %s" % (template, exc)) from exc
    for _literal, field, _spec, _conversion in parsed:
        if field is None:
            continue
        if field == "" or field.isdigit():
            raise TemplateError(
                "positional placeholders like {} are not supported; "
                "use a named placeholder such as {seq:03d}"
            )
        if field not in _PLACEHOLDERS:
            raise TemplateError(
                "unknown placeholder {%s}; available: %s"
                % (field, ", ".join("{%s}" % name for name in sorted(_PLACEHOLDERS)))
            )


def _validate_rendered_name(name: str, template: str) -> str:
    if not name or name in (".", ".."):
        raise TemplateError(
            "template %r rendered an empty or invalid file name" % template
        )
    if "/" in name or "\\" in name or "\0" in name:
        raise TemplateError(
            "template %r rendered %r, which contains a path separator; "
            "renamekit renames in place and never moves files" % (template, name)
        )
    if name != name.strip() or name.endswith("."):
        raise TemplateError(
            "template %r rendered %r, which starts/ends with whitespace "
            "or ends with a dot (unsafe on some filesystems)" % (template, name)
        )
    stem = name.split(".", 1)[0].casefold()
    if stem in _WINDOWS_RESERVED:
        raise TemplateError(
            "template %r rendered %r, a reserved device name on Windows"
            % (template, name)
        )
    return name


def render_template(
    template: str,
    *,
    seq: int = 1,
    scene: str = "",
    parent: str = "",
    name: str = "",
    ext: str = "",
    when: Optional[datetime] = None,
) -> str:
    """Render ``template`` for one file and return the new file name.

    ``name`` is the original stem (no extension); ``ext`` may be given
    with or without the leading dot.  ``when`` defaults to now; during
    planning it is each file's modification time.
    """
    _validate_template(template)
    if ext and not ext.startswith("."):
        ext = "." + ext
    moment = when if when is not None else datetime.now().astimezone()
    values = {
        "date": moment.strftime("%Y-%m-%d"),
        "time": moment.strftime("%H%M%S"),
        "datetime": moment.strftime("%Y%m%d-%H%M%S"),
        "year": moment.strftime("%Y"),
        "month": moment.strftime("%m"),
        "day": moment.strftime("%d"),
        "scene": scene,
        "parent": parent,
        "name": name,
        "stem": name,
        "filename": name + ext,
        "ext": ext,
        "ext_no_dot": ext[1:] if ext.startswith(".") else ext,
        "seq": seq,
        "n": seq,
        "index": seq,
    }
    try:
        rendered = template.format(**values)
    except (ValueError, TypeError) as exc:
        # e.g. {seq:03s} or {date:%Y} — a format spec that does not fit
        # the placeholder's type.
        raise TemplateError(
            "cannot render template %r: %s" % (template, exc)
        ) from exc
    return _validate_rendered_name(rendered, template)


# --------------------------------------------------------------------------
# File collection
# --------------------------------------------------------------------------


def _normalize_extensions(
    extensions: Optional[Union[str, Iterable[str]]],
) -> Optional[frozenset]:
    """Return a set of lowercase extensions with dots, or None for all."""
    if extensions is None:
        return None
    if isinstance(extensions, str):
        extensions = [extensions]
    normalized = set()
    for entry in extensions:
        for part in str(entry).split(","):
            part = part.strip().casefold()
            if part.startswith("*."):
                part = part[1:]
            if not part:
                continue
            if not part.startswith("."):
                part = "." + part
            if part == "." or "/" in part or "\\" in part:
                raise ValueError("invalid extension filter: %r" % entry)
            normalized.add(part)
    return frozenset(normalized) if normalized else None


def _is_hidden(path: Path) -> bool:
    return path.name.startswith(".")


def collect_files(
    paths: Union[PathLike, Iterable[PathLike]],
    *,
    recursive: bool = False,
    extensions: Optional[Union[str, Iterable[str]]] = None,
    include_hidden: bool = False,
) -> List[Path]:
    """Collect the files to rename from files and/or directories.

    Directories contribute their immediate files, or every file below
    them when ``recursive`` is true (symlinked directories are never
    followed).  Hidden files and folders are skipped during directory
    scans unless ``include_hidden`` is true; a file named explicitly is
    always considered.  ``extensions`` (e.g. ``"jpg,png"`` or
    ``[".jpg", ".png"]``) filters case-insensitively.

    The result is de-duplicated and sorted by path, so sequence numbers
    are assigned in a stable, predictable order.
    """
    if isinstance(paths, (str, os.PathLike)):
        paths = [paths]
    wanted = _normalize_extensions(extensions)

    def keep(path: Path) -> bool:
        return wanted is None or path.suffix.casefold() in wanted

    found: List[Path] = []
    seen = set()

    def add(path: Path) -> None:
        key = os.path.normcase(os.path.abspath(str(path)))
        if key not in seen:
            seen.add(key)
            found.append(path)

    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            if recursive:
                for root, dirnames, filenames in os.walk(path):
                    # Prune in place: never descend into symlinked or
                    # (unless asked) hidden directories.
                    dirnames[:] = [
                        d
                        for d in dirnames
                        if not os.path.islink(os.path.join(root, d))
                        and (include_hidden or not d.startswith("."))
                    ]
                    for filename in filenames:
                        candidate = Path(root) / filename
                        if not include_hidden and _is_hidden(candidate):
                            continue
                        if candidate.is_file() and keep(candidate):
                            add(candidate)
            else:
                for candidate in path.iterdir():
                    if not include_hidden and _is_hidden(candidate):
                        continue
                    if candidate.is_file() and keep(candidate):
                        add(candidate)
        elif path.is_file():
            if keep(path):
                add(path)
        else:
            raise FileNotFoundError("no such file or directory: %s" % path)

    found.sort(key=lambda p: tuple(part.casefold() for part in p.parts))
    return found


# --------------------------------------------------------------------------
# Planning and applying
# --------------------------------------------------------------------------


def _scene_for(path: Path, scene: Optional[str]) -> str:
    if scene is not None:
        return scene
    parent_name = path.resolve().parent.name
    return parent_name or "scene"


def _check_conflicts(plan: Sequence[PlannedRename]) -> None:
    """Raise :class:`ConflictError` listing every problem in ``plan``."""
    conflicts: List[str] = []

    by_target = {}
    for item in plan:
        # Case-insensitive key: two targets differing only by case would
        # collide on macOS/Windows even though Linux allows them.
        key = os.path.normcase(str(item.target)).casefold()
        by_target.setdefault(key, []).append(item)
    for items in by_target.values():
        if len(items) > 1:
            conflicts.append(
                "%s would be produced by %d files: %s"
                % (
                    items[0].target,
                    len(items),
                    ", ".join(str(i.source) for i in items),
                )
            )

    for item in plan:
        if item.unchanged:
            continue
        if os.path.lexists(item.target):
            # A case-only rename (IMG.jpg -> img.jpg) points at the file
            # itself on case-insensitive filesystems; that is fine.
            case_only = (
                item.source.name.casefold() == item.target.name.casefold()
                and os.path.exists(item.target)
                and os.path.samefile(item.source, item.target)
            )
            if not case_only:
                conflicts.append(
                    "%s -> %s: target already exists"
                    % (item.source, item.target)
                )

    if conflicts:
        raise ConflictError(conflicts)


def plan_renames(
    paths: Union[PathLike, Iterable[PathLike]],
    template: str = DEFAULT_TEMPLATE,
    *,
    scene: Optional[str] = None,
    start: int = 1,
    recursive: bool = False,
    extensions: Optional[Union[str, Iterable[str]]] = None,
    include_hidden: bool = False,
) -> List[PlannedRename]:
    """Build (but do not execute) a rename plan.

    ``scene`` fills ``{scene}`` for every file; when omitted, each
    file's parent folder name is used, which pairs naturally with
    ``recursive=True`` over one folder per scene.  Sequence numbers run
    from ``start`` in sorted path order across the whole batch.

    Raises :class:`TemplateError` for a bad template and
    :class:`ConflictError` if any target exists or would be produced
    twice — in both cases nothing has been renamed.
    """
    _validate_template(template)
    if start < 0:
        raise ValueError("start must be >= 0, got %r" % start)
    if scene is not None and ("/" in scene or "\\" in scene):
        raise TemplateError("scene must not contain a path separator: %r" % scene)

    files = collect_files(
        paths,
        recursive=recursive,
        extensions=extensions,
        include_hidden=include_hidden,
    )

    plan: List[PlannedRename] = []
    for offset, source in enumerate(files):
        when = datetime.fromtimestamp(source.stat().st_mtime).astimezone()
        new_name = render_template(
            template,
            seq=start + offset,
            scene=_scene_for(source, scene),
            parent=source.resolve().parent.name,
            name=source.stem,
            ext=source.suffix,
            when=when,
        )
        plan.append(PlannedRename(source=source, target=source.with_name(new_name)))

    _check_conflicts(plan)
    return plan


def apply_plan(plan: Sequence[PlannedRename]) -> List[PlannedRename]:
    """Execute ``plan`` and return the renames actually performed.

    The plan is re-validated first, so a target created since planning
    still stops the whole batch.  If a rename fails midway, files
    already renamed are rolled back to their original names.
    """
    _check_conflicts(plan)
    done: List[PlannedRename] = []
    try:
        for item in plan:
            if item.unchanged:
                continue
            if item.source.name.casefold() == item.target.name.casefold():
                # Case-only rename: go through a temporary name so it
                # also works on case-insensitive filesystems.
                temp = item.source.with_name(
                    ".renamekit-%s.tmp" % uuid.uuid4().hex
                )
                item.source.rename(temp)
                try:
                    temp.rename(item.target)
                except OSError:
                    temp.rename(item.source)
                    raise
            else:
                item.source.rename(item.target)
            done.append(item)
    except OSError:
        for item in reversed(done):
            try:
                item.target.rename(item.source)
            except OSError:
                pass  # best effort; the original error is what matters
        raise
    return done


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="renamekit",
        description=(
            "Batch-rename creator assets from a template. "
            "Dry run by default: nothing changes until --apply."
        ),
        epilog=(
            "placeholders: {date} {time} {datetime} {year} {month} {day} "
            "{scene} {parent} {name} {stem} {filename} {ext} {ext_no_dot} "
            "{seq:03d} (aliases {n}, {index}). "
            "Example: renamekit ~/footage --recursive --ext mp4,mov "
            "--template '{date}_{scene}_{seq:03d}{ext}' --apply"
        ),
    )
    parser.add_argument(
        "paths",
        nargs="*",
        default=["."],
        metavar="PATH",
        help="files or directories to rename (default: current directory)",
    )
    parser.add_argument(
        "-t",
        "--template",
        default=DEFAULT_TEMPLATE,
        help="new name template (default: %(default)r)",
    )
    parser.add_argument(
        "--scene",
        default=None,
        metavar="TEXT",
        help="{scene} value for every file (default: parent folder name)",
    )
    parser.add_argument(
        "--start",
        type=int,
        default=1,
        metavar="N",
        help="first sequence number (default: %(default)s)",
    )
    parser.add_argument(
        "--ext",
        action="append",
        default=None,
        metavar="EXT",
        help="only rename these extensions, comma-separated or repeated, "
        "e.g. --ext jpg,png --ext mp4 (default: all files)",
    )
    parser.add_argument(
        "-r",
        "--recursive",
        action="store_true",
        help="descend into subdirectories",
    )
    parser.add_argument(
        "--include-hidden",
        action="store_true",
        help="include hidden files and folders when scanning directories",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="actually rename (without this flag, only preview)",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="print only the summary line",
    )
    parser.add_argument(
        "--version", action="version", version="renamekit " + __version__
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        plan = plan_renames(
            args.paths,
            args.template,
            scene=args.scene,
            start=args.start,
            recursive=args.recursive,
            extensions=args.ext,
            include_hidden=args.include_hidden,
        )
    except TemplateError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 2
    except ConflictError as exc:
        print("error: %s" % exc, file=sys.stderr)
        print("Nothing was renamed.", file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1

    if not plan:
        print("No files matched.")
        return 0

    changing = [item for item in plan if not item.unchanged]
    unchanged = len(plan) - len(changing)

    if args.apply:
        try:
            apply_plan(plan)
        except ConflictError as exc:
            print("error: %s" % exc, file=sys.stderr)
            print("Nothing was renamed.", file=sys.stderr)
            return 1
        except OSError as exc:
            print("error: rename failed, rolled back: %s" % exc, file=sys.stderr)
            return 1
        if not args.quiet:
            for item in changing:
                print("%s -> %s" % (item.source, item.target))
        print(
            "Renamed %d file(s)%s."
            % (len(changing), ", %d unchanged" % unchanged if unchanged else "")
        )
        return 0

    if not args.quiet:
        for item in plan:
            if item.unchanged:
                print("%s (unchanged)" % item.source)
            else:
                print("%s -> %s" % (item.source, item.target))
    print(
        "Dry run: %d file(s) would be renamed%s. "
        "Nothing was changed; re-run with --apply to rename."
        % (len(changing), ", %d unchanged" % unchanged if unchanged else "")
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
