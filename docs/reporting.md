# Local pipeline reports

## Start with a current index

Run the commands in your analysis directory. Refresh once after upgrading or after changing source. Use a specific file ID to review one pipeline. A checkout name may select multiple definitions and templates.

```powershell
devops-analyzer refresh
devops-analyzer search github
devops-analyzer assess app/.github/workflows/build.yml
devops-analyzer document app --output onboarding.md
devops-analyzer report app --format html --output review.html
devops-analyzer report app --format mermaid --output flow.mmd
devops-analyzer report app --format json --output evidence.json
devops-analyzer diagnostics --output counts.json
```

Report commands read the indexed generation without checking current disk content. The parser fingerprint changes when new evidence types are introduced. Incompatible historical snapshots remain inaccessible. Keep the matching earlier software and database together if you need to review older snapshots.

| Command | Default | Intended use |
|---|---|---|
| assess | JSON | Review rule outcomes, recommendations and evidence |
| document | Markdown | Onboard an engineer with declarations, a dependency diagram and a source register |
| report | JSON | Export the same model to JSON, Markdown, Mermaid or offline HTML |
| diagnostics | JSON only | Aggregate workspace counts without paths, refs, IDs or log text |

Without `--output`, the report goes to stdout. With it, choose an unused filename without directories and the matching extension. The CLI writes beneath `workspace.reports`, defaulting to reports beside workspace.yaml, and prints a JSON receipt. Use a dedicated reports directory outside the scan tree, Git metadata and local database directory.

The HTML file is self-contained with collapsible sections, a filterable table view, an expandable dependency map and Mermaid source. Source links navigate to the report's register. Use the workspace-relative ID and line to locate the declaration at the indicated revision. Mermaid exports are diagrams annotated with outcomes, not full narrative reports.

## How to interpret the output

Check the generation, incomplete coverage notices and exclusions first. Reference coverage counts observed calls, not every possible runtime path. A conditional or generated pipeline may include other behavior. Declarations appear in file order. This does not establish execution order, successful builds or a live deployment.

Exit 3 means partial evidence. Exit 0 means the query completed, even if a rule failed. Use the findings array for policy decisions. An unknown rule needs additional evidence. An excepted failure retains its underlying status and expiry. A pass only covers the stated pattern in the inspected scope.

| Rule | What the analyzer inspects |
|---|---|
| immutable_ref | External references and recognized artifact actions using full 40- or 64-digit commit IDs. Branches and tags are mutable. |
| permissions | Explicit GitHub write-all declarations. Inherited permissions and individual scopes need separate review. |
| inline_value | Potential literals under sensitive keys in env and variables mappings. Review locally for placeholders. This is not a comprehensive secret scanner. |
| resolution | Unresolved static dependencies are unknown. Missing checkouts and excluded paths do not prove a broken pipeline. |
| approval | Exact prod or production environment or deployment labels, with an optional supplied run decision. Platform approval policy remains outside this check. |
| runtime | Recognized numeric java-version, node-version, python-version and dotnet-version declarations compared against user-defined minimums. Dynamic versions need manual review. |

## Optional policy

Use a trusted, separate rules file with `--rules rules.yaml`. Do not store it in the analyzed workspace. The examples below illustrate settings, not universal minimums. Omit any section you do not need. Version numbers must be quoted strings. Severity accepts critical, high, medium, low or info.

```yaml
severity:
  immutable_ref: high
  permissions: critical
minimum_versions:
  java: "17"
  python: "3.11"
exceptions:
  - rule: immutable_ref
    file: app/.github/workflows/build.yml
    reason: Temporary compatibility exception pending upstream review
    expires: "2027-06-30"
```

An exception applies to failures of that rule throughout one exact file ID, including the revision suffix when applicable. It is valid through the specified local date. It cannot waive unknown evidence. Keep the justification in the policy file. It is deliberately omitted from generated reports.

## Optional run measurements

For a single pipeline, first use `report` with JSON output to obtain its exact entry ID and generation. Supply a separate local YAML or JSON file using `--run-evidence FILE`. Keep that generation intact between commands. Use only verified data you are authorized to process. The CLI checks scope and field types but cannot authenticate an external run.

```yaml
entry: app/.github/workflows/build.yml
generation: "replace-with-index-generation"
run_id: "example-104"
duration_seconds: 143
cost: 1.25
currency: USD
production_approved: true
```

Provide at least one measurement or approval decision. Cost requires a three-letter currency. Measurements must be finite, nonnegative numbers. The run ID is used for input validation and omitted from reports. Metrics apply only to this supplied run. There is no cost projection or inferred savings. When more than one production declaration appears, a single approval flag cannot establish approval for each one. Those findings remain unknown.

## Privacy

Reports contain paths, structural labels, revisions and finding locations. Review them as sensitive local files. Rule and run inputs must be unlinked files outside source and state. The diagnostics command emits only fixed aggregate counts in its results, including total files, platform counts, exclusions and unresolved references. Review even aggregate data before sharing. No command publishes output automatically.
