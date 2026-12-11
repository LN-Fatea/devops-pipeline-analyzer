"""Bounded, inert pipeline parsing. Never retain raw commands or YAML documents."""
from itertools import product
import json
from pathlib import PurePosixPath
import re

import yaml

PARSER = 2
LIMIT = 2 * 1024 * 1024
SECRET = re.compile(r"secret|token|passw|credential|private.?key|api.?key|connection.?string|"
                    r"gh[pousr]_|github_pat_|AKIA[A-Z0-9]|://|[A-Za-z0-9+/]{32,}", re.I)
ENV = re.compile(r"dev(?:elopment)?|test|stage|staging|prod(?:uction)?|qa|uat|sit|preprod|sandbox", re.I)


def candidate(p):
    return (p.suffix.lower() in {".yml", ".yaml", ".groovy", ".sh", ".ps1", ".bat", ".cmd",
                                 ".py", ".tf"} or p.name.startswith("Jenkinsfile")
            or p.name in {"Dockerfile", "pom.xml", "package.json", "build.gradle"})


def label(value):
    if not isinstance(value, str) or not value or len(value) > 240 or SECRET.search(value):
        return "[redacted]"
    return value if re.fullmatch(r"[\w .@/:+{}$()\[\],*'=-]+", value) else "[dynamic]"


def safe(key, raw):
    if SECRET.search(key):
        return "[redacted]"
    if not isinstance(raw, str):
        return "[structured]"
    if "$" in raw or "secrets." in raw:
        return "[runtime]"
    if ENV.fullmatch(raw) or raw.lower() in {"true", "false"}:
        return raw
    if key.lower() in {"technology", "language", "runtime"} and raw.lower() in {
            "java", "python", "node", "nodejs", "dotnet", "go", "rust"}:
        return raw
    if re.fullmatch(r"\d{1,5}", raw) and re.search("replica|count|timeout|port|parallel", key, re.I):
        return raw
    return "[withheld]"


class Mapping(dict):
    pass


def document(text):
    budget = 30000

    def unpack(node, depth=0):
        nonlocal budget
        budget -= 1
        if depth > 60 or budget < 0:
            raise ValueError("document limit")
        if isinstance(node, yaml.ScalarNode):
            return node.value
        if isinstance(node, yaml.SequenceNode):
            return [unpack(child, depth + 1) for child in node.value]
        result = Mapping()
        result.lines = {}
        result.line = node.start_mark.line + 1
        for key, child in node.value:
            if not isinstance(key, yaml.ScalarNode) or key.value in result:
                raise ValueError("unsupported mapping")
            result[key.value] = unpack(child, depth + 1)
            result.lines[key.value] = key.start_mark.line + 1
        return result

    root = yaml.compose(text, Loader=yaml.BaseLoader)
    return unpack(root) if root else {}


def family(path, doc):
    name = PurePosixPath(path).name
    if path.startswith(".github/workflows/") or ("on" in doc and "jobs" in doc):
        return "github"
    if name in ("action.yml", "action.yaml") and "runs" in doc:
        return "github"
    if name.startswith("bitbucket-pipelines.") or "pipelines" in doc:
        return "bitbucket"
    if name.startswith("azure-pipelines") or set(doc) & {"trigger", "jobs", "steps", "resources"}:
        return "azure"
    if name.startswith(".gitlab-ci.") or "include" in doc or any(
            isinstance(v, dict) and "script" in v for v in doc.values()):
        return "gitlab"
    if set(doc) & {"stages", "extends", "parameters", "variables"}:
        return "azure"
    return "configuration"


def items(value):
    return value if isinstance(value, list) else [value]


def extract(path, raw):
    facts, calls, issues = [], [], []
    result = dict(platform="support", facts=facts, calls=calls, issues=issues)

    def fact(kind, name, line, scope="", **extra):
        facts.append(dict(kind=kind, name=label(name), line=line, scope=scope, **extra))

    def call(kind, target, line, repo="", ref="", base="root", **extra):
        if not isinstance(target, str) or not target:
            issues.append("unsupported_reference")
            return
        rev = ref if isinstance(ref, str) and re.fullmatch(r"[a-fA-F0-9]{40,64}", ref) else label(ref)
        calls.append(dict(kind=kind, path=label(target), line=line,
                          repo=label(repo) if repo else "", ref=rev if ref else "",
                          base=base, **extra))

    def commands(text, line, scope):
        for offset, part in enumerate(text.splitlines()):
            if part.lstrip().startswith(("#", "//")):
                continue
            at = line + offset
            for hit in re.finditer(r"""(?:^|[\s"'=])((?:\.{1,2}/)?[\w./-]+\.(?:sh|ps1|py|bat|cmd|groovy))\b""", part):
                call("script", hit[1], at)
            for hit in re.finditer(r"(?:^|\s)(mvnw?|gradlew?|npm|dotnet|docker|helm|kubectl|terraform|ansible-playbook)(?=\s|$)", part):
                fact("tool", hit[1], at, scope)
            for hit in re.finditer(r"(?:--values|-f)\s+([\w./-]+\.ya?ml)\b", part):
                call("configuration", hit[1], at)
            for hit in re.finditer(r"\b(?:docker\s+(push|pull)|FROM)\s+([\w./:-]+)", part):
                fact("produces" if hit[1] == "push" else "consumes", hit[2], at, scope)

    def classic(doc):
        """Recognize explicitly mapped Azure process or release exports by shape."""
        if not isinstance(doc, dict):
            issues.append("unsupported_export")
            return
        process = doc.get("process", {})
        if not isinstance(process, dict) or not ("phases" in process or "environments" in doc):
            issues.append("unsupported_export")
            return
        result["platform"] = "azure-classic"
        issues.append("export_file_level_evidence")
        for environment in doc.get("environments", []) or [{"deployPhases": process.get("phases", [])}]:
            if not isinstance(environment, dict):
                continue
            scope = label(environment["name"]) if "name" in environment else ""
            if scope:
                fact("environment", scope, 1, scope)
            for phase in environment.get("deployPhases", []):
                if not isinstance(phase, dict):
                    continue
                fact("job", phase.get("name", "phase"), 1, scope)
                for task in phase.get("workflowTasks", phase.get("steps", [])):
                    if not isinstance(task, dict):
                        continue
                    fact("step", task.get("displayName", task.get("name", "task")), 1, scope)
                    inputs = task.get("inputs")
                    if isinstance(inputs, dict) and isinstance(inputs.get("filePath"), str):
                        call("script", inputs["filePath"], 1)

    try:
        text = raw.decode("utf-8-sig")
        name = PurePosixPath(path).name
        for line, content in enumerate(text.splitlines(), 1):
            runtime = re.match(r"""^\s*["']?(java|node|python|dotnet)-version["']?\s*:\s*["']?(\d{1,3}(?:\.\d{1,3}){0,2})(?:["'\s]|$)""", content, re.I)
            if runtime:
                fact("runtime", runtime[1].lower(), line, version=runtime[2])
        if name.endswith(".json") and name != "package.json":
            classic(json.loads(text))
            return result
        if name.startswith("Jenkinsfile") or name.endswith(".groovy") or (
                not candidate(PurePosixPath(path)) and re.search(r"(?m)^\s*(pipeline|node)\s*\{", text)):
            result["platform"] = "jenkins"
            scope = ""
            for i, part in enumerate(text.splitlines(), 1):
                if part.lstrip().startswith("//"):
                    continue
                for hit in re.finditer(r"""\b(stage|load|build|library|Library)\s*[( ]*\s*(?:job:\s*)?['"]([^'"]+)""", part):
                    kind, arg = hit.groups()
                    if kind == "stage":
                        scope = label(arg)
                        fact("stage", arg, i)
                    elif kind == "load":
                        call("script", arg, i)
                    elif kind == "build":
                        call("downstream", arg, i, repo=arg)
                    else:
                        lib, _, ref = arg.partition("@")
                        call("library", ".", i, repo=lib, ref=ref)
                if re.search(r"\b(?:load|library|build)\s+[$\w]+", part) and "job:" not in part:
                    issues.append("dynamic_jenkins_call")
                commands(part, i, scope)
            return result
        if not name.endswith((".yml", ".yaml")) and candidate(PurePosixPath(path)):
            commands(text, 1, "")
            if name.endswith(".tf"):
                for i, part in enumerate(text.splitlines(), 1):
                    match = re.search(r'^\s*source\s*=\s*"(\.{1,2}/[\w./-]+)"', part)
                    if match:
                        call("module", match[1], i, base="file")
            return result
        doc = document(text)
        if not isinstance(doc, dict):
            issues.append("unsupported_yaml_shape")
            return result
        platform = result["platform"] = family(path, doc)
        if platform == "configuration":
            for key, value in doc.items():
                if isinstance(value, str):
                    fact("definition", key, doc.lines[key], value=safe(key, value), source="configuration")
        aliases = {}
        resources = doc.get("resources")
        if isinstance(resources, dict):
            for entry in items(resources.get("repositories", [])):
                if isinstance(entry, dict) and isinstance(entry.get("repository"), str):
                    aliases[entry["repository"]] = (entry.get("name"), entry.get("ref", ""))
        for key in ("on", "trigger", "pr", "schedules"):
            if key in doc:
                obj = doc[key]
                for event in list(obj) if isinstance(obj, dict) else items(obj):
                    fact("trigger", event, doc.lines[key])
        reserved = {"variables", "image", "services", "include", "stages", "default",
                    "workflow", "cache", "before_script", "after_script", "spec"}

        def walk(obj, scope="", parent=""):
            if isinstance(obj, list):
                for child in obj:
                    walk(child, scope, parent)
                return
            if not isinstance(obj, Mapping):
                return
            if parent == "steps" and any(k in obj for k in ("run", "uses", "script", "task", "bash", "pwsh")):
                scope = "/".join(filter(None, (scope, f"step-{obj.line}")))
                fact("step", obj.get("id", obj.get("task", "step")), obj.line, scope)
            for key in ("stage", "job", "deployment"):
                if isinstance(obj.get(key), str):
                    scope = "/".join(filter(None, (scope, label(obj[key]))))
                    fact(key, obj[key], obj.lines[key], scope)
            if parent in ("variables", "parameters") and isinstance(obj.get("name"), str):
                var = obj["name"]
                fact("definition", var, obj.lines["name"], scope,
                     value=safe(var, obj.get("value", obj.get("default"))), source=parent)
            for key, value in obj.items():
                line = obj.lines[key]
                child_scope = scope
                if platform == "github" and key == "permissions" and value == "write-all":
                    fact("permission", "write-all", line, scope)
                if (key in ("env", "variables") and isinstance(value, Mapping)):
                    for var, literal in value.items():
                        if (SECRET.search(var) and isinstance(literal, str) and literal.strip()
                                and not re.search(r"[$%]|^@|^\{\{|^secrets\.", literal)):
                            fact("sensitive_literal", "possible-inline-value", value.lines[var], scope)
                if parent == "jobs" or (obj is doc and platform == "gitlab"
                                         and key not in reserved and isinstance(value, dict)):
                    child_scope = "/".join(filter(None, (scope, label(key))))
                    fact("job", key, line, child_scope)
                if key in ("condition", "if", "when", "rules") or key.startswith("$"+"{{ if "):
                    fact("condition", "conditional", line, scope)
                if key == "<<" or key.startswith("$"+"{{"):
                    issues.append("conditional_or_merged_mapping")
                if key in ("parallel", "branches", "pipe", "deployment", "pool", "runs-on"):
                    fact(key, value if isinstance(value, str) else key, line, scope)
                if key == "stages" and platform == "gitlab" and isinstance(value, list):
                    for stage in value:
                        fact("stage", stage, line, scope)
                if key in ("filePath", "scriptPath") and isinstance(value, str):
                    call("script", value, line)
                if key == "group" and parent == "variables":
                    fact("external_group", value, line, scope)
                    issues.append("external_variable_group")
                if key in ("needs", "dependsOn", "extends") and not isinstance(value, dict):
                    for other in items(value):
                        fact("depends_on", other.get("job") if isinstance(other, dict) else other, line, scope)
                if key == "environment":
                    fact("environment", value.get("name") if isinstance(value, dict) else value, line, scope)
                if key in ("env", "variables", "parameters", "with", "inputs") and isinstance(value, dict):
                    for var, raw_value in value.items():
                        if isinstance(raw_value, dict):
                            raw_value = raw_value.get("default")
                        fact("definition", var, value.lines[var], scope,
                             value=safe(var, raw_value), source=key)
                if key == "matrix" and isinstance(value, dict):
                    axes = [(k, v) for k, v in value.items() if isinstance(v, list)
                            and k not in ("exclude", "include")]
                    if axes:
                        for n, combo in enumerate(product(*(v for _, v in axes))):
                            if n >= 64:
                                issues.append("matrix_truncated")
                                break
                            fact("matrix", "variant", line, scope, axes={
                                label(k): safe(k, v) for (k, _), v in zip(axes, combo)})
                    if "exclude" in value or "include" in value or not axes:
                        issues.append("matrix_requires_review")
                if key == "template" and isinstance(value, str):
                    target, _, alias = value.partition("@")
                    repo, ref = aliases.get(alias, (alias, ""))
                    if alias and not repo:
                        issues.append("invalid_repository_alias")
                        continue
                    call("template", target, line, repo, ref, "file" if not alias else "root",
                         alias=label(alias) if alias else "")
                    if isinstance(obj.get("parameters"), Mapping) and calls and calls[-1]["line"] == line:
                        calls[-1]["arguments"] = [
                            dict(name=label(k), line=obj["parameters"].lines[k], value=safe(k, v))
                            for k, v in obj["parameters"].items()]
                if key == "uses" and isinstance(value, str):
                    target, _, ref = value.partition("@")
                    if target.startswith("./"):
                        call("action", target, line)
                    elif target in ("actions/upload-artifact", "actions/download-artifact"):
                        fact("artifact_action", target, line, scope,
                             pinned=bool(re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", ref)))
                        options = obj.get("with", {})
                        artifact = options.get("name", "artifact") if isinstance(options, dict) else "artifact"
                        fact("produces" if "upload" in target else "consumes", artifact, line, scope)
                    else:
                        parts = target.split("/", 2)
                        call("action", parts[2] if len(parts) == 3 else ".", line, "/".join(parts[:2]), ref)
                    if isinstance(obj.get("with"), Mapping) and calls and calls[-1]["line"] == line:
                        calls[-1]["arguments"] = [
                            dict(name=label(k), line=obj["with"].lines[k], value=safe(k, v))
                            for k, v in obj["with"].items()]
                if key == "include" and platform == "gitlab":
                    for entry in items(value):
                        if isinstance(entry, str):
                            call("include", entry, line)
                        elif isinstance(entry, Mapping):
                            for file in items(entry.get("file", entry.get("local"))):
                                call("include", file, entry.line, entry.get("project", ""), entry.get("ref", ""))
                        else:
                            issues.append("unsupported_include")
                if key == "import" and isinstance(value, str):
                    parts = value.split(":")
                    if len(parts) == 3:
                        call("import", "bitbucket-pipelines.yml", line, parts[0], parts[1],
                             pipeline=label(parts[2]))
                    else:
                        issues.append("unsupported_import")
                if key in ("publish", "download", "artifact", "archiveArtifacts", "artifacts"):
                    for artifact in items(value.get("paths", []) if isinstance(value, dict) else value):
                        fact("consumes" if key == "download" or "download" in obj else "produces", artifact, line, scope)
                if key in ("run", "script", "bash", "pwsh", "powershell", "before_script", "after_script"):
                    for n, part in enumerate(items(value)):
                        if isinstance(part, str):
                            commands(part, line + n, scope)
                if isinstance(value, str):
                    for hit in re.finditer(r"\$(?:\{\{\s*(?:env|parameters|variables|inputs|matrix)\.|[({]?)([\w-]+)", value):
                        fact("reference", hit[1], line, scope)
                walk(value, child_scope, key)

        walk(doc)
    except (UnicodeError, ValueError, TypeError, IndexError, yaml.YAMLError, RecursionError):
        issues.append("unsupported_or_invalid_document")
    return result
