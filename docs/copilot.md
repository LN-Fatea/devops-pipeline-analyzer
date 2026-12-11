# GitHub Copilot in VS Code

Use the local Copilot agent with terminal access and Agent Skills enabled by your organization. A remote agent cannot see local clones. The Python scanner runs locally. Copilot can process commands and returned data through your configured model service. Choose approved inputs and exclusions before invoking it.

## Set up a separate analysis folder

Use Python 3.13 or newer, Git and a virtual environment whose executables are on the VS Code terminal's PATH. Start PowerShell in the analyzer source checkout. The following example uses an existing C:\Repos tree and a new analysis directory outside it.

```powershell
python -m pip install .
$analysis = 'C:\PipelineAnalysis'
$skills = Join-Path $analysis '.github\skills'
New-Item -ItemType Directory -Path $skills -Force
Copy-Item -LiteralPath '.github\skills\devops-pipeline-analyzer' -Destination $skills -Recurse
Set-Location $analysis
devops-analyzer init --root C:\Repos
devops-analyzer doctor
```

Review workspace.yaml before scanning. No directory names are blocked by default. Do not commit the generated configuration or database. If you already have an analysis directory, preserve its settings and review any existing skill before replacing it.

Open C:\PipelineAnalysis as the workspace in VS Code. Ensure the local agent terminal can run `devops-analyzer doctor`. The skill file must be at `.github/skills/devops-pipeline-analyzer/SKILL.md` in this workspace. Alternatively use the personal skill location supported by your host. Do not install two copies with the same name.

## Ask Copilot

In a new chat, select the local agent. Type `/` and select `devops-pipeline-analyzer` or describe the task conversationally. Example requests:

- `/devops-pipeline-analyzer Refresh the local index and search for Azure pipelines.`
- “Explain the pipeline in app/azure-pipelines.yml. Cite the source files and show unresolved templates.”
- “Which checked-out pipelines reference the templates repository? Separate pinned versions from working files.”
- “Using the existing snapshot only, trace TARGET in app/.github/workflows/ci.yml.”
- “Compare the staged templates checkout against HEAD. List direct and indirect callers and separate pinned versions.”
- “Compare saved snapshots baseline and candidate. Which template references changed?”
- “Create an offline HTML report for app as review.html. Explain failed and unknown checks separately.”
- “Generate a Markdown onboarding document for app and cite the source register.”
- “Return only aggregate diagnostics. Do not include repository names or logs.”
- “Diagnose app using only the sanitized log at C:\Logs\build.log. Cite failure lines without quoting the log.”

The first refresh creates a local SQLite database. Review terminal permission prompts. Results should identify paths and lines, the generation being queried and any missing evidence. A partial result (exit 3) can still contain useful evidence.

## Troubleshooting

| Symptom | Check |
|---|---|
| Skill absent | Open the directory containing .github, check the exact folder and file name, start a new chat and review host policy. |
| CLI unavailable | Check the agent terminal's environment. Installing in a different Python environment does not add the executable to this terminal. |
| No configuration | Provide the absolute path to the configuration in your request. |
| Index unavailable or stale | Run `devops-analyzer refresh` in the analysis directory. Inspect its JSON diagnostics. |
| Several candidate entry points | Run `devops-analyzer search TERM` and use a qualified file ID. |

See the [VS Code Agent Skills reference](https://code.visualstudio.com/docs/agents/reference/agent-skills-reference) for host locations and invocation settings.
