# SYNC.md — `sync` Workflow (PDF Annotation Cloner)

When the user says **`sync`** (or **`sync vX.Y.Z`**, **`sync --replace`**), update **docs**, **local `dist/`**, **Git (`main`)**, and **GitHub Releases** (`Hypercub3/pdf-annotation-cloner`), or verify they are already up to date.

## Modes
- `sync`: Auto-bump patch (`vX.Y.Z`) if release-triggering files changed since latest tag; otherwise sync/verify without bumping.
- `sync vX.Y.Z`: Force target version `X.Y.Z`.
- `sync --replace`: Authorize replacing assets/notes on an already-published GitHub Release (`--clobber`). Never overwrite published assets without `--replace`.

## 1. Check State & Classify
- Confirm branch is `main` (stop if detached or on a feature branch).
- Inspect `git status`, `git log <latest_tag>..HEAD`, and `gh release view <latest_tag> --json tagName,assets`.
- **Release-triggering**: changes in `src/`, `packaging/`, `scripts/`, `pyproject.toml`, or `run_*.bat`.
- **Non-release**: changes only in `README.md`, `SYNC.md`, `tests/`, or `.gitignore`.
- If release-triggering (or explicit `vX.Y.Z`), bump version in all 4 files:
  1. `pyproject.toml` (`version`)
  2. `src/pdf_cloner/__init__.py` (`__version__`)
  3. `scripts/build_release.ps1` (`$Version`)
  4. `README.md` (download link + build output path)

## 2. Test (Blocking)
- Run `python -m pytest`. Abort immediately if any test fails.

## 3. Docs
- Compare changes since `<latest_tag>` against `README.md` (features, CLI flags, defaults, version refs, build/install steps) and update anything outdated.

## 4. Local `dist/` & Launcher
- If `packaging/launcher.cs` or `src/pdf_cloner/assets/app_icon.ico` changed (or root `PDFAnnotationCloner.exe` is missing):
  `powershell -ExecutionPolicy Bypass -File scripts/build_launcher.ps1`
- If release-triggering, `--replace`, or `dist/PDFAnnotationCloner/`, `dist/PDFAnnotationCloner-v<ver>-win64-portable.zip`, or `dist/SHA256SUMS.txt` is missing/stale:
  - Run `powershell -ExecutionPolicy Bypass -File scripts/build_release.ps1`
  - Write `dist/SHA256SUMS.txt` as `<lowercase_sha256>  PDFAnnotationCloner-v<ver>-win64-portable.zip`.

## 5. Git (`main`)
- Check `git status --short`; never stage ignored/build/cache/secret files (`dist/`, `build/`, `config/settings.json`, `.env*`, `*.zip`).
- Commit any changes with a concise message and `git push origin main` (also push if `main` is ahead of `origin/main`).

## 6. Tag & GitHub Release
- Verify `gh auth status`.
- **New version `v<ver>`** (or tag/release missing for current version):
  - Create & push annotated tag `v<ver>` (`PDF Annotation Cloner v<ver>`) if needed.
  - Write notes to `$env:TEMP\release-notes.md` (Downloads table with MB size, What's Changed, compare link, SHA-256) and publish with `gh release create v<ver> dist/PDFAnnotationCloner-v<ver>-win64-portable.zip dist/SHA256SUMS.txt --title "PDF Annotation Cloner v<ver>" --notes-file "$env:TEMP\release-notes.md" --latest` (use `--prerelease` for `-alpha`/`-beta`/`-rc`).
- **`--replace`**: `gh release upload v<ver> ... --clobber` and `gh release edit v<ver> --notes-file "$env:TEMP\release-notes.md"`.
- **No new version**: verify the current GitHub Release exists and has both assets (`zip` + `SHA256SUMS.txt`); do not modify published assets.

## 7. Summary
Report concise status for: **Tests**, **Docs**, **Git (`main`/tag)**, **Local `dist/` (size + SHA-256)**, and **GitHub Release (URL + assets)**.
