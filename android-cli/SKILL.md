---
name: android-cli
description: Provides instructions for installing and using the `android` CLI to create projects, install and launch APKs on devices and emulators, manage AVDs, inspect UI layout JSON and screenshots, inject input, run journey tests, manage Android SDK components, inspect built artifacts, render Compose previews, search official Android docs, and manage official Android skills.
---

# Android CLI

Use the official Google `android` CLI (`android.exe` on Windows) for Android SDK management, project scaffolding, APK execution/inspection, AVD management, device UI inspection, journey tests, Compose preview rendering, and official doc lookup.

> Upstream: `android/skills@8e780ad` (`devtools/android-cli/SKILL.md`, Google LLC, Apache-2.0, last-updated 2026-12-12).

## Quick Command Map

- **Install / Update**:
  - Windows: `curl -fsSL https://dl.google.com/android/cli/latest/windows_x86_64/install.cmd -o "%TEMP%\i.cmd" && "%TEMP%\i.cmd"` (installs `android.exe` to `%USERPROFILE%\AppData\AndroidCLI` and adds it to user `PATH`).
  - macOS / Linux installers and update commands: see [full reference](references/commands.md#installation).
- **SDK management**: `android sdk list --all`, `android sdk install <pkg>[@<ver>]`, `android sdk update`, `android sdk remove`.
- **Project creation**: `android create empty-activity --name="My App" --output=./my-app`.
- **Device UI inspection (prefer `layout` over screenshots)**:
  - `android layout` (JSON tree of visible/interactive elements; `--full` for all nodes; pass `--device=<serial>` when multiple devices are connected).
  - `android screen capture -o <file.png>` (add `--annotate` for labeled bounding boxes).
  - `android input` for taps, typing, and gestures using selectors.
- **Journey tests**: execute structured UI journeys and report per-action results (see [Running journey tests](references/commands.md#running-journey-tests)).
- **APKs, emulators, docs, skills**: `android run`, `android emulator`, `android docs`, `android skills`, `android help`.

## Important Notes

- Do **not** run `android skills install` globally if your personal skills directory is a Git-managed deployment clone; introduce skills through the source repository instead.
- For continuous multi-step mobile UI verification or exploratory QA with `@refs`, prefer pairing with `agent-device` / `android-emulator` / `dogfood`.

## Full Reference

Read [references/commands.md](references/commands.md) for the complete upstream specification, including:

- Installation & SDK management
- `android layout`, `android screen`, `android input`, and interaction rules
- Running and reporting journey tests
- Docs search, APK running, emulator management, skills management, and full `android help` output
