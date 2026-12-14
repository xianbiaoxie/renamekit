# renamekit

Safe batch renaming for creator assets — photos, clips, audio takes —
from a name template. Pure Python standard library, no dependencies.

The default mode is a **dry run**: renamekit prints the plan and changes
nothing. Files are renamed only when you pass `--apply`. If any target
already exists, two files would land on the same name, or one file would
overwrite another in the batch, the **whole plan is rejected** and
nothing is touched.

## Quick start

```bash
# Preview: rename every .jpg/.png in ./shoot
python3 renamekit.py ./shoot --ext jpg,png \
    --template '{date}_{scene}_{seq:03d}{ext}'

# Looks right? Add --apply
python3 renamekit.py ./shoot --ext jpg,png \
    --template '{date}_{scene}_{seq:03d}{ext}' --apply
```

Example preview:

```text
shoot/IMG_4021.jpg -> shoot/2026-12-14_shoot_001.jpg
shoot/IMG_4022.jpg -> shoot/2026-12-14_shoot_002.jpg
Dry run: 2 file(s) would be renamed. Nothing was changed; re-run with --apply to rename.
```

`{date}` is each file's modification date. `{scene}` defaults to the
parent folder name — so with one folder per scene and `--recursive`,
each folder's files pick up their own scene name:

```bash
python3 renamekit.py ~/footage --recursive --ext mp4,mov \
    --template '{date}_{scene}_{seq:03d}{ext}' --apply
# ~/footage/kitchen/C0001.mp4 -> ~/footage/kitchen/2026-12-14_kitchen_001.mp4
```

Or pin one scene name for the whole batch with `--scene kitchen`.

## Template placeholders

| Placeholder   | Meaning                                             |
|---------------|-----------------------------------------------------|
| `{date}`      | modification date, `YYYY-MM-DD`                     |
| `{time}`      | modification time, `HHMMSS`                         |
| `{datetime}`  | modification date and time, `YYYYMMDD-HHMMSS`       |
| `{year}` `{month}` `{day}` | parts of the modification date        |
| `{scene}`     | `--scene` value, or the parent folder name          |
| `{parent}`    | parent folder name                                  |
| `{name}` / `{stem}` | original file name without its extension      |
| `{filename}`  | original file name including its extension          |
| `{ext}`       | original extension including the dot (`.jpg`)       |
| `{ext_no_dot}`| original extension without the dot (`jpg`)          |
| `{seq}`       | sequence number; format specs work: `{seq:03d}` → `007` |

`{n}` and `{index}` are aliases for `{seq}`. Literal braces are written
`{{` and `}}`. Unknown placeholders are an error, never silently left in
a file name.

Sequence numbers run in sorted path order across the whole batch and
start at `--start` (default `1`):

```bash
python3 renamekit.py ./takes --template 'take_{seq:03d}{ext}' --start 42
```

## Options

```text
PATH              files or directories (default: current directory)
-t, --template    name template
                  (default: '{date}_{scene}_{seq:03d}{ext}')
--scene TEXT      {scene} value for every file
                  (default: each file's parent folder name)
--start N         first sequence number (default: 1)
--ext EXT         only these extensions; comma-separated or repeated,
                  e.g. --ext jpg,png --ext mp4 (case-insensitive)
-r, --recursive   descend into subdirectories
--include-hidden  include hidden files/folders when scanning
--apply           actually rename (default: preview only)
-q, --quiet       print only the summary line
--version
```

Exit codes: `0` success (including "no files matched"), `1` conflict or
I/O error (nothing renamed), `2` invalid template or usage.

## Safety rules

- **Dry run by default.** No flag, no changes.
- **All or nothing.** The full plan is checked before renaming: an
  existing target, a duplicated target (compared case-insensitively, so
  batches stay valid on macOS/Windows), or a target that is another
  file in the batch rejects everything with a list of every conflict.
- **Re-checked at apply time.** A target created between planning and
  applying still stops the batch.
- **In place only.** A rendered name containing a path separator is
  rejected, so a template can never move files between folders.
  Windows reserved names (`CON`, `NUL`, …) are rejected too.
- **Rollback.** If a rename fails midway, files already renamed are
  moved back to their original names.
- Hidden files are skipped when scanning directories (pass
  `--include-hidden` to include them); symlinked directories are never
  followed during recursion.

## Python API

```python
from renamekit import plan_renames, apply_plan, ConflictError

plan = plan_renames(
    ["~/footage"],
    "{date}_{scene}_{seq:03d}{ext}",
    recursive=True,
    extensions="mp4,mov",
    start=1,
)
for item in plan:
    print(item.source, "->", item.target)

try:
    apply_plan(plan)      # re-validates, then renames
except ConflictError as exc:
    print(exc)            # lists every conflict; nothing was renamed
```

`render_template(template, seq=..., scene=..., name=..., ext=..., when=...)`
renders a single name, and `collect_files(...)` exposes the file
selection step on its own.

## Requirements

Python 3.9 or newer. No third-party packages.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

## License

MIT — see [LICENSE](LICENSE).
