# DevOps Pipeline Analyzer

Discover local Git checkouts and inspect repository metadata before investigating CI/CD pipelines. Experimental prerelease v0.2.0-alpha.1. No builds are executed.

Run devops-analyzer index to build a private local SQLite catalog of candidate source files, refresh to update it, and search TERM to locate file paths. Configuration and state must remain outside the scan root.

## Install

Use Python 3.13 or newer, Git on PATH and a virtual environment outside the directory you want to scan. From this project directory install with `python -m pip install .`. Installation needs an approved package source for setuptools and PyYAML. Scanning uses local files.

## Quick start

From a separate directory for your configuration, use an existing repository root. The configuration's parent directory must already exist.

```powershell
devops-analyzer init --root C:\Repos --config workspace.yaml
devops-analyzer doctor --config workspace.yaml
devops-analyzer discover --config workspace.yaml
devops-analyzer inventory --config workspace.yaml
```

The default configuration path is `workspace.yaml` in the current directory. Relative settings resolve beside that file. Initialization refuses to overwrite a file or place configuration under the scan root. Doctor checks the runtime and configuration. Both discovery commands produce a fresh JSON result on stdout.

- **discover** lists paths, sanitized origin identities where recognized, HEAD, branches, tags, remote refs, parent checkouts, submodule pins and candidate manifest directories. Multiple manifest directories are a hint, not proof of a monorepo.
- **inventory** also reads regular indexed files to compare raw blob bytes with the Git index. It counts visible staged paths relative to HEAD, missing tracked files and files absent from the index. Unindexed counts include ignored files. Line endings and clean filters can cause raw differences. File modes are not compared. This is not a substitute for Git status.

Check `status`, `diagnostics`, `coverage` and `results.excluded` before drawing conclusions. Exit codes are 0 for complete, 2 for invalid input, 3 for partial results, 4 for access or policy errors and 5 for unexpected failures. Duplicate checkout names are reported separately by path. On an unborn branch HEAD and the staged count are null.

## Optional exclusions

No source directories are excluded by default, including ignored directories. Edit the generated discovery section to narrow scope. The following settings are examples only.

```yaml
discovery:
  exclude_directories: [vendor]
  exclude_paths: [old/services]
  exclude_patterns: ["**/archive/**"]
  exclude_repositories: ["github.com/example/retired"]
```

Directory names match at any depth. Exact paths and globs use workspace-relative paths. Repository blocks accept a checkout name, relative checkout path or normalized origin as displayed by discovery. Git administrative directories are metadata, never scanned as project files. Keep the configuration and command output private because paths and refs can reveal project information.

Use trusted, stationary local clones. The scanner skips links and junctions, Git storage outside the workspace, alternate object stores and Git configuration includes. These can result in partial coverage. Missing submodules are reported without downloading them. The scanner is not a sandbox for adversarial Git storage.

## Optional Codex integration

The [discovery skill](integrations/codex/devops-pipeline-analyzer/SKILL.md) uses the installed CLI and a selected configuration. Copy its containing directory into an approved skills location if needed.

## Development

With the package installed, run `python -m unittest discover -s tests` in a disposable development environment. The suite creates temporary Git repositories, worktrees and local submodules. It does not require a hosted repository.
