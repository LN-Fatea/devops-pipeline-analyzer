# DevOps Pipeline Analyzer

Trace CI/CD definitions across local Git checkouts using a JSON CLI or an agent skill. The analyzer reads files and local Git objects without running builds. Static analysis is experimental. Verify important conclusions against the cited sources.

**Using GitHub Copilot?** See the [local VS Code setup and examples](docs/copilot.md). The skill needs the installed CLI and access to the local workspace.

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

## Index and query

Run these commands from the directory containing workspace.yaml. Replace the sample names with paths returned by search.

```powershell
devops-analyzer index
devops-analyzer search github --limit 15
devops-analyzer explain app/.github/workflows/ci.yml
devops-analyzer dependencies app
devops-analyzer consumers templates
devops-analyzer trace app --variable TARGET
devops-analyzer trace app --artifact bundle
devops-analyzer compare app --environments DEV,PROD
devops-analyzer refresh
```

`index` reparses files. `refresh` creates or updates the database, rehashes candidates, reuses unchanged facts and rebuilds relationships. Both write to `.devops-analyzer/analysis.sqlite3` beside the configuration unless you set `workspace.state` to a separate directory. Keep this private and outside the scan root. Use one state directory per configuration. A failed transaction leaves the preceding generation intact.

Search matches indexed file IDs and platform names. Targets accept checkout paths, unambiguous names, file IDs or configured application keys. A checkout query can include multiple pipelines and templates. Choose a single entry file for precise results. Use a returned `file@commit` ID for a pinned version. `resolve` and `dependencies` follow static calls. `consumers` follows the reverse direction. `analyze` and `explain` include source facts. Queries read the last generation without checking disk changes. Refresh after edits or changes to refs or policy.

Optional top-level mappings in workspace.yaml can disambiguate repositories and select custom entry files.

```yaml
aliases:
  team/templates: engineering/shared
applications:
  invoices: services/invoices/ci/build.yml
  legacy: exports/azure/build-export.json
```

### Interpretation and limits

- Azure YAML templates, GitHub reusable workflows and actions, Bitbucket imports, GitLab includes and Jenkins call sites are supported as static patterns. Jenkins libraries, generated pipelines, runtime expressions and platform-managed settings may remain unresolved. The scanner does not evaluate arbitrary code.
- Explicitly mapped Azure Classic JSON exports can expose phases and file-based tasks. Their evidence is file-level only. Exported task settings are not executed. Static hints may omit dynamically generated dependencies.
- Explicit refs require locally available Git objects. Unpinned references use working files. Unqualified repository names can match origin suffixes. Use aliases to resolve uncertain identities. Paths, refs and structural labels may be sensitive. Keep the database and output in an approved environment.
- Line references point to declarations or command blocks. Tool and script matches are heuristic. Matrix combinations stop at 64. Each candidate file is limited to 2 MiB. Basic lexical binding candidates and environment-scoped declarations are not definitive runtime values. Literal values are restricted. Review redaction before sharing results.
- Use `--limit 1` through `--limit 500` to control query scope. Inspect partial diagnostics. Unknown or unsupported constructs can also escape detection. A successful command does not prove full runtime coverage.

## Change impact and log diagnosis

Compare staged or working changes with HEAD, compare two local refs, or retain a graph for later comparison. See the [engineering command guide](docs/engineering.md) for scope, interpretation and privacy limits.

```powershell
devops-analyzer impact --repo templates --staged
devops-analyzer impact --repo templates --working-tree
devops-analyzer compare templates --from refs/tags/v1 --to HEAD
devops-analyzer refresh
devops-analyzer snapshot create --name baseline
devops-analyzer diagnose app --log C:\Logs\sanitized.log
```

## Reports and governance

Refresh the index after upgrading. The parser now collects additional security and runtime evidence. Older snapshots with an incompatible parser fingerprint cannot be read by this version.

```powershell
devops-analyzer refresh
devops-analyzer assess app
devops-analyzer document app --output onboarding.md
devops-analyzer report app --format html --output review.html
devops-analyzer report app --format mermaid --output dependencies.mmd
devops-analyzer diagnostics --output counts.json
```

The [reporting guide](docs/reporting.md) covers rule overrides, approved exceptions, optional run evidence, source locations and export privacy. Reports stay local. Only diagnostics is designed for aggregate-only sharing.

## Other agent skills

Copy the containing skill directory for [Codex](integrations/codex/devops-pipeline-analyzer/SKILL.md) into `.agents/skills/` or for [Claude Code](integrations/claude-code/devops-pipeline-analyzer/SKILL.md) into `.claude/skills/` in the analysis workspace. Install only the adapter for your host. All adapters call the same local CLI.

## Development

With the package installed, run `python -m unittest discover -s tests` in a disposable development environment. The suite creates temporary Git repositories, worktrees and local submodules. It does not require a hosted repository.
