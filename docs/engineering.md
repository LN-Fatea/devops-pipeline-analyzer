# Engineering commands

Use an existing workspace configuration. These commands emit JSON. Add `--config PATH` for a specific workspace and `--limit N` to bound result lists. Exit 3 indicates partial evidence. Check diagnostics before treating an empty list as meaningful.

## Inspect the effect of a change

```powershell
devops-analyzer impact --repo shared --working-tree
devops-analyzer impact --repo shared --staged --from refs/heads/main
devops-analyzer compare shared --from refs/tags/v1 --to HEAD
```

Select one checkout by relative path, unique name, normalized origin or configured application. Application selection compares its owning checkout. The baseline defaults to HEAD. Use a branch, tag, HEAD or full commit ID available locally. An ambiguous short ref requires a qualified name. Nothing is fetched or checked out.

Each comparison builds two temporary graphs in memory. Only the selected checkout changes between sides. Other checkouts use their current files. Explicit references follow the locally resolved Git object on both sides. The command reads candidate files across the workspace and can take longer than an indexed query. Keep all repositories stationary during comparison.

- Working files include untracked and ignored candidates unless blocked. Staged mode uses index blobs. Differences are byte-based, so line-ending conversions can appear as edits. A rename appears as a deletion and addition. Only supported candidate files and configured entries are considered.
- Review changed files and structural edge additions and removals. The same caller may appear on both sides. Old callers matter when a referenced file has been removed. Distance 1 indicates a direct caller. Longer chains show intermediate files.
- Potential impact describes an unpinned static dependency. Pinned commits and tags use separate revisions. A tag can be moved. A branch could change in the future. The comparison does not simulate updating remote references. Conditional flags indicate a condition somewhere in a caller file, not that an individual step will run.
- Parameter and input checks cover root Azure parameter declarations, GitHub workflow inputs and action inputs. Default values are compared in memory and omitted from the result. Toolchain hints recognize selected Java, Python, Node and .NET version patterns. Review suggested regression checks with the application owner.

## Retain a graph

```powershell
devops-analyzer refresh
devops-analyzer snapshot create --name baseline
# After changing the source in your normal workflow
devops-analyzer refresh
devops-analyzer snapshot create --name candidate
devops-analyzer snapshot compare baseline candidate
```

Creation saves the last indexed generation without refreshing it. Each name is unique within the database. Snapshots keep file fingerprints, paths, revisions and structural references. Comparison reports added, deleted and modified files and changed references, ignoring line-only edge movement. Snapshots survive refresh and reindex. Changed policy or parser fingerprints prevent comparisons across incompatible generations. Keep the database private. Resetting the state directory loses access to snapshots in the old directory.

## Investigate a supplied log

```powershell
devops-analyzer diagnose app --log C:\Logs\sanitized.log
```

Use a sanitized UTF-8 .log or .txt file no larger than 8 MiB outside the workspace root and state directory. Linked paths are rejected. Match the indexed source to the run being investigated. No log is fetched or retained. The command reports classified failure signals, line numbers, follow-up checks and possible matching source lines. It prefers the first specific failure among the retained signals over a generic exit message. Candidate sources share a tool, job, stage or file token with that log line. Unrecognized failures, unrelated matches and missing context are possible.
